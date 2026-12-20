import hashlib
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select

from app.kernel.events import publish
from app.kernel.models import Operator, OperatorLocation, Probe, utc_now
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
from app.modules.notifications.preferences import SYSTEM_KINDS, TAMPER, personal
from app.modules.notifications.transports import CHANNELS, DeliveryError
from app.modules.notifications.watch import (
    SWITCHED_OFF,
    channel_down,
    describe_channel_down,
    hears_channel_down,
)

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
        "picture.trial.v1": "trial",
        "notification.replay.v1": "opened",
        "system.backup.v1": "backup_ok" if event.payload.get("ok") else "backup_failed",
        "system.logins.v1": "logins",
        "system.load.v1": "load_ok" if event.payload.get("ok") else "load_high",
        "notification.daily.v1": "daily",
        "notification.channel_down.v1": "channel_down",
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


def owner_scope(db, owner):
    """None: an administrator (or a recipient of no account) hears about every location.
    Otherwise the location ids, as text, that this Użytkownik may hear about."""
    if owner is None or owner.role == "admin":
        return None
    return {
        str(x)
        for x in db.scalars(
            select(OperatorLocation.location_id).where(OperatorLocation.operator_id == owner.id)
        )
    }


def heard_opening(db, event, target):
    """Who heard about the outage also hears about its end."""
    return event.kind == "recovered" and db.scalar(
        select(NotificationDelivery.id).where(
            NotificationDelivery.dedup_key == "opened:" + event.payload["incident_id"],
            NotificationDelivery.target_id == target.id,
        )
    )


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
            system = event.kind in SYSTEM_KINDS
            dedup = (
                event.kind + ":" + event.payload["incident_id"]
                if event.kind in {"opened", "recovered"}
                else f"event:{event.id}"
            )
            places = {event.payload.get("location_id"), *event.payload.get("location_ids", [])}
            for target in targets:
                if event.kind == "channel_down":
                    if not hears_channel_down(db, event, target):
                        continue
                    db.add(
                        NotificationDelivery(
                            event_id=event.id,
                            dedup_key=dedup,
                            target_id=target.id,
                            next_attempt_at=utc_now(),
                        )
                    )
                    allocated = True
                    continue
                allowed = None
                if target.owner_id:
                    owner = db.get(Operator, target.owner_id)
                    if not owner or not owner.active:
                        continue
                    allowed = owner_scope(db, owner)
                if event.payload.get("target_id") and event.payload["target_id"] != str(target.id):
                    continue
                if event.kind == "trial" and str(target.owner_id) != event.payload.get("owner_id"):
                    continue  # a sabotage trial is told only to whoever started it
                if system and (
                    allowed is not None
                    or not decrypt(context.settings, target.config_encrypted).get("system", True)
                ):
                    continue  # Account names and addresses are for the administrator only.
                if (
                    allowed is not None
                    and event.kind not in {"test", "daily", "trial"}
                    # Only the alarm's own location: a probe outage elsewhere names other
                    # places and clients, which a Użytkownik must not learn about.
                    and event.payload.get("location_id") not in allowed
                    and not heard_opening(db, event, target)
                ):
                    continue  # A Użytkownik hears only about the locations given to them.
                if (
                    event.kind in {"recovered", "reminder", *SYSTEM_KINDS}
                    and event.created_at < target.created_at
                ):
                    # History, not news. Outages that still last are replayed once.
                    continue
                if (
                    target.location_ids
                    and event.kind not in {"test", "daily", "trial"}
                    and not set(target.location_ids) & places
                    and not heard_opening(db, event, target)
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
                                seconds=cfg.notify_initial_delay_s
                                if event.kind == "opened"
                                and event.payload.get("cause") not in TAMPER
                                else 0
                            ),
                        )
                    )
                allocated = True
            db.flush()
            # Preserve events until the first recipient is configured.
            event.fanned_out = allocated or bool(targets)
        db.commit()


LOAD_WORDS = {
    "cpu_busy": "procesor serwera zajęty ponad 85% od 10 minut",
    "ram_full": "zajęte ponad 90% pamięci serwera",
    "disk_low": "zostało mniej niż 10% miejsca na dysku serwera",
    "slow": "centrala odpowiada wolno (ponad 2 s) od 10 minut",
}


def describe_load(p, settings):
    """The central's own server (system.load.v1), for the administrators only."""
    numbers = []
    if p.get("cpu") is not None:
        numbers.append(f"procesor {p['cpu']:.0f}%")
    if p.get("ram_pct") is not None:
        numbers.append(f"pamięć {p['ram_pct']:.0f}%")
    if p.get("disk_free_mb") is not None:
        numbers.append(f"wolne na dysku {p['disk_free_mb'] / 1024:.1f} GB")
    now = ("Teraz: " + ", ".join(numbers) + ".") if numbers else ""
    if p.get("ok"):
        title, short = "Centrala znów działa normalnie", ("Obciążenie wróciło do normy. " + now)
    else:
        words = [LOAD_WORDS.get(x, x) for x in p.get("problems", [])]
        title = "CENTRALA PRZECIĄŻONA"
        short = ("; ".join(words) + ". " if words else "") + now
    short = short.strip()
    return {
        "title": "IT-BLUE CCTV — " + title,
        "body": f"{short}\nObciążenie na żywo: {settings.public_base_url}/#/load",
        "short": short,
        "path": "/#/load",
    }


def render(event, settings, kind=None):
    message = describe(event, settings, kind)
    if settings.trial:
        message["title"] = "[TEST] " + message["title"]
    return message


TRIAL_WORDS = {
    "covered": "zakrycie",
    "moved": "obrót lub przesunięcie",
    "frozen": "zamrożenie obrazu",
}


def describe(event, settings, kind=None):
    p = event.payload
    kind = kind or event.kind
    if kind == "trial":
        what = TRIAL_WORDS.get(p.get("kind"), "zmianę obrazu")
        return {
            "title": f"PRÓBA sabotażu: wykryto {what} — {p.get('camera', 'kamera')}",
            "body": f"Próba sabotażu kamery {p.get('camera', '')}: sonda wykryła {what}.\n"
            "To tylko próba: nikt inny tego nie dostał i nie liczy się do SLA.\n"
            + settings.public_base_url
            + "/#/locations",
            "short": f"Próba: wykryto {what} ({p.get('camera', '')}).",
            "path": "/#/locations",
        }
    if kind == "test":
        return {
            "title": "IT-BLUE CCTV — test powiadomienia",
            "body": "Kanał powiadomień odpowiada. Potwierdź odbiór w panelu.\n"
            + settings.public_base_url
            + "/#/notifications",
            "short": "Test kanału powiadomień IT-BLUE CCTV.",
            "path": "/#/notifications",
        }
    if kind == "channel_down":
        return describe_channel_down(p, settings)
    if kind == "daily":
        return {
            "title": p["title"],
            "body": p["body"] + f"\nIncydenty: {settings.public_base_url}/#/incidents",
            "short": p["short"],
            "path": "/#/incidents",
        }
    if kind in {"load_high", "load_ok"}:
        return describe_load(p, settings)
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
    if p.get("drill"):
        label = "PRÓBA ALARMU"  # never mistaken for a real outage
    if kind in {"opened", "reminder"} and p.get("cause") in TAMPER:
        label = {"image_covered": "ZAKRYCIE KAMERY", "image_moved": "KAMERA OBRÓCONA"}[p["cause"]]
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
    picture = str(p.get("cause", "")).startswith("image_")
    if not p.get("recorder_id") and not p.get("drill") and not picture:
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


# Alarms of one location due within this time of the first go out with it, as one message.
TOGETHER_S = 120
GROUP_MAX = 20
GROUPED = {"opened", "reminder", "recovered", "summary"}


def count_word(n):
    if n == 1:
        return "1 urządzenie"
    if n % 10 in {2, 3, 4} and n % 100 not in {12, 13, 14}:
        return f"{n} urządzenia"
    return f"{n} urządzeń"


def render_group(events, settings, kind):
    """Several alarms of one location as one message."""
    first = events[0].payload
    label = {
        "opened": "AWARIA",
        "recovered": "DZIAŁANIE PRZYWRÓCONE",
        "reminder": "PRZYPOMNIENIE",
        "summary": "KRÓTKA PRZERWA",
    }[kind]
    if any(e.payload.get("escalated") for e in events):
        label = "PILNE — BRAK PRZYJĘCIA"
    tz = ZoneInfo(first.get("timezone", "Europe/Warsaw"))

    def clock(value):
        return datetime.fromisoformat(value).astimezone(tz).strftime("%H:%M") if value else "--"

    lines = [f"Klient: {first['organization']}", f"Lokalizacja: {first['location']}", ""]
    names = []
    for e in events:
        p = e.payload
        subject = " ".join(str(p.get("subject") or p.get("device") or p.get("probe")).split())
        names.append(subject)
        line = f"• {subject}: {p['description']}, od {clock(p['opened_at'])}"
        if p.get("closed_at"):
            seconds = max(
                0,
                int(
                    (
                        datetime.fromisoformat(p["closed_at"])
                        - datetime.fromisoformat(p["opened_at"])
                    ).total_seconds()
                ),
            )
            line += f", przerwa {seconds // 60} min"
        lines.append(line)
    count = count_word(len(events))
    title = " ".join(f"{label}: {count} — {first['location']}".splitlines())[:250]
    lines.append("")
    if kind in {"opened", "reminder"}:
        lines.append("Przyjęcie: w panelu albo /alarmy w Telegramie.")
    lines.append("Awarie: " + settings.public_base_url + "/#/incidents")
    message = {
        "title": title,
        "body": "\n".join(lines),
        "path": "/#/incidents",
        "short": f"{first['organization']} · {first['location']} · {count}: {', '.join(names)}"[
            :300
        ],
    }
    if settings.trial:
        message["title"] = "[TEST] " + message["title"]
    return message


def judge(context, db, item, target, event, now):
    """What to do with a due delivery now: ("send", kind), ("cancel", code) or ("wait", until)."""
    owner = db.get(Operator, target.owner_id) if target.owner_id else None
    if not target.enabled or (target.owner_id and (not owner or not owner.active)):
        return "cancel", None
    if event.kind == "channel_down":
        return "send", "channel_down"  # About the person's own channels: always, at once.
    allowed = owner_scope(db, owner)
    if allowed is not None and event.kind not in {"test", "recovered", "daily", "trial"}:
        # Locations taken away from a Użytkownik after the message was queued.
        if event.kind in SYSTEM_KINDS or event.payload.get("location_id") not in allowed:
            return "cancel", None
    incident = (
        db.get(Incident, uuid.UUID(event.payload["incident_id"]))
        if event.payload.get("incident_id")
        else None
    )
    kind = event.kind
    if incident:
        if kind in {"opened", "reminder"} and incident.closed_at:
            # A recovery event sends a single summary when the opening was never sent.
            return "cancel", None
        if kind == "reminder" and incident.acknowledged_at:
            return "cancel", None
        paused = (
            incident.muted_until if incident.muted_until and incident.muted_until > now else None
        )
        service_end = maintenance_until(
            db, incident.device_id, now, location_id=incident.location_id
        )
        if kind in {"opened", "reminder"} and (paused or service_end):
            return "wait", max(x for x in (paused, service_end) if x)
        # A site connection alarm carries current loss of visibility instead of a camera storm.
        probe = db.get(Probe, incident.probe_id) if incident.probe_id else None
        if (
            (incident.device_id or incident.detail == SITE_DETAIL)
            and kind in {"opened", "reminder"}
            and probe
            and probe.status in {"offline", "conflict"}
            and probe_explains(db, probe, incident.location_id, now)
        ):
            return "wait", now + timedelta(seconds=60)
        if kind == "recovered":
            delivered = db.scalar(
                select(NotificationDelivery.id).where(
                    NotificationDelivery.dedup_key == "opened:" + str(incident.id),
                    NotificationDelivery.target_id == target.id,
                    NotificationDelivery.status == "sent",
                )
            )
            if not delivered:
                lasted = (incident.closed_at or now) - incident.opened_at
                if lasted.total_seconds() < SHORT_BREAK_S:
                    # Nobody was told about it, so a short break stays in the history only.
                    return "cancel", "short_break"
                kind = "summary"
    if (now - event.created_at).total_seconds() > 7 * 86400 and not (
        incident and not incident.closed_at
    ):
        return "cancel", "expired"
    own = personal(db, owner, target, event, kind, incident, now)
    if own:
        return own  # The person's own settings: channel, kinds, reminders, delay, quiet, pause.
    return "send", kind


def companions(context, db, item, target, event, kind, now):
    """Other alarms of the same location and kind due for this person soon: sent together."""
    location = event.payload.get("location_id")
    if kind not in GROUPED or not location or not event.payload.get("incident_id"):
        return []
    if event.payload.get("drill"):
        return []  # A drill goes on its own, so its result says only about itself.
    topics = {"opened": ["opened"], "reminder": ["reminder"]}.get(kind, ["recovered"])
    found, seen = [], {event.payload["incident_id"]}
    for other, other_event in db.execute(
        select(NotificationDelivery, NotificationEvent)
        .join(NotificationEvent, NotificationDelivery.event_id == NotificationEvent.id)
        .where(
            NotificationDelivery.target_id == target.id,
            NotificationDelivery.id != item.id,
            NotificationDelivery.status.in_(["pending", "retry"]),
            # A new alarm keeps its short hold (it may still end or join a site alarm).
            NotificationDelivery.next_attempt_at
            <= now + timedelta(seconds=0 if kind == "opened" else TOGETHER_S),
            NotificationEvent.kind.in_(topics),
            (NotificationDelivery.lease_until.is_(None))
            | (NotificationDelivery.lease_until <= now),
        )
        .order_by(NotificationDelivery.next_attempt_at)
        .with_for_update(skip_locked=True, of=NotificationDelivery)
    ):
        incident_id = other_event.payload.get("incident_id")
        if other_event.payload.get("location_id") != location or not incident_id:
            continue
        if other_event.payload.get("drill"):
            continue
        if incident_id in seen or len(found) >= GROUP_MAX - 1:
            continue
        verdict, value = judge(context, db, other, target, other_event, now)
        if verdict == "cancel":
            other.status, other.error_code = "cancelled", value
            continue
        if verdict == "wait" or value != kind:
            continue  # Its own time, or another kind of message: it goes on its own.
        seen.add(incident_id)
        found.append((other, other_event))
    return found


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
        verdict, value = judge(context, db, item, target, event, now)
        if verdict == "cancel":
            item.status, item.error_code = "cancelled", value
            db.commit()
            return
        if verdict == "wait":
            item.next_attempt_at = value
            db.commit()
            return
        kind = value
        group = [(item, event), *companions(context, db, item, target, event, kind, now)]
        claims = []
        for member, _ in group:
            member.status = "sending"
            member.attempts += 1
            member.lease_until = now + timedelta(seconds=90)
            attempt = NotificationAttempt(delivery_id=member.id, number=member.attempts)
            db.add(attempt)
            claims.append((member, attempt))
        db.flush()
        claims = [(m.id, a.id, m.attempts) for m, a in claims]
        incidents = [
            uuid.UUID(e.payload["incident_id"]) for _, e in group if e.payload.get("incident_id")
        ]
        channel, secret = target.channel, target.config_encrypted
        cfg = effective(context, db)
        if len(group) > 1:
            message = render_group([e for _, e in group], context.settings, kind)
        else:
            message = render(event, context.settings, kind)
            incident = db.get(Incident, incidents[0]) if incidents else None
            if (
                incident
                and kind in {"opened", "reminder"}
                and "telegram_bot" in context.modules.by_id
            ):
                message["incident"] = {
                    "id": incident.id,
                    "waiting": not incident.acknowledged_at,
                    "device_id": incident.device_id,
                }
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
        for member_id, attempt_id, number in claims:
            item = db.get(NotificationDelivery, member_id)
            if item.attempts != number:
                continue
            attempt = db.get(NotificationAttempt, attempt_id)
            attempt.finished_at = utc_now()
            item.lease_until = None
            if error:
                item.error_code = attempt.error_code = error.code
                item.status = (
                    "dead"
                    if error.permanent or item.attempts >= cfg.notify_max_attempts
                    else "retry"
                )
                attempt.status = "failed"
                wait = error.retry_after or min(3600, 15 * 2 ** min(item.attempts - 1, 8))
                item.next_attempt_at = utc_now() + timedelta(seconds=wait)
                failed = db.get(NotificationTarget, item.target_id)
                if error.code in SWITCHED_OFF:
                    failed.enabled = False
                if item.status == "dead" and not error.code.startswith("channel_"):
                    # The person must not learn of it at the next outage only.
                    channel_down(db, failed, error.code)
            else:
                item.status = attempt.status = "sent"
                item.accepted_at = utc_now()
                item.error_code = None
        if not error:
            for incident_id in incidents:
                current = db.get(Incident, incident_id)
                if current:
                    current.notification_sent_at = current.notification_sent_at or utc_now()
        db.commit()


def dispatch(context, sender=None):
    fanout(context)
    now = utc_now()
    with context.sessions() as db:
        sqlite = db.bind.dialect.name == "sqlite"
        one_by_one = sqlite or bool(sender)
        ids, groups = [], set()
        for id, target_id, kind, payload in db.execute(
            select(
                NotificationDelivery.id,
                NotificationDelivery.target_id,
                NotificationEvent.kind,
                NotificationEvent.payload,
            )
            .join(NotificationEvent, NotificationDelivery.event_id == NotificationEvent.id)
            .where(
                NotificationDelivery.status.in_(["pending", "retry", "sending"]),
                NotificationDelivery.next_attempt_at <= now,
                (
                    NotificationDelivery.lease_until.is_(None)
                    | (NotificationDelivery.lease_until <= now)
                ),
            )
            .order_by(NotificationDelivery.next_attempt_at)
            .limit(64)
        ):
            if (
                not one_by_one
                and kind in GROUPED
                and payload.get("incident_id")
                and payload.get("location_id")
            ):
                # Parallel workers: one per person, place and kind, which gathers the rest into
                # one message. A delivery left out goes on the next pass if still due.
                group = (
                    target_id,
                    payload["location_id"],
                    "recovered" if kind == "summary" else kind,
                )
                if group in groups:
                    continue
                groups.add(group)
            ids.append(id)
            if len(ids) == 8:
                break
    if one_by_one:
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
