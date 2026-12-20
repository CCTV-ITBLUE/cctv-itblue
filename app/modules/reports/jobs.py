"""Offline detection, optional incident e-mail, daily aggregates, raw-log retention."""

import logging
from datetime import UTC, datetime, timedelta
from datetime import time as day_time
from zoneinfo import ZoneInfo

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.kernel import probe_load
from app.kernel.models import AuditEvent, Device, Location, OperatorSession, TestLog, utc_now
from app.modules.reports.models import DailyStat
from app.modules.reports.service import compute_sla

log = logging.getLogger("cctv.worker")


def aggregate_days(db, settings, now=None):
    now = now or utc_now()
    insert = pg_insert if db.bind.dialect.name == "postgresql" else sqlite_insert
    fields = {c.name for c in DailyStat.__table__.columns} - {
        "id",
        "device_id",
        "date",
        "calculated_at",
    }
    for location in db.scalars(select(Location)):
        tz = ZoneInfo(location.timezone_name)
        today = now.astimezone(tz).date()
        for device in db.scalars(select(Device).where(Device.location_id == location.id)):
            # Recalculate the acceptance window so late offline results amend daily summaries.
            for age in range(1, settings.result_max_age_days + 2):
                day = today - timedelta(days=age)
                if day < device.created_at.astimezone(tz).date():
                    continue
                start = datetime.combine(day, day_time.min, tzinfo=tz).astimezone(UTC)
                end = datetime.combine(day + timedelta(days=1), day_time.min, tzinfo=tz).astimezone(
                    UTC
                )
                values = {
                    k: v for k, v in compute_sla(db, device, start, end, now).items() if k in fields
                }
                values.update(device_id=device.id, date=day, calculated_at=now)
                db.execute(
                    insert(DailyStat)
                    .values(**values)
                    .on_conflict_do_update(index_elements=["device_id", "date"], set_=values)
                )


def retain(db, settings, now=None):
    now = now or utc_now()
    count = db.execute(
        delete(TestLog).where(TestLog.tested_at < now - timedelta(days=settings.raw_retention_days))
    ).rowcount
    db.execute(delete(OperatorSession).where(OperatorSession.expires_at < now))
    probe_load.forget_old(db, now)
    old = AuditEvent.occurred_at < now - timedelta(days=90)
    db.execute(delete(AuditEvent).where(AuditEvent.action == "login_failed", old))
    # Receipt IDs, compact observations, policies, maintenance and incidents are never pruned.
    return count


def daily(context):
    with context.sessions() as db:
        aggregate_days(db, context.settings)
        retain(db, context.settings)
        db.commit()
