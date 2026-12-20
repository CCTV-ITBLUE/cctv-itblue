"""Work of a probe: tests, results, heartbeats. Identity and startup are in probe_v2."""

import base64
import collections
import hashlib
import ipaddress
import logging
import math
import os
import random
import socket
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit
from xml.etree.ElementTree import ParseError

import httpx

from agent import __version__, usage
from agent.camera_discovery import discover_camera
from agent.diagnostics import diagnose, light_path, wanted
from agent.hints import STAGES
from agent.live import relay
from agent.load import BASIC, LoadMeter
from agent.onvif import OnvifError, read_parameters
from agent.picture_watch import PictureWatch
from agent.queue import State
from agent.quick import QuickChecks
from agent.recorder import inspect_recorder
from agent.recordings import plain, recorder_view
from agent.screen import default_route, netwatch_brief, netwatch_report

log = logging.getLogger("cctv.probe")


def local_address(family, target):
    """Address of the interface used to reach the target; connecting UDP sends nothing."""
    with socket.socket(family, socket.SOCK_DGRAM) as sock:
        sock.connect(target)
        return sock.getsockname()[0].split("%")[0]


def lan_address(url):
    """The probe's address in the customer's network, not inside a tunnel to the central."""
    try:
        target = urlsplit(url)
        if not target.hostname:
            return None
        found = socket.getaddrinfo(target.hostname, target.port or 443)[0]
        address = local_address(found[0], found[4])
        route = default_route()
        if route and not ipaddress.ip_address(address).is_loopback:
            address = local_address(socket.AF_INET, (route[1], 9))
        return address
    except (OSError, ValueError):  # Informational: never block a heartbeat.
        return None


# Wire protocol of this agent; the central stores both so a mixed fleet stays understandable.
PROTOCOL = 3
CAPABILITIES = (
    "results.sent_at",
    "link.metrics",
    "wait",
    "quick",
    "usage",
    "image",
    "load",
    "load_live",
)
HEARTBEAT_S = 30
SAMPLE_EVERY_S = 5  # what uses the probe, by kind of work (agent.cost)
LIVE_EVERY_S = 2  # while somebody watches the load in the panel
LOAD_BATCH = 24  # samples in one heartbeat: the limit of every central so far
LIVE_WATCH_S = 10  # the central's last "watched" keeps the fast pace this long
MAIN_STREAM_S = 1800  # a guarded camera's main stream is still read this often
USAGE_REPORT_S = 600
# Longer than any planned pause between requests, shorter than the gateway's own 75 s, so one
# TLS session is reused instead of a new handshake for almost every request.
LIVE_STREAMS = 4  # live views at once
KEEPALIVE = httpx.Limits(max_connections=10, max_keepalive_connections=5, keepalive_expiry=60)


RESULT_FIELDS = ("ping_ok", "tcp_rtsp_ok", "auth_ok", "frame_ok", "latency_ms", "outcome")


def result_fields(diagnosis):
    """What a scheduled result carries: the stages and one short failure code."""
    fields = {key: diagnosis[key] for key in RESULT_FIELDS if key in diagnosis}
    if diagnosis.get("detail"):
        operation = diagnosis.get("onvif_operation")
        fields["detail"] = diagnosis["detail"] + (f":{operation}" if operation else "")
    return fields


def backoff(failures, base=5, cap=60):
    """Growing, randomised delay: many probes must not return in step after an outage."""
    return min(cap, base * 2 ** min(max(failures, 1) - 1, 10)) * random.uniform(0.5, 1)


def utcnow():
    return datetime.now(UTC)


def parse_time(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


def boot_id():
    path = Path("/proc/sys/kernel/random/boot_id")
    return path.read_text().strip() if path.exists() else "unknown-boot"


def identity():
    path = Path("/etc/machine-id")
    node = uuid.getnode()
    mac = ":".join(f"{(node >> shift) & 255:02x}" for shift in range(40, -1, -8))
    machine = path.read_text().strip() if path.exists() else str(node)
    return hashlib.sha256((machine + mac).encode()).hexdigest(), [mac]


def live_variants(task):
    """The lighter stream first; the camera's main one when the lighter does not work."""
    if task.get("profile_token"):
        return [task]
    if task.get("camera_profile") == "onvif":
        return [{**task, "light": True}, task]
    path = light_path(task["rtsp_path"])
    return [{**task, "rtsp_path": path}, task] if path else [task]


def logs_in(task):
    """The test uses the camera's password (login or picture): a frozen password stops it.

    A camera checked only by ping and port is tested even with a refused password (1.10.0).
    """
    parts = wanted(task)
    return parts["auth"] or parts["frame"]


class Probe:
    task_ttl = 86400

    def __init__(self, cfg):
        self.cfg = cfg
        self.instance = cfg["instance_id"]
        self.boot = boot_id()
        directory = Path(cfg.get("state_dir", "/var/lib/cctv-probe"))
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(directory, 0o700)
        self.state = State(directory / "state.sqlite3")
        os.chmod(directory / "state.sqlite3", 0o600)
        self.meter = usage.Meter()
        self.client = self.make_client(cfg)
        self.stop = threading.Event()
        self.send_ready = threading.Event()
        self.contact_ready = threading.Event()
        self.heartbeat_ready = threading.Event()
        self.preview_ready = threading.Event()
        self.cycle_ready = threading.Event()
        self.finished = False
        self.waits = False  # True while the central's doorbell works; otherwise poll as before
        self.lock = threading.Lock()
        self.diagnostic_lock = threading.Lock()
        self.recorder_lock = threading.Lock()
        self.assignment = None
        self.views_lock = threading.Lock()
        self.recorders_told = False  # until the central answers, none is not the same as no
        self.known_recorders = {}  # as the central last told; empty with a central before 1.6.0
        self.recorder_views = {}  # id -> what the screen shows; forgotten when not read for long
        self.live_threads = []
        self.thumb_lock = threading.Lock()
        self.quick = QuickChecks(self)
        self.image_wanted = False  # until the central says it reads picture numbers
        self.load_wanted = False  # until the central says it keeps load samples
        self.login_refused = set()
        self.main_stream_at = {}
        self.picture = PictureWatch(on_change=self.on_picture)
        self.load = LoadMeter(self.picture.child_pid, self.picture.take_stats)
        self.load_batch = []
        self.load_parts_wanted = False  # until the central (1.19.0) says it keeps the split
        self.load_live_until = 0.0
        self.last_load = None  # newest reading, for the probe's own screen
        try:
            from agent.cost import Costs

            self.costs = Costs()
        except Exception:  # without psutil the probe works as before
            self.costs = None
        self.quick_interval_s = 0  # off until the central says otherwise
        self.usage_wanted = False
        self.netwatch_wanted = False  # until the central says it reads the watchdog
        self.usage_sent_at = None
        self.tasks = []
        self.last_tasks = 0.0
        self.active_tests = 0
        self.invalid_token = False
        self.clock_ok = False
        self.cycle_started = None
        self.cycle_duration_s = 0.0
        self.last_ok_at = None
        self.last_error = None
        self.failures = 0
        self.last_results = {}
        self.batches = collections.deque(maxlen=20)
        self.samples = collections.deque(maxlen=10)  # (rtt_ms, clock_offset_ms) per answer

    def make_client(self, cfg):
        raise NotImplementedError  # The certificate belongs to probe_v2.

    def closing(self):
        return self.finished or self.stop.is_set()

    def pause(self, ready, seconds):
        """Sleep until the event, the time limit or shutdown (noticed within a second)."""
        until = time.monotonic() + seconds
        while not self.closing() and (left := until - time.monotonic()) > 0:
            if ready.wait(min(1, left)):
                break
        ready.clear()

    def request(self, method, path, **kwargs):
        try:
            data = self.checked_request(method, path, **kwargs)
        except Exception as exc:
            self.failures += 1
            code = getattr(getattr(exc, "response", None), "status_code", None)
            self.last_error = f"HTTP {code}" if code else type(exc).__name__
            raise
        if self.failures:
            self.contact_ready.set()  # Do not sit out the rest of a long delay.
        self.failures = 0
        self.last_error = None
        self.last_ok_at = utcnow().isoformat(timespec="seconds")
        return data

    def checked_request(self, method, path, **kwargs):
        sent = utcnow()
        started = time.monotonic()
        # Pictures and tests asked for by an operator, unlike the constant cost of monitoring.
        on_demand = path.startswith("camera-previews/") and path.endswith("/result")
        try:
            response = self.client.request(method, path, **kwargs)
        finally:
            usage.settle(self.client, usage.PREVIEW if on_demand else None)
        rtt = time.monotonic() - started
        if response.status_code in {401, 403, 409}:
            with self.lock:
                self.tasks = []
            self.invalid_token = True
            self.stop.set()
            log.error("Dostęp sondy wstrzymany przez centralę (HTTP %s).", response.status_code)
        response.raise_for_status()
        data = response.json()
        if isinstance(data, dict) and "server_time" in data:
            self.note_link(data["server_time"], sent, rtt)
            drift = abs((parse_time(data["server_time"]) - utcnow()).total_seconds())
            self.clock_ok = drift <= 20
            if not self.clock_ok:
                log.error(
                    "Zegar różni się od centrali o ponad 20 s. Testy wstrzymane; sprawdź NTP."
                )
        return data

    def note_link(self, server_time, sent, rtt):
        """NTP-style estimate: the server stamped its answer half a round trip after we sent."""
        try:
            offset = (parse_time(server_time) - sent).total_seconds() - rtt / 2
        except (ValueError, TypeError):
            return
        if abs(offset) > 86_400 or rtt > 600:
            # A clock set wrong for days is not a link measurement, and the central would refuse
            # the whole heartbeat because of it. The clock check itself is separate.
            return
        self.samples.append((round(rtt * 1000, 1), round(offset * 1000, 1)))

    def link_report(self):
        """Best (lowest round trip) recent sample: the least distorted by network queueing."""
        report = {
            "protocol": PROTOCOL,
            "capabilities": list(CAPABILITIES),
            "heartbeat_s": HEARTBEAT_S,
        }
        if self.samples:
            report["rtt_ms"], report["clock_offset_ms"] = min(self.samples)
        return report

    def register(self):
        fingerprint, macs = identity()
        self.request(
            "POST",
            "register",
            json={
                "instance_id": self.instance,
                "hardware_fingerprint": fingerprint,
                "mac_addresses": macs,
                "software_version": __version__,
            },
        )

    def refresh(self):
        data = self.request("GET", "tasks")
        with self.lock:
            self.tasks = data["devices"]
            self.note_quick_interval(data)
            self.last_tasks = time.monotonic()
        self.watch_pictures(data)

    def watch_pictures(self, data):
        """After every task list (both probe kinds): which cameras the picture watch looks at."""
        with self.lock:
            self.image_wanted = bool(data.get("accepts_image"))
            tasks = list(self.tasks) if self.image_wanted else []
        try:
            self.picture.update(tasks, frozen=self.not_watched)
        except Exception as exc:  # Picture watching must never stop camera tests.
            log.warning("Pilnowanie obrazu nieustawione (%s).", type(exc).__name__)

    def not_watched(self, task):
        """Refused credentials: the watch must not repeat a refused login (camera lockouts)."""
        return self.state.frozen(task) or task["id"] in self.login_refused

    def on_picture(self, id, what):
        """The picture or a guarded stream changed: a full test reports it now."""
        with self.lock:
            task = next((t for t in self.tasks if t["id"] == id), None)
        if task is not None:
            self.quick.wake(task)

    def note_quick_interval(self, data):
        value = data.get("quick_interval_s", 0)
        self.quick_interval_s = value if isinstance(value, int) and 5 <= value <= 300 else 0

    def flush(self):
        results = self.state.pending()
        if not results:
            return
        batch = str(uuid.uuid4())
        # Newest first. Only counts and bounded codes are kept for the local screen.
        entry = {
            "batch": batch[:8],
            "sent_at": utcnow().isoformat(timespec="seconds"),
            "count": len(results),
            "state": "sending",
            "ms": None,
            "accepted": None,
            "rejected": None,
            "error": None,
        }
        self.batches.appendleft(entry)
        started = time.monotonic()

        def send(items):
            return self.request(
                "POST",
                "results",
                json={
                    "batch_id": batch,
                    "instance_id": self.instance,
                    "sent_at": utcnow().isoformat(),
                    "results": items,
                },
            )

        try:
            try:
                data = send(results)
            except httpx.HTTPStatusError as exc:
                newer = ("image", "detail")
                if exc.response.status_code != 422 or not any(
                    key in r for r in results for key in newer
                ):
                    raise
                # A central from before these fields (e.g. after going back a version) refuses
                # the whole batch; without them the results still count and the queue moves.
                data = send([{k: v for k, v in r.items() if k not in newer} for r in results])
            if data.get("batch_id") != batch or not isinstance(data.get("decisions"), list):
                raise ValueError("Invalid acknowledgement")
            self.state.acknowledge(data["decisions"], results)
        except Exception as exc:
            code = getattr(getattr(exc, "response", None), "status_code", None)
            entry.update(state="failed", error=f"HTTP {code}" if code else type(exc).__name__)
            raise
        decisions = [d.get("status") for d in data["decisions"]]
        entry.update(
            state="acknowledged",
            ms=round((time.monotonic() - started) * 1000),
            accepted=sum(s in {"accepted", "duplicate"} for s in decisions),
            rejected=sum(s == "rejected" for s in decisions),
        )

    def health(self):
        import shutil

        data = {
            "queue_pending": self.state.count(),
            "active_camera_tests": self.active_tests + len(self.quick.testing),
            "clock_ok": self.clock_ok,
            "queue_rejected": self.state.rejected_count(),
            "queue_full": not self.state.has_capacity(),
            "cycle_duration_s": self.cycle_duration_s,
            "cycle_overdue": max(
                self.cycle_duration_s,
                time.monotonic() - self.cycle_started if self.cycle_started else 0,
            )
            > min((t["interval_s"] for t in self.tasks), default=300),
            "disk_free_mb": shutil.disk_usage(self.cfg.get("state_dir", "/var/lib/cctv-probe")).free
            // (1024 * 1024),
        }
        try:
            import psutil

            data.update(
                cpu_percent=psutil.cpu_percent(), ram_percent=psutil.virtual_memory().percent
            )
            temperatures = psutil.sensors_temperatures()
            first = next(iter(temperatures.values()), [])
            if first:
                data["cpu_temp_c"] = first[0].current
        except (ImportError, AttributeError, OSError):
            pass
        return data

    def command(self, item):
        raise NotImplementedError

    def heartbeat_once(self):
        self.save_usage()
        body = self.heartbeat_body()
        if "usage" in body:  # Also when refused: a report must never cost the next heartbeat.
            self.usage_sent_at = time.monotonic()
        try:
            data = self.request("POST", "heartbeat", json=body)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 422:
                # A central that no longer reads the optional parts (e.g. rolled back):
                # the next heartbeat goes without them, so the probe never looks offline.
                self.usage_wanted = self.netwatch_wanted = self.load_wanted = False
            raise
        self.usage_wanted = bool(data.get("accepts_usage"))
        self.netwatch_wanted = bool(data.get("accepts_netwatch"))
        self.load_wanted = bool(data.get("accepts_load"))
        self.load_parts_wanted = bool(data.get("accepts_load_parts"))
        if "usage" in body:
            self.state.usage_reported(body["usage"])
        if "load" in body:
            self.load.sent(self.load_batch)  # exactly those sent, never a later one
        for item in data["commands"]:
            self.command(item)
        if self.refresh_due(data):
            self.refresh()
        if self.pending_command():
            self.cycle_ready.set()
        for id, status, detail, _boot in self.state.unacknowledged():
            if status in {"completed", "failed"}:
                self.request(
                    "POST", f"commands/{id}/ack", json={"status": status, "detail": detail}
                )
                self.state.ack_command(id)

    def refresh_due(self, _heartbeat):
        return True

    def pending_command(self):
        return any(r[1] == "test_pending" for r in self.state.unacknowledged())

    def lan_ip(self):
        return lan_address(self.cfg.get("server_url", ""))

    def save_usage(self):
        if not self.clock_ok:
            return  # The day is not known yet; the totals wait in memory.
        try:
            self.meter.save(self.state)
        except Exception as exc:  # Counting must never stop monitoring.
            log.warning("Licznik danych niezapisany (%s).", type(exc).__name__)

    def usage_due(self):
        """Every ten minutes is enough for a forecast and costs next to nothing."""
        return self.usage_wanted and (
            self.usage_sent_at is None or time.monotonic() - self.usage_sent_at >= USAGE_REPORT_S
        )

    def heartbeat_body(self):
        body = {
            "lan_ip": self.lan_ip(),
            "instance_id": self.instance,
            "boot_id": self.boot,
            "sent_at": utcnow().isoformat(),
            "software_version": __version__,
            "health": self.health(),
            "link": self.link_report(),
        }
        try:
            self.load.note(body["health"])
            self.picture.ensure()  # starts the picture child again after a crash
        except Exception as exc:  # Counting must never cost a heartbeat.
            log.warning("Pomiar obciążenia pominięty (%s).", type(exc).__name__)
        self.load_batch = []
        if self.load_wanted and (samples := self.load.pending()[:LOAD_BATCH]):
            # The oldest first and at most what every central takes; the rest go next time.
            # An older central refuses fields it does not know.
            self.load_batch = samples
            body["load"] = (
                samples
                if self.load_parts_wanted
                else [{k: s[k] for k in BASIC if k in s} for s in samples]
            )
        if self.usage_due() and (rows := self.state.usage()):
            body["usage"] = rows
        if self.netwatch_wanted:
            try:
                brief = netwatch_brief(netwatch_report())
            except Exception:  # the watchdog's report must never cost a heartbeat
                brief = None
            if brief is not None:
                body["netwatch"] = brief
        return body

    def heartbeat_loop(self):
        failures = 0
        while not self.closing():
            start = time.monotonic()
            try:
                self.heartbeat_once()
                failures = 0
            except Exception as exc:
                # Exception text may include a URL/header. Log only its class.
                log.warning("Heartbeat nieudany (%s).", type(exc).__name__)
                failures += 1
            delay = min(HEARTBEAT_S, backoff(failures)) if failures else HEARTBEAT_S
            self.pause(self.heartbeat_ready, max(1, delay - (time.monotonic() - start)))

    def preview_loop(self):
        while not self.closing():
            failed = True
            try:
                while self.preview_once() and not self.closing():
                    pass
                failed = False
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code != 404:
                    log.warning("Test połączenia nieudany (HTTP %s).", exc.response.status_code)
            except Exception as exc:
                log.warning("Test połączenia nieudany (%s).", type(exc).__name__)
            # The slow claim also keeps telling the central what this probe supports.
            self.pause(self.preview_ready, 45 if self.waits and not failed else 5)

    def note_recorder(self, task, inspection):
        at = utcnow().isoformat(timespec="seconds")
        try:
            view = recorder_view(task, inspection, at, self.recorder_views.get(task["id"]))
        except (KeyError, TypeError, AttributeError) as exc:
            log.warning("Rejestratora nie pokazano na ekranie (%s).", type(exc).__name__)
            return
        # Replaced whole: another thread reads it for the screen.
        with self.views_lock:
            self.recorder_views = self.recent_recorders() | {task["id"]: view}

    def recent_recorders(self):
        """A removed recorder disappears. Read every 5 minutes, or 1 hour after a bad password."""

        def recent(view):
            limit = timedelta(minutes=130 if view["state"] == "onvif_auth" else 30)
            return utcnow() - datetime.fromisoformat(view["at"]) < limit

        return {key: view for key, view in self.recorder_views.items() if recent(view)}

    def keep_recorders(self, known):
        """Forget what the operator removed. A central before 1.6.0 does not say; age decides."""
        self.recorders_told = True
        if known is None:
            return
        told = {
            row["id"]: {key: plain(row.get(key))[:60] for key in ("name", "location")}
            for row in known
        }
        with self.views_lock:
            self.known_recorders = told
            self.recorder_views = {
                key: view | told[key] for key, view in self.recorder_views.items() if key in told
            }

    def screen_recorders(self):
        """Also the ones which exist but were not read lately: silence must not look like health."""
        with self.views_lock:
            views = self.recent_recorders()
            return [*views.values()] + [
                {**row, "address": "", "at": None, "state": "unread", "unread": True}
                for key, row in self.known_recorders.items()
                if key not in views
            ]

    def recorder_loop(self):
        while not self.closing():
            task, pause = None, 60
            try:
                answer = self.request("GET", "recorders/next")
                self.keep_recorders(answer.get("known"))
                task = answer["recorder"]
                if task:
                    place = self.assignment
                    with self.recorder_lock:
                        inspection = inspect_recorder(task, status_only=True, stopping=self.closing)
                    if self.assignment == place:
                        self.note_recorder(task, inspection)
                    self.request(
                        "POST",
                        f"recorders/{task['id']}/status",
                        json={"config_version": task["config_version"], "inspection": inspection},
                    )
                    pause = 5  # Each recorder is due every five minutes.
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code != 404:
                    log.warning("Odczyt stanu NVR odłożony (HTTP %s).", exc.response.status_code)
            except Exception as exc:
                log.warning("Odczyt stanu NVR odłożony (%s).", type(exc).__name__)
            self.stop.wait(pause)  # A refused result is not repeated at once.

    def preview_once(self):
        test = self.request(
            "POST",
            "camera-previews/claim",
            headers={
                "X-Probe-Snapshot": "1",
                "X-Probe-Live": "1",
                "X-Probe-Live-Streams": str(LIVE_STREAMS),
                "X-Probe-Parameters": "1",
                "X-Probe-Discovery": "1",
                "X-Probe-Recorder": "1",
                "X-Probe-Thumbnails": "1",
            },
        )["test"]
        if test is None:
            return False
        if test.get("thumbnails") is not None:
            # Its own thread: a dozen cameras take a while, other work must not wait for them.
            threading.Thread(
                target=self.thumbs_once, args=(test,), name="thumbnails", daemon=True
            ).start()
            return True
        if test.get("inspect_recorder"):
            with self.recorder_lock:
                inspection = inspect_recorder(test["task"])
            self.request(
                "POST",
                f"camera-previews/{test['id']}/result",
                json={"outcome": "online", "recorder_inspection": inspection},
            )
            return True
        if test.get("discover"):
            connections = discover_camera(test["task"])
            self.request(
                "POST",
                f"camera-previews/{test['id']}/result",
                json={
                    "outcome": "online" if connections else "unknown",
                    "connections": connections,
                },
            )
            return True
        if test.get("read_parameters"):
            try:
                feedback = {"outcome": "online", "parameters": read_parameters(test["task"])}
            except OnvifError as exc:
                feedback = {"outcome": "unknown", **exc.feedback()}
            except (httpx.HTTPError, ValueError, ParseError):
                feedback = {"outcome": "unknown", "detail": "onvif_response"}
            self.request("POST", f"camera-previews/{test['id']}/result", json=feedback)
            return True
        if test.get("live"):
            self.live_threads = [t for t in self.live_threads if t.is_alive()]
            # Views closed a moment ago may still hold a decoder. The new one waits for them in
            # its own thread, so snapshots and connection tests are not delayed.
            thread = threading.Thread(
                target=self.live_once,
                args=(test, tuple(self.live_threads)),
                name="live",
                daemon=True,
            )
            self.live_threads.append(thread)
            thread.start()
            return True
        with self.diagnostic_lock:
            result = (
                diagnose(test["task"], explain=True, snapshot=True)
                if test.get("snapshot")
                else diagnose(test["task"], explain=True)
            )
        preview_fields = ("outcome", "detail", "onvif_operation", "onvif_http_status")
        feedback = {key: result[key] for key in preview_fields if key in result}
        if str(feedback.get("detail", "")).startswith("frame_"):
            del feedback["detail"]  # Codes of scheduled results only; the panel test lists its own.
        if "image" in result:
            feedback["image"] = base64.b64encode(result["image"]).decode("ascii")
        self.request("POST", f"camera-previews/{test['id']}/result", json=feedback)
        return True

    def load_loop(self):
        """Read what uses the probe; while somebody watches, also send each reading."""
        if self.costs is None:
            return
        sending = None
        try:
            while not self.closing():
                live = time.monotonic() < self.load_live_until
                try:
                    reading = self.costs.read()
                    if reading:
                        self.load.add(reading)
                        self.last_load = {"at": reading["at"], "parts": reading["parts"]}
                except Exception as exc:  # Counting must never stop monitoring.
                    log.debug("Odczyt obciążenia pominięty (%s).", type(exc).__name__)
                    reading = None
                if live and reading:
                    try:
                        sending = sending or self.stream_client()
                        try:
                            response = sending.post("load/live", json=reading, timeout=4)
                        finally:
                            usage.settle(sending, usage.PREVIEW)
                        watched = response.status_code == 200 and response.json().get("watched")
                    except Exception as exc:
                        log.debug("Obciążenie niewysłane (%s).", type(exc).__name__)
                        watched = None  # no answer: let the time run out, do not extend it
                    if watched:
                        self.show_load()
                    elif watched is False:
                        self.load_live_until = 0.0
                elif sending is not None:
                    sending.close()
                    sending = None
                self.stop.wait(LIVE_EVERY_S if live else SAMPLE_EVERY_S)
        finally:
            if sending is not None:
                sending.close()

    def show_load(self):
        """Somebody opened the load of this probe in the panel: readings every 2 s."""
        self.load_live_until = max(self.load_live_until, time.monotonic() + LIVE_WATCH_S)

    def take_thumb(self, task):
        """A small picture of one camera for the panel's tile, or None."""
        jpeg = self.picture.thumb(task["id"])
        if jpeg or task["id"] in self.login_refused:
            return jpeg  # A refused login is not tried again: the camera could lock out.
        light = (
            {**task, "light": True}
            if task.get("camera_profile") == "onvif"
            else {**task, "rtsp_path": light_path(task.get("rtsp_path") or "/")}
            if light_path(task.get("rtsp_path") or "/")
            else None
        )
        for variant in (light, task):
            if variant is None or self.closing():
                continue
            # Not under diagnostic_lock: tests and an operator's pictures never wait for a tile.
            # thumb_lock keeps it to one thumbnail at a time, so at most two decoders run.
            result = diagnose({**variant, "thumb": True}, explain=True, snapshot=True)
            outcome = result.get("outcome")
            if outcome == "online" and result.get("image"):
                return result["image"]
            if outcome == "auth_error":
                self.note_login(task, outcome)  # no more logins with a refused password
                return None
            if outcome != "online":
                return None  # unreachable: the full stream would not help
        return None

    def thumbs_once(self, test):
        with self.thumb_lock:  # One job at a time, also for a probe of several locations.
            client = None
            try:
                client = self.stream_client()
                for item in test["thumbnails"]:
                    if self.closing():
                        break
                    try:
                        jpeg = self.take_thumb(item["task"])
                    except Exception as exc:
                        log.warning("Miniatura nieudana (%s).", type(exc).__name__)
                        jpeg = None
                    try:
                        response = client.post(
                            f"camera-previews/{test['id']}/thumbnails/{item['device_id']}",
                            content=jpeg or b"",
                            headers={"Content-Type": "image/jpeg"},
                            timeout=8,
                        )
                    finally:
                        usage.settle(client, usage.PREVIEW)
                    if response.status_code >= 400 or not response.json().get("active"):
                        break  # Nobody waits any more, or the job ended.
            except Exception as exc:
                log.warning("Miniatury przerwane (%s).", type(exc).__name__)
            finally:
                if client is not None:
                    client.close()

    def stream_client(self):
        """A connection of its own for one live view, so pictures never delay alarms or tests."""
        client = self.make_client(self.cfg)
        client.tap.category = usage.PREVIEW
        return client

    def live_once(self, test, earlier=()):
        path = f"camera-previews/{test['id']}"
        sent = lost = 0

        def post(suffix, **kwargs):
            # Not self.request: a refused picture must not stop the whole probe. The heartbeat
            # asks about access itself.
            try:
                response = client.post(path + suffix, timeout=8, **kwargs)
            finally:
                usage.settle(client, usage.PREVIEW)
            if response.status_code in {401, 403, 409}:
                self.heartbeat_ready.set()
            response.raise_for_status()
            return response.json()

        def send(jpeg):
            nonlocal sent, lost
            try:
                active = post("/frame", content=jpeg, headers={"Content-Type": "image/jpeg"})
            except httpx.TransportError:
                lost += 1
                if lost > 3:
                    raise
                return True  # A lost picture is replaced by the next one.
            sent, lost = sent + 1, 0
            return active["active"]

        def watched():
            """An empty frame only asks whether anybody is still there."""
            try:
                return post("/frame", content=b"")["active"]
            except httpx.TransportError:
                return True
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code == 422:  # Central before 0.10.0 cannot tell.
                    return True
                raise

        client = None
        try:
            client = self.stream_client()
            deadline = time.monotonic() + 15
            while sum(thread.is_alive() for thread in earlier) >= LIVE_STREAMS:
                if time.monotonic() > deadline:
                    post("/result", json={"outcome": "stream_error"})
                    return
                if self.stop.wait(0.5) or self.closing() or not watched():
                    return
            for number, task in enumerate(live_variants(test["task"])):
                if number and not watched():
                    return
                # Without diagnostic_lock: a view neither waits for camera tests nor delays them.
                result = diagnose(task, explain=True, connect_only=True)
                outcome = result["outcome"]
                if outcome == "online":
                    outcome = relay(result["stream_task"], send, self.closing, watched)
                if sent or outcome in {"online", "auth_error", "offline"} or self.closing():
                    break
            feedback = {"outcome": outcome}
            feedback.update(
                {
                    key: result[key]
                    for key in ("detail", "onvif_operation", "onvif_http_status")
                    if key in result
                }
            )
            post("/result", json=feedback)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code != 404:
                log.warning("Podgląd zakończony (HTTP %s).", exc.response.status_code)
        except Exception as exc:
            log.warning("Podgląd zakończony (%s).", type(exc).__name__)
        finally:
            if client is not None:
                client.close()

    def run_test(self, task, cycle, scheduled=None, gate=None):
        now = utcnow()
        result = {
            "result_id": str(uuid.uuid4()),
            "cycle_id": cycle,
            "device_id": task["id"],
            "credential_version": task["credential_version"],
            "tested_at": now.isoformat(),
            "scheduled_at": scheduled.isoformat() if scheduled else None,
            "policy_id": task["policy_id"] if scheduled else None,
        }
        if "assignment_id" in task:
            result["assignment_id"] = task["assignment_id"]
        if any(
            parse_time(w["starts_at"]) <= now < parse_time(w["ends_at"])
            for w in task["maintenance"]
        ):
            result["outcome"] = "skipped_maintenance"
        elif logs_in(task) and self.state.frozen(task):
            result["outcome"] = "skipped_auth_frozen"
        else:
            if gate is None:
                self.active_tests = 1
            # A guarded stream that gives frames right now already proves the picture:
            # only the network and the login are checked, with no second video connection.
            # The watch uses the lighter stream; the main one is still read every half hour.
            live = (
                self.image_wanted
                and task.get("image_mode") == "guard"
                and self.picture.is_live(task["id"])
                and time.monotonic() - self.main_stream_at.get(task["id"], -MAIN_STREAM_S)
                < MAIN_STREAM_S
            )
            try:
                with gate or self.diagnostic_lock:
                    diagnosis = diagnose(task, explain=True, connect_only=live)
                    if live and diagnosis["outcome"] == "online":
                        diagnosis["frame_ok"] = True
                    result.update(result_fields(diagnosis))
            finally:
                if gate is None:
                    self.active_tests = 0
            self.state.record_auth(task, result["outcome"])
            if result["outcome"] == "online" and not live:
                self.main_stream_at[task["id"]] = time.monotonic()
            self.note_login(task, result["outcome"])
            if self.image_wanted and result["outcome"] == "online":
                image = self.picture.image(task["id"])
                if image:
                    result["image"] = image
        self.state.add(result)
        self.last_results[task["id"]] = {
            "tested_at": result["tested_at"],
            "outcome": result["outcome"],
            "latency_ms": result.get("latency_ms"),
            **{key: result.get(key) for key, _label in STAGES},
        }
        self.send_ready.set()
        return result["outcome"]

    def note_login(self, task, outcome):
        id = task["id"]
        if outcome == "auth_error" and id not in self.login_refused:
            self.login_refused.add(id)
        elif outcome == "online" and id in self.login_refused:
            self.login_refused.discard(id)
        else:
            return
        if self.image_wanted:
            with self.lock:
                tasks = list(self.tasks)
            try:
                self.picture.update(tasks, frozen=self.not_watched)
            except Exception as exc:
                log.warning("Pilnowanie obrazu nieustawione (%s).", type(exc).__name__)

    def test_with_confirmation(self, task, cycle, scheduled=None):
        if not self.may_test(task):
            return False
        outcome = self.run_test(task, cycle, scheduled)
        # One quick observation for network/stream failures and unclear answers,
        # never for rejected credentials: the central confirms a failure by this repeat.
        if outcome in {"offline", "stream_error", "unknown"} and not self.stop.wait(3):
            if self.state.has_capacity() and self.clock_ok and self.may_test(task):
                self.run_test(task, cycle)
        return outcome

    def may_test(self, task):
        return not self.invalid_token

    def may_test_now(self, task):
        """For tests outside the schedule: those it would skip must not add empty results."""
        now = utcnow()
        return (
            self.may_test(task)
            and self.clock_ok
            and time.monotonic() - self.last_tasks < self.task_ttl
            and self.state.has_capacity()
            and not self.state.frozen(task)
            and not any(
                parse_time(w["starts_at"]) <= now < parse_time(w["ends_at"])
                for w in task["maintenance"]
            )
        )

    def pending_tests(self):
        return [r[0] for r in self.state.unacknowledged() if r[1] == "test_pending"]

    def sender_loop(self):
        """Drain durable results independently of camera diagnostics and heartbeats."""
        failures = 0
        while not self.closing():
            try:
                self.flush()
                failures = 0
                delay = 0.1 if self.state.count() else 2
            except httpx.HTTPStatusError as exc:
                log.warning("Wysyłka wyników odłożona (HTTP %s).", exc.response.status_code)
                failures += 1
                delay = backoff(failures)
            except Exception as exc:
                log.warning("Wysyłka odłożona (%s).", type(exc).__name__)
                failures += 1
                delay = backoff(failures)
            # During an outage only restored contact ends the delay early, not each new result.
            self.pause(self.contact_ready if failures else self.send_ready, delay)

    def cycle(self):
        with self.lock:
            tasks = list(self.tasks)
            age = time.monotonic() - self.last_tasks
        if age > self.task_ttl or self.invalid_token:
            with self.lock:
                self.tasks = []
            return
        if not self.clock_ok or not tasks or not self.state.has_capacity():
            return
        pending = self.pending_tests()
        selections = {id: self.state.command_payload(id).get("device_ids") for id in pending}
        tested = set()
        cycle = str(uuid.uuid4())
        completed = True
        for task in tasks:
            if self.stop.is_set() or not self.state.has_capacity():
                completed = False
                break
            start = parse_time(task["policy_starts_at"])
            now = utcnow()
            if now < start:
                continue
            k = math.floor((now - start).total_seconds() / task["interval_s"])
            slot = start + timedelta(seconds=k * task["interval_s"])
            # Never synthesize historical tests for missed slots. They remain missing in SLA.
            if self.state.last_slot(task["policy_id"]) != slot.isoformat():
                if self.test_with_confirmation(task, cycle, slot):
                    tested.add(task["id"])
            elif any(ids is None or task["id"] in ids for ids in selections.values()):
                if self.test_with_confirmation(task, cycle):
                    tested.add(task["id"])
        if completed:
            for id in pending:
                selected = selections[id]
                ok = (
                    bool(tested) if selected is None else bool(selected) and set(selected) <= tested
                )
                self.state.save_command(
                    id,
                    "completed" if ok else "failed",
                    "test_completed" if ok else "device_unavailable",
                    self.boot,
                )
            if pending:
                self.heartbeat_ready.set()  # Report the finished command now.

    def wait_loop(self):
        raise NotImplementedError

    def run(self):
        failures = 0
        while not self.stop.is_set():
            try:
                self.register()
                self.refresh()
                break
            except Exception as exc:
                log.warning("Połączenie z centralą niedostępne (%s).", type(exc).__name__)
                failures += 1
                self.stop.wait(backoff(failures))
        thread = threading.Thread(target=self.heartbeat_loop, name="heartbeat", daemon=True)
        sender = threading.Thread(target=self.sender_loop, name="result-sender", daemon=True)
        preview = threading.Thread(target=self.preview_loop, name="camera-preview", daemon=True)
        recorders = threading.Thread(target=self.recorder_loop, name="recorders", daemon=True)
        doorbell = threading.Thread(target=self.wait_loop, name="central-wait", daemon=True)
        quick = threading.Thread(target=self.quick.loop, name="quick-checks", daemon=True)
        sampler = threading.Thread(target=self.load_loop, name="load-live", daemon=True)
        if not self.stop.is_set():
            thread.start()
            sender.start()
            preview.start()
            recorders.start()
            doorbell.start()
            quick.start()
            sampler.start()
        while not self.stop.is_set():
            self.cycle_started = time.monotonic()
            try:
                self.cycle()
            except Exception as exc:
                log.error("Test wstrzymany (%s).", type(exc).__name__)
            finally:
                self.cycle_duration_s = time.monotonic() - self.cycle_started
                self.cycle_started = None
            self.pause(self.cycle_ready, 2 if self.state.count() else 5)
        # Not joined: its held request may last longer than a service stop should take.
        self.finished = True
        self.send_ready.set()
        if thread.is_alive():
            thread.join()
        if sender.is_alive():
            sender.join()
        if preview.is_alive():
            preview.join()
        if recorders.is_alive():
            recorders.join()
        if quick.is_alive():
            quick.join()
        for live in self.live_threads:
            live.join()
        self.picture.close()
        self.client.close()
        self.save_usage()
        self.state.close()
        return 2 if self.invalid_token else 0
