"""What uses the probe right now, split by the work it does (probe 1.9.0).

Every few seconds the probe reads the processor time of its own threads and child processes
and puts each under one kind of work. What the whole machine used beyond that is "the rest of
the system". Reading this costs a few milliseconds; nothing is written to disk.

Threads are known by their names, children by the `--for=` word the probe puts on their command
line (never an address or a password). Work that starts and ends between two readings is not
seen by its process and counts as the rest of the system.
"""

import threading
import time
from datetime import UTC, datetime

from agent import usage

# Shown in the panel in this order; "system" is everything outside the probe program.
PARTS = (
    "tests",
    "watch",
    "live",
    "thumbs",
    "on_demand",
    "recorders",
    "central",
    "screen",
    "program",
    "system",
)
THREADS = {
    "MainThread": "tests",
    "quick-checks": "tests",
    "heartbeat": "central",
    "result-sender": "central",
    "central-wait": "central",
    "load-live": "screen",
    "screen-sender": "screen",
    "camera-preview": "on_demand",
    "recorders": "recorders",
    "picture-read": "watch",
    "thumbnails": "thumbs",
    "live": "live",
    "live-read": "live",
}
FOR = {"tests", "live", "thumbs", "on_demand"}  # what agent.frame may be started for


def part_of_thread(name):
    return THREADS.get(name or "", "program")


def part_of_child(cmdline):
    words = cmdline or []
    for word in words:
        if word.startswith("--for=") and word[6:] in FOR:
            return word[6:]
    if "agent.watch" in words:
        return "watch"
    if words and words[0].rsplit("/", 1)[-1] == "ping":
        return "tests"
    return "program"


def temperature():
    try:
        with open("/sys/class/thermal/thermal_zone0/temp") as f:
            return round(int(f.read()) / 1000, 1)
    except (OSError, ValueError):
        return None


class Costs:
    """One reading at a time (callers hold no lock); the first one only sets the start."""

    def __init__(self, psutil_module=None):
        if psutil_module is None:
            import psutil as psutil_module
        self.ps = psutil_module
        self.cores = self.ps.cpu_count() or 1
        self.lock = threading.Lock()
        self.threads = {}  # native id -> processor seconds so far
        self.children = {}  # pid -> processor seconds so far
        self.busy = None
        self.at = None
        self.net = None

    def machine_busy(self):
        times = self.ps.cpu_times()
        idle = getattr(times, "idle", 0) + getattr(times, "iowait", 0)
        guest = getattr(times, "guest", 0) + getattr(times, "guest_nice", 0)  # already in user
        return sum(times) - idle - guest - getattr(times, "steal", 0)

    def read(self):
        with self.lock:
            return self._read()

    def _read(self):
        now = time.monotonic()
        own = self.ps.Process()
        names = {t.native_id: t.name for t in threading.enumerate()}
        seconds = dict.fromkeys(PARTS, 0.0)
        memory = dict.fromkeys(PARTS, 0.0)
        threads = {}
        for thread in own.threads():
            spent = thread.user_time + thread.system_time
            threads[thread.id] = spent
            before = self.threads.get(thread.id, spent if self.at is None else 0.0)
            seconds[part_of_thread(names.get(thread.id))] += max(0.0, spent - before)
        memory["program"] += own.memory_info().rss
        children, streams = {}, 0
        for child in own.children(recursive=True):
            try:
                with child.oneshot():
                    times = child.cpu_times()
                    spent = times.user + times.system
                    part = part_of_child(child.cmdline())
                    rss = child.memory_info().rss
            except self.ps.Error:
                continue
            children[child.pid] = spent
            before = self.children.get(child.pid, spent if self.at is None else 0.0)
            seconds[part] += max(0.0, spent - before)
            memory[part] += rss
            streams += part == "live"
        busy = self.machine_busy()
        sent, received = usage.interface_totals()
        first = self.at is None
        span = now - self.at if self.at else 0.0
        result = None
        if not first and span > 0:
            scale = 100.0 / (span * self.cores)
            parts = {k: round(min(100.0, v * scale), 2) for k, v in seconds.items()}
            total = round(min(100.0, max(0.0, (busy - self.busy) * scale)), 1)
            parts["system"] = round(max(0.0, total - sum(parts.values())), 2)
            vm = self.ps.virtual_memory()
            last_sent, last_received = self.net
            result = {
                "at": datetime.now(UTC).isoformat(timespec="seconds"),
                "cpu": total,
                "parts": parts,
                "ram_pct": round(vm.percent, 1),
                "ram_used_mb": round((vm.total - vm.available) / 1048576),
                "ram_total_mb": max(1, round(vm.total / 1048576)),
                "ram_parts_mb": {k: round(v / 1048576) for k, v in memory.items() if v},
                "temp_c": temperature(),
                "rx_kbps": round(max(0, received - last_received) * 8 / 1000 / span, 1),
                "tx_kbps": round(max(0, sent - last_sent) * 8 / 1000 / span, 1),
                "live_streams": streams,
            }
        self.threads, self.children = threads, children
        self.busy, self.at, self.net = busy, now, (sent, received)
        return result
