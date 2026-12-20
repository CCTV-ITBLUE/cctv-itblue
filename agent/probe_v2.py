"""Parowanie i uruchamianie sondy certyfikatowej na Raspberry Pi OS."""

import argparse
import base64
import configparser
import getpass
import hashlib
import hmac
import importlib
import json
import logging
import os
import re
import signal
import socket
import ssl
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from agent import __version__, update, usage
from agent import screen as own_screen
from agent import status as panel_status
from agent.main import (
    HEARTBEAT_S,
    KEEPALIVE,
    Probe,
    backoff,
    identity,
    lan_address,
    parse_time,
    utcnow,
)
from agent.recordings import plain
from agent.state_lock import DirectoryLock

PEM = serialization.Encoding.PEM
SCREEN_EVERY_S = 3
UPDATE_WAIT_S = 20 * 60  # the root service installs and checks within minutes
log = logging.getLogger("cctv.probe")


def read_config(path):
    parser = configparser.ConfigParser(interpolation=None)
    with Path(path).open(encoding="utf-8") as file:
        parser.read_file(file)
    cfg = parser["probe"]
    for field in ("server_url", "enrollment_url"):
        url = urlsplit(cfg[field])
        if (
            url.scheme != "https"
            or not url.hostname
            or url.username is not None
            or url.password is not None
            or url.query
            or url.fragment
            or url.path not in ("", "/")
        ):
            raise ValueError("Wymagany origin HTTPS")
    if not Path(cfg["state_dir"]).is_absolute():
        raise ValueError("Wymagana bezwzględna ścieżka katalogu stanu")
    return cfg


def client(url, context, **options):
    return httpx.Client(
        base_url=url.rstrip("/") + "/",
        verify=context,
        timeout=15,
        trust_env=False,
        follow_redirects=False,
        **options,
    )


def tls_context(cfg):
    context = ssl.create_default_context(cafile=cfg.get("ca_file") or None)
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    return context


def write_private(path, data):
    temp = path.with_suffix(".tmp")
    temp.unlink(missing_ok=True)
    with os.fdopen(os.open(temp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as file:
        file.write(data)
        file.flush()
        os.fsync(file.fileno())
    temp.replace(path)
    if os.name == "posix":
        parent = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(parent)
        finally:
            os.close(parent)


def device_macs():
    """Addresses of the physical interfaces, as printed on the device or seen in the router."""
    found = []
    for path in sorted(Path("/sys/class/net").glob("*/address")):
        mac = path.read_text(encoding="ascii").strip().lower()
        physical = (path.parent / "device").exists()
        if physical and re.fullmatch(r"[0-9a-f]{2}(:[0-9a-f]{2}){5}", mac):
            found.append(mac)
    return found[:8] or identity()[1]


class Enrollment:
    def __init__(self, cfg):
        self.directory = Path(cfg["state_dir"])
        self.private_path = self.directory / "probe-key.pem"
        self.certificate_path = self.directory / "probe-certificate.pem"
        self.instance_path = self.directory / "instance-id"
        self.invitation_path = self.directory / "invitation-id"

    @staticmethod
    def fingerprint(key):
        return hashlib.sha256(
            key.public_key().public_bytes(PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        ).hexdigest()

    def key(self):
        return serialization.load_pem_private_key(self.private_path.read_bytes(), password=None)

    def request_identity(self):
        """Return the key, instance and signed request, creating the identity when missing."""
        if not self.private_path.exists():
            key = ec.generate_private_key(ec.SECP256R1())
            write_private(
                self.private_path,
                key.private_bytes(
                    PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
                ),
            )
        if not self.instance_path.exists():
            write_private(self.instance_path, str(uuid.uuid4()).encode("ascii"))
        key = self.key()
        instance = self.instance_path.read_text(encoding="ascii")
        csr = (
            x509.CertificateSigningRequestBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, instance)]))
            .sign(key, hashes.SHA256())
        )
        return key, instance, csr.public_bytes(PEM).decode()

    def announce(self, enrollment_client):
        """Report this device; the operator adds it in the panel."""
        _, instance, csr = self.request_identity()
        response = enrollment_client.post(
            "announce",
            json={
                "instance_id": instance,
                "csr": csr,
                "hostname": re.sub(r"[^A-Za-z0-9._-]", "-", socket.gethostname())[:64] or "sonda",
                "mac_addresses": device_macs(),
                "software_version": __version__,
            },
        )
        response.raise_for_status()
        data = response.json()
        if data["state"] == "approved":
            write_private(self.invitation_path, str(uuid.UUID(data["invitation_id"])).encode())
        return data["state"]

    def expired(self):
        cert = x509.load_pem_x509_certificate(self.certificate_path.read_bytes())
        return utcnow() >= cert.not_valid_after_utc

    def reset(self):
        """Forget an identity withdrawn by the operator, with its undeliverable results."""
        for path in (self.certificate_path, self.private_path, self.instance_path):
            path.unlink(missing_ok=True)
        self.invitation_path.unlink(missing_ok=True)
        for suffix in ("", "-wal", "-shm"):
            (self.directory / ("state.sqlite3" + suffix)).unlink(missing_ok=True)

    def wait_until_added(self, enrollment_client, stop, interval=10):
        """Announce until the operator adds the probe; True when the certificate is stored."""
        last = None
        while not stop.is_set():
            try:
                state = self.announce(enrollment_client)
                if state == "removed":
                    self.reset()
                    last = None
                    continue
                if state == "approved" and self.collect(enrollment_client):
                    log.info("Sonda dodana w centrali.")
                    return True
            except (httpx.HTTPError, ValueError, KeyError) as exc:
                # A wrong clock or an odd answer must not stop an unattended device.
                state = type(exc).__name__
            panel_status.set_phase("waiting", state=state, code=self.fingerprint(self.key())[:8])
            if state != last:
                log.info(
                    "Sonda czeka na dodanie w panelu. Kod: %s. Stan: %s.",
                    self.fingerprint(self.key())[:8],
                    state,
                )
                last = state
            stop.wait(interval)
        return False

    def pair(self, invitation, secret, enrollment_client):
        if self.certificate_path.exists():
            raise ValueError("Sonda ma już tożsamość certyfikatową")
        key, instance, csr = self.request_identity()
        response = enrollment_client.post(
            "claim",
            json={
                "invitation_id": str(invitation),
                "secret": secret,
                "instance_id": instance,
                "csr": csr,
            },
        )
        response.raise_for_status()
        fingerprint = self.fingerprint(key)
        if not hmac.compare_digest(response.json()["fingerprint"], fingerprint):
            raise ValueError("Centrala zwróciła niezgodny odcisk klucza")
        write_private(self.invitation_path, str(invitation).encode("ascii"))
        return fingerprint

    def collect(self, enrollment_client):
        if self.certificate_path.exists():
            return True
        invitation = self.invitation_path.read_text(encoding="ascii")
        response = enrollment_client.post("challenge", json={"invitation_id": invitation})
        response.raise_for_status()
        challenge = response.json()["challenge"]
        key = self.key()
        message = f"itblue-probe-v2:collect:{invitation}:{challenge}".encode("ascii")
        signature = key.sign(message, ec.ECDSA(hashes.SHA256())).hex()
        response = enrollment_client.post(
            "collect",
            json={
                "invitation_id": invitation,
                "challenge": challenge,
                "signature": signature,
            },
        )
        response.raise_for_status()
        if response.status_code == 202:
            return False
        pem = response.json()["certificate"].encode("ascii")
        cert = x509.load_pem_x509_certificate(pem)
        if cert.public_key() != key.public_key() or not (
            cert.not_valid_before_utc <= utcnow() < cert.not_valid_after_utc
        ):
            raise ValueError("Centrala zwróciła nieprawidłowy certyfikat sondy")
        write_private(self.certificate_path, pem)
        return True


class CertificateProbe(Probe):
    task_ttl = 900

    def __init__(self, cfg, enrollment):
        self.enrollment = enrollment
        self.assignment = None
        self.assignment_state = "unassigned"
        self.cycling = False
        self.control_rang = False
        self.screen_thread = None
        self.tasks_version = self.next_version = None
        self.wait_wake = threading.Event()
        self.client_lock = threading.Lock()
        self.next_renewal_check = 0.0
        self.cert_confirmed = False
        self.update_since = {}
        self.certificate = x509.load_pem_x509_certificate(enrollment.certificate_path.read_bytes())
        cfg = dict(cfg)
        cfg["instance_id"] = str(uuid.UUID(enrollment.instance_path.read_text(encoding="ascii")))
        super().__init__(cfg)
        self.fail_interrupted_tests()

    def make_client(self, cfg):
        context = tls_context(cfg)
        context.load_cert_chain(self.enrollment.certificate_path, self.enrollment.private_path)
        connection = client(
            cfg["server_url"].rstrip("/") + "/api/v2/probes",
            context,
            headers={
                "X-Probe-Instance": self.instance,
                "X-Probe-ONVIF": "1",
            },
            limits=KEEPALIVE,
        )
        return usage.count(connection, self.meter)

    def stream_client(self):
        with self.client_lock:  # Same lock as renewal, so the file and the certificate match.
            return super().stream_client()

    def wait_once(self, waiting, cursor):
        """Hold one request open until the central has something for this probe.

        Runs on its own connection: self.client is used by one request at a time, and a held
        one would delay results and heartbeats.
        """
        try:
            response = waiting.post("wait", json={"cursor": cursor}, timeout=40)
        finally:
            usage.settle(waiting)
        response.raise_for_status()
        answer = response.json()
        if answer["preview"]:
            self.preview_ready.set()
        if answer["control"]:
            self.control_rang = True
            self.heartbeat_ready.set()
        if answer.get("screen"):  # An older central does not know this.
            self.show_screen()
        if answer.get("load"):  # central 1.19.0
            self.show_load()
        return str(answer["cursor"])

    def link_report(self):
        report = super().link_report()
        if status_directory(self.cfg).is_dir():
            report["capabilities"].append("screen")
        return report

    def show_screen(self):
        """An operator opened this probe's screen in the panel."""
        if self.screen_thread is None or not self.screen_thread.is_alive():
            self.screen_thread = threading.Thread(
                target=self.send_screen, name="screen-sender", daemon=True
            )
            self.screen_thread.start()

    def send_screen(self):
        """Send the screen every few seconds until the central says that nobody is watching."""
        path = status_directory(self.cfg) / "status.json"
        device = own_screen.Host()
        own_screen.safe_read(device)  # The processor load needs two samples.
        sending = None
        try:
            sending = self.stream_client()  # Its own connection, counted as preview.
            while not self.closing():
                lines = own_screen.picture(
                    own_screen.load_snapshot(path), own_screen.safe_read(device), utcnow()
                )
                try:
                    response = sending.post("screen", json={"lines": lines}, timeout=8)
                finally:
                    usage.settle(sending, usage.PREVIEW)
                if response.status_code in {401, 403, 409}:
                    self.heartbeat_ready.set()  # The heartbeat judges access, not this.
                response.raise_for_status()
                if not response.json()["watched"] or self.stop.wait(SCREEN_EVERY_S):
                    return
        except Exception as exc:  # The central asks again while somebody is watching.
            log.debug("Ekran niewysłany (%s).", type(exc).__name__)
        finally:
            if sending is not None:
                sending.close()

    def wait_loop(self):
        waiting = certificate = cursor = None
        failures = 0
        while not self.closing():
            started = time.monotonic()
            delay = 0.0
            try:
                if waiting is None or certificate is not self.certificate:
                    if waiting is not None:
                        waiting.close()
                        waiting = None
                    # Same lock as renewal, so the file and the certificate match.
                    with self.client_lock:
                        certificate, waiting = self.certificate, self.make_client(self.cfg)
                cursor = self.wait_once(waiting, cursor)
                self.waits, failures = True, 0
                if time.monotonic() - started < 1:
                    delay = 0.5  # Never spin, even if every answer comes at once.
            except Exception as exc:
                code = getattr(getattr(exc, "response", None), "status_code", None)
                if self.waits or failures == 0:
                    log.warning(
                        "Oczekiwanie na centralę przerwane (%s).",
                        f"HTTP {code}" if code else type(exc).__name__,
                    )
                self.waits = False
                failures += 1
                # Never judge access here: a certificate may be renewed meanwhile. The
                # heartbeat asks the same question and is the one that stops the probe.
                if code in {401, 403, 409}:
                    self.heartbeat_ready.set()
                # An older central has no doorbell (404); polling continues as before.
                delay = 300 if code == 404 else backoff(failures, cap=30)
            self.pause(self.wait_wake, delay)
        if waiting is not None:
            waiting.close()

    def refresh_due(self, heartbeat):
        """Fetch tasks when they may have changed, and regularly even if nothing says so."""
        version = tuple(
            heartbeat.get(key) for key in ("config_version", "assignment_id", "assignment_state")
        )
        if self.control_rang:
            self.control_rang = False
            self.tasks_version = None  # Stays due until a refresh succeeds.
        self.next_version = version
        return (
            not self.waits
            or version != self.tasks_version
            or time.monotonic() - self.last_tasks > 150
        )

    def register(self):
        self.request(
            "POST",
            "register",
            json={
                "instance_id": self.instance,
                "hardware_fingerprint": self.enrollment.fingerprint(self.enrollment.key()),
                "mac_addresses": device_macs(),
                "software_version": __version__,
            },
        )

    def request(self, method, path, **kwargs):
        if utcnow() >= self.certificate.not_valid_after_utc:
            self.invalid_token = True
            self.stop.set()
            raise ValueError("Certyfikat sondy wygasł")
        with self.client_lock:
            return super().request(method, path, **kwargs)

    def heartbeat_once(self):
        super().heartbeat_once()
        self.updates_once()
        if (
            self.certificate.not_valid_after_utc <= utcnow() + timedelta(days=30)
            and time.monotonic() >= self.next_renewal_check
        ):
            self.renew_certificate()
        if not self.cert_confirmed:
            self.request("POST", "certificates/confirm")
            self.cert_confirmed = True

    def renew_certificate(self):
        answer = self.request("POST", "certificates/renew")
        pem = answer["certificate"].encode("ascii")
        certificate = x509.load_pem_x509_certificate(pem)
        if certificate == self.certificate:
            self.next_renewal_check = time.monotonic() + 3600
            return
        if (
            certificate.public_key() != self.certificate.public_key()
            or certificate.not_valid_after_utc <= self.certificate.not_valid_after_utc
            or certificate.not_valid_before_utc > utcnow()
        ):
            raise ValueError("Nieprawidłowy certyfikat odnowienia")
        with self.client_lock:
            prior_pem = self.certificate.public_bytes(PEM)
            write_private(self.enrollment.certificate_path, pem)
            try:
                replacement = self.make_client(self.cfg)
            except Exception:
                write_private(self.enrollment.certificate_path, prior_pem)
                raise
            old, self.client = self.client, replacement
            self.certificate = certificate
            self.cert_confirmed = False
            old.close()

    def command(self, item):
        command_id = str(uuid.UUID(item["id"]))
        if self.state.command(command_id):
            return
        payload = item.get("payload", {})
        if item["command"] == "ota_update":
            self.update_requested(command_id, payload)
            return
        assignment = payload.get("assignment_id")
        expires_at = payload.get("expires_at")
        if item["command"] != "run_tests" or not assignment or not expires_at:
            self.state.save_command(command_id, "failed", "unsupported", self.boot)
            return
        device_ids = payload.get("device_ids")
        self.state.save_command(
            command_id,
            "test_pending",
            "test_requested",
            self.boot,
            {
                "assignment_id": str(uuid.UUID(assignment)),
                "expires_at": parse_time(expires_at).isoformat(),
                "device_ids": [str(uuid.UUID(x)) for x in device_ids] if device_ids else None,
            },
        )

    def update_requested(self, command_id, payload):
        version, manifest, signature = (
            payload.get("version"),
            payload.get("manifest"),
            payload.get("signature"),
        )
        if not (
            isinstance(version, str)
            and update.VERSION.fullmatch(version)
            and isinstance(manifest, str)
            and len(manifest) <= 2 * update.MAX_MANIFEST
            and isinstance(signature, str)
            and len(signature) <= 128
        ):
            self.state.save_command(command_id, "failed", "unsupported", self.boot)
            return
        self.state.save_command(
            command_id,
            "update_pending",
            "update_requested",
            self.boot,
            {"version": version, "manifest": manifest, "signature": signature},
        )

    def updates_once(self):
        """Hand a requested package to the root service, then report what it did."""
        for command_id, status, _detail, _boot in self.state.unacknowledged():
            if status == "update_pending":
                self.prepare_update(command_id)
            elif status == "update_waiting":
                self.finish_update(command_id)

    def prepare_update(self, command_id):
        payload = self.state.command_payload(command_id)
        try:
            if not update.INSTALLER.is_file() or not update.PUBLIC_KEY.is_file():
                raise update.Rejected("update_unavailable")
            manifest_bytes = base64.b64decode(payload["manifest"], validate=True)
            signature = base64.b64decode(payload["signature"], validate=True)
            manifest = update.read_manifest(
                manifest_bytes, signature, update.PUBLIC_KEY.read_bytes()
            )
            if manifest["version"] != payload["version"]:
                raise update.Rejected("update_package")
            if update.version_key(manifest["version"]) <= update.version_key(__version__):
                raise update.Rejected("update_not_newer")
            data = self.download_package(manifest)
            update.check_package(manifest, data)
            spool = update.SPOOL
            spool.mkdir(mode=0o700, exist_ok=True)
            for name, content in (
                ("package.tar", data),
                ("manifest.json", manifest_bytes),
                ("manifest.sig", signature),
                ("request.json", json.dumps({"command_id": command_id}).encode()),
            ):
                temporary = spool / f".{name}.tmp"
                temporary.write_bytes(content)
                os.replace(temporary, spool / name)  # request.json last: it starts the service
        except update.Rejected as exc:
            self.state.save_command(command_id, "failed", exc.code, self.boot)
            log.warning("Aktualizacja odrzucona (%s).", exc.code)
            return
        except (httpx.HTTPError, OSError, ValueError, KeyError, TypeError) as exc:
            self.state.save_command(command_id, "failed", "update_download", self.boot)
            log.warning("Aktualizacja nie pobrana (%s).", type(exc).__name__)
            return
        self.update_since[command_id] = time.monotonic()
        self.state.save_command(command_id, "update_waiting", "update_requested", self.boot)
        log.info("Aktualizacja %s przekazana do instalacji.", manifest["version"])

    def download_package(self, manifest):
        chunks, size = [], 0
        with self.client_lock:
            try:
                with self.client.stream("GET", f"agent-package/{manifest['version']}") as response:
                    response.raise_for_status()
                    for chunk in response.iter_bytes():
                        size += len(chunk)
                        if size > manifest["size"]:
                            raise update.Rejected("update_package")
                        chunks.append(chunk)
            finally:
                usage.settle(self.client)
        if size != manifest["size"]:
            raise update.Rejected("update_package")
        return b"".join(chunks)

    def finish_update(self, command_id):
        path = update.RESULTS / f"{command_id}.json"
        try:
            result = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            since = self.update_since.setdefault(command_id, time.monotonic())
            if time.monotonic() - since > UPDATE_WAIT_S:
                (update.SPOOL / "request.json").unlink(missing_ok=True)
                self.state.save_command(command_id, "failed", "update_timeout", self.boot)
            return
        except (OSError, ValueError):
            self.state.save_command(command_id, "failed", "update_failed", self.boot)
            return
        status, detail = result.get("status"), result.get("detail")
        if status not in {"completed", "failed"} or not re.fullmatch(
            r"update_[a-z_]{1,30}", str(detail)
        ):
            status, detail = "failed", "update_failed"
        self.state.save_command(command_id, status, detail, self.boot)
        self.update_since.pop(command_id, None)

    def pending_tests(self):
        with self.lock:
            assignment, state = self.assignment, self.assignment_state
        eligible = []
        for command_id in super().pending_tests():
            payload = self.state.command_payload(command_id)
            if state != "active" or payload.get("assignment_id") != assignment:
                self.state.save_command(command_id, "failed", "device_unavailable", self.boot)
            elif utcnow() >= parse_time(payload["expires_at"]):
                self.state.save_command(command_id, "failed", "expired", self.boot)
            else:
                self.state.save_command(command_id, "test_running", "test_requested", self.boot)
                eligible.append(command_id)
        return eligible

    def fail_interrupted_tests(self):
        for id, status, _detail, _boot in self.state.unacknowledged():
            if status == "test_running":
                self.state.save_command(id, "failed", "interrupted", self.boot)

    def refresh(self):
        data = self.request("GET", "tasks")
        assignment = data["assignment_id"]
        state = data["assignment_state"]
        ttl = data["tasks_ttl_s"]
        if not isinstance(ttl, int) or not 1 <= ttl <= 900:
            raise ValueError("Niedozwolony czas ważności zadań")
        tasks = [task | {"assignment_id": assignment} for task in data["devices"]]
        with self.lock:
            if assignment != self.assignment:
                with self.views_lock:  # they belong to the previous place
                    self.recorder_views, self.known_recorders = {}, {}
                    self.recorders_told = False
            self.assignment = assignment
            self.assignment_state = state
            self.task_ttl = ttl
            self.note_quick_interval(data)
            self.tasks = tasks if assignment and state == "active" else []
            self.last_tasks = time.monotonic()
            self.tasks_version = self.next_version
        self.watch_pictures(data)  # 1.7.1: 1.7.0 left this out, so nothing was watched

    def may_test(self, task):
        with self.lock:
            return (
                not self.invalid_token
                and not self.stop.is_set()
                and self.clock_ok
                and time.monotonic() - self.last_tasks < self.task_ttl
                and utcnow() < self.certificate.not_valid_after_utc
                and self.assignment_state == "active"
                and task in self.tasks
            )

    def test_with_confirmation(self, task, cycle, scheduled=None):
        outcome = super().test_with_confirmation(task, cycle, scheduled)
        return outcome in {"online", "offline", "auth_error", "stream_error"}

    def status_snapshot(self):
        """Fields shown on the probe's own screen, chosen one by one (never a task or a request)."""
        with self.lock:
            tasks = list(self.tasks)
            assignment, state = self.assignment, self.assignment_state
        now = utcnow()

        def next_test(task):
            start, step = parse_time(task["policy_starts_at"]), int(task["interval_s"])
            if now < start:
                return start.isoformat(timespec="seconds")
            slots = int((now - start).total_seconds() // step) + 1
            return (start + timedelta(seconds=slots * step)).isoformat(timespec="seconds")

        cameras = [
            {
                "id": str(task["id"])[:8],
                "next_test_at": next_test(task),
                "address": str(task["ip_address"]),
                "name": plain(task.get("name"))[:60],
                "location": plain(task.get("location"))[:60],
                "port": int(task["rtsp_port"]),
                "profile": str(task.get("camera_profile", "rtsp")),
                "interval_s": int(task["interval_s"]),
                "last": self.last_results.get(task["id"]),
            }
            for task in tasks
        ]
        until = self.certificate.not_valid_after_utc
        link = self.link_report()
        return {
            "central": {
                "last_ok_at": self.last_ok_at,
                "last_error": self.last_error,
                "failures": self.failures,
                "heartbeat_interval_s": HEARTBEAT_S,
                "rtt_ms": link.get("rtt_ms"),
                "clock_offset_ms": link.get("clock_offset_ms"),
                "waits": self.waits,
            },
            "assignment": {"state": state, "assigned": bool(assignment)},
            "certificate": {
                "not_after": until.isoformat(timespec="seconds"),
                "days_left": (until - utcnow()).days,
            },
            "clock_ok": self.clock_ok,
            "health": {
                "queue_pending": self.state.count(),
                "queue_rejected": self.state.rejected_count(),
                "rejected_reasons": self.state.rejected_reasons(),
                "cycle_s": round(self.cycle_duration_s, 1),
            },
            "cameras": cameras,
            "recorders": self.screen_recorders() if state == "active" else [],
            "recorders_told": self.recorders_told or state != "active",
            "quick_interval_s": self.quick_interval_s,
            "usage_today": {
                row["category"]: row["sent"] + row["received"]
                for row in self.state.usage("day = (SELECT max(day) FROM usage)", 3)
            },
            "batches": list(self.batches),
            "load": getattr(
                self, "last_load", None
            ),  # what uses the processor, by kind of work (1.9.0)
        }

    def heartbeat_body(self):
        with self.lock:
            body = super().heartbeat_body()
            if (
                self.assignment_state == "draining"
                and not self.cycling
                and not self.quick.testing
                and not body["health"]["queue_pending"]
            ):
                body["drained_assignment_id"] = self.assignment
            return body

    def cycle(self):
        with self.lock:
            if not self.tasks:
                return
            self.cycling = True
        try:
            super().cycle()
        finally:
            self.fail_interrupted_tests()
            with self.lock:
                self.cycling = False


def status_directory(cfg):
    return Path(cfg.get("status_dir", "/run/cctv-probe-v2"))


def start_status(cfg, enrollment):
    """Publish the panel snapshot when the runtime directory exists (systemd creates it)."""
    directory = status_directory(cfg)
    if not directory.is_dir():
        return None
    logging.getLogger().addHandler(panel_status.EventHandler(level=logging.INFO))
    server, enroll = urlsplit(cfg["server_url"]), urlsplit(cfg["enrollment_url"])

    address = {"value": None, "at": 0.0, "future": None}
    pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="lan-address")

    def lan_ip():
        """Looked up off the publisher thread; a slow lookup keeps the previous answer."""
        future = address["future"]
        if future is not None and future.done():
            address["value"], address["future"] = future.result(), None
        if address["future"] is None and time.monotonic() - address["at"] > 60:
            address["at"] = time.monotonic()
            address["future"] = pool.submit(lan_address, cfg["server_url"])
        return address["value"]

    def identity():
        fingerprint = None
        if enrollment.private_path.exists():
            fingerprint = enrollment.fingerprint(enrollment.key())
        return {
            "hostname": socket.gethostname()[:64],
            "macs": device_macs(),
            "lan_ip": lan_ip(),
            "fingerprint": fingerprint,
            "central_host": server.hostname,
            "central_port": server.port or 443,
            "enrollment_port": enroll.port or 443,
        }

    publisher = panel_status.Publisher(directory, identity)
    publisher.start()
    return publisher


def wait_until_removed(enrollment, pairing, terminated, interval=60):
    """Hold a refused probe until the operator removes it or its clock is corrected."""
    log.error("Centrala odrzuca sondę. Usuń ją w panelu i dodaj ponownie.")
    was_expired = enrollment.expired()
    while not terminated.is_set():
        try:
            state = enrollment.announce(pairing)
            if state == "removed":
                log.info("Sonda została usunięta w centrali.")
                enrollment.reset()
                return
            if state == "waiting":
                # The central does not know this key, for example after restoring a backup.
                # Keep the key and unsent results; only the certificate must be issued again.
                enrollment.certificate_path.unlink(missing_ok=True)
                return
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            log.warning("Centrala niedostępna (%s).", type(exc).__name__)
        if was_expired and not enrollment.expired():
            return
        terminated.wait(interval)


def run_probe(cfg, enrollment, pairing, stop, terminated):
    """Wait to be added, then work; after removal in the panel wait to be added again."""
    while not terminated.is_set():
        if not enrollment.certificate_path.exists():
            if not enrollment.wait_until_added(pairing, stop):
                break
        if not enrollment.expired():
            probe = CertificateProbe(cfg, enrollment)
            probe.stop = stop
            panel_status.attach(probe)
            try:
                code = probe.run()
            finally:
                panel_status.detach()
            if not probe.invalid_token or terminated.is_set():
                return code
            stop.clear()
        panel_status.set_phase("removed")
        wait_until_removed(enrollment, pairing, terminated)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default="/etc/cctv-probe-v2.ini")
    parser.add_argument("operation", choices=("pair", "collect", "run"))
    parser.add_argument("invitation", nargs="?", type=uuid.UUID)
    args = parser.parse_args(argv)
    if (args.operation == "pair") != (args.invitation is not None):
        parser.error("Podaj identyfikator zaproszenia dla polecenia pair")
    os.umask(0o077)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    lock = None
    try:
        cfg = read_config(args.config)
        enrollment = Enrollment(cfg)
        enrollment.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(enrollment.directory, 0o700)
        lock = DirectoryLock(enrollment.directory / "probe.lock")
        if args.operation == "run":
            importlib.import_module("cv2")
        url = cfg["enrollment_url"].rstrip("/") + "/api/v2/enrollment"
        with client(url, tls_context(cfg)) as pairing:
            if args.operation == "run":
                terminated = threading.Event()

                def terminate(*_):
                    terminated.set()
                    stop.set()

                stop = threading.Event()
                signal.signal(signal.SIGTERM, terminate)
                signal.signal(signal.SIGINT, terminate)
                publisher = start_status(cfg, enrollment)
                try:
                    return run_probe(cfg, enrollment, pairing, stop, terminated)
                finally:
                    panel_status.set_phase("stopped")
                    if publisher:
                        publisher.close()
                        try:
                            publisher.write()
                        except OSError:
                            pass  # the screen is informational; it never changes the exit code
            if args.operation == "pair":
                fingerprint = enrollment.pair(
                    args.invitation,
                    getpass.getpass("Sekret zaproszenia: ").strip(),
                    pairing,
                )
                print(f"Odcisk klucza sondy: {fingerprint}")
                return 0
            if enrollment.collect(pairing):
                print("Certyfikat odebrany. Sonda jest gotowa do przypisania.")
                return 0
            print("Zgłoszenie czeka na zatwierdzenie w centrali.")
            return 3
    except (
        OSError,
        RuntimeError,
        ImportError,
        ValueError,
        KeyError,
        httpx.HTTPError,
        configparser.Error,
    ) as exc:
        log.error("Operacja sondy nie powiodła się (%s).", type(exc).__name__)
        return 2
    finally:
        if lock:
            lock.release()


if __name__ == "__main__":
    raise SystemExit(main())
