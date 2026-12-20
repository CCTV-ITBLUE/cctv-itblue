"""Each person's own settings: which channels, which alarms, how often, and when to keep quiet.

No saved row means today's behaviour, so nobody's notifications change until they save.
One rule (`verdict`) decides both the real sending and the "you would have got N" preview.
"""

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select

from app.kernel.models import Operator, utc_now
from app.modules.notifications.models import (
    NotificationDelivery,
    NotificationEvent,
    NotificationPreference,
    NotificationTarget,
)

SYSTEM_KINDS = {"backup_ok", "backup_failed", "logins", "load_high", "load_ok"}
ALARM_KINDS = {"opened", "reminder", "recovered", "summary"}
REMINDER_CHOICES = (None, 0, 1800, 3600, 14400)
DELAY_CHOICES = (0, 300, 900)
MORNING = time(7, 0)

# Picture alarms that may mean sabotage (picture watching, central 1.17.0).
TAMPER = {"image_covered", "image_moved"}


def defaults(operator_id=None):
    """Today's behaviour: everything, on every channel, the central's reminders, no quiet."""
    return NotificationPreference(
        operator_id=operator_id,
        telegram_on=True,
        push_on=True,
        email_mode="live",
        site_alarms=True,
        camera_alarms=True,
        recorder_alarms=True,
        recoveries=True,
        system=True,
        reminder_every_s=None,
        delay_s=0,
        quiet_on=False,
        quiet_from=1320,
        quiet_until=420,
        timezone_name="Europe/Warsaw",
        paused_until=None,
        location_ids=None,
    )


def preferences(db, operator_id):
    return db.get(NotificationPreference, operator_id) or defaults(operator_id)


def category(event):
    """What the message is about: system, recorder, camera or site (the probe or a location)."""
    if event.kind in SYSTEM_KINDS:
        return "system"
    p = event.payload
    if p.get("recorder_id"):
        return "recorder"
    if p.get("device_id"):
        return "camera"
    return "site"


def quiet_now(prefs, at):
    if not prefs.quiet_on or prefs.quiet_from == prefs.quiet_until:
        return False
    local = at.astimezone(ZoneInfo(prefs.timezone_name))
    minute = local.hour * 60 + local.minute
    start, end = prefs.quiet_from, prefs.quiet_until
    return start <= minute < end if start < end else minute >= start or minute < end


def quiet_end(prefs, at):
    """The next moment the quiet hours end, after `at`."""
    tz = ZoneInfo(prefs.timezone_name)
    local = at.astimezone(tz)
    end = time(prefs.quiet_until // 60, prefs.quiet_until % 60)
    moment = datetime.combine(local.date(), end, tz)
    if moment <= local:
        moment += timedelta(days=1)
    return moment


def next_morning(prefs, at):
    """For "do rana": the end of the quiet hours if set, otherwise 7:00."""
    tz = ZoneInfo(prefs.timezone_name)
    local = at.astimezone(tz)
    end = time(prefs.quiet_until // 60, prefs.quiet_until % 60) if prefs.quiet_on else MORNING
    moment = datetime.combine(local.date(), end, tz)
    if moment <= local:
        moment += timedelta(days=1)
    return moment


def channel_on(prefs, channel, kind):
    if kind == "daily":
        return channel == "email" and prefs.email_mode == "daily"
    if channel == "telegram":
        return prefs.telegram_on
    if channel == "webpush":
        return prefs.push_on
    if channel == "email":
        return prefs.email_mode == "live"
    return True


REMINDER_SLACK_S = 900  # the central may pull a reminder up to 15 minutes early


def verdict(prefs, role, channel, event, kind, incident, at, last_told=None, heard=False):
    """("send", None), ("cancel", code) or ("wait", until) for one message to one person.

    kind: as judged so far ("summary" is a recovery whose alarm was never sent).
    last_told: when this person last heard about this incident (for reminder spacing).
    heard: this person was told about the outage, so they hear about its end too.
    """
    if kind in {"test", "trial"}:  # asked for by the person themself: always, at once
        return "send", None
    if not channel_on(prefs, channel, kind):
        return "cancel", "preference_channel"
    if kind == "daily":
        return "send", None
    what = category(event)
    # Somebody covering or turning a camera may be doing harm right now: it never waits.
    tamper = event.payload.get("cause") in TAMPER and kind in {"opened", "reminder"}
    # An administrator always hears about probes and whole locations, whatever else is set.
    guard = role == "admin" and (what == "site" or tamper)
    if guard and kind in {"opened", "reminder"}:
        return "send", None
    wanted = {
        "system": prefs.system,
        "recorder": prefs.recorder_alarms,
        "camera": prefs.camera_alarms,
        "site": prefs.site_alarms or guard,
    }[what]
    if kind == "recovered":
        wanted = prefs.recoveries and (wanted or heard)
    if not wanted:
        return "cancel", "preference_kind"
    place = event.payload.get("location_id")
    narrowed = prefs.location_ids is not None and not guard
    if narrowed and place and not heard and place not in prefs.location_ids:
        return "cancel", "preference_place"
    if prefs.paused_until and prefs.paused_until > at:
        return "wait", prefs.paused_until
    if kind == "reminder":
        if prefs.reminder_every_s == 0:
            return "cancel", "preference_reminder"
        if prefs.reminder_every_s and last_told:
            gap = (at - last_told).total_seconds()
            slack = min(REMINDER_SLACK_S, prefs.reminder_every_s // 4)
            if gap < prefs.reminder_every_s - slack:
                return "cancel", "preference_reminder"
    if incident is not None and prefs.delay_s and not tamper:
        lasted = ((incident.closed_at or at) - incident.opened_at).total_seconds()
        if kind == "opened" and not incident.closed_at and lasted < prefs.delay_s:
            return "wait", incident.opened_at + timedelta(seconds=prefs.delay_s)
        if kind == "summary" and lasted < prefs.delay_s:
            return "cancel", "short_break"  # in the panel and the daily summary only
    urgent = (what == "site" and kind in {"opened", "reminder"}) or tamper
    if quiet_now(prefs, at) and not urgent:
        return "wait", quiet_end(prefs, at)
    return "send", None


def last_told(db, target_id, incident_id):
    """When this recipient last got the alarm or a reminder about this incident."""
    rows = db.execute(
        select(NotificationDelivery.accepted_at, NotificationEvent.payload)
        .join(NotificationEvent, NotificationDelivery.event_id == NotificationEvent.id)
        .where(
            NotificationDelivery.target_id == target_id,
            NotificationDelivery.status == "sent",
            NotificationEvent.kind.in_(["opened", "reminder"]),
        )
        .order_by(NotificationDelivery.accepted_at.desc())
        .limit(200)
    )
    for accepted, payload in rows:
        if payload.get("incident_id") == incident_id and accepted:
            return accepted
    return None


def newer_news(db, target_id, event):
    """A later reminder, or this person's alarm still waiting, about the same incident."""
    incident_id = event.payload.get("incident_id")
    for other, kind, payload in db.execute(
        select(NotificationEvent.id, NotificationEvent.kind, NotificationEvent.payload)
        .join(NotificationDelivery, NotificationDelivery.event_id == NotificationEvent.id)
        .where(
            NotificationDelivery.target_id == target_id,
            NotificationDelivery.status.in_(["pending", "retry"]),
            NotificationEvent.kind.in_(["opened", "reminder"]),
            NotificationEvent.id != event.id,
        )
        .limit(500)
    ):
        if payload.get("incident_id") != incident_id:
            continue
        if kind == "opened" or other > event.id:
            return True
    return False


def personal(db, owner, target, event, kind, incident, now):
    """The person's own settings for a due message; None when they allow it now."""
    if owner is None:
        return None  # A recipient of no account (from the server's configuration).
    if kind == "reminder" and newer_news(db, target.id, event):
        # After quiet hours or a pause only the latest reminder goes, or the held alarm itself.
        return "cancel", "superseded"
    prefs = preferences(db, owner.id)
    heard = kind == "recovered"  # judge() turns an unheard recovery into "summary"
    told = (
        last_told(db, target.id, event.payload.get("incident_id"))
        if kind == "reminder" and prefs.reminder_every_s
        else None
    )
    decision, value = verdict(
        prefs, owner.role, target.channel, event, kind, incident, now, told, heard
    )
    return None if decision == "send" else (decision, value)


def admins_hear_sites(db, changed=None):
    """At least one administrator still gets probe and whole-location alarms somewhere.

    changed: a NotificationPreference about to be saved, taking the place of the stored one.
    """
    for admin in db.scalars(
        select(Operator).where(Operator.role == "admin", Operator.active.is_(True))
    ):
        prefs = changed if changed and changed.operator_id == admin.id else None
        prefs = prefs or preferences(db, admin.id)
        for target in db.scalars(
            select(NotificationTarget).where(
                NotificationTarget.owner_id == admin.id, NotificationTarget.enabled.is_(True)
            )
        ):
            if channel_on(prefs, target.channel, "opened"):
                return True
    return False


def pause_person(db, operator_id, minutes, now):
    """minutes: a number, None for "until the morning", 0 to resume. Returns the end or None."""
    prefs = db.get(NotificationPreference, operator_id) or defaults(operator_id)
    if minutes == 0:
        prefs.paused_until = None
    elif minutes is None:
        prefs.paused_until = next_morning(prefs, now)
    else:
        prefs.paused_until = now + timedelta(minutes=minutes)
    prefs.updated_at = utc_now()
    db.add(prefs)
    return prefs.paused_until
