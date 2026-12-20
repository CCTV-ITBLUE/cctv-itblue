import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import Field
from sqlalchemy import case, func, select

from app.kernel.admin import get_item
from app.kernel.database import get_db
from app.kernel.models import Device, Location, Operator, Organization, Recorder
from app.kernel.schemas import ApiModel
from app.kernel.security import check_location, require_member, require_operator, visible_locations
from app.kernel.services import audit
from app.modules.alarms import service
from app.modules.alarms.models import Incident, IncidentNote, LocationAlarmSettings
from app.modules.alarms.service import maintenance_until, snapshot
from app.modules.alarms.settings import AlarmSettings

router = APIRouter(prefix="/api/v1", tags=["alarms"])


def view(db, incident):
    data = snapshot(db, incident)
    data.update(
        id=str(incident.id),
        probe_id=str(incident.probe_id) if incident.probe_id else None,
        acknowledged_at=incident.acknowledged_at,
        acknowledged_by=incident.acknowledged_by,
        assigned_to=incident.assigned_to,
        muted_until=incident.muted_until,
        reminder_count=incident.reminder_count,
        maintenance_until=maintenance_until(db, incident.device_id) if incident.device_id else None,
    )
    return data


@router.get("/incidents")
def incidents(
    response: Response,
    state: str = "all",
    location_id: uuid.UUID | None = None,
    severity: str | None = None,
    q: str = Query(default="", max_length=200),
    limit: int = Query(default=200, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
    user=Depends(require_member),
    db=Depends(get_db),
):
    if state not in {"all", "open", "closed", "unacknowledged"}:
        raise HTTPException(422, "Nieprawidłowy filtr incydentów")
    query = (
        select(Incident)
        .join(Location, Incident.location_id == Location.id)
        .join(Organization, Location.organization_id == Organization.id)
        .outerjoin(Device, Incident.device_id == Device.id)
        .outerjoin(Recorder, Incident.recorder_id == Recorder.id)
    )
    if state in {"open", "unacknowledged"}:
        query = query.where(Incident.closed_at.is_(None))
    if state == "closed":
        query = query.where(Incident.closed_at.is_not(None))
    if state == "unacknowledged":
        query = query.where(Incident.acknowledged_at.is_(None))
    if location_id:
        query = query.where(Incident.location_id == location_id)
    seen = visible_locations(db, user)
    if seen is not None:
        query = query.where(Incident.location_id.in_(seen))
    if severity:
        query = query.where(Incident.severity == severity)
    if q:
        needle = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        query = query.where(
            Location.name.ilike(needle, escape="\\")
            | Organization.name.ilike(needle, escape="\\")
            | Device.name.ilike(needle, escape="\\")
            | Recorder.name.ilike(needle, escape="\\")
        )
    response.headers["X-Total-Count"] = str(
        db.scalar(select(func.count()).select_from(query.subquery()))
    )
    query = (
        query.order_by(
            case((Incident.closed_at.is_(None), 0), else_=1), Incident.opened_at.desc(), Incident.id
        )
        .offset(offset)
        .limit(limit)
    )
    return [view(db, row) for row in db.scalars(query)]


@router.get("/incidents/{id}")
def detail(id: uuid.UUID, user=Depends(require_member), db=Depends(get_db)):
    incident = get_item(db, Incident, id)
    check_location(db, user, incident.location_id)
    data = view(db, incident)
    location = db.get(Location, incident.location_id)
    organization = db.get(Organization, location.organization_id)
    data.update(
        address=location.address,
        contact_phone=organization.contact_phone,
        contact_email=organization.contact_email,
        notes=[
            {"id": n.id, "actor": n.actor, "body": n.body, "created_at": n.created_at}
            for n in db.scalars(
                select(IncidentNote)
                .where(IncidentNote.incident_id == id)
                .order_by(IncidentNote.id.desc())
                .limit(100)
            )
        ],
    )
    return data


@router.post("/locations/{location_id}/drill", status_code=201)
def drill(location_id: uuid.UUID, user=Depends(require_operator), db=Depends(get_db)):
    """Administrator: send a test alarm of this location to everybody who hears about it."""
    location = get_item(db, Location, location_id)
    if location.archived_at:
        raise HTTPException(409, "Lokalizacja jest zarchiwizowana")
    incident = service.start_drill(db, location, user.username)
    if not incident:
        raise HTTPException(409, "Próba w tej lokalizacji jeszcze trwa. Przyjmij ją albo poczekaj.")
    db.commit()
    return {"id": str(incident.id)}


@router.post("/incidents/{id}/ack")
def acknowledge(id: uuid.UUID, user=Depends(require_member), db=Depends(get_db)):
    incident = get_item(db, Incident, id, lock=True)
    check_location(db, user, incident.location_id)
    if not incident.acknowledged_at:
        service.acknowledge(db, incident, user.username)
        incident.assigned_to = incident.assigned_to or user.username
    db.commit()
    return {"id": id}


class NoteInput(ApiModel):
    body: str = Field(min_length=1, max_length=4000)


@router.post("/incidents/{id}/notes", status_code=201)
def note(id: uuid.UUID, body: NoteInput, user=Depends(require_member), db=Depends(get_db)):
    check_location(db, user, get_item(db, Incident, id).location_id)
    item = IncidentNote(incident_id=id, actor=user.username, body=body.body)
    db.add(item)
    audit(db, user.username, "incident.note", id)
    db.commit()
    return {"id": item.id}


class AssignInput(ApiModel):
    username: str | None = Field(default=None, max_length=100)


@router.put("/incidents/{id}/assignee")
def assign(id: uuid.UUID, body: AssignInput, user=Depends(require_operator), db=Depends(get_db)):
    if body.username and not db.scalar(
        select(Operator).where(Operator.username == body.username, Operator.active.is_(True))
    ):
        raise HTTPException(422, "Nie znaleziono aktywnego operatora")
    get_item(db, Incident, id, lock=True).assigned_to = body.username
    audit(db, user.username, "incident.assign", id)
    db.commit()
    return {"id": id}


@router.get("/locations/{location_id}/alarm-settings")
def alarm_settings(location_id: uuid.UUID, user=Depends(require_operator), db=Depends(get_db)):
    get_item(db, Location, location_id)
    defaults = AlarmSettings()
    overrides = db.get(LocationAlarmSettings, location_id)
    return {
        "location_id": location_id,
        "unknown_samples": overrides.unknown_samples if overrides else None,
        "unknown_after_s": overrides.unknown_after_s if overrides else None,
        "stale_intervals": overrides.stale_intervals if overrides else None,
        "defaults": {
            "unknown_samples": defaults.unknown_samples,
            "unknown_after_s": defaults.unknown_after_s,
            "stale_intervals": defaults.stale_intervals,
        },
    }


class AlarmSettingsInput(ApiModel):
    unknown_samples: int | None = Field(default=None, ge=1, le=100)
    unknown_after_s: int | None = Field(default=None, ge=30)
    stale_intervals: int | None = Field(default=None, ge=2, le=10)


@router.put("/locations/{location_id}/alarm-settings")
def set_alarm_settings(
    location_id: uuid.UUID,
    body: AlarmSettingsInput,
    user=Depends(require_operator),
    db=Depends(get_db),
):
    get_item(db, Location, location_id)
    overrides = db.get(LocationAlarmSettings, location_id)
    if overrides is None:
        overrides = LocationAlarmSettings(location_id=location_id)
        db.add(overrides)
    overrides.unknown_samples = body.unknown_samples
    overrides.unknown_after_s = body.unknown_after_s
    overrides.stale_intervals = body.stale_intervals
    audit(db, user.username, "alarm_settings.update", location_id)
    db.commit()
    return {"location_id": location_id}


class MuteInput(ApiModel):
    minutes: int = Field(ge=0, le=10080)


@router.post("/incidents/{id}/mute")
def mute(id: uuid.UUID, body: MuteInput, user=Depends(require_member), db=Depends(get_db)):
    item = get_item(db, Incident, id, lock=True)
    check_location(db, user, item.location_id)
    service.mute(db, item, body.minutes, user.username)
    db.commit()
    return {"id": id}
