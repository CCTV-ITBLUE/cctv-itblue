import re
import threading
from types import SimpleNamespace
from xml.etree import ElementTree as XML

import httpx
import pytest

from agent import diagnostics, onvif


@pytest.mark.parametrize(
    ("profile", "path"),
    [
        ("bcs", "/cam/realmonitor?channel=1&subtype=0"),
        ("hikvision", "/Streaming/Channels/101"),
    ],
)
def test_manufacturer_defaults_reach_probe(fleet, profile, path):
    payload = {
        "name": profile,
        "location_id": fleet.location,
        "ip_address": "192.0.2.20",
        "camera_profile": profile,
    }
    created = fleet.client.post("/api/v1/devices", json=payload)
    assert created.status_code == 201
    response = fleet.client.get("/api/v1/probes/tasks", headers=fleet.headers)
    item = next(x for x in response.json()["devices"] if x["id"] == created.json()["id"])
    assert item["camera_profile"] == profile
    assert item["rtsp_path"] == path


def test_onvif_requires_updated_probe_and_survives_legacy_edit(fleet):
    payload = {
        "name": "Kamera ONVIF",
        "location_id": fleet.location,
        "ip_address": "192.0.2.30",
        "camera_profile": "onvif",
        "onvif_port": 8443,
        "onvif_tls": True,
    }
    created = fleet.client.post("/api/v1/devices", json=payload)
    assert created.status_code == 201
    device_id = created.json()["id"]
    response = fleet.client.get("/api/v1/probes/tasks", headers=fleet.headers)
    assert device_id not in {device["id"] for device in response.json()["devices"]}

    legacy = {key: value for key, value in payload.items() if not key.startswith("onvif")}
    legacy.pop("camera_profile")
    response = fleet.client.put(f"/api/v1/devices/{device_id}", json=legacy)
    assert response.status_code == 200
    response = fleet.client.get(
        "/api/v1/probes/tasks", headers={**fleet.headers, "X-Probe-ONVIF": "1"}
    )
    camera = next(x for x in response.json()["devices"] if x["id"] == device_id)
    assert (camera["camera_profile"], camera["onvif_port"], camera["onvif_tls"]) == (
        "onvif",
        8443,
        True,
    )
    saved_bcs = {**payload, "camera_profile": "bcs"}
    assert fleet.client.put(f"/api/v1/devices/{device_id}", json=saved_bcs).status_code == 200
    live_headers = {**fleet.headers, "X-Probe-Live": "1"}
    claim = "/api/v1/probes/camera-previews/claim"
    assert fleet.client.post(claim, headers=live_headers).json() == {"test": None}
    live = fleet.client.post(f"/api/v1/devices/{device_id}/live", json={"profile_token": "sub"})
    assert live.status_code == 202
    test = fleet.client.post(claim, headers=live_headers).json()["test"]
    assert test["live"] and test["task"]["profile_token"] == "sub"
    assert test["task"]["camera_profile"] == "onvif"
    saved = next(x for x in fleet.client.get("/api/v1/devices").json() if x["id"] == device_id)
    assert saved["camera_profile"] == "bcs"


def test_onvif_diagnostic_resolves_media_and_uses_rtsp(monkeypatch):
    calls = []

    def handle(request):
        operation = re.search(r'/([^/"]+)"$', request.headers["Content-Type"])[1]
        calls.append((operation, request.url))
        root = XML.fromstring(request.content)
        assert root.findtext(f".//{{{onvif.WSSE}}}Username") == "operator"
        assert "test-password" not in request.content.decode()
        if operation == "GetCapabilities":
            namespace = onvif.DEVICE
            body = (
                "<Capabilities><tt:Media><tt:XAddr>http://another-host:8080/media"
                "</tt:XAddr></tt:Media></Capabilities>"
            )
        elif operation == "GetProfiles":
            if "Authorization" not in request.headers:
                return httpx.Response(
                    401,
                    headers={"WWW-Authenticate": 'Digest realm="camera", nonce="test", qop="auth"'},
                )
            assert request.headers["Authorization"].startswith("Digest ")
            namespace = onvif.MEDIA
            body = (
                '<Profiles token="main"><tt:VideoEncoderConfiguration/></Profiles>'
                '<Profiles token="sub"><tt:VideoEncoderConfiguration/></Profiles>'
            )
        else:
            namespace = onvif.MEDIA
            assert root.findtext(f".//{{{onvif.MEDIA}}}ProfileToken") == "sub"
            body = "<MediaUri><tt:Uri>rtsp://other-host:8554/live?a=1</tt:Uri></MediaUri>"
        content = (
            f'<s:Envelope xmlns:s="{onvif.SOAP}" xmlns:tt="{onvif.SCHEMA}"><s:Body>'
            f'<{operation}Response xmlns="{namespace}">{body}</{operation}Response>'
            "</s:Body></s:Envelope>"
        )
        return httpx.Response(200, stream=httpx.ByteStream(content.encode()))

    client = httpx.Client(transport=httpx.MockTransport(handle))
    monkeypatch.setattr(onvif.httpx, "Client", lambda **_: client)
    monkeypatch.setattr(diagnostics, "ping", lambda _: (True, 1))
    monkeypatch.setattr(diagnostics, "tcp", lambda ip, port: (ip, port) == ("192.0.2.1", 8554))
    monkeypatch.setattr(diagnostics, "authenticate", lambda _: True)
    monkeypatch.setattr(
        diagnostics,
        "frame",
        lambda task, **_: diagnostics.rtsp_url(task) == "rtsp://192.0.2.1:8554/live?a=1",
    )
    task = {
        "ip_address": "192.0.2.1",
        "camera_profile": "onvif",
        "username": "operator",
        "password": "test-password",
        "onvif_tls": False,
        "onvif_port": 8000,
        "profile_token": "sub",
    }
    assert diagnostics.diagnose(task)["outcome"] == "online"
    assert [(op, url.host, url.port, url.path) for op, url in calls] == [
        ("GetCapabilities", "192.0.2.1", 8000, "/onvif/device_service"),
        ("GetProfiles", "192.0.2.1", 8080, "/media"),
        ("GetProfiles", "192.0.2.1", 8080, "/media"),
        ("GetStreamUri", "192.0.2.1", 8080, "/media"),
    ]


def test_onvif_denial_does_not_count_as_failed_rtsp_login(monkeypatch):
    def denied(_):
        raise ValueError("ONVIF fault")

    monkeypatch.setattr(diagnostics, "ping", lambda _: (True, None))
    monkeypatch.setattr(diagnostics, "stream_task", denied)
    monkeypatch.setattr(diagnostics, "authenticate", lambda _: pytest.fail("No RTSP URI"))
    result = diagnostics.diagnose({"camera_profile": "onvif", "ip_address": "192.0.2.1"})
    assert result["outcome"] == "unknown"
    assert result["auth_ok"] is None


def test_onvif_soap_fault_in_http_500_shows_operation_and_cause():
    fault = (
        f'<s:Envelope xmlns:s="{onvif.SOAP}"><s:Body><s:Fault><s:Code>'
        "<s:Value>s:Sender</s:Value><s:Subcode><s:Value>ter:NotAuthorized</s:Value>"
        "</s:Subcode></s:Code></s:Fault></s:Body></s:Envelope>"
    )
    transport = httpx.MockTransport(
        lambda _: httpx.Response(500, stream=httpx.ByteStream(fault.encode()))
    )
    with httpx.Client(transport=transport) as client, pytest.raises(onvif.OnvifError) as error:
        onvif.call(
            client, "http://192.0.2.1/onvif/media", onvif.MEDIA, "GetProfiles", {}, lambda _: None
        )
    assert error.value.feedback() == {
        "detail": "onvif_auth",
        "onvif_operation": "GetProfiles",
        "onvif_http_status": 500,
    }


def test_preview_is_claimed_by_probe_without_creating_camera_or_monitoring_result(
    fleet, monkeypatch
):
    from agent.main import Probe

    client = fleet.client
    before = len(client.get("/api/v1/devices").json())
    payload = {
        "location_id": fleet.location,
        "ip_address": "192.0.2.77",
        "camera_profile": "bcs",
        "username": "camera-user",
        "password": "preview-password",
    }
    claim = "/api/v1/probes/camera-previews/claim"
    previews = "/api/v1/camera-previews"
    assert client.post(previews, json=payload).status_code == 409
    assert client.post(claim, headers=fleet.headers).json() == {"test": None}
    response = client.post(previews, json=payload)
    assert response.status_code == 202
    preview_id = response.json()["id"]
    assert client.get(f"{previews}/{preview_id}").json()["state"] == "pending"
    assert client.post(previews, json=payload).status_code == 409

    def request(method, path, *, headers=None, **kwargs):
        response = client.request(
            method, f"/api/v1/probes/{path}", headers={**fleet.headers, **(headers or {})}, **kwargs
        )
        assert response.status_code == 200
        return response.json()

    def diagnose(task, *, explain):
        assert explain is True
        assert task["rtsp_path"] == "/cam/realmonitor?channel=1&subtype=0"
        assert task["password"] == "preview-password"
        assert "password_encrypted" not in task
        assert client.get(f"{previews}/{preview_id}").json()["state"] == "running"
        assert client.post(claim, headers=fleet.headers).json() == {"test": None}
        return {"outcome": "online"}

    probe = Probe.__new__(Probe)
    probe.diagnostic_lock = threading.Lock()
    probe.request = request
    monkeypatch.setattr("agent.main.diagnose", diagnose)
    probe.preview_once()
    assert client.get(f"{previews}/{preview_id}").json() == {
        "state": "completed",
        "outcome": "online",
    }
    assert len(client.get("/api/v1/devices").json()) == before
    with fleet.sessions() as db:
        from sqlalchemy import select

        from app.kernel.models import TestLog

        assert db.scalar(select(TestLog.id)) is None


def test_camera_discovery_runs_on_assigned_probe_without_credentials(fleet, monkeypatch):
    from agent import camera_discovery
    from agent.main import Probe

    client = fleet.client
    claim = "/api/v1/probes/camera-previews/claim"
    capable = {**fleet.headers, "X-Probe-Discovery": "1"}
    assert client.post(claim, headers=capable).json() == {"test": None}
    request_path = "/api/v1/camera-previews/discover"
    payload = {"location_id": fleet.location, "ip_address": "192.0.2.77", "onvif_port": 9000}
    assert client.post(request_path, json={**payload, "password": "forbidden"}).status_code == 422
    response = client.post(request_path, json=payload)
    assert response.status_code == 202

    def onvif_candidate(ip, port, tls):
        assert ip == payload["ip_address"]
        if port == 9000 and not tls:
            return {"protocol": "onvif", "port": port, "certainty": "confirmed"}
        return None

    def rtsp_candidate(ip, port, path):
        assert ip == payload["ip_address"] and path == "/"
        if port == 554:
            return {"protocol": "rtsp", "port": port, "certainty": "auth_required"}
        return None

    def request(method, path, *, headers=None, **kwargs):
        response = client.request(
            method, f"/api/v1/probes/{path}", headers={**fleet.headers, **(headers or {})}, **kwargs
        )
        assert response.status_code == 200
        if path.endswith("/claim"):
            assert "password" not in response.json()["test"]["task"]
        return response.json()

    monkeypatch.setattr(camera_discovery, "onvif_candidate", onvif_candidate)
    monkeypatch.setattr(camera_discovery, "rtsp_candidate", rtsp_candidate)
    probe = Probe.__new__(Probe)
    probe.request = request
    probe.preview_once()
    result = client.get("/api/v1/camera-previews/" + response.json()["id"]).json()
    assert [(item["protocol"], item["port"]) for item in result["connections"]] == [
        ("onvif", 9000),
        ("rtsp", 554),
    ]


def test_snapshot_is_requested_by_operator_and_uploaded_by_probe(fleet, monkeypatch):
    from agent.main import Probe

    client = fleet.client
    snapshot = f"/api/v1/devices/{fleet.device}/snapshot"
    claim = "/api/v1/probes/camera-previews/claim"
    assert client.post(claim, headers=fleet.headers).json() == {"test": None}
    assert client.post(snapshot).status_code == 409
    capable = {**fleet.headers, "X-Probe-Snapshot": "1"}
    assert client.post(claim, headers=capable).json() == {"test": None}
    response = client.post(snapshot)
    assert response.status_code == 202
    preview_id = response.json()["id"]
    status_url = f"/api/v1/camera-previews/{preview_id}"
    image_url = status_url + "/image"
    assert client.get(image_url).status_code == 404
    jpeg = b"\xff\xd8example jpeg\xff\xd9"

    def request(method, path, *, headers=None, **kwargs):
        response = client.request(
            method, f"/api/v1/probes/{path}", headers={**fleet.headers, **(headers or {})}, **kwargs
        )
        assert response.status_code == 200
        return response.json()

    def diagnose(task, *, explain, snapshot):
        assert explain and snapshot
        assert task["password"] == "camera-secret"
        return {"outcome": "online", "image": jpeg}

    probe = Probe.__new__(Probe)
    probe.diagnostic_lock = threading.Lock()
    probe.request = request
    monkeypatch.setattr("agent.main.diagnose", diagnose)
    probe.preview_once()

    assert client.get(status_url).json() == {
        "state": "completed",
        "outcome": "online",
        "image_available": True,
    }
    image = client.get(image_url)
    assert image.content == jpeg
    assert image.headers["content-type"] == "image/jpeg"
    assert image.headers["cache-control"] == "no-store"
    client.cookies.clear()
    assert client.get(image_url).status_code == 401


def test_live_view_relays_new_frames_until_operator_closes(fleet, monkeypatch):
    import threading

    from agent.main import Probe

    client = fleet.client
    claim = "/api/v1/probes/camera-previews/claim"
    capable = {**fleet.headers, "X-Probe-Live": "1"}
    assert client.post(claim, headers=capable).json() == {"test": None}
    response = client.post(f"/api/v1/devices/{fleet.device}/live")
    assert response.status_code == 202
    live_id = response.json()["id"]
    operator_path = f"/api/v1/camera-previews/{live_id}"
    test = client.post(claim, headers=capable).json()["test"]
    assert test["live"] and test["id"] != live_id  # the probe never learns who is watching

    def request(method, path, *, headers=None, timeout=None, **kwargs):
        response = client.request(
            method, f"/api/v1/probes/{path}", headers={**fleet.headers, **(headers or {})}, **kwargs
        )
        if response.status_code == 404:
            raise httpx.HTTPStatusError("closed", request=response.request, response=response)
        assert response.status_code == 200
        return response

    def decode(task, *, explain, connect_only):
        assert explain and connect_only
        return {"outcome": "online", "stream_task": task}

    def relay(task, send, stopping):
        assert task["password"] == "camera-secret"
        assert not stopping()
        for sequence in (1, 2):
            image = b"\xff\xd8" + bytes([sequence]) + b"\xff\xd9"
            assert send(image)
            status = client.post(operator_path + "/watch").json()
            assert status["image_version"] == sequence
            frame = client.get(operator_path + f"/frame?after={sequence - 1}")
            assert frame.content == image and frame.headers["x-frame-version"] == str(sequence)
        assert client.delete(operator_path + "/watch").status_code == 204
        assert not send(image)
        assert client.get(operator_path + "/frame").status_code == 404
        return "online"

    probe = Probe.__new__(Probe)
    probe.stop, probe.finished = threading.Event(), False
    probe.stream_client = lambda: SimpleNamespace(
        post=lambda path, **kwargs: request("POST", path, **kwargs), close=lambda: None
    )
    monkeypatch.setattr("agent.main.diagnose", decode)
    monkeypatch.setattr("agent.main.relay", relay)
    probe.live_once(test)


def test_live_decoder_outputs_successive_jpegs_from_one_capture(monkeypatch):
    import io
    import json
    import queue
    import threading
    from types import SimpleNamespace

    import cv2
    import numpy as np

    from agent import frame, live

    frames = iter([np.full((16, 16, 3), level, np.uint8) for level in (40, 180)])

    class Capture:
        def isOpened(self):  # noqa: N802 - OpenCV's name
            return True

        def read(self):
            image = next(frames, None)
            return image is not None, image

        def release(self):
            pass

    stdout = io.BytesIO()
    ticks = iter((1.0, 2.0))
    monkeypatch.setattr(frame, "time", SimpleNamespace(monotonic=lambda: next(ticks)))
    monkeypatch.setattr(cv2, "VideoCapture", lambda *_: Capture())
    task = {"ip_address": "192.0.2.1", "rtsp_port": 554, "rtsp_path": "/test", "live": True}
    with monkeypatch.context() as stdio:
        stdio.setattr(frame.sys, "stdin", io.StringIO(json.dumps(task)))
        stdio.setattr(frame.sys, "stdout", SimpleNamespace(buffer=stdout))
        assert frame.main() == 1
    stdout.seek(0)
    received = queue.Queue()
    finished = threading.Event()
    live.read_frames(stdout, received, finished)
    assert finished.is_set()
    assert received.qsize() == 2
    for level in (40, 180):
        image = cv2.imdecode(np.frombuffer(received.get_nowait(), dtype=np.uint8), cv2.IMREAD_COLOR)
        assert image.mean() == pytest.approx(level, abs=1)


def test_read_camera_parameters_before_save(fleet, monkeypatch):
    from agent.main import Probe

    client = fleet.client
    before = len(client.get("/api/v1/devices").json())
    claim = "/api/v1/probes/camera-previews/claim"
    capable = {**fleet.headers, "X-Probe-Parameters": "1"}
    assert client.post(claim, headers=capable).json() == {"test": None}
    response = client.post(
        "/api/v1/camera-previews",
        json={
            "location_id": fleet.location,
            "ip_address": "192.0.2.77",
            "camera_profile": "bcs",
            "read_parameters": True,
        },
    )
    assert response.status_code == 202
    data = {
        "manufacturer": "BCS",
        "model": "Test",
        "firmware": "1.0",
        "serial_number": "123",
        "profiles": [
            {
                "token": "sub",
                "name": "Sub",
                "codec": "H264",
                "width": 720,
                "height": 576,
                "fps": 25,
                "bitrate_kbps": 512,
            }
        ],
    }

    def request(method, path, *, headers=None, **kwargs):
        response = client.request(
            method, f"/api/v1/probes/{path}", headers={**fleet.headers, **(headers or {})}, **kwargs
        )
        assert response.status_code == 200
        return response.json()

    probe = Probe.__new__(Probe)
    probe.request = request

    def read_parameters(task):
        assert task["camera_profile"] == "onvif"
        return data

    monkeypatch.setattr("agent.main.read_parameters", read_parameters)
    probe.preview_once()
    status = client.get("/api/v1/camera-previews/" + response.json()["id"]).json()
    assert status["parameters"] == data
    assert len(client.get("/api/v1/devices").json()) == before
