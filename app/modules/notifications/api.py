import base64
import hashlib
import re
import uuid
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import Field, SecretStr
from sqlalchemy import select

from app.kernel.contracts import Context
from app.kernel.database import get_db
from app.kernel.events import publish
from app.kernel.models import Location, Operator, utc_now
from app.kernel.schemas import ApiModel
from app.kernel.security import require_operator
from app.kernel.services import audit
from app.modules.alarms.models import Incident
from app.modules.notifications.channels import (
    bot_id,
    disconnect,
    effective,
    invited_until,
    save,
    smtp_problem,
    stored,
)
from app.modules.notifications.crypto import encrypt
from app.modules.notifications.models import (
    NotificationAttempt,
    NotificationChannel,
    NotificationDelivery,
    NotificationTarget,
)
from app.modules.notifications.preferences import admins_hear_sites
from app.modules.notifications.service import owner_scope, replay_open
from app.modules.notifications.transports import validate_push_endpoint
from app.modules.notifications.watch import incident_deliveries

router = APIRouter(prefix="/api/v1/notifications", tags=["notifications"])


def context(request):
    return Context(
        request.app.state.settings,
        request.app.state.sessions,
        request.app.state.modules,
        "notifications",
    )


def owned(db, id, user):
    """Every route here is for administrators, who look after everyone's recipients."""
    target = db.get(NotificationTarget, id)
    if not target:
        raise HTTPException(404, "Nie znaleziono odbiorcy")
    return target


def person(db, owner_id, user):
    """Whose recipient this is: the administrator themself, or the person they chose."""
    if owner_id is None:
        return user
    owner = db.get(Operator, owner_id)
    if not owner or not owner.active:
        raise HTTPException(422, "Nieznany lub wyłączony użytkownik")
    return owner


def within(db, owner, location_ids):
    """A Użytkownik's recipient may list only locations given to them."""
    allowed = owner_scope(db, owner)
    if allowed is not None and not {str(x) for x in location_ids} <= allowed:
        raise HTTPException(422, "Ta osoba nie ma dostępu do części wybranych lokalizacji")


def public_target(target, until=None):
    return {
        "id": target.id,
        "label": target.label,
        "channel": target.channel,
        "enabled": target.enabled,
        "location_ids": target.location_ids,
        "minimum_severity": target.minimum_severity,
        "global": target.owner_id is None,
        "owner_id": target.owner_id,
        "invited_until": until,
    }


@router.get("/config")
def configuration(request: Request, user=Depends(require_operator), db=Depends(get_db)):
    ctx = context(request)
    cfg = effective(ctx, db)
    bot = stored(ctx.settings, db, "telegram")
    return {
        "channels": {x: cfg.ready(x) for x in ("email", "telegram", "webpush")},
        "vapid_public_key": cfg.vapid_public_key,
        "public_base_url": ctx.settings.public_base_url,
        "telegram_bot": "telegram_bot" in ctx.modules.by_id,
        "telegram_username": bot.get("username"),
        "set_in_panel": list(db.scalars(select(NotificationChannel.channel))),
        # Everything except the password, which is never sent back.
        "email": {
            "host": cfg.smtp_host,
            "port": cfg.smtp_port,
            "user": cfg.smtp_user,
            "sender": cfg.smtp_from,
            "password_set": bool(cfg.smtp_password),
        },
    }


class EmailInput(ApiModel):
    host: str = Field(pattern=r"^[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$")
    port: Literal[587, 465]
    user: str = Field(min_length=1, max_length=200)
    password: SecretStr | None = Field(default=None, max_length=500)
    sender: str = Field(max_length=250, pattern=r"^[^\s<>@,;]+@[^\s<>@,;]+\.[^\s<>@,;]+$")


@router.put("/channels/email")
def set_email(
    body: EmailInput, request: Request, user=Depends(require_operator), db=Depends(get_db)
):
    settings, cfg = request.app.state.settings, effective(context(request), db)
    password = body.password.get_secret_value() if body.password else ""
    if not password:
        # A saved password may only go where it already went, never to a newly typed server.
        if (body.host, body.user) != (cfg.smtp_host, cfg.smtp_user) or not cfg.smtp_password:
            raise HTTPException(422, "Podaj hasło do skrzynki")
        password = cfg.smtp_password.get_secret_value()
    username = user.username
    db.rollback()  # No database connection is held while waiting for the mail server.
    problem = smtp_problem(body.host, body.port, body.user, password)
    if problem:
        raise HTTPException(422, problem)
    save(
        settings,
        db,
        "email",
        {
            "smtp_host": body.host,
            "smtp_port": body.port,
            "smtp_user": body.user,
            "smtp_password": password,
            "smtp_from": body.sender,
        },
    )
    audit(db, username, "notification.channel", details={"channel": "email"})
    db.commit()
    return {"status": "saved"}


@router.delete("/channels/{channel}")
def remove_channel(
    channel: Literal["email", "telegram"],
    request: Request,
    user=Depends(require_operator),
    db=Depends(get_db),
):
    row = db.get(NotificationChannel, channel)
    if not row:
        raise HTTPException(409, "Ten kanał nie jest ustawiony w panelu")
    before = effective(context(request), db)
    db.delete(row)
    db.flush()
    after = effective(context(request), db)
    # The server file may still have its own settings, also of a different bot.
    if not after.ready(channel) or (channel == "telegram" and bot_id(before) != bot_id(after)):
        disconnect(request.app.state.settings, db, channel)
    audit(db, user.username, "notification.channel_removed", details={"channel": channel})
    db.commit()
    return {"status": "removed"}


@router.get("/targets")
def targets(
    request: Request,
    owner_id: uuid.UUID | None = None,
    user=Depends(require_operator),
    db=Depends(get_db),
):
    mine = (
        (NotificationTarget.owner_id == user.id) | NotificationTarget.owner_id.is_(None)
        if owner_id is None
        else NotificationTarget.owner_id == owner_id
    )
    rows = db.scalars(
        select(NotificationTarget).where(mine).order_by(NotificationTarget.created_at)
    )
    now = utc_now()
    waiting = [(x, invited_until(request.app.state.settings, x)) for x in rows]
    return [public_target(x, until) for x, until in waiting if not until or until > now]


class TargetInput(ApiModel):
    label: str = Field(min_length=1, max_length=150)
    channel: str
    address: str | None = Field(default=None, max_length=250)
    subscription: dict | None = None
    location_ids: list[uuid.UUID] = Field(default_factory=list, max_length=200)
    minimum_severity: str = "warning"
    owner_id: uuid.UUID | None = None  # Another person's recipient, set up by an administrator.


@router.post("/targets", status_code=201)
def create_target(
    body: TargetInput, request: Request, user=Depends(require_operator), db=Depends(get_db)
):
    if body.minimum_severity not in {"warning", "critical"}:
        raise HTTPException(422, "Nieprawidłowa ważność")
    if any(not db.get(Location, id) for id in body.location_ids):
        raise HTTPException(422, "Nieznana lokalizacja")
    owner = person(db, body.owner_id, user)
    within(db, owner, body.location_ids)
    if body.channel == "email":
        if not body.address or not re.fullmatch(
            r"[^\s<>@,;]+@[^\s<>@,;]+\.[^\s<>@,;]+", body.address
        ):
            raise HTTPException(422, "Podaj jeden poprawny adres e-mail")
        secret = {"address": body.address.lower()}
        identity = body.address.lower()
    elif body.channel == "telegram":
        if not body.address or not re.fullmatch(r"-?[0-9]{1,20}", body.address):
            raise HTTPException(422, "Podaj liczbowy chat_id rozmowy z botem")
        secret, identity = {"chat_id": body.address}, body.address
    elif body.channel == "webpush":
        try:
            raw = body.subscription or {}
            validate_push_endpoint(raw["endpoint"], context(request).config())
            for key, length in (("p256dh", 65), ("auth", 16)):
                value = raw["keys"][key]
                if (
                    not re.fullmatch(r"[A-Za-z0-9_-]+={0,2}", value)
                    or len(base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))) != length
                ):
                    raise ValueError()
            secret = {
                "endpoint": raw["endpoint"],
                "keys": {k: raw["keys"][k] for k in ("p256dh", "auth")},
            }
            identity = raw["endpoint"]
        except (KeyError, ValueError, TypeError):
            raise HTTPException(422, "Nieprawidłowa subskrypcja push") from None
    else:
        raise HTTPException(422, "Nieobsługiwany kanał")
    fingerprint = hashlib.sha256((body.channel + ":" + identity).encode()).hexdigest()
    target = db.scalar(
        select(NotificationTarget).where(NotificationTarget.fingerprint == fingerprint)
    )
    if target and target.owner_id != owner.id:
        raise HTTPException(409, "Ten odbiorca jest już przypisany")
    if not target:
        target = NotificationTarget(
            owner_id=owner.id, channel=body.channel, fingerprint=fingerprint
        )
        db.add(target)
    target.label, target.enabled = body.label, True
    target.config_encrypted = encrypt(request.app.state.settings, secret)
    target.location_ids = [str(x) for x in body.location_ids]
    target.minimum_severity = body.minimum_severity
    db.flush()
    replay_open(db, target)
    audit(db, user.username, "notification.target", target.id, {"channel": body.channel})
    db.commit()
    return public_target(target)


@router.delete("/targets/{id}")
def disable_target(
    id: uuid.UUID, request: Request, user=Depends(require_operator), db=Depends(get_db)
):
    target = owned(db, id, user)
    guarded = admins_hear_sites(db)
    if invited_until(request.app.state.settings, target):
        db.delete(target)  # A withdrawn invitation: its link stops working at once.
    target.enabled = False
    db.flush()
    if guarded and not admins_hear_sites(db):
        db.rollback()
        raise HTTPException(
            409, "To ostatni kanał, którym administrator dostaje awarie sond. Najpierw dodaj inny."
        )
    audit(db, user.username, "notification.disable", id)
    db.commit()
    return {"id": id}


@router.post("/targets/{id}/test", status_code=201)
def test_target(id: uuid.UUID, user=Depends(require_operator), db=Depends(get_db)):
    target = owned(db, id, user)
    if not target.enabled:
        raise HTTPException(409, "Odbiorca jest wyłączony")
    publish(db, "notification.test.v1", str(id), {"target_id": str(id), "actor": user.username})
    audit(db, user.username, "notification.test", id)
    db.commit()
    return {"status": "queued"}


@router.get("/incidents/{id}/deliveries")
def deliveries_of_incident(id: uuid.UUID, user=Depends(require_operator), db=Depends(get_db)):
    """Administrator: who was told about this incident, how, and when (also a drill's result)."""
    incident = db.get(Incident, id)
    if not incident:
        raise HTTPException(404, "Nie znaleziono incydentu")
    return {
        "incident_id": incident.id,
        "drill": incident.cause.value == "drill",
        "opened_at": incident.opened_at,
        "acknowledged_at": incident.acknowledged_at,
        "acknowledged_by": incident.acknowledged_by,
        "closed_at": incident.closed_at,
        "closed_kind": incident.closed_kind,
        "deliveries": incident_deliveries(db, incident),
    }


@router.get("/deliveries")
def deliveries(user=Depends(require_operator), db=Depends(get_db)):
    query = (
        select(NotificationDelivery)
        .join(NotificationTarget)
        .where((NotificationTarget.owner_id == user.id) | NotificationTarget.owner_id.is_(None))
    )
    return [
        {
            "id": x.id,
            "target_id": x.target_id,
            "status": x.status,
            "attempts": x.attempts,
            "accepted_at": x.accepted_at,
            "error_code": x.error_code,
            "created_at": x.created_at,
            "next_attempt_at": x.next_attempt_at,
        }
        for x in db.scalars(query.order_by(NotificationDelivery.created_at.desc()).limit(100))
    ]


@router.get("/deliveries/{id}/attempts")
def attempts(id: uuid.UUID, user=Depends(require_operator), db=Depends(get_db)):
    item = db.get(NotificationDelivery, id)
    if not item:
        raise HTTPException(404)
    owned(db, item.target_id, user)
    return [
        {
            "number": x.number,
            "started_at": x.started_at,
            "finished_at": x.finished_at,
            "status": x.status,
            "error_code": x.error_code,
        }
        for x in db.scalars(
            select(NotificationAttempt)
            .where(NotificationAttempt.delivery_id == id)
            .order_by(NotificationAttempt.id.desc())
            .limit(100)
        )
    ]


@router.post("/deliveries/{id}/retry")
def retry(id: uuid.UUID, user=Depends(require_operator), db=Depends(get_db)):
    item = db.get(NotificationDelivery, id)
    if not item:
        raise HTTPException(404)
    target = owned(db, item.target_id, user)
    if not target.enabled or item.status not in {"dead", "retry"}:
        raise HTTPException(409, "Ta wiadomość nie może być ponowiona")
    item.status, item.next_attempt_at = "pending", utc_now()
    audit(db, user.username, "notification.retry", id)
    db.commit()
    return {"id": id}


@router.post("/deliveries/{id}/cancel")
def cancel_delivery(id: uuid.UUID, user=Depends(require_operator), db=Depends(get_db)):
    item = db.get(NotificationDelivery, id)
    if not item:
        raise HTTPException(404)
    owned(db, item.target_id, user)
    if item.status not in {"pending", "retry", "dead"}:
        raise HTTPException(409, "Nie można anulować tej wysyłki")
    item.status = "cancelled"
    audit(db, user.username, "notification.cancel", id)
    db.commit()
    return {"id": id}
