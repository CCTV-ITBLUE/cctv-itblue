"""Stage 4: what each role may do from Telegram. Every press is checked again at that moment.

A Użytkownik: own locations, own settings, a camera test. An Administrator also: service
breaks, probes and the central's state, read only. Never from Telegram: probe restart or
update, accounts, cameras, recorders, channels or configuration.
"""

import uuid
from datetime import timedelta
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import func, select

from app.kernel.admin import create_maintenance, end_maintenance, queue_test
from app.kernel.contracts import Context
from app.kernel.login_watch import ACTION as LOGIN_FAILED
from app.kernel.models import AuditEvent, Device, Location, MaintenanceWindow, Probe, utc_now
from app.kernel.schemas import MaintenanceInput
from app.kernel.services import audit, served_locations
from app.kernel.watchdog import watchdog_state
from app.modules.alarms.models import Incident
from app.modules.notifications.models import NotificationPreference
from app.modules.notifications.preferences import admins_hear_sites, defaults, next_morning

TZ = ZoneInfo("Europe/Warsaw")
EVERYONE = [
    {"command": "stan", "description": "Stan lokalizacji"},
    {"command": "alarmy", "description": "Trwające awarie"},
    {"command": "lokalizacja", "description": "Jedna lokalizacja, test kamery"},
    {"command": "ustawienia", "description": "Moje powiadomienia"},
    {"command": "cisza", "description": "Wstrzymaj powiadomienia na chwilę"},
    {"command": "pomoc", "description": "Co potrafi bot"},
]
ADMIN = EVERYONE[:-1] + [
    {"command": "przerwa", "description": "Przerwa serwisowa lokalizacji"},
    {"command": "sondy", "description": "Stan sond"},
    {"command": "system", "description": "Kopia bazy, logowania, wersja"},
    EVERYONE[-1],
]
ADMIN_ONLY = {"/przerwa", "/sondy", "/system"}
REFUSED = "To polecenie jest tylko dla administratora."
REMINDERS = {
    "n": (None, "Jak w centrali"),
    "0": (0, "Bez"),
    "1800": (1800, "≤ co 30 min"),
    "3600": (3600, "≤ co 1 h"),
    "14400": (14400, "≤ co 4 h"),
}
DELAYS = {"0": "Od razu", "300": "Po 5 min", "900": "Po 15 min"}
EMAIL = {"live": "na bieżąco", "daily": "podsumowanie o 7:00", "off": "wyłączony"}
BREAKS = {"60": "1 godzina", "240": "4 godziny", "m": "do rana"}
SHOWN_LOCATIONS = 30


def admin(target):
    return getattr(target, "owner_role", None) == "admin"


def actor(target):
    return f"{getattr(target, 'owner_name', target.label)} (Telegram)"[:100]


def kb(*rows):
    return {"inline_keyboard": [[{"text": t, "callback_data": d} for t, d in row] for row in rows]}


def help_text(target, base):
    lines = [
        f"Jesteś połączony jako: {getattr(target, 'owner_name', target.label)} "
        f"({'Administrator' if admin(target) else 'Użytkownik'}).",
        "",
        "/stan — stan lokalizacji",
        "/alarmy — trwające awarie",
        "/lokalizacja — jedna lokalizacja, test kamery",
        "/ustawienia — Twoje powiadomienia",
        "/cisza — wstrzymaj powiadomienia",
    ]
    if admin(target):
        lines += [
            "",
            "Tylko administrator:",
            "/przerwa — przerwa serwisowa lokalizacji",
            "/sondy — stan sond (bez restartu i aktualizacji)",
            "/system — kopia bazy, logowania, wersja",
        ]
    lines += ["", base]
    return "\n".join(lines)


# --- /ustawienia ---------------------------------------------------------------------------


def settings_view(db, target):
    prefs = db.get(NotificationPreference, target.owner_id) or defaults(target.owner_id)
    mark = {True: "✓", False: "✗"}
    reminder = next(v[1] for v in REMINDERS.values() if v[0] == prefs.reminder_every_s)
    quiet = (
        f"{prefs.quiet_from // 60:02}:{prefs.quiet_from % 60:02}–"
        f"{prefs.quiet_until // 60:02}:{prefs.quiet_until % 60:02}"
    )
    lines = [
        "Twoje powiadomienia",
        "",
        f"Kanały: Telegram {mark[prefs.telegram_on]} · Push {mark[prefs.push_on]} · "
        f"E-mail: {EMAIL[prefs.email_mode]}",
        "Awarie sond i lokalizacji: zawsze (administrator)"
        if admin(target)
        else f"Awarie sond i lokalizacji: {mark[prefs.site_alarms]}",
        f"Przypomnienia: {reminder.lower()}",
        f"Próg: {DELAYS[str(prefs.delay_s)].lower()}",
        f"Godziny ciszy {quiet}: {'włączone' if prefs.quiet_on else 'wyłączone'}",
    ]
    if prefs.paused_until and prefs.paused_until > utc_now():
        lines.append(f"Wstrzymane do {prefs.paused_until.astimezone(TZ):%d.%m %H:%M}")
    rows = []
    if not admin(target):
        rows.append([(f"Sondy i lokalizacje {mark[prefs.site_alarms]}", "set:site")])
    rows += [
        [
            (f"Kamery {mark[prefs.camera_alarms]}", "set:cam"),
            (f"Rejestratory {mark[prefs.recorder_alarms]}", "set:rec"),
        ],
        [(f"Powroty {mark[prefs.recoveries]}", "set:rcv")]
        + ([(f"Systemowe {mark[prefs.system]}", "set:sys")] if admin(target) else []),
        [
            (f"Przypomnienia: {reminder}", "set:rem"),
            (f"Próg: {DELAYS[str(prefs.delay_s)]}", "set:del"),
        ],
        [
            (f"Cisza {quiet}: {'wyłącz' if prefs.quiet_on else 'włącz'}", "set:quiet"),
            (f"E-mail: {EMAIL[prefs.email_mode]}", "set:mail"),
        ],
    ]
    return "\n".join(lines), kb(*rows)


def change_setting(db, target, what):
    """One press on /ustawienia. Returns (answer, text, markup) or a chooser."""
    if what == "rem":
        return (
            None,
            "Przypomnienia — wybierz:",
            kb(*[[(label, f"rem:{key}")] for key, (_, label) in REMINDERS.items()]),
        )
    if what == "del":
        return (
            None,
            "Powiadom o awarii:",
            kb(*[[(label, f"del:{key}")] for key, label in DELAYS.items()]),
        )
    prefs = db.get(NotificationPreference, target.owner_id)
    if prefs is None:
        prefs = defaults(target.owner_id)
        db.add(prefs)
    guarded = admin(target) and admins_hear_sites(db)
    key, _, value = what.partition("=")
    if key == "site" and not admin(target):
        prefs.site_alarms = not prefs.site_alarms
    elif key == "cam":
        prefs.camera_alarms = not prefs.camera_alarms
    elif key == "rec":
        prefs.recorder_alarms = not prefs.recorder_alarms
    elif key == "rcv":
        prefs.recoveries = not prefs.recoveries
    elif key == "sys" and admin(target):
        prefs.system = not prefs.system
    elif key == "quiet":
        prefs.quiet_on = not prefs.quiet_on and prefs.quiet_from != prefs.quiet_until
    elif key == "mail":
        order = ["live", "daily", "off"]
        prefs.email_mode = order[(order.index(prefs.email_mode) + 1) % 3]
    elif key == "rem" and value in REMINDERS:
        prefs.reminder_every_s = REMINDERS[value][0]
    elif key == "del" and value in DELAYS:
        prefs.delay_s = int(value)
    else:
        return "Nie można tego zmienić.", None, None
    db.flush()
    if guarded and not admins_hear_sites(db):
        db.rollback()
        return "Żaden administrator nie dostawałby wtedy awarii sond.", None, None
    prefs.updated_at = utc_now()
    audit(db, actor(target), "notification.preferences", target.owner_id, {"via": "telegram"})
    text, markup = settings_view(db, target)
    return "Zapisano", text, markup


# --- /lokalizacja and the camera test ------------------------------------------------------


def places(db, target, in_scope):
    return [
        x
        for x in db.scalars(
            select(Location).where(Location.archived_at.is_(None)).order_by(Location.name)
        )
        if in_scope(target, x.id)
    ]


def choose_location(db, target, in_scope, prefix):
    rows = places(db, target, in_scope)[:SHOWN_LOCATIONS]
    if not rows:
        return "Nie masz żadnej lokalizacji.", None
    return "Wybierz lokalizację:", kb(*[[(x.name[:60], f"{prefix}:{x.id}")] for x in rows])


def current_break(db, location_id, now):
    return db.scalar(
        select(MaintenanceWindow)
        .where(
            MaintenanceWindow.location_id == location_id,
            MaintenanceWindow.cancelled_at.is_(None),
            MaintenanceWindow.starts_at <= now,
            MaintenanceWindow.ends_at > now,
        )
        .order_by(MaintenanceWindow.ends_at.desc())
    )


def location_view(db, target, location, state_text):
    now = utc_now()
    text = state_text(db, target, now, only=location.id)
    window = current_break(db, location.id, now)
    if window:
        text += f"\nPrzerwa serwisowa do {window.ends_at.astimezone(TZ):%d.%m %H:%M}"
    cameras = sorted(
        db.scalars(
            select(Device).where(
                Device.location_id == location.id,
                Device.archived_at.is_(None),
                Device.is_active.is_(True),
            )
        ),
        key=lambda x: (x.status.value == "online", x.name),
    )[:6]  # the broken ones first
    rows = [[(f"Testuj teraz: {x.name[:40]}", f"test:{x.id}")] for x in cameras]
    tools = [("Odśwież", f"loc:{location.id}")]
    if admin(target):
        tools.append(
            ("Zakończ przerwę", f"brkend:{window.id}")
            if window
            else ("Przerwa serwisowa", f"brk:{location.id}")
        )
    rows.append(tools)
    return text, kb(*rows)


def ask_test(db, target, device, in_scope):
    if not device or device.archived_at or not in_scope(target, device.location_id):
        return "Nie masz dostępu do tej kamery.", None
    return f"Uruchomić test kamery „{device.name}” teraz?", kb(
        [("Tak, testuj", f"testok:{device.id}"), ("Nie", f"loc:{device.location_id}")]
    )


def run_test(db, target, device, in_scope):
    if not device or not in_scope(target, device.location_id):
        return "Nie masz dostępu do tej kamery.", None
    try:
        queue_test(db, device, actor(target))
    except HTTPException as exc:
        db.rollback()
        return str(exc.detail), None
    return (
        f"Test kamery „{device.name}” zlecony sondzie. Wynik za około minutę: naciśnij Odśwież.",
        kb([("Odśwież", f"loc:{device.location_id}")]),
    )


# --- /przerwa (administrator) --------------------------------------------------------------


def ask_break(location):
    return (
        f"Przerwa serwisowa: {location.name}. Na jak długo?\n"
        "Alarmy tej lokalizacji nie będą wysyłane.",
        kb([(label, f"brkd:{key}:{location.id}") for key, label in BREAKS.items()]),
    )


def break_end(key, now):
    if key == "m":
        return next_morning(defaults(), now)
    return now + timedelta(minutes=int(key))


def confirm_break(location, key):
    end = break_end(key, utc_now()).astimezone(TZ)
    return f"Przerwa serwisowa: {location.name} do {end:%d.%m %H:%M}. Potwierdzić?", kb(
        [("Tak, rozpocznij", f"brkok:{key}:{location.id}"), ("Nie", f"loc:{location.id}")]
    )


class Actor:
    def __init__(self, name):
        self.username = name


def start_break(db, target, location, key):
    now = utc_now()
    if current_break(db, location.id, now):
        return "Przerwa w tej lokalizacji już trwa.", None
    body = MaintenanceInput(
        starts_at=now, ends_at=break_end(key, now), reason=f"Telegram: {actor(target)}"[:300]
    )
    create_maintenance(db, Actor(actor(target)), location, body)
    end = body.ends_at.astimezone(TZ)
    window = current_break(db, location.id, utc_now())
    return (
        f"Przerwa trwa do {end:%d.%m %H:%M}. Zapisano w Dzienniku ({actor(target)}).",
        kb([("Zakończ przerwę teraz", f"brkend:{window.id}")]) if window else None,
    )


def stop_break(db, target, window):
    try:
        end_maintenance(db, window, actor(target))
    except HTTPException as exc:
        db.rollback()
        return str(exc.detail), None
    return "Przerwa serwisowa zakończona.", None


# --- /sondy and /system (administrator, read only) -----------------------------------------


def ago(moment, now):
    if not moment:
        return "nigdy"
    seconds = max(0, int((now - moment).total_seconds()))
    if seconds < 120:
        return f"{seconds} s temu"
    if seconds < 7200:
        return f"{seconds // 60} min temu"
    return f"{seconds // 3600} godz. temu"


def probes_text(db):
    now = utc_now()
    status = {"online": "działa", "offline": "nie odpowiada", "conflict": "konflikt instancji"}
    blocks = []
    for probe in db.scalars(
        select(Probe).where(Probe.archived_at.is_(None)).order_by(Probe.name).limit(20)
    ):
        health = probe.system_health or {}
        parts = [
            f"CPU {round(health['cpu_percent'])}%" if health.get("cpu_percent") is not None else "",
            f"temp. {round(health['cpu_temp_c'])}°C"
            if health.get("cpu_temp_c") is not None
            else "",
            f"wolne {health['disk_free_mb'] / 1024:.1f} GB"
            if health.get("disk_free_mb") is not None
            else "",
        ]
        served = ", ".join(x.name for x in served_locations(db, probe)) or "brak"
        blocks.append(
            "\n".join(
                [
                    f"{probe.name} — {status.get(probe.status.value, probe.status.value)}",
                    f"Lokalizacje: {served}",
                    f"Wersja {probe.software_version or '?'} · ostatni kontakt "
                    f"{ago(probe.last_seen_at, now)}",
                ]
                + ([" · ".join(x for x in parts if x)] if any(parts) else [])
                + (
                    [f"Strażnik sieci: {guard[1]}"]
                    if (guard := watchdog_state(health, now))
                    else []
                )
            )
        )
    return "\n\n".join(blocks) or "Nie ma sond."


def system_text(db, context, version):
    now = utc_now()
    lines = [f"Centrala {version} — działa"]
    operations = context.modules.by_id.get("operations")
    if operations:
        config = Context(context.settings, context.sessions, context.modules, "operations")
        (check,) = operations.health(config, db)
        made = check.get("last_success_at")
        when = f"{made.astimezone(TZ):%d.%m %H:%M}" if hasattr(made, "astimezone") else made
        problem = {
            None: "✓",
            "no_offsite": "✓, ale brak kopii poza serwerem ⚠",
            "stale": "nieaktualna ⚠",
            "failed": "ostatnia próba nieudana ⚠",
        }.get(check.get("problem"), "brak potwierdzonej kopii ⚠")
        lines.append(f"Kopia bazy: {when or 'brak'} {problem}")
    failed = db.scalar(
        select(func.count())
        .select_from(AuditEvent)
        .where(AuditEvent.action == LOGIN_FAILED, AuditEvent.occurred_at > now - timedelta(days=1))
    )
    lines.append(f"Nieudane logowania (24 h): {failed}")
    open_count = db.scalar(
        select(func.count()).select_from(Incident).where(Incident.closed_at.is_(None))
    )
    lines.append(f"Trwające awarie: {open_count}")
    return "\n".join(lines)


def parse_id(value):
    try:
        return uuid.UUID(value)
    except ValueError:
        return None
