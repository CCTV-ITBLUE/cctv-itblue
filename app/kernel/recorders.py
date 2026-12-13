"""Recorder inventory and authenticated on-demand inspection."""

import uuid
from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import Field, SecretStr, StrictBool, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.kernel.admin import active_item, public
from app.kernel.camera_preview import RecorderInspection, enqueue
from app.kernel.database import get_db
from app.kernel.models import Location, Operator, Probe, Recorder, utc_now
from app.kernel.schemas import ApiModel, valid_ip
from app.kernel.security import cipher, require_operator
from app.kernel.services import audit

router = APIRouter(prefix="/api/v1/recorders")
MONITOR_INTERVAL = timedelta(minutes=5)


class RecorderInput(ApiModel):
    location_id: uuid.UUID
    name: str = Field(min_length=1, max_length=200)
    ip_address: str
    onvif_port: int = Field(default=80, ge=1, le=65535)
    onvif_tls: StrictBool = False
    username: str | None = Field(default=None, max_length=100)
    password: SecretStr | None = None
    _ip = field_validator("ip_address")(valid_ip)


class RecorderMonitorResult(ApiModel):
    config_version: int = Field(ge=1)
    inspection: RecorderInspection


def recorder_status(recorder, now):
    if not recorder.username or not recorder.password_encrypted:
        return "unconfigured"
    if recorder.last_checked_at is None:
        return "pending"
    if recorder.last_checked_at < now - 2 * MONITOR_INTERVAL:
        return "stale"
    checks = (recorder.last_inspection or {}).get("checks", [])
    device = next((check for check in checks if check["operation"] == "GetDeviceInformation"), {})
    return {
        "ok": "online",
        "onvif_auth": "auth_error",
        "onvif_transport": "unreachable",
        "onvif_timeout": "unreachable",
    }.get(device.get("state"), "unknown")


@router.get("")
def list_recorders(
    operator: Annotated[Operator, Depends(require_operator)],
    db: Annotated[Session, Depends(get_db)],
):
    now = utc_now()
    return [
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
            ),
            "password_configured": bool(recorder.password_encrypted),
            "status": recorder_status(recorder, now),
            "last_checked_at": recorder.last_checked_at,
            "disks": (recorder.last_inspection or {}).get("disks"),
        }
        for recorder in db.scalars(
            select(Recorder).where(Recorder.archived_at.is_(None)).order_by(Recorder.name)
        )
    ]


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
    apply_settings(recorder, body, request)
    if connection_changed:
        recorder.config_version += 1
        recorder.last_checked_at = None
        recorder.last_inspection = None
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
    audit(db, operator.username, "recorder.archive", recorder_id)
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
    location = db.get(Location, probe.location_id) if probe.location_id else None
    if (
        not location
        or location.archived_at
        or not probe.is_primary
        or not probe.activated_at
        or probe.draining_at
    ):
        return {"recorder": None}
    recorder = db.scalar(
        select(Recorder)
        .where(
            Recorder.location_id == location.id,
            Recorder.archived_at.is_(None),
            Recorder.username.is_not(None),
            Recorder.username != "",
            Recorder.password_encrypted.is_not(None),
            (
                Recorder.last_checked_at.is_(None)
                | (Recorder.last_checked_at <= utc_now() - MONITOR_INTERVAL)
            ),
        )
        .order_by(Recorder.last_checked_at.asc().nulls_first(), Recorder.id)
        .limit(1)
    )
    if recorder is None or not recorder.username:
        return {"recorder": None}
    task = public(
        recorder, "id", "config_version", "ip_address", "onvif_port", "onvif_tls", "username"
    )
    task["password"] = cipher(request).decrypt(recorder.password_encrypted.encode()).decode()
    return {"recorder": task}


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
        or recorder.location_id != probe.location_id
        or not probe.is_primary
        or recorder.config_version != body.config_version
    ):
        return {"accepted": False}
    recorder.last_checked_at = utc_now()
    recorder.last_inspection = body.inspection.model_dump()
    db.commit()
    return {"accepted": True}
