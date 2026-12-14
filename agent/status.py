"""Read-only status snapshot for the probe's own screen.

The agent writes a small JSON file every few seconds. The screen is a separate process under
another user and reads only this file. Every field is chosen here by name: nothing is copied
wholesale from a task, a request or the queue, so camera passwords, tokens and RTSP paths
cannot reach the snapshot.
"""

import collections
import json
import logging
import os
import threading
from datetime import UTC, datetime
from pathlib import Path

from agent import __version__

log = logging.getLogger("cctv.probe.status")
SCHEMA = 1
EVENT_LIMIT = 50
EVENTS = collections.deque(maxlen=EVENT_LIMIT)
_lock = threading.Lock()
_phase = {"phase": "starting"}
_probe = None


def now():
    return datetime.now(UTC).isoformat(timespec="seconds")


class EventHandler(logging.Handler):
    """Keeps the latest agent log lines. Agent messages already carry no secrets."""

    def emit(self, record):
        try:
            EVENTS.append(
                {"at": now(), "level": record.levelname, "text": record.getMessage()[:240]}
            )
        except Exception:  # noqa: BLE001 - logging must never break the agent
            pass


def set_phase(phase, **info):
    """phase: starting, waiting (to be added), working, removed, stopped."""
    with _lock:
        _phase.clear()
        _phase.update(phase=phase, **info)


def attach(probe):
    global _probe
    with _lock:
        _probe = probe


def detach():
    attach(None)


def build(identity=None):
    with _lock:
        data = {"phase": dict(_phase), "probe": _probe}
    snapshot = {
        "schema": SCHEMA,
        "written_at": now(),
        "agent_version": __version__,
        "pid": os.getpid(),
        "phase": data["phase"].get("phase", "starting"),
        "waiting": {k: v for k, v in data["phase"].items() if k in {"state", "code"}},
        "events": list(EVENTS),
    }
    if identity:
        try:
            snapshot["identity"] = identity()
        except Exception as exc:  # noqa: BLE001 - informational only
            log.debug("Tożsamość niedostępna (%s).", type(exc).__name__)
    probe = data["probe"]
    if probe is not None:
        try:
            snapshot.update(probe.status_snapshot())
            snapshot["phase"] = "working"
        except Exception as exc:  # noqa: BLE001
            log.debug("Migawka stanu niedostępna (%s).", type(exc).__name__)
    return snapshot


class Publisher(threading.Thread):
    def __init__(self, directory, identity=None, interval=5.0):
        super().__init__(name="status", daemon=True)
        self.path = Path(directory) / "status.json"
        self.identity = identity
        self.interval = interval
        self.halt = threading.Event()
        self.failed = False

    def write(self):
        text = json.dumps(build(self.identity), ensure_ascii=False, sort_keys=True)
        temporary = self.path.with_name("status.json.tmp")
        temporary.write_text(text, encoding="utf-8")
        os.chmod(temporary, 0o640)
        os.replace(temporary, self.path)

    def run(self):
        while not self.halt.is_set():
            try:
                self.write()
                self.failed = False
            except (OSError, ValueError) as exc:
                if not self.failed:
                    log.warning("Migawka stanu nie jest zapisywana (%s).", type(exc).__name__)
                self.failed = True
            self.halt.wait(self.interval)

    def close(self):
        """Stop the thread and wait for it, so a final write never races with a periodic one."""
        self.halt.set()
        if self.is_alive():
            self.join(timeout=5)
