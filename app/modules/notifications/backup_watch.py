"""Warn the operators when the database has no recent, proven backup."""

from datetime import timedelta

from sqlalchemy import select

from app.kernel.contracts import Context
from app.kernel.events import publish
from app.kernel.models import KernelEvent, utc_now

TOPIC = "system.backup.v1"
REPEAT = timedelta(hours=24)
# A copy kept only on the server is a known, standing choice: a weekly word is enough.
QUIET_PROBLEMS = {"no_offsite"}
QUIET_REPEAT = timedelta(days=7)
# About half an hour: a computer back from a weekend off first gets time to catch up.
PATIENCE = 6
streak = 0


def watch_backup(context):
    global streak
    operations = context.modules.by_id.get("operations")
    if not operations:
        return
    config = Context(context.settings, context.sessions, context.modules, "operations")
    with context.sessions() as db:
        (check,) = operations.health(config, db)
        if not check["critical"]:
            return  # The owner does not require a backup here.
        streak = 0 if check["ready"] else streak + 1
        last = db.scalar(
            select(KernelEvent)
            .where(KernelEvent.topic == TOPIC)
            .order_by(KernelEvent.id.desc())
            .limit(1)
        )
        reported = bool(last) and not last.payload["ok"]
        if check["ready"]:
            news = reported
        else:
            same = reported and last.payload.get("problem") == check["problem"]
            repeat = QUIET_REPEAT if same and check["problem"] in QUIET_PROBLEMS else REPEAT
            due = not reported or utc_now() - last.occurred_at >= repeat
            news = due and streak >= PATIENCE
        if news:
            at = check["last_success_at"]
            publish(
                db,
                TOPIC,
                "backup",
                {
                    "ok": check["ready"],
                    "problem": check["problem"],
                    "last_success_at": at.isoformat() if at else None,
                },
            )
            db.commit()
