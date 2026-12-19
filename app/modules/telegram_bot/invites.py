"""One-time invitations. An invitation is a recipient without a chat yet: switched off, with the
name and scope chosen in the panel, until the person opens the link in Telegram."""

import hashlib
import secrets
from datetime import datetime, timedelta

from sqlalchemy import select

from app.kernel.models import Operator, utc_now
from app.kernel.services import audit
from app.modules.notifications.channels import invited_until
from app.modules.notifications.crypto import decrypt, encrypt
from app.modules.notifications.models import NotificationTarget
from app.modules.notifications.service import owner_scope, replay_open

VALID_FOR = timedelta(hours=1)


def _print(kind, value):
    return hashlib.sha256(f"{kind}:{value}".encode()).hexdigest()


def chat_target(db, chat_id, lock=False):
    """The person allowed to talk to the bot from this private chat, or None."""
    query = select(NotificationTarget).where(
        NotificationTarget.fingerprint == _print("telegram", chat_id),
        NotificationTarget.enabled.is_(True),
    )
    target = db.scalar(query.with_for_update() if lock else query)
    if not target or not target.owner_id:
        return None
    owner = db.get(Operator, target.owner_id)
    if not owner or not owner.active:
        return None
    target.allowed = owner_scope(db, owner)
    target.owner_role = owner.role
    target.owner_name = owner.username  # Read by the bot: a Użytkownik sees their places.
    return target


def invite(
    db, settings, user, label, location_ids, minimum_severity, hide_customer, system, actor=None
):
    """user: whose phone this will be; actor: who made the link (the same person if None)."""
    now = utc_now()
    for old in db.scalars(
        select(NotificationTarget).where(
            NotificationTarget.owner_id == user.id,
            NotificationTarget.channel == "telegram",
            NotificationTarget.enabled.is_(False),
        )
    ):
        until = invited_until(settings, old)
        if until and until <= now:
            db.delete(old)
    code = secrets.token_urlsafe(24)
    target = NotificationTarget(
        owner_id=user.id,
        label=label,
        channel="telegram",
        enabled=False,
        fingerprint=_print("telegram-invite", code),
        config_encrypted=encrypt(
            settings,
            {
                "invited_until": (now + VALID_FOR).isoformat(),
                "hide_customer": hide_customer,
                "system": system,
            },
        ),
        location_ids=[str(x) for x in location_ids],
        minimum_severity=minimum_severity,
    )
    db.add(target)
    db.flush()
    audit(db, (actor or user).username, "telegram.invite", target.id, {"for": user.username})
    return target, code, now + VALID_FOR


def accept(db, settings, code, chat_id):
    """Bind the chat to the invitation. Returns the recipient or None for a useless code."""
    target = db.scalar(
        select(NotificationTarget)
        .where(NotificationTarget.fingerprint == _print("telegram-invite", code))
        .with_for_update()
    )
    if not target:
        return None
    config = decrypt(settings, target.config_encrypted)
    owner = db.get(Operator, target.owner_id)
    if datetime.fromisoformat(config["invited_until"]) <= utc_now() or not owner.active:
        return None
    chat = _print("telegram", chat_id)
    known = db.scalar(
        select(NotificationTarget).where(NotificationTarget.fingerprint == chat).with_for_update()
    )
    if known and known.owner_id != target.owner_id:
        before = db.get(Operator, known.owner_id) if known.owner_id else None
        if known.enabled and (before is None or before.active):
            return None
        known.owner_id = target.owner_id  # Nobody uses the old entry any more.
    if known:
        # The same phone again: keep its history, take the new name and scope.
        known.label, known.location_ids = target.label, target.location_ids
        known.minimum_severity = target.minimum_severity
        db.delete(target)
        db.flush()
        target = known
    target.fingerprint, target.enabled, target.created_at = chat, True, utc_now()
    target.config_encrypted = encrypt(
        settings,
        {
            "chat_id": str(chat_id),
            "hide_customer": config.get("hide_customer", False),
            "system": config.get("system", False),
        },
    )
    db.flush()
    replay_open(db, target)
    audit(db, owner.username, "telegram.connect", target.id)
    return target
