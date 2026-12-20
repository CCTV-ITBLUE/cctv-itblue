"""The daily e-mail summary: once a day at 7:00 for everyone who chose it.

Only the person's own locations and the kinds they want. Short breaks below their threshold,
which never came as alarms, are counted here.
"""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select

from app.kernel.events import publish
from app.kernel.models import Location, Operator, utc_now
from app.modules.alarms.models import Incident
from app.modules.alarms.service import CAUSES
from app.modules.notifications.models import NotificationPreference, NotificationTarget
from app.modules.notifications.preferences import MORNING
from app.modules.notifications.service import owner_scope

TOPIC = "notification.daily.v1"
LISTED = 40


def wanted(prefs, incident):
    if incident.recorder_id:
        return prefs.recorder_alarms
    if incident.device_id:
        return prefs.camera_alarms
    return True  # probe and whole-location outages are always listed


def lasted(seconds):
    minutes = max(1, round(seconds / 60))
    return f"{minutes} min" if minutes < 120 else f"{minutes / 60:.1f} godz.".replace(".", ",")


def summary(db, person, prefs, now):
    """(title, short, body) for the last 24 hours."""
    allowed = owner_scope(db, person)
    if prefs.location_ids is not None:
        allowed = set(prefs.location_ids) if allowed is None else allowed & set(prefs.location_ids)
    since = now - timedelta(days=1)
    names = {str(x.id): x.name for x in db.scalars(select(Location))}
    tz = ZoneInfo(prefs.timezone_name)
    rows = [
        x
        for x in db.scalars(
            select(Incident)
            .where((Incident.closed_at.is_(None)) | (Incident.closed_at >= since))
            .order_by(Incident.opened_at)
        )
        if (allowed is None or str(x.location_id) in allowed)
        and wanted(prefs, x)
        and x.cause.value != "drill"  # a test, not an outage
    ]
    outages, short, still = [], 0, 0
    for incident in rows:
        seconds = ((incident.closed_at or now) - incident.opened_at).total_seconds()
        if incident.closed_at and prefs.delay_s and seconds < prefs.delay_s:
            short += 1
            continue
        still += incident.closed_at is None
        start = incident.opened_at.astimezone(tz).strftime("%d.%m %H:%M")
        end = incident.closed_at.astimezone(tz).strftime("%H:%M") if incident.closed_at else "trwa"
        outages.append(
            f"• {names.get(str(incident.location_id), '?')}: "
            f"{CAUSES.get(incident.cause.value, incident.cause.value)}, {start}–{end} "
            f"({lasted(seconds)})"
        )
    day = now.astimezone(tz).strftime("%d.%m.%Y")
    if not outages and not short:
        short_text = "Bez awarii w ciągu ostatniej doby."
    else:
        parts = [f"awarie: {len(outages)}"] + ([f"trwa nadal: {still}"] if still else [])
        if short:
            parts.append(f"krótkie przerwy: {short}")
        short_text = "Ostatnia doba — " + ", ".join(parts) + "."
    body = [short_text, *outages[:LISTED]]
    if len(outages) > LISTED:
        body.append(f"… i jeszcze {len(outages) - LISTED}. Pełna lista w panelu.")
    if short:
        body.append(f"Krótkie przerwy (poniżej {prefs.delay_s // 60} min), bez alarmów: {short}.")
    return f"IT-BLUE CCTV — podsumowanie dnia {day}", short_text, "\n".join(body)


def send_daily(context):
    now = utc_now()
    with context.sessions() as db:
        for prefs in db.scalars(
            select(NotificationPreference)
            .where(NotificationPreference.email_mode == "daily")
            .with_for_update(skip_locked=True)
        ):
            person = db.get(Operator, prefs.operator_id)
            if not person or not person.active:
                continue
            tz = ZoneInfo(prefs.timezone_name)
            local = now.astimezone(tz)
            if local.time() < MORNING or prefs.summary_sent_on == local.date():
                continue
            if local - datetime.combine(local.date(), MORNING, tz) > timedelta(hours=3):
                # The central was off at 7:00: a late summary of "yesterday" is no use.
                prefs.summary_sent_on = local.date()
                continue
            title, short, body = summary(db, person, prefs, now)
            for target in db.scalars(
                select(NotificationTarget).where(
                    NotificationTarget.owner_id == person.id,
                    NotificationTarget.channel == "email",
                    NotificationTarget.enabled.is_(True),
                )
            ):
                publish(
                    db,
                    TOPIC,
                    str(person.id),
                    {"target_id": str(target.id), "title": title, "short": short, "body": body},
                )
            prefs.summary_sent_on = local.date()
        db.commit()
