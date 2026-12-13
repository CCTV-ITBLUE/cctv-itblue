"""Resolve the RTSP stream using the camera's ONVIF Media service."""

import base64
import hashlib
import ipaddress
import secrets
import time
from datetime import UTC, datetime
from urllib.parse import urlsplit
from xml.etree import ElementTree as XML

import httpx

SOAP = "http://www.w3.org/2003/05/soap-envelope"
DEVICE = "http://www.onvif.org/ver10/device/wsdl"
MEDIA = "http://www.onvif.org/ver10/media/wsdl"
SCHEMA = "http://www.onvif.org/ver10/schema"
WSSE = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd"
WSU = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd"
TOKEN_PROFILE = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-username-token-profile-1.0"
MESSAGE_SECURITY = (
    "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-soap-message-security-1.0"
)


class OnvifError(ValueError):
    def __init__(self, detail, operation=None, status=None):
        super().__init__(detail)
        self.detail = detail
        self.operation = operation
        self.status = status

    def feedback(self):
        data = {"detail": self.detail}
        if self.operation:
            data["onvif_operation"] = self.operation
        if self.status:
            data["onvif_http_status"] = self.status
        return data


def element(parent, namespace, name, value=None, **attributes):
    child = XML.SubElement(parent, f"{{{namespace}}}{name}", attributes)
    child.text = value
    return child


def call(client, url, namespace, operation, task, fill):
    try:
        return soap_request(client, url, namespace, operation, task, fill)
    except OnvifError as exc:
        raise OnvifError(exc.detail, operation, exc.status) from exc
    except httpx.TimeoutException as exc:
        raise OnvifError("onvif_timeout", operation) from exc
    except httpx.HTTPError as exc:
        raise OnvifError("onvif_transport", operation) from exc
    except (ValueError, XML.ParseError) as exc:
        raise OnvifError("onvif_response", operation) from exc


def soap_request(client, url, namespace, operation, task, fill):
    envelope = XML.Element(f"{{{SOAP}}}Envelope")
    auth = None
    if task.get("username"):
        header = element(envelope, SOAP, "Header")
        security = element(header, WSSE, "Security")
        token = element(security, WSSE, "UsernameToken")
        nonce = secrets.token_bytes(16)
        created = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        password = task.get("password") or ""
        digest = hashlib.sha1(nonce + created.encode() + password.encode()).digest()
        auth = httpx.DigestAuth(task["username"], password)
        element(token, WSSE, "Username", task["username"])
        element(
            token,
            WSSE,
            "Password",
            base64.b64encode(digest).decode(),
            Type=TOKEN_PROFILE + "#PasswordDigest",
        )
        element(
            token,
            WSSE,
            "Nonce",
            base64.b64encode(nonce).decode(),
            EncodingType=MESSAGE_SECURITY + "#Base64Binary",
        )
        element(token, WSU, "Created", created)
    body = element(envelope, SOAP, "Body")
    fill(element(body, namespace, operation))
    content_type = f'application/soap+xml; charset=utf-8; action="{namespace}/{operation}"'
    deadline = time.monotonic() + 6
    with client.stream(
        "POST",
        url,
        auth=auth,
        content=XML.tostring(envelope, encoding="utf-8"),
        headers={
            "Content-Type": content_type,
            "Accept-Encoding": "identity",
        },
    ) as response:
        status = response.status_code
        if status in {401, 403}:
            raise OnvifError("onvif_auth", status=status)
        data = bytearray()
        for chunk in response.iter_raw():
            if time.monotonic() > deadline:
                raise ValueError("ONVIF response timed out")
            if len(data) + len(chunk) > 1024 * 1024:
                raise ValueError("ONVIF response too large")
            data.extend(chunk)
    try:
        document = data.decode("utf-8-sig")
        if "<!" in document:
            raise ValueError("Unsupported XML declaration")
        root = XML.fromstring(document)
    except (ValueError, XML.ParseError) as exc:
        raise OnvifError("onvif_response", status=status) from exc
    fault = root.find(f"{{{SOAP}}}Body/{{{SOAP}}}Fault")
    if fault is not None:
        codes = {(node.text or "").strip().rsplit(":", 1)[-1] for node in fault.iter()}
        if codes & {"NotAuthorized", "NotAuthorizedSender", "FailedAuthentication"}:
            raise OnvifError("onvif_auth", status=status)
        if codes & {"MessageExpired", "InvalidTimestamp"}:
            raise OnvifError("onvif_clock", status=status)
        if codes & {"ActionNotSupported", "OptionalActionNotImplemented", "NotImplemented"}:
            raise OnvifError("onvif_unsupported", status=status)
        raise OnvifError("onvif_fault", status=status)
    result = root.find(f"{{{SOAP}}}Body/{{{namespace}}}{operation}Response")
    if result is None or not 200 <= status < 300:
        raise OnvifError("onvif_response", status=status)
    return result


def camera_url(url, schemes):
    if not url or any(ord(char) < 33 or ord(char) == 127 for char in url):
        raise ValueError("Invalid ONVIF URL")
    parsed = urlsplit(url)
    if parsed.scheme not in schemes or not parsed.hostname or parsed.fragment:
        raise ValueError("Invalid ONVIF URL")
    return parsed


def device_endpoint(task):
    address = ipaddress.ip_address(task["ip_address"])
    host = f"[{address}]" if address.version == 6 else str(address)
    scheme = "https" if task["onvif_tls"] else "http"
    return host, f"{scheme}://{host}:{task['onvif_port']}/onvif/device_service"


def media_profiles(client, task, host, device_url):
    capabilities = call(
        client,
        device_url,
        DEVICE,
        "GetCapabilities",
        task,
        lambda node: element(node, DEVICE, "Category", "Media"),
    )
    try:
        media = camera_url(
            capabilities.findtext(f".//{{{SCHEMA}}}Media/{{{SCHEMA}}}XAddr"),
            {"https"} if task["onvif_tls"] else {"http", "https"},
        )
    except ValueError as exc:
        raise OnvifError("onvif_no_media", "GetCapabilities") from exc
    if media.username is not None or media.password is not None:
        raise OnvifError("onvif_no_media", "GetCapabilities")
    port = media.port or (443 if media.scheme == "https" else 80)
    media_url = f"{media.scheme}://{host}:{port}{media.path or '/'}"
    if media.query:
        media_url += "?" + media.query
    response = call(client, media_url, MEDIA, "GetProfiles", task, lambda _: None)
    return media_url, [
        profile
        for profile in response.findall(f"{{{MEDIA}}}Profiles")
        if profile.get("token")
        and profile.find(f"{{{SCHEMA}}}VideoEncoderConfiguration") is not None
    ]


def read_parameters(task):
    host, device_url = device_endpoint(task)
    with httpx.Client(timeout=3, follow_redirects=False, trust_env=False) as client:
        info = call(client, device_url, DEVICE, "GetDeviceInformation", task, lambda _: None)
        _, profiles = media_profiles(client, task, host, device_url)

    def text(node, namespace, field, limit):
        return (node.findtext(f"{{{namespace}}}{field}") or "").strip()[:limit]

    def number(node, path):
        value = node.findtext(path)
        if value and value.isascii() and value.isdecimal() and len(value) <= 8:
            return int(value)
        return None

    ns = f"{{{SCHEMA}}}"
    result = []
    for profile in profiles[:24]:
        token = profile.attrib["token"]
        if len(token) > 160:
            continue
        encoder = profile.find(ns + "VideoEncoderConfiguration")
        result.append(
            {
                "token": token,
                "name": text(profile, SCHEMA, "Name", 120),
                "codec": text(encoder, SCHEMA, "Encoding", 24),
                "width": number(encoder, f"{ns}Resolution/{ns}Width"),
                "height": number(encoder, f"{ns}Resolution/{ns}Height"),
                "fps": number(encoder, f"{ns}RateControl/{ns}FrameRateLimit"),
                "bitrate_kbps": number(encoder, f"{ns}RateControl/{ns}BitrateLimit"),
            }
        )
    return {
        "manufacturer": text(info, DEVICE, "Manufacturer", 120),
        "model": text(info, DEVICE, "Model", 100),
        "firmware": text(info, DEVICE, "FirmwareVersion", 120),
        "serial_number": text(info, DEVICE, "SerialNumber", 150),
        "profiles": result,
    }


def lightest(profiles):
    """The smallest stream that still makes a useful picture, or the camera's first one."""
    ns, sized = f"{{{SCHEMA}}}", []
    for order, profile in enumerate(profiles):
        encoder = profile.find(ns + "VideoEncoderConfiguration")
        size = [
            encoder.findtext(f"{ns}Resolution/{ns}{side}") or "" for side in ("Width", "Height")
        ]
        if all(value.isascii() and value.isdecimal() and len(value) <= 8 for value in size):
            width, height = int(size[0]), int(size[1])
            if width >= 320 and height >= 240:
                sized.append((width * height, order))
    return [profiles[min(sized)[1]]] if sized else profiles


def stream_task(task):
    host, device_url = device_endpoint(task)
    with httpx.Client(timeout=3, follow_redirects=False, trust_env=False) as client:
        media_url, profiles = media_profiles(client, task, host, device_url)
        selected = task.get("profile_token")
        if task.get("light") and selected is None:
            profiles = lightest(profiles)
        token = next(
            (
                profile.attrib["token"]
                for profile in profiles
                if selected is None or profile.attrib["token"] == selected
            ),
            None,
        )
        if token is None:
            raise OnvifError("onvif_no_profile")

        def setup(node):
            stream = element(node, MEDIA, "StreamSetup")
            element(stream, SCHEMA, "Stream", "RTP-Unicast")
            transport = element(stream, SCHEMA, "Transport")
            element(transport, SCHEMA, "Protocol", "RTSP")
            element(node, MEDIA, "ProfileToken", token)

        response = call(client, media_url, MEDIA, "GetStreamUri", task, setup)
        try:
            uri = camera_url(response.findtext(f".//{{{SCHEMA}}}Uri"), {"rtsp"})
        except ValueError as exc:
            raise OnvifError("onvif_no_stream") from exc
        path = uri.path or "/"
        if uri.query:
            path += "?" + uri.query
        return {**task, "rtsp_port": uri.port or 554, "rtsp_path": path}
