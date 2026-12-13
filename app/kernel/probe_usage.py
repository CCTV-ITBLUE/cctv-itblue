"""Internet usage of probes: stored per day, summarised as a forecast for choosing a data plan."""

import math
from collections import defaultdict
from datetime import timedelta

from fastapi import APIRouter, Depends
from sqlalchemy import func, select

from app.kernel.database import get_db
from app.kernel.models import Probe, ProbeUsage, utc_now
from app.kernel.security import require_operator

router = APIRouter(prefix="/api/v1")
INTERNET = ("monitoring", "preview")
WINDOW_DAYS = 14  # the forecast follows how the probe has been used lately
HISTORY_DAYS = 62
MONTH_DAYS = 30
RESERVE = 1.3
GB = 1_000_000_000


def store(db, probe_id, rows, now):
    """Totals only grow, so a repeated or late report can never lower or double them."""
    for row in rows:
        if not now.date() - timedelta(days=400) <= row.day <= now.date() + timedelta(days=1):
            continue  # A probe with a wrong clock must still be able to report.
        item = db.get(ProbeUsage, (probe_id, row.day, row.category))
        if item is None:
            db.add(ProbeUsage(probe_id=probe_id, first_at=now, updated_at=now, **row.model_dump()))
            db.flush()
            continue
        item.sent = max(item.sent, row.sent)
        item.received = max(item.received, row.received)
        item.updated_at = now


def summary(rows, today):
    """rows: usage of one probe. Rates come from measured time, so a new probe has one too."""
    days = defaultdict(lambda: dict.fromkeys((*INTERNET, "network"), 0))
    for row in rows:
        days[row.day][row.category] = row.sent + row.received
    recent = [
        r for r in rows if r.category in INTERNET and r.day > today - timedelta(days=WINDOW_DAYS)
    ]
    measured_h = 0.0
    if recent:
        first, last = min(r.first_at for r in recent), max(r.updated_at for r in recent)
        # Days delivered together after a break carry one arrival time, but each took a day.
        whole_days = (max(r.day for r in recent) - min(r.day for r in recent)).days - 1
        measured_h = max((last - first).total_seconds() / 3600, whole_days * 24)
    result = {
        "measured_hours": round(measured_h, 1),
        "today": days[today] if today in days else None,
        "month": sum(
            totals[c]
            for day, totals in days.items()
            for c in INTERNET
            if (day.year, day.month) == (today.year, today.month)
        ),
        "days": [{"day": day, **days[day]} for day in sorted(days, reverse=True)],
        "per_day": None,
        "forecast": None,
        "plan_gb": None,
    }
    if measured_h >= 1:
        per_day = {
            c: round(sum(r.sent + r.received for r in recent if r.category == c) * 24 / measured_h)
            for c in INTERNET
        }
        result["per_day"] = per_day
        result["forecast"] = sum(per_day.values()) * MONTH_DAYS
        result["plan_gb"] = max(1, math.ceil(result["forecast"] * RESERVE / GB))
    return result


@router.get("/probe-usage")
def probe_usage(user=Depends(require_operator), db=Depends(get_db)):
    today = utc_now().astimezone().date()
    newest = db.scalar(select(func.max(ProbeUsage.day)))
    if newest and newest == today + timedelta(days=1):
        today = newest  # Midnight has already passed where the probes are.
    rows = defaultdict(list)
    for row in db.scalars(
        select(ProbeUsage).where(ProbeUsage.day > today - timedelta(days=HISTORY_DAYS))
    ):
        rows[row.probe_id].append(row)
    probes = db.scalars(select(Probe).where(Probe.archived_at.is_(None)).order_by(Probe.name))
    return [
        {"probe_id": p.id, "name": p.name, "location_id": p.location_id}
        | summary(rows[p.id], today)
        for p in probes
    ]
