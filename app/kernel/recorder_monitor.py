"""What is known about a recorder: is it recording, are the disks healthy, do recordings play.

Facts come from the probe. A missing answer stays "unknown": it neither opens nor closes an alarm.
"""

import re
from datetime import date, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select

from app.kernel.models import Device, Location, MaintenanceWindow, RecorderChannel

MONITOR_INTERVAL = timedelta(minutes=5)
STALE_AFTER = timedelta(minutes=30)
GAP = {"continuous": timedelta(minutes=15), "motion": timedelta(hours=24)}
WINDOW = {"continuous": timedelta(hours=2), "motion": timedelta(hours=26)}
PLAYBACK_EVERY = timedelta(hours=6)
PLAYBACK_AGAIN = timedelta(minutes=30)  # after a failure, so one bad moment is not an alarm
MANY = 3  # more channels than this at once make one alarm of the whole recorder

PROBLEMS = {
    "recorder_offline": "Brak połączenia z rejestratorem",
    "recorder_auth": "Rejestrator odrzucił logowanie",
    "recorder_no_data": "Nie można sprawdzić nagrywania",
    "not_recorded": "Obraz nie jest nagrywany",
    "playback_failed": "Nagrań nie da się odtworzyć",
    "disk_failed": "Problem z dyskiem rejestratora",
    "disk_smart": "Dysk rejestratora zgłasza ostrzeżenie SMART",
    "retention_short": "Nagrania sięgają krócej, niż ustawiono",
}
WARNINGS = {"recorder_no_data", "disk_smart", "retention_short"}

DISK_FAULTS = {
    0: "brak dysku",
    1: "niesformatowany",
    2: "w trakcie formatowania",
    5: "błąd dysku",
    7: "odłączony",
}
SMART_OK = {"ok", "good", "normal", "healthy", "pass", "passed", "no error", "dobry", "sprawny"}
SMART_BAD = re.compile(
    r"\b(bad|fail\w*|error|abnormal|warn\w*|critical|caution|damaged|uszkodz\w*|awaria|zły)\b"
)


def smart_bad(text):
    """Only words are judged; the meaning of makers' numeric codes is not documented."""
    text = (text or "").strip().lower()
    if text in SMART_OK or re.match(r"no\b|brak\b", text):
        return False
    return bool(SMART_BAD.search(text))


def device_state(inspection):
    checks = (inspection or {}).get("checks", [])
    found = next((x for x in checks if x["operation"] == "GetDeviceInformation"), {})
    return {
        "ok": "online",
        "onvif_auth": "auth_error",
        "onvif_transport": "unreachable",
        "onvif_timeout": "unreachable",
    }.get(found.get("state"), "unknown")


def channels_of(db, recorder):
    return list(
        db.scalars(
            select(RecorderChannel)
            .where(RecorderChannel.recorder_id == recorder.id)
            .order_by(RecorderChannel.channel)
        )
    )


def in_maintenance(db, location_id, now):
    return any(
        not window.cancelled_at or window.cancelled_at > now
        for window in db.scalars(
            select(MaintenanceWindow).where(
                MaintenanceWindow.location_id == location_id,
                MaintenanceWindow.starts_at <= now,
                MaintenanceWindow.ends_at > now,
            )
        )
    )


def playback_due(db, recorder, now):
    """The channel whose recording waits longest for a playback test, if any is due."""

    def due_at(row):
        if row.playback_at is None:
            return now - timedelta(days=3650)
        return row.playback_at + (PLAYBACK_AGAIN if row.playback_failures else PLAYBACK_EVERY)

    reported = (recorder.last_inspection or {}).get("channels") or []
    present = {item["id"] for item in reported}
    due = [
        row
        for row in channels_of(db, recorder)
        if row.watched and row.channel in present and due_at(row) <= now
    ]
    return min(due, key=lambda row: (due_at(row), row.channel)).channel if due else None


def link_cameras(db, recorder, rows):
    """Match by address; what an operator chose by hand stays."""
    cameras = {}
    for device in db.scalars(
        select(Device).where(
            Device.location_id == recorder.location_id, Device.archived_at.is_(None)
        )
    ):
        cameras.setdefault(device.ip_address, []).append(device.id)
    used = [row.address for row in rows]
    for row in rows:
        if row.linked_by_hand or not row.address:
            continue
        match = cameras.get(row.address, [])
        row.device_id = match[0] if len(match) == 1 and used.count(row.address) == 1 else None


def record(db, recorder, inspection, now):
    """Remember one reading of the recorder."""
    state = device_state(inspection)
    long_silence = stale(recorder, now)
    recorder.last_checked_at = now
    recorder.last_inspection = inspection
    if state != "online":
        recorder.failed_checks += 1
    # After a power cut it needs a moment to record again; the outage has its own alarm.
    # One lost reading is not a power cut: excusing it would hide a channel behind a poor link.
    if long_silence or (state != "online" and recorder.failed_checks >= 2):
        for row in channels_of(db, recorder):
            row.excused_at = now
    if state != "online":
        return
    recorder.failed_checks = 0
    rows = {row.channel: row for row in channels_of(db, recorder)}
    reported = inspection.get("channels")
    if reported is not None:
        for item in reported:
            row = rows.get(item["id"])
            if row is None:
                row = rows[item["id"]] = RecorderChannel(
                    recorder_id=recorder.id,
                    channel=item["id"],
                    watched=True,
                    linked_by_hand=False,
                    playback_failures=0,
                    created_at=now,
                )
                db.add(row)
            row.name, row.address = item["name"], item["address"]
            row.online = item["online"]
            age, status = item["last_recording_age_s"], item["recording"]
            if item["searched"]:
                # The list of recordings is the proof. A status alone may say "recording"
                # while nothing reaches the disk.
                gap = GAP[recorder.recording_mode].total_seconds()
                row.recording = age is not None and (status is True or age <= gap)
                if age is not None:
                    at = now - timedelta(seconds=age)
                    row.recorded_at = max(row.recorded_at or at, at)
            elif status is False and recorder.recording_mode == "motion":
                row.recording = None  # Waiting for motion looks the same as a fault.
            else:
                row.recording = status
                if status:
                    row.recorded_at = now
        present = {item["id"] for item in reported}
        for number, row in rows.items():
            if number not in present:  # Its camera was removed from the recorder.
                row.online, row.recording = False, False
                row.playback_at = row.playback_state = row.oldest_day = row.missing_days = None
                row.playback_failures = 0
        link_cameras(db, recorder, list(rows.values()))
    else:
        for row in rows.values():
            row.online = row.recording = None
    excuse(db, recorder, rows.values(), now)

    played = inspection.get("playback")
    if played and (row := rows.get(played["channel"])):
        row.playback_at, row.playback_state = now, played["outcome"]
        if played["outcome"] == "ok":
            row.playback_failures, recorder.playback_ok_at = 0, now
        elif played["outcome"] == "failed":
            row.playback_failures += 1
        # Without a new answer the old one would pretend that the archive keeps growing.
        row.oldest_day = row.missing_days = None
    days = inspection.get("coverage")
    if days and (row := rows.get(days["channel"])):
        oldest = days["oldest_day"]
        row.oldest_day = date.fromisoformat(oldest) if oldest else None
        row.missing_days = days["missing_days"]

    disks = inspection.get("disks")
    if disks is not None:
        recorder.disks_seen = sorted({*present_disks(disks), *(recorder.disks_seen or [])})
    watched = [row for row in rows.values() if row.watched]
    complete = (
        # An account without the right to see disks must not hide a later loss of the channels.
        (disks is not None or not recorder.disks_seen)
        and reported is not None
        and (not watched or any(row.recording is not None for row in watched))
    )
    if complete:
        recorder.data_ok_at, recorder.data_failures = now, 0
    else:
        recorder.data_failures += 1


def camera_off(db, row):
    """The camera has its own alarm."""
    camera = db.get(Device, row.device_id) if row.device_id else None
    return bool(camera and camera.is_active and camera.status.value in {"offline", "stream_error"})


def excuse(db, recorder, rows, now):
    """A camera that is off, or planned service, explains the gap: its time does not count."""
    service = in_maintenance(db, recorder.location_id, now)
    for row in rows:
        if service or camera_off(db, row):
            row.excused_at = now


def channel_state(row, recorder, now):
    if not row.watched:
        return "unwatched"
    if device_state(recorder.last_inspection) != "online" or row.recording is None:
        return "unknown"
    if row.recording:
        return "recording"
    since = max(x for x in (row.recorded_at, row.excused_at, row.created_at) if x)
    return "stopped" if now - since > GAP[recorder.recording_mode] else "quiet"


def label(db, row):
    camera = db.get(Device, row.device_id) if row.device_id else None
    return camera.name if camera else row.name or f"Kanał {row.channel}"


def assess(db, recorder, now):
    """Problems of the parts still checked at this recorder (etap 10: tests chosen on the probe)."""
    from app.kernel import test_profile

    found = judged(db, recorder, now)
    values, _ = test_profile.for_item(db, recorder)
    off = test_profile.recorder_causes(values)
    # A part turned off is ruled out (None), so its open alarm ends instead of hanging on.
    return {key: None if key[0] in off else text for key, text in found.items()}


def judged(db, recorder, now):
    """{(cause, channel): text} for problems, None where a problem is ruled out.

    False means the problem is now told by another alarm. A key left out is unknown.
    """
    state = device_state(recorder.last_inspection)
    offline, refused = ("recorder_offline", None), ("recorder_auth", None)
    blind = ("recorder_no_data", None)
    if state == "unreachable":
        address = f"Adres {recorder.ip_address} nie odpowiada"
        return (
            {offline: address, refused: False, blind: False} if recorder.failed_checks >= 2 else {}
        )
    if state == "auth_error":
        text = "Sprawdź konto i hasło rejestratora"
        return {refused: text, offline: None, blind: False} if recorder.failed_checks >= 2 else {}
    if state != "online":
        return {blind: "Rejestrator odpowiada niezrozumiale"} if recorder.failed_checks >= 3 else {}
    found = {offline: None, refused: None}
    inspection = recorder.last_inspection or {}
    lost = recorder.data_ok_at and recorder.data_failures >= 3
    found[blind] = "Rejestrator przestał podawać stan nagrywania lub dysków" if lost else None

    zone = ZoneInfo(db.get(Location, recorder.location_id).timezone_name)
    rows = [row for row in channels_of(db, recorder) if row.watched]
    reported = inspection.get("channels")
    present = {item["id"] for item in reported or []}
    if reported is None:  # The list was not read this time.
        present = {row.channel for row in rows}

    def gather(cause, verdicts, summary):
        """One alarm per channel, or one for the whole recorder when many fail together.

        A verdict is the fault, False (works), None (unknown) or "" (another alarm tells it).
        """
        bad = {row.channel: text for row, text in verdicts if text}
        known = {row: text for row, text in verdicts if text is not None}
        many = len(bad) > MANY
        for row, text in known.items():
            found[cause, row.channel] = False if many or text == "" else text or None
        if many:
            found[cause, None] = f"{summary}: {len(bad)} z {len(rows)}"
        # With so few left unknown, what remains is told channel by channel.
        elif known and len(bad) + len(rows) - len(known) <= MANY:
            found[cause, None] = False if bad or "" in known.values() else None

    def recording(row):
        current = channel_state(row, recorder, now)
        if current == "unknown":
            return None
        if current != "stopped":
            if current == "recording":
                return False
            return "" if camera_off(db, row) else None
        last = (
            f"ostatnie nagranie {row.recorded_at.astimezone(zone):%d.%m.%Y %H:%M}"
            if row.recorded_at
            else "nie znaleziono nagrań"
        )
        lost = ", rejestrator nie widzi kamery" if row.online is False else ""
        return f"{label(db, row)}: {last}{lost}"

    def playback(row):
        if row.playback_state == "ok":
            return False
        if row.channel not in present:
            return ""
        # Never played anything yet: perhaps this model needs another method, so no alarm.
        if row.playback_failures >= 2 and recorder.playback_ok_at:
            return f"{label(db, row)}: zapis jest na liście, ale nie daje obrazu"
        return None

    gather("not_recorded", [(r, recording(r)) for r in rows], "Kanały bez nagrywania")
    gather("playback_failed", [(r, playback(r)) for r in rows], "Kanały bez odtwarzania")

    disks = inspection.get("disks")
    if disks is not None:
        found["disk_failed", None] = disk_text(recorder, disks, inspection.get("other_storage"))
        smart = [d for d in disks if d.get("smart_status")]
        if smart:
            bad = [
                f"dysk {d['id']}: {d['smart_status']}"
                for d in smart
                if smart_bad(d["smart_status"])
            ]
            found["disk_smart", None] = "; ".join(bad) or None
    if recorder.min_days is None:
        found["retention_short", None] = None
    else:
        today = now.astimezone(zone).date()
        days = {row: (today - row.oldest_day).days for row in rows if row.oldest_day}
        # The oldest day is overwritten daily, so one day less is not a fault yet.
        short = [row for row in days if days[row] < recorder.min_days - 1]
        if short:
            worst = min(short, key=days.get)
            found["retention_short", None] = (
                f"{label(db, worst)}: {days[worst]} z {recorder.min_days} dni"
                + (f" (kanałów poniżej: {len(short)})" if len(short) > 1 else "")
            )
        elif (
            days
            and min(days.values()) >= recorder.min_days
            and all(row in days for row in rows if row.channel in present)
        ):
            found["retention_short", None] = None
    return found


def present_disks(disks):
    return sorted(d["id"] for d in disks if d["total_mb"] and d["status_code"] not in (None, 0))


def disk_text(recorder, disks, other_storage):
    states = {d["id"]: d["status_code"] for d in disks}
    bad = [
        f"dysk {number}: {DISK_FAULTS[state]}"
        for number, state in states.items()
        if state in DISK_FAULTS and state != 0
    ]
    bad += [
        f"dysk {number}: zniknął z rejestratora"
        for number in recorder.disks_seen or []
        if states.get(number, 0) == 0
    ]
    if not bad and not other_storage and all(state == 0 for state in states.values()):
        bad = ["rejestrator nie widzi żadnego dysku"]
    return "; ".join(bad) or None


def check_every(recorder):
    """A refused password is not tried every five minutes: recorders lock such accounts."""
    checks = (recorder.last_inspection or {}).get("checks", [])
    refused = recorder.failed_checks >= 2 and device_state(recorder.last_inspection) == "auth_error"
    # The same account may pass ONVIF and still be refused by the maker's own interface.
    partly = recorder.data_failures >= 2 and any(x.get("http_status") == 401 for x in checks)
    return timedelta(hours=1) if refused or partly else MONITOR_INTERVAL


def stale(recorder, now, *, since=None):
    """No reading for too long; `since` is when the probe was last able to start working."""
    if not recorder.last_checked_at:
        return False
    last = max(recorder.last_checked_at, since or recorder.last_checked_at)
    return now - last > STALE_AFTER + check_every(recorder)


def forget(db, recorder):
    """Another device under this entry: what was learned about the old one is not valid."""
    for row in channels_of(db, recorder):
        db.delete(row)
    recorder.disks_seen = recorder.playback_ok_at = recorder.data_ok_at = None
    recorder.failed_checks = recorder.data_failures = 0
