from datetime import timedelta

import pytest
from sqlalchemy import select

from app.kernel.contracts import Context
from app.kernel.events import publish
from app.kernel.models import AuditEvent, Device, KernelEvent, Operator, utc_now
from app.kernel.runtime import consume
from app.modules.alarms.models import Incident
from app.modules.notifications import transports
from app.modules.notifications.health import health
from app.modules.notifications.models import (
    NotificationChannel,
    NotificationDelivery,
    NotificationTarget,
)
from app.modules.notifications.service import dispatch, encrypt
from app.modules.notifications.settings import NotificationSettings
from app.modules.telegram_bot import api, bot, client
from tests.conftest import failure, result, send

TOKEN = "123:synthetic_token"
CHAT = 555


class Telegram:
    def __init__(self):
        self.calls, self.updates = [], []
        self.tokens = {TOKEN}

    def __call__(self, token, method, payload=None, timeout=10):
        assert token in self.tokens
        self.calls.append((method, payload))
        if method == "getMe":
            return {"username": "itblue_test_bot"}
        if method == "getUpdates":
            batch, self.updates = self.updates, []
            return batch
        return True

    def sent(self, method="sendMessage"):
        return [p for m, p in self.calls if m == method]


@pytest.fixture
def telegram(fleet, monkeypatch):
    fleet.settings.public_base_url = "https://cctv.example.test"
    for module in ("notifications", "telegram_bot"):
        fleet.settings.module_overrides[module] = {
            "telegram_bot_token": TOKEN,
            "notify_initial_delay_s": 0,
            "smtp_host": None,
        }
    fake = Telegram()
    monkeypatch.setattr(api, "call", fake)
    fake.context = Context(fleet.settings, fleet.sessions, fleet.app.state.modules, "telegram_bot")
    fake.bot = bot.Bot(fake.context, send=fake)
    fake.number = 0

    def say(text, chat=CHAT, sender=None, kind="private"):
        fake.number += 1
        fake.updates.append(
            {
                "update_id": fake.number,
                "message": {
                    "chat": {"id": chat, "type": kind},
                    "from": {"id": sender or chat},
                    "text": text,
                },
            }
        )
        before = len(fake.sent())
        fake.bot.poll()
        return [x["text"] for x in fake.sent()[before:]]

    def press(data, chat=CHAT, sender=None, kind="private"):
        fake.number += 1
        fake.updates.append(
            {
                "update_id": fake.number,
                "callback_query": {
                    "id": str(fake.number),
                    "from": {"id": sender or chat},
                    "data": data,
                    "message": {"message_id": 7, "chat": {"id": chat, "type": kind}},
                },
            }
        )
        fake.bot.poll()
        return fake.sent("answerCallbackQuery")[-1]["text"]

    fake.say, fake.press = say, press
    return fake


def invite(fleet, **body):
    response = fleet.client.post("/api/v1/telegram/invites", json={"label": "Jan", **body})
    assert response.status_code == 201, response.text
    return response.json()["link"].split("start=")[1]


def incident(fleet):
    with fleet.sessions() as db:
        return db.scalar(select(Incident).order_by(Incident.opened_at.desc()))


def deliver(fleet):
    ctx = Context(fleet.settings, fleet.sessions, fleet.app.state.modules, "notifications")
    sent = []
    consume(ctx)
    dispatch(ctx, sender=lambda cfg, target, message, id: sent.append((target, message)))
    return sent


def test_link_connects_one_person_once(fleet, telegram):
    code = invite(fleet)
    rows = fleet.client.get("/api/v1/notifications/targets").json()
    assert rows[0]["invited_until"] and not rows[0]["enabled"]
    assert code not in str(rows)
    assert "Połączono: Jan" in telegram.say("/start " + code)[0]
    row = fleet.client.get("/api/v1/notifications/targets").json()[0]
    assert row["enabled"] and row["invited_until"] is None
    # The same link is useless for anybody else.
    assert telegram.say("/start " + code, chat=777) == [bot.NOT_ADDED]
    assert telegram.say("/stan", chat=777) == []
    # The person's own second invitation renames instead of adding a twin.
    telegram.say("/start " + invite(fleet, label="Jan K."))
    rows = fleet.client.get("/api/v1/notifications/targets").json()
    assert [x["label"] for x in rows] == ["Jan K."]


def test_expired_and_withdrawn_invitations(fleet, telegram):
    code = invite(fleet)
    with fleet.sessions() as db:
        target = db.scalar(select(NotificationTarget))
        target.config_encrypted = encrypt(
            fleet.settings, {"invited_until": (utc_now() - timedelta(seconds=1)).isoformat()}
        )
        db.commit()
    assert telegram.say("/start " + code) == [bot.NOT_ADDED]
    assert fleet.client.get("/api/v1/notifications/targets").json() == []
    code = invite(fleet)  # Also clears the expired one.
    rows = fleet.client.get("/api/v1/notifications/targets").json()
    assert len(rows) == 1
    with fleet.sessions() as db:
        assert len(list(db.scalars(select(NotificationTarget)))) == 1
    assert fleet.client.delete(f"/api/v1/notifications/targets/{rows[0]['id']}").status_code == 200
    assert telegram.say("/start " + code) == [bot.NOT_ADDED]


def test_invitation_needs_login_and_token(fleet, telegram):
    fleet.settings.module_overrides["telegram_bot"]["telegram_bot_token"] = None
    assert fleet.client.post("/api/v1/telegram/invites", json={"label": "x"}).status_code == 409
    telegram.bot.poll()
    assert telegram.calls == []  # Without a token the bot stays silent.
    fleet.client.cookies.clear()
    assert fleet.client.post("/api/v1/telegram/invites", json={"label": "x"}).status_code == 401


def test_alarm_buttons_act_and_are_audited(fleet, telegram):
    telegram.say("/start " + invite(fleet))
    send(fleet, failure(fleet))
    target, message = deliver(fleet)[0]
    assert target["chat_id"] == str(CHAT)
    item = incident(fleet)
    assert message["incident"] == {"id": item.id, "waiting": True, "device_id": item.device_id}

    assert "godzinę" in telegram.press(f"mute:{item.id}")
    assert incident(fleet).muted_until > utc_now() + timedelta(minutes=59)
    assert "wznowione" in telegram.press(f"unmute:{item.id}")
    assert incident(fleet).muted_until is None
    with fleet.sessions() as db:
        assert db.scalar(select(KernelEvent).where(KernelEvent.topic == "alarm.resumed.v1"))

    assert "Przyjęte" in telegram.press(f"ack:{item.id}")
    actor = incident(fleet).acknowledged_by
    assert actor.endswith(" (Telegram)") and actor != "Jan (Telegram)"  # the person, not the label
    keys = telegram.sent("editMessageReplyMarkup")[-1]["reply_markup"]["inline_keyboard"][0]
    assert [x["callback_data"] for x in keys] == [f"mute:{item.id}"]
    assert "Już przyjęte" in telegram.press(f"ack:{item.id}")
    with fleet.sessions() as db:
        actions = [x.action for x in db.scalars(select(AuditEvent)) if x.actor == actor]
    assert actions == ["incident.mute", "incident.mute", "incident.ack"]

    send(fleet, [result(fleet)])
    assert "zakończyła" in telegram.press(f"mute:{item.id}")
    assert incident(fleet).muted_until is None


def test_strangers_groups_and_other_locations_get_nothing(fleet, telegram):
    telegram.say("/start " + invite(fleet))
    send(fleet, failure(fleet))
    item = incident(fleet)
    refused = "Nie masz dostępu do tej awarii."
    assert telegram.press(f"ack:{item.id}", chat=777) == refused
    assert telegram.press(f"ack:{item.id}", chat=-100, sender=CHAT, kind="group") == refused
    assert telegram.press("ack:" + "0" * 36) == refused
    assert telegram.press("delete:" + str(item.id)) == refused
    assert telegram.say("/stan", chat=-100, sender=CHAT, kind="group") == []
    assert telegram.say("/stan", chat=777) == []
    with fleet.sessions() as db:
        db.scalar(select(NotificationTarget)).location_ids = ["another-place"]
        db.commit()
    assert telegram.press(f"ack:{item.id}") == refused
    assert telegram.say("/alarmy") == ["Nie trwa żadna awaria."]
    assert "Magazyn" not in telegram.say("/stan")[0]
    assert incident(fleet).acknowledged_at is None


def test_switched_off_recipient_or_operator_loses_access(fleet, telegram):
    telegram.say("/start " + invite(fleet))
    with fleet.sessions() as db:
        db.scalar(select(Operator)).active = False
        db.commit()
    assert telegram.say("/stan") == []
    with fleet.sessions() as db:
        db.scalar(select(Operator)).active = True
        db.commit()
    assert telegram.say("/stan") != []
    id = fleet.client.get("/api/v1/notifications/targets").json()[0]["id"]
    # Another channel keeps probe alarms reaching the administrator, so this one may go.
    fleet.client.post(
        "/api/v1/notifications/targets",
        json={"label": "Mail", "channel": "email", "address": "a@example.test"},
    )
    assert fleet.client.delete(f"/api/v1/notifications/targets/{id}").status_code == 200
    assert telegram.say("/stan") == []


def test_state_and_alarms_show_no_secrets(fleet, telegram):
    telegram.say("/start " + invite(fleet))
    send(fleet, [result(fleet)])
    good = telegram.say("/stan")[0]
    assert "Magazyn" in good and "działa 1 z 1" in good
    send(fleet, failure(fleet))
    bad = telegram.say("/stan")[0]
    assert "działa 0 z 1" in bad and "Brama: nie odpowiada" in bad
    alarm = telegram.say("/alarmy")[0]
    assert "Brama, Magazyn" in alarm and "Kamera nie odpowiada" in alarm
    with fleet.sessions() as db:
        address = db.scalar(select(Device)).ip_address
    assert str(address) not in good + bad + alarm and "camera-secret" not in good + bad + alarm


def test_strangers_cannot_flood_answers_and_one_bad_update_is_skipped(fleet, telegram):
    answers = [telegram.say("/start", chat=1000 + i) for i in range(30)]
    assert sum(len(x) for x in answers) == bot.STRANGERS_PER_MINUTE
    telegram.updates = [{"update_id": 900, "callback_query": {"id": "1", "message": {"chat": 3}}}]
    telegram.bot.poll()
    telegram.bot.poll()
    assert telegram.sent("getUpdates")[-1]["offset"] == 901


def test_message_buttons_only_for_private_chats_and_hidden_customer(monkeypatch):
    sent = []

    class Response:
        status_code = 200

        def json(self):
            return {"ok": True}

    monkeypatch.setattr(
        transports.httpx.Client, "post", lambda self, url, json: sent.append(json) or Response()
    )
    cfg = NotificationSettings(_env_file=None, telegram_bot_token=TOKEN)
    message = {
        "title": "AWARIA",
        "body": "Klient: Firma\nLokalizacja: Magazyn",
        "incident": {"id": "x", "waiting": True},
    }
    transports.telegram(cfg, {"chat_id": "5", "hide_customer": True}, message, None)
    transports.telegram(cfg, {"chat_id": "-5"}, message, None)
    assert "Firma" not in sent[0]["text"] and "Magazyn" in sent[0]["text"]
    assert sent[0]["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == "ack:x"
    assert "reply_markup" not in sent[1] and "Firma" in sent[1]["text"]


def test_errors_never_carry_the_token(monkeypatch):
    def broken(self, url, json):
        raise client.httpx.ConnectError("cannot reach " + url)

    monkeypatch.setattr(client.httpx.Client, "post", broken)
    with pytest.raises(client.TelegramError) as caught:
        client.call(TOKEN, "getMe")
    assert caught.value.code == "transport"
    assert TOKEN not in str(caught.value) and caught.value.__cause__ is None
    with pytest.raises(client.TelegramError):
        client.call("../evil", "getMe")


def test_new_person_gets_lasting_outage(fleet, telegram):
    send(fleet, failure(fleet))
    telegram.say("/start " + invite(fleet))
    assert len(deliver(fleet)) == 1
    with fleet.sessions() as db:
        assert db.scalar(select(NotificationDelivery)).status == "sent"


def test_system_messages_only_for_chosen_people(fleet, telegram):
    telegram.say("/start " + invite(fleet))
    telegram.say("/start " + invite(fleet, label="Szef", system=True), chat=777)
    with fleet.sessions() as db:
        publish(db, "system.backup.v1", "backup", {"ok": False, "problem": "failed"})
        db.commit()
    assert [target["chat_id"] for target, _ in deliver(fleet)] == ["777"]


def test_blocked_bot_switches_the_person_off_without_alarming_health(fleet, telegram):
    telegram.say("/start " + invite(fleet))
    send(fleet, failure(fleet))
    ctx = Context(fleet.settings, fleet.sessions, fleet.app.state.modules, "notifications")
    consume(ctx)

    def blocked(cfg, target, message, id):
        raise transports.DeliveryError("telegram_blocked", permanent=True)

    dispatch(ctx, sender=blocked)
    with fleet.sessions() as db:
        assert db.scalar(select(NotificationTarget)).enabled is False
        assert next(x for x in health(ctx, db) if x["job"] == "delivery")["ready"]


def test_chat_left_by_another_operator_can_be_taken_over(fleet, telegram):
    telegram.say("/start " + invite(fleet))
    with fleet.sessions() as db:
        other = Operator(username="dawny", password_hash="x")
        db.add(other)
        db.flush()
        db.scalar(select(NotificationTarget)).owner_id = other.id
        db.commit()
    assert telegram.say("/start " + invite(fleet))[0].startswith("Jesteś połączony jako: dawny")
    with fleet.sessions() as db:
        db.scalar(select(Operator).where(Operator.username == "dawny")).active = False
        db.commit()
    assert "Połączono" in telegram.say("/start " + invite(fleet, label="Nowy"))[0]


def test_mute_never_shortens_and_failure_is_told(fleet, telegram, monkeypatch):
    telegram.say("/start " + invite(fleet))
    send(fleet, failure(fleet))
    item = incident(fleet)
    fleet.client.post(f"/api/v1/incidents/{item.id}/mute", json={"minutes": 600})
    until = incident(fleet).muted_until
    assert "na dłużej" in telegram.press(f"mute:{item.id}")
    assert incident(fleet).muted_until == until

    def broken(*args, **kwargs):
        raise RuntimeError("database away")

    monkeypatch.setattr(bot, "chat_target", broken)
    assert "Spróbuj ponownie" in telegram.press(f"ack:{item.id}")
    assert incident(fleet).acknowledged_at is None


def test_bot_is_set_in_the_panel_without_restart(fleet, telegram):
    fleet.settings.module_overrides["telegram_bot"]["telegram_bot_token"] = None
    fleet.settings.module_overrides["notifications"]["telegram_bot_token"] = None
    telegram.bot.poll()
    assert telegram.calls == []
    response = fleet.client.put("/api/v1/telegram/bot", json={"token": f" {TOKEN} "})
    assert response.json() == {"username": "itblue_test_bot"}
    config = fleet.client.get("/api/v1/notifications/config").json()
    assert config["channels"]["telegram"] and config["telegram_username"] == "itblue_test_bot"
    assert TOKEN not in str(config)
    with fleet.sessions() as db:
        assert TOKEN not in db.get(NotificationChannel, "telegram").config_encrypted
        assert TOKEN not in str([x.details for x in db.scalars(select(AuditEvent))])
    assert "Połączono" in telegram.say("/start " + invite(fleet))[0]
    # The same bot with a renewed token keeps its people, another bot starts from nobody.
    telegram.tokens = {"123:renewed_token", "987:another_token"}
    fleet.client.put("/api/v1/telegram/bot", json={"token": "123:renewed_token"})
    assert telegram.say("/stan") != []
    pending = invite(fleet, label="Ktoś")
    fleet.client.put("/api/v1/telegram/bot", json={"token": "987:another_token"})
    rows = fleet.client.get("/api/v1/notifications/targets").json()
    assert [(x["label"], x["enabled"]) for x in rows] == [("Jan", False)]
    assert telegram.say("/start " + pending) == [bot.NOT_ADDED]
    assert "Połączono" in telegram.say("/start " + invite(fleet))[0]
    assert fleet.client.delete("/api/v1/notifications/channels/telegram").status_code == 200
    assert not fleet.client.get("/api/v1/notifications/targets").json()[0]["enabled"]
    before = len(telegram.calls)
    telegram.bot.poll()
    assert len(telegram.calls) == before


def test_refused_token_changes_nothing(fleet, telegram, monkeypatch):
    def refuse(*args, **kwargs):
        raise client.TelegramError("token")

    monkeypatch.setattr(api, "call", refuse)
    response = fleet.client.put("/api/v1/telegram/bot", json={"token": "999:wrong_token"})
    assert response.status_code == 422 and "999" not in response.text
    with fleet.sessions() as db:
        assert db.get(NotificationChannel, "telegram") is None
    fleet.client.cookies.clear()
    for method, path in (
        ("PUT", "telegram/bot"),
        ("PUT", "notifications/channels/email"),
        ("DELETE", "notifications/channels/email"),
    ):
        assert fleet.client.request(method, "/api/v1/" + path, json={}).status_code == 401


def test_return_to_another_bot_from_the_server_file(fleet, telegram):
    telegram.tokens = {TOKEN, "987:panel_token"}
    fleet.client.put("/api/v1/telegram/bot", json={"token": "987:panel_token"})
    telegram.say("/start " + invite(fleet))
    invite(fleet, label="Ktoś")
    assert fleet.client.get("/api/v1/notifications/config").json()["set_in_panel"] == ["telegram"]
    fleet.client.delete("/api/v1/notifications/channels/telegram")
    rows = fleet.client.get("/api/v1/notifications/targets").json()
    assert [(x["label"], x["enabled"]) for x in rows] == [("Jan", False)]
    config = fleet.client.get("/api/v1/notifications/config").json()
    assert config["channels"]["telegram"] and config["set_in_panel"] == []
