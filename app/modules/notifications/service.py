import hashlib
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select

from app.kernel.events import publish
from app.kernel.models import Operator, Probe, utc_now
from app.modules.alarms.models import Incident
from app.modules.alarms.service import (
    SITE_DETAIL,
    maintenance_until,
    probe_explains,
    snapshot,
)
from app.modules.notifications.channels import effective
from app.modules.notifications.crypto import decrypt, encrypt
from app.modules.notifications.models import (
    NotificationAttempt,
    NotificationDelivery,
    NotificationEvent,
    NotificationTarget,
)
from app.modules.notifications.transports import CHANNELS, DeliveryError

# A recovery whose alarm was never sent is not reported when the break was this short.
SHORT_BREAK_S = 180


def queue_event(db, event, context):
    if db.get(NotificationEvent, event.id):
        return
    kind = {
        "alarm.opened.v1": "opened",
        "alarm.closed.v1": "recovered",
        "alarm.reminder.v1": "reminder",
        "notification.test.v1": "test",
        "notification.replay.v1": "opened",
        "system.backup.v1": "backup_ok" if event.payload.get("ok") else "backup_failed",
        "system.logins.v1": "logins",
    }[event.topic]
    if kind == "recovered" and event.payload.get("closed_kind") != "recovered":
        return  # Changing cause, archive and disable are not evidence of recovery.
    db.add(NotificationEvent(id=event.id, kind=kind, payload=event.payload))


def replay_open(db, target):
    """A newly connected person also receives the outages that still last."""
    for incident in db.scalars(select(Incident).where(Incident.closed_at.is_(None))):
        data = snapshot(db, incident)
        data["target_id"] = str(target.id)
        publish(db, "notification.replay.v1", str(incident.id), data)


def legacy_target(context):
    cfg = context.config()
    if not cfg.alert_email:
        return
    key = hashlib.sha256(("email:" + cfg.alert_email.lower()).encode()).hexdigest()
    with context.sessions() as db:
        if not db.scalar(select(NotificationTarget).where(NotificationTarget.fingerprint == key)):
            db.add(
                NotificationTarget(
                    label="E-mail z konfiguracji serwera",
                    channel="email",
                    fingerprint=key,
                    config_encrypted=encrypt(context.settings, {"address": cfg.alert_email}),
                )
            )
            db.commit()


def fanout(context):
    legacy_target(context)
    cfg = context.config()
    with context.sessions() as db:
        targets = list(
            db.scalars(select(NotificationTarget).where(NotificationTarget.enabled.is_(True)))
        )
        for event in db.scalars(
            select(NotificationEvent)
            .where(NotificationEvent.fanned_out.is_(False))
            .order_by(NotificationEvent.id)
            .limit(200)
            .with_for_update(skip_locked=True)
        ):
            allocated = False
            system = event.kind in {"backup_ok", "backup_failed", "logins"}
            dedup = (
                event.kind + ":" + event.payload["incident_id"]
                if event.kind in {"opened", "recovered"}
                else f"event:{event.id}"
            )
            for target in targets:
                if target.owner_id:
                    owner = db.get(Operator, target.owner_id)
                    if not owner or not owner.active:
                        continue
                if event.payload.get("target_id") and event.payload["target_id"] != str(target.id):
                    continue
                if system and not decrypt(context.settings, target.config_encrypted).get(
                    "system", True
                ):
                    continue  # Account names and addresses are for the administrator only.
                if (
                    event.kind in {"recovered", "reminder", "backup_ok", "backup_failed", "logins"}
                    and event.created_at < target.created_at
                ):
                    # History, not news. Outages that still last are replayed once.
                    continue
                if (
                    target.location_ids
                    and event.kind != "test"
                    and not set(target.location_ids)
                    & {event.payload.get("location_id"), *event.payload.get("location_ids", [])}
                    and not (
                        # Who heard about the outage also hears about its end.
                        event.kind == "recovered"
                        and db.scalar(
                            select(NotificationDelivery.id).where(
                                NotificationDelivery.dedup_key
                                == "opened:" + event.payload["incident_id"],
                                NotificationDelivery.target_id == target.id,
                            )
                        )
                    )
                ):
                    continue
                if (
                    target.minimum_severity == "critical"
                    and event.payload.get("severity") == "warning"
                ):
                    continue
                if not db.scalar(
                    select(NotificationDelivery.id).where(
                        NotificationDelivery.dedup_key == dedup,
                        NotificationDelivery.target_id == target.id,
                    )
                ):
                    db.add(
                        NotificationDelivery(
                            event_id=event.id,
                            dedup_key=dedup,
                            target_id=target.id,
                            next_attempt_at=utc_now()
                            + timedelta(
                                seconds=cfg.notify_initial_delay_s if event.kind == "opened" else 0
                            ),
                        )
                    )
                allocated = True
            db.flush()
            # Preserve events until the first recipient is configured.
            event.fanned_out = allocated or bool(targets)
        db.commit()


def render(event, settings, kind=None):
    message = describe(event, settings, kind)
    if settings.trial:
        message["title"] = "[TEST] " + message["title"]
    return message


def describe(event, settings, kind=None):
    p = event.payload
    kind = kind or event.kind
    if kind == "test":
        return {
            "title": "IT-BLUE CCTV — test powiadomienia",
            "body": "Kanał powiadomień odpowiada. Potwierdź odbiór w panelu.\n"
            + settings.public_base_url
            + "/#/notifications",
            "short": "Test kanału powiadomień IT-BLUE CCTV.",
            "path": "/#/notifications",
        }
    if kind in {"backup_ok", "backup_failed"}:
        at = p.get("last_success_at")
        moment = datetime.fromisoformat(at).astimezone(ZoneInfo("Europe/Warsaw")) if at else None
        made = f"Ostatnia udana kopia: {moment:%Y-%m-%d %H:%M}." if moment else ""
        title, short = {
            None: ("Kopia bazy znów działa", made),
            "stale": ("BRAK AKTUALNEJ KOPII BAZY", made),
            "failed": ("KOPIA BAZY NIEUDANA", "Ostatnia próba się nie powiodła."),
            "no_offsite": ("BRAK KOPII BAZY POZA SERWEREM", made),
        }.get(
            p.get("problem"),
            ("BRAK KOPII BAZY", "Nie ma jeszcze potwierdzonej kopii bazy centrali."),
        )
        return {
            "title": "IT-BLUE CCTV — " + title,
            "body": f"{short}\nStan systemu: {settings.public_base_url}/#/operations",
            "short": short,
            "path": "/#/operations",
        }
    if kind == "logins":
        period = "24 godz." if p["minutes"] > 60 else f"{p['minutes']} min"
        short = (
            f"Co najmniej {p['attempts']} prób w ciągu {period}. Konto: "
            f"{', '.join(p['accounts'])}. Adres: {', '.join(p['addresses'])}."
        )
        return {
            "title": "IT-BLUE CCTV — NIEUDANE LOGOWANIA",
            "body": f"{short}\nJeśli to nie Ty, zmień hasło.\n"
            f"Dziennik: {settings.public_base_url}/#/events",
            "short": short + " Jeśli to nie Ty, zmień hasło.",
            "path": "/#/events",
        }
    label = {
        "opened": "AWARIA",
        "recovered": "DZIAŁANIE PRZYWRÓCONE",
        "reminder": "PRZYPOMNIENIE",
        "summary": "KRÓTKA PRZERWA",
    }[kind]
    if p.get("escalated"):
        label = "PILNE — BRAK PRZYJĘCIA"
    tz = ZoneInfo(p.get("timezone", "Europe/Warsaw"))

    def when(value):
        return (
            datetime.fromisoformat(value).astimezone(tz).strftime("%Y-%m-%d %H:%M:%S %Z")
            if value
            else "brak danych"
        )

    # Events queued by an older version have no subject.
    subject = p.get("subject") or p.get("device") or p.get("probe")
    title = " ".join(f"{label}: {subject} — {p['location']}".splitlines())[:250]
    lines = [
        f"Klient: {p['organization']}",
        f"Lokalizacja: {p['location']}",
        f"Urządzenie: {subject}",
        f"Diagnoza: {p['description']}",
        f"Początek: {when(p['opened_at'])}",
    ]
    if not p.get("recorder_id"):
        lines.append(f"Ostatni poprawny test: {when(p.get('last_success_at'))}")
    short = f"{p['organization']} · {p['location']} · {p['description']}"
    if p.get("closed_at"):
        duration = max(
            0,
            int(
                (
                    datetime.fromisoformat(p["closed_at"]) - datetime.fromisoformat(p["opened_at"])
                ).total_seconds()
            ),
        )
        outage = f"Czas przerwy: {duration // 60} min {duration % 60} s"
        lines.extend([f"Powrót: {when(p['closed_at'])}", outage])
        short += " · " + outage
    if p.get("detail"):
        lines.append("Stan sondy: " + p["detail"])
    lines.append("Otwórz awarię: " + settings.public_base_url + p["path"])
    return {
        "title": title,
        "body": "\n".join(lines),
        "path": p["path"],
        "short": short,
    }


def deliver_one(context, delivery_id, sender=None):
    now = utc_now()
    with context.sessions() as db:
        item = db.scalar(
            select(NotificationDelivery)
            .where(NotificationDelivery.id == delivery_id)
            .with_for_update(skip_locked=True)
        )
        if not item or item.status in {"sent", "dead", "cancelled"} or item.next_attempt_at > now:
            return
        if item.lease_until and item.lease_until > now:
            return
        target = db.get(NotificationTarget, item.target_id)
        event = db.get(NotificationEvent, item.event_id)
        owner = db.get(Operator, target.owner_id) if target.owner_id else None
        if not target.enabled or (target.owner_id and (not owner or not owner.active)):
            item.status = "cancelled"
            db.commit()
            return
        incident = (
            db.get(Incident, uuid.UUID(event.payload["incident_id"]))
            if event.payload.get("incident_id")
            else None
        )
        kind = event.kind
        if incident:
            if kind in {"opened", "reminder"} and incident.closed_at:
                # A recovery event sends a single summary when the opening was never sent.
                item.status = "cancelled"
                db.commit()
                return
            if kind == "reminder" and incident.acknowledged_at:
                item.status = "cancelled"
                db.commit()
                return
            paused = (
                incident.muted_until
                if incident.muted_until and incident.muted_until > now
                else None
            )
            service_end = maintenance_until(
                db, incident.device_id, now, location_id=incident.location_id
            )
            if kind in {"opened", "reminder"} and (paused or service_end):
                item.next_attempt_at = max(x for x in (paused, service_end) if x)
                db.commit()
                return
            # A site connection alarm carries current loss of visibility instead of a camera storm.
            probe = db.get(Probe, incident.probe_id) if incident.probe_id else None
            if (
                (incident.device_id or incident.detail == SITE_DETAIL)
                and kind in {"opened", "reminder"}
                and probe
                and probe.status in {"offline", "conflict"}
                and probe_explains(db, probe, incident.location_id, now)
            ):
                item.next_attempt_at = now + timedelta(seconds=60)
                db.commit()
                return
            if kind == "recovered":
                prior_events = db.scalars(
                    select(NotificationEvent).where(NotificationEvent.kind == "opened")
                )
                ids = [
                    e.id for e in prior_events if e.payload.get("incident_id") == str(incident.id)
                ]
                delivered = (
                    db.scalar(
                        select(NotificationDelivery.id).where(
                            NotificationDelivery.event_id.in_(ids),
                            NotificationDelivery.target_id == target.id,
                            NotificationDelivery.status == "sent",
                        )
                    )
                    if ids
                    else None
                )
                if not delivered:
                    lasted = (incident.closed_at or now) - incident.opened_at
                    if lasted.total_seconds() < SHORT_BREAK_S:
                        # Nobody was told about it, so a short break stays in the history only.
                        item.status, item.error_code = "cancelled", "short_break"
                        db.commit()
                        return
                    kind = "summary"
        if (now - event.created_at).total_seconds() > 7 * 86400 and not (
            incident and not incident.closed_at
        ):
            item.status, item.error_code = "cancelled", "expired"
            db.commit()
            return
        item.status = "sending"
        item.attempts += 1
        item.lease_until = now + timedelta(seconds=90)
        attempt = NotificationAttempt(delivery_id=item.id, number=item.attempts)
        db.add(attempt)
        db.flush()
        attempt_id, attempt_number = attempt.id, item.attempts
        channel, secret = target.channel, target.config_encrypted
        cfg = effective(context, db)
        message = render(event, context.settings, kind)
        if incident and kind in {"opened", "reminder"} and "telegram_bot" in context.modules.by_id:
            message["incident"] = {"id": incident.id, "waiting": not incident.acknowledged_at}
        db.commit()  # Commit the claim before network I/O, one delivery at a time.
    error = None
    try:
        if not sender and not cfg.ready(channel):
            raise DeliveryError("channel_not_configured")
        data = decrypt(context.settings, secret)
        (sender or CHANNELS[channel])(cfg, data, message, delivery_id)
    except DeliveryError as exc:
        error = exc
    except Exception:
        error = DeliveryError("transport_failed")
    with context.sessions() as db:
        item = db.get(NotificationDelivery, delivery_id)
        if item.attempts != attempt_number:
            return
        attempt = db.get(NotificationAttempt, attempt_id)
        attempt.finished_at = utc_now()
        item.lease_until = None
        if error:
            item.error_code = attempt.error_code = error.code
            item.status = (
                "dead" if error.permanent or item.attempts >= cfg.notify_max_attempts else "retry"
            )
            attempt.status = "failed"
            wait = error.retry_after or min(3600, 15 * 2 ** min(item.attempts - 1, 8))
            item.next_attempt_at = utc_now() + timedelta(seconds=wait)
            if error.code in {"push_expired", "telegram_blocked"}:
                db.get(NotificationTarget, item.target_id).enabled = False
        else:
            item.status = attempt.status = "sent"
            item.accepted_at = utc_now()
            item.error_code = None
            if incident:
                current = db.get(Incident, incident.id)
                current.notification_sent_at = current.notification_sent_at or utc_now()
        db.commit()


def dispatch(context, sender=None):
    fanout(context)
    now = utc_now()
    with context.sessions() as db:
        ids = list(
            db.scalars(
                select(NotificationDelivery.id)
                .where(
                    NotificationDelivery.status.in_(["pending", "retry", "sending"]),
                    NotificationDelivery.next_attempt_at <= now,
                    (
                        NotificationDelivery.lease_until.is_(None)
                        | (NotificationDelivery.lease_until <= now)
                    ),
                )
                .order_by(NotificationDelivery.next_attempt_at)
                .limit(8)
            )
        )
        sqlite = db.bind.dialect.name == "sqlite"
    if sqlite or sender:
        for id in ids:
            deliver_one(context, id, sender)
    else:
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda id: deliver_one(context, id), ids))


def resume_deliveries(db, event, context):
    """An explicit unmute or cancelled maintenance wakes deferred notifications."""
    for delivery, notification in db.execute(
        select(NotificationDelivery, NotificationEvent)
        .join(NotificationEvent, NotificationDelivery.event_id == NotificationEvent.id)
        .where(NotificationDelivery.status.in_(["pending", "retry"]))
    ):
        if any(
            notification.payload.get(key) == value
            for key, value in event.payload.items()
            if key in {"device_id", "incident_id", "location_id"}
        ):
            delivery.next_attempt_at = utc_now()
