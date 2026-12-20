"""Knowing that alarms arrive: who got the message about an incident, and channels that stopped.

A channel stops when the person blocks the bot, the phone drops its push subscription, or every
attempt fails. Until stage 5 such a channel was switched off without a word; now the person
hears about it through their other channels and sees it in the panel.
"""

from datetime import timedelta

from sqlalchemy import select

from app.kernel.events import publish
from app.kernel.models import AuditEvent, KernelEvent, Operator, utc_now
from app.modules.notifications.models import (
    NotificationDelivery,
    NotificationEvent,
    NotificationTarget,
)

TOPIC = "notification.channel_down.v1"
# The channel switches itself off: the bot was blocked, the phone dropped the subscription.
SWITCHED_OFF = {"push_expired", "telegram_blocked"}
REASONS = {
    "push_expired": "telefon albo przeglądarka unieważniły powiadomienia push",
    "telegram_blocked": "bot został zablokowany w Telegramie",
    "telegram_rejected": "Telegram odrzuca wiadomości do tej rozmowy",
    "push_rejected": "serwer push odrzuca wiadomości",
}
CHANNELS = {"telegram": "Telegram", "webpush": "Push", "email": "E-mail"}
# Shown in the panel this long after the failure; told again at most once a day.
SHOWN_DAYS = 7
TOLD_AGAIN_S = 86400
ALARM_TOPICS = (
    "alarm.opened.v1",
    "alarm.reminder.v1",
    "alarm.closed.v1",
    "notification.replay.v1",  # somebody who connected while it lasted
)


def channel_down(db, target, code, now=None):
    """Tell the owner through their other channels that this one stopped, once a day."""
    now = now or utc_now()
    told = db.scalar(
        select(KernelEvent.id).where(
            KernelEvent.topic == TOPIC,
            KernelEvent.subject_id == str(target.id),
            KernelEvent.occurred_at > now - timedelta(seconds=TOLD_AGAIN_S),
        )
    )
    if told:
        return
    publish(
        db,
        TOPIC,
        str(target.id),
        {
            "failed_target_id": str(target.id),
            "owner_id": str(target.owner_id) if target.owner_id else None,
            "label": target.label,
            "channel": target.channel,
            "error_code": code,
        },
    )


def hears_channel_down(db, event, target):
    """The owner's other working channels; a recipient of no account is looked after by the
    administrators."""
    p = event.payload
    if str(target.id) == p.get("failed_target_id"):
        return False
    if p.get("owner_id"):
        return str(target.owner_id) == p["owner_id"]
    if not target.owner_id:
        return True
    owner = db.get(Operator, target.owner_id)
    return bool(owner and owner.role == "admin")


def describe_channel_down(payload, settings):
    channel = CHANNELS.get(payload.get("channel"), payload.get("channel"))
    reason = REASONS.get(payload.get("error_code"), "kolejne próby wysłania się nie udały")
    short = f"{channel} „{payload.get('label')}” nie dostarcza alarmów: {reason}."
    return {
        "title": "IT-BLUE CCTV — KANAŁ POWIADOMIEŃ NIE DZIAŁA",
        "body": short
        + "\nPołącz go ponownie w Moje powiadomienia: "
        + settings.public_base_url
        + "/#/my-notifications",
        "short": short,
        "path": "/#/my-notifications",
    }


def broken(db, user, now=None):
    """Channels of this person (and, for an administrator, of no account) that stopped in the
    last days: switched off by the failure itself, or still on but no longer delivering."""
    now = now or utc_now()
    query = select(NotificationTarget)
    if user.role == "admin":
        query = query.where(
            (NotificationTarget.owner_id == user.id) | NotificationTarget.owner_id.is_(None)
        )
    else:
        query = query.where(NotificationTarget.owner_id == user.id)
    since = now - timedelta(days=SHOWN_DAYS)
    found = []
    for target in db.scalars(query):
        last = db.scalar(
            select(NotificationDelivery)
            .where(
                NotificationDelivery.target_id == target.id,
                NotificationDelivery.status.in_(["sent", "dead"]),
            )
            .order_by(NotificationDelivery.created_at.desc())
            .limit(1)
        )
        if not last or last.status != "dead" or last.created_at < since:
            continue  # Its latest message arrived, or the failure is old news.
        if last.created_at < target.created_at:
            continue  # Connected again since (a Telegram chat starts anew).
        if target.enabled and last.error_code in SWITCHED_OFF:
            continue  # Switched off by the failure, then connected again by the person.
        if not target.enabled and last.error_code not in SWITCHED_OFF:
            continue  # Switched off by a person, not by the failure.
        if not target.enabled and db.scalar(
            select(AuditEvent.id).where(
                AuditEvent.action == "notification.disable",
                AuditEvent.target_id == str(target.id),
                AuditEvent.occurred_at >= last.created_at,
            )
        ):
            continue  # The person removed the channel after it stopped.
        found.append(
            {
                "id": target.id,
                "label": target.label,
                "channel": target.channel,
                "enabled": target.enabled,
                "global": target.owner_id is None,
                "error_code": last.error_code,
                "reason": REASONS.get(last.error_code, "kolejne próby wysłania się nie udały"),
                "failed_at": last.created_at,
            }
        )
    working = (
        db.scalar(
            select(NotificationTarget.id).where(
                NotificationTarget.owner_id == user.id, NotificationTarget.enabled.is_(True)
            )
        )
        is not None
    )
    return {"broken": found, "no_channel": user.role == "admin" and not working}


def incident_deliveries(db, incident):
    """Every message about this incident: to whom, which channel, what happened and when."""
    rows = db.execute(
        select(NotificationDelivery, NotificationEvent, NotificationTarget)
        .join(NotificationEvent, NotificationDelivery.event_id == NotificationEvent.id)
        .join(KernelEvent, KernelEvent.id == NotificationEvent.id)
        .join(NotificationTarget, NotificationDelivery.target_id == NotificationTarget.id)
        .where(KernelEvent.topic.in_(ALARM_TOPICS), KernelEvent.subject_id == str(incident.id))
        .order_by(NotificationDelivery.created_at, NotificationTarget.label)
        .limit(200)
    ).all()
    people = {}
    result = []
    for delivery, event, target in rows:
        if target.owner_id and target.owner_id not in people:
            owner = db.get(Operator, target.owner_id)
            people[target.owner_id] = (owner.display_name or owner.username) if owner else "—"
        accepted = delivery.accepted_at
        result.append(
            {
                "id": delivery.id,
                "kind": event.kind,
                "person": people.get(target.owner_id, "Odbiorca z konfiguracji"),
                "label": target.label,
                "channel": target.channel,
                "status": delivery.status,
                "error_code": delivery.error_code,
                "created_at": delivery.created_at,
                "next_attempt_at": delivery.next_attempt_at,
                "accepted_at": accepted,
                "after_s": round((accepted - incident.opened_at).total_seconds())
                if accepted
                else None,
            }
        )
    return result
