import http.server
import threading
import time
from contextlib import contextmanager

import httpx
import pytest

from agent.onvif import (
    DEVICE,
    MEDIA,
    SCHEMA,
    SOAP,
    OnvifError,
    call,
    camera_url,
    device_endpoint,
    media_profiles,
    stream_task,
)


def soap_envelope(namespace, operation, inner_xml=""):
    return (
        f'<soap:Envelope xmlns:soap="{SOAP}"><soap:Body>'
        f'<ns:{operation}Response xmlns:ns="{namespace}">{inner_xml}</ns:{operation}Response>'
        f"</soap:Body></soap:Envelope>"
    ).encode()


def soap_fault(code):
    return (
        f'<soap:Envelope xmlns:soap="{SOAP}"><soap:Body><soap:Fault>'
        f"<soap:Code><soap:Value>soap:Sender</soap:Value>"
        f"<soap:Subcode><soap:Value>ter:{code}</soap:Value></soap:Subcode></soap:Code>"
        f"</soap:Fault></soap:Body></soap:Envelope>"
    ).encode()


@contextmanager
def soap_server(respond):
    """A real loopback HTTP server, so client.stream()/iter_raw() exercises genuine streaming."""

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
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        thread.join()


@pytest.fixture
def task():
    return {"ip_address": "192.0.2.10", "onvif_port": 80, "onvif_tls": False}


def test_device_endpoint_formats_plain_and_ipv6_host():
    host, url = device_endpoint({"ip_address": "192.0.2.10", "onvif_port": 80, "onvif_tls": False})
    assert host == "192.0.2.10"
    assert url == "http://192.0.2.10:80/onvif/device_service"
    host, url = device_endpoint({"ip_address": "::1", "onvif_port": 443, "onvif_tls": True})
    assert host == "[::1]"
    assert url == "https://[::1]:443/onvif/device_service"


def test_camera_url_rejects_control_characters_wrong_scheme_and_empty_input():
    with pytest.raises(ValueError):
        camera_url("http://host/\x00path", {"http"})
    with pytest.raises(ValueError):
        camera_url("http://host/path", {"https"})
    with pytest.raises(ValueError):
        camera_url("", {"http"})
    parsed = camera_url("rtsp://cam.example:554/live", {"rtsp"})
    assert parsed.hostname == "cam.example" and parsed.port == 554


def test_call_translates_http_401_to_onvif_auth(task):
    with soap_server(lambda _body: (401, b"")) as url, httpx.Client(timeout=3) as client:
        with pytest.raises(OnvifError) as exc:
            call(client, url, DEVICE, "GetDeviceInformation", task, lambda _: None)
    assert exc.value.detail == "onvif_auth"
    assert exc.value.status == 401


def test_call_translates_soap_fault_codes(task):
    body = soap_fault("MessageExpired")
    with soap_server(lambda _b: (500, body)) as url, httpx.Client(timeout=3) as client:
        with pytest.raises(OnvifError) as exc:
            call(client, url, DEVICE, "GetDeviceInformation", task, lambda _: None)
    assert exc.value.detail == "onvif_clock"


def test_call_translates_unsupported_action_fault(task):
    body = soap_fault("ActionNotSupported")
    with soap_server(lambda _b: (500, body)) as url, httpx.Client(timeout=3) as client:
        with pytest.raises(OnvifError) as exc:
            call(client, url, DEVICE, "GetDeviceInformation", task, lambda _: None)
    assert exc.value.detail == "onvif_unsupported"


def test_call_translates_timeout(task):
    def slow_respond(_body):
        time.sleep(0.5)
        return 200, soap_envelope(DEVICE, "GetDeviceInformation")

    with soap_server(slow_respond) as url, httpx.Client(timeout=0.1) as client:
        with pytest.raises(OnvifError) as exc:
            call(client, url, DEVICE, "GetDeviceInformation", task, lambda _: None)
    assert exc.value.detail == "onvif_timeout"


def test_call_translates_connection_refused_to_transport_error(task):
    import socket

    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.bind(("127.0.0.1", 0))
    closed_port = probe.getsockname()[1]
    probe.close()

    with httpx.Client(timeout=3) as client:
        with pytest.raises(OnvifError) as exc:
            call(
                client,
                f"http://127.0.0.1:{closed_port}",
                DEVICE,
                "GetDeviceInformation",
                task,
                lambda _: None,
            )
    assert exc.value.detail == "onvif_transport"


def test_oversized_response_is_rejected(task):
    body = b"<a>" + b"x" * (1024 * 1024) + b"</a>"
    with soap_server(lambda _b: (200, body)) as url, httpx.Client(timeout=3) as client:
        with pytest.raises(OnvifError) as exc:
            call(client, url, DEVICE, "GetDeviceInformation", task, lambda _: None)
    assert exc.value.detail == "onvif_response"


def test_malformed_xml_body_is_reported_as_onvif_response(task):
    with soap_server(lambda _b: (200, b"not xml at all")) as url, httpx.Client(timeout=3) as client:
        with pytest.raises(OnvifError) as exc:
            call(client, url, DEVICE, "GetDeviceInformation", task, lambda _: None)
    assert exc.value.detail == "onvif_response"


def test_media_profiles_filters_profiles_without_encoder(task):
    def respond(body):
        if "GetCapabilities" in body:
            return 200, soap_envelope(
                DEVICE,
                "GetCapabilities",
                f'<Capabilities><tt:Media xmlns:tt="{SCHEMA}">'
                f"<tt:XAddr>{media_url}</tt:XAddr></tt:Media></Capabilities>",
            )
        return 200, soap_envelope(
            MEDIA,
            "GetProfiles",
            f'<ns:Profiles xmlns:ns="{MEDIA}" token="with-video">'
            f'<tt:VideoEncoderConfiguration xmlns:tt="{SCHEMA}"/>'
            f"</ns:Profiles>"
            f'<ns:Profiles xmlns:ns="{MEDIA}" token="without-video"/>',
        )

    with soap_server(respond) as url, httpx.Client(timeout=3) as client:
        media_url = f"{url}/onvif/media_service"
        resolved_url, profiles = media_profiles(client, task, "127.0.0.1", url)
    assert resolved_url == media_url
    assert [p.get("token") for p in profiles] == ["with-video"]


def test_media_profiles_rejects_credentials_embedded_in_media_xaddr(task):
    def respond(_body):
        return 200, soap_envelope(
            DEVICE,
            "GetCapabilities",
            f'<Capabilities><tt:Media xmlns:tt="{SCHEMA}">'
            f"<tt:XAddr>http://user:pass@192.0.2.10/media</tt:XAddr>"
            f"</tt:Media></Capabilities>",
        )

    with soap_server(respond) as url, httpx.Client(timeout=3) as client:
        with pytest.raises(OnvifError) as exc:
            media_profiles(client, task, "127.0.0.1", url)
        assert exc.value.detail == "onvif_no_media"
        assert exc.value.operation == "GetCapabilities"


def test_stream_task_selects_requested_profile_and_builds_rtsp_target(monkeypatch, task):
    def respond(body):
        if "GetCapabilities" in body:
            return 200, soap_envelope(
                DEVICE,
                "GetCapabilities",
                f'<Capabilities><tt:Media xmlns:tt="{SCHEMA}">'
                f"<tt:XAddr>{media_url}</tt:XAddr></tt:Media></Capabilities>",
            )
        if "GetProfiles" in body:
            return 200, soap_envelope(
                MEDIA,
                "GetProfiles",
                f'<ns:Profiles xmlns:ns="{MEDIA}" token="main">'
                f'<tt:VideoEncoderConfiguration xmlns:tt="{SCHEMA}"/></ns:Profiles>'
                f'<ns:Profiles xmlns:ns="{MEDIA}" token="sub">'
                f'<tt:VideoEncoderConfiguration xmlns:tt="{SCHEMA}"/></ns:Profiles>',
            )
        assert "sub" in body
        return 200, soap_envelope(
            MEDIA,
            "GetStreamUri",
            f'<tns:MediaUri xmlns:tns="{MEDIA}">'
            f'<tt:Uri xmlns:tt="{SCHEMA}">rtsp://192.0.2.10:554/live?track=1</tt:Uri>'
            f"</tns:MediaUri>",
        )

    with soap_server(respond) as url:
        media_url = f"{url}/onvif/media_service"
        monkeypatch.setattr("agent.onvif.device_endpoint", lambda _task: ("127.0.0.1", url))
        result = stream_task({**task, "profile_token": "sub"})
    assert result["rtsp_port"] == 554
    assert result["rtsp_path"] == "/live?track=1"


def test_stream_task_raises_when_no_profile_matches(monkeypatch, task):
    def respond(body):
        if "GetCapabilities" in body:
            return 200, soap_envelope(
                DEVICE,
                "GetCapabilities",
                f'<Capabilities><tt:Media xmlns:tt="{SCHEMA}">'
                f"<tt:XAddr>{media_url}</tt:XAddr></tt:Media></Capabilities>",
            )
        return 200, soap_envelope(MEDIA, "GetProfiles", "")

    with soap_server(respond) as url:
        media_url = f"{url}/onvif/media_service"
        monkeypatch.setattr("agent.onvif.device_endpoint", lambda _task: ("127.0.0.1", url))
        with pytest.raises(OnvifError) as exc:
            stream_task(task)
    assert exc.value.detail == "onvif_no_profile"
