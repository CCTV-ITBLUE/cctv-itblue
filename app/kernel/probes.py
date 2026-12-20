"""What a probe may read and write. Authentication belongs to the caller, probe_v2_api."""

import hashlib
import re
import uuid
import zlib
from datetime import timedelta

from fastapi import HTTPException, Request
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.kernel import probe_load, probe_usage, test_profile
from app.kernel.models import (
    CommandStatus,
    CommandType,
    Device,
    MaintenanceWindow,
    MonitoringPolicy,
    ProbeAssignmentPeriod,
    ProbeCommand,
    ProbeStatus,
    ResultReceipt,
    ScheduledObservation,
    TestLog,
    utc_now,
)
from app.kernel.schemas import (
    CommandAck,
    DeviceTask,
    HeartbeatRequest,
    TestResultBatchRequest,
)
from app.kernel.security import cipher
from app.kernel.services import (
    audit,
    result_schedule_error,
    served_locations,
    touch_probe,
    update_device_status,
)

# A test result keeps only a short code such as "frame_timeout" or "onvif_timeout:GetStreamUri".
DETAIL_CODE = re.compile(r"[a-z][a-z0-9_]{0,39}(:[A-Za-z][A-Za-z0-9]{0,39})?")

# A location taken from a probe: a test started just before still counts.
LATE_RESULT = timedelta(minutes=10)


def main_location(probe, served):
    """The location where the probe stands, unless it is archived."""
    return next((x for x in served if x.id == probe.location_id), None)


def version_of(served):
    """Changes whenever the settings or the set of the probe's locations change."""
    if len(served) < 2:
        return served[0].config_version if served else 0
    text = ";".join(sorted(f"{x.id}:{x.config_version}" for x in served))
    return zlib.crc32(text.encode()) & 0x7FFFFFFF


def was_serving(db, probe, device, tested_at):
    """The device's location was taken from this probe after the test was made."""
    return bool(
        db.scalar(
            select(ProbeAssignmentPeriod.id).where(
                ProbeAssignmentPeriod.probe_id == probe.id,
                ProbeAssignmentPeriod.location_id == device.location_id,
                ProbeAssignmentPeriod.created_at <= tested_at,
                ProbeAssignmentPeriod.closed_at >= tested_at - LATE_RESULT,
            )
        )
    )


def register_probe(body, probe, db):
    if probe.bound_instance_id and (
        probe.bound_instance_id != body.instance_id
        or probe.hardware_fingerprint != body.hardware_fingerprint
    ):
        probe.status = ProbeStatus.CONFLICT
        probe.conflict_seen_at = utc_now()
        probe.conflict_details = {
            "instance_id": str(body.instance_id),
            "mac_addresses": body.mac_addresses,
        }
        audit(db, "probe", "probe.conflict", probe.id)
        db.commit()
        raise HTTPException(409, "Konflikt. Operator musi wymienić token sondy.")
    probe.bound_instance_id = body.instance_id
    probe.hardware_fingerprint = body.hardware_fingerprint
    probe.mac_addresses = body.mac_addresses
    probe.lan_ip = body.lan_ip
    probe.software_version = body.software_version
    touch_probe(db, probe)
    served = served_locations(db, probe)
    db.commit()
    return {
        "probe_id": probe.id,
        "status": probe.status,
        "location_id": probe.location_id,
        "server_time": utc_now(),
        "config_version": version_of(served),
    }


def heartbeat(body: HeartbeatRequest, request: Request, probe, db):
    if body.instance_id != probe.bound_instance_id:
        raise HTTPException(409, "Niezgodna instancja")
    now = utc_now()
    touch_probe(db, probe, now)
    health = body.health.model_dump()
    # The link block is the central's own view: what the probe reported plus the one-way
    # skew (receive time minus the probe's send time, so it includes any clock offset).
    link = body.link.model_dump() if body.link else {"protocol": 1, "capabilities": []}
    health["link"] = link | {"skew_ms": round((now - body.sent_at).total_seconds() * 1000)}
    previous = (probe.system_health or {}).get("delivery")
    if previous:
        health["delivery"] = previous  # written by /results; a heartbeat must not erase it
    if body.netwatch is not None:
        health["netwatch"] = body.netwatch.model_dump() | {"received_at": now.isoformat()}
    probe.system_health = health
    probe.lan_ip = body.lan_ip
    probe.software_version = body.software_version
    probe_usage.store(db, probe.id, body.usage, now)
    probe_load.store(db, probe.id, body.load, now)
    commands = []
    if probe.identity_version == 2 and (not probe.activated_at or probe.draining_at):
        commands_to_deliver = []
    else:
        commands_to_deliver = db.scalars(
            select(ProbeCommand)
            .where(
                ProbeCommand.probe_id == probe.id,
                ProbeCommand.status.in_([CommandStatus.PENDING, CommandStatus.DELIVERED]),
            )
            .order_by(ProbeCommand.created_at)
            .limit(10)
        )
    for item in commands_to_deliver:
        payload = item.payload or {}
        if probe.identity_version == 2:
            # An update downloads, installs and restarts the probe: one not yet taken waits
            # 15 minutes, one taken gets an hour, longer than the probe itself waits for it.
            expires_at = item.created_at + timedelta(
                minutes=(15 if item.status == CommandStatus.PENDING else 60)
                if item.command == CommandType.OTA_UPDATE
                else 5
            )
            if now >= expires_at or payload.get("assignment_id") != str(probe.assignment_id):
                item.status = CommandStatus.FAILED
                item.result_detail = "expired" if now >= expires_at else "device_unavailable"
                item.completed_at = now
                continue
            payload = payload | {"expires_at": expires_at}
        if item.lease_until and item.lease_until > now:
            continue
        # An update is limited by its expiry: the probe may be busy installing it.
        if item.delivery_attempts >= 10 and item.command != CommandType.OTA_UPDATE:
            item.status = CommandStatus.FAILED
            item.result_detail = "delivery_limit"
            continue
        item.status = CommandStatus.DELIVERED
        item.delivered_at = now
        item.delivery_attempts += 1
        item.lease_until = now + timedelta(seconds=120)
        commands.append({"id": item.id, "command": item.command, "payload": payload})
    served = served_locations(db, probe)
    db.commit()
    return {
        "server_time": now,
        "config_version": version_of(served),
        "commands": commands,
        "accepts_usage": True,
        "accepts_netwatch": True,
        "accepts_load": True,
        "accepts_load_parts": True,  # 1.19.0: the split by kind of work (probe 1.9.0)
    }


def tasks(request: Request, probe, db):
    served = served_locations(db, probe)
    loc = main_location(probe, served)
    names = {x.id: x.name for x in served}
    quick = {x.id for x in served if x.quick_interval_s}
    now = utc_now()
    devices = []
    if loc and probe.is_primary and probe.activated_at and not probe.draining_at:
        for device in db.scalars(
            select(Device).where(
                Device.location_id.in_(names),
                Device.is_active.is_(True),
                Device.archived_at.is_(None),
            )
        ):
            if device.camera_profile == "onvif" and request.headers.get("X-Probe-ONVIF") != "1":
                continue
            policy = db.scalar(
                select(MonitoringPolicy).where(
                    MonitoringPolicy.device_id == device.id, MonitoringPolicy.ends_at.is_(None)
                )
            )
            if not policy or not policy.enabled:
                continue
            windows = [
                {"starts_at": x.starts_at, "ends_at": x.ends_at}
                for x in db.scalars(
                    select(MaintenanceWindow).where(
                        MaintenanceWindow.covers_device(device.id, device.location_id),
                        MaintenanceWindow.ends_at > now,
                        MaintenanceWindow.cancelled_at.is_(None),
                    )
                )
            ]
            values, _ = test_profile.effective(probe.test_profile, device.test_profile)
            values = test_profile.with_trial(values, device, now)
            checks = test_profile.camera_checks(values)
            password = (
                cipher(request).decrypt(device.password_encrypted.encode()).decode()
                if device.password_encrypted
                else None
            )
            devices.append(
                DeviceTask(
                    id=device.id,
                    name=device.name,
                    location=names[device.location_id],
                    quick=device.location_id in quick and checks["quick"],
                    ip_address=device.ip_address,
                    rtsp_port=device.rtsp_port,
                    rtsp_path=device.rtsp_path,
                    camera_profile=device.camera_profile,
                    onvif_port=device.onvif_port,
                    onvif_tls=device.onvif_tls,
                    username=device.username,
                    password=password,
                    credential_version=device.credential_version,
                    auth_suspended=device.auth_suspended_at is not None,
                    policy_id=policy.id,
                    policy_starts_at=policy.starts_at,
                    interval_s=policy.interval_s,
                    maintenance=windows,
                    image_mode=test_profile.image_mode(values),
                    image_learn_from=device.image_learn_from,
                    checks=checks,
                    picture_every_s=values["picture_every_s"],
                )
            )
    touch_probe(db, probe)
    db.commit()
    return {
        "server_time": now,
        "config_version": version_of(served),
        "scan_interval_s": loc.scan_interval_s if loc else 300,
        # One pace for the whole probe: the fastest that any location asks for. A location
        # that turned quick checks off is left out in its tasks.
        "quick_interval_s": min(
            (x.quick_interval_s for x in served if x.quick_interval_s), default=0
        )
        if loc
        else 0,
        "devices": devices,
        "accepts_image": True,
    }


def results(body: TestResultBatchRequest, request: Request, probe, db):
    if body.instance_id != probe.bound_instance_id:
        raise HTTPException(409, "Niezgodna instancja")
    now = utc_now()
    decisions = []
    insert = pg_insert if db.bind.dialect.name == "postgresql" else sqlite_insert
    served = served_locations(db, probe, lock=True)
    loc, places = main_location(probe, served), {x.id for x in served}
    for result in sorted(body.results, key=lambda r: r.tested_at):
        item = {"result_id": result.result_id, "status": "rejected", "reason": None}
        payload_hash = hashlib.sha256(result.model_dump_json().encode()).hexdigest()
        receipt = db.get(ResultReceipt, result.result_id)
        if receipt:
            if receipt.probe_id == probe.id and receipt.payload_hash == payload_hash:
                item["status"] = "duplicate"
            else:
                item["reason"] = "id_collision"
            decisions.append(item)
            continue
        device = db.scalar(select(Device).where(Device.id == result.device_id).with_for_update())
        if probe.identity_version == 2 and (
            not probe.assignment_id
            or result.assignment_id != probe.assignment_id
            or not probe.activated_at
            or result.tested_at < probe.activated_at - timedelta(seconds=20)
        ):
            item["reason"] = "assignment_not_active"
        elif (
            not loc
            or not device
            or not probe.is_primary
            or (
                device.location_id not in places
                and not was_serving(db, probe, device, result.tested_at)
            )
        ):
            item["reason"] = "device_not_assigned"
        elif result.tested_at < now - timedelta(
            days=request.app.state.settings.result_max_age_days
        ):
            item["reason"] = "result_too_old"
        else:
            item["reason"] = result_schedule_error(db, device, result, now)
        if item["reason"]:
            decisions.append(item)
            continue
        statement = (
            insert(ResultReceipt)
            .values(
                result_id=result.result_id,
                payload_hash=payload_hash,
                probe_id=probe.id,
                received_at=now,
            )
            .on_conflict_do_nothing(index_elements=["result_id"])
        )
        if db.execute(statement).rowcount == 0:
            receipt = db.get(ResultReceipt, result.result_id)
            item["status"] = (
                "duplicate"
                if receipt.probe_id == probe.id and receipt.payload_hash == payload_hash
                else "rejected"
            )
            if item["status"] == "rejected":
                item["reason"] = "id_collision"
            decisions.append(item)
            continue
        values = result.model_dump(exclude={"detail", "credential_version", "image"})
        if result.image is not None:
            values |= {
                f"image_{key}": getattr(result.image, key)
                for key in ("brightness", "contrast", "sharpness", "change", "night")
            }
        # Only a short code such as "frame_timeout" is kept, never raw RTSP/FFmpeg text.
        code = result.detail if result.detail and DETAIL_CODE.fullmatch(result.detail) else None
        db.add(TestLog(probe_id=probe.id, received_at=now, detail=code, **values))
        if result.scheduled_at:
            db.execute(
                insert(ScheduledObservation)
                .values(
                    policy_id=result.policy_id,
                    scheduled_at=result.scheduled_at,
                    device_id=device.id,
                    tested_at=result.tested_at,
                    outcome=result.outcome,
                    latency_ms=result.latency_ms,
                )
                .on_conflict_do_nothing(index_elements=["policy_id", "scheduled_at"])
            )
        if device.location_id in places:  # otherwise it is history; another probe may watch it now
            update_device_status(db, device, result, probe)
        db.flush()
        item["status"] = "accepted"
        decisions.append(item)
    touch_probe(db, probe, now)
    accepted_ids = {d["result_id"] for d in decisions if d["status"] == "accepted"}
    taken = [r for r in body.results if r.result_id in accepted_ids]
    if taken:
        lag = max((now - r.tested_at).total_seconds() for r in taken)
        transit = (now - body.sent_at).total_seconds() * 1000 if body.sent_at else None
        probe.system_health = (probe.system_health or {}) | {
            "delivery": {
                "at": now.isoformat(),
                "accepted": len(taken),
                "lag_s": round(max(lag, 0), 1),
                "transit_ms": None if transit is None else max(0, round(transit)),
            }
        }
    db.commit()
    return {"batch_id": body.batch_id, "decisions": decisions}


def ack(id: uuid.UUID, body: CommandAck, probe, db):
    command = db.get(ProbeCommand, id)
    if not command or command.probe_id != probe.id:
        raise HTTPException(404)
    if command.status in (CommandStatus.COMPLETED, CommandStatus.FAILED):
        return {"id": id, "status": command.status}
    if command.status != CommandStatus.DELIVERED:
        raise HTTPException(409, "Komenda nie została doręczona")
    command.status = CommandStatus(body.status)
    command.completed_at = utc_now()
    # Never persist arbitrary errors/command outputs that may contain secrets.
    command.result_detail = (
        body.detail
        if body.detail
        in {
            "test_requested",
            "test_completed",
            "device_unavailable",
            "expired",
            "interrupted",
            "reboot_confirmed",
            "reboot_disabled",
            "unsupported",
            "reboot_failed",
            "update_installed",
            "update_rolled_back",
            "update_signature",
            "update_key",
            "update_package",
            "update_not_newer",
            "update_check",
            "update_unavailable",
            "update_download",
            "update_timeout",
            "update_failed",
        }
        else body.status
    )
    audit(db, "probe", "command.ack", id, {"status": body.status})
    db.commit()
    return {"id": id, "status": command.status}
