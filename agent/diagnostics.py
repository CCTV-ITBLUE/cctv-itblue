"""Bounded diagnostics. Never log RTSP responses, URLs, or subprocess stderr."""

import base64
import hashlib
import ipaddress
import json
import os
import re
import secrets
import select
import socket
import subprocess
import sys
import time
from urllib.parse import quote
from xml.etree.ElementTree import ParseError

import httpx

from agent.image_limits import MAX_JPEG_BYTES
from agent.onvif import OnvifError, stream_task


def rtsp_url(task, credentials=False):
    host = str(ipaddress.ip_address(task["ip_address"]))
    host = f"[{host}]" if ":" in host else host
    auth = ""
    if credentials and task.get("username"):
        auth = (
            quote(task["username"], safe="")
            + ":"
            + quote(task.get("password") or "", safe="")
            + "@"
        )
    return f"rtsp://{auth}{host}:{int(task['rtsp_port'])}{task['rtsp_path']}"


def light_path(path):
    """The second, lighter stream of cameras with a known path layout; None when unknown."""
    if path.startswith("/cam/realmonitor") and re.search(r"[?&]subtype=0(?=&|$)", path):
        return re.sub(r"([?&]subtype=)0(?=&|$)", r"\g<1>1", path)
    if re.fullmatch(r"/Streaming/Channels/\d{1,3}01", path, re.I):
        return path[:-1] + "2"
    return None


def ping(host):
    try:
        flags = ["-n", "1", "-w", "2000"] if os.name == "nt" else ["-n", "-c", "1", "-W", "2"]
        response = subprocess.run(
            ["ping", *flags, str(ipaddress.ip_address(host))],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=3,
            env={**os.environ, "LC_ALL": "C"},
        )
        if response.returncode != 0:
            return False, None
        match = re.search(rb"(?:time|czas)[=<]([0-9.]+)\s*ms", response.stdout)
        return True, float(match[1]) if match else None
    except (OSError, subprocess.TimeoutExpired):
        return False, None


def tcp(host, port):
    try:
        with socket.create_connection((host, port), timeout=2):
            return True
    except OSError:
        return False


def describe(sock, task, authorization=None, cseq=1):
    uri = rtsp_url(task)
    headers = [
        f"DESCRIBE {uri} RTSP/1.0",
        f"CSeq: {cseq}",
        "Accept: application/sdp",
        "User-Agent: IT-BLUE-CCTV/0.2",
    ]
    if authorization:
        headers.append("Authorization: " + authorization)
    request = ("\r\n".join(headers) + "\r\n\r\n").encode()
    sock.settimeout(3)
    sock.sendall(request)
    data = b""
    deadline = time.monotonic() + 4

    def receive(limit):
        remaining = deadline - time.monotonic()
        if remaining <= 0 or limit <= 0:
            raise OSError("Invalid RTSP response")
        sock.settimeout(min(3, remaining))
        part = sock.recv(min(4096, limit))
        if not part:
            raise OSError("Incomplete RTSP response")
        return part

    while b"\r\n\r\n" not in data:
        data += receive(32768 - len(data))
    head, body = data.split(b"\r\n\r\n", 1)
    lines = head.decode("latin1").split("\r\n")
    status = re.fullmatch(r"RTSP/1\.\d (\d{3})(?: .*|)", lines[0])
    if not status:
        raise OSError("Invalid RTSP status")
    response = {}
    for line in lines[1:]:
        key, sep, value = line.partition(":")
        if sep:
            response[key.lower().strip()] = value.strip()
    code = int(status[1])
    if code == 401 and cseq == 1 and response.get("connection", "").lower() != "close":
        length = int(response.get("content-length", "0"))
        if not 0 <= length <= 32768:
            raise OSError("Invalid RTSP body length")
        while len(body) < length:
            body += receive(length - len(body))
    return code, response


def auth_header(challenge, task):
    scheme, _, rest = challenge.partition(" ")
    username, password = task.get("username") or "", task.get("password") or ""
    if scheme.lower() == "basic":
        return "Basic " + base64.b64encode(f"{username}:{password}".encode()).decode()
    if scheme.lower() != "digest":
        return None
    params = {
        m[0].lower(): m[1] if m[1] else m[2]
        for m in re.findall(r'(\w+)\s*=\s*(?:"([^"\r\n]*)"|([^,\s]+))', rest)
    }
    if not params.get("nonce") or "realm" not in params:
        return None
    algorithm = params.get("algorithm", "MD5").upper()
    if algorithm not in {"MD5", "SHA-256", "MD5-SESS", "SHA-256-SESS"}:
        return None
    qop = params.get("qop")
    if qop and "auth" not in [x.strip() for x in qop.split(",")]:
        return None
    hash_name = "sha256" if algorithm.startswith("SHA-256") else "md5"

    def h(value):
        return hashlib.new(hash_name, value.encode()).hexdigest()

    nonce, realm, uri = params["nonce"], params["realm"], rtsp_url(task)
    cnonce = secrets.token_hex(16)
    ha1 = h(f"{username}:{realm}:{password}")
    if algorithm.endswith("-SESS"):
        ha1 = h(f"{ha1}:{nonce}:{cnonce}")
    ha2 = h("DESCRIBE:" + uri)
    digest = h(f"{ha1}:{nonce}:00000001:{cnonce}:auth:{ha2}" if qop else f"{ha1}:{nonce}:{ha2}")

    def quoted(value):
        # Header injection prevention, including credentials from the central operator.
        if any(ord(c) < 32 or ord(c) == 127 for c in value):
            raise ValueError("Control character in RTSP credentials")
        return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'

    fields = {"username": username, "realm": realm, "nonce": nonce, "uri": uri, "response": digest}
    if "opaque" in params:
        fields["opaque"] = params["opaque"]
    header = (
        "Digest "
        + ", ".join(k + "=" + quoted(v) for k, v in fields.items())
        + ", algorithm="
        + algorithm
    )
    if qop:
        header += ", qop=auth, nc=00000001, cnonce=" + quoted(cnonce)
    elif algorithm.endswith("-SESS"):
        header += ", cnonce=" + quoted(cnonce)
    return header


def authenticate(task):
    """True=authorized; False=confirmed denial; None=inconclusive.

    The first 401 is a normal authentication challenge, not a failed login.
    At most ONE credential-bearing request per diagnostic cycle.
    """
    try:
        endpoint = (task["ip_address"], task["rtsp_port"])
        with socket.create_connection(endpoint, timeout=3) as sock:
            code, headers = describe(sock, task)
            if code == 200:
                return True
            if code != 401 or not task.get("username"):
                return None
            header = auth_header(headers.get("www-authenticate", ""), task)
            if header is None:
                return None
            # Some cameras bind their Digest challenge to this TCP connection.
            reconnect = headers.get("connection", "").lower() == "close"
            if not reconnect and select.select([sock], [], [], 0.05)[0]:
                reconnect = not sock.recv(1, socket.MSG_PEEK)
            if not reconnect:
                code, headers = describe(sock, task, header, 2)
        if reconnect:
            with socket.create_connection(endpoint, timeout=3) as sock:
                code, headers = describe(sock, task, header, 2)
        if code == 200:
            return True
        if code == 401:
            # stale nonce asks for a new challenge; do not count it as bad credentials.
            if re.search(r'stale\s*=\s*"?true', headers.get("www-authenticate", ""), re.I):
                return None
            return False
        return None
    except (OSError, ValueError, UnicodeError):
        return None


FRAME_FAILURES = {3: "frame_open", 1: "frame_read", 2: "frame_crash"}


def frame(task, *, snapshot=False, why=None):
    """Credentials go through stdin, never argv/environment. Child cannot persist frames.

    `why` gets a short code of a failure; FFmpeg's own messages never leave the child."""
    why = [] if why is None else why
    try:
        # The word after --for only tells agent.cost what kind of work this is.
        purpose = "thumbs" if task.get("thumb") else "on_demand" if snapshot else "tests"
        process = subprocess.run(
            [sys.executable, "-m", "agent.frame", f"--for={purpose}"],
            input=json.dumps({**task, "snapshot": True} if snapshot else task).encode(),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=12,
            check=False,
        )
        if process.returncode != 0:
            why.append(FRAME_FAILURES.get(process.returncode, "frame_crash"))
            return False
        if snapshot:
            if 0 < len(process.stdout) <= MAX_JPEG_BYTES:
                return process.stdout
            why.append("frame_image")
            return False
        if process.stdout.strip() == b"ok":
            return True
        why.append("frame_read")
        return False
    except subprocess.TimeoutExpired:
        why.append("frame_timeout")
        return False
    except OSError:
        why.append("frame_start")
        return False


def wanted(task):
    """The parts of a test this camera gets (central 1.21.0); everything when not said."""
    given = task.get("checks") if isinstance(task.get("checks"), dict) else {}
    parts = {k: given.get(k) is not False for k in ("ping", "port", "auth", "frame")}
    if not any(parts.values()):
        return dict.fromkeys(parts, True)  # never a test of nothing
    return parts


def diagnose(task, *, explain=False, snapshot=False, connect_only=False):
    parts = wanted(task)
    ok, latency = ping(task["ip_address"]) if parts["ping"] else (None, None)
    result = {
        "ping_ok": ok,
        "tcp_rtsp_ok": None,
        "auth_ok": None,
        "frame_ok": None,
        "latency_ms": latency,
        "outcome": "unknown",
    }

    def unknown(detail):
        if explain:
            result["detail"] = detail
        return result

    if task.get("camera_profile") == "onvif":
        if not ok and not tcp(task["ip_address"], task["onvif_port"]):
            result["tcp_rtsp_ok"] = tcp(task["ip_address"], task["rtsp_port"])
            if not result["tcp_rtsp_ok"]:
                result["outcome"] = "offline"
                return result
            return unknown("onvif_transport")
        try:
            task = stream_task(task)
        except OnvifError as exc:
            if explain:
                result.update(exc.feedback())
            return result
        except (httpx.HTTPError, ValueError, ParseError):
            return unknown("onvif_response")
        # ONVIF answered. An unavailable RTSP endpoint is not a camera network outage.
        port_ok = tcp(task["ip_address"], task["rtsp_port"])
        result["tcp_rtsp_ok"] = port_ok
        if not port_ok:
            return unknown("rtsp_unreachable")
    else:
        port_ok = None if ok or not parts["port"] else tcp(task["ip_address"], task["rtsp_port"])
        result["tcp_rtsp_ok"] = port_ok
    later = parts["auth"] or parts["frame"]
    if (parts["ping"] or parts["port"]) and not ok and not port_ok:
        if parts["port"] or not later:
            result["outcome"] = "offline"
            return result
        # Ping only, and it failed: many cameras block it. Login and picture decide.
    if not parts["auth"] and connect_only:
        return {**result, "outcome": "online", "stream_task": task}
    if not parts["auth"]:
        # Login not checked: the picture alone, or only that the camera answers.
        if not parts["frame"]:
            result["outcome"] = "online"
            return result
        why = []
        result["frame_ok"] = frame(task, why=why)
        result["outcome"] = "online" if result["frame_ok"] else "stream_error"
        if not result["frame_ok"] and not (ok or port_ok):
            if not tcp(task["ip_address"], task["rtsp_port"]):
                result["outcome"] = "offline"  # no picture and nothing answers: unreachable
                return result
        if explain and why:
            result["detail"] = why[0]
        return result
    auth = authenticate(task)
    result["auth_ok"] = auth
    if auth is False:
        result["outcome"] = "auth_error"
    elif auth is True:
        if connect_only or (not parts["frame"] and not snapshot):
            return {**result, "outcome": "online", "stream_task": task}
        why = []
        if snapshot:
            jpeg = frame(task, snapshot=True, why=why)
            result["frame_ok"] = bool(jpeg)
            if jpeg:
                result["image"] = jpeg
        else:
            result["frame_ok"] = frame(task, why=why)
        result["outcome"] = "online" if result["frame_ok"] else "stream_error"
        if explain and why:
            result["detail"] = why[0]
    else:
        if not (parts["port"] or ok) and not tcp(task["ip_address"], task["rtsp_port"]):
            result["outcome"] = "offline"  # reachability not tested on its own: told here
            return result
        return unknown("rtsp_response")
    return result
