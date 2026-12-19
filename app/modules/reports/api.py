import uuid
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select

from app.kernel.admin import get_item
from app.kernel.database import get_db
from app.kernel.models import Device, Location, Organization
from app.kernel.security import check_location, require_member
from app.modules.reports.service import compute_sla

router = APIRouter(prefix="/api/v1", tags=["reports"])


@router.get("/reports")
def reports(
    location_id: uuid.UUID,
    start: date,
    end: date,
    user=Depends(require_member),
    db=Depends(get_db),
):
    if end < start or (end - start).days > 365:
        raise HTTPException(422, "Zakres: od 1 do 366 dni")
    location = get_item(db, Location, location_id)
    check_location(db, user, location.id)
    tz = ZoneInfo(location.timezone_name)
    a = datetime.combine(start, time.min, tzinfo=tz).astimezone(UTC)
    b = datetime.combine(end + timedelta(days=1), time.min, tzinfo=tz).astimezone(UTC)
    rows = [
        compute_sla(db, d, a, b)
        for d in db.scalars(select(Device).where(Device.location_id == location_id))
    ]
    org = db.get(Organization, location.organization_id)
    target = float(org.sla_uptime_target or 0)
    for row in rows:
        row["meets_target"] = (
            row["uptime_percent"] >= target if row["uptime_percent"] is not None else None
        )
    return {
        "sla_target": target,
        "location": location.name,
        "timezone": location.timezone_name,
        "start": start,
        "end": end,
        "method": (
            "Próbki z zakończonych przedziałów; brak danych obniża SLA. "
            "Nakładający się serwis wyłącza całą próbkę. "
            "Czas awarii jest szacowany z interwału testów."
        ),
        "devices": rows,
    }
