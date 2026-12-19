"""Stage 4: Telegram by role. A Użytkownik: own places, own settings, a camera test.
An Administrator also: service breaks, probes, the central. Checked at every press."""

from sqlalchemy import select

from app.kernel.models import AuditEvent, Device, MaintenanceWindow, Operator, ProbeCommand
from app.modules.notifications.models import NotificationPreference
from tests.test_roles import person, second_location
from tests.test_telegram_bot import invite, telegram  # noqa: F401

USER_CHAT = 777
CHAT_ADMIN = 555


def connect_user(fleet, telegram, locations):  # noqa: F811
    created = person(fleet, locations)
    telegram.say("/start " + invite(fleet, owner_id=created["id"]), chat=USER_CHAT)
    return created


def buttons(fake):
    markup = fake.sent()[-1].get("reply_markup") or {}
    return [b["callback_data"] for row in markup.get("inline_keyboard", []) for b in row]


def test_menu_and_help_follow_the_role(fleet, telegram):  # noqa: F811
    telegram.say("/start " + invite(fleet))
    assert "Tylko administrator" in telegram.say("/pomoc")[0]
    menus = [p for m, p in telegram.calls if m == "setMyCommands" and p.get("scope")]
    assert menus and "przerwa" in [x["command"] for x in menus[-1]["commands"]]
    connect_user(fleet, telegram, [fleet.location])
    reply = telegram.say("/pomoc", chat=USER_CHAT)[0]
    assert "Użytkownik" in reply and "/przerwa" not in reply
    assert ("deleteMyCommands", {"scope": {"type": "chat", "chat_id": USER_CHAT}}) in telegram.calls


def test_user_is_refused_admin_commands_and_it_is_noted_once(fleet, telegram):  # noqa: F811
    connect_user(fleet, telegram, [fleet.location])
    for command in ("/przerwa", "/sondy", "/system", "/sondy"):
        assert telegram.say(command, chat=USER_CHAT) == [
            "To polecenie jest tylko dla administratora."
        ]
    with fleet.sessions() as db:
        denied = [x for x in db.scalars(select(AuditEvent)) if x.action == "access.denied"]
    assert len(denied) == 3 and all(x.details["via"] == "telegram" for x in denied)


def test_user_location_view_and_camera_test(fleet, telegram):  # noqa: F811
    other, other_device = second_location(fleet)
    connect_user(fleet, telegram, [fleet.location])
    text = telegram.say("/lokalizacja", chat=USER_CHAT)[0]
    assert "Magazyn" in text and "Letnia" not in text  # one own location: shown at once
    keys = buttons(telegram)
    assert any(k.startswith("test:") for k in keys) and not any(k.startswith("brk") for k in keys)
    device = next(k for k in keys if k.startswith("test:")).split(":")[1]
    telegram.press(f"test:{device}", chat=USER_CHAT)
    assert "Uruchomić test" in telegram.sent()[-1]["text"]
    telegram.press(f"testok:{device}", chat=USER_CHAT)
    assert "zlecony" in telegram.sent()[-1]["text"]
    with fleet.sessions() as db:
        assert db.scalar(select(ProbeCommand)) is not None
    # Another location's camera or location: refused even with a hand-made button.
    assert telegram.press(f"testok:{other_device}", chat=USER_CHAT) == ""
    assert "Nie masz dostępu" in telegram.sent()[-1]["text"]
    assert telegram.press(f"loc:{other}", chat=USER_CHAT).startswith("Nie masz dostępu")
    assert telegram.press(f"brkok:60:{fleet.location}", chat=USER_CHAT).startswith("To polecenie")


def test_settings_from_telegram(fleet, telegram):  # noqa: F811
    created = connect_user(fleet, telegram, [fleet.location])
    text = telegram.say("/ustawienia", chat=USER_CHAT)[0]
    assert "Twoje powiadomienia" in text and "set:sys" not in buttons(telegram)
    assert telegram.press("set:cam", chat=USER_CHAT) == "Zapisano"
    assert telegram.press("rem:0", chat=USER_CHAT) == "Zapisano"
    assert telegram.press("del:900", chat=USER_CHAT) == "Zapisano"
    assert telegram.press("set:sys", chat=USER_CHAT) == "Nie można tego zmienić."
    with fleet.sessions() as db:
        prefs = db.get(NotificationPreference, __import__("uuid").UUID(created["id"]))
        assert (prefs.camera_alarms, prefs.reminder_every_s, prefs.delay_s, prefs.system) == (
            False,
            0,
            900,
            True,
        )


def test_admin_keeps_a_channel_from_telegram(fleet, telegram):  # noqa: F811
    telegram.say("/start " + invite(fleet))
    telegram.say("/ustawienia")
    keys = buttons(telegram)
    # Probe and site alarms are always on for an administrator; channels stay in the panel.
    assert "set:site" not in keys and "set:sys" in keys
    assert not any("telegram" in k for k in keys)


def test_admin_service_break_with_confirmation(fleet, telegram):  # noqa: F811
    telegram.say("/start " + invite(fleet))
    telegram.say("/przerwa")
    assert f"brk:{fleet.location}" in buttons(telegram)
    telegram.press(f"brk:{fleet.location}")
    assert f"brkd:60:{fleet.location}" in buttons(telegram)
    telegram.press(f"brkd:60:{fleet.location}")
    assert "Potwierdzić?" in telegram.sent()[-1]["text"]
    with fleet.sessions() as db:
        assert db.scalar(select(MaintenanceWindow)) is None  # not before "Tak"
    telegram.press(f"brkok:60:{fleet.location}")
    assert "Przerwa trwa do" in telegram.sent()[-1]["text"]
    end = next(k for k in buttons(telegram) if k.startswith("brkend:"))
    telegram.press(f"brkok:60:{fleet.location}")
    assert "już trwa" in telegram.sent()[-1]["text"]
    telegram.press(end)
    assert "zakończona" in telegram.sent()[-1]["text"]
    with fleet.sessions() as db:
        window = db.scalar(select(MaintenanceWindow))
        assert window.cancelled_at is not None and "Telegram" in window.reason
        actions = {x.action for x in db.scalars(select(AuditEvent)) if "Telegram" in x.actor}
    assert {"maintenance.create", "maintenance.cancel"} <= actions


def test_admin_reads_probes_and_system(fleet, telegram):  # noqa: F811
    telegram.say("/start " + invite(fleet))
    probes = telegram.say("/sondy")[0]
    assert "Lokalizacje:" in probes and "Wersja" in probes
    system = telegram.say("/system")[0]
    assert system.startswith("Centrala ") and "Nieudane logowania (24 h): 0" in system


def test_role_change_takes_effect_at_the_next_press(fleet, telegram):  # noqa: F811
    created = connect_user(fleet, telegram, [fleet.location])
    with fleet.sessions() as db:
        db.get(Operator, __import__("uuid").UUID(created["id"])).active = False
        db.commit()
    with fleet.sessions() as db:
        device = db.scalar(select(Device))
    assert telegram.press(f"testok:{device.id}", chat=USER_CHAT) == "Nie masz dostępu."


def test_too_many_changes_are_slowed(fleet, telegram):  # noqa: F811
    telegram.say("/start " + invite(fleet))
    answers = [telegram.press("set:cam") for _ in range(14)]
    assert answers.count("Zapisano") == 12 and answers[-1].startswith("Za dużo")


def test_long_replies_are_cut_and_reads_are_limited(fleet, telegram):  # noqa: F811
    telegram.say("/start " + invite(fleet))
    telegram.bot.say(CHAT_ADMIN, "x\n" * 5000)
    assert len(telegram.sent()[-1]["text"]) <= 4100
    answers = [telegram.press(f"loc:{fleet.location}") for _ in range(14)]
    assert answers[-1].startswith("Za dużo")


def test_disabled_administrator_loses_the_menu(fleet, telegram):  # noqa: F811
    telegram.say("/start " + invite(fleet))
    telegram.say("/pomoc")
    with fleet.sessions() as db:
        db.scalar(select(Operator)).active = False
        db.commit()
    telegram.say("/pomoc")
    assert (
        "deleteMyCommands",
        {"scope": {"type": "chat", "chat_id": CHAT_ADMIN}},
    ) in telegram.calls
