"""What the probe's work costs: processor, memory, heat and camera traffic, every few minutes.

The central keeps these samples, so how many more cameras a probe can take is judged from what
it really did. Counting must never stop monitoring: every reading may fail on its own.
"""

import collections
import threading
import time
from datetime import UTC, datetime

from agent import usage

PERIOD_S = 300
KEPT = 24  # two hours of samples wait when the central does not answer


class LoadMeter:
    def __init__(self, child_pid=lambda: None, watch_stats=lambda: []):
        self.child_pid = child_pid
        self.watch_stats = watch_stats
        self.lock = threading.Lock()
        self.samples = collections.deque(maxlen=KEPT)
        self.begin()

    def begin(self):
        self.started = time.time()
        self.started_mono = time.monotonic()
        self.cpu = []
        self.temps = []
        self.received = self.lan_received()

    @staticmethod
    def lan_received():
        try:
            return usage.interface_totals()[1]
        except Exception:
            return None

    def note(self, health):
        """Called with each heartbeat's health readings."""
        with self.lock:
            if health.get("cpu_percent") is not None:
                self.cpu.append(float(health["cpu_percent"]))
            if health.get("cpu_temp_c") is not None:
                self.temps.append(float(health["cpu_temp_c"]))
            if time.monotonic() - self.started_mono >= PERIOD_S:
                self.close_period()

    def close_period(self):
        period = time.monotonic() - self.started_mono
        sample = self.measure(period)
        if sample is not None:
            self.samples.append(sample)
        self.begin()

    def measure(self, period):
        try:
            import psutil

            memory = psutil.virtual_memory()
            own = psutil.Process().memory_info().rss
            pid = self.child_pid()
            if pid:
                try:
                    own += psutil.Process(pid).memory_info().rss
                except psutil.Error:
                    pass
            cores = psutil.cpu_count() or 1
        except Exception:
            return None
        if not self.cpu:
            return None
        received = self.lan_received()
        lan = None
        if received is not None and self.received is not None and received >= self.received:
            lan = round((received - self.received) * 8 / 1000 / period, 1)
        stats = self.watch_stats()
        frames = sum(int(s.get("frames") or 0) for s in stats)
        work = sum(float(s.get("frame_ms") or 0) * int(s.get("frames") or 0) for s in stats)
        last = stats[-1] if stats else {}
        return {
            "started_at": datetime.fromtimestamp(self.started, UTC).isoformat(timespec="seconds"),
            "period_s": max(30, min(3600, round(period))),
            "cpu_avg": round(sum(self.cpu) / len(self.cpu), 1),
            "cpu_max": round(max(self.cpu), 1),
            "cores": cores,
            "ram_used_mb": round((memory.total - memory.available) / 1048576),
            "ram_total_mb": max(1, round(memory.total / 1048576)),
            "own_ram_mb": round(own / 1048576),
            "temp_max_c": round(max(self.temps), 1) if self.temps else None,
            "guarded": int(last.get("guarded") or 0),
            "patrolled": int(last.get("patrolled") or 0),
            "frames": frames,
            "frame_ms": round(work / frames, 2) if frames else None,
            "lan_rx_kbps": lan,
            "stream_drops": sum(int(s.get("drops") or 0) for s in stats),
        }

    def pending(self):
        with self.lock:
            return list(self.samples)

    def sent(self, samples):
        with self.lock:
            for sample in samples:
                try:
                    self.samples.remove(sample)
                except ValueError:
                    pass
