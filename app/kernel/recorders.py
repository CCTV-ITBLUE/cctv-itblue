"""Recorder inventory and authenticated on-demand inspection."""

import uuid
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Path, Request
from pydantic import Field, SecretStr, StrictBool, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.kernel import recorder_monitor as monitor
from app.kernel.admin import active_item, public
from app.kernel.camera_preview import RecorderInspection, enqueue
from app.kernel.database import get_db
from app.kernel.events import publish
from app.kernel.models import (
    Device,
    Location,
    Operator,
    Probe,
    Recorder,
    RecorderChannel,
    utc_now,
)
from app.kernel.schemas import ApiModel, valid_ip
from app.kernel.security import cipher, require_member, require_operator, visible_locations
from app.kernel.services import audit, refuse_shared_address, served_locations

router = APIRouter(prefix="/api/v1/recorders")


class RecorderInput(ApiModel):
    location_id: uuid.UUID
    name: str = Field(min_length=1, max_length=200)
    ip_address: str
    onvif_port: int = Field(default=80, ge=1, le=65535)
    onvif_tls: StrictBool = False
    username: str | None = Field(default=None, max_length=100)
    password: SecretStr | None = None
    recording_mode: Literal["continuous", "motion"] = "continuous"
    min_days: int | None = Field(default=None, ge=1, le=365)
    _ip = field_validator("ip_address")(valid_ip)


class ChannelInput(ApiModel):
    watched: StrictBool
    device_id: uuid.UUID | None = None
    automatic: StrictBool = False


class RecorderMonitorResult(ApiModel):
    config_version: int = Field(ge=1)
    inspection: RecorderInspection


def recorder_status(recorder, now):
    if not recorder.username or not recorder.password_encrypted:
        return "unconfigured"
    if recorder.last_checked_at is None:
        return "pending"
    if recorder.last_checked_at < now - 2 * monitor.check_every(recorder):
        return "stale"
    return monitor.device_state(recorder.last_inspection)


CHANNEL_FIELDS = (
    "channel",
    "name",
    "address",
    "device_id",
    "linked_by_hand",
    "watched",
    "online",
    "recorded_at",
    "playback_at",
    "playback_state",
    "oldest_day",
    "missing_days",
)


def monitoring_view(db, recorder, now):
    status = recorder_status(recorder, now)
    fresh = status not in {"stale", "pending", "unconfigured"}
    inspection = recorder.last_inspection or {}
    found = monitor.assess(db, recorder, now) if fresh else {}
    return {
        "status": status,
        "problems": [
            {
                "cause": cause,
                "channel": channel,
                "title": monitor.PROBLEMS[cause],
                "text": text,
                "severity": "warning" if cause in monitor.WARNINGS else "critical",
            }
            for (cause, channel), text in found.items()
            if text
        ],
        "channels": [
            {
                **public(row, *CHANNEL_FIELDS),
                "state": monitor.channel_state(row, recorder, now)
                if fresh or not row.watched
                else "unknown",
            }
            for row in monitor.channels_of(db, recorder)
        ],
        "disks": inspection.get("disks"),
        "model": inspection.get("model"),
        "clock_skew_s": inspection.get("clock_skew_s"),
        "playback_ok_at": recorder.playback_ok_at,
    }


@router.get("")
def list_recorders(
    operator: Annotated[Operator, Depends(require_member)],
    db: Annotated[Session, Depends(get_db)],
):
    now = utc_now()
    seen = visible_locations(db, operator)
    hidden = ("username", "onvif_port", "onvif_tls", "password_configured")
    rows = [
        {
            **public(
                recorder,
                "id",
                "location_id",
                "name",
                "ip_address",
                "onvif_port",
                "onvif_tls",
                "username",
                "recording_mode",
                "min_days",
                "last_checked_at",
            ),
            "password_configured": bool(recorder.password_encrypted),
            **monitoring_view(db, recorder, now),
        }
        for recorder in db.scalars(
            select(Recorder)
            .where(Recorder.archived_at.is_(None))
            .where(True if seen is None else Recorder.location_id.in_(seen))
            .order_by(Recorder.name)
        )
    ]
    if seen is not None:
        rows = [{k: v for k, v in row.items() if k not in hidden} for row in rows]
    return rows


def apply_settings(recorder, body, request):
    for key, value in body.model_dump(exclude={"password"}).items():
        setattr(recorder, key, value)
    if body.password is not None:
        password = body.password.get_secret_value()
        recorder.password_encrypted = (
            cipher(request).encrypt(password.encode()).decode() if password else None
        )


@router.post("", status_code=201)
def create_recorder(
    body: RecorderInput,
    request: Request,
    operator: Annotated[Operator, Depends(require_operator)],
    db: Annotated[Session, Depends(get_db)],
):
    active_item(db, Location, body.location_id)
    recorder = Recorder()
    apply_settings(recorder, body, request)
    db.add(recorder)
    db.flush()
    refuse_shared_address(db, body.location_id)
    audit(db, operator.username, "recorder.create", recorder.id)
    db.commit()
    return {"id": recorder.id}


@router.put("/{recorder_id}")
def edit_recorder(
    recorder_id: uuid.UUID,
    body: RecorderInput,
    request: Request,
    operator: Annotated[Operator, Depends(require_operator)],
    db: Annotated[Session, Depends(get_db)],
):
    active_item(db, Location, body.location_id)
    recorder = active_item(db, Recorder, recorder_id)
    connection_changed = body.password is not None or any(
        getattr(recorder, key) != getattr(body, key)
        for key in ("location_id", "ip_address", "onvif_port", "onvif_tls", "username")
    )
    moved = any(
        getattr(recorder, key) != getattr(body, key) for key in ("location_id", "ip_address")
    )
    apply_settings(recorder, body, request)
    if moved:
        monitor.forget(db, recorder)
    if connection_changed:
        recorder.failed_checks = 0
        recorder.config_version += 1
        recorder.last_checked_at = None
        recorder.last_inspection = None
    refuse_shared_address(db, body.location_id)
    audit(db, operator.username, "recorder.update", recorder_id)
    db.commit()
    return {"id": recorder_id}


@router.post("/{recorder_id}/archive")
def archive_recorder(
    recorder_id: uuid.UUID,
    operator: Annotated[Operator, Depends(require_operator)],
    db: Annotated[Session, Depends(get_db)],
):
    recorder = active_item(db, Recorder, recorder_id)
    recorder.archived_at = utc_now()
    publish(
        db,
        "inventory.archived.v1",
        str(recorder_id),
        {
            "kind": "recorders",
            "id": str(recorder_id),
            "at": recorder.archived_at.isoformat(),
        },
    )
    audit(db, operator.username, "recorder.archive", recorder_id)
    db.commit()
    return {"id": recorder_id}


def publish_observed(db, recorder):
    publish(
        db,
        "recorder.observed.v1",
        str(recorder.id),
        {"recorder_id": str(recorder.id), "location_id": str(recorder.location_id)},
    )


@router.put("/{recorder_id}/channels/{channel}")
def edit_channel(
    recorder_id: uuid.UUID,
    channel: Annotated[int, Path(ge=0, le=2**31 - 1)],
    body: ChannelInput,
    operator: Annotated[Operator, Depends(require_operator)],
    db: Annotated[Session, Depends(get_db)],
):
    """Which camera this channel records and whether its recordings are watched."""
    recorder = active_item(db, Recorder, recorder_id)
    row = db.get(RecorderChannel, (recorder_id, channel))
    if not row:
        raise HTTPException(404, "Nie znaleziono kanału rejestratora")
    if body.device_id:
        device = active_item(db, Device, body.device_id)
        if device.location_id != recorder.location_id:
            raise HTTPException(422, "Kamera należy do innej lokalizacji")
    if body.watched and not row.watched:
        row.excused_at = utc_now()
    row.watched = body.watched
    row.linked_by_hand = not body.automatic
    row.device_id = None if body.automatic else body.device_id
    if body.automatic:
        monitor.link_cameras(db, recorder, monitor.channels_of(db, recorder))
    publish_observed(db, recorder)
    audit(db, operator.username, "recorder.channel", recorder_id, {"channel": channel})
    db.commit()
    return {"channel": channel}


@router.post("/{recorder_id}/accept-disks")
def accept_disks(
    recorder_id: uuid.UUID,
    operator: Annotated[Operator, Depends(require_operator)],
    db: Annotated[Session, Depends(get_db)],
):
    """A disk was taken out or exchanged on purpose: the present set is the right one."""
    recorder = active_item(db, Recorder, recorder_id)
    recorder.disks_seen = monitor.present_disks((recorder.last_inspection or {}).get("disks") or [])
    publish_observed(db, recorder)
    audit(db, operator.username, "recorder.disks", recorder_id)
    db.commit()
    return {"id": recorder_id}


@router.post("/{recorder_id}/inspect", status_code=202)
def inspect_recorder(
    recorder_id: uuid.UUID,
    request: Request,
    operator: Annotated[Operator, Depends(require_operator)],
    db: Annotated[Session, Depends(get_db)],
):
    recorder = active_item(db, Recorder, recorder_id)
    if not recorder.username or not recorder.password_encrypted:
        raise HTTPException(409, "Wpisz i zapisz dane konta rejestratora przed odczytem.")
    task = public(
        recorder, "ip_address", "onvif_port", "onvif_tls", "username", "password_encrypted"
    )
    return enqueue(request, db, operator, recorder.location_id, task, inspect_recorder=True)


def recorder_monitor_task(
    request: Request,
    probe: Probe,
    db: Annotated[Session, Depends(get_db)],
):
    places = {x.id: x for x in served_locations(db, probe)}
    if (
        probe.location_id not in places
        or not probe.is_primary
        or not probe.activated_at
        or probe.draining_at
    ):
        return {"recorder": None, "known": []}
    now = utc_now()
    # A removed or renamed recorder changes on the probe's own screen at the next question.
    known = [
        {"id": x.id, "name": x.name, "location": places[x.location_id].name}
        for x in db.scalars(
            select(Recorder).where(Recorder.location_id.in_(places), Recorder.archived_at.is_(None))
        )
    ]
    candidates = db.scalars(
        select(Recorder)
        .where(
            Recorder.location_id.in_(places),
            Recorder.archived_at.is_(None),
            Recorder.username.is_not(None),
            Recorder.username != "",
            Recorder.password_encrypted.is_not(None),
            (
                Recorder.last_checked_at.is_(None)
                | (Recorder.last_checked_at <= now - monitor.MONITOR_INTERVAL)
            ),
        )
        .order_by(Recorder.last_checked_at.asc().nulls_first(), Recorder.id)
    )
    recorder = next(
        (
            x
            for x in candidates
            if not x.last_checked_at or x.last_checked_at <= now - monitor.check_every(x)
        ),
        None,
    )
    if recorder is None or not recorder.username:
        return {"recorder": None, "known": known}
    task = public(
        recorder,
        "id",
        "name",
        "config_version",
        "ip_address",
        "onvif_port",
        "onvif_tls",
        "username",
    )
    location = places[recorder.location_id]
    task.update(
        location=location.name,
        recording_mode=recorder.recording_mode,
        window_s=int(monitor.WINDOW[recorder.recording_mode].total_seconds()),
        playback_channel=monitor.playback_due(db, recorder, now),
        today=now.astimezone(ZoneInfo(location.timezone_name)).date().isoformat(),
    )
    task["password"] = cipher(request).decrypt(recorder.password_encrypted.encode()).decode()
    return {"recorder": task, "known": known}


def save_recorder_monitor_result(
    recorder_id: uuid.UUID,
    body: RecorderMonitorResult,
    probe: Probe,
    db: Annotated[Session, Depends(get_db)],
):
    recorder = db.scalar(select(Recorder).where(Recorder.id == recorder_id).with_for_update())
    if (
        not recorder
        or recorder.archived_at
        or recorder.location_id not in {x.id for x in served_locations(db, probe)}
        or not probe.is_primary
        or recorder.config_version != body.config_version
    ):
        return {"accepted": False}
    monitor.record(db, recorder, body.inspection.model_dump(mode="json"), utc_now())
    publish_observed(db, recorder)
    db.commit()
    return {"accepted": True}
