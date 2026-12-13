"""Operator-approved certificate enrollment for outbound probes."""

import hmac
import ipaddress
import secrets
import uuid
from datetime import timedelta
from pathlib import Path

from cryptography import x509
from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select

from app.kernel.database import get_db
from app.kernel.models import Probe, ProbeInvitation, ProbeStatus, utc_now
from app.kernel.schemas import ProbeRegistrationRequest
from app.kernel.security import digest, require_operator, require_probe_gateway
from app.kernel.services import audit

router = APIRouter()
PEM = serialization.Encoding.PEM


class InvitationInput(BaseModel):
    name: str = Field(min_length=1, max_length=100, pattern=r"\S")


class InvitationReference(BaseModel):
    invitation_id: uuid.UUID


class Claim(InvitationReference):
    secret: str = Field(min_length=43, max_length=43, pattern=r"^[A-Za-z0-9_-]+$")
    instance_id: uuid.UUID
    csr: str = Field(max_length=4096)


class Collect(InvitationReference):
    challenge: str = Field(pattern=r"^[0-9a-f]{64}$")
    signature: str = Field(pattern=r"^[0-9a-f]{1,160}$")


class Approval(BaseModel):
    fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")


class Announcement(BaseModel):
    instance_id: uuid.UUID
    csr: str = Field(max_length=4096)
    hostname: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")
    mac_addresses: list[str] = Field(min_length=1, max_length=8)
    software_version: str = Field(min_length=1, max_length=32, pattern=r"^[A-Za-z0-9.+-]+$")
    _macs = field_validator("mac_addresses")(ProbeRegistrationRequest.normalize_macs.__func__)


class FoundProbe(InvitationInput, Approval):
    """A probe picked by the operator from the list of found devices."""


def enabled(request):
    settings = request.app.state.settings
    if not settings.probe_v2_gateway_secret:
        raise HTTPException(404, "Parowanie sond v2 jest wyłączone")
    return settings


def get_invitation(db, invitation_id):
    row = db.get(ProbeInvitation, invitation_id, with_for_update=True)
    if row is None or row.expires_at <= utc_now() or row.rejected_at is not None:
        raise HTTPException(404, "Zaproszenie niedostępne")
    return row


def public_key(pem):
    try:
        csr = x509.load_pem_x509_csr(pem.encode("ascii"))
        key = csr.public_key()
        if (
            not isinstance(key, ec.EllipticCurvePublicKey)
            or not isinstance(key.curve, ec.SECP256R1)
            or not csr.is_signature_valid
        ):
            raise ValueError
        return key.public_bytes(PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode()
    except (ValueError, TypeError, UnsupportedAlgorithm):
        raise HTTPException(422, "Nieprawidłowe żądanie certyfikatu") from None


def issue_certificate(settings, probe_id, key_pem):
    now = utc_now()
    try:
        ca = x509.load_pem_x509_certificate(Path(settings.probe_v2_ca_cert).read_bytes())
        key = serialization.load_pem_private_key(
            Path(settings.probe_v2_ca_key).read_bytes(), password=None
        )
        expires = min(now + timedelta(days=90), ca.not_valid_after_utc)
        if (
            not isinstance(key, ec.EllipticCurvePrivateKey)
            or ca.public_key() != key.public_key()
            or not ca.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
            or not ca.not_valid_before_utc <= now < expires
        ):
            raise ValueError
        return (
            x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, str(probe_id))]))
            .issuer_name(ca.subject)
            .public_key(serialization.load_pem_public_key(key_pem.encode("ascii")))
            .serial_number(x509.random_serial_number())
            .not_valid_before(max(ca.not_valid_before_utc, now - timedelta(minutes=1)))
            .not_valid_after(expires)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH]), critical=True)
            .add_extension(
                x509.KeyUsage(True, False, False, False, False, False, False, False, False),
                critical=True,
            )
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(key.public_key()),
                critical=False,
            )
            .sign(key, hashes.SHA256())
        )
    except (OSError, ValueError, TypeError, UnsupportedAlgorithm, x509.ExtensionNotFound):
        raise HTTPException(503, "Urząd certyfikacji sond jest niedostępny") from None


@router.get("/api/v1/probe-enrollment")
def pending(request: Request, user=Depends(require_operator), db=Depends(get_db)):
    settings = request.app.state.settings
    if not settings.probe_v2_gateway_secret:
        return {"enabled": False, "pending": [], "discovered": []}
    rows = db.scalars(
        select(ProbeInvitation)
        .where(
            ProbeInvitation.expires_at > utc_now(),
            ProbeInvitation.rejected_at.is_(None),
            ProbeInvitation.key_fingerprint.is_not(None),
            ProbeInvitation.probe_id.is_(None),
        )
        .order_by(ProbeInvitation.expires_at)
    )
    found = request.app.state.probe_discovery
    active = db.scalars(
        select(Probe).where(Probe.archived_at.is_(None), Probe.token_revoked.is_(False))
    )
    known = {mac: probe.name for probe in active for mac in probe.mac_addresses or []}
    return {
        "enabled": True,
        "pending": [
            {"id": row.id, "name": row.name, "fingerprint": row.key_fingerprint} for row in rows
        ],
        "discovered": [
            item | {"known_as": next((known[m] for m in item["mac_addresses"] if m in known), None)}
            for item in found.visible()
        ],
        "incomplete": found.overflowed(),
    }


@router.post("/api/v1/probe-enrollment", status_code=201)
def invite(
    body: InvitationInput, request: Request, user=Depends(require_operator), db=Depends(get_db)
):
    settings = enabled(request)
    secret = secrets.token_urlsafe(32)
    row = ProbeInvitation(
        name=body.name.strip(),
        secret_hash=digest(secret),
        expires_at=utc_now() + timedelta(minutes=30),
    )
    db.add(row)
    db.flush()
    audit(db, user.username, "probe.invite", row.id)
    db.commit()
    return {
        "id": row.id,
        "secret": secret,
        "expires_at": row.expires_at,
        "enrollment_url": settings.probe_v2_enrollment_url,
    }


@router.post("/api/v2/enrollment/announce")
def announce(body: Announcement, request: Request, db=Depends(get_db)):
    """A probe without a certificate asks whether the operator has added it."""
    require_probe_gateway(request)
    key = public_key(body.csr)
    fingerprint = digest(key)
    found = request.app.state.probe_discovery
    probe = db.scalar(
        select(Probe).where(Probe.identity_version == 2, Probe.hardware_fingerprint == fingerprint)
    )
    if probe:
        found.forget(fingerprint)
        if probe.archived_at or probe.token_revoked:
            return {"state": "removed"}
        row = db.scalar(
            select(ProbeInvitation).where(ProbeInvitation.probe_id == probe.id).with_for_update()
        )
        if row is None:
            return {"state": "removed"}
        # Collecting still requires proof of the approved key, so a late probe may finish.
        if row.expires_at <= utc_now() + timedelta(minutes=5):
            row.expires_at = utc_now() + timedelta(minutes=30)
            db.commit()
        return {"state": "approved", "invitation_id": row.id}
    try:
        address = str(ipaddress.ip_address(request.headers.get("x-itblue-probe-address", "")))
    except ValueError:
        address = None
    if not found.report(
        fingerprint,
        {
            "public_key": key,
            "instance_id": body.instance_id,
            "hostname": body.hostname,
            "mac_addresses": body.mac_addresses,
            "ip_address": address,
            "software_version": body.software_version,
        },
    ):
        raise HTTPException(429, "Zbyt wiele niesparowanych sond")
    return {"state": "waiting"}


@router.post("/api/v2/enrollment/claim")
def claim(body: Claim, request: Request, db=Depends(get_db)):
    require_probe_gateway(request)
    row = get_invitation(db, body.invitation_id)
    if not hmac.compare_digest(row.secret_hash, digest(body.secret)):
        raise HTTPException(404, "Zaproszenie niedostępne")
    key = public_key(body.csr)
    if row.public_key_pem and (row.public_key_pem != key or row.instance_id != body.instance_id):
        raise HTTPException(409, "Zaproszenie jest już powiązane z inną sondą")
    row.instance_id = body.instance_id
    row.public_key_pem = key
    row.key_fingerprint = digest(key)
    db.commit()
    return {"fingerprint": row.key_fingerprint}


@router.post("/api/v2/enrollment/challenge")
def challenge(body: InvitationReference, request: Request, db=Depends(get_db)):
    require_probe_gateway(request)
    row = get_invitation(db, body.invitation_id)
    if not row.public_key_pem:
        raise HTTPException(404, "Brak zgłoszenia sondy")
    if not row.challenge_until or row.challenge_until <= utc_now():
        row.challenge = secrets.token_hex(32)
        row.challenge_until = utc_now() + timedelta(minutes=2)
        db.commit()
    return {"challenge": row.challenge}


@router.post("/api/v2/enrollment/collect")
def collect(body: Collect, request: Request, db=Depends(get_db)):
    require_probe_gateway(request)
    row = get_invitation(db, body.invitation_id)
    if (
        row.challenge != body.challenge
        or not row.challenge_until
        or row.challenge_until <= utc_now()
    ):
        raise HTTPException(409, "Wyzwanie wygasło")
    key = serialization.load_pem_public_key(row.public_key_pem.encode("ascii"))
    try:
        key.verify(
            bytes.fromhex(body.signature),
            collect_message(row.id, row.challenge),
            ec.ECDSA(hashes.SHA256()),
        )
    except (ValueError, InvalidSignature):
        raise HTTPException(403, "Nieprawidłowy dowód posiadania klucza") from None
    row.challenge = row.challenge_until = None
    probe = db.get(Probe, row.probe_id) if row.probe_id else None
    if probe and (probe.archived_at or probe.token_revoked or probe.status == ProbeStatus.CONFLICT):
        raise HTTPException(403, "Dostęp sondy wstrzymany")
    db.commit()
    if not probe:
        return JSONResponse({"state": "pending"}, status_code=202)
    return {"state": "approved", "certificate": row.certificate_pem}


def collect_message(invitation_id, value):
    return f"itblue-probe-v2:collect:{invitation_id}:{value}".encode("ascii")


@router.post("/api/v1/probe-enrollment/{id}/approve")
def approve(
    id: uuid.UUID,
    body: Approval,
    request: Request,
    user=Depends(require_operator),
    db=Depends(get_db),
):
    settings = enabled(request)
    row = get_invitation(db, id)
    if not row.key_fingerprint or not hmac.compare_digest(row.key_fingerprint, body.fingerprint):
        raise HTTPException(409, "Odcisk klucza sondy jest niezgodny")
    if row.probe_id:
        return {"id": row.probe_id}
    return enroll(settings, db, user, row)


def enroll(settings, db, user, row):
    """Issue a certificate for the key accepted by the operator."""
    if db.scalar(select(Probe.id).where(Probe.hardware_fingerprint == row.key_fingerprint)):
        raise HTTPException(409, "Ten klucz należy już do zarejestrowanej sondy")
    probe_id = uuid.uuid4()
    certificate = issue_certificate(settings, probe_id, row.public_key_pem)
    probe = Probe(
        id=probe_id,
        name=row.name,
        identity_version=2,
        bound_instance_id=row.instance_id,
        hardware_fingerprint=row.key_fingerprint,
        certificate_fingerprint=certificate.fingerprint(hashes.SHA256()).hex(),
    )
    db.add(probe)
    db.flush()
    row.probe_id = probe.id
    row.certificate_pem = certificate.public_bytes(PEM).decode()
    audit(db, user.username, "probe.enroll", probe.id)
    db.commit()
    return {"id": probe.id}


@router.post("/api/v1/probe-enrollment/found", status_code=201)
def add_found(
    body: FoundProbe, request: Request, user=Depends(require_operator), db=Depends(get_db)
):
    settings = enabled(request)
    found = request.app.state.probe_discovery
    entry = found.take(body.fingerprint)
    if entry is None:
        raise HTTPException(404, "Sonda nie zgłasza się już w sieci. Odśwież listę.")
    row = ProbeInvitation(
        name=body.name.strip(),
        secret_hash=digest(secrets.token_urlsafe(32)),
        expires_at=utc_now() + timedelta(minutes=30),
        instance_id=entry["instance_id"],
        public_key_pem=entry["public_key"],
        key_fingerprint=body.fingerprint,
    )
    db.add(row)
    return enroll(settings, db, user, row)


@router.post("/api/v1/probe-enrollment/{id}/reject")
def reject(id: uuid.UUID, request: Request, user=Depends(require_operator), db=Depends(get_db)):
    enabled(request)
    row = get_invitation(db, id)
    if row.probe_id:
        raise HTTPException(409, "Zatwierdzony certyfikat unieważnij na karcie sondy")
    row.rejected_at = utc_now()
    audit(db, user.username, "probe.reject", row.id)
    db.commit()
    return {"id": id}
