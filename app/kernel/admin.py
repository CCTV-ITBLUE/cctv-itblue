"""Authenticated operator API. All mutations require a per-session CSRF token."""

import secrets
import threading
import uuid
from datetime import timedelta

from cryptography import x509
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import Field, SecretStr
from sqlalchemy import func, select

from agent.hints import STAGES, camera_hint
from app.kernel import agent_packages, live_load
from app.kernel import test_profile as tp
from app.kernel.database import get_db
from app.kernel.events import publish
from app.kernel.login_watch import login_failed
from app.kernel.models import (
    AuditEvent,
    CentralLoad,
    CommandStatus,
    CommandType,
    Device,
    DeviceStatus,
    Location,
    MaintenanceWindow,
    Operator,
    OperatorSession,
    Organization,
    Probe,
    ProbeAssignmentPeriod,
    ProbeCommand,
    ProbeExtraLocation,
    ProbeInvitation,
    ProbeOutage,
    ProbeStatus,
    Recorder,
    TestLog,
    utc_now,
)
from app.kernel.probe_health import limits, probe_issues
from app.kernel.schemas import (
    ApiModel,
    CommandInput,
    DeviceInput,
    LocationInput,
    LoginRequest,
    MaintenanceInput,
    OrganizationInput,
    ProbeAssignment,
    ProbeLocations,
)
from app.kernel.security import (
    check_location,
    cipher,
    digest,
    hash_password,
    require_member,
    require_operator,
    require_session,
    verify_password,
    visible_locations,
)
from app.kernel.services import (
    audit,
    check_stale_probes,
    refuse_shared_address,
    revise_policy,
    served_locations,
    serves,
)

router = APIRouter(prefix="/api/v1")
LOGIN_WINDOW = timedelta(minutes=5)
login_lock = threading.Lock()


def get_item(db, model, id, lock=False):
    item = (
        db.scalar(select(model).where(model.id == id).with_for_update())
        if lock
        else db.get(model, id)
    )
    if item is None:
        raise HTTPException(404, "Nie znaleziono obiektu")
    return item


def active_item(db, model, id):
    item = get_item(db, model, id, lock=True)
    if item.archived_at:
        raise HTTPException(409, "Obiekt jest zarchiwizowany")
    return item


def public(row, *names):
    return {name: getattr(row, name) for name in names}


# Connection details a Użytkownik has no use for (and the camera login name).
USER_HIDDEN = (
    "username",
    "rtsp_port",
    "rtsp_path",
    "camera_profile",
    "onvif_port",
    "onvif_tls",
    "credential_version",
    "password_configured",
)


def cameras_in(db, location_ids):
    return list(
        db.scalars(
            select(Device).where(
                Device.location_id.in_(location_ids),
                Device.archived_at.is_(None),
                Device.is_active.is_(True),
            )
        )
    )


def effective_image_mode(device):
    """How the picture is looked at now: the probe's tests with the camera's own changes."""
    from sqlalchemy.orm import object_session

    from app.kernel import test_profile

    db = object_session(device)
    if db is None or device.location_id is None:
        return test_profile.image_mode(test_profile.effective(None, device.test_profile)[0])
    return test_profile.image_mode(test_profile.for_item(db, device)[0])


def device_public(device, location=None, now=None, hidden=False):
    data = public(
        device,
        "id",
        "location_id",
        "name",
        "ip_address",
        "rtsp_port",
        "rtsp_path",
        "camera_profile",
        "onvif_port",
        "onvif_tls",
        "username",
        "model",
        "serial_number",
        "service_notes",
        "scan_interval_s",
        "is_active",
        "status",
        "last_tested_at",
        "last_success_at",
        "auth_suspended_at",
        "credential_version",
    )
    data["image_mode"] = effective_image_mode(device)
    data["password_configured"] = bool(device.password_encrypted)
    if hidden:
        for name in USER_HIDDEN:
            data.pop(name, None)
    data["stale"] = not device.last_tested_at or (
        (now or utc_now()) - device.last_tested_at
    ).total_seconds() > 2 * (
        device.scan_interval_s or (location.scan_interval_s if location else 300)
    )
    return data


@router.post("/auth/login")
def login(body: LoginRequest, request: Request, response: Response, db=Depends(get_db)):
    now = utc_now()
    # Kept in memory: the API is a single process. One address gets 20 attempts, one name from
    # one address 5 wrong passwords. Known and unknown names behave the same, and nobody can
    # lock an operator out from another device.
    address = request.client.host if request.client else "local"
    pair = (address, body.username.strip().lower())
    attempts = request.app.state.login_attempts
    with login_lock:
        for key in [k for k, t in attempts.items() if t[-1] <= now - LOGIN_WINDOW]:
            del attempts[key]
        recent = [t for t in attempts.get(address, []) if t > now - LOGIN_WINDOW]
        if len(recent) >= 20:
            raise HTTPException(429, "Zbyt wiele prób. Poczekaj 5 minut.")
        attempts[address] = [*recent, now]
        tried = [t for t in attempts.get(pair, []) if t > now - LOGIN_WINDOW]
        blocked = len(tried) >= 5
        if not blocked:  # counted before the slow check, so parallel guesses count too
            attempts[pair] = [*tried, now]
    user = db.scalar(
        select(Operator).where(func.lower(Operator.username) == body.username.strip().lower())
    )
    if blocked:
        login_failed(db, user, address, now)
        raise HTTPException(429, "Zbyt wiele prób. Poczekaj 5 minut.")
    known = user is not None and user.active and user.panel_access
    stored = user.password_hash if known else request.app.state.dummy_hash
    if not verify_password(body.password.get_secret_value(), stored) or not known:
        login_failed(db, user, address, now)
        raise HTTPException(401, "Nieprawidłowy login lub hasło")
    with login_lock:
        attempts.pop(pair, None)
    token = secrets.token_urlsafe(32)
    session = OperatorSession(
        token_hash=digest(token),
        operator_id=user.id,
        csrf_token=secrets.token_hex(32),
        expires_at=now + timedelta(hours=request.app.state.settings.session_hours),
    )
    db.add(session)
    user.last_login_at = now
    audit(db, user.username, "login", user.id)
    db.commit()
    response.set_cookie(
        "cctv_session",
        token,
        httponly=True,
        secure=request.app.state.settings.cookie_secure,
        samesite="strict",
        max_age=request.app.state.settings.session_hours * 3600,
        path="/",
    )
    return {**whoami(user), "csrf_token": session.csrf_token}


def whoami(user):
    return {
        "id": str(user.id),
        "username": user.username,
        "display_name": user.display_name,
        "role": user.role,
        "must_change_password": user.must_change_password,
    }


@router.get("/auth/me")
def me(request: Request, user=Depends(require_session)):
    return {**whoami(user), "csrf_token": request.state.operator_session.csrf_token}


class PasswordChange(ApiModel):
    current: SecretStr = Field(min_length=1, max_length=200)
    new: SecretStr = Field(min_length=12, max_length=200)


@router.post("/auth/password")
def change_password(
    body: PasswordChange, request: Request, user=Depends(require_session), db=Depends(get_db)
):
    if not verify_password(body.current.get_secret_value(), user.password_hash):
        raise HTTPException(422, "Obecne hasło jest nieprawidłowe")
    if body.new.get_secret_value() == body.current.get_secret_value():
        raise HTTPException(422, "Nowe hasło musi być inne niż obecne")
    user.password_hash = hash_password(body.new.get_secret_value())
    user.must_change_password = False
    # Other devices signed in with the old password are signed out.
    kept = request.state.operator_session.token_hash
    for other in db.scalars(
        select(OperatorSession).where(
            OperatorSession.operator_id == user.id, OperatorSession.token_hash != kept
        )
    ):
        db.delete(other)
    audit(db, user.username, "password.change", user.id)
    db.commit()
    return whoami(user)


@router.post("/auth/logout", status_code=204)
def logout(request: Request, response: Response, user=Depends(require_session), db=Depends(get_db)):
    db.delete(request.state.operator_session)
    db.commit()
    response.delete_cookie("cctv_session", path="/")


@router.get("/dashboard")
def dashboard(request: Request, user=Depends(require_member), db=Depends(get_db)):
    check_stale_probes(db, request.app.state.settings.probe_offline_after_s)
    db.commit()
    seen = visible_locations(db, user)
    devices = [
        d
        for d in db.scalars(select(Device).where(Device.archived_at.is_(None)))
        if seen is None or d.location_id in seen
    ]
    locations = {x.id: x for x in db.scalars(select(Location))}
    now = utc_now()
    online = sum(
        d.status.value == "online" and not device_public(d, locations[d.location_id], now)["stale"]
        for d in devices
        if d.is_active
    )
    return {
        "server_time": now,
        "devices": len(devices),
        "online": online,
        "stale": sum(
            device_public(d, locations[d.location_id], now)["stale"] for d in devices if d.is_active
        ),
        **request.app.state.modules.dashboard(db, seen),
        "locations": sum(
            x.archived_at is None and (seen is None or x.id in seen) for x in locations.values()
        ),
        "probes": db.scalar(
            select(func.count()).select_from(Probe).where(Probe.archived_at.is_(None))
        )
        if seen is None
        else None,
    }


@router.get("/organizations")
def organizations(user=Depends(require_member), db=Depends(get_db)):
    seen = visible_locations(db, user)
    query = select(Organization).where(Organization.archived_at.is_(None))
    if seen is not None:
        query = query.where(
            Organization.id.in_(select(Location.organization_id).where(Location.id.in_(seen)))
        )
    return [
        public(x, "id", "name", "contact_email", "contact_phone", "sla_uptime_target")
        for x in db.scalars(query.order_by(Organization.name))
    ]


@router.post("/organizations", status_code=201)
def create_organization(
    body: OrganizationInput, user=Depends(require_operator), db=Depends(get_db)
):
    item = Organization(**body.model_dump())
    db.add(item)
    db.flush()
    audit(db, user.username, "organization.create", item.id)
    db.commit()
    return {"id": item.id}


@router.put("/organizations/{id}")
def edit_organization(
    id: uuid.UUID, body: OrganizationInput, user=Depends(require_operator), db=Depends(get_db)
):
    item = active_item(db, Organization, id)
    for key, value in body.model_dump().items():
        setattr(item, key, value)
    audit(db, user.username, "organization.update", id)
    db.commit()
    return {"id": id}


@router.get("/locations")
def locations(include_archived: bool = False, user=Depends(require_member), db=Depends(get_db)):
    seen = visible_locations(db, user)
    return [
        public(
            x,
            "id",
            "organization_id",
            "name",
            "address",
            "timezone_name",
            "scan_interval_s",
            "quick_interval_s",
            "config_version",
        )
        for x in db.scalars(
            select(Location)
            .where(True if include_archived else Location.archived_at.is_(None))
            .where(True if seen is None else Location.id.in_(seen))
            .order_by(Location.name)
        )
    ]


@router.post("/locations", status_code=201)
def create_location(body: LocationInput, user=Depends(require_operator), db=Depends(get_db)):
    active_item(db, Organization, body.organization_id)
    item = Location(**body.model_dump(exclude_none=True))
    db.add(item)
    db.flush()
    audit(db, user.username, "location.create", item.id)
    db.commit()
    return {"id": item.id}


@router.put("/locations/{id}")
def edit_location(
    id: uuid.UUID, body: LocationInput, user=Depends(require_operator), db=Depends(get_db)
):
    item = active_item(db, Location, id)
    if body.organization_id != item.organization_id or body.timezone_name != item.timezone_name:
        raise HTTPException(409, "Klient i strefa czasowa lokalizacji są stałe dla historii SLA")
    item.name = body.name
    item.address = body.address
    if body.quick_interval_s is not None:
        item.quick_interval_s = body.quick_interval_s
    item.config_version += 1
    now = utc_now()
    if body.scan_interval_s is not None and body.scan_interval_s != item.scan_interval_s:
        item.scan_interval_s = body.scan_interval_s
        for device in db.scalars(select(Device).where(Device.location_id == id)):
            revise_policy(db, device, body.scan_interval_s, now)
    audit(db, user.username, "location.update", id)
    db.commit()
    return {"id": id}


@router.get("/devices")
def devices(location_id: uuid.UUID | None = None, user=Depends(require_member), db=Depends(get_db)):
    seen = visible_locations(db, user)
    q = select(Device).where(Device.archived_at.is_(None)).order_by(Device.name)
    if location_id:
        q = q.where(Device.location_id == location_id)
    if seen is not None:
        q = q.where(Device.location_id.in_(seen))
    locs = {x.id: x for x in db.scalars(select(Location))}
    return [device_public(x, locs[x.location_id], hidden=seen is not None) for x in db.scalars(q)]


@router.post("/devices", status_code=201)
def create_device(
    body: DeviceInput, request: Request, user=Depends(require_operator), db=Depends(get_db)
):
    location = active_item(db, Location, body.location_id)
    data = body.model_dump(exclude={"password"})
    previous = list(
        db.scalars(
            select(Device)
            .where(Device.location_id == location.id, Device.ip_address == body.ip_address)
            .order_by(Device.archived_at.desc().nulls_last(), Device.id)
            .with_for_update()
        )
    )
    archived = [device for device in previous if device.archived_at is not None]
    same_endpoint = [
        device
        for device in previous
        if (device.rtsp_port, device.rtsp_path) == (body.rtsp_port, body.rtsp_path)
    ]
    if any(device.archived_at is None for device in same_endpoint):
        raise HTTPException(409, "Kamera o tym adresie, porcie i ścieżce jest już na liście")
    item = next(iter(same_endpoint), None)
    if item is None and len(previous) == 1 and archived:
        item = archived[0]
    if item is None and len(archived) > 1:
        raise HTTPException(
            409, "Pod tym IP jest kilka usuniętych kamer. Wpisz port i ścieżkę właściwego kanału."
        )
    restored = item is not None
    now = utc_now()
    if restored:
        for key, value in data.items():
            setattr(item, key, value)
        item.archived_at = None
        item.status = DeviceStatus.UNKNOWN
        item.status_changed_at = now
        item.auth_suspended_at = None
        item.consecutive_auth_failures = 0
        item.credential_version += 1
        item.password_encrypted = None
    else:
        item = Device(**data)
        db.add(item)
    if body.password:
        item.password_encrypted = (
            cipher(request).encrypt(body.password.get_secret_value().encode()).decode()
        )
    db.flush()
    tp.fit(db, [item], tp.probe_of(db, location.id), now)  # within the probe's room
    revise_policy(db, item, location.scan_interval_s, now=now)
    location.config_version += 1
    refuse_shared_address(db, location.id)
    audit(db, user.username, "device.restore" if restored else "device.create", item.id)
    db.commit()
    if restored:
        return {"id": item.id, "restored": True}
    return {"id": item.id}


@router.put("/devices/{id}")
def edit_device(
    id: uuid.UUID,
    body: DeviceInput,
    request: Request,
    user=Depends(require_operator),
    db=Depends(get_db),
):
    existing = db.get(Device, id)
    if existing is None:
        raise HTTPException(404, "Nie znaleziono urządzenia")
    location = active_item(db, Location, existing.location_id)
    item = active_item(db, Device, id)
    if body.location_id != item.location_id:
        raise HTTPException(
            409, "Przeniesienie wymaga nowego urządzenia, aby zachować historię SLA"
        )
    excluded = {"password"} | (
        {"camera_profile", "onvif_port", "onvif_tls"} - body.model_fields_set
    )
    changes = body.model_dump(exclude=excluded)
    credentials_changed = body.password is not None or any(
        getattr(item, field) != value
        for field, value in changes.items()
        if field
        in {
            "username",
            "ip_address",
            "rtsp_port",
            "rtsp_path",
            "camera_profile",
            "onvif_port",
            "onvif_tls",
        }
    )
    for key, value in changes.items():
        setattr(item, key, value)
    if body.password is not None:
        item.password_encrypted = (
            cipher(request).encrypt(body.password.get_secret_value().encode()).decode()
        )
    if credentials_changed:
        item.credential_version += 1
    if "is_active" in changes:
        db.flush()
        tp.fit(db, [item], tp.probe_of(db, location.id), utc_now())  # switched on again
    revise_policy(db, item, location.scan_interval_s)
    location.config_version += 1
    refuse_shared_address(db, location.id)
    audit(db, user.username, "device.update", id, {"credentials_changed": credentials_changed})
    db.commit()
    return {"id": id}


@router.post("/devices/{id}/unfreeze")
def unfreeze(id: uuid.UUID, user=Depends(require_operator), db=Depends(get_db)):
    existing = db.get(Device, id)
    if existing is None:
        raise HTTPException(404, "Nie znaleziono urządzenia")
    active_item(db, Location, existing.location_id)
    item = active_item(db, Device, id)
    item.auth_suspended_at = None
    item.consecutive_auth_failures = 0
    item.credential_version += 1
    db.get(Location, item.location_id).config_version += 1
    audit(db, user.username, "device.unfreeze", id)
    db.commit()
    return {"id": id}


@router.post("/devices/{id}/maintenance", status_code=201)
def maintenance(
    id: uuid.UUID, body: MaintenanceInput, user=Depends(require_operator), db=Depends(get_db)
):
    existing = db.get(Device, id)
    if existing is None:
        raise HTTPException(404, "Nie znaleziono urządzenia")
    location = active_item(db, Location, existing.location_id)
    active_item(db, Device, id)
    return create_maintenance(db, user, location, body, device_id=id)


@router.post("/locations/{id}/maintenance", status_code=201)
def location_maintenance(
    id: uuid.UUID, body: MaintenanceInput, user=Depends(require_operator), db=Depends(get_db)
):
    location = active_item(db, Location, id)
    return create_maintenance(db, user, location, body)


def create_maintenance(db, user, location, body, *, device_id=None, actor=None):
    if body.starts_at < utc_now() - timedelta(seconds=60):
        raise HTTPException(422, "Nie można wstecznie wyłączyć awarii z SLA")
    window = MaintenanceWindow(
        device_id=device_id,
        location_id=location.id if device_id is None else None,
        **body.model_dump(),
    )
    db.add(window)
    location.config_version += 1
    audit(db, actor or user.username, "maintenance.create", device_id or location.id)
    db.commit()
    return {"id": window.id}


@router.get("/devices/{id}/maintenance")
def maintenance_history(id: uuid.UUID, user=Depends(require_member), db=Depends(get_db)):
    check_location(db, user, get_item(db, Device, id).location_id)
    return [
        public(x, "id", "starts_at", "ends_at", "reason", "cancelled_at")
        for x in db.scalars(
            select(MaintenanceWindow)
            .where(MaintenanceWindow.device_id == id)
            .order_by(MaintenanceWindow.starts_at.desc())
            .limit(100)
        )
    ]


@router.get("/locations/{id}/maintenance")
def location_maintenance_history(id: uuid.UUID, user=Depends(require_member), db=Depends(get_db)):
    check_location(db, user, get_item(db, Location, id).id)
    rows = db.execute(
        select(MaintenanceWindow, Device.name)
        .outerjoin(Device, MaintenanceWindow.device_id == Device.id)
        .where((MaintenanceWindow.location_id == id) | (Device.location_id == id))
        .order_by(MaintenanceWindow.starts_at.desc())
        .limit(100)
    )
    return [
        {**public(window, "id", "starts_at", "ends_at", "reason", "cancelled_at"), "camera": name}
        for window, name in rows
    ]


@router.get("/devices/{id}/history")
def device_history(id: uuid.UUID, user=Depends(require_member), db=Depends(get_db)):
    check_location(db, user, get_item(db, Device, id).location_id)
    return [
        public(
            x,
            "id",
            "tested_at",
            "outcome",
            "ping_ok",
            "tcp_rtsp_ok",
            "auth_ok",
            "frame_ok",
            "latency_ms",
        )
        for x in db.scalars(
            select(TestLog)
            .where(TestLog.device_id == id)
            .order_by(TestLog.tested_at.desc())
            .limit(200)
        )
    ]


@router.get("/probes")
def probes(
    request: Request, archived: bool = False, user=Depends(require_operator), db=Depends(get_db)
):
    thresholds = limits(request)
    selection = Probe.archived_at.is_not(None) if archived else Probe.archived_at.is_(None)
    extra = {}
    for row in db.scalars(
        select(ProbeExtraLocation).order_by(
            ProbeExtraLocation.created_at, ProbeExtraLocation.location_id
        )
    ):
        extra.setdefault(row.probe_id, []).append(row.location_id)
    rows = db.execute(
        select(Probe, Location.name)
        .outerjoin(Location, Location.id == Probe.location_id)
        .where(selection)
        .order_by(Probe.name, Probe.id)
    )
    return [
        public(
            x,
            "id",
            "name",
            "location_id",
            "status",
            "last_seen_at",
            "software_version",
            "system_health",
            "mac_addresses",
            "lan_ip",
            "token_revoked",
            "conflict_details",
            "activated_at",
            "identity_version",
            "draining_at",
            "drained_at",
            "archived_at",
        )
        | {
            "location_name": location_name,
            "extra_location_ids": extra.get(x.id, []),
            "health_issues": probe_issues(x, thresholds),
        }
        for x, location_name in rows
    ]


@router.get("/probes/brief")
def probes_brief(request: Request, user=Depends(require_member), db=Depends(get_db)):
    """Just whether each probe works, for the locations this person sees: no addresses."""
    thresholds = limits(request)
    seen = visible_locations(db, user)
    extra = {}
    for row in db.scalars(select(ProbeExtraLocation)):
        extra.setdefault(row.probe_id, []).append(row.location_id)
    result = []
    for x in db.scalars(select(Probe).where(Probe.archived_at.is_(None)).order_by(Probe.name)):
        places = [x.location_id, *extra.get(x.id, [])]
        if seen is not None:
            places = [p for p in places if p in seen]
            if not places:
                continue
        brief = public(
            x,
            "id",
            "name",
            "status",
            "last_seen_at",
            "token_revoked",
            "activated_at",
            "draining_at",
        )
        brief["location_id"] = x.location_id if seen is None or x.location_id in seen else None
        brief["extra_location_ids"] = [p for p in places if p != x.location_id]
        brief["health_issues"] = probe_issues(x, thresholds)  # words only, nothing private
        result.append(brief)
    return result


def refuse_served_location(db, location, probe_id=None):
    """One location, one probe: two of them would write one history and raise double alarms."""
    other = db.scalar(
        select(Probe.name).where(
            serves(location.id), Probe.archived_at.is_(None), Probe.id != probe_id
        )
    )
    if other:
        raise HTTPException(409, f"Lokalizację {location.name} obsługuje już sonda {other}")


def release_locations(db, probe, location_ids=None, now=None):
    """The probe no longer tests these further locations (all of them by default)."""
    query = select(ProbeExtraLocation).where(ProbeExtraLocation.probe_id == probe.id)
    if location_ids is not None:
        query = query.where(ProbeExtraLocation.location_id.in_(location_ids))
    for row in list(db.scalars(query)):
        for period in db.scalars(
            select(ProbeAssignmentPeriod).where(
                ProbeAssignmentPeriod.probe_id == probe.id,
                ProbeAssignmentPeriod.location_id == row.location_id,
                ProbeAssignmentPeriod.closed_at.is_(None),
            )
        ):
            period.closed_at = now or utc_now()
        db.get(Location, row.location_id).config_version += 1
        db.delete(row)


@router.put("/probes/{id}/locations")
def extra_locations(
    id: uuid.UUID,
    body: ProbeLocations,
    request: Request,
    user=Depends(require_operator),
    db=Depends(get_db),
):
    """Further locations tested by this probe, besides the one where it stands."""
    probe = active_item(db, Probe, id)
    if not probe.location_id:
        raise HTTPException(409, "Najpierw przypisz sondę do lokalizacji, w której stoi")
    if probe.token_revoked or probe.status == ProbeStatus.CONFLICT or probe.draining_at:
        raise HTTPException(409, "Sonda nie może teraz przyjąć lokalizacji")
    wanted = set(body.location_ids) - {probe.location_id}
    current = set(
        db.scalars(select(ProbeExtraLocation.location_id).where(ProbeExtraLocation.probe_id == id))
    )
    added = [active_item(db, Location, x) for x in sorted(wanted - current)]
    client = db.get(Location, probe.location_id).organization_id
    for location in added:
        if location.organization_id != client:
            # One alarm of the probe names all its locations to all their recipients.
            raise HTTPException(409, "Sonda może obsługiwać tylko lokalizacje jednego klienta")
        refuse_served_location(db, location, id)
    now = utc_now()
    release_locations(db, probe, current - wanted, now)
    for location in added:
        db.add(ProbeExtraLocation(location_id=location.id, probe_id=id, created_at=now))
        db.add(
            ProbeAssignmentPeriod(
                id=uuid.uuid4(),
                probe_id=id,
                location_id=location.id,
                created_at=now,
                activated_at=probe.activated_at and now,
            )
        )
        location.config_version += 1
    if added:
        db.flush()
        tp.fit(db, cameras_in(db, [x.id for x in added]), probe, now)
    if added or current - wanted:
        db.get(Location, probe.location_id).config_version += 1
        audit(db, user.username, "probe.locations", id, {"locations": len(wanted)})
    refuse_shared_address(db, probe.location_id)
    db.commit()
    request.app.state.camera_previews.drop(id, current - wanted)
    request.app.state.thumbnails.drop(id, current - wanted)
    return {"id": id}


@router.put("/probes/{id}/assignment")
def assign_probe(
    id: uuid.UUID, body: ProbeAssignment, user=Depends(require_operator), db=Depends(get_db)
):
    item = active_item(db, Probe, id)
    old = item.location_id
    if body.location_id and body.location_id != old:
        release_locations(db, item, [body.location_id])  # it may move into one it already tests
        db.flush()
        refuse_served_location(db, active_item(db, Location, body.location_id), id)
    if item.identity_version == 2 and body.location_id != old:
        if item.token_revoked or item.status == ProbeStatus.CONFLICT:
            raise HTTPException(409, "Dostęp sondy jest wstrzymany")
        if item.activated_at and (
            not item.drained_at or utc_now() - item.drained_at > timedelta(minutes=3)
        ):
            raise HTTPException(409, "Najpierw wstrzymaj testy i poczekaj na opróżnienie kolejki")
        if item.assignment_id:
            db.get(ProbeAssignmentPeriod, item.assignment_id).closed_at = utc_now()
        item.assignment_id = None
        if body.location_id:
            item.assignment_id = uuid.uuid4()
            db.add(
                ProbeAssignmentPeriod(
                    id=item.assignment_id,
                    probe_id=id,
                    location_id=body.location_id,
                )
            )
        item.draining_at = item.drained_at = None
    item.location_id = body.location_id
    if body.location_id != old:
        # It stands somewhere else now, perhaps without access to the other networks.
        release_locations(db, item)
        # A new location is never auto-activated: it must be confirmed on site again.
        item.activated_at = None
        if body.location_id:
            db.flush()
            tp.inherit_from_predecessor(db, item, body.location_id)  # a replaced probe
            tp.fit(db, cameras_in(db, [body.location_id]), item, utc_now())
    for loc_id in {old, body.location_id} - {None}:
        db.get(Location, loc_id).config_version += 1
    audit(db, user.username, "probe.assign", id)
    db.commit()
    return {"id": id}


@router.post("/probes/{id}/activate")
def activate_probe(id: uuid.UUID, user=Depends(require_operator), db=Depends(get_db)):
    item = active_item(db, Probe, id)
    if not item.location_id:
        raise HTTPException(409, "Przypisz sondę do lokalizacji przed aktywacją.")
    if item.identity_version == 2 and (
        not item.last_seen_at
        or utc_now() - item.last_seen_at > timedelta(minutes=3)
        or item.token_revoked
        or item.status == ProbeStatus.CONFLICT
        or item.draining_at
    ):
        raise HTTPException(409, "Aktywacja wymaga świeżego kontaktu i uprawnień sondy")
    if not item.activated_at:
        item.activated_at = utc_now()
        if item.assignment_id:
            for period in db.scalars(
                select(ProbeAssignmentPeriod).where(
                    ProbeAssignmentPeriod.probe_id == id,
                    ProbeAssignmentPeriod.closed_at.is_(None),
                )
            ):
                period.activated_at = item.activated_at
        audit(db, user.username, "probe.activate", id)
        db.commit()
    return {"id": id, "activated_at": item.activated_at}


@router.post("/probes/{id}/drain")
def drain_probe(id: uuid.UUID, user=Depends(require_operator), db=Depends(get_db)):
    item = active_item(db, Probe, id)
    if item.identity_version != 2 or not item.activated_at or item.token_revoked:
        raise HTTPException(409, "Brak aktywnego przypisania sondy v2")
    if not item.draining_at:
        item.draining_at = utc_now()
        for command in db.scalars(
            select(ProbeCommand).where(
                ProbeCommand.probe_id == id,
                ProbeCommand.status.in_([CommandStatus.PENDING, CommandStatus.DELIVERED]),
            )
        ):
            command.status = CommandStatus.FAILED
            command.result_detail = "assignment_draining"
        audit(db, user.username, "probe.drain", id)
        db.commit()
    return {"id": id}


@router.post("/probes/{id}/revoke")
def revoke_probe(id: uuid.UUID, user=Depends(require_operator), db=Depends(get_db)):
    item = get_item(db, Probe, id, lock=True)
    item.token_revoked = True
    item.status = ProbeStatus.REVOKED
    audit(db, user.username, "probe.revoke", id)
    db.commit()
    return {"id": id}


@router.post("/probes/{id}/commands", status_code=201)
def command_probe(
    id: uuid.UUID, body: CommandInput, user=Depends(require_operator), db=Depends(get_db)
):
    probe = active_item(db, Probe, id)
    if probe.token_revoked:
        raise HTTPException(409, "Token sondy unieważniony")
    if probe.identity_version == 2 and (
        not probe.activated_at or probe.draining_at or probe.status == ProbeStatus.CONFLICT
    ):
        raise HTTPException(409, "Operacja wymaga aktywnej sondy v2 i obsługiwanego polecenia")
    payload = {"assignment_id": str(probe.assignment_id)} if probe.identity_version == 2 else None
    item = ProbeCommand(probe_id=id, command=CommandType(body.command), payload=payload)
    db.add(item)
    db.flush()
    audit(db, user.username, "probe.command", item.id, {"command": body.command})
    db.commit()
    return {"id": item.id}


@router.get("/probes/{id}/commands")
def list_commands(id: uuid.UUID, user=Depends(require_operator), db=Depends(get_db)):
    return [
        public(x, "id", "command", "status", "created_at", "completed_at", "result_detail")
        for x in db.scalars(
            select(ProbeCommand)
            .where(ProbeCommand.probe_id == id)
            .order_by(ProbeCommand.created_at.desc())
            .limit(50)
        )
    ]


UPDATE_REFUSED = {
    "no_package": "Centrala nie ma podpisanej paczki programu sondy",
    "inactive": "Aktualizacja wymaga aktywnej sondy",
    "offline": "Sonda nie ma teraz kontaktu z centralą",
    "manual_first": "Ta wersja sondy wymaga jednorazowej aktualizacji na miejscu",
    "current": "Sonda ma już najnowszą wersję",
    "running": "Aktualizacja już trwa",
}


def update_offer(db, probe, settings):
    """What the panel may offer this probe, and why not when it may not."""
    available = agent_packages.latest(settings.agent_packages_dir)
    updates = select(ProbeCommand).where(
        ProbeCommand.probe_id == probe.id, ProbeCommand.command == CommandType.OTA_UPDATE
    )
    running = db.scalar(
        updates.where(
            ProbeCommand.status.in_([CommandStatus.PENDING, CommandStatus.DELIVERED])
        ).limit(1)
    )
    last = db.scalar(updates.order_by(ProbeCommand.created_at.desc()).limit(1))
    seen = probe.last_seen_at
    if not available:
        reason = "no_package"
    elif (
        probe.identity_version != 2
        or not probe.activated_at
        or probe.draining_at
        or probe.token_revoked
        or probe.status == ProbeStatus.CONFLICT
    ):
        reason = "inactive"
    elif running:
        reason = "running"
    elif not seen or (utc_now() - seen).total_seconds() > settings.probe_offline_after_s:
        reason = "offline"
    elif not agent_packages.updatable(probe.software_version):
        reason = "manual_first"
    elif agent_packages.version_key(available["version"]) <= agent_packages.version_key(
        probe.software_version
    ):
        reason = "current"
    else:
        reason = None
    return {
        "current": probe.software_version,
        "available": available["version"] if available else None,
        "reason": reason,
        "message": UPDATE_REFUSED.get(reason),
        "last": {
            "version": (last.payload or {}).get("version"),
            "status": last.status,
            "result_detail": last.result_detail,
            "created_at": last.created_at,
            "completed_at": last.completed_at,
        }
        if last
        else None,
    }, available


@router.get("/probes/{id}/update")
def probe_update(
    id: uuid.UUID, request: Request, user=Depends(require_operator), db=Depends(get_db)
):
    offer, _ = update_offer(db, get_item(db, Probe, id), request.app.state.settings)
    return offer


@router.post("/probes/{id}/update", status_code=201)
def start_probe_update(
    id: uuid.UUID, request: Request, user=Depends(require_operator), db=Depends(get_db)
):
    probe = active_item(db, Probe, id)
    offer, available = update_offer(db, probe, request.app.state.settings)
    if offer["reason"]:
        raise HTTPException(409, offer["message"])
    item = ProbeCommand(
        probe_id=probe.id,
        command=CommandType.OTA_UPDATE,
        payload={
            "assignment_id": str(probe.assignment_id),
            "version": available["version"],
            "manifest": available["manifest"],
            "signature": available["signature"],
        },
    )
    db.add(item)
    db.flush()
    audit(
        db,
        user.username,
        "probe.update",
        item.id,
        {"from": probe.software_version, "to": available["version"]},
    )
    db.commit()
    return {"id": item.id, "version": available["version"]}


@router.get("/probes/{id}/diagnostics")
def probe_diagnostics(id: uuid.UUID, user=Depends(require_operator), db=Depends(get_db)):
    """What an operator needs to find a fault: test stages per camera and recent silences."""
    probe = get_item(db, Probe, id)
    cameras = []
    if probe.location_id:
        devices = db.scalars(
            select(Device)
            .where(
                Device.location_id.in_([x.id for x in served_locations(db, probe)]),
                Device.archived_at.is_(None),
                Device.is_active,
            )
            .order_by(Device.name, Device.id)
        )
        for device in devices:
            test = db.scalar(
                select(TestLog)
                .where(TestLog.device_id == device.id)
                .order_by(TestLog.tested_at.desc())
                .limit(1)
            )
            last = None
            if test:
                stages = {key: getattr(test, key) for key, _label in STAGES}
                last = {**public(test, "outcome", "tested_at", "latency_ms"), **stages}
            cameras.append(
                {
                    **public(device, "id", "name", "ip_address", "rtsp_port", "location_id"),
                    "last": last,
                    "hint": camera_hint(last, device.rtsp_port),
                }
            )
    outages = db.scalars(
        select(ProbeOutage)
        .where(ProbeOutage.probe_id == id)
        .order_by(ProbeOutage.started_at.desc())
        .limit(10)
    )
    pem = db.scalar(select(ProbeInvitation.certificate_pem).where(ProbeInvitation.probe_id == id))
    until = x509.load_pem_x509_certificate(pem.encode()).not_valid_after_utc if pem else None
    return {
        "certificate_until": until,
        "cameras": cameras,
        "outages": [public(x, "started_at", "ended_at") for x in outages],
    }


@router.get("/probes/{id}/screen")
def probe_screen(
    id: uuid.UUID, request: Request, user=Depends(require_operator), db=Depends(get_db)
):
    """The probe's own screen. Asking keeps it coming for a few more seconds."""
    probe = get_item(db, Probe, id)
    if probe.archived_at:
        raise HTTPException(409, "Obiekt jest zarchiwizowany")
    link = (probe.system_health or {}).get("link") or {}
    supported = "screen" in link.get("capabilities", [])
    picture = request.app.state.probe_screens.look(probe.id) if supported else None
    return {
        "supported": supported,
        "received_at": picture and picture["received_at"],
        "lines": picture["lines"] if picture else [],
    }


@router.get("/probes/{id}/load/live")
def probe_live_load(
    id: uuid.UUID, request: Request, user=Depends(require_operator), db=Depends(get_db)
):
    """Readings every 2 s while asked (probe 1.9.0). Asking keeps them coming a little longer."""
    probe = get_item(db, Probe, id)
    if probe.archived_at:
        raise HTTPException(409, "Obiekt jest zarchiwizowany")
    link = (probe.system_health or {}).get("link") or {}
    supported = "load_live" in link.get("capabilities", [])
    readings = request.app.state.probe_loads.look(probe.id) if supported else []
    return {"supported": supported, "online": probe.status == "online", "readings": readings}


@router.get("/system/load/live")
def central_live_load(request: Request, user=Depends(require_operator)):
    """The central's own server, a reading every 5 s for the last 20 minutes."""
    return {"readings": request.app.state.central_load.live()}


@router.get("/system/load")
def central_load_history(hours: int = 24, user=Depends(require_operator), db=Depends(get_db)):
    hours = max(1, min(hours, 24 * live_load.KEEP_DAYS))
    rows = db.scalars(
        select(CentralLoad)
        .where(CentralLoad.started_at >= utc_now() - timedelta(hours=hours))
        .order_by(CentralLoad.started_at)
    )
    return {"series": live_load.central_series(rows)}


@router.get("/events")
def events(user=Depends(require_operator), db=Depends(get_db)):
    return [
        public(x, "id", "occurred_at", "actor", "action", "target_id")
        for x in db.scalars(select(AuditEvent).order_by(AuditEvent.id.desc()).limit(100))
    ]


@router.get("/operators")
def operators(user=Depends(require_operator), db=Depends(get_db)):
    return [
        {"username": x.username}
        for x in db.scalars(select(Operator).where(Operator.active.is_(True)))
    ]


@router.post("/devices/{id}/test", status_code=201)
def test_device(id: uuid.UUID, user=Depends(require_member), db=Depends(get_db)):
    device = get_item(db, Device, id)
    check_location(db, user, device.location_id)
    command = queue_test(db, device, user.username)
    db.commit()
    return {"id": command.id}


def queue_test(db, device, actor):
    """Ask the location's probe to test one camera now (panel and Telegram)."""
    id = device.id
    if device.archived_at or not device.is_active:
        raise HTTPException(409, "Kamera nie jest monitorowana")
    probe = db.scalar(
        select(Probe)
        .where(
            serves(device.location_id),
            Probe.is_primary.is_(True),
            Probe.archived_at.is_(None),
            Probe.token_revoked.is_(False),
        )
        .with_for_update()
    )
    if probe is None:
        raise HTTPException(409, "Lokalizacja nie ma aktywnej sondy")
    payload = {"device_ids": [str(id)]}
    if probe.identity_version == 2:
        if not probe.activated_at or probe.draining_at or probe.status == ProbeStatus.CONFLICT:
            raise HTTPException(409, "Lokalizacja nie ma aktywnej sondy")
        payload["assignment_id"] = str(probe.assignment_id)
    command = ProbeCommand(probe_id=probe.id, command=CommandType.RUN_TESTS, payload=payload)
    db.add(command)
    db.flush()
    audit(db, actor, "device.test", id)
    return command


@router.post("/maintenance/{id}/cancel")
def cancel_maintenance(id: uuid.UUID, user=Depends(require_operator), db=Depends(get_db)):
    window = get_item(db, MaintenanceWindow, id, lock=True)
    end_maintenance(db, window, user.username)
    db.commit()
    return {"id": id}


def end_maintenance(db, window, actor):
    """Stop a service break now (panel and Telegram)."""
    id = window.id
    now = utc_now()
    if window.ends_at <= now:
        raise HTTPException(409, "Zakończonego serwisu nie można zmienić")
    if not window.cancelled_at:
        window.cancelled_at = now
        location_id = window.location_id or db.get(Device, window.device_id).location_id
        get_item(db, Location, location_id, lock=True).config_version += 1
        scope_id = window.device_id or location_id
        scope = "device_id" if window.device_id else "location_id"
        publish(
            db,
            "maintenance.cancelled.v1",
            str(scope_id),
            {scope: str(scope_id)},
        )
    audit(db, actor, "maintenance.cancel", id)


@router.post("/{kind}/{id}/archive")
def archive(kind: str, id: uuid.UUID, user=Depends(require_operator), db=Depends(get_db)):
    model = {
        "organizations": Organization,
        "locations": Location,
        "devices": Device,
        "probes": Probe,
    }.get(kind)
    if not model:
        raise HTTPException(404)
    if model is Device:
        existing = db.get(Device, id)
        if existing is None:
            raise HTTPException(404, "Nie znaleziono urządzenia")
        active_item(db, Location, existing.location_id)
    item = active_item(db, model, id)
    if (
        model is Probe
        and item.identity_version == 2
        and item.activated_at
        and not item.token_revoked
        and (not item.drained_at or utc_now() - item.drained_at > timedelta(minutes=3))
    ):
        raise HTTPException(
            409,
            "Wstrzymaj sondę i poczekaj na kolejkę. Przy utraconej sondzie unieważnij certyfikat.",
        )
    if model is Organization and db.scalar(
        select(Location.id)
        .where(Location.organization_id == id, Location.archived_at.is_(None))
        .limit(1)
    ):
        raise HTTPException(409, "Najpierw zarchiwizuj lokalizacje")
    if model is Location:
        if (
            db.scalar(
                select(Device.id)
                .where(Device.location_id == id, Device.archived_at.is_(None))
                .limit(1)
            )
            or db.scalar(select(Probe.id).where(serves(id), Probe.archived_at.is_(None)).limit(1))
            or db.scalar(
                select(Recorder.id)
                .where(Recorder.location_id == id, Recorder.archived_at.is_(None))
                .limit(1)
            )
        ):
            raise HTTPException(409, "Najpierw zarchiwizuj urządzenia i odłącz sondę")
    item.archived_at = utc_now()
    publish(
        db,
        "inventory.archived.v1",
        str(id),
        {"kind": kind, "id": str(id), "at": item.archived_at.isoformat()},
    )
    if model is Device:
        item.is_active = False
        location = db.get(Location, item.location_id)
        location.config_version += 1
        revise_policy(db, item, location.scan_interval_s)
    if model is Probe:
        if item.assignment_id:
            db.get(ProbeAssignmentPeriod, item.assignment_id).closed_at = item.archived_at
        release_locations(db, item, now=item.archived_at)
        item.token_revoked = True
        item.status = ProbeStatus.REVOKED
        item.is_primary = False
    audit(db, user.username, kind + ".archive", id)
    db.commit()
    return {"id": id}


@router.get("/probes/{id}/delivery")
def probe_delivery(
    id: uuid.UUID, hours: int = 24, user=Depends(require_operator), db=Depends(get_db)
):
    """How late results reach the central: measurement time to receipt, in seconds."""
    probe = db.get(Probe, id)
    if not probe:
        raise HTTPException(404, "Nie znaleziono sondy")
    since = utc_now() - timedelta(hours=min(max(hours, 1), 168))
    rows = db.execute(
        select(TestLog.tested_at, TestLog.received_at)
        .where(TestLog.probe_id == id, TestLog.received_at >= since)
        .order_by(TestLog.received_at.desc())
        .limit(20000)
    ).all()
    lags = sorted(max(0.0, (received - tested).total_seconds()) for tested, received in rows)

    def pick(share):
        return round(lags[min(len(lags) - 1, int(share * len(lags)))], 1) if lags else None

    health = probe.system_health or {}
    return {
        "hours": min(max(hours, 1), 168),
        "results": len(lags),
        "lag_s": {"p50": pick(0.5), "p95": pick(0.95), "max": pick(1.0)},
        "late_over_60s": sum(x > 60 for x in lags),
        "link": health.get("link"),
        "last_delivery": health.get("delivery"),
    }
