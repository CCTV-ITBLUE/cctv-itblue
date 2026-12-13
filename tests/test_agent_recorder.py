import http.server
import json
import threading
from contextlib import contextmanager
from xml.etree import ElementTree as XML

import pytest

from agent.onvif import DEVICE, SCHEMA, SOAP
from agent.recorder import child, children, inspect_recorder, numbers, read_text


def soap_envelope(namespace, operation, inner_xml=""):
    return (
        f'<soap:Envelope xmlns:soap="{SOAP}"><soap:Body>'
        f'<ns:{operation}Response xmlns:ns="{namespace}">{inner_xml}</ns:{operation}Response>'
        f"</soap:Body></soap:Envelope>"
    ).encode()


@contextmanager
def recorder_server(soap_respond, lapi_respond=None):
    """Real loopback server answering both ONVIF SOAP POSTs and BCS LAPI GETs."""

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length)
            status, response_body = soap_respond(body.decode("utf-8", "ignore"))
            self.send_response(status)
            self.send_header("Content-Type", "application/soap+xml")
            self.send_header("Content-Length", str(len(response_body)))
            self.end_headers()
            self.wfile.write(response_body)

        def do_GET(self):
            status, response_body = lapi_respond(self.path)
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(response_body)))
            self.end_headers()
            self.wfile.write(response_body)

        def log_message(self, *_args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        thread.join()


@pytest.fixture
def task():
    return {
        "ip_address": "192.0.2.20",
        "onvif_port": 80,
        "onvif_tls": False,
        "username": "admin",
        "password": "secret",
    }


def test_children_child_and_read_text_ignore_namespace_prefix():
    root = XML.fromstring(
        f'<root xmlns:tt="{SCHEMA}"><tt:Manufacturer>Acme</tt:Manufacturer>'
        f"<tt:Manufacturer>Second</tt:Manufacturer></root>"
    )
    found = children(root, "Manufacturer")
    assert len(found) == 2
    assert read_text(root, "Manufacturer") == "Acme"
    assert child(root, "Missing") is None
    assert read_text(root, "Missing") == ""


def test_numbers_only_keeps_non_negative_ints():
    row = {"ID": 3, "TotalCapacity": -1, "RemainCapacity": "not-a-number", "Status": 0}
    result = numbers(
        row,
        {
            "id": "ID",
            "total_mb": "TotalCapacity",
            "free_mb": "RemainCapacity",
            "status_code": "Status",
        },
    )
    assert result == {"id": 3, "total_mb": None, "free_mb": None, "status_code": 0}


def test_inspect_recorder_status_only_skips_capabilities(monkeypatch, task):
    def soap_respond(body):
        assert "GetDeviceInformation" in body
        return 200, soap_envelope(
            DEVICE,
            "GetDeviceInformation",
            "<Manufacturer>Hikvision</Manufacturer><Model>DS-1</Model>",
        )

    with recorder_server(soap_respond) as url:
        monkeypatch.setattr("agent.recorder.device_endpoint", lambda _task: ("127.0.0.1", url))
        report = inspect_recorder(task, status_only=True)
    assert report["manufacturer"] == "Hikvision"
    assert report["model"] == "DS-1"
    assert report["checks"] == [{"operation": "GetDeviceInformation", "state": "ok"}]
    # status_only must not attempt GetCapabilities or any later probing.
    assert "storage_configurations" not in report


def test_inspect_recorder_detects_bcs_point_and_reads_lapi_disks(monkeypatch, task):
    def soap_respond(body):
        if "GetDeviceInformation" in body:
            return 200, soap_envelope(
                DEVICE,
                "GetDeviceInformation",
                "<Manufacturer>BCS</Manufacturer><Model>P-NVR04</Model>",
            )
        return 200, soap_envelope(DEVICE, "GetCapabilities", "<Capabilities/>")

    def lapi_respond(path):
        if "LocalHDDList" in path or "DetailInfos" in path:
            body = json.dumps(
                {
                    "Response": {
                        "ResponseCode": 0,
                        "StatusCode": 0,
                        "Data": {
                            "LocalHDDList": [
                                {
                                    "ID": 0,
                                    "TotalCapacity": 1000,
                                    "RemainCapacity": 500,
                                    "Status": 0,
                                    "SmartStatus": "OK",
                                }
                            ]
                        },
                    }
                }
            ).encode()
            return 200, body
        body = json.dumps(
            {
                "Response": {
                    "ResponseCode": 0,
                    "StatusCode": 0,
                    "Data": {"Statuses": [{"ID": 1, "RecordStatus": 1, "BitRate": 2048}]},
                }
            }
        ).encode()
        return 200, body

    with recorder_server(soap_respond, lapi_respond) as url:
        monkeypatch.setattr("agent.recorder.device_endpoint", lambda _task: ("127.0.0.1", url))
        report = inspect_recorder(task, status_only=True)
    assert report["disks"][0]["total_mb"] == 1000
    assert report["disks"][0]["smart_status"] == "OK"
    assert report["channel_statuses"][0]["bitrate_kbps"] == 2048
    assert {"operation": "BCS: dyski", "state": "ok", "http_status": 200} in report["checks"]


def test_inspect_recorder_bcs_lapi_auth_rejection_is_recorded(monkeypatch, task):
    def soap_respond(body):
        if "GetDeviceInformation" in body:
            return 200, soap_envelope(
                DEVICE,
                "GetDeviceInformation",
                "<Manufacturer>BCS</Manufacturer><Model>P-NVR04</Model>",
            )
        return 200, soap_envelope(DEVICE, "GetCapabilities", "<Capabilities/>")

    def lapi_respond(_path):
        return 401, b""

    with recorder_server(soap_respond, lapi_respond) as url:
        monkeypatch.setattr("agent.recorder.device_endpoint", lambda _task: ("127.0.0.1", url))
        report = inspect_recorder(task, status_only=True)
    assert {"operation": "BCS: dyski", "state": "onvif_auth", "http_status": 401} in report[
        "checks"
    ]
    assert "disks" not in report


def test_inspect_recorder_stops_after_auth_rejection(monkeypatch, task):
    def soap_respond(_body):
        return 401, b""

    with recorder_server(soap_respond) as url:
        monkeypatch.setattr("agent.recorder.device_endpoint", lambda _task: ("127.0.0.1", url))
        report = inspect_recorder(task)
    assert report["checks"][0] == {
        "operation": "GetDeviceInformation",
        "state": "onvif_auth",
        "http_status": 401,
    }
    # GetCapabilities is probed "publicly" (no credentials) even after an auth
    # rejection, but capabilities is still None here, so storage/media/search/
    # recording are never probed.
    assert report["checks"][1]["operation"] == "GetCapabilities"
    assert "storage_configurations" not in report
