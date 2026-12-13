"""Failed logins: kept in the history and reported when they come in series."""

import threading
from datetime import timedelta

from sqlalchemy import select

from app.kernel.events import publish
from app.kernel.models import AuditEvent, KernelEvent
from app.kernel.services import audit

TOPIC = "system.logins.v1"
ACTION = "login_failed"
# The first rule catches guessing, the second one guessing slow enough to avoid the lockout.
RULES = ((timedelta(minutes=10), 5), (timedelta(hours=24), 20))
REPEAT = timedelta(hours=1)
# One API process, many threads: two failures at once must not send two warnings.
lock = threading.Lock()


def login_failed(db, user, address, now):
    """Record the attempt and commit.

    A name that matches no account is never stored: people type passwords into that field.
    """
    with lock:
        audit(
            db,
            user.username if user else "nieznane konto",
            ACTION,
            user.id if user else None,
            {"address": address},
        )
        db.flush()
        recent = db.scalars(
            select(AuditEvent)
            .where(AuditEvent.action == ACTION, AuditEvent.occurred_at > now - RULES[-1][0])
            .order_by(AuditEvent.id.desc())
            .limit(RULES[-1][1])
        ).all()
        for period, limit in RULES:
            series = [x for x in recent if x.occurred_at > now - period][:limit]
            if len(series) < limit:
                continue
            last = db.scalar(
                select(KernelEvent.occurred_at)
                .where(KernelEvent.topic == TOPIC)
                .order_by(KernelEvent.id.desc())
                .limit(1)
            )
            if last is None or now - last >= REPEAT:
                publish(
                    db,
                    TOPIC,
                    "logins",
                    {
                        "attempts": len(series),
                        "minutes": int(period.total_seconds() // 60),
                        "accounts": sorted({x.actor for x in series})[:3],
                        "addresses": sorted({x.details["address"] for x in series})[:3],
                    },
                )
            break
        db.commit()
