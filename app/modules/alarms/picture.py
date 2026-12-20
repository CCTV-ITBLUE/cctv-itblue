"""Picture alarms: a covered, turned or frozen camera (told by the probe within seconds) and a
blurred one (judged here against the camera's own normal sharpness of the last week).

A covered picture at an hour when this camera was dark on earlier days is a light switched off,
not sabotage, and opens nothing.
"""

import statistics
import uuid
from datetime import datetime, timedelta

from sqlalchemy import select

from app.kernel.models import TestLog
from app.modules.alarms.models import Incident, IncidentCause

TOLD = {
    "covered": IncidentCause.IMAGE_COVERED,
    "moved": IncidentCause.IMAGE_MOVED,
    "frozen": IncidentCause.IMAGE_FROZEN,
}
PICTURE = {*TOLD.values(), IncidentCause.IMAGE_BLURRY}
URGENT = {IncidentCause.IMAGE_COVERED.value, IncidentCause.IMAGE_MOVED.value}
LEARN = timedelta(days=7)
NORM = timedelta(days=7)
BLURRY = 0.4  # of the normal sharpness, three results in a row
SHARP_AGAIN = 0.6
IN_A_ROW = 3
DARK = 10  # contrast of a dark picture, as the probe counts it
FLAT = 5
SAME_HOUR = timedelta(minutes=60)
DARK_DAYS = 2  # earlier days dark at this hour make a dark picture normal


def service():
    from app.modules.alarms import service

    return service


def moment(value):
    return datetime.fromisoformat(value) if value else None


def open_picture(db, device):
    return list(
        db.scalars(
            select(Incident).where(
                Incident.device_id == device.id,
                Incident.cause.in_(PICTURE),
                Incident.closed_at.is_(None),
            )
        )
    )


def usually_dark(db, device, at):
    """This camera's picture was dark around this hour on earlier days (lights off at night)."""
    days = set()
    for tested_at, contrast in db.execute(
        select(TestLog.tested_at, TestLog.image_contrast).where(
            TestLog.device_id == device.id,
            TestLog.tested_at >= at - timedelta(days=8),
            TestLog.tested_at < at - timedelta(hours=20),
            TestLog.image_contrast.is_not(None),
        )
    ):
        if contrast >= DARK:
            continue
        shift = (at - tested_at) % timedelta(days=1)
        if min(shift, timedelta(days=1) - shift) <= SAME_HOUR:
            days.add(tested_at.date())
    return len(days) >= DARK_DAYS


def observed(db, device, data, at, probe_id):
    """One online result of a camera; its picture report decides the picture alarms."""
    svc = service()
    standing = open_picture(db, device)
    if data.get("image_mode", device.image_mode) == "off":
        for incident in standing:
            svc.close(db, incident, at, "changed")
        return
    image = data.get("image")
    if not image:
        return  # A probe before 1.7.0 or no fresh picture: nothing is known, nothing changes.
    state = image.get("state")
    watched = moment(image.get("watched_since"))
    if state in TOLD and not (state == "covered" and usually_dark(db, device, at)):
        cause = TOLD[state]
        since = min(moment(image.get("since")) or at, at)
        for incident in standing:
            if incident.cause in TOLD.values() and incident.cause != cause:
                svc.close(db, incident, at, "changed")
        svc.open_alarm(db, device.location_id, cause, since, device.id, probe_id)
    elif state in {"ok", "covered"}:  # covered here: a dark hour that is normal for it
        for incident in standing:
            if incident.cause == IncidentCause.IMAGE_MOVED:
                # Back in place only when the probe remembers the place from before the move.
                if state == "ok" and watched and watched <= incident.opened_at:
                    svc.close(db, incident, at)
            elif incident.cause in TOLD.values():
                svc.close(db, incident, at)
    if state == "ok":
        blurred(db, device, at, probe_id, image.get("night"), standing)


def blurred(db, device, at, probe_id, night, standing):
    svc = service()
    begin = max(at - NORM, device.image_learn_from or at - NORM)
    night_rule = TestLog.image_night.is_(None) if night is None else TestLog.image_night == night
    rows = list(
        db.execute(
            select(TestLog.tested_at, TestLog.image_sharpness)
            .where(
                TestLog.device_id == device.id,
                TestLog.tested_at >= begin,
                TestLog.tested_at <= at,
                TestLog.image_sharpness.is_not(None),
                TestLog.image_contrast >= FLAT,
                night_rule,
            )
            .order_by(TestLog.tested_at.desc())
        )
    )
    first = db.scalar(
        select(TestLog.tested_at)
        .where(
            TestLog.device_id == device.id,
            TestLog.image_sharpness.is_not(None),
            TestLog.tested_at
            >= (device.image_learn_from or datetime.min.replace(tzinfo=at.tzinfo)),
        )
        .order_by(TestLog.tested_at)
        .limit(1)
    )
    open_one = next((x for x in standing if x.cause == IncidentCause.IMAGE_BLURRY), None)
    if first is None or at - first < LEARN or len(rows) < 2 * IN_A_ROW:
        return  # Still learning what is normal for this camera.
    normal = statistics.median(value for _, value in rows)
    latest = rows[:IN_A_ROW]
    if normal <= 0:
        return
    if open_one is None and all(value < BLURRY * normal for _, value in latest):
        svc.open_alarm(
            db, device.location_id, IncidentCause.IMAGE_BLURRY, latest[-1][0], device.id, probe_id
        )
    elif open_one is not None and latest[0][1] >= SHARP_AGAIN * normal:
        svc.close(db, open_one, at)


def changed(db, event, context):
    """The camera's picture mode was switched or its picture learned again from the panel."""
    from app.kernel.models import Device

    data = event.payload
    device = db.get(Device, uuid.UUID(data["device_id"]))
    if device is None:
        return
    at = datetime.fromisoformat(data["at"])
    for incident in open_picture(db, device):
        relearned = data.get("relearn") and incident.cause in {
            IncidentCause.IMAGE_MOVED,
            IncidentCause.IMAGE_BLURRY,
        }
        if device.image_mode == "off" or relearned:
            service().close(db, incident, at, "changed")
