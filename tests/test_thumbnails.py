"""Camera thumbnails for the panel: one job per location, memory only, location access."""

import base64
import json
import time
import uuid

import pytest

from agent import main as agent_main
from agent import picture_watch
from app.kernel import thumbnails
from app.kernel.models import Device
from tests.conftest import post
from tests.test_roles import ready_user

API = "/api/v1"
CLAIM = API + "/probes/camera-previews/claim"


def jpeg(number):
    return b"\xff\xd8" + bytes([number]) * 10 + b"\xff\xd9"


@pytest.fixture
def site(fleet):
    fleet.capable = {**fleet.headers, "X-Probe-Snapshot": "1", "X-Probe-Thumbnails": "1"}
    fleet.claim = lambda headers=None: fleet.client.post(
        CLAIM, headers=headers or fleet.capable
    ).json()["test"]
    assert fleet.claim() is None  # the central now knows the probe makes thumbnails
    fleet.second = post(
        fleet.client,
        "/devices",
        {"name": "Alejka", "location_id": fleet.location, "ip_address": "192.0.2.11"},
    )["id"]
    fleet.ask = lambda **body: fleet.client.post(
        f"{API}/locations/{fleet.location}/thumbnails", json=body or None
    )
    fleet.send = lambda job, device, image: fleet.client.post(
        f"{API}/probes/camera-previews/{job}/thumbnails/{device}",
        content=image,
        headers=fleet.headers,
    )
    return fleet


def test_one_job_for_the_location_and_pictures_from_memory(site):
    first = site.ask().json()
    assert first["pending"] and first["supported"] and first["thumbnails"] == {}
    assert site.ask().json()["pending"]  # a second viewer shares the job
    job = site.claim()
    assert site.claim() is None
    tasks = {item["device_id"]: item["task"] for item in job["thumbnails"]}
    assert set(tasks) == {site.device, site.second}
    assert tasks[site.device]["password"] == "camera-secret"
    assert "password_encrypted" not in tasks[site.device]
    assert site.send(job["id"], site.device, jpeg(1)).json()["active"]
    assert not site.send(job["id"], site.second, b"").json()["active"]  # no picture: job ends
    answer = site.ask().json()
    assert not answer["pending"] and list(answer["thumbnails"]) == [site.device]
    assert site.claim() is None  # a camera without a picture is not tried again at once
    picture = site.client.get(f"{API}/devices/{site.device}/thumbnail")
    assert picture.content == jpeg(1)
    assert picture.headers["cache-control"] == "no-store"
    assert site.client.get(f"{API}/devices/{site.second}/thumbnail").status_code == 404


def test_fresh_pictures_are_not_taken_again_unless_asked(site):
    site.ask()
    job = site.claim()
    for item in job["thumbnails"]:
        site.send(job["id"], item["device_id"], jpeg(2))
    assert not site.ask().json()["pending"]
    assert site.claim() is None
    assert not site.ask(device_ids=[site.device], again=True).json()["pending"]  # under 15 s
    store = site.app.state.thumbnails
    for picture in store.pictures.values():
        picture.stored -= thumbnails.AGAIN_S
    assert site.ask(device_ids=[site.device], again=True).json()["pending"]
    assert [x["device_id"] for x in site.claim()["thumbnails"]] == [site.device]


def test_older_probe_gets_nothing_and_the_panel_knows(site):
    site.client.post(CLAIM, headers={**site.headers, "X-Probe-Snapshot": "1"})
    answer = site.ask().json()
    assert not answer["supported"] and not answer["pending"]
    assert site.claim(headers={**site.headers, "X-Probe-Snapshot": "1"}) is None


def test_inactive_or_suspended_cameras_are_left_out(site):
    with site.sessions() as db:
        db.get(Device, uuid.UUID(site.second)).is_active = False
        db.commit()
    site.ask()
    assert [x["device_id"] for x in site.claim()["thumbnails"]] == [site.device]


def test_bad_or_foreign_uploads_are_refused(site):
    site.ask()
    job = site.claim()
    assert site.send(job["id"], site.device, b"not a jpeg").status_code == 422
    big = b"\xff\xd8" + b"0" * thumbnails.THUMB_MAX_BYTES + b"\xff\xd9"
    assert site.send(job["id"], site.device, big).status_code == 422
    assert not site.send(job["id"], site.probe, jpeg(3)).json()["active"]  # not in the job
    assert site.client.get(f"{API}/devices/{site.device}/thumbnail").status_code == 404


def test_only_people_who_see_the_location_get_pictures(site):
    site.ask()
    job = site.claim()
    site.send(job["id"], site.device, jpeg(4))
    other = post(site.client, "/locations", {"name": "Biuro", "organization_id": site.organization})
    client, _ = ready_user(site, [other["id"]])
    assert client.get(f"{API}/devices/{site.device}/thumbnail").status_code == 404
    assert client.post(f"{API}/locations/{site.location}/thumbnails").status_code == 404
    assert site.client.get(f"{API}/devices/{site.device}/thumbnail").content == jpeg(4)


def test_memory_is_limited_and_forgets(monkeypatch):
    store = thumbnails.Thumbnails()
    monkeypatch.setattr(thumbnails, "MAX_BYTES", 30)
    for n in range(3):
        store.store(n, jpeg(n), now=float(n))
    assert set(store.pictures) == {1, 2}
    store.prune(2 + thumbnails.KEEP_S)
    assert set(store.pictures) == set()


# The probe's side.


def test_watch_thumbnail_is_used_while_fresh():
    watch = picture_watch.PictureWatch()
    watch.cameras = [{"id": "c1"}]
    image = jpeg(5)
    watch.handle(
        {"t": "thumb", "id": "c1", "at": time.time(), "jpeg": base64.b64encode(image).decode()}
    )
    assert watch.thumb("c1") == image
    watch.handle(
        {
            "t": "thumb",
            "id": "c1",
            "at": time.time() - 200,
            "jpeg": base64.b64encode(image).decode(),
        }
    )
    assert watch.thumb("c1") is None
    watch.handle({"t": "thumb", "id": "c1", "at": time.time(), "jpeg": "!!"})
    assert watch.thumb("c1") is None  # a broken message does not replace anything good
    watch.handle(
        {"t": "thumb", "id": "c2", "at": time.time(), "jpeg": base64.b64encode(image).decode()}
    )
    assert watch.thumb("c2") is None  # not a watched camera


class Recorded:
    def __init__(self, active=True):
        self.sent = []
        self.active = active

    def post(self, path, content, headers, timeout):
        self.sent.append((path, content))
        outer = self

        class Answer:
            status_code = 200

            def json(self):
                return {"active": outer.active}

        return Answer()

    def close(self):
        pass


def thumb_probe(monkeypatch, client, diagnosed):
    probe = agent_main.Probe.__new__(agent_main.Probe)
    probe.thumb_lock = __import__("threading").Lock()
    probe.diagnostic_lock = __import__("threading").Lock()
    probe.login_refused = set()
    probe.picture = picture_watch.PictureWatch()
    probe.stream_client = lambda: client
    probe.closing = lambda: False
    monkeypatch.setattr(agent_main.usage, "settle", lambda *a, **k: None)

    def diagnose(task, **kwargs):
        diagnosed.append(task)
        return {"outcome": "online", "image": jpeg(6)}

    monkeypatch.setattr(agent_main, "diagnose", diagnose)
    return probe


def test_probe_sends_each_camera_and_stops_when_nobody_waits(monkeypatch):
    client, diagnosed = Recorded(active=False), []
    probe = thumb_probe(monkeypatch, client, diagnosed)
    probe.login_refused = {"b"}
    job = {
        "id": "j",
        "thumbnails": [
            {"device_id": "b", "task": {"id": "b", "rtsp_path": "/x"}},
            {"device_id": "a", "task": {"id": "a", "rtsp_path": "/x"}},
        ],
    }
    probe.thumbs_once(job)
    assert client.sent == [("camera-previews/j/thumbnails/b", b"")]  # refused login: not tried
    assert diagnosed == []
    client.active = True
    probe.thumbs_once(job)
    assert client.sent[-1] == ("camera-previews/j/thumbnails/a", jpeg(6))
    assert all(task["thumb"] for task in diagnosed)


def test_claim_asks_for_thumbnails(monkeypatch):
    assert "X-Probe-Thumbnails" in json.dumps(
        __import__("inspect").getsource(agent_main.Probe.preview_once)
    )


class Encoder:
    IMWRITE_JPEG_QUALITY = IMWRITE_JPEG_OPTIMIZE = INTER_AREA = 0

    def __init__(self):
        self.sizes = []

    def resize(self, image, size, interpolation):
        self.sizes.append(size)
        return image

    def imencode(self, ext, image, options):
        class Encoded(bytes):
            size = property(len)

            def tobytes(self):
                return bytes(self)

        return True, Encoded(jpeg(8))


class Frame:
    shape = (1080, 1920, 3)


def test_watching_sends_a_small_thumbnail_once_a_minute(capsys, monkeypatch):
    from agent import watch

    encoder = Encoder()
    camera = watch.Camera(encoder, {"id": "c1"}, None, None)
    camera.thumb(Frame())
    message = json.loads(capsys.readouterr().out)
    assert message["t"] == "thumb" and message["id"] == "c1"
    assert base64.b64decode(message["jpeg"]) == jpeg(8)
    assert encoder.sizes == [(480, 270)]


def test_whole_location_cannot_be_forced_and_big_ones_go_in_turns(site, monkeypatch):
    monkeypatch.setattr(thumbnails, "JOB_CAMERAS", 1)
    site.ask()
    first = site.claim()["thumbnails"][0]["device_id"]
    job_id = next(iter(site.app.state.thumbnails.jobs))
    assert not site.send(job_id, first, jpeg(1)).json()["active"]
    site.ask()
    second = site.claim()["thumbnails"][0]["device_id"]
    assert second != first  # the camera never tried comes next
    store = site.app.state.thumbnails
    site.send(next(iter(store.jobs)), second, jpeg(2))
    for picture in store.pictures.values():
        picture.stored -= thumbnails.AGAIN_S
    assert not site.ask(again=True).json()["pending"]  # a whole location keeps the usual pace


def test_refused_password_stops_further_logins(monkeypatch):
    client, diagnosed = Recorded(), []
    probe = thumb_probe(monkeypatch, client, diagnosed)
    noted = []
    probe.note_login = lambda task, outcome: noted.append((task["id"], outcome))
    monkeypatch.setattr(
        agent_main,
        "diagnose",
        lambda task, **k: diagnosed.append(task) or {"outcome": "auth_error"},
    )
    assert probe.take_thumb({"id": "a", "rtsp_path": "/x"}) is None
    assert noted == [("a", "auth_error")] and len(diagnosed) == 1
    monkeypatch.setattr(
        agent_main, "diagnose", lambda task, **k: diagnosed.append(task) or {"outcome": "unknown"}
    )
    assert probe.take_thumb({"id": "b", "rtsp_path": "/x"}) is None
    assert len(diagnosed) == 2  # unreachable: the full stream is not tried
