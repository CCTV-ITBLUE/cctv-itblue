"""Operator camera tools work through certificate-authenticated probes."""

import base64
import threading
import uuid

import pytest

from agent.probe_v2 import CertificateProbe
from app.kernel.models import Probe, utc_now
from tests.conftest import post
from tests.test_probe_v2 import (
    OPERATOR,
    WORK,
    credentials,
    gateway_client,
    pair,
    station,  # noqa: F401  (fixture)
)

JPEG = b"\xff\xd8test\xff\xd9"
LOGIN = {"username": "viewer", "password": "camera-test-password"}


@pytest.fixture
def site(station, tmp_path):  # noqa: F811
    """An assigned, online probe whose monitoring has not been started."""
    _, identity, probe_id = pair(station, tmp_path)
    client = station.client
    company = post(client, "/organizations", {"name": "Próba"})["id"]
    location = post(client, "/locations", {"name": "Magazyn", "organization_id": company})["id"]
    url = f"{OPERATOR}/probes/{probe_id}/assignment"
    assert client.put(url, json={"location_id": location}).status_code == 200
    with station.sessions() as db:
        db.get(Probe, uuid.UUID(probe_id)).status = "online"
        db.commit()
    station.location, station.probe_id = location, probe_id
    station.identity = credentials(identity)
    agent = CertificateProbe.__new__(CertificateProbe)
    agent.recorder_lock = agent.diagnostic_lock = threading.Lock()
    agent.stop, agent.live_threads, agent.finished = threading.Event(), [], False
    agent.heartbeat_ready = threading.Event()
    agent.stream_client = lambda: gateway_client(station, WORK, station.identity)
    transport = gateway_client(station, WORK, station.identity)

    def request(method, path, **kwargs):
        response = transport.request(method, path, **kwargs)
        response.raise_for_status()
        return response.json()

    agent.request = request
    station.agent = agent
    agent.preview_once()  # The first poll announces what the probe supports.
    yield station
    transport.close()


def outcome(site, job):
    assert job.status_code == 202, job.text
    site.agent.preview_once()
    return site.client.get(f"{OPERATOR}/camera-previews/{job.json()['id']}").json()


def discover(site):
    # Every field the panel sends, so its validators run too.
    body = {"location_id": site.location, "ip_address": "192.0.2.10", "rtsp_port": 554}
    body |= {"rtsp_path": "/", "onvif_port": 80, "onvif_tls": False}
    return site.client.post(f"{OPERATOR}/camera-previews/discover", json=body)


def test_discovery_refuses_a_wrong_stream_path(site):
    body = {"location_id": site.location, "ip_address": "192.0.2.10", "rtsp_path": "zla sciezka"}
    answer = site.client.post(f"{OPERATOR}/camera-previews/discover", json=body)
    assert answer.status_code == 422


def camera(site):
    body = {"location_id": site.location, "name": "Brama", "ip_address": "192.0.2.10", **LOGIN}
    return post(site.client, "/devices", body)["id"]


def set_probe(site, **values):
    with site.sessions() as db:
        probe = db.get(Probe, uuid.UUID(site.probe_id))
        for key, value in values.items():
            setattr(probe, key, value)
        db.commit()


def test_camera_is_discovered_before_monitoring_starts(site, monkeypatch):
    found = [{"protocol": "rtsp", "port": 554, "certainty": "auth_required"}]
    monkeypatch.setattr("agent.main.discover_camera", lambda task: found)
    result = outcome(site, discover(site))
    assert result["state"] == "completed" and result["connections"][0]["port"] == 554


def test_snapshot_uses_saved_password(site, monkeypatch):
    seen = {}

    def diagnose(task, **kwargs):
        seen.update(task)
        return {"outcome": "online", "image": JPEG}

    monkeypatch.setattr("agent.main.diagnose", diagnose)
    job = site.client.post(f"{OPERATOR}/devices/{camera(site)}/snapshot")
    assert outcome(site, job)["image_available"]
    assert seen["password"] == LOGIN["password"]


def test_live_frames_reach_operator(site, monkeypatch):
    monkeypatch.setattr(
        "agent.main.diagnose", lambda task, **_: {"outcome": "online", "stream_task": task}
    )
    monkeypatch.setattr(
        "agent.main.relay", lambda task, send, *_: "online" if send(JPEG) else "offline"
    )
    job = site.client.post(f"{OPERATOR}/devices/{camera(site)}/live").json()["id"]
    site.agent.preview_once()
    site.agent.live_threads[0].join(10)
    state = site.client.post(f"{OPERATOR}/camera-previews/{job}/watch").json()
    assert (state["outcome"], state["image_version"]) == ("online", 1)
    # A finished view keeps no picture.
    assert site.client.get(f"{OPERATOR}/camera-previews/{job}/frame").status_code == 204
    assert site.client.get(f"{OPERATOR}/camera-previews/{job}/image").status_code == 404


def test_recorder_is_read_on_demand_and_periodically(site, monkeypatch):
    inspection = {
        "checks": [{"operation": "GetDeviceInformation", "state": "ok"}],
        "recordings": [],
        "model": "NVR",
    }
    monkeypatch.setattr("agent.main.inspect_recorder", lambda task, **_: inspection)
    body = {"location_id": site.location, "name": "NVR", "ip_address": "192.0.2.20", **LOGIN}
    recorder = post(site.client, "/recorders", body)["id"]
    result = outcome(site, site.client.post(f"{OPERATOR}/recorders/{recorder}/inspect"))
    assert result["recorder_inspection"]["model"] == "NVR"
    assert site.agent.request("GET", "recorders/next")["recorder"] is None
    set_probe(site, activated_at=utc_now())
    task = site.agent.request("GET", "recorders/next")["recorder"]
    saved = site.agent.request(
        "POST",
        f"recorders/{recorder}/status",
        json={"config_version": task["config_version"], "inspection": inspection},
    )
    assert saved == {"accepted": True}


def test_withdrawn_or_draining_probe_gets_no_camera_work(site):
    claim = WORK + "/camera-previews/claim"
    assert site.client.post(claim).status_code == 401
    assert discover(site).status_code == 202
    set_probe(site, draining_at=utc_now())
    assert discover(site).status_code == 409
    answer = site.client.post(claim, headers=site.identity | {"X-Probe-Discovery": "1"})
    assert answer.json() == {"test": None}
    set_probe(site, draining_at=None, token_revoked=True)
    assert site.client.post(claim, headers=site.identity).status_code == 403


def test_result_for_another_probe_is_refused(site):
    foreign = base64.b64encode(JPEG).decode()
    url = f"{WORK}/camera-previews/{uuid.uuid4()}/result"
    body = {"outcome": "online", "image": foreign}
    assert site.client.post(url, headers=site.identity, json=body).status_code == 404


def test_probe_reports_its_lan_address(site):
    site.agent.cfg = {"server_url": "https://127.0.0.1:19443"}
    assert site.agent.lan_ip() == "127.0.0.1"
    site.agent.cfg = {"server_url": "https://centrala.invalid"}
    assert site.agent.lan_ip() is None
    site.agent.cfg = {}
    assert site.agent.lan_ip() is None
    set_probe(site, lan_ip="192.0.2.7")
    assert site.client.get(f"{OPERATOR}/probes").json()[0]["lan_ip"] == "192.0.2.7"
