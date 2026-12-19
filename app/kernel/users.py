"""People: two roles (Administrator, Użytkownik) and the locations a Użytkownik may see.

Administrators only. A temporary password is shown once and must be changed at first login.
"""

import re
import secrets
import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field
from sqlalchemy import delete, func, select

from app.kernel.database import get_db
from app.kernel.models import Location, Operator, OperatorLocation, OperatorSession
from app.kernel.schemas import ApiModel
from app.kernel.security import hash_password, require_operator
from app.kernel.services import audit

router = APIRouter(prefix="/api/v1/users", tags=["users"])

ROLES = ("admin", "user")
USERNAME = r"[a-z0-9][a-z0-9._-]{2,49}"


class PersonInput(ApiModel):
    display_name: str = Field(min_length=1, max_length=150)
    role: str = Field(pattern="^(admin|user)$")
    location_ids: list[uuid.UUID] = Field(default_factory=list, max_length=500)
    panel_access: bool = True


class NewPerson(PersonInput):
    username: str = Field(min_length=3, max_length=50)


class PersonChange(PersonInput):
    active: bool


def view(db, person):
    return {
        "id": person.id,
        "username": person.username,
        "display_name": person.display_name,
        "role": person.role,
        "active": person.active,
        "panel_access": person.panel_access,
        "must_change_password": person.must_change_password,
        "last_login_at": person.last_login_at,
        "location_ids": sorted(
            str(x)
            for x in db.scalars(
                select(OperatorLocation.location_id).where(
                    OperatorLocation.operator_id == person.id
                )
            )
        ),
    }


def temporary_password():
    return secrets.token_urlsafe(12)  # 16 characters


def unknowable_password():
    """For someone who only receives notifications: nobody knows it, so nobody signs in."""
    return hash_password(secrets.token_urlsafe(32))


def set_locations(db, person, body, active=True):
    ids = set(body.location_ids) if body.role == "user" else set()
    if body.role == "user" and not ids and active:
        raise HTTPException(422, "Użytkownik musi mieć co najmniej jedną lokalizację")
    had = set(
        db.scalars(
            select(OperatorLocation.location_id).where(OperatorLocation.operator_id == person.id)
        )
    )
    found = set(
        db.scalars(select(Location.id).where(Location.id.in_(ids), Location.archived_at.is_(None)))
    )
    if ids - found - had:
        raise HTTPException(422, "Nieznana lokalizacja")
    # A location archived after it was given stays listed (it comes back if restored), but an
    # active account needs at least one working location. Switching off always succeeds.
    if body.role == "user" and active and not ids & found:
        raise HTTPException(422, "Użytkownik musi mieć co najmniej jedną aktywną lokalizację")
    db.execute(delete(OperatorLocation).where(OperatorLocation.operator_id == person.id))
    for id in ids:
        db.add(OperatorLocation(operator_id=person.id, location_id=id))


def sign_out(db, person):
    db.execute(delete(OperatorSession).where(OperatorSession.operator_id == person.id))


def admins_left(db, without):
    """Administrators who could still sign in if this person lost that."""
    return db.scalar(
        select(func.count())
        .select_from(Operator)
        .where(
            Operator.role == "admin",
            Operator.active.is_(True),
            Operator.panel_access.is_(True),
            Operator.id != without.id,
        )
    )


@router.get("")
def people(user=Depends(require_operator), db=Depends(get_db)):
    rows = db.scalars(
        select(Operator).order_by(Operator.active.desc(), Operator.role, Operator.username)
    )
    return [view(db, x) for x in rows]


@router.post("", status_code=201)
def add_person(body: NewPerson, user=Depends(require_operator), db=Depends(get_db)):
    username = body.username.strip().lower()
    if not re.fullmatch(USERNAME, username):
        raise HTTPException(422, "Login: 3–50 znaków, małe litery, cyfry, kropka, myślnik")
    if db.scalar(select(Operator.id).where(func.lower(Operator.username) == username)):
        raise HTTPException(409, "Ten login jest już zajęty")
    password = temporary_password() if body.panel_access else None
    person = Operator(
        username=username,
        display_name=body.display_name.strip(),
        role=body.role,
        panel_access=body.panel_access,
        must_change_password=body.panel_access,
        password_hash=hash_password(password) if password else unknowable_password(),
    )
    db.add(person)
    db.flush()
    set_locations(db, person, body)
    audit(db, user.username, "user.create", person.id, {"role": body.role})
    db.commit()
    # The only time the password leaves the server; it is not stored in clear anywhere.
    return {**view(db, person), "temporary_password": password}


@router.put("/{id}")
def change_person(
    id: uuid.UUID, body: PersonChange, user=Depends(require_operator), db=Depends(get_db)
):
    # Administrators and this person, always locked in one order: two changes at once can
    # neither remove the last administrator nor wait for each other.
    db.scalars(
        select(Operator.id)
        .where((Operator.role == "admin") | (Operator.id == id))
        .order_by(Operator.id)
        .with_for_update()
    ).all()
    person = db.get(Operator, id, populate_existing=True)  # as locked, not as read before
    if not person:
        raise HTTPException(404, "Nie znaleziono osoby")
    keeps_admin = body.role == "admin" and body.active and body.panel_access
    was_admin = person.role == "admin" and person.active and person.panel_access
    if was_admin and not keeps_admin:
        if not admins_left(db, person):
            raise HTTPException(409, "To ostatni administrator. Najpierw dodaj innego.")
    lost = (
        person.role != body.role
        or person.active != body.active
        or person.panel_access != body.panel_access
    )
    gave_panel = body.panel_access and not person.panel_access
    person.display_name = body.display_name.strip()
    person.role, person.active, person.panel_access = body.role, body.active, body.panel_access
    set_locations(db, person, body, active=body.active)
    if lost:
        sign_out(db, person)  # New rights from the next sign-in; nothing old stays open.
    password = None
    if gave_panel:
        password = temporary_password()
        person.password_hash = hash_password(password)
        person.must_change_password = True
    audit(
        db,
        user.username,
        "user.update",
        person.id,
        {"role": body.role, "active": body.active, "panel": body.panel_access},
    )
    db.commit()
    return {**view(db, person), "temporary_password": password}


@router.post("/{id}/password")
def new_password(id: uuid.UUID, user=Depends(require_operator), db=Depends(get_db)):
    person = db.get(Operator, id)
    if not person or not person.active or not person.panel_access:
        raise HTTPException(409, "Ta osoba nie loguje się do panelu")
    if person.id == user.id:
        raise HTTPException(409, "Własne hasło zmień w swoim profilu")
    password = temporary_password()
    person.password_hash = hash_password(password)
    person.must_change_password = True
    person.failed_logins, person.locked_until = 0, None
    sign_out(db, person)
    audit(db, user.username, "user.password_reset", person.id)
    db.commit()
    return {**view(db, person), "temporary_password": password}
