"""The bot asks Telegram for messages (no open port) and answers only people added in the panel."""

import logging
import re
import time
import uuid
from datetime import timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.kernel import recorder_monitor
from app.kernel.models import Device, Location, MaintenanceWindow, Probe, Recorder, utc_now
from app.kernel.recorders import recorder_status
from app.kernel.services import audit, served_locations, serves
from app.modules.alarms.models import Incident
from app.modules.alarms.service import SITE_DETAIL, acknowledge, mute, snapshot
from app.modules.notifications.channels import effective
from app.modules.notifications.preferences import pause_person, preferences
from app.modules.notifications.transports import alarm_buttons
from app.modules.telegram_bot import commands
from app.modules.telegram_bot.client import TelegramError, call
from app.modules.telegram_bot.invites import accept, chat_target
from app.releases import VERSION

log = logging.getLogger("cctv.telegram")

WAIT_S = 25
SHOWN_ALARMS = 5
TEXT_LIMIT = 4000  # Telegram refuses anything above 4096 characters.
STRANGERS_PER_MINUTE = 10
COMMANDS = commands.EVERYONE  # an administrator's chat gets its own, longer menu
ACTIONS_PER_MINUTE = 12
DENIAL_QUIET_S = 600
QUIET_CHOICES = {"quiet:60": 60, "quiet:240": 240, "quiet:morning": None, "quiet:off": 0}
QUIET_BUTTONS = {
    "inline_keyboard": [
        [
            {"text": "1 godzina", "callback_data": "quiet:60"},
            {"text": "4 godziny", "callback_data": "quiet:240"},
            {"text": "Do rana", "callback_data": "quiet:morning"},
        ],
        [{"text": "Wznów teraz", "callback_data": "quiet:off"}],
    ]
}
BUTTONS_NOTE = (
    "Pod alarmem: „Przyjmuję” zatrzymuje przypomnienia, „Wycisz na godzinę” je odkłada, "
    "„Testuj teraz” sprawdza kamerę."
)
HELP = (
    "Wysyłam alarmy o awariach i o powrocie do działania.\n\n"
    "/stan: stan sond i kamer\n"
    "/alarmy: trwające awarie\n"
    "/cisza: wstrzymaj powiadomienia na godzinę, 4 godziny albo do rana\n\n"
    "Pod alarmem: „Przyjmuję” zatrzymuje przypomnienia, „Wycisz na godzinę” je odkłada."
)
NOT_ADDED = (
    "Ten bot odpowiada tylko osobom dodanym w panelu IT-BLUE CCTV. "
    "Poproś administratora o nowy link. Link działa godzinę i tylko raz."
)


def quiet_text(db, target):
    prefs = preferences(db, target.owner_id)
    now = utc_now()
    if prefs.paused_until and prefs.paused_until > now:
        until = prefs.paused_until.astimezone(ZoneInfo("Europe/Warsaw")).strftime("%d.%m %H:%M")
        return f"Powiadomienia są wstrzymane do {until}. Na jak długo wstrzymać?"
    return "Na jak długo wstrzymać powiadomienia? Wrócą same."


def ago(moment, now):
    if not moment:
        return "nigdy"
    seconds = max(0, int((now - moment).total_seconds()))
    if seconds < 120:
        return f"{seconds} s temu"
    if seconds < 7200:
        return f"{seconds // 60} min temu"
    return f"{seconds // 3600} godz. temu"


def in_scope(target, location_id):
    allowed = getattr(target, "allowed", None)  # Set by chat_target for a Użytkownik.
    if allowed is not None and str(location_id) not in allowed:
        return False
    return not target.location_ids or str(location_id) in target.location_ids


def one_line(text):
    return " ".join(str(text).split())


def concerns(db, target, incident):
    """The incident touches a location of this recipient, also one served from elsewhere."""
    if in_scope(target, incident.location_id):
        return True
    if getattr(target, "allowed", None) is not None:
        return False  # A Użytkownik: only alarms of the own locations, as in the panel.
    probe = db.get(Probe, incident.probe_id) if incident.probe_id else None
    return bool(
        probe
        and not incident.device_id
        and incident.detail != SITE_DETAIL  # one location's cameras, not the whole probe
        and probe.location_id == incident.location_id
        and any(in_scope(target, x.id) for x in served_locations(db, probe))
    )


def recorder_lines(db, location, now):
    """Lines about the recorders of one place and whether something is wrong there."""
    lines, wrong = [], False
    for recorder in db.scalars(
        select(Recorder)
        .where(Recorder.location_id == location.id, Recorder.archived_at.is_(None))
        .order_by(Recorder.name)
    ):
        name = f"Rejestrator {one_line(recorder.name)}"
        status = recorder_status(recorder, now)
        if status in {"unconfigured", "pending", "stale"}:
            lines.append(f"{name}: brak świeżych danych")
            wrong = wrong or status == "stale"
            continue
        found = recorder_monitor.assess(db, recorder, now)
        problems = [
            f"{recorder_monitor.PROBLEMS[cause]}. {text}"
            for (cause, _), text in found.items()
            if text
        ]
        rows = [x for x in recorder_monitor.channels_of(db, recorder) if x.watched]
        states = [recorder_monitor.channel_state(x, recorder, now) for x in rows]
        if rows and "unknown" not in states:
            lines.append(f"{name}: nagrywa {states.count('recording')} z {len(rows)} kanałów")
            wrong = wrong or "quiet" in states
        elif not problems:
            lines.append(f"{name}: nie podaje pełnych danych o nagrywaniu")
        else:
            lines.append(f"{name}:")
        lines += ["• " + one_line(x) for x in problems[:5]]
        wrong = wrong or bool(problems)
    return lines, wrong


def state_text(db, target, now=None, only=None):
    now = now or utc_now()
    locations = [
        x
        for x in db.scalars(
            select(Location).where(Location.archived_at.is_(None)).order_by(Location.name)
        )
        if in_scope(target, x.id) and (only is None or x.id == only)
    ]
    lines = []
    for location in locations:
        probe = db.scalar(select(Probe).where(serves(location.id), Probe.archived_at.is_(None)))
        cameras = list(
            db.scalars(
                select(Device)
                .where(
                    Device.location_id == location.id,
                    Device.archived_at.is_(None),
                    Device.is_active.is_(True),
                )
                .order_by(Device.name)
            )
        )
        online = bool(probe) and probe.status.value == "online"
        broken = []
        for camera in cameras:
            interval = camera.scan_interval_s or location.scan_interval_s
            if camera.auth_suspended_at:
                broken.append(f"{camera.name}: testy wstrzymane po błędnym haśle")
            elif (
                not camera.last_tested_at
                or (now - camera.last_tested_at).total_seconds() > 2 * interval
            ):
                broken.append(f"{camera.name}: brak świeżego pomiaru")
            elif camera.status.value != "online":
                broken.append(
                    f"{camera.name}: "
                    + {
                        "offline": "nie odpowiada",
                        "auth_error": "błędne hasło",
                        "stream_error": "brak obrazu",
                    }.get(camera.status.value, "niejasny wynik testu")
                )
        about_recorders, recorder_wrong = recorder_lines(db, location, now)
        mark = "✅" if online and cameras and not broken and not recorder_wrong else "⚠️"
        lines.append(f"{mark} {one_line(location.name)}")
        if not probe:
            lines.append("Sonda: brak")
        elif online:
            lines.append("Sonda: działa" + (", monitoring wstrzymany" if probe.draining_at else ""))
        else:
            lines.append(f"Sonda: nie odpowiada, ostatni kontakt {ago(probe.last_seen_at, now)}")
        if cameras:
            lines.append(f"Kamery: działa {len(cameras) - len(broken)} z {len(cameras)}")
        else:
            lines.append("Kamery: brak aktywnych")
        lines += ["• " + one_line(x) for x in broken[:10]]
        if len(broken) > 10:
            lines.append(f"• i {len(broken) - 10} kolejnych")
        lines += about_recorders
        lines.append("")
    text = "\n".join(lines).strip() or "Nie ma jeszcze lokalizacji."
    if len(text) > TEXT_LIMIT:
        text = text[:TEXT_LIMIT].rsplit("\n", 1)[0] + "\n… reszta w panelu."
    return text


def incident_text(db, incident, now=None):
    now = now or utc_now()
    location = db.get(Location, incident.location_id)
    about = snapshot(db, incident)
    started = incident.opened_at.astimezone(ZoneInfo(location.timezone_name))
    lines = [
        f"{one_line(about['subject'])}, {one_line(location.name)}",
        one_line(about["description"]),
        f"Od: {started:%d.%m %H:%M}",
    ]
    if incident.acknowledged_at:
        lines.append(f"Przyjęte przez: {one_line(incident.acknowledged_by)}")
    if incident.muted_until and incident.muted_until > now:
        until = incident.muted_until.astimezone(ZoneInfo(location.timezone_name))
        lines.append(f"Wyciszone do {until:%H:%M}")
    return "\n".join(lines)


def buttons(incident, now=None):
    muted = bool(incident.muted_until and incident.muted_until > (now or utc_now()))
    return alarm_buttons(incident.id, not incident.acknowledged_at, muted, incident.device_id)


def open_incidents(db, target):
    rows = db.scalars(
        select(Incident)
        .where(Incident.closed_at.is_(None))
        .order_by(Incident.acknowledged_at.is_not(None), Incident.opened_at.desc())
    )
    return [x for x in rows if concerns(db, target, x)]


class Bot:
    def __init__(self, context, send=call):
        self.context = context
        self.send = send
        self.token = None
        self.offset = None
        self.introduced = False
        self.strangers = []
        self.menus = {}  # chat -> role whose menu it shows
        self.actions = {}  # chat -> moments of recent changes
        self.denials = {}  # (chat, command) -> last logged refusal

    def api(self, method, payload, timeout=10):
        return self.send(self.token, method, payload, timeout)

    def ready(self):
        """Read the token anew each time, so a change in the panel needs no restart."""
        with self.context.sessions() as db:
            secret = effective(self.context, db).telegram_bot_token
        token = secret.get_secret_value() if secret else None
        if token != self.token:
            self.token, self.offset, self.introduced = token, None, False
        return bool(token)

    def say(self, chat_id, text, markup=None):
        if len(text) > TEXT_LIMIT:  # Telegram refuses longer messages outright.
            text = text[:TEXT_LIMIT].rsplit("\n", 1)[0] + "\n… reszta w panelu."
        payload = {
            "chat_id": chat_id,
            "text": text,
            "link_preview_options": {"is_disabled": True},
        }
        if markup:
            payload["reply_markup"] = markup
        self.api("sendMessage", payload)

    def poll(self):
        if not self.ready():
            return
        if not self.introduced:
            self.api("setMyCommands", {"commands": COMMANDS})
            self.introduced = True
        payload = {"timeout": WAIT_S, "allowed_updates": ["message", "callback_query"]}
        if self.offset is not None:
            payload["offset"] = self.offset
        for update in self.api("getUpdates", payload, WAIT_S + 10):
            # Confirmed with the next question, also when this one fails: never a stuck queue.
            self.offset = update["update_id"] + 1
            try:
                self.handle(update)
            except TelegramError as exc:
                log.warning("Telegram reply failed (%s)", exc.code)
            except Exception as exc:
                log.error("Telegram update failed (%s)", type(exc).__name__)
                self.apologise(update)

    def apologise(self, update):
        """A lost button press must not look like an accepted alarm."""
        query = (update.get("callback_query") or {}).get("id")
        try:
            if query:
                self.answer(query, "Nie udało się. Spróbuj ponownie.")
        except TelegramError as exc:
            log.warning("Telegram reply failed (%s)", exc.code)

    def answer(self, query_id, text):
        try:
            self.api("answerCallbackQuery", {"callback_query_id": query_id, "text": text})
        except TelegramError as exc:
            if exc.code != "rejected":  # Too old to answer; the buttons still get updated.
                raise

    def handle(self, update):
        if "callback_query" in update:
            return self.pressed(update["callback_query"])
        message = update.get("message") or {}
        chat, sender = message.get("chat") or {}, message.get("from") or {}
        # Only a private chat is one person; in a group anybody could press or ask.
        if chat.get("type") != "private" or sender.get("id") != chat.get("id"):
            return
        text = str(message.get("text") or "")[:200]
        self.written(chat["id"], text)

    def written(self, chat_id, text):
        started = re.fullmatch(r"/start\s+([A-Za-z0-9_-]{20,64})", text)
        with self.context.sessions() as db:
            if started:
                target = accept(db, self.context.settings, started.group(1), chat_id)
                if target:
                    label = target.label
                    db.commit()
                    return self.say(chat_id, f"Połączono: {label}.\n\n{HELP}")
                db.rollback()
            target = chat_target(db, chat_id)
            command = text.split()[0].split("@")[0].lower() if text.strip() else ""
            self.menu(chat_id, target)
            if not target:
                replies = []
            elif command in commands.ADMIN_ONLY and not commands.admin(target):
                self.denied(db, chat_id, target, command)
                replies = [(commands.REFUSED, None)]
            elif command == "/przerwa":
                replies = [commands.choose_location(db, target, in_scope, "brk")]
            elif command == "/sondy":
                replies = [(commands.probes_text(db), None)]
            elif command == "/system":
                replies = [(commands.system_text(db, self.context, VERSION), None)]
            elif command == "/ustawienia":
                replies = [commands.settings_view(db, target)]
            elif command == "/lokalizacja":
                rows = commands.places(db, target, in_scope)
                replies = [
                    commands.location_view(db, target, rows[0], state_text)
                    if len(rows) == 1
                    else commands.choose_location(db, target, in_scope, "loc")
                ]
            elif text.startswith("/stan"):
                replies = [(state_text(db, target), None)]
            elif text.startswith("/cisza"):
                replies = [(quiet_text(db, target), QUIET_BUTTONS)]
            elif text.startswith("/alarmy"):
                rows = open_incidents(db, target)
                replies = [(incident_text(db, x), buttons(x)) for x in rows[:SHOWN_ALARMS]]
                if len(rows) > SHOWN_ALARMS:
                    replies.append((f"Trwa jeszcze {len(rows) - SHOWN_ALARMS}. Są w panelu.", None))
                replies = replies or [("Nie trwa żadna awaria.", None)]
            else:
                replies = [(commands.help_text(target, BUTTONS_NOTE), None)]
        if not target:
            return self.refuse(chat_id, text)
        for reply, markup in replies:
            self.say(chat_id, reply, markup)

    def menu(self, chat_id, target):
        """The bot's menu in this chat matches the person's role, also after a change."""
        role = getattr(target, "owner_role", "user") if target else None
        known = self.menus.get(chat_id)
        if role is None and known != "admin":
            return  # A stranger, or a chat that never had the administrator's menu.
        if role == known:
            return
        scope = {"type": "chat", "chat_id": chat_id}
        try:
            if role == "admin":
                self.api("setMyCommands", {"commands": commands.ADMIN, "scope": scope})
            else:
                self.api("deleteMyCommands", {"scope": scope})
            self.menus[chat_id] = role or "user"
        except TelegramError as exc:
            log.warning("Telegram menu not set (%s)", exc.code)

    def denied(self, db, chat_id, target, command):
        """An administrator's command from a Użytkownik: refused and noted, not too often."""
        now = time.monotonic()
        if now - self.denials.get((chat_id, command), -DENIAL_QUIET_S) < DENIAL_QUIET_S:
            return
        self.denials[(chat_id, command)] = now
        audit(
            db,
            commands.actor(target),
            "access.denied",
            None,
            {"via": "telegram", "command": command},
        )
        db.commit()

    def busy(self, chat_id):
        """At most a few changes a minute from one chat."""
        now = time.monotonic()
        recent = [t for t in self.actions.get(chat_id, []) if now - t < 60]
        self.actions[chat_id] = recent
        if len(recent) >= ACTIONS_PER_MINUTE:
            return True
        recent.append(now)
        return False

    def refuse(self, chat_id, text):
        """Strangers get one short answer to /start, and not in unlimited numbers."""
        now = time.monotonic()
        self.strangers = [t for t in self.strangers if now - t < 60]
        if text.startswith("/start") and len(self.strangers) < STRANGERS_PER_MINUTE:
            self.strangers.append(now)
            self.say(chat_id, NOT_ADDED)

    def quieted(self, query, chat, sender):
        """/cisza buttons: the person's own pause, the same as in the panel."""
        answer, allowed = "Nie masz dostępu.", False
        if chat.get("type") == "private" and chat.get("id") == sender.get("id"):
            with self.context.sessions() as db:
                target = chat_target(db, chat["id"])
                if target:
                    now = utc_now()
                    until = pause_person(db, target.owner_id, QUIET_CHOICES[query["data"]], now)
                    audit(db, "telegram", "notification.pause", target.owner_id)
                    try:
                        db.commit()
                    except IntegrityError:
                        db.rollback()
                        self.answer(query["id"], "Spróbuj jeszcze raz.")
                        return
                    allowed = True
                    answer = (
                        "Powiadomienia wznowione."
                        if until is None
                        else "Wstrzymane do "
                        + until.astimezone(ZoneInfo("Europe/Warsaw")).strftime("%H:%M")
                        + (
                            ". Awarie sond i lokalizacji dostajesz nadal."
                            if target.owner_role == "admin"
                            else "."
                        )
                    )
        self.answer(query["id"], answer)
        if allowed:
            self.say(chat["id"], answer)

    def pressed(self, query):
        message = query.get("message") or {}
        chat, sender = message.get("chat") or {}, query.get("from") or {}
        if str(query.get("data") or "") in QUIET_CHOICES:
            return self.quieted(query, chat, sender)
        if re.fullmatch(
            r"(set|rem|del|loc|test|testok|brk|brkd|brkok|brkend):.{1,50}",
            str(query.get("data") or ""),
        ):
            return self.acted(query, chat, sender, message)
        asked = re.fullmatch(
            r"(ack|mute|unmute):([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})",
            str(query.get("data") or ""),
        )
        answer, markup = "Nie masz dostępu do tej awarii.", None
        if asked and chat.get("type") == "private" and chat.get("id") == sender.get("id"):
            with self.context.sessions() as db:
                target = chat_target(db, chat["id"])
                incident = (
                    db.get(Incident, uuid.UUID(asked.group(2)), with_for_update=True)
                    if target
                    else None
                )
                if incident and concerns(db, target, incident):
                    answer, markup = self.change(db, incident, asked.group(1), target)
                    db.commit()
        self.answer(query["id"], answer)
        if markup is not None:
            try:
                self.api(
                    "editMessageReplyMarkup",
                    {
                        "chat_id": chat["id"],
                        "message_id": message["message_id"],
                        "reply_markup": markup,
                    },
                )
            except TelegramError as exc:
                if exc.code != "rejected":  # Pressed twice: the buttons already look like this.
                    raise

    def acted(self, query, chat, sender, message):
        """Stage 4 buttons: settings, a location, a camera test, a service break."""
        kind, _, value = str(query["data"]).partition(":")
        answer, text, markup = "Nie masz dostępu.", None, None
        private = chat.get("type") == "private" and chat.get("id") == sender.get("id")
        if private and self.busy(chat["id"]):
            return self.answer(query["id"], "Za dużo zmian naraz. Spróbuj za minutę.")
        with self.context.sessions() as db:
            target = chat_target(db, chat["id"]) if private else None
            if target:
                answer, text, markup = self.act(db, target, kind, value, chat["id"])
                try:
                    db.commit()
                except IntegrityError:
                    db.rollback()
                    answer, text, markup = "Spróbuj jeszcze raz.", None, None
        self.answer(query["id"], answer or "")
        if text:
            self.say(chat["id"], text, markup)

    def act(self, db, target, kind, value, chat_id):
        if kind in {"set", "rem", "del"}:
            what = value if kind == "set" else f"{kind}={value}"
            answer, text, markup = commands.change_setting(db, target, what)
            return answer, text, markup
        id = commands.parse_id(value.rpartition(":")[2])
        if kind in {"loc", "brk", "brkd", "brkok"}:
            location = db.get(Location, id, with_for_update=kind == "brkok") if id else None
            if not location or location.archived_at or not in_scope(target, location.id):
                return "Nie masz dostępu do tej lokalizacji.", None, None
            if kind == "loc":
                return "", *commands.location_view(db, target, location, state_text)
            if not commands.admin(target):
                self.denied(db, chat_id, target, "/przerwa")
                return commands.REFUSED, None, None
            key = value.partition(":")[0]
            if kind == "brk":
                return "", *commands.ask_break(location)
            if key not in commands.BREAKS:
                return "Nie rozumiem.", None, None
            if kind == "brkd":
                return "", *commands.confirm_break(location, key)
            text, markup = commands.start_break(db, target, location, key)
            return "", text, markup
        if kind == "brkend":
            window = db.get(MaintenanceWindow, id, with_for_update=True) if id else None
            camera = window and window.device_id and db.get(Device, window.device_id)
            location_id = window and (window.location_id or (camera and camera.location_id))
            if not commands.admin(target):
                self.denied(db, chat_id, target, "/przerwa")
                return commands.REFUSED, None, None
            if not window or not location_id or not in_scope(target, location_id):
                return "Nie masz dostępu.", None, None
            text, markup = commands.stop_break(db, target, window)
            return "", text, markup
        device = db.get(Device, id) if id else None
        if kind == "test":
            text, markup = commands.ask_test(db, target, device, in_scope)
            return "", text, markup
        text, markup = commands.run_test(db, target, device, in_scope)
        return "", text, markup

    @staticmethod
    def change(db, incident, action, target):
        if incident.closed_at:
            return "Ta awaria już się zakończyła.", {"inline_keyboard": []}
        actor = commands.actor(target)
        if action == "ack":
            if incident.acknowledged_at:
                answer = f"Już przyjęte przez: {incident.acknowledged_by}"[:200]
            else:
                acknowledge(db, incident, actor)
                answer = "Przyjęte. Przypomnienia zatrzymane."
        elif action == "mute" and (incident.muted_until or utc_now()) > utc_now() + timedelta(
            minutes=60
        ):
            answer = "Już wyciszone na dłużej."
        elif action == "mute":
            mute(db, incident, 60, actor)
            answer = "Wyciszone na godzinę."
        else:
            mute(db, incident, 0, actor)
            answer = "Powiadomienia wznowione."
        return answer, buttons(incident)


_bots = {}


def poll(context):
    """One long question to Telegram per cycle; the instance only remembers its place."""
    bot = _bots.setdefault(context.module_id, Bot(context))
    bot.context = context
    try:
        bot.poll()
    except TelegramError as exc:
        log.warning("Telegram unavailable (%s)", exc.code)
        time.sleep(max(exc.retry_after, 5))
        raise
