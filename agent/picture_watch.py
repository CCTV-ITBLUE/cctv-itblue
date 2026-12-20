"""The probe program's side of picture watching: starts the child, tells it the cameras, keeps
what it reports, and restarts it after a crash. Without a working child the probe tests cameras
exactly as before."""

import base64
import binascii
import json
import logging
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime

from agent.image_limits import THUMB_MAX_BYTES

log = logging.getLogger("cctv.agent")

SAMPLE_FRESH_S = 600
THUMB_FRESH_S = 90  # older: the probe takes a new picture for the panel
RESTART_S = (5, 15, 60, 300)
STATES = {"learning", "ok", "covered", "moved", "frozen"}


def moment(epoch):
    return datetime.fromtimestamp(epoch, UTC).isoformat(timespec="seconds")


def camera_of(task):
    keys = (
        "id",
        "ip_address",
        "rtsp_port",
        "rtsp_path",
        "camera_profile",
        "onvif_port",
        "onvif_tls",
        "username",
        "password",
        "credential_version",
        "image_mode",
        "image_learn_from",
        "picture_every_s",
    )
    return {k: task.get(k) for k in keys}


def thumb_bytes(text):
    try:
        jpeg = base64.b64decode(text or "", validate=True)
    except (ValueError, binascii.Error):
        return None
    if len(jpeg) > THUMB_MAX_BYTES or not jpeg.startswith(b"\xff\xd8"):
        return None
    return jpeg


class PictureWatch:
    def __init__(self, on_change=None, command=None):
        self.on_change = on_change or (lambda id, what: None)
        self.command = command or [sys.executable, "-m", "agent.watch"]
        self.lock = threading.Lock()
        self.process = None
        self.cameras = []
        self.sent = None
        self.states = {}  # id -> {"state", "since", "started"}
        self.samples = {}  # id -> numbers with "at"
        self.frames_at = {}  # id -> monotonic time of the latest "live" report
        self.live = {}
        self.thumbs = {}  # id -> (epoch, JPEG): only the newest, only in memory
        self.stats = []  # what the child counted, one entry a minute
        self.failures = 0
        self.retry_at = 0.0
        self.closed = False

    # The probe program calls these.

    def update(self, tasks, frozen=lambda task: False):
        cameras = [
            camera_of(t)
            for t in tasks
            if t.get("image_mode") in {"guard", "patrol"} and not frozen(t)
        ]
        with self.lock:
            self.cameras = cameras
            known = {c["id"] for c in cameras}
            for memory in (self.states, self.samples, self.live, self.frames_at, self.thumbs):
                for id in set(memory) - known:
                    memory.pop(id, None)
        self.ensure()

    def ensure(self):
        """Start the child when there is something to watch; send it any change."""
        with self.lock:
            if self.closed:
                return
            if not self.cameras and self.process is None:
                return
            if self.process is not None and self.process.poll() is not None:
                self.process = None
                self.sent = None
                self.live.clear()
                self.failures += 1
                self.retry_at = (
                    time.monotonic() + RESTART_S[min(self.failures - 1, len(RESTART_S) - 1)]
                )
                log.warning("Pilnowanie obrazu zatrzymane; ponowne uruchomienie wkrótce.")
            if self.process is None:
                if time.monotonic() < self.retry_at:
                    return
                try:
                    self.process = subprocess.Popen(
                        self.command,
                        stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL,
                        text=True,
                        bufsize=1,
                    )
                except OSError:
                    self.failures += 1
                    self.retry_at = time.monotonic() + RESTART_S[-1]
                    return
                threading.Thread(
                    target=self.read, args=(self.process,), name="picture-read", daemon=True
                ).start()
            message = json.dumps({"cameras": self.cameras}, separators=(",", ":"))
            if message == self.sent:
                return
            try:
                self.process.stdin.write(message + "\n")
                self.process.stdin.flush()
                self.sent = message
            except (OSError, ValueError):
                pass  # The child died; the next call starts it again.

    def child_pid(self):
        with self.lock:
            return self.process.pid if self.process and self.process.poll() is None else None

    def is_live(self, id):
        """A guarded camera's stream gives frames right now (the child says so within ~5 s)."""
        with self.lock:
            return bool(self.live.get(id))

    def image(self, id):
        """What a result carries about the picture, or None when nothing fresh is known."""
        with self.lock:
            sample = self.samples.get(id)
            state = self.states.get(id)
        if not sample or time.time() - sample["at"] > SAMPLE_FRESH_S:
            return None
        report = {
            key: sample.get(key)
            for key in ("brightness", "contrast", "sharpness", "change", "night")
        }
        report["state"] = (state or {}).get("state") or sample.get("state") or "learning"
        if state:
            report["since"] = moment(state["since"])
            report["watched_since"] = moment(state["started"])
        return report

    def thumb(self, id):
        """The newest thumbnail of a watched camera, when it is fresh."""
        with self.lock:
            taken = self.thumbs.get(id)
        if not taken or time.time() - taken[0] > THUMB_FRESH_S:
            return None
        return taken[1]

    def take_stats(self):
        with self.lock:
            taken, self.stats = self.stats, []
        return taken

    def close(self):
        with self.lock:
            self.closed = True
            process, self.process = self.process, None
        if process is not None:
            try:
                process.stdin.close()
                process.wait(timeout=5)
            except (OSError, subprocess.TimeoutExpired, ValueError):
                process.kill()

    # The child's reports.

    def read(self, process):
        for line in process.stdout:
            try:
                self.handle(json.loads(line))
            except (ValueError, TypeError, KeyError):
                continue
        with self.lock:
            if self.process is process:
                self.live.clear()

    def handle(self, message):
        kind, id = message.get("t"), message.get("id")
        changed = None
        with self.lock:
            known = id is None or any(c["id"] == id for c in self.cameras)
            if not known:
                return
            if kind == "state" and message.get("state") in STATES:
                self.states[id] = {
                    "state": message["state"],
                    "since": float(message["since"]),
                    "started": float(message["started"]),
                }
                changed = "picture"
            elif kind == "sample":
                self.samples[id] = message
                self.frames_at[id] = time.monotonic()
            elif kind == "stream":
                self.live[id] = bool(message.get("live"))
                if self.live[id]:
                    self.frames_at[id] = time.monotonic()
                changed = "stream"
            elif kind == "thumb":
                jpeg = thumb_bytes(message.get("jpeg"))
                if jpeg:
                    self.thumbs[id] = (float(message["at"]), jpeg)
            elif kind == "stats":
                self.stats.append(message)
                del self.stats[:-30]
        if kind == "sample" or (kind == "stream" and message.get("live")):
            self.failures = 0  # the child works (patrol cameras report no streams)
        if changed:
            try:
                self.on_change(id, changed)
            except Exception as exc:  # A report must never stop the reading.
                log.warning("Zmiana obrazu nieobsłużona (%s).", type(exc).__name__)
