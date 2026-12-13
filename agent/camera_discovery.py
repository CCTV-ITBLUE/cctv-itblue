"""Check known camera service ports on a single operator-supplied address."""

import socket
from concurrent.futures import ThreadPoolExecutor
from xml.etree.ElementTree import ParseError

import httpx

from agent.diagnostics import describe, tcp
from agent.onvif import DEVICE, SCHEMA, OnvifError, call, device_endpoint, element


def onvif_candidate(ip, port, tls):
    if not tcp(ip, port):
        return None
    task = {"ip_address": ip, "onvif_port": port, "onvif_tls": tls}
    _, url = device_endpoint(task)
    result = {"protocol": "onvif", "port": port, "tls": tls}
    with httpx.Client(timeout=2, follow_redirects=False, trust_env=False) as client:
        try:
            response = call(
                client,
                url,
                DEVICE,
                "GetCapabilities",
                task,
                lambda node: element(node, DEVICE, "Category", "All"),
            )
            if not response.findtext(f".//{{{SCHEMA}}}Media/{{{SCHEMA}}}XAddr"):
                return None
            result["certainty"] = "confirmed"
        except OnvifError as exc:
            # Generic HTTP authentication can also protect a non-ONVIF web server.
            if exc.detail != "onvif_auth":
                return None
            return {**result, "certainty": "possible_onvif", "requires_login": True}
        except (httpx.HTTPError, ValueError, ParseError):
            return None
        if all(
            response.findtext(f".//{{{SCHEMA}}}{name}/{{{SCHEMA}}}XAddr")
            for name in ("Recording", "Receiver")
        ):
            result["suggested_kind"] = "recorder"
        try:
            call(client, url, DEVICE, "GetDeviceInformation", task, lambda _: None)
            result["requires_login"] = False
        except OnvifError as exc:
            if exc.detail == "onvif_auth":
                result["requires_login"] = True
    return result


def rtsp_candidate(ip, port, path):
    task = {"ip_address": ip, "rtsp_port": port, "rtsp_path": path}
    try:
        with socket.create_connection((ip, port), timeout=1) as sock:
            code, headers = describe(sock, task)
    except (OSError, ValueError):
        return None
    if code == 200 and "application/sdp" in headers.get("content-type", "").lower():
        return {
            "protocol": "rtsp",
            "port": port,
            "certainty": "confirmed",
            "path": path,
            "requires_login": False,
        }
    if code == 401 and headers.get("www-authenticate"):
        return {
            "protocol": "rtsp",
            "port": port,
            "certainty": "auth_required",
            "requires_login": True,
        }
    return None


def discover_camera(task):
    ip = task["ip_address"]
    onvif_ports = list(
        dict.fromkeys(
            [
                (task["onvif_port"], task["onvif_tls"]),
                (80, False),
                (8080, False),
                (8000, False),
                (8899, False),
                (65000, False),
                (443, True),
                (8443, True),
            ]
        )
    )
    rtsp_ports = list(dict.fromkeys([task["rtsp_port"], 554, 8554, 10554]))
    with ThreadPoolExecutor(max_workers=6) as pool:
        checks = [pool.submit(onvif_candidate, ip, port, tls) for port, tls in onvif_ports]
        checks.extend(
            pool.submit(rtsp_candidate, ip, port, task["rtsp_path"]) for port in rtsp_ports
        )
        detected = [result for check in checks if (result := check.result()) is not None]
    return sorted(
        detected,
        key=lambda item: (item["certainty"] != "confirmed", item["certainty"] == "possible_onvif"),
    )
