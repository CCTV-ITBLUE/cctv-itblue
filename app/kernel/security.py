"""Opaque server sessions, CSRF, scrypt password hashes."""

import base64
import hashlib
import hmac
import secrets

from cryptography.fernet import Fernet
from fastapi import Depends, HTTPException, Request

from app.kernel.database import get_db
from app.kernel.models import Operator, OperatorSession, utc_now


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


def require_operator(request: Request, db=Depends(get_db)):
    token = request.cookies.get("cctv_session", "")
    session = db.get(OperatorSession, digest(token)) if token else None
    if session is None or session.expires_at <= utc_now():
        raise HTTPException(401, "Zaloguj się ponownie")
    user = db.get(Operator, session.operator_id)
    if not user or not user.active:
        raise HTTPException(401, "Nieaktywne konto")
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        if not hmac.compare_digest(request.headers.get("x-csrf-token", ""), session.csrf_token):
            raise HTTPException(403, "Nieprawidłowy token CSRF")
    request.state.operator_session = session
    return user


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
