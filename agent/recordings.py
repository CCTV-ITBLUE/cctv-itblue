"""Is the recorder really recording? Read-only checks of a BCS Point recorder (Uniview LAPI).

Nothing is kept: one frame of a recording is decoded in a separate process and thrown away.
"""

import json
import time
from datetime import date, timedelta
from urllib.parse import urlsplit, urlunsplit

import httpx

from agent.diagnostics import frame, tcp

BODY_LIMIT = 512 * 1024
ANSWER_S = 10  # one answer, also when it comes byte by byte
COVERAGE_S = 30
BUDGET_S = 60  # for the recordings of all channels together
PAGE = 100  # a recorder may cut its answer here
CLIP_S = 30
MONTHS_BACK = 13
IDLE = 2


class LapiError(ValueError):
    def __init__(self, state, status=None):
        super().__init__(state)
        self.state = state
        self.status = status


class Lapi:
    def __init__(self, client, device_url, task):
        self.client = client
        self.origin = urlsplit(device_url)
        self.auth = httpx.DigestAuth(task["username"], task["password"])
        self.rejected = False

    def get(self, path, query=""):
        """Data of one resource. After a refused login nothing more is asked."""
        if self.rejected:
            raise LapiError("onvif_auth")
        until = time.monotonic() + ANSWER_S
        url = urlunsplit((self.origin.scheme, self.origin.netloc, "/LAPI/V1.0/" + path, query, ""))
        status = None
        try:
            with self.client.stream("GET", url, auth=self.auth) as response:
                status = response.status_code
                if status in {401, 403}:
                    self.rejected = status == 401
                    raise LapiError("onvif_auth", status)
                response.raise_for_status()
                body = bytearray()
                for chunk in response.iter_bytes():
                    if time.monotonic() > until or len(body) + len(chunk) > BODY_LIMIT:
                        raise LapiError("onvif_response", status)
                    body.extend(chunk)
            envelope = json.loads(body)["Response"]
            if envelope.get("ResponseCode") != 0 or envelope.get("StatusCode") != 0:
                raise LapiError("onvif_response", status)
            data = envelope["Data"]
        except LapiError:
            raise
        except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as exc:
            raise LapiError("onvif_response", status) from exc
        if not isinstance(data, dict):
            raise LapiError("onvif_response", status)
        return data


def rows(data, name):
    """A list that the recorder may leave out when there is nothing to show."""
    value = data.get(name)
    if value is None and data.get("Nums", data.get("Num")) == 0:
        return []
    if not isinstance(value, list):
        raise LapiError("onvif_response", 200)
    return [row for row in value if isinstance(row, dict)]


def whole(value):
    return value if type(value) is int and value >= 0 else None


def read_channels(lapi):
    found = []
    for row in rows(lapi.get("Channels/System/ChannelDetailInfos"), "DetailInfos")[:128]:
        number, status = whole(row.get("ID")), row.get("Status")
        if number is None or status == IDLE:
            continue  # No camera was ever assigned to this channel.
        address = row.get("AddressInfo")
        address = address.get("Address") if isinstance(address, dict) else None
        found.append(
            {
                "id": number,
                "name": plain(row.get("Name")).strip()[:100],
                "address": address.strip()[:128] if isinstance(address, str) else "",
                "online": {0: False, 1: True}.get(status),
                "recording": None,
                "searched": False,
                "last_recording_age_s": None,
            }
        )
    return found


def segments(lapi, channel, begin, end):
    """Recordings of the main stream, oldest first, also when one answer does not hold them all."""
    found, since = [], int(begin)
    for _ in range(20):
        data = lapi.get(
            f"Channels/{channel}/Media/Video/Streams/0/Records", f"Begin={since}&End={int(end)}"
        )
        page = [
            (start, stop)
            for row in rows(data, "RecordInfos")
            if (start := whole(row.get("Begin"))) is not None
            and (stop := whole(row.get("End"))) is not None
            and start < stop
        ]
        found += page
        last = max((stop for _, stop in page), default=0)
        if len(page) < PAGE or last <= since or last >= end:
            return sorted(set(found))
        since = last
    raise LapiError("onvif_response", 200)  # Unusually many: better "unknown" than an old answer.


def coverage(lapi, channel, today, stopping=lambda: False):
    """The oldest day with recordings and the number of empty days after it."""
    days, year, month = {}, today.year, today.month
    until = time.monotonic() + COVERAGE_S
    for back in range(MONTHS_BACK):
        if stopping() or time.monotonic() > until:
            raise LapiError("onvif_timeout")  # Half of the calendar would be a false answer.
        data = lapi.get(
            f"Channels/{channel}/Media/Video/Streams/Records/DailyDistribution",
            f"Year={year}&Month={month}",
        )
        states = data.get("DailyStatuses")
        if states is None and data.get("Nums") == 0:
            states = []
        if not isinstance(states, list):
            raise LapiError("onvif_response", 200)
        for number, state in enumerate(states[:31], 1):
            try:
                day = date(year, month, number)
            except ValueError:
                break
            if day <= today:
                days[day] = state in (1, 2)
        if back and not any(state in (1, 2) for state in states):
            break
        year, month = (year, month - 1) if month > 1 else (year - 1, 12)
    recorded = [day for day, used in days.items() if used]
    if not recorded:
        return {"oldest_day": None, "missing_days": 0}
    oldest = min(recorded)
    missing = sum(
        not days.get(oldest + timedelta(days=n), False) for n in range((today - oldest).days)
    )
    return {"oldest_day": oldest.isoformat(), "missing_days": missing}


def play(lapi, task, channel, clips, now):
    """Take a moment recorded a minute ago or earlier and see whether it gives a picture."""
    moment = next(
        (
            (max(start, stop - CLIP_S), stop)
            for start, stop in ((start, min(stop, int(now) - 60)) for start, stop in clips[::-1])
            if stop - start >= 5
        ),
        None,
    )
    if moment is None:
        return "no_recording"
    data = lapi.get(
        f"Channels/{channel}/Media/Video/Streams/RecordURL", f"Begin={moment[0]}&End={moment[1]}"
    )
    stream = replay_stream(task, data.get("URL"))
    if not tcp(stream["ip_address"], stream["rtsp_port"]):
        return "unavailable"
    return "ok" if frame(stream) else "failed"


def replay_stream(task, url):
    """Only the port and path come from the answer; the password goes to the saved address."""
    try:
        if not isinstance(url, str) or len(url) > 1024 or any(not 32 < ord(c) < 127 for c in url):
            raise ValueError("Invalid playback URL")
        parsed = urlsplit(url)
        if parsed.scheme != "rtsp" or not parsed.hostname or not parsed.path.startswith("/"):
            raise ValueError("Invalid playback URL")
        if "/replay/" not in parsed.path.lower() + "/":
            raise ValueError("A live picture would prove nothing about recordings")
        port = parsed.port or 554
    except ValueError as exc:
        raise LapiError("onvif_response", 200) from exc
    return {
        "ip_address": task["ip_address"],
        "rtsp_port": port,
        "rtsp_path": parsed.path + (f"?{parsed.query}" if parsed.query else ""),
        "username": task["username"],
        "password": task["password"],
    }


def read_recordings(lapi, task, report, stopping=lambda: False):
    """Adds channels, the clock and, when the central asks, one channel's playback test."""

    def step(label, work):
        try:
            result = work()
        except LapiError as exc:
            entry = {"operation": label, "state": exc.state, "http_status": exc.status}
            report["checks"].append(entry)
            return None
        report["checks"].append({"operation": label, "state": "ok"})
        return result

    clock = step("BCS: zegar", lambda: whole(lapi.get("System/Time").get("DeviceTime")))
    if clock:
        report["clock_skew_s"] = round(clock - time.time())
    skew = report.get("clock_skew_s", 0)
    channels = step("BCS: kanały", lambda: read_channels(lapi))
    if channels is None:
        return
    report["channels"] = channels
    states = {row["id"]: row["status_code"] for row in report.get("channel_statuses") or []}
    for channel in channels:
        channel["recording"] = {0: False, 1: True}.get(states.get(channel["id"]))

    window, tested = task.get("window_s", 7200), task.get("playback_channel")
    deadline, failure, clips = time.monotonic() + BUDGET_S, None, None
    # The channel to be played goes first, so a slow recorder cannot put its test off forever.
    for channel in sorted(channels, key=lambda row: row["id"] != tested):
        if stopping() or time.monotonic() > deadline:
            break
        now = time.time() + skew
        try:
            found = segments(lapi, channel["id"], now - window, now)
        except LapiError as exc:
            failure = exc
            continue
        channel["searched"] = True
        if found:
            channel["last_recording_age_s"] = max(0, round(now - max(stop for _, stop in found)))
        if channel["id"] == tested:
            clips = found
    entry = {"operation": "BCS: lista nagrań", "state": failure.state if failure else "ok"}
    if failure:
        entry["http_status"] = failure.status
    report["checks"].append(entry)

    if tested is None or stopping():
        return
    if clips is None:
        report["playback"] = {"channel": tested, "outcome": "unavailable"}
        return
    outcome = step(
        "BCS: próba odtworzenia", lambda: play(lapi, task, tested, clips, time.time() + skew)
    )
    report["playback"] = {"channel": tested, "outcome": outcome or "unavailable"}
    if task.get("today") and not stopping():
        days = step(
            "BCS: dni z nagraniami",
            lambda: coverage(lapi, tested, date.fromisoformat(task["today"]), stopping),
        )
        if days is not None:
            report["coverage"] = {"channel": tested, **days}


def plain(value):
    """A broken character from the device must not stop the report or the screen."""
    return str(value or "").encode("utf-8", "ignore").decode("utf-8")


DISKS = {
    0: "brak dysku",
    1: "niesformatowany",
    2: "formatowanie",
    3: "sprawny",
    4: "sprawny",
    5: "błąd",
    7: "odłączony",
}


def recorder_view(task, inspection, at, before=None):
    """Fields for the probe's screen, chosen one by one: never an account or a password."""
    checks = {row["operation"]: row["state"] for row in inspection.get("checks", [])}
    state = checks.get("GetDeviceInformation", "unknown")
    channels = inspection.get("channels")
    fresh = 86400 if task.get("recording_mode") == "motion" else 900

    def recording(channel):
        age = channel["last_recording_age_s"]
        if channel["searched"]:
            return age is not None and (channel["recording"] is True or age <= fresh)
        return channel["recording"]

    states = {c["id"]: recording(c) for c in channels or []}
    disks = [d for d in inspection.get("disks") or [] if d["status_code"] != 0]
    codes = [d["status_code"] for d in disks]
    worst = next((c for c in codes if c not in (3, 4)), codes[0] if codes else None)
    played = inspection.get("playback")
    before = before or {}
    return {
        "name": plain(task.get("name"))[:60],
        "location": plain(task.get("location"))[:60],
        "address": str(task["ip_address"]),
        "at": at,
        "state": state,
        "channels": len(states),
        "recording": sum(value is True for value in states.values()),
        "stopped": [
            (c["name"] or f"kanał {c['id']}")[:40]
            for c in channels or []
            if states[c["id"]] is False
        ],
        "unread": channels is None,
        "disk_ok": None if worst is None else worst in (3, 4),
        "disk": "brak danych"
        if worst is None
        else DISKS.get(worst, f"stan {worst}") + (f" ({len(disks)})" if len(disks) > 1 else ""),
        "playback": {"at": at, **played} if played else before.get("playback"),
    }
