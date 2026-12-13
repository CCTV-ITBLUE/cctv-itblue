import http.server
import socketserver
import threading
from contextlib import contextmanager

import agent.camera_discovery as camera_discovery
from agent.camera_discovery import discover_camera, onvif_candidate, rtsp_candidate
from agent.onvif import DEVICE, SCHEMA, SOAP


def soap_envelope(namespace, operation, inner_xml=""):
    return (
        f'<soap:Envelope xmlns:soap="{SOAP}"><soap:Body>'
        f'<ns:{operation}Response xmlns:ns="{namespace}">{inner_xml}</ns:{operation}Response>'
        f"</soap:Body></soap:Envelope>"
    ).encode()


@contextmanager
def onvif_server(respond):
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length)
            status, response_body = respond(body.decode("utf-8", "ignore"))
            self.send_response(status)
            self.send_header("Content-Type", "application/soap+xml")
            self.send_header("Content-Length", str(len(response_body)))
            self.end_headers()
            self.wfile.write(response_body)

        def log_message(self, *_args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        thread.join()


def test_onvif_candidate_skips_closed_port(monkeypatch):
    monkeypatch.setattr(camera_discovery, "tcp", lambda *_: False)
    assert onvif_candidate("192.0.2.30", 80, False) is None


def test_onvif_candidate_confirms_when_media_service_present(monkeypatch):
    def respond(body):
        if "GetDeviceInformation" in body:
            return 200, soap_envelope(DEVICE, "GetDeviceInformation")
        return 200, soap_envelope(
            DEVICE,
            "GetCapabilities",
            f'<Capabilities><tt:Media xmlns:tt="{SCHEMA}">'
            f"<tt:XAddr>http://127.0.0.1/media</tt:XAddr></tt:Media></Capabilities>",
        )

    monkeypatch.setattr(camera_discovery, "tcp", lambda *_: True)
    with onvif_server(respond) as port:
        monkeypatch.setattr(
            camera_discovery,
            "device_endpoint",
            lambda _task: ("127.0.0.1", f"http://127.0.0.1:{port}"),
        )
        result = onvif_candidate("127.0.0.1", port, False)
    assert result["certainty"] == "confirmed"
    assert result["requires_login"] is False


def test_onvif_candidate_reports_possible_onvif_on_auth_challenge(monkeypatch):
    monkeypatch.setattr(camera_discovery, "tcp", lambda *_: True)
    with onvif_server(lambda _b: (401, b"")) as port:
        monkeypatch.setattr(
            camera_discovery,
            "device_endpoint",
            lambda _task: ("127.0.0.1", f"http://127.0.0.1:{port}"),
        )
        result = onvif_candidate("127.0.0.1", port, False)
    assert result == {
        "protocol": "onvif",
        "port": port,
        "tls": False,
        "certainty": "possible_onvif",
        "requires_login": True,
    }


def test_onvif_candidate_detects_recorder_capability(monkeypatch):
    def respond(body):
        if "GetDeviceInformation" in body:
            return 200, soap_envelope(DEVICE, "GetDeviceInformation")
        return 200, soap_envelope(
            DEVICE,
            "GetCapabilities",
            f"<Capabilities>"
            f'<tt:Media xmlns:tt="{SCHEMA}"><tt:XAddr>http://127.0.0.1/media</tt:XAddr></tt:Media>'
            f'<tt:Recording xmlns:tt="{SCHEMA}"><tt:XAddr>http://127.0.0.1/rec</tt:XAddr></tt:Recording>'
            f'<tt:Receiver xmlns:tt="{SCHEMA}"><tt:XAddr>http://127.0.0.1/rcv</tt:XAddr></tt:Receiver>'
            f"</Capabilities>",
        )

    monkeypatch.setattr(camera_discovery, "tcp", lambda *_: True)
    with onvif_server(respond) as port:
        monkeypatch.setattr(
            camera_discovery,
            "device_endpoint",
            lambda _task: ("127.0.0.1", f"http://127.0.0.1:{port}"),
        )
        result = onvif_candidate("127.0.0.1", port, False)
    assert result["suggested_kind"] == "recorder"
    assert result["requires_login"] is False


def test_rtsp_candidate_confirms_sdp_response():
    class Handler(socketserver.BaseRequestHandler):
        def handle(self):
            self.request.recv(4096)
            self.request.sendall(
                b"RTSP/1.0 200 OK\r\nCSeq: 1\r\nContent-Type: application/sdp\r\n\r\n"
            )

    with socketserver.TCPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        result = rtsp_candidate("127.0.0.1", server.server_address[1], "/live")
        server.shutdown()
        thread.join()
    assert result == {
        "protocol": "rtsp",
        "port": server.server_address[1],
        "certainty": "confirmed",
        "path": "/live",
        "requires_login": False,
    }


def test_rtsp_candidate_flags_auth_required():
    class Handler(socketserver.BaseRequestHandler):
        def handle(self):
            self.request.recv(4096)
            self.request.sendall(
                b"RTSP/1.0 401 Unauthorized\r\nCSeq: 1\r\n"
                b'WWW-Authenticate: Basic realm="cam"\r\n\r\n'
            )

    with socketserver.TCPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        result = rtsp_candidate("127.0.0.1", server.server_address[1], "/live")
        server.shutdown()
        thread.join()
    assert result["certainty"] == "auth_required"
    assert result["requires_login"] is True


def test_rtsp_candidate_returns_none_on_connection_refused():
    import socket

    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.bind(("127.0.0.1", 0))
    closed_port = probe.getsockname()[1]
    probe.close()
    assert rtsp_candidate("127.0.0.1", closed_port, "/live") is None


def test_discover_camera_sorts_confirmed_before_possible_before_unconfirmed(monkeypatch):
    def fake_onvif(ip, port, tls):
        if port == 80:
            return {"protocol": "onvif", "port": 80, "certainty": "possible_onvif"}
        if port == 443:
            return {"protocol": "onvif", "port": 443, "certainty": "confirmed"}
        return None

    def fake_rtsp(ip, port, path):
        return None

    monkeypatch.setattr(camera_discovery, "onvif_candidate", fake_onvif)
    monkeypatch.setattr(camera_discovery, "rtsp_candidate", fake_rtsp)
    task = {
        "ip_address": "192.0.2.40",
        "onvif_port": 80,
        "onvif_tls": False,
        "rtsp_port": 554,
        "rtsp_path": "/live",
    }
    result = discover_camera(task)
    assert [item["certainty"] for item in result] == ["confirmed", "possible_onvif"]


def test_discover_camera_deduplicates_repeated_ports(monkeypatch):
    calls = []

    def fake_onvif(ip, port, tls):
        calls.append(("onvif", port, tls))
        return None

    def fake_rtsp(ip, port, path):
        calls.append(("rtsp", port))
        return None

    monkeypatch.setattr(camera_discovery, "onvif_candidate", fake_onvif)
    monkeypatch.setattr(camera_discovery, "rtsp_candidate", fake_rtsp)
    task = {
        "ip_address": "192.0.2.40",
        "onvif_port": 80,
        "onvif_tls": False,
        "rtsp_port": 554,
        "rtsp_path": "/live",
    }
    discover_camera(task)
    onvif_ports = [c[1] for c in calls if c[0] == "onvif"]
    rtsp_ports = [c[1] for c in calls if c[0] == "rtsp"]
    assert onvif_ports.count(80) == 1  # task.onvif_port (80) duplicates the default 80 candidate
    assert rtsp_ports.count(554) == 1  # task.rtsp_port (554) duplicates the default 554 candidate
