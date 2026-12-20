"""Picture alarms: a covered, turned or frozen camera (told by the probe within seconds) and a
blurred one (judged here against the camera's own normal sharpness of the last week).

A covered picture at an hour when this camera was dark on earlier days is a light switched off,
not sabotage, and opens nothing. Neither does a dark "covered" picture of a camera watched for
less than two days (no history yet to tell a night from a cover), nor an old result replayed
after a probe outage.
"""

import statistics
import uuid
from datetime import datetime, timedelta

from sqlalchemy import select

from app.kernel.models import TestLog, utc_now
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
HISTORY = timedelta(days=2)
DIM = 40  # brightness of a dark picture (0-255)
FRESH = timedelta(minutes=10)  # an older "covered" or "moved" is history, not an alarm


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


def covered_spans(db, device, since):
    return [
        (opened, closed)
        for opened, closed in db.execute(
            select(Incident.opened_at, Incident.closed_at).where(
                Incident.device_id == device.id,
                Incident.cause == IncidentCause.IMAGE_COVERED,
                (Incident.closed_at.is_(None)) | (Incident.closed_at >= since),
            )
        )
    ]


def usually_dark(db, device, at):
    """This camera's picture was dark around this hour on earlier days (lights off at night).

    Pictures taken while the camera was reported covered do not count: a long cover must not
    teach the system that darkness is normal."""
    days = set()
    spans = covered_spans(db, device, at - timedelta(days=8))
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
        if any(
            opened <= tested_at and (closed is None or tested_at <= closed)
            for opened, closed in spans
        ):
            continue
        shift = (at - tested_at) % timedelta(days=1)
        if min(shift, timedelta(days=1) - shift) <= SAME_HOUR:
            days.add(tested_at.date())
    return len(days) >= DARK_DAYS


def normal_darkness(db, device, image, at):
    if image.get("state") != "covered":
        return False
    young = not db.scalar(
        select(TestLog.tested_at)
        .where(
            TestLog.device_id == device.id,
            TestLog.image_contrast.is_not(None),
            TestLog.tested_at <= at - HISTORY,
        )
        .limit(1)
    )
    dim = (image.get("brightness") or 0) < DIM
    return (young and dim) or usually_dark(db, device, at)


TRIAL_TOPIC = "picture.trial.v1"


def trial_seen(db, device, state, at, trial):
    """During a sabotage trial a change of the picture is told only to whoever started it."""
    from app.kernel.events import publish

    found = list(trial.get("found") or [])
    last = found[-1]["kind"] if found else "ok"
    if state == last or (state == "ok" and not found):
        return
    found.append({"kind": state, "at": at.isoformat()})
    device.picture_trial = {**(device.picture_trial or trial), "found": found[-50:]}
    if state in TOLD:
        publish(
            db,
            TRIAL_TOPIC,
            str(device.id),
            {
                "trial_id": trial.get("id"),
                "owner_id": trial.get("by_id"),
                "device_id": str(device.id),
                "location_id": str(device.location_id),
                "camera": device.name,
                "kind": state,
                "at": at.isoformat(),
                "started_at": trial.get("started_at"),
            },
        )


def observed(db, device, data, at, probe_id):
    """One online result of a camera; its picture report decides the picture alarms."""
    svc = service()
    standing = open_picture(db, device)
    kinds = data.get("picture_kinds")  # None: told by a central before 1.21.0, every kind
    trial = data.get("trial")
    if data.get("image_mode", device.image_mode) == "off":
        for incident in standing:
            svc.close(db, incident, at, "changed")
        return
    if kinds is not None:
        # A kind turned off ends its alarm; nothing of it opens again.
        for incident in [x for x in standing if x.cause.value.removeprefix("image_") not in kinds]:
            svc.close(db, incident, at, "changed")
            standing.remove(incident)
    image = data.get("image")
    if not image:
        return  # A probe before 1.7.0 or no fresh picture: nothing is known, nothing changes.
    state = image.get("state")
    watched = moment(image.get("watched_since"))
    if trial:
        # A trial is a test, not an outage: no alarm for everybody and nothing in the SLA.
        if state in TOLD or state == "ok":
            trial_seen(db, device, state, at, trial)
        if state != "ok" or not standing:
            return  # a good picture still ends a real alarm opened before the trial
    if state in TOLD and kinds is not None and state not in kinds:
        return
    if state in TOLD and normal_darkness(db, device, image, at):
        return  # lights off: nothing opens, and a cover already reported stays open
    if state in TOLD:
        if utc_now() - at > FRESH and not any(x.cause == TOLD[state] for x in standing):
            return  # replayed after an outage: the camera's later results tell the present
        cause = TOLD[state]
        since = min(moment(image.get("since")) or at, at)
        for incident in standing:
            if incident.cause in TOLD.values() and incident.cause != cause:
                svc.close(db, incident, at, "changed")
        svc.open_alarm(db, device.location_id, cause, since, device.id, probe_id)
    elif state == "ok":
        for incident in standing:
            if incident.cause == IncidentCause.IMAGE_MOVED:
                # Back in place only when the probe remembers the place from before the move.
                if state == "ok" and watched and watched <= incident.opened_at:
                    svc.close(db, incident, at)
            elif incident.cause in TOLD.values():
                svc.close(db, incident, at)
    if state == "ok" and (kinds is None or "blurry" in kinds):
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
    from app.kernel import test_profile

    values, _ = test_profile.for_item(db, device)
    kinds = test_profile.picture_kinds(values)
    for incident in open_picture(db, device):
        relearned = data.get("relearn") and incident.cause in {
            IncidentCause.IMAGE_MOVED,
            IncidentCause.IMAGE_BLURRY,
        }
        if not kinds or incident.cause.value.removeprefix("image_") not in kinds or relearned:
            service().close(db, incident, at, "changed")
