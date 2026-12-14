"""From one reading of a recorder to its alarms, as the probe, the central and the panel see it."""

import json
import time
from datetime import date, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest
from sqlalchemy import select

from agent import recordings
from app.kernel import recorder_monitor as monitor
from app.kernel.models import (
    Device,
    KernelEvent,
    Probe,
    ProbeOutage,
    Recorder,
    RecorderChannel,
    utc_now,
)
from app.modules.alarms import service
from app.modules.alarms.models import Incident

TASK = {"ip_address": "192.0.2.150", "username": "nvr-user", "password": "nvr-test-password"}


@pytest.fixture
def nvr(fleet):
    fleet.recorder = fleet.client.post(
        "/api/v1/recorders",
        json={
            "location_id": fleet.location,
            "name": "Biuro",
            "ip_address": "192.0.2.150",
            "username": "nvr-user",
            "password": "nvr-test-password",
        },
    ).json()["id"]
    with fleet.sessions() as db:
        fleet.camera = str(db.scalar(select(Device.id)))
        fleet.camera_ip = db.scalar(select(Device.ip_address))
    return fleet


def source(number=1, recording=True, age=60, **changes):
    return {
        "id": number,
        "name": f"K{number}",
        "address": "",
        "online": True,
        "recording": recording,
        "searched": True,
        "last_recording_age_s": age,
        **changes,
    }


def reading(*channels, disks=((1, 3),), state="ok", smart=None, **extra):
    return {
        "checks": [{"operation": "GetDeviceInformation", "state": state, "http_status": None}],
        "recordings": [],
        "channels": list(channels),
        "disks": [
            {"id": n, "total_mb": 4000, "free_mb": 0, "status_code": s, "smart_status": smart}
            for n, s in disks
        ],
        **extra,
    }


def check(nvr, inspection, at=None):
    """Store a reading and let the alarms module judge it; returns the open alarms."""
    at = at or utc_now()
    with nvr.sessions() as db:
        recorder = db.scalar(select(Recorder))
        monitor.record(db, recorder, inspection, at)
        db.flush()
        service.judge_recorder(db, recorder, at, monitor.assess(db, recorder, at))
        db.commit()
    return alarms(nvr)


def alarms(nvr):
    with nvr.sessions() as db:
        rows = db.scalars(select(Incident).where(Incident.closed_at.is_(None)))
        return {(x.cause.value, x.channel): x.detail for x in rows if x.recorder_id}


def closed_kinds(nvr):
    with nvr.sessions() as db:
        rows = db.scalars(select(Incident).where(Incident.closed_at.is_not(None)))
        return [x.closed_kind for x in rows]


def test_channel_without_recording_opens_and_closes_one_alarm(nvr):
    start = utc_now() - timedelta(hours=1)
    assert check(nvr, reading(source()), start) == {}
    later = start + timedelta(minutes=10)
    assert check(nvr, reading(source(recording=False, age=660)), later) == {}
    later = start + timedelta(minutes=20)
    found = check(nvr, reading(source(recording=False, age=1260)), later)
    assert (
        list(found) == [("not_recorded", 1)] and "K1: ostatnie nagranie" in found["not_recorded", 1]
    )
    entry = nvr.client.get("/api/v1/incidents?state=open").json()[0]
    assert entry["subject"] == "Rejestrator Biuro" and entry["device"] is None
    assert entry["description"].startswith("Obraz nie jest nagrywany. K1")
    # A reading without an answer about this channel proves nothing.
    silent = reading(source(recording=None, age=None, searched=False))
    assert check(nvr, silent, later + timedelta(minutes=5)) == found
    assert check(nvr, reading(source()), later + timedelta(minutes=10)) == {}
    assert closed_kinds(nvr) == ["recovered"]


def test_list_of_recordings_is_enough_when_the_recorder_gives_no_status(nvr):
    start = utc_now() - timedelta(hours=1)
    check(nvr, reading(source(recording=None, age=30)), start)
    found = check(nvr, reading(source(recording=None, age=None)), start + timedelta(minutes=20))
    assert list(found) == [("not_recorded", 1)]


def test_recording_on_motion_waits_a_day(nvr):
    with nvr.sessions() as db:
        db.scalar(select(Recorder)).recording_mode = "motion"
        db.commit()
    start = utc_now() - timedelta(days=3)
    found = {}
    for half_hour in range(0, 50):
        assert found == {}
        at = start + timedelta(minutes=30 * half_hour)
        age = 60 + 1800 * half_hour
        found = check(nvr, reading(source(recording=False, age=age)), at)
    assert list(found) == [("not_recorded", 1)]
    # One new clip ends the alarm although nothing is being recorded at this very moment.
    assert check(nvr, reading(source(recording=False, age=60)), start + timedelta(hours=25)) == {}


def test_camera_that_is_off_is_not_reported_twice(nvr):
    start = utc_now() - timedelta(hours=3)
    check(nvr, reading(source(address=nvr.camera_ip)), start)
    with nvr.sessions() as db:
        assert str(db.scalar(select(RecorderChannel.device_id))) == nvr.camera
        db.scalar(select(Device)).status = "offline"
        db.commit()
    dead = source(recording=False, age=3600, address=nvr.camera_ip, online=False)
    assert check(nvr, reading(dead), start + timedelta(hours=1)) == {}
    with nvr.sessions() as db:
        db.scalar(select(Device)).status = "online"
        db.commit()
    assert check(nvr, reading(dead), start + timedelta(hours=1, minutes=10)) == {}
    found = check(nvr, reading(dead), start + timedelta(hours=1, minutes=20))
    assert "rejestrator nie widzi kamery" in found["not_recorded", 1]


def test_many_channels_make_one_alarm(nvr):
    start = utc_now() - timedelta(hours=2)
    numbers = range(1, 7)
    check(nvr, reading(*[source(n) for n in numbers]), start)
    stopped = [source(n, recording=False, age=None) for n in numbers]
    found = check(nvr, reading(*stopped), start + timedelta(minutes=30))
    assert found == {("not_recorded", None): "Kanały bez nagrywania: 6 z 6"}
    partly = [source(n, recording=n > 2, age=60 if n > 2 else None) for n in numbers]
    found = check(nvr, reading(*partly), start + timedelta(minutes=35))
    assert set(found) == {("not_recorded", 1), ("not_recorded", 2)}
    assert closed_kinds(nvr) == ["changed"]


def test_channel_removed_from_the_recorder_and_channel_not_watched(nvr):
    start = utc_now() - timedelta(hours=2)
    check(nvr, reading(source(1), source(2)), start)
    found = check(nvr, reading(source(1)), start + timedelta(minutes=30))
    assert set(found) == {("not_recorded", 2)}
    url = f"/api/v1/recorders/{nvr.recorder}/channels/2"
    assert nvr.client.put(url, json={"watched": False}).status_code == 200
    assert check(nvr, reading(source(1)), start + timedelta(minutes=35)) == {}
    assert closed_kinds(nvr) == ["disabled"]


def test_disk_states(nvr):
    start = utc_now() - timedelta(hours=1)
    assert check(nvr, reading(source(), disks=((1, 3), (2, 4), (3, 0))), start) == {}
    found = check(nvr, reading(source(), disks=((1, 5), (2, 3), (3, 0))))
    assert found == {("disk_failed", None): "dysk 1: błąd dysku"}
    found = check(nvr, reading(source(), disks=((1, 3), (2, 0), (3, 0))))
    assert found == {("disk_failed", None): "dysk 2: zniknął z rejestratora"}
    nvr.client.post(f"/api/v1/recorders/{nvr.recorder}/accept-disks")
    assert check(nvr, reading(source(), disks=((1, 3), (2, 0), (3, 0)))) == {}
    found = check(nvr, reading(source(), disks=((1, 3),), smart="Failure"))
    assert found == {("disk_smart", None): "dysk 1: Failure"}
    # Silence about SMART is not recovery, a good word is.
    assert check(nvr, reading(source(), disks=((1, 3),))) == found
    assert check(nvr, reading(source(), disks=((1, 3),), smart="Healthy")) == {}


def test_recorder_without_any_disk(nvr):
    assert list(check(nvr, reading(source(), disks=()))) == [("disk_failed", None)]
    assert check(nvr, reading(source(), disks=(), other_storage=True)) == {}


@pytest.mark.parametrize(
    ("text", "bad"),
    [("OK", 0), ("No error", 0), ("Kod 3", 0), ("Bad", 1), ("SMART warning", 1), ("Uszkodzony", 1)],
)
def test_smart_words(text, bad):
    assert monitor.smart_bad(text) is bool(bad)


def test_playback_alarm_needs_two_failures_and_an_earlier_success(nvr):
    def played(outcome):
        return reading(source(), playback={"channel": 1, "outcome": outcome})

    assert check(nvr, played("failed")) == {} and check(nvr, played("failed")) == {}
    assert (
        nvr.client.get("/api/v1/recorders").json()[0]["channels"][0]["playback_state"] == "failed"
    )
    check(nvr, played("ok"))
    assert check(nvr, played("failed")) == {}
    assert list(check(nvr, played("failed"))) == [("playback_failed", 1)]
    assert check(nvr, played("ok")) == {}


def test_playback_is_asked_for_one_channel_at_a_time(nvr):
    now = utc_now()
    check(nvr, reading(source(1), source(2)), now)
    with nvr.sessions() as db:
        recorder = db.scalar(select(Recorder))
        assert monitor.playback_due(db, recorder, now) == 1
    check(nvr, reading(source(1), source(2), playback={"channel": 1, "outcome": "failed"}), now)
    check(nvr, reading(source(1), source(2), playback={"channel": 2, "outcome": "ok"}), now)
    with nvr.sessions() as db:
        recorder = db.scalar(select(Recorder))
        assert monitor.playback_due(db, recorder, now) is None
        assert monitor.playback_due(db, recorder, now + timedelta(minutes=31)) == 1
        assert monitor.playback_due(db, recorder, now + timedelta(hours=7)) == 1


def test_retention_limit_has_a_margin(nvr):
    with nvr.sessions() as db:
        db.scalar(select(Recorder)).min_days = 14
        db.commit()

    def kept(days):
        # The recorder and the central count days where the recorder stands, not in UTC.
        today = utc_now().astimezone(ZoneInfo("Europe/Warsaw")).date()
        oldest = (today - timedelta(days=days)).isoformat()
        days = {"channel": 1, "oldest_day": oldest, "missing_days": 0}
        return check(nvr, reading(source(), coverage=days))

    assert "z 14 dni" in kept(9)["retention_short", None]
    with nvr.sessions() as db:
        assert db.scalar(select(Incident.severity)) == "warning"
    assert kept(13) != {} and kept(14) == {} and kept(13) == {} and kept(12) != {}


def test_recorder_that_stopped_answering(nvr):
    start = utc_now() - timedelta(hours=4)
    check(nvr, reading(source()), start)
    gone = {"checks": reading(state="onvif_timeout")["checks"], "recordings": []}
    assert check(nvr, gone, start + timedelta(minutes=5)) == {}
    found = check(nvr, gone, start + timedelta(minutes=10))
    assert list(found) == [("recorder_offline", None)]
    # It is back, but needs a moment to record: no second alarm at once.
    back = reading(source(recording=False, age=9000))
    assert check(nvr, back, start + timedelta(hours=2)) == {}


def test_refused_password_is_not_repeated_every_five_minutes(nvr):
    refused = {"checks": reading(state="onvif_auth")["checks"], "recordings": []}
    start = utc_now() - timedelta(minutes=20)
    check(nvr, refused, start)
    found = check(nvr, refused, start + timedelta(minutes=5))
    assert list(found) == [("recorder_auth", None)]
    url = "/api/v1/probes/recorders/next"
    assert nvr.client.get(url, headers=nvr.headers).json()["recorder"] is None


def test_lost_insight_is_reported_only_if_there_was_any(nvr):
    blind = {"checks": reading()["checks"], "recordings": []}
    for _ in range(4):
        assert check(nvr, blind) == {}
    check(nvr, reading(source()))
    for _ in range(2):
        assert check(nvr, blind) == {}
    assert list(check(nvr, blind)) == [("recorder_no_data", None)]
    assert check(nvr, reading(source())) == {}


def test_result_travels_through_the_probe_api(nvr):
    task = nvr.client.get("/api/v1/probes/recorders/next", headers=nvr.headers).json()["recorder"]
    assert task["window_s"] == 7200 and task["playback_channel"] is None
    assert date.fromisoformat(task["today"])
    coverage = {"channel": 1, "oldest_day": "2026-01-01", "missing_days": 2}
    body = {
        "config_version": task["config_version"],
        "inspection": reading(source(), coverage=coverage, clock_skew_s=-3),
    }
    url = f"/api/v1/probes/recorders/{nvr.recorder}/status"
    assert nvr.client.post(url, json=body, headers=nvr.headers).json() == {"accepted": True}
    view = nvr.client.get("/api/v1/recorders").json()[0]
    assert view["problems"] == [] and view["channels"][0]["state"] == "recording"
    assert view["channels"][0]["oldest_day"] == "2026-01-01"
    with nvr.sessions() as db:
        assert db.scalar(select(KernelEvent.id).where(KernelEvent.topic == "recorder.observed.v1"))


def test_camera_chosen_by_hand_stays(nvr):
    check(nvr, reading(source(address=nvr.camera_ip)))
    url = f"/api/v1/recorders/{nvr.recorder}/channels/1"
    nvr.client.put(url, json={"watched": True, "device_id": None})
    check(nvr, reading(source(address=nvr.camera_ip)))
    channel = nvr.client.get("/api/v1/recorders").json()[0]["channels"][0]
    assert channel["device_id"] is None and channel["linked_by_hand"]
    nvr.client.put(url, json={"watched": True, "automatic": True})
    channel = nvr.client.get("/api/v1/recorders").json()[0]["channels"][0]
    assert channel["device_id"] == nvr.camera
    assert nvr.client.put(url.replace("/1", "/9"), json={"watched": True}).status_code in {404, 422}


def test_archived_recorder_closes_its_alarms(nvr):
    check(nvr, reading(source(), disks=((1, 5),)))
    nvr.client.post(f"/api/v1/recorders/{nvr.recorder}/archive")
    with nvr.sessions() as db:
        event = db.scalar(select(KernelEvent).where(KernelEvent.topic == "inventory.archived.v1"))
        service.archived(db, event, None)
        db.commit()
    assert alarms(nvr) == {} and closed_kinds(nvr) == ["archived"]


# The probe's side, against a recorder answering like the maker's documentation says.


def lapi(answers, seen=None):
    def handle(request):
        path = request.url.path.removeprefix("/LAPI/V1.0/")
        if seen is not None:
            seen.append(str(request.url))
        answer = answers.get(path)
        data = answer(request) if callable(answer) else answer
        if data is None:
            return httpx.Response(404)
        body = {"Response": {"ResponseCode": 0, "StatusCode": 0, "Data": data}}
        return httpx.Response(200, text=json.dumps(body))

    client = httpx.Client(transport=httpx.MockTransport(handle))
    return recordings.Lapi(client, "http://192.0.2.150:80/onvif/device_service", TASK)


def answers(clips):
    streams = "Channels/1/Media/Video/Streams/"
    return {
        "System/Time": {"DeviceTime": int(time.time()) + 90},
        "Channels/System/ChannelDetailInfos": {
            "Nums": 2,
            "DetailInfos": [
                {"ID": 1, "Name": "Brama", "Status": 1, "AddressInfo": {"Address": "192.0.2.10"}},
                {"ID": 2, "Name": "Pusty", "Status": 2},
            ],
        },
        streams + "0/Records": {
            "Nums": len(clips),
            "RecordInfos": [{"Begin": a, "End": b} for a, b in clips],
        },
        streams + "RecordURL": {"URL": "rtsp://10.9.9.9:8554/c1/b5/e9/replay/"},
        streams + "Records/DailyDistribution": lambda request: {
            "Nums": 31,
            "DailyStatuses": {
                "Year=2026&Month=3": [2, 2, 0, 2] + [0] * 27,
                "Year=2026&Month=2": [0] * 20 + [2] * 8,
            }.get(request.url.query.decode(), [0] * 31),
        },
    }


def test_probe_reads_plays_and_counts_days(monkeypatch):
    now = int(time.time()) + 90
    played = []
    monkeypatch.setattr(recordings, "tcp", lambda *_: True)
    monkeypatch.setattr(recordings, "frame", lambda stream: played.append(stream) or True)
    report = {"checks": [], "channel_statuses": [{"id": 1, "status_code": 1}]}
    task = {**TASK, "window_s": 7200, "playback_channel": 1, "today": "2026-03-05"}
    recordings.read_recordings(lapi(answers([(now - 3600, now)])), task, report)
    assert [x["state"] for x in report["checks"]] == ["ok"] * 5
    assert abs(report["clock_skew_s"] - 90) <= 1
    (channel,) = report["channels"]
    assert channel["recording"] and channel["searched"] and channel["last_recording_age_s"] <= 2
    assert channel["address"] == "192.0.2.10"
    # The password goes to the saved address, never to the one from the answer.
    assert played[0]["ip_address"] == "192.0.2.150" and played[0]["rtsp_port"] == 8554
    assert played[0]["rtsp_path"] == "/c1/b5/e9/replay/"
    assert report["playback"] == {"channel": 1, "outcome": "ok"}
    assert report["coverage"] == {"channel": 1, "oldest_day": "2026-02-21", "missing_days": 1}
    assert "nvr-test-password" not in json.dumps(report)


def test_probe_says_what_it_could_not_check(monkeypatch):
    monkeypatch.setattr(recordings, "tcp", lambda *_: False)
    data = answers([])
    report = {"checks": []}
    task = {**TASK, "playback_channel": 1}
    recordings.read_recordings(lapi(data), task, report)
    assert report["channels"][0]["last_recording_age_s"] is None
    assert report["playback"]["outcome"] == "no_recording" and "coverage" not in report
    del data["Channels/1/Media/Video/Streams/0/Records"]
    report = {"checks": []}
    recordings.read_recordings(lapi(data), task, report)
    assert report["channels"][0]["searched"] is False
    assert report["playback"]["outcome"] == "unavailable"


def test_long_list_of_clips_is_read_to_the_end():
    start = 1_000_000

    def page(request):
        begin = int(request.url.params["Begin"])
        clips = [(t, t + 10) for t in range(start, start + 25000, 100) if t + 10 > begin][:100]
        return {"Nums": len(clips), "RecordInfos": [{"Begin": a, "End": b} for a, b in clips]}

    probe = lapi({"Channels/1/Media/Video/Streams/0/Records": page})
    found = recordings.segments(probe, 1, start, start + 30000)
    assert len(found) == 250 and found[-1][1] == start + 24910


@pytest.mark.parametrize(
    "url",
    ["http://x/a", "rtsp://x", "rtsp://x/a b", None, "rtsp://x:99999/replay/", "rtsp://x/live/1"],
)
def test_strange_playback_address_is_refused(url):
    with pytest.raises(recordings.LapiError):
        recordings.replay_stream(TASK, url)


def test_refused_login_stops_further_questions():
    seen = []

    def handle(request):
        seen.append(request.url.path)
        return httpx.Response(401)

    client = httpx.Client(transport=httpx.MockTransport(handle))
    probe = recordings.Lapi(client, "http://192.0.2.150/onvif/device_service", TASK)
    report = {"checks": []}
    recordings.read_recordings(probe, TASK, report)
    assert len(seen) == 1 and "channels" not in report


def test_bot_and_message_name_the_recorder(nvr):
    from types import SimpleNamespace

    from app.modules.telegram_bot.bot import incident_text, state_text

    check(nvr, reading(source(), disks=((1, 5),)))
    with nvr.sessions() as db:
        incident = db.scalar(select(Incident))
        text = incident_text(db, incident)
        assert text.startswith("Rejestrator Biuro, ") and "dysk 1: błąd dysku" in text
        state = state_text(db, SimpleNamespace(location_ids=[]))
    assert "Rejestrator Biuro: nagrywa 1 z 1 kanałów" in state and "⚠️" in state
    assert "• Problem z dyskiem rejestratora. dysk 1: błąd dysku" in state


def test_warning_reminds_once_a_day_and_never_becomes_urgent(nvr):
    from app.kernel.contracts import Context
    from app.kernel.registry import Registry

    check(nvr, reading(source(), smart="Warning"))
    settings = nvr.client.app.state.settings
    context = Context(settings, nvr.sessions, Registry("workspace,alarms"), "alarms")
    service.sweep(context, utc_now() + timedelta(minutes=25))
    with nvr.sessions() as db:
        assert db.scalar(select(Incident.reminder_count)) == 0
    service.sweep(context, utc_now() + timedelta(hours=25))
    with nvr.sessions() as db:
        query = select(KernelEvent.payload).where(KernelEvent.topic == "alarm.reminder.v1")
        body = next(x for x in db.scalars(query) if x["cause"] == "disk_smart")
    assert body["escalated"] is False and body["severity"] == "warning"


def test_status_alone_does_not_prove_recording(nvr):
    start = utc_now() - timedelta(hours=5)
    check(nvr, reading(source()), start)
    for half_hour in range(1, 5):
        at = start + timedelta(minutes=30 * half_hour)
        found = check(nvr, reading(source(recording=True, age=None)), at)
    assert list(found) == [("not_recorded", 1)]
    # A list read once more with a clip in it and the same status ends the alarm.
    assert check(nvr, reading(source(age=600)), start + timedelta(hours=3)) == {}


def test_motion_without_a_list_is_unknown(nvr):
    with nvr.sessions() as db:
        db.scalar(select(Recorder)).recording_mode = "motion"
        db.commit()
    start = utc_now() - timedelta(days=3)
    for half_hour in range(0, 60):
        at = start + timedelta(minutes=30 * half_hour)
        blind = reading(source(recording=False, age=None, searched=False))
        assert ("not_recorded", 1) not in check(nvr, blind, at)


def test_poor_link_does_not_hide_a_channel(nvr):
    start = utc_now() - timedelta(hours=5)
    gone = {"checks": reading(state="onvif_timeout")["checks"], "recordings": []}
    check(nvr, reading(source()), start)
    for step in range(1, 8):
        bad = reading(source(recording=False, age=300 * step))
        found = check(nvr, gone if step % 3 == 0 else bad, start + timedelta(minutes=5 * step))
    assert list(found) == [("not_recorded", 1)]


def test_alarm_of_many_channels_ends_when_one_camera_is_off(nvr):
    start = utc_now() - timedelta(hours=3)
    sources = [source(n, address=nvr.camera_ip if n == 6 else "") for n in range(1, 7)]
    check(nvr, reading(*sources), start)
    stopped = [{**x, "recording": False, "last_recording_age_s": None} for x in sources]
    found = check(nvr, reading(*stopped), start + timedelta(minutes=30))
    assert list(found) == [("not_recorded", None)]
    with nvr.sessions() as db:
        db.scalar(select(Device)).status = "offline"
        db.commit()
    assert check(nvr, reading(*sources[:5], stopped[5]), start + timedelta(minutes=35)) == {}


def test_playback_queue_moves_on_past_a_silent_or_removed_channel(nvr):
    now = utc_now()
    check(nvr, reading(source(1), source(2), source(3)), now)
    silent = {"channel": 1, "outcome": "unavailable"}
    check(nvr, reading(source(2), source(3), playback=silent), now)
    with nvr.sessions() as db:
        assert monitor.playback_due(db, db.scalar(select(Recorder)), now) == 2
    check(nvr, reading(source(2), source(3), playback={**silent, "channel": 2}), now)
    with nvr.sessions() as db:
        assert monitor.playback_due(db, db.scalar(select(Recorder)), now) == 3


def test_old_number_of_days_does_not_pretend_to_grow(nvr):
    days = {"channel": 1, "oldest_day": "2026-01-01", "missing_days": 0}
    check(nvr, reading(source(), coverage=days, playback={"channel": 1, "outcome": "ok"}))
    check(nvr, reading(source(), playback={"channel": 1, "outcome": "ok"}))
    with nvr.sessions() as db:
        assert db.scalar(select(RecorderChannel.oldest_day)) is None


def test_lost_channels_are_noticed_without_the_right_to_see_disks(nvr):
    def no_disks(*channels):
        return {**reading(*channels), "disks": None}

    check(nvr, no_disks(source()))
    for _ in range(3):
        found = check(nvr, {**no_disks(), "channels": None})
    assert list(found) == [("recorder_no_data", None)]


def test_probe_that_just_came_back_gets_time_for_the_first_reading(nvr, monkeypatch):
    now = utc_now()
    monkeypatch.setattr(service, "STARTED_AT", now - timedelta(days=1))
    blind = {"checks": reading()["checks"], "recordings": []}
    check(nvr, blind, now - timedelta(hours=2))
    with nvr.sessions() as db:
        probe = db.scalar(select(Probe))
        probe.status, probe.activated_at = "online", now - timedelta(days=1)
        outage = ProbeOutage(probe_id=probe.id, started_at=now - timedelta(hours=2), ended_at=now)
        db.add(outage)
        db.commit()
        places = {probe.location_id: probe}
        service.sweep_recorders(db, places, now + timedelta(minutes=1))
        db.commit()
        assert alarms(nvr) == {}
        service.sweep_recorders(db, places, now + timedelta(minutes=40))
        db.commit()
    assert list(alarms(nvr)) == [("recorder_no_data", None)]
    # Any fresh reading answers it, also from a recorder that never gives the details.
    assert check(nvr, blind, now + timedelta(minutes=41)) == {}


def test_partly_refused_account_is_tried_once_an_hour(nvr):
    refused = {"checks": reading()["checks"], "recordings": []}
    refused["checks"].append({"operation": "BCS: dyski", "state": "onvif_auth", "http_status": 401})
    check(nvr, refused)
    check(nvr, refused)
    with nvr.sessions() as db:
        assert monitor.check_every(db.scalar(select(Recorder))) == timedelta(hours=1)


def test_control_characters_and_impossible_numbers(nvr):
    task = nvr.client.get("/api/v1/probes/recorders/next", headers=nvr.headers).json()["recorder"]
    body = {
        "config_version": task["config_version"],
        "inspection": reading(source(name="Bra\x00ma\ud800")),
    }
    url = f"/api/v1/probes/recorders/{nvr.recorder}/status"
    sent = nvr.client.post(
        url,
        content=json.dumps(body),
        headers={**nvr.headers, "Content-Type": "application/json"},
    )
    assert sent.status_code == 200
    view = nvr.client.get("/api/v1/recorders").json()[0]
    assert view["channels"][0]["name"].split() == ["Bra", "ma"]
    url = f"/api/v1/recorders/{nvr.recorder}/channels/{2**40}"
    assert nvr.client.put(url, json={"watched": False}).status_code == 422


def test_slow_answer_and_stop_end_the_reading(monkeypatch):
    monkeypatch.setattr(recordings, "ANSWER_S", -1)
    with pytest.raises(recordings.LapiError):
        lapi(answers([])).get("System/Time")
    with pytest.raises(recordings.LapiError):
        recordings.coverage(lapi(answers([])), 1, date(2026, 3, 5), lambda: True)


def test_camera_going_off_is_not_announced_as_repaired(nvr):
    start = utc_now() - timedelta(hours=3)
    stopped = source(recording=False, age=None, address=nvr.camera_ip)
    check(nvr, reading(source(address=nvr.camera_ip)), start)
    assert list(check(nvr, reading(stopped), start + timedelta(minutes=30)))
    with nvr.sessions() as db:
        db.scalar(select(Device)).status = "offline"
        db.commit()
    assert check(nvr, reading(stopped), start + timedelta(minutes=35)) == {}
    assert closed_kinds(nvr) == ["changed"]


def test_retention_is_not_repaired_by_a_channel_without_an_answer(nvr):
    with nvr.sessions() as db:
        db.scalar(select(Recorder)).min_days = 30
        db.commit()

    def told(channel, days):
        oldest = days and (utc_now().date() - timedelta(days=days)).isoformat()
        extra = {"playback": {"channel": channel, "outcome": "ok"}}
        if days:
            extra["coverage"] = {"channel": channel, "oldest_day": oldest, "missing_days": 0}
        return check(nvr, reading(source(1), source(2), **extra))

    told(2, 40)
    assert list(told(1, 10)) == [("retention_short", None)]
    assert list(told(1, None)) == [("retention_short", None)]
    assert told(1, 31) == {}


def test_one_lost_list_does_not_split_the_alarm_of_the_whole_recorder(nvr):
    start = utc_now() - timedelta(hours=3)
    check(nvr, reading(*[source(n) for n in range(1, 5)]), start)
    stopped = [source(n, recording=False, age=None) for n in range(1, 5)]
    whole = check(nvr, reading(*stopped), start + timedelta(minutes=30))
    assert list(whole) == [("not_recorded", None)]
    stopped[0] = source(1, recording=None, age=None, searched=False)
    assert check(nvr, reading(*stopped), start + timedelta(minutes=35)) == whole
