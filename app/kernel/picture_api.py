"""Picture watching in the panel: a camera's mode and picture numbers, a probe's load and room."""

import uuid
from datetime import timedelta
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select

from app.kernel import probe_load
from app.kernel.database import get_db
from app.kernel.events import publish
from app.kernel.models import Device, Location, Probe, ProbeExtraLocation, TestLog, utc_now
from app.kernel.schemas import ApiModel
from app.kernel.security import check_location, require_member, require_operator
from app.kernel.services import audit

router = APIRouter(prefix="/api/v1")

LEARN_DAYS = 7
MODES = {"off": "wyłączone", "patrol": "co wybrany czas", "guard": "bez przerwy"}


class ImageModeInput(ApiModel):
    mode: Literal["off", "patrol", "guard"]


def camera(db, id):
    device = db.get(Device, id)
    if device is None or device.archived_at:
        raise HTTPException(404, "Nie znaleziono urządzenia")
    return device


def probe_for(db, location_id):
    probe = db.scalar(
        select(Probe).where(
            Probe.location_id == location_id,
            Probe.is_primary.is_(True),
            Probe.archived_at.is_(None),
        )
    )
    if probe is None:
        extra = db.get(ProbeExtraLocation, location_id)
        probe = db.get(Probe, extra.probe_id) if extra else None
    return probe


def mode_of(db, device):
    from app.kernel import test_profile as tp

    return tp.image_mode(tp.for_item(db, device)[0])


def room(db, probe, now):
    return probe_load.capacity(probe_load.recent(db, probe.id, now)) if probe else None


def told(db, device, now, relearn=False):
    db.get(Location, device.location_id).config_version += 1  # the probe takes it at once
    publish(
        db,
        "device.image_changed.v1",
        str(device.id),
        {"device_id": str(device.id), "at": now.isoformat(), "relearn": relearn},
    )


@router.put("/devices/{id}/image")
def set_mode(
    id: uuid.UUID, body: ImageModeInput, user=Depends(require_operator), db=Depends(get_db)
):
    """Kept for older panels: the mode becomes the camera's own picture tests (etap 10)."""
    from app.kernel import test_profile as tp

    device = camera(db, id)
    now = utc_now()
    before = mode_of(db, device)
    if body.mode == "guard" and before != "guard":
        found = room(db, probe_for(db, device.location_id), now)
        if found and found["more_guard"] < 1:
            raise HTTPException(
                409,
                "Sonda tej lokalizacji nie udźwignie kolejnej kamery oglądanej bez przerwy. "
                "Wybierz oglądanie co wybrany czas.",
            )
    own = {k: v for k, v in tp.clean(device.test_profile).items() if not k.startswith("picture")}
    own |= {
        "off": {"picture": False},
        "guard": {"picture": True, "picture_every_s": tp.CONTINUOUS},
        "patrol": {"picture": True, "picture_every_s": tp.DEFAULT_EVERY_S},
    }[body.mode]
    device.test_profile = own
    device.image_mode = body.mode
    if before != body.mode:
        told(db, device, now)
        audit(db, user.username, "device.image_mode", id, {"from": before, "to": body.mode})
    db.commit()
    return {"id": id, "mode": body.mode}


@router.post("/devices/{id}/image/learn")
def learn_again(id: uuid.UUID, user=Depends(require_operator), db=Depends(get_db)):
    device = camera(db, id)
    now = utc_now()
    device.image_learn_from = now
    told(db, device, now, relearn=True)
    audit(db, user.username, "device.image_learn", id)
    db.commit()
    return {"id": id, "learn_from": now}


@router.get("/devices/{id}/image")
def picture(id: uuid.UUID, user=Depends(require_member), db=Depends(get_db)):
    device = camera(db, id)
    check_location(db, user, device.location_id)
    now = utc_now()
    measured = TestLog.image_sharpness.is_not(None)
    begin = device.image_learn_from
    first = db.scalar(
        select(func.min(TestLog.tested_at)).where(
            TestLog.device_id == id, measured, *([TestLog.tested_at >= begin] if begin else [])
        )
    )
    latest = db.scalar(
        select(TestLog)
        .where(TestLog.device_id == id, measured)
        .order_by(TestLog.tested_at.desc())
        .limit(1)
    )
    learned_days = (now - first).total_seconds() / 86400 if first else 0
    recent = [
        {
            "at": x.tested_at,
            "brightness": x.image_brightness,
            "contrast": x.image_contrast,
            "sharpness": x.image_sharpness,
            "night": x.image_night,
        }
        for x in db.scalars(
            select(TestLog)
            .where(TestLog.device_id == id, measured, TestLog.tested_at >= now - timedelta(days=1))
            .order_by(TestLog.tested_at)
        )
    ]
    found = room(db, probe_for(db, device.location_id), now) if user.role == "admin" else None
    mode = mode_of(db, device)
    return {
        "id": id,
        "mode": mode,
        "mode_label": MODES[mode],
        "learn_from": device.image_learn_from,
        "learning": mode != "off" and learned_days < LEARN_DAYS,
        "learned_days": min(LEARN_DAYS, int(learned_days)),
        "learn_days": LEARN_DAYS,
        "latest": None
        if latest is None
        else {
            "at": latest.tested_at,
            "brightness": latest.image_brightness,
            "contrast": latest.image_contrast,
            "sharpness": latest.image_sharpness,
            "change": latest.image_change,
            "night": latest.image_night,
        },
        "day": recent,
        "more_guard": found["more_guard"] if found else None,
    }


@router.get("/probes/{id}/load")
def load(id: uuid.UUID, days: int = 1, user=Depends(require_operator), db=Depends(get_db)):
    probe = db.get(Probe, id)
    if probe is None:
        raise HTTPException(404, "Nie znaleziono sondy")
    now = utc_now()
    days = max(1, min(days, probe_load.KEEP_DAYS))
    rows = probe_load.recent(db, id, now, timedelta(days=days))
    return {
        "probe_id": id,
        "capacity": probe_load.capacity(probe_load.recent(db, id, now)),
        "series": probe_load.series(rows),
    }
