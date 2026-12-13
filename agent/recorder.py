"""Read-only capability inspection of an ONVIF recorder."""

import json
from urllib.parse import urlsplit, urlunsplit

import httpx

from agent.onvif import DEVICE, MEDIA, OnvifError, call, camera_url, device_endpoint, element

RECORDING = "http://www.onvif.org/ver10/recording/wsdl"
SEARCH = "http://www.onvif.org/ver10/search/wsdl"


def children(node, name):
    return (
        [child for child in node if child.tag.rsplit("}", 1)[-1] == name]
        if node is not None
        else []
    )


def child(node, name):
    return next(iter(children(node, name)), None)


def read_text(node, name, limit=120):
    value = child(node, name)
    return (value.text or "").strip()[:limit] if value is not None else ""


def numbers(row, mapping):
    return {
        target: value if type(value := row.get(source)) is int and value >= 0 else None
        for target, source in mapping.items()
    }


def read_bcs_point(client, device_url, task, report):
    """Read the same LAPI resources used by the BCS Point status screens."""
    origin = urlsplit(device_url)
    auth = httpx.DigestAuth(task["username"], task["password"])
    for label, path, source, target, mapping in (
        (
            "BCS: dyski",
            "Storage/Containers/DetailInfos",
            "LocalHDDList",
            "disks",
            {
                "id": "ID",
                "total_mb": "TotalCapacity",
                "free_mb": "RemainCapacity",
                "status_code": "Status",
            },
        ),
        (
            "BCS: nagrywanie kanałów",
            "Channels/System/RecordStatus",
            "Statuses",
            "channel_statuses",
            {
                "id": "ID",
                "status_code": "RecordStatus",
                "record_type": "RecordType",
                "bitrate_kbps": "BitRate",
            },
        ),
    ):
        url = urlunsplit((origin.scheme, origin.netloc, "/LAPI/V1.0/" + path, "", ""))
        status = None
        try:
            with client.stream("GET", url, auth=auth) as response:
                status = response.status_code
                if status in {401, 403}:
                    report["checks"].append(
                        {"operation": label, "state": "onvif_auth", "http_status": status}
                    )
                    break
                response.raise_for_status()
                body = bytearray()
                for chunk in response.iter_bytes():
                    if len(body) + len(chunk) > 512 * 1024:
                        raise ValueError("Recorder status response too large")
                    body.extend(chunk)
            envelope = json.loads(body)["Response"]
            if (
                not isinstance(envelope, dict)
                or envelope.get("ResponseCode") != 0
                or envelope.get("StatusCode") != 0
            ):
                raise ValueError("Recorder rejected the read")
            rows = envelope["Data"][source]
            if not isinstance(rows, list):
                raise ValueError("Missing recorder status list")
            report[target] = [
                values
                for row in rows[:128]
                if isinstance(row, dict) and (values := numbers(row, mapping))["id"] is not None
            ]
            if target == "disks":
                by_id = {
                    row["ID"]: row
                    for row in rows[:128]
                    if isinstance(row, dict) and type(row.get("ID")) is int
                }
                for disk in report[target]:
                    value = by_id[disk["id"]].get("SmartStatus")
                    if isinstance(value, str) and value.strip():
                        disk["smart_status"] = value.strip()[:80]
                    elif type(value) is int:
                        disk["smart_status"] = f"Kod {value}"
            report["checks"].append({"operation": label, "state": "ok", "http_status": status})
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            report["checks"].append(
                {"operation": label, "state": "onvif_response", "http_status": status}
            )


def inspect_recorder(task, *, status_only=False):
    host, device_url = device_endpoint(task)
    checks = []
    report = {"checks": checks, "recordings": []}
    auth_rejected = False

    with httpx.Client(timeout=3, follow_redirects=False, trust_env=False) as client:

        def read(operation, url=device_url, namespace=DEVICE, fill=lambda _: None, *, public=False):
            nonlocal auth_rejected
            if auth_rejected and not public:
                return None
            try:
                response = call(client, url, namespace, operation, {} if public else task, fill)
            except OnvifError as exc:
                checks.append(
                    {"operation": operation, "state": exc.detail, "http_status": exc.status}
                )
                auth_rejected = not public and exc.detail == "onvif_auth"
                return None
            checks.append({"operation": operation, "state": "ok"})
            return response

        identity = read("GetDeviceInformation")
        if identity is not None:
            report.update(
                manufacturer=read_text(identity, "Manufacturer"),
                model=read_text(identity, "Model"),
                firmware=read_text(identity, "FirmwareVersion"),
            )
            if report["manufacturer"].casefold() == "bcs" and report["model"].upper().startswith(
                "P-NVR"
            ):
                read_bcs_point(client, device_url, task, report)
        if status_only:
            return report
        response = read(
            "GetCapabilities",
            fill=lambda node: element(node, DEVICE, "Category", "All"),
            public=True,
        )
        capabilities = child(response, "Capabilities")
        if auth_rejected or capabilities is None:
            return report

        def endpoint(name):
            raw = next(
                (
                    address
                    for node in capabilities.iter()
                    if node.tag.rsplit("}", 1)[-1] == name
                    and (address := read_text(node, "XAddr", 1024))
                ),
                "",
            )
            try:
                value = camera_url(raw, {"https"} if task["onvif_tls"] else {"http", "https"})
                if value.username is not None or value.password is not None:
                    return None
                port = value.port or (443 if value.scheme == "https" else 80)
            except ValueError:
                return None
            return urlunsplit((value.scheme, f"{host}:{port}", value.path or "/", value.query, ""))

        storage = read("GetStorageConfigurations")
        if storage is not None:
            report["storage_configurations"] = len(children(storage, "StorageConfigurations"))
        media = endpoint("Media")
        if media:
            sources = read("GetVideoSources", media, MEDIA)
            if sources is not None:
                report["video_sources"] = len(children(sources, "VideoSources"))
        search = endpoint("Search")
        if search:
            summary = child(read("GetRecordingSummary", search, SEARCH), "Summary")
            if summary is not None:
                report["oldest_recording"] = read_text(summary, "DataFrom")
                report["latest_recording"] = read_text(summary, "DataUntil")
        recording = endpoint("Recording")
        if recording:
            recordings = read("GetRecordings", recording, RECORDING)
            if recordings is not None:
                items = children(recordings, "RecordingItem")
                report["recording_count"] = len(items)
                for item in items[:8]:
                    token = read_text(item, "RecordingToken", 160)
                    if not token:
                        continue
                    config = child(item, "Configuration")
                    name = read_text(child(config, "Source"), "Name") or read_text(
                        config, "Content"
                    )
                    info = None
                    if search:
                        info = child(
                            read(
                                "GetRecordingInformation",
                                search,
                                SEARCH,
                                lambda node, token=token: element(
                                    node, SEARCH, "RecordingToken", token
                                ),
                            ),
                            "RecordingInformation",
                        )
                    report["recordings"].append(
                        {
                            "name": name or token[:120],
                            "latest_recording": read_text(info, "LatestRecording"),
                            "status": read_text(info, "RecordingStatus"),
                        }
                    )
            jobs = read("GetRecordingJobs", recording, RECORDING)
            if jobs is not None:
                report["recording_jobs"] = len(children(jobs, "JobItem"))
        return report
