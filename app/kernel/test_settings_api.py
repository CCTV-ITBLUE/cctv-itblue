"""Etap 10: what is checked and how often, set on the probe and changed for single cameras or
recorders, and a sabotage trial of one camera. Administrators only."""

import uuid
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field
from sqlalchemy import select

from app.kernel import test_profile as tp
from app.kernel.database import get_db
from app.kernel.models import Device, Location, Probe, Recorder, TestLog, utc_now
from app.kernel.picture_api import room, told
from app.kernel.schemas import ApiModel
from app.kernel.security import require_operator
from app.kernel.services import audit, revise_policy, served_locations

router = APIRouter(prefix="/api/v1")

TRIAL = timedelta(minutes=10)
Choice = bool | None  # None: as the probe (or the default on the probe itself)


class ProbeTestsInput(ApiModel):
    profile: dict[str, Choice | int] = Field(default_factory=dict, max_length=40)
    scan_interval_s: int | None = Field(default=None, ge=30, le=86400)
    quick_interval_s: int | None = Field(default=None, ge=0, le=300)


class OwnTestsInput(ApiModel):
    own: dict[str, Choice | int] = Field(default_factory=dict, max_length=40)
    scan_interval_s: int | None = Field(default=None, ge=30, le=86400)


def chosen(raw, keys):
    """Known keys only; None (as the probe) is simply left out."""
    out = {}
    for key, value in raw.items():
        if key == "picture_every_s":
            if value is None:
                continue
            if isinstance(value, bool) or value not in tp.EVERY_CHOICES:
                raise HTTPException(422, "Nieznany odstęp oglądania obrazu")
            out[key] = value
        elif key in keys:
            if value is None:
                continue
            if not isinstance(value, bool):
                raise HTTPException(422, f"Nieprawidłowa wartość: {key}")
            out[key] = value
        else:
            raise HTTPException(422, f"Nieznany test: {key}")
    return out


def structure(groups):
    return [
        {
            "id": g,
            "label": tp.GROUP_LABELS[g],
            "parts": [{"id": f"{g}.{p}", "label": tp.LABELS[f"{g}.{p}"]} for p in tp.GROUPS[g]],
        }
        for g in groups
    ]


def active_probe(db, id):
    probe = db.get(Probe, id)
    if probe is None or probe.archived_at:
        raise HTTPException(404, "Nie znaleziono sondy")
    return probe


def cameras_of(db, probe):
    places = [x.id for x in served_locations(db, probe)]
    if not places:
        return []
    return list(
        db.scalars(
            select(Device).where(
                Device.location_id.in_(places),
                Device.archived_at.is_(None),
                Device.is_active.is_(True),
            )
        )
    )


def check_room(db, probe, before, after, now):
    """Cameras looked at without a break cost the probe; refuse what it cannot carry."""
    added = after - before
    if added <= 0:
        return
    found = room(db, probe, now)
    if found and found["more_guard"] < added:
        raise HTTPException(
            409,
            f"Sonda {probe.name} udźwignie bez przerwy jeszcze {found['more_guard']} "
            f"kamer, a zmiana dodaje {added}. Wybierz oglądanie co wybrany czas.",
        )


def untested(values):
    if not tp.tested(values):
        raise HTTPException(
            422,
            "Kamera musi mieć włączony co najmniej jeden test: ping, port, logowanie "
            "albo pobranie klatki. Inaczej jej awaria nie byłaby zauważona.",
        )


def continuous(values):
    return tp.image_mode(values) == "guard"


def probe_view(db, probe):
    places = served_locations(db, probe)
    main = places[0] if places else None
    return {
        "probe_id": probe.id,
        "name": probe.name,
        "groups": structure(tp.GROUPS),
        "profile": tp.clean(probe.test_profile, full=True),
        "every_choices": list(tp.EVERY_CHOICES),
        "scan_interval_s": main.scan_interval_s if main else 300,
        "quick_interval_s": main.quick_interval_s if main else 10,
        "locations": [{"id": x.id, "name": x.name} for x in places],
        "cameras": len(cameras_of(db, probe)),
    }


@router.get("/probes/{id}/tests")
def probe_tests(id: uuid.UUID, user=Depends(require_operator), db=Depends(get_db)):
    return probe_view(db, active_probe(db, id))


@router.put("/probes/{id}/tests")
def save_probe_tests(
    id: uuid.UUID, body: ProbeTestsInput, user=Depends(require_operator), db=Depends(get_db)
):
    probe = active_probe(db, id)
    now = utc_now()
    profile = tp.clean(chosen(body.profile, tp.SWITCHES), full=True)
    cameras = cameras_of(db, probe)
    before = sum(continuous(tp.effective(probe.test_profile, c.test_profile)[0]) for c in cameras)
    after = 0
    for camera in cameras:
        values = tp.effective(profile, camera.test_profile)[0]
        if not tp.tested(values):
            raise HTTPException(
                422,
                f"Kamera {camera.name} nie miałaby żadnego testu łączności ani obrazu. "
                "Zostaw włączony ping, port, logowanie albo pobranie klatki.",
            )
        after += continuous(values)
    check_room(db, probe, before, after, now)
    old = probe.test_profile
    probe.test_profile = profile
    for place in served_locations(db, probe):
        if body.scan_interval_s is not None and body.scan_interval_s != place.scan_interval_s:
            place.scan_interval_s = body.scan_interval_s
            for device in db.scalars(select(Device).where(Device.location_id == place.id)):
                revise_policy(db, device, body.scan_interval_s, now)
        if body.quick_interval_s is not None:
            place.quick_interval_s = body.quick_interval_s
        place.config_version += 1
    for camera in cameras:
        told(db, camera, now)  # ends alarms of what is no longer checked
    audit(
        db,
        user.username,
        "probe.tests",
        probe.id,
        {
            "from": old,
            "to": profile,
            "scan_s": body.scan_interval_s,
            "quick_s": body.quick_interval_s,
        },
    )
    db.commit()
    return probe_view(db, probe)


def camera(db, id):
    device = db.get(Device, id)
    if device is None or device.archived_at:
        raise HTTPException(404, "Nie znaleziono kamery")
    return device


def own_view(db, item, groups, now=None):
    probe = tp.probe_of(db, item.location_id)
    values, sources = tp.effective(probe.test_profile if probe else None, item.test_profile)
    location = db.get(Location, item.location_id)
    view = {
        "id": item.id,
        "name": item.name,
        "probe": {"id": probe.id, "name": probe.name} if probe else None,
        "groups": structure(groups),
        "values": values,
        "sources": sources,
        "base": tp.effective(probe.test_profile if probe else None)[0],  # "as the probe"
        "own": tp.clean(item.test_profile),
        "every_choices": list(tp.EVERY_CHOICES),
    }
    if isinstance(item, Device):
        trial = item.picture_trial if tp.trial_running(item, now or utc_now()) else None
        view |= {
            "scan_interval_s": item.scan_interval_s,
            "location_scan_interval_s": location.scan_interval_s if location else 300,
            "image_mode": tp.image_mode(values),
            "trial": trial,
        }
    return view


@router.get("/devices/{id}/tests")
def device_tests(id: uuid.UUID, user=Depends(require_operator), db=Depends(get_db)):
    return own_view(db, camera(db, id), tp.CAMERA_GROUPS)


@router.put("/devices/{id}/tests")
def save_device_tests(
    id: uuid.UUID, body: OwnTestsInput, user=Depends(require_operator), db=Depends(get_db)
):
    device = camera(db, id)
    now = utc_now()
    keys = tuple(k for k in tp.SWITCHES if k.split(".")[0] in tp.CAMERA_GROUPS)
    own = chosen(body.own, keys)
    probe = tp.probe_of(db, device.location_id)
    base = probe.test_profile if probe else None
    before, after = tp.effective(base, device.test_profile)[0], tp.effective(base, own)[0]
    untested(after)
    if probe:
        check_room(db, probe, continuous(before), continuous(after), now)
    old = device.test_profile
    device.test_profile = own or None
    if body.scan_interval_s != device.scan_interval_s:
        device.scan_interval_s = body.scan_interval_s
        location = db.get(Location, device.location_id)
        revise_policy(db, device, location.scan_interval_s, now)
    told(db, device, now)
    audit(
        db,
        user.username,
        "device.tests",
        device.id,
        {"from": old, "to": own, "scan_s": body.scan_interval_s},
    )
    db.commit()
    return own_view(db, device, tp.CAMERA_GROUPS)


def recorder(db, id):
    item = db.get(Recorder, id)
    if item is None or item.archived_at:
        raise HTTPException(404, "Nie znaleziono rejestratora")
    return item


@router.get("/recorders/{id}/tests")
def recorder_tests(id: uuid.UUID, user=Depends(require_operator), db=Depends(get_db)):
    return own_view(db, recorder(db, id), ("recorder",))


@router.put("/recorders/{id}/tests")
def save_recorder_tests(
    id: uuid.UUID, body: OwnTestsInput, user=Depends(require_operator), db=Depends(get_db)
):
    item = recorder(db, id)
    keys = tuple(k for k in tp.SWITCHES if k.split(".")[0] == "recorder")
    raw = {k: v for k, v in body.own.items() if k != "picture_every_s"}
    own = chosen(raw, keys)
    old, item.test_profile = item.test_profile, own or None
    audit(db, user.username, "recorder.tests", item.id, {"from": old, "to": own})
    db.commit()
    return own_view(db, item, ("recorder",))


@router.get("/locations/{id}/tests")
def location_tests(id: uuid.UUID, user=Depends(require_operator), db=Depends(get_db)):
    """Every camera and recorder of a place: what is checked, how often, and the last result."""
    location = db.get(Location, id)
    if location is None or location.archived_at:
        raise HTTPException(404, "Nie znaleziono lokalizacji")
    probe = tp.probe_of(db, id)
    base = probe.test_profile if probe else None
    now = utc_now()
    cameras = []
    for device in db.scalars(
        select(Device)
        .where(Device.location_id == id, Device.archived_at.is_(None))
        .order_by(Device.name)
    ):
        values, sources = tp.effective(base, device.test_profile)
        last = db.scalar(
            select(TestLog)
            .where(TestLog.device_id == device.id)
            .order_by(TestLog.tested_at.desc())
            .limit(1)
        )
        cameras.append(
            {
                "id": device.id,
                "name": device.name,
                "is_active": device.is_active,
                "status": device.status,
                "last_tested_at": device.last_tested_at,
                "scan_interval_s": device.scan_interval_s or location.scan_interval_s,
                "own_interval": device.scan_interval_s is not None,
                "values": values,
                "sources": sources,
                "image_mode": tp.image_mode(values),
                "trial": tp.trial_running(device, now),
                "last": None
                if last is None
                else {
                    "at": last.tested_at,
                    "outcome": last.outcome,
                    "ping": last.ping_ok,
                    "port": last.tcp_rtsp_ok,
                    "auth": last.auth_ok,
                    "frame": last.frame_ok,
                    "latency_ms": last.latency_ms,
                },
            }
        )
    recorders = []
    for item in db.scalars(
        select(Recorder).where(Recorder.location_id == id, Recorder.archived_at.is_(None))
    ):
        values, sources = tp.effective(base, item.test_profile)
        recorders.append(
            {
                "id": item.id,
                "name": item.name,
                "last_checked_at": item.last_checked_at,
                "values": values,
                "sources": sources,
            }
        )
    return {
        "location_id": id,
        "probe": {"id": probe.id, "name": probe.name} if probe else None,
        "groups": structure(tp.GROUPS),
        "scan_interval_s": location.scan_interval_s,
        "quick_interval_s": location.quick_interval_s,
        "recorder_every_s": 300,
        "cameras": cameras,
        "recorders": recorders,
    }


@router.post("/devices/{id}/trial", status_code=201)
def start_trial(id: uuid.UUID, user=Depends(require_operator), db=Depends(get_db)):
    """Ten minutes of looking at one camera without a break; what it sees goes only to you."""
    device = camera(db, id)
    if not device.is_active:
        raise HTTPException(409, "Kamera jest wyłączona")
    probe = tp.probe_of(db, device.location_id)
    if probe is None:
        raise HTTPException(409, "Ta lokalizacja nie ma sondy")
    now = utc_now()
    # One trial per probe: the probe's row is held, so two clicks cannot both start one.
    db.scalar(select(Probe).where(Probe.id == probe.id).with_for_update())
    for other in cameras_of(db, probe):
        if other.id != device.id and tp.trial_running(other, now):
            raise HTTPException(409, f"Na tej sondzie trwa już próba kamery {other.name}")
    if not continuous(tp.effective(probe.test_profile, device.test_profile)[0]):
        found = room(db, probe, now)
        if found and found["more_guard"] < 1:
            raise HTTPException(
                409,
                f"Sonda {probe.name} nie udźwignie teraz kolejnej kamery oglądanej bez przerwy. "
                "Spróbuj, gdy będzie mniej obciążona.",
            )
    device.picture_trial = {
        "id": str(uuid.uuid4()),
        "by": user.username,
        "by_id": str(user.id),
        "started_at": now.isoformat(),
        "until": (now + TRIAL).isoformat(),
        "found": [],
    }
    told(db, device, now)
    audit(db, user.username, "device.trial", device.id)
    db.commit()
    return trial_view(db, device)


@router.delete("/devices/{id}/trial")
def stop_trial(id: uuid.UUID, user=Depends(require_operator), db=Depends(get_db)):
    device = camera(db, id)
    now = utc_now()
    if tp.trial_running(device, now):
        device.picture_trial = {**device.picture_trial, "until": now.isoformat()}
        told(db, device, now)
        audit(db, user.username, "device.trial_stop", device.id)
        db.commit()
    return trial_view(db, device)


def trial_view(db, device):
    now = utc_now()
    trial = device.picture_trial or {}
    started = trial.get("started_at")
    latest = (
        db.scalar(
            select(TestLog)
            .where(
                TestLog.device_id == device.id,
                TestLog.tested_at >= tp.datetime.fromisoformat(started),
                TestLog.image_contrast.is_not(None),
            )
            .order_by(TestLog.tested_at.desc())
            .limit(1)
        )
        if started
        else None
    )
    return {
        "device_id": device.id,
        "name": device.name,
        "running": tp.trial_running(device, now),
        "started_at": started,
        "until": trial.get("until"),
        "found": trial.get("found") or [],
        "latest": None
        if latest is None
        else {
            "at": latest.tested_at,
            "outcome": latest.outcome,
            "brightness": latest.image_brightness,
            "contrast": latest.image_contrast,
            "change": latest.image_change,
        },
    }


@router.get("/devices/{id}/trial")
def trial(id: uuid.UUID, user=Depends(require_operator), db=Depends(get_db)):
    return trial_view(db, camera(db, id))
