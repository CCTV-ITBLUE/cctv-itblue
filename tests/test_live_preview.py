"""Live view: several cameras per probe, several people per camera, one upload from the probe."""

import io
import threading
import time
import uuid
from xml.etree import ElementTree as XML

import httpx
import pytest
from fastapi.testclient import TestClient

from agent import live
from agent import main as agent_main
from agent.diagnostics import light_path
from agent.onvif import MEDIA, SCHEMA, lightest
from app.kernel import camera_preview
from app.kernel.models import Operator
from app.kernel.security import hash_password
from tests.conftest import post

API = "/api/v1"
CLAIM = API + "/probes/camera-previews/claim"


def jpeg(number):
    return b"\xff\xd8" + bytes([number]) + b"\xff\xd9"


@pytest.fixture
def database_url(tmp_path):
    return "sqlite:///" + str(tmp_path / "central.sqlite3")  # threads need own connections


@pytest.fixture
def site(fleet):
    fleet.capable = {**fleet.headers, "X-Probe-Live": "1", "X-Probe-Live-Streams": "4"}
    fleet.claim = lambda: fleet.client.post(CLAIM, headers=fleet.capable).json()["test"]
    assert fleet.claim() is None
    fleet.cameras = [fleet.device] + [
        post(
            fleet.client,
            "/devices",
            {"name": f"Kamera {n}", "location_id": fleet.location, "ip_address": f"192.0.2.{n}"},
        )["id"]
        for n in range(100, 105)
    ]
    fleet.watch = lambda camera, **kw: fleet.client.post(f"{API}/devices/{camera}/live", **kw)
    fleet.frame = lambda view, after=0: fleet.client.get(
        f"{API}/camera-previews/{view}/frame?after={after}"
    )
    fleet.upload = lambda job, image: fleet.client.post(
        f"{API}/probes/camera-previews/{job}/frame", content=image, headers=fleet.headers
    ).json()["active"]
    fleet.leave = lambda view: fleet.client.delete(f"{API}/camera-previews/{view}/watch")
    return fleet


def test_people_watching_one_camera_share_a_single_stream(site):
    first, second = (site.watch(site.device).json()["id"] for _ in range(2))
    assert first != second
    job = site.claim()
    assert site.claim() is None  # one job for the probe, however many people watch
    assert site.upload(job["id"], jpeg(1))
    assert site.frame(first).content == site.frame(second).content == jpeg(1)
    site.leave(first)
    assert site.frame(first).status_code == 404
    assert site.upload(job["id"], jpeg(2))  # still one person
    assert site.frame(second, after=1).headers["x-frame-version"] == "2"
    site.leave(second)
    assert not site.upload(job["id"], jpeg(3))


def test_another_stream_or_changed_camera_is_not_shared(site):
    site.watch(site.device)
    site.watch(site.device, json={"profile_token": "main"})
    assert {site.claim()["task"].get("profile_token") for _ in range(2)} == {None, "main"}


def test_limits_per_probe_and_per_camera(site, monkeypatch):
    views = [site.watch(camera) for camera in site.cameras[:5]]
    assert [view.status_code for view in views] == [202] * 4 + [409]
    assert "naraz: 4" in views[4].json()["detail"]
    assert len({site.claim()["id"] for _ in range(4)}) == 4
    site.leave(views[0].json()["id"])
    assert site.watch(site.cameras[4]).status_code == 202
    monkeypatch.setattr(camera_preview, "MAX_VIEWERS", 1)
    assert site.watch(site.cameras[4]).status_code == 409


@pytest.mark.parametrize("declared", [None, "0", "9", "x", "²"])
def test_older_or_odd_agent_shows_one_camera_at_a_time(site, declared):
    headers = {**site.headers, "X-Probe-Live": "1"}
    if declared:
        headers["X-Probe-Live-Streams"] = declared.encode()
    site.client.post(CLAIM, headers=headers)
    assert site.watch(site.cameras[0]).status_code == 202
    assert site.watch(site.cameras[1]).status_code == 409


def test_frame_request_waits_and_holds_no_database_connection(site):
    view = site.watch(site.device).json()["id"]
    job = site.claim()["id"]
    answers = []

    def wait():
        started = time.monotonic()
        answers.append((site.frame(view), time.monotonic() - started))

    thread = threading.Thread(target=wait)
    thread.start()
    time.sleep(0.5)
    assert site.app.state.sessions.kw["bind"].pool.checkedout() == 0
    assert site.upload(job, jpeg(7))
    thread.join(5)
    response, took = answers[0]
    assert response.content == jpeg(7) and 0.4 < took < 3
    assert response.headers["cache-control"] == "no-store"


def test_finished_view_wakes_the_viewer_and_drops_the_picture(site):
    view = site.watch(site.device).json()["id"]
    job = site.claim()["id"]
    site.upload(job, jpeg(1))
    path = f"{API}/probes/camera-previews/{job}/result"
    result = site.client.post(path, json={"outcome": "stream_error"}, headers=site.headers)
    assert result.status_code == 200
    assert site.frame(view).status_code == 204
    state = site.client.post(f"{API}/camera-previews/{view}/watch").json()
    assert (state["state"], state["outcome"]) == ("completed", "stream_error")
    # The next person starts a fresh stream instead of joining the finished one.
    site.watch(site.device)
    assert site.claim()["id"] != job


def test_silent_stream_ends_instead_of_trapping_new_viewers(site, monkeypatch):
    view = site.watch(site.device).json()["id"]
    site.claim()
    monkeypatch.setattr(camera_preview, "LIVE_SILENCE", -1)
    state = site.client.post(f"{API}/camera-previews/{view}/watch").json()
    assert (state["state"], state["outcome"]) == ("completed", "stream_error")


def test_probe_cannot_take_a_view_that_waited_too_long(site, monkeypatch):
    site.watch(site.device)
    monkeypatch.setattr(camera_preview, "LIVE_SILENCE", -1)
    assert site.claim() is None


def test_empty_frame_only_asks_whether_anybody_watches(site):
    view = site.watch(site.device).json()["id"]
    job = site.claim()["id"]
    previews = site.app.state.camera_previews
    previews.jobs[uuid.UUID(job)].heard_at -= 39  # a slow camera, but the probe is trying
    assert site.upload(job, b"")
    assert time.monotonic() - previews.jobs[uuid.UUID(job)].heard_at < 5
    state = site.client.post(f"{API}/camera-previews/{view}/watch").json()
    assert state["image_version"] == 0
    site.leave(view)
    assert not site.upload(job, b"")


def test_another_operator_cannot_use_the_view(site):
    view = site.watch(site.device).json()["id"]
    job = site.claim()["id"]
    site.upload(job, jpeg(1))
    with site.app.state.sessions() as db:
        db.add(Operator(username="other", password_hash=hash_password("other-passphrase-long")))
        db.commit()
    with TestClient(site.app, client=("127.0.0.1", 50001)) as other:
        login = {"username": "other", "password": "other-passphrase-long"}
        token = other.post(f"{API}/auth/login", json=login).json()["csrf_token"]
        other.headers["X-CSRF-Token"] = token
        assert other.get(f"{API}/camera-previews/{view}/frame").status_code == 404
        assert other.post(f"{API}/camera-previews/{view}/watch").status_code == 404
        other.delete(f"{API}/camera-previews/{view}/watch")
    assert site.frame(view).status_code == 200


def test_view_ends_after_its_time_limit_even_if_watched(site, monkeypatch):
    monkeypatch.setattr(camera_preview, "VIEW_LIMIT", 0.3)
    view = site.watch(site.device).json()["id"]
    assert site.client.post(f"{API}/camera-previews/{view}/watch").status_code == 200
    time.sleep(0.4)
    assert site.client.post(f"{API}/camera-previews/{view}/watch").status_code == 404


def test_frames_need_a_session(site):
    view = site.watch(site.device).json()["id"]
    site.client.cookies.clear()
    assert site.frame(view).status_code == 401


# ---------------------------------------------------------------- agent
def profile(token, width, height):
    size = f"<t:Resolution><t:Width>{width}</t:Width><t:Height>{height}</t:Height></t:Resolution>"
    return XML.fromstring(
        f'<Profiles xmlns="{MEDIA}" xmlns:t="{SCHEMA}" token="{token}">'
        f"<t:VideoEncoderConfiguration>{size if width else ''}</t:VideoEncoderConfiguration>"
        "</Profiles>"
    )


def test_lightest_stream_is_small_but_useful():
    main, sub = profile("main", 2688, 1520), profile("sub", 720, 576)
    tiny, unknown = profile("tiny", 176, 144), profile("unknown", None, None)
    assert lightest([main, sub, tiny, unknown]) == [sub]
    assert lightest([tiny, unknown]) == [tiny, unknown]  # nothing better: the camera's order
    assert lightest([]) == []


@pytest.mark.parametrize(
    ("path", "light"),
    [
        ("/cam/realmonitor?channel=1&subtype=0", "/cam/realmonitor?channel=1&subtype=1"),
        ("/cam/realmonitor?channel=1&subtype=1", None),
        ("/Streaming/Channels/101", "/Streaming/Channels/102"),
        ("/Streaming/Channels/1601", "/Streaming/Channels/1602"),
        ("/Streaming/Channels/102", None),
        ("/live", None),
    ],
)
def test_light_path_of_known_cameras(path, light):
    assert light_path(path) == light


class Central:
    """Stands in for the probe's separate connection used by one live view."""

    def __init__(self, *frames, watched=True):
        self.frames, self.results, self.closed = list(frames), [], False
        self.watched = watched

    def post(self, path, json=None, content=None, **_kwargs):
        request = httpx.Request("POST", "https://test/" + path)
        if path.endswith("/result"):
            self.results.append(json)
            return httpx.Response(200, json={"ok": True}, request=request)
        if not content:
            return httpx.Response(200, json={"active": self.watched}, request=request)
        answer = self.frames.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return httpx.Response(answer, json={"active": True}, request=request)

    def close(self):
        self.closed = True


def live_probe(central):
    probe = agent_main.Probe.__new__(agent_main.Probe)
    probe.stop, probe.heartbeat_ready, probe.finished = threading.Event(), threading.Event(), False
    probe.stream_client = lambda: central
    return probe


TASK = {"camera_profile": "hikvision", "rtsp_path": "/Streaming/Channels/101"}


def test_main_stream_is_used_when_the_light_one_gives_no_picture(monkeypatch):
    tried, central = [], Central(200)

    def relay(task, send, _stopping, _watched):
        tried.append(task["rtsp_path"])
        return "stream_error" if task["rtsp_path"].endswith("2") else send(jpeg(1)) and "online"

    monkeypatch.setattr(
        agent_main, "diagnose", lambda task, **_: {"outcome": "online", "stream_task": task}
    )
    monkeypatch.setattr(agent_main, "relay", relay)
    live_probe(central).live_once({"id": "v", "task": TASK})
    assert tried == ["/Streaming/Channels/102", "/Streaming/Channels/101"]
    assert central.results == [{"outcome": "online"}] and central.closed


def test_chosen_stream_is_never_replaced():
    task = {"camera_profile": "onvif", "profile_token": "main"}
    assert agent_main.live_variants(task) == [task]


def test_lost_pictures_are_skipped_but_a_dead_link_ends_the_view(monkeypatch):
    lost, outcomes = httpx.ConnectError("x"), []

    def relay(_task, send, _stopping, _watched):
        while True:
            outcomes.append(send(jpeg(1)))

    monkeypatch.setattr(
        agent_main, "diagnose", lambda task, **_: {"outcome": "online", "stream_task": task}
    )
    monkeypatch.setattr(agent_main, "relay", relay)
    central = Central(200, lost, lost, 200, lost, lost, lost, lost)
    live_probe(central).live_once({"id": "v", "task": TASK})
    assert len(outcomes) == 7 and central.closed


@pytest.mark.parametrize("code", [401, 403, 409])
def test_refused_picture_asks_the_heartbeat_and_never_stops_the_probe(monkeypatch, code):
    monkeypatch.setattr(
        agent_main, "diagnose", lambda task, **_: {"outcome": "online", "stream_task": task}
    )
    monkeypatch.setattr(agent_main, "relay", lambda _task, send, _stopping, _watched: send(jpeg(1)))
    central = Central(code)
    probe = live_probe(central)
    probe.live_once({"id": "v", "task": TASK})
    assert probe.heartbeat_ready.is_set() and not probe.stop.is_set() and central.closed


def test_abandoned_view_does_not_try_the_second_stream(monkeypatch):
    tried, central = [], Central(watched=False)
    monkeypatch.setattr(
        agent_main, "diagnose", lambda task, **_: {"outcome": "online", "stream_task": task}
    )
    monkeypatch.setattr(agent_main, "relay", lambda task, *_: tried.append(task) or "stream_error")
    live_probe(central).live_once({"id": "v", "task": TASK})
    assert len(tried) == 1 and central.closed


def test_decoder_without_pictures_stops_when_nobody_watches():
    class Silent:
        def __init__(self, *_a, **_k):
            self.ended = threading.Event()
            self.stdin, self.stdout = io.BytesIO(), self

        def read(self, _size):
            self.ended.wait(10)
            return b""

        def poll(self):
            return None

        def kill(self):
            self.ended.set()

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

    started = time.monotonic()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(live.subprocess, "Popen", Silent)
        assert live.relay({}, None, lambda: False, lambda: False) == "online"
    assert time.monotonic() - started < 3


def test_new_view_waits_for_a_free_decoder_without_blocking_the_probe(monkeypatch):
    monkeypatch.setattr(
        agent_main, "diagnose", lambda task, **_: {"outcome": "online", "stream_task": task}
    )
    monkeypatch.setattr(agent_main, "relay", lambda *_: "online")
    release = threading.Event()
    earlier = [threading.Thread(target=release.wait, args=(10,)) for _ in range(4)]
    for thread in earlier:
        thread.start()
    central = Central()
    probe = live_probe(central)
    probe.live_threads = list(earlier)
    probe.request = lambda *_a, **_k: {"test": {"id": "v", "task": TASK, "live": True}}
    started = time.monotonic()
    assert probe.preview_once()
    assert time.monotonic() - started < 0.3
    time.sleep(0.3)
    assert central.results == []
    release.set()
    probe.live_threads[-1].join(5)
    assert central.results == [{"outcome": "online"}]
