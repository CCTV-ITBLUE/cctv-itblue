"""Transactions, schedules, incident lifecycle, and conservative SLA accounting."""

from datetime import timedelta

from fastapi import HTTPException
from sqlalchemy import select

from app.kernel.events import publish
from app.kernel.models import (
    AuditEvent,
    Device,
    DeviceStatus,
    Location,
    MonitoringPolicy,
    Probe,
    ProbeExtraLocation,
    ProbeOutage,
    ProbeStatus,
    Recorder,
    TestOutcome,
    utc_now,
)


def audit(db, actor, action, target=None, details=None):
    db.add(
        AuditEvent(
            actor=str(actor),
            action=action,
            target_id=str(target) if target else None,
            details=details,
        )
    )


def served_locations(db, probe, lock=False):
    """Active locations tested by this probe; the one where it stands comes first."""
    if not probe.location_id:
        return []
    extra = select(ProbeExtraLocation.location_id).where(ProbeExtraLocation.probe_id == probe.id)
    query = (
        select(Location)
        .where(
            (Location.id == probe.location_id) | Location.id.in_(extra),
            Location.archived_at.is_(None),
        )
        .order_by(Location.id)  # always locked in the same order
    )
    rows = list(db.scalars(query.with_for_update() if lock else query))
    return sorted(rows, key=lambda x: (x.id != probe.location_id, x.name, x.id))


def serves(location_id):
    """Condition for the probe that tests this location, standing in it or elsewhere."""
    extra = select(ProbeExtraLocation.probe_id).where(ProbeExtraLocation.location_id == location_id)
    return (Probe.location_id == location_id) | Probe.id.in_(extra)


def shared_address(db, probe):
    """Two devices of different locations under one address: the probe would reach only one.

    It would send the password of the other one to it and write a false history.
    """
    places = {x.id: x.name for x in served_locations(db, probe)}
    if len(places) < 2:
        return None
    seen = {}
    for model in (Device, Recorder):
        for item in db.scalars(
            select(model)
            .where(model.location_id.in_(places), model.archived_at.is_(None))
            .order_by(model.name)
        ):
            other = seen.setdefault(item.ip_address, item)
            if other.location_id != item.location_id:
                return (
                    f"{other.name} ({places[other.location_id]}) i {item.name} "
                    f"({places[item.location_id]}) mają ten sam adres {item.ip_address}. "
                    "Jedna sonda nie odróżni ich od siebie."
                )
    return None


def refuse_shared_address(db, location_id):
    """Call after a change of a device or a recorder in this location."""
    db.flush()
    for probe in db.scalars(select(Probe).where(serves(location_id), Probe.archived_at.is_(None))):
        if text := shared_address(db, probe):
            raise HTTPException(409, text)


def revise_policy(db, device, interval_s, now=None):
    now = now or utc_now()
    interval_s = device.scan_interval_s or interval_s
    old = db.scalar(
        select(MonitoringPolicy).where(
            MonitoringPolicy.device_id == device.id, MonitoringPolicy.ends_at.is_(None)
        )
    )
    enabled = device.is_active and device.archived_at is None
    if old and old.interval_s == interval_s and old.enabled == enabled:
        return old
    if old:
        old.ends_at = now
        db.flush()
    new = MonitoringPolicy(
        device_id=device.id, starts_at=now, interval_s=interval_s, enabled=enabled
    )
    db.add(new)
    db.flush()
    return new


def touch_probe(db, probe, now=None):
    now = now or utc_now()
    if probe.status == ProbeStatus.OFFLINE:
        # Contact is back: close the silence that began at the last contact before it.
        for outage in db.scalars(
            select(ProbeOutage).where(
                ProbeOutage.probe_id == probe.id, ProbeOutage.ended_at.is_(None)
            )
        ):
            outage.ended_at = max(now, outage.started_at)
    probe.last_seen_at = now
    desired = ProbeStatus.ONLINE if probe.location_id else ProbeStatus.UNASSIGNED
    if probe.status != desired:
        probe.status = desired
        probe.status_changed_at = now


def silence_limit(probe, timeout_s):
    """Three missed heartbeats of a probe that declares its pace; otherwise the configured limit."""
    pace = ((probe.system_health or {}).get("link") or {}).get("heartbeat_s")
    return min(timeout_s, max(90, 3 * pace)) if isinstance(pace, int) else timeout_s


def check_stale_probes(db, timeout_s, now=None):
    now = now or utc_now()
    for probe in db.scalars(
        select(Probe)
        .where(
            Probe.archived_at.is_(None),
            Probe.token_revoked.is_(False),
            Probe.status == ProbeStatus.ONLINE,
        )
        .with_for_update()
    ):
        if probe.last_seen_at and probe.last_seen_at < now - timedelta(
            seconds=silence_limit(probe, timeout_s)
        ):
            probe.status = ProbeStatus.OFFLINE
            probe.status_changed_at = now
            if not db.scalar(
                select(ProbeOutage.id).where(
                    ProbeOutage.probe_id == probe.id, ProbeOutage.ended_at.is_(None)
                )
            ):
                # The silence began at the last contact, not when we noticed it.
                db.add(
                    ProbeOutage(probe_id=probe.id, started_at=probe.last_seen_at, detected_at=now)
                )


def picture_settings(device, probe, at=None):
    """What the picture alarms need: the mode, the kinds judged, and a trial covering `at`.

    at: when the result was taken, so a result of a trial delivered after it is still a trial.
    """
    from app.kernel import test_profile

    now = at or utc_now()
    values, _ = test_profile.effective(probe.test_profile if probe else None, device.test_profile)
    trial = test_profile.trial_running(device, now)
    values = test_profile.with_trial(values, device, now)
    return {
        "image_mode": test_profile.image_mode(values),
        "picture_kinds": test_profile.picture_kinds(values),
        "trial": dict(device.picture_trial) if trial else None,
    }


def update_device_status(db, device, result, probe):
    if device.archived_at or not device.is_active:
        return
    # Old replay contributes to SLA, but never rewinds live state or freezes new credentials.
    if device.last_tested_at and result.tested_at <= device.last_tested_at:
        return
    if result.credential_version != device.credential_version:
        return
    if result.outcome in (TestOutcome.SKIPPED_AUTH_FROZEN, TestOutcome.SKIPPED_MAINTENANCE):
        return
    device.last_tested_at = result.tested_at
    status = DeviceStatus(result.outcome.value)
    if device.status != status:
        device.status_changed_at = result.tested_at
        device.status = status
    if status == DeviceStatus.ONLINE:
        device.last_success_at = result.tested_at
        device.consecutive_auth_failures = 0
    elif status == DeviceStatus.AUTH_ERROR:
        device.consecutive_auth_failures += 1
        if device.consecutive_auth_failures >= 2 and device.auth_suspended_at is None:
            device.auth_suspended_at = utc_now()
            location = db.get(Location, device.location_id)
            location.config_version += 1
    publish(
        db,
        "device.observed.v1",
        str(device.id),
        {
            "device_id": str(device.id),
            "location_id": str(device.location_id),
            "probe_id": str(probe.id),
            "outcome": result.outcome.value,
            "tested_at": result.tested_at.isoformat(),
            **(
                {
                    "image": result.image.model_dump(mode="json")
                    if result.image is not None
                    else None,
                    **picture_settings(device, probe, result.tested_at),
                }
            ),
        },
    )


def result_schedule_error(db, device, result, now):
    if result.tested_at > now + timedelta(seconds=60):
        return "future_timestamp"
    if result.policy_id is None:
        return None
    policy = db.get(MonitoringPolicy, result.policy_id)
    if not policy or policy.device_id != device.id or not policy.enabled:
        return "invalid_policy"
    slot = result.scheduled_at
    if slot < policy.starts_at or (policy.ends_at and slot >= policy.ends_at):
        return "outside_policy"
    offset = (slot - policy.starts_at).total_seconds()
    if abs(offset / policy.interval_s - round(offset / policy.interval_s)) > 0.001:
        return "invalid_slot"
    if result.tested_at < slot or result.tested_at >= slot + timedelta(seconds=policy.interval_s):
        return "outside_slot"
    return None
