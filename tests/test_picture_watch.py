"""Probe 1.7.0: the picture child is told the cameras and its reports reach the results."""

import json
import sys
import time

from agent.load import LoadMeter
from agent.picture_watch import PictureWatch
from agent.watch import Watch, same_stream

FAKE = r"""
import json, sys, time
line = sys.stdin.readline()
cameras = json.loads(line)["cameras"]
print(json.dumps({"t": "told", "ids": [c["id"] for c in cameras],
                  "secret": any("password" in c for c in cameras)}), flush=True)
now = time.time()
for c in cameras:
    print(json.dumps({"t": "stream", "id": c["id"], "live": True}), flush=True)
    print(json.dumps({"t": "sample", "id": c["id"], "at": now, "state": "ok", "brightness": 80.0,
                      "contrast": 40.0, "sharpness": 300.0, "change": 1.2, "night": False}),
          flush=True)
    print(json.dumps({"t": "state", "id": c["id"], "state": "covered", "since": now - 11,
                      "started": now - 600}), flush=True)
print(json.dumps({"t": "stats", "frames": 120, "frame_ms": 3.5, "drops": 1, "guarded": 1,
                  "patrolled": 1}), flush=True)
print("not json", flush=True)
sys.stdin.read()
"""


def task(id, mode, **extra):
    return {
        "id": id,
        "ip_address": "192.0.2.10",
        "rtsp_port": 554,
        "rtsp_path": "/stream",
        "username": "u",
        "password": "secret",
        "credential_version": 1,
        "auth_suspended": False,
        "image_mode": mode,
        **extra,
    }


def wait_for(check, seconds=10):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.05)
    return False


def test_the_child_gets_only_watched_cameras_and_its_reports_are_kept():
    changes = []
    watch = PictureWatch(
        on_change=lambda id, what: changes.append((id, what)),
        command=[sys.executable, "-c", FAKE],
    )
    try:
        watch.update(
            [task("a", "guard"), task("b", "patrol"), task("c", "off"), task("d", "guard")],
            frozen=lambda t: t["id"] == "d",  # a refused password: not watched
        )
        assert wait_for(lambda: ("b", "picture") in changes)
        assert watch.is_live("a") and watch.child_pid()
        image = watch.image("a")
        assert image["state"] == "covered" and image["contrast"] == 40.0
        assert image["since"] and image["watched_since"]
        assert watch.image("c") is None
        assert ("a", "stream") in changes
        assert wait_for(lambda: watch.stats)
        (stats,) = watch.take_stats()
        assert stats["frames"] == 120 and watch.take_stats() == []
    finally:
        watch.close()
    assert watch.child_pid() is None


def test_a_crashed_child_is_started_again_later():
    watch = PictureWatch(command=[sys.executable, "-c", "import sys; sys.exit(3)"])
    try:
        watch.update([task("a", "guard")])
        assert wait_for(lambda: watch.process is not None and watch.process.poll() is not None)
        watch.ensure()
        assert watch.process is None and watch.failures == 1  # waits before the next start
    finally:
        watch.close()


def test_nothing_starts_when_nothing_is_watched():
    watch = PictureWatch(command=[sys.executable, "-c", "raise SystemExit"])
    watch.update([task("a", "off")])
    assert watch.process is None


def test_the_child_restarts_a_stream_only_when_it_changed():
    assert same_stream(task("a", "guard"), task("a", "guard", image_learn_from="x"))
    assert not same_stream(task("a", "guard"), task("a", "patrol"))
    assert not same_stream(task("a", "guard"), task("a", "guard", password="other"))


def test_the_child_keeps_cameras_and_learns_again_when_asked(monkeypatch):
    started = []
    monkeypatch.setattr("agent.watch.Camera.start", lambda self: started.append(self.id))
    watch = Watch(cv2=None)
    watch.update([task("a", "guard"), task("b", "patrol"), task("c", "off")])
    assert set(watch.cameras) == {"a", "b"} and started == ["a", "b"]
    judge = watch.cameras["a"].judge
    watch.update([task("a", "guard", image_learn_from="now"), task("b", "patrol")])
    assert watch.cameras["a"].judge is not judge and started == ["a", "b"]
    watch.update([task("b", "patrol")])
    assert set(watch.cameras) == {"b"}
    watch.close()


def test_load_samples_every_period(monkeypatch):
    monkeypatch.setattr("agent.load.PERIOD_S", 0)
    stats = [{"frames": 100, "frame_ms": 4.0, "drops": 2, "guarded": 3, "patrolled": 5}]
    meter = LoadMeter(watch_stats=lambda: stats)
    meter.note({"cpu_percent": 20.0, "cpu_temp_c": 50.0})
    (sample,) = meter.pending()
    assert sample["cpu_avg"] == 20.0 and sample["guarded"] == 3 and sample["frames"] == 100
    assert sample["stream_drops"] == 2 and sample["ram_total_mb"] >= 1
    assert sample["own_ram_mb"] > 0 and 30 <= sample["period_s"] <= 3600
    json.dumps(sample)
    meter.sent([sample])
    assert meter.pending() == []


def test_a_guarded_camera_is_tested_without_a_second_stream_and_reports_covering(
    fleet, tmp_path, monkeypatch
):
    from sqlalchemy import select

    from app.kernel.runtime import run_cycle
    from app.modules.alarms.models import Incident, IncidentCause
    from tests.test_agent import make_probe

    fleet.client.put(f"/api/v1/devices/{fleet.device}/image", json={"mode": "guard"})
    probe = make_probe(tmp_path)
    probe.client.close()
    probe.instance = fleet.instance

    class Bridge:
        def request(self, method, path, **kwargs):
            return fleet.client.request(
                method, "/api/v1/probes/" + path, headers=fleet.headers, **kwargs
            )

    probe.client = Bridge()
    probe.picture.close()
    calls = []

    class Picture:
        def is_live(self, id):
            return True

        def image(self, id):
            now = time.time()
            return {
                "brightness": 200.0,  # bright and flat: no history needed
                "contrast": 1.0,
                "sharpness": 0.5,
                "change": 0.1,
                "night": False,
                "state": "covered",
                "since": __import__("agent.picture_watch").picture_watch.moment(now - 11),
                "watched_since": __import__("agent.picture_watch").picture_watch.moment(now - 900),
            }

        def update(self, tasks, frozen=None):
            calls.append(("update", [t["id"] for t in tasks]))

        def close(self):
            pass

    probe.picture = Picture()

    def diagnose(task, explain=False, snapshot=False, connect_only=False):
        calls.append(("diagnose", connect_only))
        return {
            "ping_ok": True,
            "tcp_rtsp_ok": None,
            "auth_ok": True,
            "frame_ok": None if connect_only else True,
            "latency_ms": 3.0,
            "outcome": "online",
            "stream_task": task,
        }

    monkeypatch.setattr("agent.main.diagnose", diagnose)
    data = fleet.client.get("/api/v1/probes/tasks", headers=fleet.headers).json()
    monkeypatch.setattr(probe, "request", lambda method, path, **kw: data)
    probe.refresh()
    monkeypatch.delattr(probe, "request")
    assert probe.image_wanted and calls[0] == ("update", [fleet.device])
    task = data["devices"][0]
    assert probe.run_test(task, str(__import__("uuid").uuid4())) == "online"
    assert calls[-1] == ("diagnose", False)  # the main stream first (review: it may break alone)
    assert probe.run_test(task, str(__import__("uuid").uuid4())) == "online"
    assert calls[-1] == ("diagnose", True)  # then no second stream for half an hour
    probe.flush()
    run_cycle(fleet.sessions, fleet.app.state.modules, fleet.settings, "alarms", force=True)
    with fleet.sessions() as db:
        assert db.scalar(select(Incident).where(Incident.cause == IncidentCause.IMAGE_COVERED))
    probe.state.close()


def test_the_queue_keeps_failure_codes_and_picture_numbers_but_no_secrets(tmp_path):
    import pytest

    from agent.queue import State

    state = State(tmp_path / "state.sqlite3")
    base = {"result_id": "r1", "device_id": "d", "outcome": "stream_error", "detail": "frame_open"}
    state.add(base)  # refused before 1.7.0: no "no picture" result ever reached the central
    state.add({**base, "result_id": "r2", "outcome": "online", "image": {"state": "ok"}})
    assert state.count() == 2
    with pytest.raises(ValueError):
        state.add({**base, "result_id": "r3", "password": "x"})
    state.close()


def test_a_refused_login_stops_watching_until_the_camera_logs_in(tmp_path):
    from tests.test_agent import make_probe

    probe = make_probe(tmp_path)
    probe.picture.close()
    told = []

    class Picture:
        def update(self, tasks, frozen=None):
            told.append([t["id"] for t in tasks if not frozen(t)])

    probe.picture, probe.image_wanted = Picture(), True
    probe.tasks = [task("a", "guard"), task("b", "guard")]
    probe.note_login(probe.tasks[0], "auth_error")
    probe.note_login(probe.tasks[0], "auth_error")  # nothing new: not told again
    probe.note_login(probe.tasks[0], "online")
    assert told == [["b"], ["a", "b"]]
    probe.client.close()
    probe.state.close()


def test_an_older_central_gets_results_without_the_new_fields(tmp_path):
    import httpx

    from tests.test_agent import make_probe

    probe = make_probe(tmp_path)
    probe.picture.close()
    base = {"result_id": str(__import__("uuid").uuid4()), "device_id": "d", "outcome": "online"}
    probe.state.add({**base, "image": {"state": "ok"}})
    seen = []

    def answer(request):
        body = json.loads(request.content)
        seen.append(set(body["results"][0]))
        if "image" in body["results"][0]:
            return httpx.Response(422, json={"detail": "extra"})
        decisions = [{"result_id": r["result_id"], "status": "accepted"} for r in body["results"]]
        return httpx.Response(200, json={"batch_id": body["batch_id"], "decisions": decisions})

    probe.client.close()
    probe.client = httpx.Client(base_url="https://test/", transport=httpx.MockTransport(answer))
    probe.flush()
    assert probe.state.count() == 0 and "image" not in seen[-1]
    probe.client.close()
    probe.state.close()
