from datetime import timedelta

from sqlalchemy import func, select

from app.kernel.models import Operator, utc_now
from app.modules.notifications.channels import effective
from app.modules.notifications.models import (
    NotificationAttempt,
    NotificationDelivery,
    NotificationTarget,
)


def health(context, db):
    cfg = effective(context, db)
    targets = list(
        db.scalars(select(NotificationTarget).where(NotificationTarget.enabled.is_(True)))
    )
    targets = [t for t in targets if not t.owner_id or db.get(Operator, t.owner_id).active]
    configured = bool(targets) and all(cfg.ready(t.channel) for t in targets)
    failed = db.scalar(
        select(func.count())
        .select_from(NotificationDelivery)
        .join(NotificationTarget, NotificationDelivery.target_id == NotificationTarget.id)
        # A person who left (blocked the bot, removed the browser) is no failure of the system.
        .where(NotificationDelivery.status == "dead", NotificationTarget.enabled.is_(True))
    )
    retries = db.scalar(
        select(func.count())
        .select_from(NotificationDelivery)
        .where(NotificationDelivery.status == "retry")
    )
    accepted = db.scalar(select(func.max(NotificationDelivery.accepted_at)))
    attempted = db.scalar(select(func.max(NotificationAttempt.started_at)))
    backlog = db.scalar(
        select(func.count())
        .select_from(NotificationDelivery)
        .where(
            NotificationDelivery.status.in_(["pending", "retry", "sending"]),
            NotificationDelivery.next_attempt_at < utc_now() - timedelta(minutes=5),
        )
    )
    return [
        {
            "module": context.module_id,
            "job": "recipients",
            "ready": configured,
            "critical": True,
            "error_code": None if configured else "no_working_channel",
        },
        {
            "module": context.module_id,
            "job": "public_url",
            "ready": bool(context.settings.public_base_url),
            "critical": True,
            "error_code": None if context.settings.public_base_url else "public_url_missing",
        },
        {
            "module": context.module_id,
            "job": "delivery",
            "ready": not failed and not retries and not backlog,
            "critical": True,
            "error_code": "dead_letters"
            if failed
            else "delivery_retry"
            if retries
            else "backlog"
            if backlog
            else None,
            "last_success_at": accepted,
            "last_attempt_at": attempted,
            "retrying": retries,
            "dead_letters": failed,
            "overdue": backlog,
        },
    ]
