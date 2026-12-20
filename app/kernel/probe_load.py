"""What watching costs a probe, and how many more cameras it can take while staying stable.

The probe sends a sample every five minutes (agent 1.7.0). The estimate uses the probe's own
measured cost per camera once it watches some; before that it says it is only a guess.
"""

import math
from datetime import timedelta

from sqlalchemy import delete, select

from app.kernel.models import ProbeLoad

KEEP_DAYS = 7  # 1.19.0: a sample a minute, kept a week (the owner's choice)
WINDOW = timedelta(hours=24)
CPU_LIMIT = 70.0  # percent of the whole probe, leaving room for tests and live views
RAM_LIMIT = 0.70  # of the probe's memory
TEMP_LIMIT = 75.0  # degrees; a Raspberry Pi slows itself down from about 80
TEMP_WARN = 70.0
PATROL_WEIGHT = 0.15  # a short visit every 45 s costs a fraction of a lasting stream
PATROL_PACE = 45  # cameras one probe visits on time (4 at once, about 4 s each, every 45 s)
GUESS = {"cpu": 2.0, "ram": 25.0}  # per guarded camera on a Raspberry Pi 4, before measuring
BASE = {"cpu": 3.0, "ram": 120.0}  # the probe program watching nothing
MEASURED_AFTER_S = 1800  # half an hour of samples with cameras watched


def store(db, probe_id, samples, now):
    """A sample sent again changes nothing; one with a wildly wrong time is dropped."""
    for sample in samples:
        if not now - timedelta(days=KEEP_DAYS) <= sample.started_at <= now + timedelta(hours=1):
            continue
        if db.get(ProbeLoad, (probe_id, sample.started_at)) is None:
            db.add(ProbeLoad(probe_id=probe_id, **sample.model_dump()))
            db.flush()


def forget_old(db, now):
    db.execute(delete(ProbeLoad).where(ProbeLoad.started_at < now - timedelta(days=KEEP_DAYS)))


def recent(db, probe_id, now, window=WINDOW):
    return list(
        db.scalars(
            select(ProbeLoad)
            .where(ProbeLoad.probe_id == probe_id, ProbeLoad.started_at >= now - window)
            .order_by(ProbeLoad.started_at)
        )
    )


def high(values, share=0.9):
    """A busy moment rather than the very worst one: one spike must not close the probe."""
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, math.floor(share * len(ordered)))]


def capacity(rows):
    """rows: samples of one probe, oldest first. None when nothing is known yet."""
    if not rows:
        return None
    last = rows[-1]
    cpu_now = high([r.cpu_avg for r in rows])
    ram_now = last.ram_used_mb
    temps = [r.temp_max_c for r in rows if r.temp_max_c is not None]
    temp = max(temps) if temps else None
    watching = [r for r in rows if r.guarded or r.patrolled]
    idle = [r for r in rows if not r.guarded and not r.patrolled]
    base_cpu = high([r.cpu_avg for r in idle]) if idle else BASE["cpu"]
    base_ram = high([r.own_ram_mb for r in idle]) if idle else BASE["ram"]
    measured = sum(r.period_s for r in watching) >= MEASURED_AFTER_S
    per = dict(GUESS)
    if measured:
        units = [r.guarded + PATROL_WEIGHT * r.patrolled for r in watching]
        unit = sum(units) / len(units)
        if unit > 0:
            cpu = high([r.cpu_avg for r in watching])
            ram = high([r.own_ram_mb for r in watching])
            per = {
                "cpu": max(0.2, (cpu - base_cpu) / unit),
                "ram": max(2.0, (ram - base_ram) / unit),
            }
    room = {
        "cpu": CPU_LIMIT - cpu_now,
        "ram": RAM_LIMIT * last.ram_total_mb - ram_now,
    }
    fits = {key: room[key] / per[key] for key in room}
    reason = min(fits, key=fits.get)
    more_guard = max(0, math.floor(fits[reason]))
    more_patrol = max(
        0, min(math.floor(fits[reason] / PATROL_WEIGHT), PATROL_PACE - last.patrolled)
    )
    if temp is not None and temp >= TEMP_LIMIT:
        more_guard, more_patrol, reason = 0, 0, "temp"
    return {
        "measured": measured,
        "samples": len(rows),
        "at": last.started_at,
        "cpu": round(cpu_now, 1),
        "cpu_limit": CPU_LIMIT,
        "ram_used_mb": ram_now,
        "ram_total_mb": last.ram_total_mb,
        "ram_limit_mb": round(RAM_LIMIT * last.ram_total_mb),
        "temp_max_c": temp,
        "temp_limit_c": TEMP_LIMIT,
        "hot": temp is not None and temp >= TEMP_WARN,
        "guarded": last.guarded,
        "patrolled": last.patrolled,
        "per_guard": {"cpu": round(per["cpu"], 2), "ram_mb": round(per["ram"], 1)},
        "more_guard": more_guard,
        "more_patrol": more_patrol,
        "limit": reason,
        "lan_rx_kbps": last.lan_rx_kbps,
        "stream_drops": sum(r.stream_drops for r in rows),
    }


def series(rows):
    """For the panel's chart: one point a sample."""
    return [
        {
            "at": r.started_at,
            "cpu_avg": r.cpu_avg,
            "cpu_max": r.cpu_max,
            "ram_pct": round(100 * r.ram_used_mb / r.ram_total_mb, 1),
            "temp_max_c": r.temp_max_c,
            "guarded": r.guarded,
            "patrolled": r.patrolled,
            "lan_rx_kbps": r.lan_rx_kbps,
            "frame_ms": r.frame_ms,
            "stream_drops": r.stream_drops,
            "parts": r.parts,
            "ram_parts_mb": r.ram_parts_mb,
            "lan_tx_kbps": r.lan_tx_kbps,
            "live_streams": r.live_streams,
        }
        for r in rows
    ]


# Alarm rules (central 1.19.0): what lasts ten minutes, never a single spike.
ALARM_WINDOW = timedelta(minutes=10)
BUSY_CPU = 85.0
FULL_RAM = 0.90
WARM = 75.0
DROPS = 6  # broken camera streams in ten minutes


CALM_WINDOW = timedelta(minutes=5)  # an open load alarm ends only after this much calm
CALM_CPU = 80.0
CALM_TEMP = 72.0
CALM_RAM = 0.85
LATE = timedelta(minutes=7)  # samples arrive up to one period (5 min before 1.9.0) late


def newest(rows, span):
    """The newest samples that together cover span, or None when they do not reach it."""
    taken, covered = [], 0
    for row in reversed(rows):
        taken.append(row)
        covered += row.period_s
        if covered >= span.total_seconds():
            return taken
    return None


def load_issues(rows, now, held=()):
    """Short words for a lasting overload of one probe; rows oldest first.

    A word starts after ten minutes over the line and, once in an open alarm (held),
    stays until five calm minutes under a lower line, so a border value does not
    open and close the alarm again and again. Late samples are expected.
    """
    rows = [
        r for r in rows if r.started_at + timedelta(seconds=r.period_s) >= now - LATE - ALARM_WINDOW
    ]
    if not rows or rows[-1].started_at + timedelta(seconds=rows[-1].period_s) < now - LATE:
        return []
    busy, calm = newest(rows, ALARM_WINDOW), newest(rows, CALM_WINDOW)

    def lasting(word, over, under):
        if word in held:
            return not (calm and all(under(r) for r in calm))
        return bool(busy) and all(over(r) for r in busy)

    issues = []
    if lasting("cpu_busy", lambda r: r.cpu_avg >= BUSY_CPU, lambda r: r.cpu_avg < CALM_CPU):
        issues.append("cpu_busy")
    full = rows[-1].ram_used_mb >= FULL_RAM * rows[-1].ram_total_mb  # memory: at once
    if "ram_full" in held:
        full = not (calm and all(r.ram_used_mb < CALM_RAM * r.ram_total_mb for r in calm))
    if full:
        issues.append("ram_full")
    if lasting(
        "cpu_warm",
        lambda r: r.temp_max_c is not None and r.temp_max_c >= WARM,
        lambda r: r.temp_max_c is None or r.temp_max_c < CALM_TEMP,
    ):
        issues.append("cpu_warm")
    if "streams_dropping" in held:
        dropping = not (calm and all(r.stream_drops == 0 for r in calm))
    else:
        dropping = sum(r.stream_drops for r in newest(rows, ALARM_WINDOW) or rows) >= DROPS
    if dropping:
        issues.append("streams_dropping")
    return issues
