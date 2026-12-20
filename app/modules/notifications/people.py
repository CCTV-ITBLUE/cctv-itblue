"""Moje powiadomienia: every person sets their own; an administrator may set anyone's."""

import uuid
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.kernel.database import get_db
from app.kernel.events import publish
from app.kernel.models import Location, Operator, utc_now
from app.kernel.schemas import ApiModel
from app.kernel.security import require_member, require_operator
from app.kernel.services import audit
from app.modules.alarms.models import Incident
from app.modules.notifications.api import TargetInput, context, create_target, public_target
from app.modules.notifications.channels import effective, invited_until
from app.modules.notifications.models import (
    NotificationDelivery,
    NotificationEvent,
    NotificationPreference,
    NotificationTarget,
)
from app.modules.notifications.preferences import (
    DELAY_CHOICES,
    REMINDER_CHOICES,
    admins_hear_sites,
    pause_person,
    preferences,
    verdict,
)
from app.modules.notifications.service import owner_scope
from app.modules.notifications.watch import broken

router = APIRouter(prefix="/api/v1/notifications", tags=["notifications"])

FIELDS = (
    "telegram_on",
    "push_on",
    "email_mode",
    "site_alarms",
    "camera_alarms",
    "recorder_alarms",
    "recoveries",
    "system",
    "reminder_every_s",
    "delay_s",
    "quiet_on",
    "quiet_from",
    "quiet_until",
    "location_ids",
)


class PreferenceInput(ApiModel):
    telegram_on: bool = True
    push_on: bool = True
    email_mode: str = Field(default="live", pattern="^(live|daily|off)$")
    site_alarms: bool = True
    camera_alarms: bool = True
    recorder_alarms: bool = True
    recoveries: bool = True
    system: bool = True
    reminder_every_s: int | None = None
    delay_s: int = 0
    quiet_on: bool = False
    quiet_from: int = Field(default=1320, ge=0, le=1439)
    quiet_until: int = Field(default=420, ge=0, le=1439)
    location_ids: list[uuid.UUID] | None = Field(default=None, max_length=500)


class PauseInput(ApiModel):
    # Minutes; None: until the morning; 0: resume now.
    minutes: int | None = Field(default=None, ge=0, le=1440)


class PushInput(ApiModel):
    subscription: dict


def person_of(db, id):
    person = db.get(Operator, id)
    if not person or not person.active:
        raise HTTPException(404, "Nie znaleziono osoby")
    return person


def places(db, person):
    """Locations this person may hear about (id, name)."""
    allowed = owner_scope(db, person)
    query = select(Location).where(Location.archived_at.is_(None)).order_by(Location.name)
    return [
        {"id": str(x.id), "name": x.name}
        for x in db.scalars(query)
        if allowed is None or str(x.id) in allowed
    ]


def settings_of(prefs):
    data = {name: getattr(prefs, name) for name in FIELDS}
    data["paused_until"] = prefs.paused_until
    return data


def estimate(db, person, prefs, now=None):
    """Messages this person got in the last 24 hours, and how many these settings would give."""
    now = now or utc_now()
    rows = db.execute(
        select(NotificationDelivery, NotificationEvent, NotificationTarget)
        .join(NotificationEvent, NotificationDelivery.event_id == NotificationEvent.id)
        .join(NotificationTarget, NotificationDelivery.target_id == NotificationTarget.id)
        .where(
            NotificationTarget.owner_id == person.id,
            NotificationDelivery.status == "sent",
            NotificationDelivery.accepted_at >= now - timedelta(days=1),
        )
        .order_by(NotificationDelivery.accepted_at)
    ).all()
    kept, told = 0, {}
    for delivery, event, target in rows:
        key = (target.id, event.payload.get("incident_id"))
        incident = (
            db.get(Incident, uuid.UUID(event.payload["incident_id"]))
            if event.payload.get("incident_id")
            else None
        )
        decision, until = verdict(
            prefs,
            person.role,
            target.channel,
            event,
            event.kind,
            incident,
            delivery.accepted_at,
            told.get(key),
            heard=event.kind == "recovered",
        )
        if decision == "wait":  # still news when the wait ends?
            decision = (
                "send"
                if incident is None or not incident.closed_at or incident.closed_at > until
                else "cancel"
            )
        if decision == "send":
            kept += 1
            if event.kind in {"opened", "reminder"}:
                told[key] = delivery.accepted_at
    if prefs.email_mode == "daily" and any(t.channel == "email" for _, _, t in rows):
        kept += 1
    return {"before": len(rows), "after": kept}


def view(db, request, person):
    prefs = preferences(db, person.id)
    cfg = effective(context(request), db)
    now = utc_now()
    targets = []
    for target in db.scalars(
        select(NotificationTarget)
        .where(NotificationTarget.owner_id == person.id)
        .order_by(NotificationTarget.created_at)
    ):
        until = invited_until(request.app.state.settings, target)
        if until and until <= now:
            continue
        targets.append(public_target(target, until))
    return {
        "person": {
            "id": str(person.id),
            "name": person.display_name or person.username,
            "role": person.role,
            "panel_access": person.panel_access,
        },
        "settings": settings_of(prefs),
        "saved": db.get(NotificationPreference, person.id) is not None,
        "targets": targets,
        "locations": places(db, person),
        "estimate": estimate(db, person, prefs, now),
        "push": {"ready": cfg.ready("webpush"), "vapid_public_key": cfg.vapid_public_key},
        "telegram_bot": "telegram_bot" in request.app.state.modules.by_id,
    }


def checked(db, person, body):
    if body.reminder_every_s not in REMINDER_CHOICES:
        raise HTTPException(422, "Nieprawidłowy odstęp przypomnień")
    if body.delay_s not in DELAY_CHOICES:
        raise HTTPException(422, "Nieprawidłowy próg")
    if body.location_ids is not None:
        known = {x["id"] for x in places(db, person)}
        if not {str(x) for x in body.location_ids} <= known:
            raise HTTPException(422, "Ta osoba nie ma dostępu do części wybranych lokalizacji")
    prefs = db.get(NotificationPreference, person.id) or NotificationPreference(
        operator_id=person.id, paused_until=None, timezone_name="Europe/Warsaw"
    )
    draft = NotificationPreference(
        operator_id=person.id,
        timezone_name=prefs.timezone_name or "Europe/Warsaw",
        paused_until=prefs.paused_until,
        **{name: getattr(body, name) for name in FIELDS if name != "location_ids"},
        location_ids=None
        if body.location_ids is None
        else sorted(str(x) for x in body.location_ids),
    )
    if body.quiet_on and body.quiet_from == body.quiet_until:
        raise HTTPException(422, "Godziny ciszy muszą mieć różny początek i koniec")
    if person.role == "admin":
        draft.site_alarms = True  # An administrator always hears about probes and sites.
        draft.location_ids = None  # and about every location
    else:
        draft.system = False  # Backups and sign-ins are for administrators only.
    return prefs, draft


def stored(db):
    try:
        db.commit()
    except IntegrityError:  # Saved at the same moment elsewhere (e.g. /cisza in Telegram).
        db.rollback()
        raise HTTPException(
            409, "Ustawienia zmieniły się w tej chwili. Spróbuj ponownie."
        ) from None


def save(db, request, person, body, actor):
    prefs, draft = checked(db, person, body)
    if person.role == "admin" and admins_hear_sites(db) and not admins_hear_sites(db, draft):
        raise HTTPException(
            409,
            "Żaden administrator nie dostawałby wtedy awarii sond. "
            "Zostaw włączony co najmniej jeden kanał.",
        )
    for name in FIELDS:
        setattr(prefs, name, getattr(draft, name))
    prefs.updated_at = utc_now()
    db.add(prefs)
    audit(db, actor.username, "notification.preferences", person.id)
    stored(db)
    return view(db, request, person)


def pause(db, request, person, body, actor):
    pause_person(db, person.id, body.minutes, utc_now())
    audit(db, actor.username, "notification.pause", person.id)
    stored(db)
    return view(db, request, person)


@router.get("/me/broken")
def broken_mine(user=Depends(require_member), db=Depends(get_db)):
    """The person's channels that stopped delivering (for an administrator also those of no
    account), and whether an administrator has no working channel at all."""
    return broken(db, user)


@router.get("/me")
def my_settings(request: Request, user=Depends(require_member), db=Depends(get_db)):
    return view(db, request, user)


@router.put("/me")
def save_mine(
    body: PreferenceInput, request: Request, user=Depends(require_member), db=Depends(get_db)
):
    return save(db, request, user, body, user)


@router.post("/me/pause")
def pause_mine(
    body: PauseInput, request: Request, user=Depends(require_member), db=Depends(get_db)
):
    return pause(db, request, user, body, user)


@router.post("/me/estimate")
def estimate_mine(body: PreferenceInput, user=Depends(require_member), db=Depends(get_db)):
    _, draft = checked(db, user, body)
    result = estimate(db, user, draft)
    db.rollback()
    return result


@router.post("/me/push", status_code=201)
def push_here(body: PushInput, request: Request, user=Depends(require_member), db=Depends(get_db)):
    """This phone or browser receives the person's alarms (from their own locations)."""
    label = "Push — " + utc_now().strftime("%d.%m.%Y")
    return create_target(
        TargetInput(label=label, channel="webpush", subscription=body.subscription),
        request,
        user=user,
        db=db,
    )


def own_target(db, id, user):
    target = db.get(NotificationTarget, id)
    if not target or target.owner_id != user.id or not target.enabled:
        raise HTTPException(404, "Nie znaleziono odbiorcy")
    return target


@router.delete("/me/targets/{id}")
def remove_mine(id: uuid.UUID, request: Request, user=Depends(require_member), db=Depends(get_db)):
    """A person stops their own phone, chat or address. Adding it again needs a new link."""
    target = own_target(db, id, user)
    guarded = user.role == "admin" and admins_hear_sites(db)
    target.enabled = False
    db.flush()
    if guarded and not admins_hear_sites(db):
        db.rollback()
        raise HTTPException(
            409, "To ostatni kanał, którym administrator dostaje awarie sond. Najpierw dodaj inny."
        )
    audit(db, user.username, "notification.disable", target.id)
    db.commit()
    return view(db, request, user)


@router.post("/me/targets/{id}/test", status_code=201)
def test_mine(id: uuid.UUID, user=Depends(require_member), db=Depends(get_db)):
    own_target(db, id, user)
    publish(db, "notification.test.v1", str(id), {"target_id": str(id), "actor": user.username})
    audit(db, user.username, "notification.test", id)
    db.commit()
    return {"status": "queued"}


@router.get("/people/{id}")
def their_settings(
    id: uuid.UUID, request: Request, user=Depends(require_operator), db=Depends(get_db)
):
    return view(db, request, person_of(db, id))


@router.put("/people/{id}")
def save_theirs(
    id: uuid.UUID,
    body: PreferenceInput,
    request: Request,
    user=Depends(require_operator),
    db=Depends(get_db),
):
    return save(db, request, person_of(db, id), body, user)


@router.post("/people/{id}/pause")
def pause_theirs(
    id: uuid.UUID,
    body: PauseInput,
    request: Request,
    user=Depends(require_operator),
    db=Depends(get_db),
):
    return pause(db, request, person_of(db, id), body, user)


@router.post("/people/{id}/estimate")
def estimate_theirs(
    id: uuid.UUID, body: PreferenceInput, user=Depends(require_operator), db=Depends(get_db)
):
    person = person_of(db, id)
    _, draft = checked(db, person, body)
    result = estimate(db, person, draft)
    db.rollback()
    return result
