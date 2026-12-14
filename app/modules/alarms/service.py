"""Alarm projection. Uses kernel facts; never calls or changes probe authentication."""

import uuid
from datetime import datetime, timedelta

from sqlalchemy import select

from app.kernel.events import publish
from app.kernel.models import (
    Device,
    KernelEvent,
    Location,
    MaintenanceWindow,
    Organization,
    Probe,
    utc_now,
)
from app.kernel.services import audit, silence_limit
from app.kernel.services import check_stale_probes as kernel_stale_probes
from app.modules.alarms.models import AlarmState, Incident, IncidentCause, LocationAlarmSettings

CAUSES = {
    "device_offline": "Kamera nie odpowiada",
    "auth_error": "Odrzucone logowanie RTSP",
    "stream_error": "Nie udało się odebrać obrazu",
    "probe_offline": "Utrata kontaktu z sondą",
    "unknown": "Nie można potwierdzić działania kamery",
    "data_stale": "Brak świeżych pomiarów",
    "probe_conflict": "Konflikt tożsamości sondy",
    "probe_never_seen": "Sonda nie rozpoczęła pracy",
    "probe_health": "Problem działania sondy",
}


def alarm_timing(db, location_id, cfg):
    """Resolve per-location alarm timing, falling back to the installation-wide ALARM_* defaults."""
    overrides = db.get(LocationAlarmSettings, location_id)
    return {
        "unknown_samples": (overrides and overrides.unknown_samples) or cfg.unknown_samples,
        "unknown_after_s": (overrides and overrides.unknown_after_s) or cfg.unknown_after_s,
        "stale_intervals": (overrides and overrides.stale_intervals) or cfg.stale_intervals,
    }


def maintenance_until(db, device_id, now=None, *, location_id=None):
    now = now or utc_now()
    if device_id is not None:
        if location_id is None:
            location_id = select(Device.location_id).where(Device.id == device_id).scalar_subquery()
        scope = MaintenanceWindow.covers_device(device_id, location_id)
    elif location_id is not None:
        scope = MaintenanceWindow.location_id == location_id
    else:
        return None
    ends = [
        min(w.ends_at, w.cancelled_at or w.ends_at)
        for w in db.scalars(
            select(MaintenanceWindow).where(
                scope,
                MaintenanceWindow.starts_at <= now,
                MaintenanceWindow.ends_at > now,
            )
        )
        if not w.cancelled_at or w.cancelled_at > now
    ]
    return max(ends, default=None)


def snapshot(db, incident):
    location = db.get(Location, incident.location_id)
    organization = db.get(Organization, location.organization_id)
    device = db.get(Device, incident.device_id) if incident.device_id else None
    probe = db.get(Probe, incident.probe_id) if incident.probe_id else None
    return {
        "incident_id": str(incident.id),
        "organization": organization.name,
        "location": location.name,
        "location_id": str(location.id),
        "device_id": str(device.id) if device else None,
        "device": device.name if device else None,
        "probe": probe.name if probe else None,
        "cause": incident.cause.value,
        "description": CAUSES[incident.cause.value],
        "opened_at": incident.opened_at.isoformat(),
        "timezone": location.timezone_name,
        "severity": incident.severity,
        "detail": incident.detail,
        "last_success_at": device.last_success_at.isoformat()
        if device and device.last_success_at
        else None,
        "last_tested_at": device.last_tested_at.isoformat()
        if device and device.last_tested_at
        else None,
        "device_status": device.status.value if device else None,
        "data_stale": bool(
            device
            and (
                not device.last_tested_at
                or (utc_now() - device.last_tested_at).total_seconds()
                > 2 * (device.scan_interval_s or location.scan_interval_s)
            )
        ),
        "closed_at": incident.closed_at.isoformat() if incident.closed_at else None,
        "closed_kind": incident.closed_kind,
        "path": f"/#/incidents/{incident.id}",
    }


def acknowledge(db, incident, actor):
    """Somebody is on it: reminders stop. The panel and the Telegram bot share this."""
    incident.acknowledged_at = utc_now()
    incident.acknowledged_by = actor
    audit(db, actor, "incident.ack", incident.id)


def mute(db, incident, minutes, actor):
    incident.muted_until = utc_now() + timedelta(minutes=minutes) if minutes else None
    if not minutes:
        publish(db, "alarm.resumed.v1", str(incident.id), {"incident_id": str(incident.id)})
    audit(db, actor, "incident.mute", incident.id, {"minutes": minutes})


def close(db, incident, now, kind="recovered"):
    if incident.closed_at:
        return
    incident.closed_at = max(incident.opened_at, now)
    incident.closed_kind = kind
    incident.last_observed_at = max(incident.last_observed_at, now)
    publish(db, "alarm.closed.v1", str(incident.id), snapshot(db, incident))


def open_alarm(db, location_id, cause, now, device_id=None, probe_id=None, detail=None):
    selector = (
        Incident.device_id == device_id
        if device_id
        else ((Incident.probe_id == probe_id) & Incident.device_id.is_(None))
    )
    incident = db.scalar(
        select(Incident).where(selector, Incident.cause == cause, Incident.closed_at.is_(None))
    )
    if incident:
        incident.last_observed_at = max(incident.last_observed_at, now)
        incident.detail = detail or incident.detail
        return incident
    incident = Incident(
        location_id=location_id,
        device_id=device_id,
        probe_id=probe_id,
        cause=cause,
        opened_at=now,
        last_observed_at=now,
        detail=detail,
        severity="warning" if cause == IncidentCause.PROBE_HEALTH else "critical",
    )
    db.add(incident)
    db.flush()
    publish(db, "alarm.opened.v1", str(incident.id), snapshot(db, incident))
    return incident


def observed(db, event, context):
    data = event.payload
    device = db.get(Device, uuid.UUID(data["device_id"]))
    if not device or device.archived_at or not device.is_active:
        return
    at = datetime.fromisoformat(data["tested_at"])
    state = db.get(AlarmState, device.id)
    if state is None:
        state = AlarmState(device_id=device.id, unknown_count=0)
        db.add(state)
    if state.last_event_at and at <= state.last_event_at:
        return
    state.last_event_at = at
    if maintenance_until(db, device.id, at, location_id=device.location_id):
        return
    cfg = context.config()
    timing = alarm_timing(db, device.location_id, cfg)
    outcome = data["outcome"]
    if outcome == "unknown":
        state.unknown_count += 1
        state.unknown_since = state.unknown_since or at
        if (
            state.unknown_count < timing["unknown_samples"]
            and (at - state.unknown_since).total_seconds() < timing["unknown_after_s"]
        ):
            return
    else:
        state.unknown_count = 0
        state.unknown_since = None
    cause = {
        "offline": IncidentCause.DEVICE_OFFLINE,
        "auth_error": IncidentCause.AUTH_ERROR,
        "stream_error": IncidentCause.STREAM_ERROR,
        "unknown": IncidentCause.UNKNOWN,
    }.get(outcome)
    for incident in db.scalars(
        select(Incident).where(Incident.device_id == device.id, Incident.closed_at.is_(None))
    ):
        if outcome == "online":
            location = db.get(Location, device.location_id)
            max_age = timing["stale_intervals"] * (
                device.scan_interval_s or location.scan_interval_s
            )
            if at >= incident.opened_at and (utc_now() - at).total_seconds() <= max_age:
                close(db, incident, at)
        elif cause and incident.cause != cause and outcome != "unknown":
            close(db, incident, at, "changed")
    if cause:
        open_alarm(db, device.location_id, cause, at, device.id, uuid.UUID(data["probe_id"]))


def archived(db, event, context):
    model = {"devices": Incident.device_id, "probes": Incident.probe_id}.get(event.payload["kind"])
    if model is None:
        return
    at = datetime.fromisoformat(event.payload["at"])
    item_id = uuid.UUID(event.payload["id"])
    query = select(Incident).where(
        model == item_id, Incident.closed_at.is_(None), Incident.opened_at <= at
    )
    if event.payload["kind"] == "probes":
        query = query.where(Incident.device_id.is_(None))
    else:
        state = db.get(AlarmState, item_id)
        if state and (state.last_event_at is None or state.last_event_at <= at):
            state.last_event_at = at
            state.unknown_since = None
            state.unknown_count = 0
    for incident in db.scalars(query):
        close(db, incident, at, "archived")


def check_stale_probes(db, timeout_s, now=None):
    """Mark silent probes and open or close their alarms."""
    now = now or utc_now()
    kernel_stale_probes(db, timeout_s, now)
    db.flush()
    for probe in db.scalars(
        select(Probe).where(
            Probe.archived_at.is_(None),
            Probe.location_id.is_not(None),
            Probe.activated_at.is_not(None),
        )
    ):
        if (
            probe.status == "offline"
            and not probe.token_revoked
            and not maintenance_until(db, None, now, location_id=probe.location_id)
        ):
            # The same limit that marked the probe offline, and never later than now.
            detected_at = min(
                now, probe.last_seen_at + timedelta(seconds=silence_limit(probe, timeout_s))
            )
            service_end = maintenance_until(db, None, detected_at, location_id=probe.location_id)
            open_alarm(
                db,
                probe.location_id,
                IncidentCause.PROBE_OFFLINE,
                max(detected_at, service_end or detected_at),
                probe_id=probe.id,
            )
        if probe.status == "online":
            for incident in db.scalars(
                select(Incident).where(
                    Incident.probe_id == probe.id,
                    Incident.device_id.is_(None),
                    Incident.closed_at.is_(None),
                    Incident.cause.in_(
                        [IncidentCause.PROBE_OFFLINE, IncidentCause.PROBE_NEVER_SEEN]
                    ),
                )
            ):
                close(db, incident, now)


def sweep(context, now=None):
    now = now or utc_now()
    cfg = context.config()
    with context.sessions() as db:
        check_stale_probes(db, context.settings.probe_offline_after_s, now)
        probes = list(db.scalars(select(Probe).where(Probe.archived_at.is_(None))))
        by_location = {p.location_id: p for p in probes if p.location_id and p.is_primary}
        for probe in probes:
            if not probe.location_id or maintenance_until(
                db, None, now, location_id=probe.location_id
            ):
                continue
            conditions = {
                IncidentCause.PROBE_CONFLICT: probe.status == "conflict",
                IncidentCause.PROBE_NEVER_SEEN: probe.activated_at is not None
                and not probe.last_seen_at
                and not probe.token_revoked
                and (now - probe.created_at).total_seconds() > cfg.first_probe_grace_s,
            }
            health = probe.system_health or {}
            issues = []
            if health.get("clock_ok") is False:
                issues.append("clock_skew")
            if health.get("disk_free_mb") is not None and health["disk_free_mb"] < cfg.min_disk_mb:
                issues.append("disk_low")
            if health.get("queue_pending", 0) > cfg.max_queue:
                issues.append("queue_backlog")
            if health.get("queue_rejected", 0):
                issues.append("queue_quarantine")
            if health.get("queue_full"):
                issues.append("queue_full")
            if health.get("cycle_overdue"):
                issues.append("cycle_overdue")
            if health.get("cpu_temp_c") is not None and health["cpu_temp_c"] >= 80:
                issues.append("cpu_hot")
            conditions[IncidentCause.PROBE_HEALTH] = bool(issues) and probe.status == "online"
            for cause, active in conditions.items():
                if active:
                    open_alarm(
                        db,
                        probe.location_id,
                        cause,
                        now,
                        probe_id=probe.id,
                        detail=",".join(issues) if cause == IncidentCause.PROBE_HEALTH else None,
                    )
                else:
                    for incident in db.scalars(
                        select(Incident).where(
                            Incident.probe_id == probe.id,
                            Incident.device_id.is_(None),
                            Incident.cause == cause,
                            Incident.closed_at.is_(None),
                        )
                    ):
                        close(
                            db,
                            incident,
                            now,
                            "recovered" if probe.status == "online" else "changed",
                        )
        for device in db.scalars(select(Device).where(Device.archived_at.is_(None))):
            if not device.is_active:
                for incident in db.scalars(
                    select(Incident).where(
                        Incident.device_id == device.id, Incident.closed_at.is_(None)
                    )
                ):
                    close(db, incident, now, "disabled")
                continue
            if device.auth_suspended_at or maintenance_until(
                db, device.id, now, location_id=device.location_id
            ):
                continue
            probe = by_location.get(device.location_id)
            if probe and probe.status in {"offline", "conflict", "revoked"}:
                # A site alarm explains loss of visibility.
                continue
            if probe and not probe.activated_at:
                # Prepared but not yet deployed: monitoring has not started for this location.
                continue
            location = db.get(Location, device.location_id)
            timing = alarm_timing(db, device.location_id, cfg)
            reference = device.last_tested_at or device.created_at
            for window in db.scalars(
                select(MaintenanceWindow).where(
                    MaintenanceWindow.covers_device(device.id, device.location_id)
                )
            ):
                end = min(window.ends_at, window.cancelled_at or window.ends_at)
                if window.starts_at < end <= now:
                    reference = max(reference, end)
            interval = device.scan_interval_s or location.scan_interval_s
            stale_after = timing["stale_intervals"] * interval
            if (now - reference).total_seconds() > stale_after:
                open_alarm(
                    db,
                    device.location_id,
                    IncidentCause.DATA_STALE,
                    reference + timedelta(seconds=stale_after),
                    device.id,
                    probe.id if probe else None,
                )
            state = db.get(AlarmState, device.id)
            if (
                device.status == "unknown"
                and state
                and state.unknown_since
                and (now - state.unknown_since).total_seconds() >= timing["unknown_after_s"]
            ):
                open_alarm(
                    db,
                    device.location_id,
                    IncidentCause.UNKNOWN,
                    state.unknown_since,
                    device.id,
                    probe.id if probe else None,
                )
        db.flush()
        for incident in db.scalars(select(Incident).where(Incident.closed_at.is_(None))):
            if not db.scalar(
                select(KernelEvent.id).where(
                    KernelEvent.topic == "alarm.opened.v1",
                    KernelEvent.subject_id == str(incident.id),
                )
            ):
                publish(db, "alarm.opened.v1", str(incident.id), snapshot(db, incident))
                db.flush()
            if incident.acknowledged_at or (incident.muted_until and incident.muted_until > now):
                continue
            if maintenance_until(db, incident.device_id, now, location_id=incident.location_id):
                continue
            due = incident.next_reminder_at or incident.opened_at + timedelta(
                seconds=cfg.remind_after_s
            )
            if now >= due:
                incident.reminder_count += 1
                incident.next_reminder_at = now + timedelta(seconds=cfg.remind_after_s)
                body = snapshot(db, incident)
                body["reminder_number"] = incident.reminder_count
                body["escalated"] = (
                    now - incident.opened_at
                ).total_seconds() >= cfg.escalate_after_s
                if body["escalated"]:
                    body["severity"] = "critical"
                publish(db, "alarm.reminder.v1", str(incident.id), body)
        db.commit()
