import threading
from xml.etree import ElementTree as XML

import httpx

from agent import recorder as recorder_agent
from agent.main import Probe


def test_recorder_is_stored_in_location_and_inspected_by_assigned_probe(fleet, monkeypatch):
    client = fleet.client
    response = client.post(
        "/api/v1/recorders",
        json={
            "location_id": fleet.location,
            "name": "NVR",
            "ip_address": "192.0.2.150",
            "onvif_port": 65000,
        },
    )
    assert response.status_code == 201
    recorder = response.json()["id"]
    assert client.post(f"/api/v1/recorders/{recorder}/inspect").status_code == 409
    entry = client.get("/api/v1/recorders").json()[0]
    assert entry["location_id"] == fleet.location and entry["onvif_port"] == 65000
    payload = {
        key: entry[key] for key in ("location_id", "name", "ip_address", "onvif_port", "onvif_tls")
    }
    response = client.put(
        f"/api/v1/recorders/{recorder}",
        json={**payload, "username": "nvr-user", "password": "nvr-test-password"},
    )
    assert response.status_code == 200
    listing = client.get("/api/v1/recorders")
    assert listing.json()[0]["password_configured"] and "nvr-test-password" not in listing.text
    claim = "/api/v1/probes/camera-previews/claim"
    capable = {**fleet.headers, "X-Probe-Recorder": "1"}
    assert client.post(claim, headers=capable).json() == {"test": None}
    job = client.post(f"/api/v1/recorders/{recorder}/inspect")
    assert job.status_code == 202
    probes = client.get("/api/v1/probes/tasks", headers=fleet.headers).json()["devices"]
    assert all(device["id"] != recorder for device in probes)

    def request(method, path, *, headers=None, **kwargs):
        response = client.request(
            method, f"/api/v1/probes/{path}", headers={**fleet.headers, **(headers or {})}, **kwargs
        )
        assert response.status_code == 200
        return response.json()

    def inspect(task):
        assert task["onvif_port"] == 65000 and task["password"] == "nvr-test-password"
        return {
            "model": "Test NVR",
            "checks": [{"operation": "GetDeviceInformation", "state": "ok"}],
            "recordings": [],
        }

    probe = Probe.__new__(Probe)
    probe.recorder_lock = threading.Lock()
    probe.request = request
    monkeypatch.setattr("agent.main.inspect_recorder", inspect)
    probe.preview_once()
    result = client.get("/api/v1/camera-previews/" + job.json()["id"]).json()
    assert result["recorder_inspection"]["model"] == "Test NVR"
    task = client.get("/api/v1/probes/recorders/next", headers=fleet.headers).json()["recorder"]
    assert task["id"] == recorder
    result_payload = {
        "config_version": task["config_version"],
        "inspection": {
            "checks": [{"operation": "GetDeviceInformation", "state": "ok"}],
            "recordings": [],
            "disks": [{"id": 1, "status_code": 3, "total_mb": 100, "free_mb": 10}],
        },
    }
    status_url = f"/api/v1/probes/recorders/{recorder}/status"
    assert client.post(status_url, json=result_payload, headers=fleet.headers).json()["accepted"]
    assert (
        client.get("/api/v1/probes/recorders/next", headers=fleet.headers).json()["recorder"]
        is None
    )
    status = client.get("/api/v1/recorders").json()[0]
    assert status["status"] == "online" and status["disks"][0]["smart_status"] is None
    assert (
        client.put(
            f"/api/v1/recorders/{recorder}",
            json={
                **payload,
                "username": "nvr-user",
                "password": "new-nvr-password",
            },
        ).status_code
        == 200
    )
    assert not client.post(status_url, json=result_payload, headers=fleet.headers).json()[
        "accepted"
    ]


def test_recorder_follows_recording_services_under_capabilities_extension(monkeypatch):
    seen = []

    def call(client, url, namespace, operation, task, fill):
        seen.append((operation, url))
        return XML.fromstring(
            {
                "GetCapabilities": """<Response><Capabilities><Extension>
              <Search><XAddr>http://reported-host:65000/onvif/search</XAddr></Search>
              <Recording><XAddr>http://reported-host:65000/onvif/recording</XAddr></Recording>
            </Extension></Capabilities></Response>""",
                "GetRecordingSummary": (
                    "<Response><Summary><DataUntil>2026-01-01</DataUntil></Summary></Response>"
                ),
                "GetDeviceInformation": "<Response><Model>NVR</Model></Response>",
            }.get(operation, "<Response/>")
        )

    monkeypatch.setattr(recorder_agent, "call", call)
    report = recorder_agent.inspect_recorder(
        {
            "ip_address": "192.0.2.150",
            "onvif_port": 65000,
            "onvif_tls": False,
        }
    )
    assert ("GetRecordingJobs", "http://192.0.2.150:65000/onvif/recording") in seen
    assert report["latest_recording"] == "2026-01-01"


def test_bcs_point_reads_disk_and_channel_state_even_with_html_content_type():
    def handle(request):
        assert request.method == "GET"
        if request.url.path.endswith("/DetailInfos"):
            result = {
                "LocalHDDList": [
                    {"ID": 1, "TotalCapacity": 4000, "RemainCapacity": 10, "Status": 3}
                ]
            }
        else:
            assert request.url.path.endswith("/RecordStatus")
            result = {"Statuses": [{"ID": 2, "RecordStatus": 1}, {"ID": 3, "RecordStatus": 0}]}
        return httpx.Response(
            200,
            headers={"Content-Type": "text/html"},
            json={"Response": {"ResponseCode": 0, "StatusCode": 0, "Data": result}},
        )

    report = {"checks": []}
    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        recorder_agent.read_bcs_point(
            client,
            "http://192.0.2.150:65000/onvif/device_service",
            {"username": "nvr-user", "password": "test-password"},
            report,
        )
    assert report["disks"] == [{"id": 1, "total_mb": 4000, "free_mb": 10, "status_code": 3}]
    assert [row["status_code"] for row in report["channel_statuses"]] == [1, 0]
