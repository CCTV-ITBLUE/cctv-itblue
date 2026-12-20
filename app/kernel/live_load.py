"""Load in real time: the probes' readings while somebody watches, and the central's own server.

Probes (1.9.0) send a reading every 2 s only while the panel shows their load: the panel asks
every few seconds, which marks the probe as watched and rings it once. The last few minutes of
readings stay in this process's memory, never in the database.

The central reads its own server every 5 s (processor, memory, disk, each service by its
systemd cgroup, the API's requests) and keeps one row a minute for a week. A lasting overload
is told to the administrators like a failed backup (topic system.load.v1).
"""

import collections
import logging
import os
import shutil
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import delete, select

from app.kernel.events import publish
from app.kernel.models import CentralLoad, KernelEvent, utc_now

log = logging.getLogger(__name__)

WATCH_S = 15  # after the panel's last look; it asks every 2 s
ASK_S = 6  # no reading for this long: ring the probe again
STALE_S = 60  # readings older than this are from an earlier look
KEEP_LIVE = 300  # readings in memory per probe (10 min at 2 s)
EVERY_S = 5  # the central's own reading
KEEP_CENTRAL = 240  # 20 minutes of the central's readings in memory
KEEP_DAYS = 7
CGROUP = Path("/sys/fs/cgroup/system.slice")
SERVICES = {
    "api": "cctv-api.service",
    "alarms": "system-cctv\\x2dmodule.slice/cctv-module@alarms.service",
    "notifications": "system-cctv\\x2dmodule.slice/cctv-module@notifications.service",
    "reports": "system-cctv\\x2dmodule.slice/cctv-module@reports.service",
    "telegram_bot": "system-cctv\\x2dmodule.slice/cctv-module@telegram_bot.service",
    "database": "system-postgresql.slice",
    "gateway": "nginx.service",
}
TOPIC = "system.load.v1"
# Alarm rules for the central (minute rows): lasting, not a single spike.
BUSY_CPU = 85.0
BUSY_MINUTES = 10
FULL_RAM = 0.90
LOW_DISK = 0.10  # of the disk free
SLOW_MS = 2000.0
CALM_MINUTES = 5  # without a problem before "it works again" is told
REPEAT = timedelta(hours=6)


class ProbeLoads:
    def __init__(self, waits):
        self.waits = waits
        self.lock = threading.Lock()
        self.watched_until = {}
        self.asked_at = {}
        self.readings = {}  # probe id -> deque of (monotonic, reading)

    def look(self, probe_id):
        """Mark as watched; ring the probe when nothing came lately. Readings oldest first."""
        now = time.monotonic()
        with self.lock:
            self.watched_until[probe_id] = now + WATCH_S
            readings = self.readings.get(probe_id) or ()
            latest = max(
                self.asked_at.get(probe_id, -ASK_S), readings[-1][0] if readings else -ASK_S
            )
            ask = now - latest >= ASK_S
            if ask:
                self.asked_at[probe_id] = now
            # An old run (the page was closed a while) must not join the new one on the chart.
            result = [r for at, r in readings if now - at <= STALE_S]
        if ask:
            self.waits.ask_load(probe_id)
        return result

    def put(self, probe_id, reading):
        now = time.monotonic()
        with self.lock:
            if self.watched_until.get(probe_id, now) <= now:
                return False
            readings = self.readings.setdefault(probe_id, collections.deque(maxlen=KEEP_LIVE))
            readings.append(
                (now, reading | {"received_at": utc_now().isoformat(timespec="seconds")})
            )
        return True


def read_file(path):
    try:
        return Path(path).read_text()
    except OSError:
        return None


def machine_cpu():
    """(busy, total) jiffies of the whole server."""
    text = read_file("/proc/stat")
    if not text:
        return None
    # user nice system idle iowait irq softirq steal (guest is already counted in user)
    values = [int(x) for x in text.splitlines()[0].split()[1:9]]
    idle = values[3] + (values[4] if len(values) > 4 else 0)
    steal = values[7] if len(values) > 7 else 0  # taken by the provider's other machines
    return sum(values) - idle - steal, sum(values) - steal


def memory():
    text = read_file("/proc/meminfo") or ""
    info = {}
    for line in text.splitlines():
        key, _, rest = line.partition(":")
        if rest.strip():
            info[key] = int(rest.split()[0])
    if "MemTotal" not in info:
        return None
    total = info["MemTotal"] // 1024
    return total - info.get("MemAvailable", info.get("MemFree", 0)) // 1024, max(1, total)


def service_usage(root=None):
    """name -> (processor microseconds so far, memory bytes) from systemd's cgroups."""
    root = root or CGROUP
    found = {}
    for name, unit in SERVICES.items():
        stat = read_file(root / unit / "cpu.stat")
        if stat is None:
            continue
        usec = next((int(x.split()[1]) for x in stat.splitlines() if x.startswith("usage_usec")), 0)
        ram = read_file(root / unit / "memory.current")
        found[name] = (usec, int(ram) if ram and ram.strip().isdigit() else 0)
    return found


def p95(values):
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(0.95 * len(ordered)))] if ordered else None


class CentralMeter:
    """Reads the server every 5 s in a thread of the API process (it runs with one worker)."""

    def __init__(self, sessions, disk_path="/", start=True):
        self.sessions = sessions
        self.disk_path = disk_path
        self.lock = threading.Lock()
        self.readings = collections.deque(maxlen=KEEP_CENTRAL)
        self.cores = os.cpu_count() or 1
        self.durations = []  # seconds of API answers in the current reading
        self.errors = 0
        self.minute = []  # readings of the current minute
        self.minute_started = utc_now()
        self.last = None
        self.stop = threading.Event()
        self.thread = None
        if start:
            self.thread = threading.Thread(target=self.loop, name="central-load", daemon=True)
            self.thread.start()

    def request(self, seconds, status):
        with self.lock:
            if len(self.durations) < 100_000:
                self.durations.append(seconds)
            if status >= 500:
                self.errors += 1

    def live(self):
        with self.lock:
            return list(self.readings)

    def loop(self):
        while not self.stop.wait(EVERY_S):
            try:
                self.tick()
            except Exception as exc:  # Measuring must never stop the API.
                log.warning("Pomiar obciążenia centrali pominięty (%s).", type(exc).__name__)

    def read(self):
        now = time.monotonic()
        cpu = machine_cpu()
        services = service_usage()
        with self.lock:
            durations, self.durations = self.durations, []
            errors, self.errors = self.errors, 0
        last, self.last = self.last, (now, cpu, services)
        if last is None or cpu is None or last[1] is None:
            return None
        span = now - last[0]
        busy = cpu[0] - last[1][0]
        total = cpu[1] - last[1][1]
        cpu_pct = round(100.0 * busy / total, 1) if total > 0 else 0.0
        parts, ram_parts = {}, {}
        for name, (usec, ram) in services.items():
            before = last[2].get(name)
            if before is not None and span > 0:
                spent = max(0, usec - before[0]) / 1e6
                parts[name] = round(min(100.0, 100.0 * spent / (span * self.cores)), 2)
            ram_parts[name] = round(ram / 1048576)
        parts["system"] = round(max(0.0, cpu_pct - sum(parts.values())), 2)
        used, ram_total = memory() or (0, 1)
        try:
            disk = shutil.disk_usage(self.disk_path)
            disk_free, disk_total = disk.free // 1048576, disk.total // 1048576
        except OSError:
            disk_free = disk_total = None
        return {
            "at": datetime.now(UTC).isoformat(timespec="seconds"),
            "span_s": round(span, 1),
            "cpu": cpu_pct,
            "parts": parts,
            "ram_used_mb": used,
            "ram_total_mb": ram_total,
            "ram_pct": round(100.0 * used / ram_total, 1),
            "ram_parts_mb": ram_parts,
            "disk_free_mb": disk_free,
            "disk_total_mb": disk_total,
            "requests": len(durations),
            "requests_per_s": round(len(durations) / span, 2) if span > 0 else 0.0,
            "slow_ms": round(1000 * p95(durations), 1) if durations else None,
            "errors": errors,
            "durations": durations,
        }

    def tick(self):
        reading = self.read()
        if reading is None:
            return
        durations = reading.pop("durations")
        with self.lock:
            self.readings.append(reading)
        self.minute.append((reading, durations))
        if (utc_now() - self.minute_started).total_seconds() >= 60:
            self.close_minute()

    def close_minute(self):
        readings, self.minute = self.minute, []
        started, self.minute_started = self.minute_started, utc_now()
        if not readings:
            return
        rows = [r for r, _ in readings]
        durations = [d for _, ds in readings for d in ds]
        services = {}
        for name in {k for r in rows for k in r["parts"]}:
            services[name] = {
                "cpu": round(sum(r["parts"].get(name, 0) for r in rows) / len(rows), 2),
                "ram_mb": rows[-1]["ram_parts_mb"].get(name, 0),
            }
        last = rows[-1]
        row = CentralLoad(
            started_at=started.replace(microsecond=0),
            period_s=max(10, min(3600, round(sum(r["span_s"] for r in rows)))),
            cpu_avg=round(sum(r["cpu"] for r in rows) / len(rows), 1),
            cpu_max=max(r["cpu"] for r in rows),
            cores=self.cores,
            ram_used_mb=last["ram_used_mb"],
            ram_total_mb=last["ram_total_mb"],
            disk_free_mb=last["disk_free_mb"],
            disk_total_mb=last["disk_total_mb"],
            services=services,
            requests=sum(r["requests"] for r in rows),
            slow_ms=round(1000 * p95(durations), 1) if durations else None,
            errors=sum(r["errors"] for r in rows),
        )
        with self.sessions() as db:
            db.add(row)
            db.flush()  # judge() reads this minute too
            db.execute(
                delete(CentralLoad).where(
                    CentralLoad.started_at < utc_now() - timedelta(days=KEEP_DAYS)
                )
            )
            judge(db, utc_now())
            db.commit()

    def close(self):
        self.stop.set()


def problems(rows):
    """Words for what lasts in the central's last minutes (newest last); empty when fine."""
    if not rows:
        return []
    found = []
    recent = rows[-BUSY_MINUTES:]
    if len(recent) >= BUSY_MINUTES and all(r.cpu_avg >= BUSY_CPU for r in recent):
        found.append("cpu_busy")
    last = rows[-1]
    if last.ram_used_mb >= FULL_RAM * last.ram_total_mb:
        found.append("ram_full")
    if last.disk_free_mb is not None and last.disk_total_mb:
        if last.disk_free_mb < LOW_DISK * last.disk_total_mb:
            found.append("disk_low")
    if len(recent) >= BUSY_MINUTES and all(
        r.slow_ms is not None and r.slow_ms >= SLOW_MS for r in recent
    ):
        found.append("slow")
    return found


def judge(db, now):
    """Tell the administrators once when the server is overloaded and once when it is fine."""
    rows = list(
        db.scalars(
            select(CentralLoad)
            .where(CentralLoad.started_at >= now - timedelta(minutes=BUSY_MINUTES + 2))
            .order_by(CentralLoad.started_at)
        )
    )
    found = problems(rows)
    last = db.scalar(
        select(KernelEvent)
        .where(KernelEvent.topic == TOPIC)
        .order_by(KernelEvent.id.desc())
        .limit(1)
    )
    reported = bool(last) and not last.payload["ok"]
    if found:
        same = reported and set(last.payload.get("problems", [])) == set(found)
        if same and now - last.occurred_at < REPEAT:
            return
    else:
        # "Works again" only after a few calm minutes in a row, so a border case does not flap.
        calm = len(rows) >= CALM_MINUTES and not any(
            problems(rows[: i + 1]) for i in range(len(rows) - CALM_MINUTES, len(rows))
        )
        if not reported or not calm:
            return
    newest = rows[-1] if rows else None
    publish(
        db,
        TOPIC,
        "central",
        {
            "ok": not found,
            "problems": found,
            "cpu": newest.cpu_avg if newest else None,
            "ram_pct": round(100 * newest.ram_used_mb / newest.ram_total_mb, 1) if newest else None,
            "disk_free_mb": newest.disk_free_mb if newest else None,
            "slow_ms": newest.slow_ms if newest else None,
        },
    )
    db.flush()  # the sessions do not flush by themselves


def central_series(rows):
    return [
        {
            "at": r.started_at,
            "cpu_avg": r.cpu_avg,
            "cpu_max": r.cpu_max,
            "ram_pct": round(100 * r.ram_used_mb / r.ram_total_mb, 1),
            "disk_free_mb": r.disk_free_mb,
            "services": r.services,
            "requests": r.requests,
            "slow_ms": r.slow_ms,
            "errors": r.errors,
        }
        for r in rows
    ]
