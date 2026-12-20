"""Alarm projection. Uses kernel facts; never calls or changes probe authentication."""

import uuid
from datetime import datetime, timedelta

from sqlalchemy import func, select

from app.kernel import probe_load, recorder_monitor, test_profile
from app.kernel.events import publish
from app.kernel.models import (
    Device,
    DeviceStatus,
    KernelEvent,
    Location,
    MaintenanceWindow,
    Organization,
    Probe,
    ProbeExtraLocation,
    ProbeOutage,
    Recorder,
    TestLog,
    TestOutcome,
    utc_now,
)
from app.kernel.probe_health import health_issues
from app.kernel.services import audit, served_locations, silence_limit
from app.kernel.services import check_stale_probes as kernel_stale_probes
from app.modules.alarms import picture
from app.modules.alarms.models import AlarmState, Incident, IncidentCause, LocationAlarmSettings

CAUSES = {
    "device_offline": "Kamera nie odpowiada",
    "auth_error": "Odrzucone logowanie RTSP",
    "stream_error": "Nie udało się odebrać obrazu",
    "probe_offline": "Utrata kontaktu z sondą",
    "unknown": "Nie można potwierdzić działania kamery",
    "data_stale": "Brak świeżych pomiarów",
    "probe_conflict": "Konflikt tożsamości sondy",
    "probe_never_seen": "Sonda nie rozpoczęła pracy",
    "probe_health": "Problem działania sondy",
    **recorder_monitor.PROBLEMS,
    "drill": "Próbny alarm",
    "image_covered": "Kamera zakryta lub oślepiona",
    "image_moved": "Kamera obrócona lub przesunięta",
    "image_frozen": "Obraz zamrożony",
    "image_blurry": "Obraz rozmazany",
}
# A drill ends after this long, accepted or not, and never sends reminders.
DRILL_S = 600
DRILL_TEXT = (
    "To tylko próba powiadomień, nic się nie zepsuło. "
    "Przyjmij ją, żeby sprawdzić także przycisk Przyjmuję"
)
# Nothing stops working at once, so one reminder a day is enough and it never becomes urgent.
SLOW = recorder_monitor.WARNINGS | {"image_blurry"}
SLOW_REMINDER_S = 86400
# A camera failure waits this long for the probe's quick repeat before it becomes an alarm.
CONFIRM_S = 60
FAILING = {TestOutcome.OFFLINE, TestOutcome.STREAM_ERROR}
SKIPPED = {TestOutcome.SKIPPED_MAINTENANCE, TestOutcome.SKIPPED_AUTH_FROZEN}
ANSWERED = {TestOutcome.ONLINE, TestOutcome.STREAM_ERROR, TestOutcome.AUTH_ERROR}
# An unclear answer before a failure also confirms it: a hanging camera alternates the two.
CONFIRMING = FAILING | {TestOutcome.UNKNOWN}
# Cameras of a location lost within this window are one fault of the probe's local network.
# It spans a whole test interval, so every camera tested on schedule has a result in it, and
# grows with the number of cameras, as scheduled tests go one after another with a repeat each.
SITE_WINDOW_PER_CAMERA_S = 20
SITE_DETAIL = "cameras_unreachable"
# Reminders double from the first one up to this many times its gap: 30 min, 1 h, 2 h, 4 h.
REMINDER_DOUBLINGS = 3
# Reminders of one location due this close together go out together, as one message.
REMINDER_TOGETHER_S = 900
# A result that reached the central this much after its test was kept by the probe meanwhile.
KEPT_S = 90
STARTED_AT = utc_now()


def alarm_timing(db, location_id, cfg):
    """Resolve per-location alarm timing, falling back to the installation-wide ALARM_* defaults."""
    overrides = db.get(LocationAlarmSettings, location_id)
    return {
        "unknown_samples": (overrides and overrides.unknown_samples) or cfg.unknown_samples,
        "unknown_after_s": (overrides and overrides.unknown_after_s) or cfg.unknown_after_s,
        "stale_intervals": (overrides and overrides.stale_intervals) or cfg.stale_intervals,
    }


def maintenance_until(db, device_id, now=None, *, location_id=None):
    now = now or utc_now()
    if device_id is not None:
        if location_id is None:
            location_id = select(Device.location_id).where(Device.id == device_id).scalar_subquery()
        scope = MaintenanceWindow.covers_device(device_id, location_id)
    elif location_id is not None:
        scope = MaintenanceWindow.location_id == location_id
    else:
        return None
    ends = [
        min(w.ends_at, w.cancelled_at or w.ends_at)
        for w in db.scalars(
            select(MaintenanceWindow).where(
                scope,
                MaintenanceWindow.starts_at <= now,
                MaintenanceWindow.ends_at > now,
            )
        )
        if not w.cancelled_at or w.cancelled_at > now
    ]
    return max(ends, default=None)


def probe_absent(db, probe_id, at, received, timeout_s):
    """A test the probe kept while the central had lost it: the probe's alarm told about it.

    A probe back from an outage sends the tests it kept meanwhile; they open no new alarms.
    Tests sent live (soon after they were taken) always count."""
    if not received or (received - at).total_seconds() < KEPT_S:
        return False
    probe = db.get(Probe, probe_id)
    if not probe:
        return False
    margin = timedelta(seconds=silence_limit(probe, timeout_s))
    return bool(
        db.scalar(
            select(Incident.id).where(
                Incident.probe_id == probe_id,
                Incident.device_id.is_(None),
                Incident.cause == IncidentCause.PROBE_OFFLINE,
                Incident.opened_at <= at + margin,
                Incident.closed_at.is_(None) | (Incident.closed_at >= at),
            )
        )
    )


def kept_failure(db, device, probe, now, context):
    """The camera's latest test was kept through a probe outage: no alarm on its own."""
    last = last_result(db, device.id, now, inclusive=True)
    return bool(last) and probe_absent(
        db, probe.id, last.tested_at, last.received_at, context.settings.probe_offline_after_s
    )


def probe_back_at(db, probe_id):
    """When the central last regained this probe after losing it."""
    return db.scalar(
        select(func.max(Incident.closed_at)).where(
            Incident.probe_id == probe_id,
            Incident.device_id.is_(None),
            Incident.cause == IncidentCause.PROBE_OFFLINE,
        )
    )


def probe_explains(db, probe, location_id, now=None):
    """The alarm of the probe tells about the loss of this location.

    Not while service work silences that alarm where the probe stands and the camera is elsewhere.
    """
    return location_id == probe.location_id or not maintenance_until(
        db, None, now, location_id=probe.location_id
    )


def snapshot(db, incident):
    location = db.get(Location, incident.location_id)
    organization = db.get(Organization, location.organization_id)
    device = db.get(Device, incident.device_id) if incident.device_id else None
    probe = db.get(Probe, incident.probe_id) if incident.probe_id else None
    recorder = db.get(Recorder, incident.recorder_id) if incident.recorder_id else None
    subject = device.name if device else probe.name if probe else "Sonda"
    description = CAUSES[incident.cause.value]
    drill = incident.cause == IncidentCause.DRILL
    if drill:
        subject, description = "Próbny alarm", DRILL_TEXT
    if recorder:
        subject = f"Rejestrator {recorder.name}"
        if incident.detail:
            description += ". " + incident.detail
    site = not device and not recorder and incident.detail == SITE_DETAIL
    if site:
        subject = probe.name if probe else "Sonda"
        description = (
            "Sonda nie widzi żadnej kamery w lokalizacji, choć łączy się z centralą. "
            "To zwykle sieć lokalna sondy: Wi-Fi, przełącznik albo zasilanie kamer"
        )
    places = [location]
    if probe and not device and not recorder and not site and probe.location_id == location.id:
        # A fault of the probe concerns every location that it tests.
        # An old outage does not take the locations added after it.
        since = dict(
            db.execute(
                select(ProbeExtraLocation.location_id, ProbeExtraLocation.created_at).where(
                    ProbeExtraLocation.probe_id == probe.id
                )
            ).all()
        )
        until = incident.closed_at or utc_now()
        served = [
            x for x in served_locations(db, probe) if x.id != location.id and since[x.id] <= until
        ]
        places += served
        if served:
            description += ". Dotyczy też: " + ", ".join(x.name for x in served)
    tested_at = (device or None) and device.last_tested_at
    if recorder:
        tested_at = recorder.last_checked_at
    return {
        "subject": subject,
        "recorder_id": str(recorder.id) if recorder else None,
        "incident_id": str(incident.id),
        "organization": organization.name,
        "location": location.name,
        "location_id": str(location.id),
        "location_ids": [str(x.id) for x in places],
        "device_id": str(device.id) if device else None,
        "device": device.name if device else None,
        "probe": probe.name if probe else None,
        "cause": incident.cause.value,
        "description": description,
        "opened_at": incident.opened_at.isoformat(),
        "timezone": location.timezone_name,
        "severity": incident.severity,
        "detail": None if recorder or site or drill else incident.detail,
        "drill": drill,
        "last_success_at": device.last_success_at.isoformat()
        if device and device.last_success_at
        else None,
        "last_tested_at": tested_at.isoformat() if tested_at else None,
        "device_status": device.status.value if device else None,
        "data_stale": bool(
            device
            and (
                not device.last_tested_at
                or (utc_now() - device.last_tested_at).total_seconds()
                > 2 * (device.scan_interval_s or location.scan_interval_s)
            )
        ),
        "closed_at": incident.closed_at.isoformat() if incident.closed_at else None,
        "closed_kind": incident.closed_kind,
        "path": f"/#/incidents/{incident.id}",
    }


def acknowledge(db, incident, actor):
    """Somebody is on it: reminders stop. The panel and the Telegram bot share this."""
    incident.acknowledged_at = utc_now()
    incident.acknowledged_by = actor
    audit(db, actor, "incident.ack", incident.id)
    # A drill stays open after it is accepted: messages still held (initial hold, delay,
    # maintenance, a retry after a passing error) must still go, or the result would hide them.


def start_drill(db, location, actor, now=None):
    """A test alarm of one location, sent along the real path: grouping is skipped, but each
    person's channels, delay, quiet hours and pause apply as to a probe alarm there.
    Returns None when a drill of this location still lasts."""
    now = now or utc_now()
    if db.scalar(
        select(Incident.id).where(
            Incident.location_id == location.id,
            Incident.cause == IncidentCause.DRILL,
            Incident.closed_at.is_(None),
        )
    ):
        return None
    incident = Incident(
        location_id=location.id,
        cause=IncidentCause.DRILL,
        opened_at=now,
        last_observed_at=now,
        detail="Wysłał: " + actor,
        severity="critical",
    )
    db.add(incident)
    db.flush()
    audit(db, actor, "incident.drill", incident.id, {"location_id": str(location.id)})
    publish(db, "alarm.opened.v1", str(incident.id), snapshot(db, incident))
    return incident


def mute(db, incident, minutes, actor):
    incident.muted_until = utc_now() + timedelta(minutes=minutes) if minutes else None
    if not minutes:
        publish(db, "alarm.resumed.v1", str(incident.id), {"incident_id": str(incident.id)})
    audit(db, actor, "incident.mute", incident.id, {"minutes": minutes})


def close(db, incident, now, kind="recovered"):
    if incident.closed_at:
        return
    incident.closed_at = max(incident.opened_at, now)
    incident.closed_kind = kind
    incident.last_observed_at = max(incident.last_observed_at, now)
    publish(db, "alarm.closed.v1", str(incident.id), snapshot(db, incident))


def open_alarm(
    db,
    location_id,
    cause,
    now,
    device_id=None,
    probe_id=None,
    detail=None,
    recorder_id=None,
    channel=None,
    site=False,
):
    selector = (
        site_selector(location_id)
        if site
        else (Incident.recorder_id == recorder_id) & (Incident.channel == channel)
        if recorder_id
        else Incident.device_id == device_id
        if device_id
        else ((Incident.probe_id == probe_id) & Incident.device_id.is_(None))
    )
    incident = db.scalar(
        select(Incident).where(selector, Incident.cause == cause, Incident.closed_at.is_(None))
    )
    if incident:
        incident.last_observed_at = max(incident.last_observed_at, now)
        incident.detail = detail or incident.detail
        return incident
    incident = Incident(
        location_id=location_id,
        device_id=device_id,
        probe_id=probe_id,
        recorder_id=recorder_id,
        channel=channel,
        cause=cause,
        opened_at=now,
        last_observed_at=now,
        detail=detail,
        severity="warning" if cause in {IncidentCause.PROBE_HEALTH, *SLOW} else "critical",
    )
    db.add(incident)
    db.flush()
    publish(db, "alarm.opened.v1", str(incident.id), snapshot(db, incident))
    return incident


def site_selector(location_id):
    """A location that lost all its cameras at once: one alarm instead of one per camera."""
    return (
        (Incident.location_id == location_id)
        & Incident.device_id.is_(None)
        & Incident.recorder_id.is_(None)
        & (Incident.detail == SITE_DETAIL)
    )


def site_incident(db, location_id, cause=IncidentCause.DEVICE_OFFLINE):
    return db.scalar(
        select(Incident).where(
            site_selector(location_id), Incident.cause == cause, Incident.closed_at.is_(None)
        )
    )


def last_result(db, device_id, before, *, inclusive=False):
    moment = TestLog.tested_at <= before if inclusive else TestLog.tested_at < before
    return db.scalar(
        select(TestLog)
        .where(TestLog.device_id == device_id, moment, TestLog.outcome.not_in(SKIPPED))
        .order_by(TestLog.tested_at.desc(), TestLog.id.desc())
        .limit(1)
    )


def site_cameras(db, location_id, at):
    return [
        d
        for d in db.scalars(
            select(Device).where(
                Device.location_id == location_id,
                Device.archived_at.is_(None),
                Device.is_active.is_(True),
                Device.auth_suspended_at.is_(None),
            )
        )
        if not maintenance_until(db, d.id, at, location_id=d.location_id)
    ]


def site_window(db, location_id, cameras):
    interval = db.get(Location, location_id).scan_interval_s
    return interval + CONFIRM_S + SITE_WINDOW_PER_CAMERA_S * len(cameras)


def site_lost_since(db, device, at):
    """The probe sees no camera of the location: at least two went offline within the window,
    none answers, and the rest were failing already. Returns when it began."""
    cameras = site_cameras(db, device.location_id, at)
    if len(cameras) < 2:
        return None
    window = site_window(db, device.location_id, cameras)
    start, fresh = at, 0
    for camera in cameras:
        last = last_result(db, camera.id, at, inclusive=True)
        if not last:
            continue  # Never tested yet.
        age = (at - last.tested_at).total_seconds()
        if last.outcome == TestOutcome.ONLINE:
            # A camera tested less often than the location still counts as working until
            # its own next test is due.
            own = camera.scan_interval_s or 0
            if age <= max(window, own + CONFIRM_S + SITE_WINDOW_PER_CAMERA_S * len(cameras)):
                return None
            continue
        if age > window:
            continue  # Failing for long: says nothing about the network now.
        if last.outcome == TestOutcome.UNKNOWN:
            continue  # Unclear: says nothing about the network now.
        if last.outcome != TestOutcome.OFFLINE:
            return None  # The camera answered, only its picture or login failed.
        fresh += 1
        start = min(start, last.tested_at)
    return start if fresh >= 2 else None


def site_suspect(db, device, start, at):
    """Another camera here went offline as well and none has answered since: the site check
    may still gather the whole location, so a camera alarm waits, at most one window."""
    cameras = site_cameras(db, device.location_id, at)
    if len(cameras) < 2:
        return False
    window = site_window(db, device.location_id, cameras)
    if (at - start).total_seconds() > window:
        return False
    suspect = False
    for camera in cameras:
        if camera.id == device.id:
            continue
        last = last_result(db, camera.id, at, inclusive=True)
        if not last:
            continue
        if last.tested_at >= start and last.outcome in ANSWERED:
            return False
        if last.outcome == TestOutcome.OFFLINE and (at - last.tested_at).total_seconds() <= window:
            suspect = True
    return suspect


def failure_start(db, device, at, interval, outcome):
    """A failure counts once the probe saw it twice in a row; returns when it began."""
    before = last_result(db, device.id, at)
    if (
        before
        and before.outcome in CONFIRMING
        and (at - before.tested_at).total_seconds() <= 2 * interval + CONFIRM_S
    ):
        # A different failure confirms trouble, but this kind of it begins now.
        return before.tested_at if before.outcome == outcome else at
    return None


def observed(db, event, context):
    data = event.payload
    device = db.get(Device, uuid.UUID(data["device_id"]))
    if not device or device.archived_at or not device.is_active:
        return
    at = datetime.fromisoformat(data["tested_at"])
    state = db.get(AlarmState, device.id)
    if state is None:
        state = AlarmState(device_id=device.id, unknown_count=0)
        db.add(state)
    if state.last_event_at and at <= state.last_event_at:
        return
    state.last_event_at = at
    if maintenance_until(db, device.id, at, location_id=device.location_id):
        return
    cfg = context.config()
    timing = alarm_timing(db, device.location_id, cfg)
    outcome = data["outcome"]
    if outcome != "online" and probe_absent(
        db,
        uuid.UUID(data["probe_id"]),
        at,
        event.occurred_at,
        context.settings.probe_offline_after_s,
    ):
        return
    if outcome == "unknown":
        state.unknown_count += 1
        state.unknown_since = state.unknown_since or at
        if (
            state.unknown_count < timing["unknown_samples"]
            and (at - state.unknown_since).total_seconds() < timing["unknown_after_s"]
        ):
            return
    else:
        state.unknown_count = 0
        state.unknown_since = None
    cause = {
        "offline": IncidentCause.DEVICE_OFFLINE,
        "auth_error": IncidentCause.AUTH_ERROR,
        "stream_error": IncidentCause.STREAM_ERROR,
        "unknown": IncidentCause.UNKNOWN,
    }.get(outcome)
    probe_id = uuid.UUID(data["probe_id"])
    site = site_incident(db, device.location_id)
    if site and outcome in {"online", "stream_error", "auth_error"} and at >= site.opened_at:
        close(db, site, at)  # The probe reaches a camera again.
        site = None
    if outcome == "offline" and site:
        site.last_observed_at = max(site.last_observed_at, at)
        return
    opened = at
    standing = outcome in {"offline", "stream_error"} and db.scalar(
        select(Incident.id).where(
            Incident.device_id == device.id, Incident.cause == cause, Incident.closed_at.is_(None)
        )
    )
    if outcome in {"offline", "stream_error"} and not standing:
        location = db.get(Location, device.location_id)
        interval = device.scan_interval_s or location.scan_interval_s
        start = failure_start(db, device, at, interval, outcome)
        if start is None:
            return  # One failed test: the probe repeats it within seconds.
        opened = start
    if outcome == "offline":
        lost = site_lost_since(db, device, at)
        if lost:
            open_alarm(
                db,
                device.location_id,
                cause,
                lost,
                probe_id=probe_id,
                detail=SITE_DETAIL,
                site=True,
            )
            # Camera alarms opened a moment earlier, not announced yet, belong to the same fault.
            window = site_window(db, device.location_id, site_cameras(db, device.location_id, at))
            for incident in db.scalars(
                select(Incident)
                .join(Device, Device.id == Incident.device_id)
                .where(
                    Device.location_id == device.location_id,
                    Incident.cause == cause,
                    Incident.closed_at.is_(None),
                    Incident.opened_at >= lost - timedelta(seconds=window),
                    Incident.notification_sent_at.is_(None),
                )
            ):
                close(db, incident, max(at, incident.opened_at), "changed")
            return
        # The hold counts from when this camera began failing, not from its latest repeat.
        began = (
            device.status_changed_at
            if device.status == DeviceStatus.OFFLINE and device.status_changed_at
            else opened
        )
        if not standing and site_suspect(db, device, min(began, opened), at):
            return  # Possibly the whole location: the site check decides first.
    for incident in db.scalars(
        select(Incident).where(
            Incident.device_id == device.id,
            Incident.closed_at.is_(None),
            Incident.cause.not_in(picture.PICTURE),  # the picture report decides those
        )
    ):
        if outcome == "online":
            location = db.get(Location, device.location_id)
            max_age = timing["stale_intervals"] * (
                device.scan_interval_s or location.scan_interval_s
            )
            if at >= incident.opened_at and (utc_now() - at).total_seconds() <= max_age:
                close(db, incident, at)
        elif cause and incident.cause != cause and outcome != "unknown":
            close(db, incident, at, "changed")
    if cause:
        open_alarm(db, device.location_id, cause, opened, device.id, probe_id)
    if outcome == "online":
        picture.observed(db, device, data, at, probe_id)


def recorder_observed(db, event, context):
    recorder = db.get(Recorder, uuid.UUID(event.payload["recorder_id"]))
    if recorder and not recorder.archived_at and recorder.last_checked_at:
        now = utc_now()
        judge_recorder(db, recorder, now, recorder_monitor.assess(db, recorder, now))


def judge_recorder(db, recorder, now, found):
    """Open and close alarms of one recorder according to what is known for certain."""
    if recorder_monitor.in_maintenance(db, recorder.location_id, now):
        return
    watched = {row.channel for row in recorder_monitor.channels_of(db, recorder) if row.watched}
    for incident in db.scalars(
        select(Incident).where(Incident.recorder_id == recorder.id, Incident.closed_at.is_(None))
    ):
        verdict = found.get((incident.cause.value, incident.channel), "unknown")
        if incident.channel is not None and incident.channel not in watched:
            close(db, incident, now, "disabled")
        elif verdict is None:
            close(db, incident, now)
        elif verdict is False:
            close(db, incident, now, "changed")
    db.flush()
    whole = {
        cause.value
        for cause in db.scalars(
            select(Incident.cause).where(
                Incident.recorder_id == recorder.id,
                Incident.channel.is_(None),
                Incident.closed_at.is_(None),
            )
        )
    }
    for (cause, channel), text in found.items():
        # While the alarm of the whole recorder stays open, its channels are not told again.
        if text and (channel is None or cause not in whole):
            open_alarm(
                db,
                recorder.location_id,
                IncidentCause(cause),
                now,
                detail=text,
                recorder_id=recorder.id,
                channel=channel,
            )


def sweep_recorders(db, by_location, now):
    """The probe works but brings nothing about the recorder, or its monitoring was turned off."""
    for recorder in db.scalars(select(Recorder).where(Recorder.archived_at.is_(None))):
        if not recorder.username or not recorder.password_encrypted:
            for incident in db.scalars(
                select(Incident).where(
                    Incident.recorder_id == recorder.id, Incident.closed_at.is_(None)
                )
            ):
                close(db, incident, now, "disabled")
            continue
        probe = by_location.get(recorder.location_id)
        # A probe that has just come back, like a server that has just started, needs time
        # for the first reading.
        back = STARTED_AT
        if probe:
            ended = db.scalar(
                select(func.max(ProbeOutage.ended_at)).where(ProbeOutage.probe_id == probe.id)
            )
            added = db.scalar(
                select(ProbeExtraLocation.created_at).where(
                    ProbeExtraLocation.location_id == recorder.location_id
                )
            )
            back = max(x for x in (back, probe.activated_at, ended, added) if x)
        if (
            probe
            and probe.status == "online"
            and probe.activated_at
            and not probe.draining_at
            and recorder_monitor.stale(recorder, now, since=back)
        ):
            text = "Sonda nie przekazuje odczytów z rejestratora"
            judge_recorder(db, recorder, now, {("recorder_no_data", None): text})


def archived(db, event, context):
    model = {
        "devices": Incident.device_id,
        "probes": Incident.probe_id,
        "recorders": Incident.recorder_id,
    }.get(event.payload["kind"])
    if model is None:
        return
    at = datetime.fromisoformat(event.payload["at"])
    item_id = uuid.UUID(event.payload["id"])
    query = select(Incident).where(
        model == item_id, Incident.closed_at.is_(None), Incident.opened_at <= at
    )
    if event.payload["kind"] == "probes":
        query = query.where(Incident.device_id.is_(None))
    elif event.payload["kind"] == "devices":
        state = db.get(AlarmState, item_id)
        if state and (state.last_event_at is None or state.last_event_at <= at):
            state.last_event_at = at
            state.unknown_since = None
            state.unknown_count = 0
    for incident in db.scalars(query):
        close(db, incident, at, "archived")


def check_stale_probes(db, timeout_s, now=None):
    """Mark silent probes and open or close their alarms."""
    now = now or utc_now()
    kernel_stale_probes(db, timeout_s, now)
    db.flush()
    for probe in db.scalars(
        select(Probe).where(
            Probe.archived_at.is_(None),
            Probe.location_id.is_not(None),
            Probe.activated_at.is_not(None),
        )
    ):
        if (
            probe.status == "offline"
            and not probe.token_revoked
            and not maintenance_until(db, None, now, location_id=probe.location_id)
        ):
            # The same limit that marked the probe offline, and never later than now.
            detected_at = min(
                now, probe.last_seen_at + timedelta(seconds=silence_limit(probe, timeout_s))
            )
            service_end = maintenance_until(db, None, detected_at, location_id=probe.location_id)
            open_alarm(
                db,
                probe.location_id,
                IncidentCause.PROBE_OFFLINE,
                max(detected_at, service_end or detected_at),
                probe_id=probe.id,
            )
        if probe.status == "online":
            for incident in db.scalars(
                select(Incident).where(
                    Incident.probe_id == probe.id,
                    Incident.device_id.is_(None),
                    Incident.closed_at.is_(None),
                    Incident.cause.in_(
                        [IncidentCause.PROBE_OFFLINE, IncidentCause.PROBE_NEVER_SEEN]
                    ),
                )
            ):
                close(db, incident, now)


def site_recent(db, location_id, now, interval):
    """An open site alarm, or one closed within a test interval, explains a camera still offline."""
    return db.scalar(
        select(Incident.id).where(
            site_selector(location_id),
            (Incident.closed_at.is_(None))
            | (Incident.closed_at >= now - timedelta(seconds=interval)),
        )
    )


def sweep(context, now=None):
    now = now or utc_now()
    cfg = context.config()
    with context.sessions() as db:
        check_stale_probes(db, context.settings.probe_offline_after_s, now)
        test_profile.end_trials(db, now)
        probes = list(db.scalars(select(Probe).where(Probe.archived_at.is_(None))))
        by_location = {p.location_id: p for p in probes if p.location_id and p.is_primary}
        standing = {p.id: p for p in by_location.values()}
        for row in db.scalars(select(ProbeExtraLocation)):
            if row.probe_id in standing:
                by_location.setdefault(row.location_id, standing[row.probe_id])
        for probe in probes:
            if not probe.location_id or maintenance_until(
                db, None, now, location_id=probe.location_id
            ):
                continue
            conditions = {
                IncidentCause.PROBE_CONFLICT: probe.status == "conflict",
                IncidentCause.PROBE_NEVER_SEEN: probe.activated_at is not None
                and not probe.last_seen_at
                and not probe.token_revoked
                and (now - probe.created_at).total_seconds() > cfg.first_probe_grace_s,
            }
            issues = health_issues(probe.system_health, cfg.min_disk_mb, cfg.max_queue)
            if probe.status == "online":  # 1.19.0: a lasting overload, from the minute samples
                window = probe_load.ALARM_WINDOW + probe_load.LATE + timedelta(minutes=5)
                rows = probe_load.recent(db, probe.id, now, window)
                held = set()
                for detail in db.scalars(
                    select(Incident.detail).where(
                        Incident.probe_id == probe.id,
                        Incident.device_id.is_(None),
                        Incident.cause == IncidentCause.PROBE_HEALTH,
                        Incident.closed_at.is_(None),
                    )
                ):
                    held |= set((detail or "").split(","))
                found = probe_load.load_issues(rows, now, held)
                issues += [x for x in found if x not in issues]
            conditions[IncidentCause.PROBE_HEALTH] = bool(issues) and probe.status == "online"
            for cause, active in conditions.items():
                if active:
                    open_alarm(
                        db,
                        probe.location_id,
                        cause,
                        now,
                        probe_id=probe.id,
                        detail=",".join(issues) if cause == IncidentCause.PROBE_HEALTH else None,
                    )
                else:
                    for incident in db.scalars(
                        select(Incident).where(
                            Incident.probe_id == probe.id,
                            Incident.device_id.is_(None),
                            Incident.cause == cause,
                            Incident.closed_at.is_(None),
                        )
                    ):
                        close(
                            db,
                            incident,
                            now,
                            "recovered" if probe.status == "online" else "changed",
                        )
        for device in db.scalars(select(Device).where(Device.archived_at.is_(None))):
            if not device.is_active:
                for incident in db.scalars(
                    select(Incident).where(
                        Incident.device_id == device.id, Incident.closed_at.is_(None)
                    )
                ):
                    close(db, incident, now, "disabled")
                continue
            if device.auth_suspended_at or maintenance_until(
                db, device.id, now, location_id=device.location_id
            ):
                continue
            probe = by_location.get(device.location_id)
            if (
                probe
                and probe.status in {"offline", "conflict", "revoked"}
                and probe_explains(db, probe, device.location_id, now)
            ):
                # A site alarm explains loss of visibility.
                continue
            if probe and not probe.activated_at:
                # Prepared but not yet deployed: monitoring has not started for this location.
                continue
            location = db.get(Location, device.location_id)
            timing = alarm_timing(db, device.location_id, cfg)
            reference = device.last_tested_at or device.created_at
            for window in db.scalars(
                select(MaintenanceWindow).where(
                    MaintenanceWindow.covers_device(device.id, device.location_id)
                )
            ):
                end = min(window.ends_at, window.cancelled_at or window.ends_at)
                if window.starts_at < end <= now:
                    reference = max(reference, end)
            back = probe_back_at(db, probe.id) if probe else None
            if back and back <= now:
                reference = max(reference, back)  # Tests restart once the probe is back.
            interval = device.scan_interval_s or location.scan_interval_s
            stale_after = timing["stale_intervals"] * interval
            if (now - reference).total_seconds() > stale_after:
                open_alarm(
                    db,
                    device.location_id,
                    IncidentCause.DATA_STALE,
                    reference + timedelta(seconds=stale_after),
                    device.id,
                    probe.id if probe else None,
                )
            state = db.get(AlarmState, device.id)
            if (
                device.status == "unknown"
                and state
                and state.unknown_since
                # One unknown answer waits for the next scheduled test before it becomes an alarm.
                and (now - state.unknown_since).total_seconds()
                >= timing["unknown_after_s"] + interval
            ):
                open_alarm(
                    db,
                    device.location_id,
                    IncidentCause.UNKNOWN,
                    state.unknown_since,
                    device.id,
                    probe.id if probe else None,
                )
            failing = {
                "offline": IncidentCause.DEVICE_OFFLINE,
                "stream_error": IncidentCause.STREAM_ERROR,
            }.get(device.status.value)
            if (
                failing
                and not db.scalar(
                    select(Incident.id).where(
                        Incident.device_id == device.id,
                        Incident.cause == failing,
                        Incident.closed_at.is_(None),
                    )
                )
                and device.last_tested_at
                and (now - device.last_tested_at).total_seconds() >= CONFIRM_S
                and not (probe and kept_failure(db, device, probe, now, context))
                and not site_recent(db, device.location_id, now, interval)
                and not (
                    failing == IncidentCause.DEVICE_OFFLINE
                    and site_suspect(
                        db, device, device.status_changed_at or device.last_tested_at, now
                    )
                )
            ):
                # The quick repeat never came: the failure stands on its own.
                open_alarm(
                    db,
                    device.location_id,
                    failing,
                    device.status_changed_at or device.last_tested_at,
                    device.id,
                    probe.id if probe else None,
                )
        for site in db.scalars(
            select(Incident).where(
                Incident.detail == SITE_DETAIL,
                Incident.device_id.is_(None),
                Incident.recorder_id.is_(None),
                Incident.closed_at.is_(None),
            )
        ):
            # Cameras switched off, archived or answering again end the site alarm.
            cameras = site_cameras(db, site.location_id, now)
            if not any(c.status == DeviceStatus.OFFLINE for c in cameras):
                answered = any(c.status == DeviceStatus.ONLINE for c in cameras)
                close(db, site, now, "recovered" if answered else "changed")
        sweep_recorders(db, by_location, now)
        db.flush()
        waiting = []
        for incident in db.scalars(select(Incident).where(Incident.closed_at.is_(None))):
            announced = db.scalar(
                select(func.min(KernelEvent.occurred_at)).where(
                    KernelEvent.topic == "alarm.opened.v1",
                    KernelEvent.subject_id == str(incident.id),
                )
            )
            if not announced:
                publish(db, "alarm.opened.v1", str(incident.id), snapshot(db, incident))
                db.flush()
                announced = now
            if incident.cause == IncidentCause.DRILL:
                if (now - incident.opened_at).total_seconds() >= DRILL_S:
                    close(
                        db,
                        incident,
                        now,
                        "drill_done" if incident.acknowledged_at else "drill_over",
                    )
                continue  # A drill never reminds.
            if incident.acknowledged_at or (incident.muted_until and incident.muted_until > now):
                continue
            if maintenance_until(db, incident.device_id, now, location_id=incident.location_id):
                continue
            waiting.append((incident, reminder_due(incident, announced, cfg), announced))
        # One due reminder brings the others of its location due soon, so they come as one.
        together = timedelta(seconds=REMINDER_TOGETHER_S)
        places = {i.location_id for i, due, _ in waiting if now >= due}
        for incident, due, announced in waiting:
            slow = incident.cause.value in SLOW
            pulled = (
                not slow
                and incident.notification_sent_at
                and incident.location_id in places
                and due - now <= together
            )
            if now >= due or pulled:
                remind(db, incident, now, cfg, announced)
        db.commit()


def reminder_due(incident, announced, cfg):
    """When the next reminder is due. The first counts from when the alarm went out, not from
    the start of the fault, which may lie far back (a probe sending what it kept)."""
    if incident.next_reminder_at:
        return incident.next_reminder_at
    since = incident.notification_sent_at or max(announced, incident.opened_at)
    return since + reminder_gap(incident, cfg)


def reminder_gap(incident, cfg):
    if incident.cause.value in SLOW:
        return timedelta(seconds=SLOW_REMINDER_S)
    doublings = min(incident.reminder_count, REMINDER_DOUBLINGS)
    return timedelta(seconds=cfg.remind_after_s * 2**doublings)


def remind(db, incident, now, cfg, announced):
    slow = incident.cause.value in SLOW
    incident.reminder_count += 1
    incident.next_reminder_at = now + reminder_gap(incident, cfg)
    body = snapshot(db, incident)
    body["reminder_number"] = incident.reminder_count
    # Urgent counts from when people were told, not from a start that may lie far back.
    since = incident.notification_sent_at or max(announced, incident.opened_at)
    age = (now - since).total_seconds()
    body["escalated"] = not slow and age >= cfg.escalate_after_s
    if body["escalated"]:
        body["severity"] = "critical"
    publish(db, "alarm.reminder.v1", str(incident.id), body)
