"""Opaque server sessions, CSRF, scrypt password hashes."""

import base64
import hashlib
import hmac
import secrets
import threading
from datetime import timedelta

from cryptography.fernet import Fernet
from fastapi import Depends, HTTPException, Request
from sqlalchemy import select

from app.kernel.database import get_db
from app.kernel.models import AuditEvent, Operator, OperatorLocation, OperatorSession, utc_now


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def hash_password(password):
    if len(password) < 12:
        raise ValueError("Hasło musi mieć co najmniej 12 znaków")
    salt = secrets.token_bytes(16)
    key = hashlib.scrypt(password.encode(), salt=salt, n=16384, r=8, p=1, dklen=32)
    return "scrypt$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(key).decode()


def verify_password(password, encoded):
    try:
        _, salt, expected = encoded.split("$")
        key = hashlib.scrypt(
            password.encode(), salt=base64.b64decode(salt), n=16384, r=8, p=1, dklen=32
        )
        return hmac.compare_digest(key, base64.b64decode(expected))
    except (ValueError, TypeError):
        return False


def cipher(request):
    return Fernet(request.app.state.settings.fernet_key.get_secret_value().encode())


def session_user(request: Request, db):
    """The signed-in person, whatever the role, even one who must still change the password."""
    token = request.cookies.get("cctv_session", "")
    session = db.get(OperatorSession, digest(token)) if token else None
    if session is None or session.expires_at <= utc_now():
        raise HTTPException(401, "Zaloguj się ponownie")
    user = db.get(Operator, session.operator_id)
    if not user or not user.active or not user.panel_access:
        raise HTTPException(401, "Nieaktywne konto")
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        if not hmac.compare_digest(request.headers.get("x-csrf-token", ""), session.csrf_token):
            raise HTTPException(403, "Nieprawidłowy token CSRF")
    request.state.operator_session = session
    return user


def require_session(request: Request, db=Depends(get_db)):
    """Only for signing out, reading oneself and changing one's own password."""
    return session_user(request, db)


def require_member(request: Request, db=Depends(get_db)):
    """Any role. Every route using it must limit what it shows to visible_locations()."""
    user = session_user(request, db)
    if user.must_change_password:
        raise HTTPException(403, "Najpierw zmień hasło tymczasowe")
    return user


_denials = {}
_denials_lock = threading.Lock()
DENIAL_QUIET = timedelta(minutes=10)


def denial_worth_noting(user_id, path):
    """One Dziennik line per person and address every 10 minutes: refusals cannot flood it."""
    now = utc_now()
    with _denials_lock:
        for key in [k for k, t in _denials.items() if now - t > DENIAL_QUIET]:
            del _denials[key]
        key = (user_id, path[:200])
        if key in _denials:
            return False
        _denials[key] = now
        return True


def require_operator(request: Request, db=Depends(get_db)):
    """Administrator only. The default for every route: a Użytkownik gets in only where a route
    asks for require_member, so a route nobody thought about stays closed."""
    user = require_member(request, db)
    if user.role != "admin":
        # The route's pattern, not the address: changing an id in the address is the same refusal.
        route = getattr(request.scope.get("route"), "path", "")
        if not denial_worth_noting(user.id, request.method + " " + route):
            raise HTTPException(403, "Tylko administrator")
        db.rollback()
        db.add(
            AuditEvent(
                actor=user.username,
                action="access.denied",
                details={"method": request.method, "path": request.url.path[:200]},
            )
        )
        db.commit()
        raise HTTPException(403, "Tylko administrator")
    return user


def visible_locations(db, user):
    """None: every location (administrator). Otherwise the set of location ids."""
    if user.role == "admin":
        return None
    return set(
        db.scalars(
            select(OperatorLocation.location_id).where(OperatorLocation.operator_id == user.id)
        )
    )


def can_see(db, user, location_id):
    seen = visible_locations(db, user)
    return seen is None or location_id in seen


def check_location(db, user, location_id):
    """404 rather than 403: a Użytkownik does not learn that another location exists."""
    if not can_see(db, user, location_id):
        raise HTTPException(404, "Nie znaleziono")


def require_probe_gateway(request: Request):
    settings = request.app.state.settings
    secret = settings.probe_v2_gateway_secret
    if not secret:
        raise HTTPException(404)
    if request.client is None or request.client.host not in ("127.0.0.1", "::1"):
        raise HTTPException(401, "Wymagana brama TLS dla sond")
    received = request.headers.getlist("x-itblue-probe-gateway")
    if len(received) != 1 or not hmac.compare_digest(
        received[0].encode("latin-1"), secret.get_secret_value().encode("ascii")
    ):
        raise HTTPException(401, "Wymagana brama TLS dla sond")
    return settings
