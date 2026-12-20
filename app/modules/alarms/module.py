from pathlib import Path

from sqlalchemy import func, select

from app.kernel.contracts import Job, Module
from app.modules.alarms import picture
from app.modules.alarms.api import router
from app.modules.alarms.models import Incident
from app.modules.alarms.service import archived, observed, recorder_observed, sweep
from app.modules.alarms.settings import AlarmSettings


def dashboard(db, locations=None):
    query = select(func.count()).select_from(Incident).where(Incident.closed_at.is_(None))
    if locations is not None:
        query = query.where(Incident.location_id.in_(locations))
    return {"incidents": db.scalar(query)}


module = Module(
    id="alarms",
    name="Awarie i obsługa serwisowa",
    routers=(router,),
    handlers={
        "device.observed.v1": observed,
        "recorder.observed.v1": recorder_observed,
        "inventory.archived.v1": archived,
        "device.image_changed.v1": picture.changed,
    },
    jobs=(Job("sweep", 10, sweep),),
    dashboard=dashboard,
    settings_type=AlarmSettings,
    assets=Path(__file__).parent / "static",
    ui_entry="index.js",
)
