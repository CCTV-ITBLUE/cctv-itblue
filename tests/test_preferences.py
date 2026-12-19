"""Each person's own notification settings: channels, kinds, reminders, delay, quiet, pause."""

import uuid
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select

from app.kernel.contracts import Context
from app.kernel.models import utc_now
from app.modules.alarms.models import Incident
from app.modules.alarms.service import sweep
from app.modules.notifications import daily
from app.modules.notifications.models import NotificationDelivery, NotificationPreference
from app.modules.notifications.preferences import defaults, quiet_now, verdict
from tests.conftest import failure, post, result, send
from tests.test_notifications import deliver, recipient
from tests.test_roles import person, ready_user, second_location
from tests.test_telegram_bot import invite, telegram  # noqa: F401

SETTINGS = {
    "telegram_on": True,
    "push_on": True,
    "email_mode": "live",
    "site_alarms": True,
    "camera_alarms": True,
    "recorder_alarms": True,
    "recoveries": True,
    "system": True,
    "reminder_every_s": None,
    "delay_s": 0,
    "quiet_on": False,
    "quiet_from": 1320,
    "quiet_until": 420,
    "location_ids": None,
}


def mine(fleet, client=None, **changes):
    response = (client or fleet.client).put(
        "/api/v1/notifications/me", json={**SETTINGS, **changes}
    )
    assert response.status_code == 200, response.text
    return response.json()


def titles(fleet):
    sent = []
    deliver(fleet, lambda cfg, t, m, id: sent.append(m["title"]))
    return sent


def statuses(fleet):
    with fleet.sessions() as db:
        return [(x.status, x.error_code) for x in db.scalars(select(NotificationDelivery))]


def test_nothing_changes_until_saved(fleet):
    recipient(fleet)
    view = fleet.client.get("/api/v1/notifications/me").json()
    assert not view["saved"] and view["settings"]["email_mode"] == "live"
    assert view["person"]["role"] == "admin" and len(view["targets"]) == 1
    send(fleet, failure(fleet))
    assert len(titles(fleet)) == 1


def test_camera_alarms_can_be_switched_off(fleet):
    recipient(fleet)
    recipient(fleet, "second@example.test")  # an e-mail channel stays, so saving is allowed
    mine(fleet, camera_alarms=False)
    send(fleet, failure(fleet))  # the gate camera
    assert titles(fleet) == []
    assert {x[1] for x in statuses(fleet)} == {"preference_kind"}


def test_email_off_and_daily_stop_live_messages(fleet):
    recipient(fleet)
    created = person(fleet, [fleet.location])
    post(
        fleet.client,
        "/notifications/targets",
        {
            "label": "Jan",
            "channel": "email",
            "address": "jan@example.test",
            "owner_id": created["id"],
        },
    )
    response = fleet.client.put(
        f"/api/v1/notifications/people/{created['id']}", json={**SETTINGS, "email_mode": "daily"}
    )
    assert response.status_code == 200
    send(fleet, failure(fleet))
    assert len(titles(fleet)) == 1  # only the administrator's live e-mail
    assert ("cancelled", "preference_channel") in statuses(fleet)


def test_last_administrator_channel_stays(fleet):
    recipient(fleet)
    refused = fleet.client.put("/api/v1/notifications/me", json={**SETTINGS, "email_mode": "off"})
    assert refused.status_code == 409
    # An administrator cannot drop probe and site alarms; a Użytkownik never gets system ones.
    assert mine(fleet, site_alarms=False)["settings"]["site_alarms"] is True


def test_pause_holds_camera_alarms_and_resumes(fleet):
    recipient(fleet)
    paused = fleet.client.post("/api/v1/notifications/me/pause", json={"minutes": 60}).json()
    assert paused["settings"]["paused_until"]
    send(fleet, failure(fleet))
    assert titles(fleet) == []
    with fleet.sessions() as db:
        item = db.scalar(select(NotificationDelivery))
        assert item.status == "pending" and item.next_attempt_at > utc_now() + timedelta(minutes=50)
        item.next_attempt_at = utc_now()
        db.commit()
    fleet.client.post("/api/v1/notifications/me/pause", json={"minutes": 0})
    assert len(titles(fleet)) == 1


def test_until_morning_ends_at_seven(fleet):
    view = fleet.client.post("/api/v1/notifications/me/pause", json={"minutes": None}).json()
    until = datetime.fromisoformat(view["settings"]["paused_until"]).astimezone(
        ZoneInfo("Europe/Warsaw")
    )
    assert (until.hour, until.minute) == (7, 0)
    assert until - utc_now() <= timedelta(hours=24)


def test_quiet_hours_hold_camera_alarms_but_not_site_ones(fleet):
    now = utc_now().astimezone(ZoneInfo("Europe/Warsaw"))
    start = (now.hour * 60 + now.minute - 60) % 1440
    end = (now.hour * 60 + now.minute + 60) % 1440
    prefs = defaults()
    prefs.quiet_on, prefs.quiet_from, prefs.quiet_until = True, start, end
    assert quiet_now(prefs, utc_now())

    class Event:
        kind = "opened"
        payload = {"device_id": "x", "location_id": "a"}

    class Site(Event):
        payload = {"location_id": "a"}

    assert verdict(prefs, "user", "telegram", Event(), "opened", None, utc_now())[0] == "wait"
    assert verdict(prefs, "user", "telegram", Site(), "opened", None, utc_now())[0] == "send"
    recipient(fleet)
    recipient(fleet, "second@example.test")
    mine(fleet, quiet_on=True, quiet_from=start, quiet_until=end)
    send(fleet, failure(fleet))
    assert titles(fleet) == []


def test_delay_lets_short_outages_pass(fleet):
    recipient(fleet)
    mine(fleet, delay_s=300)
    send(fleet, failure(fleet))
    assert titles(fleet) == []
    send(fleet, [result(fleet)])  # back in a minute
    assert titles(fleet) == []
    assert {x[1] for x in statuses(fleet)} <= {"short_break", None}


def test_no_reminders_when_chosen(fleet):
    recipient(fleet)
    send(fleet, failure(fleet))
    assert len(titles(fleet)) == 1
    mine(fleet, reminder_every_s=0)
    with fleet.sessions() as db:
        db.scalar(select(Incident)).next_reminder_at = utc_now() - timedelta(seconds=1)
        db.commit()
    sweep(Context(fleet.settings, fleet.sessions, fleet.app.state.modules, "alarms"))
    assert titles(fleet) == []
    assert ("cancelled", "preference_reminder") in statuses(fleet)


def test_user_narrows_only_own_locations(fleet):
    other, _ = second_location(fleet)
    client, created = ready_user(fleet, [fleet.location, other])
    view = client.get("/api/v1/notifications/me").json()
    assert {x["id"] for x in view["locations"]} == {fleet.location, other}
    saved = mine(fleet, client, location_ids=[other], system=True)
    assert saved["settings"]["location_ids"] == [other]
    assert saved["settings"]["system"] is False
    outsider = post(
        fleet.client, "/locations", {"name": "Obca", "organization_id": fleet.organization}
    )["id"]
    refused = client.put("/api/v1/notifications/me", json={**SETTINGS, "location_ids": [outsider]})
    assert refused.status_code == 422
    assert client.get(f"/api/v1/notifications/people/{created['id']}").status_code == 403
    post(
        fleet.client,
        "/notifications/targets",
        {
            "label": "Jan",
            "channel": "email",
            "address": "jan@example.test",
            "owner_id": created["id"],
        },
    )
    send(fleet, failure(fleet))  # in fleet.location, which Jan left out
    assert titles(fleet) == []


def test_estimate_counts_yesterday_with_new_settings(fleet):
    recipient(fleet)
    send(fleet, failure(fleet))
    titles(fleet)
    body = {**SETTINGS, "camera_alarms": False}
    estimate = fleet.client.post("/api/v1/notifications/me/estimate", json=body).json()
    assert estimate == {"before": 1, "after": 0}
    with fleet.sessions() as db:
        assert db.scalar(select(NotificationPreference)) is None  # a preview saves nothing


def test_daily_summary_once_after_seven(fleet, monkeypatch):
    created = person(fleet, [fleet.location])
    for address in ("jan@example.test", "jan2@example.test"):
        post(
            fleet.client,
            "/notifications/targets",
            {"label": "Jan", "channel": "email", "address": address, "owner_id": created["id"]},
        )
    response = fleet.client.put(
        f"/api/v1/notifications/people/{created['id']}", json={**SETTINGS, "email_mode": "daily"}
    )
    assert response.status_code == 200
    send(fleet, failure(fleet))
    titles(fleet)  # nothing live
    tz = ZoneInfo("Europe/Warsaw")
    morning = datetime.combine(utc_now().astimezone(tz).date(), datetime.min.time(), tz)
    monkeypatch.setattr(daily, "utc_now", lambda: morning + timedelta(hours=8))
    ctx = Context(fleet.settings, fleet.sessions, fleet.app.state.modules, "notifications")
    daily.send_daily(ctx)
    daily.send_daily(ctx)  # once a day
    sent = []
    deliver(fleet, lambda cfg, t, m, id: sent.append(m))
    assert len(sent) == 2  # one per e-mail address of the person
    assert sent[0]["title"].startswith("IT-BLUE CCTV — podsumowanie dnia")
    assert "awarie: 1" in sent[0]["body"] and "Magazyn" in sent[0]["body"]


def test_telegram_quiet_button_pauses_the_person(fleet, telegram):  # noqa: F811
    telegram.say("/start " + invite(fleet))
    replies = telegram.say("/cisza")
    assert "Na jak długo" in replies[0]
    answer = telegram.press("quiet:60")
    assert answer.startswith("Wstrzymane do")
    with fleet.sessions() as db:
        prefs = db.scalar(select(NotificationPreference))
        assert prefs.paused_until > utc_now() + timedelta(minutes=55)
    assert telegram.press("quiet:off") == "Powiadomienia wznowione."
    assert telegram.press("quiet:60", chat=777) == "Nie masz dostępu."


def test_people_route_is_for_administrators(fleet):
    assert fleet.client.get(f"/api/v1/notifications/people/{uuid.uuid4()}").status_code == 404


class Fake:
    def __init__(self, kind="opened", **payload):
        self.kind, self.payload = kind, {"location_id": "a", **payload}


class Open:
    def __init__(self, minutes):
        self.opened_at, self.closed_at = utc_now() - timedelta(minutes=minutes), None


def test_administrator_always_hears_site_alarms():
    prefs = defaults()
    prefs.location_ids, prefs.delay_s, prefs.reminder_every_s = ["b"], 900, 0
    prefs.paused_until = utc_now() + timedelta(hours=1)
    site, now = Fake(), utc_now()
    assert verdict(prefs, "admin", "telegram", site, "opened", Open(1), now)[0] == "send"
    assert verdict(prefs, "admin", "telegram", Fake("reminder"), "reminder", Open(1), now)[0] == (
        "send"
    )
    camera = Fake(device_id="x")
    assert verdict(prefs, "admin", "telegram", camera, "opened", Open(1), now)[0] == "cancel"
    # A Użytkownik's narrowing and threshold apply to site alarms too.
    assert verdict(prefs, "user", "telegram", site, "opened", Open(1), now)[0] == "cancel"


def test_after_a_pause_only_one_reminder_comes(fleet):
    recipient(fleet)
    send(fleet, failure(fleet))
    assert len(titles(fleet)) == 1
    fleet.client.post("/api/v1/notifications/me/pause", json={"minutes": 60})
    for _ in range(3):
        with fleet.sessions() as db:
            db.scalar(select(Incident)).next_reminder_at = utc_now() - timedelta(seconds=1)
            db.commit()
        sweep(Context(fleet.settings, fleet.sessions, fleet.app.state.modules, "alarms"))
    assert titles(fleet) == []
    fleet.client.post("/api/v1/notifications/me/pause", json={"minutes": 0})
    with fleet.sessions() as db:
        for item in db.scalars(select(NotificationDelivery)):
            item.next_attempt_at = utc_now()
        db.commit()
    sent = titles(fleet)
    assert len(sent) == 1 and "PRZYPOMNIENIE" in sent[0] or "PILNE" in sent[0]
    assert ("cancelled", "superseded") in statuses(fleet)


def test_no_reminders_means_none_even_urgent():
    prefs = defaults()
    prefs.reminder_every_s = 0
    urgent = Fake("reminder", device_id="x", escalated=True)
    assert verdict(prefs, "user", "telegram", urgent, "reminder", Open(90), utc_now()) == (
        "cancel",
        "preference_reminder",
    )


def test_admin_target_screen_keeps_the_last_channel(fleet):
    target = recipient(fleet)
    assert fleet.client.delete(f"/api/v1/notifications/targets/{target['id']}").status_code == 409


def test_equal_quiet_hours_are_refused(fleet):
    recipient(fleet)
    refused = fleet.client.put(
        "/api/v1/notifications/me",
        json={**SETTINGS, "quiet_on": True, "quiet_from": 600, "quiet_until": 600},
    )
    assert refused.status_code == 422


def test_administrator_locations_stay_all(fleet):
    other, _ = second_location(fleet)
    recipient(fleet)
    assert mine(fleet, location_ids=[other])["settings"]["location_ids"] is None


def test_administrator_cannot_remove_the_last_channel(fleet):
    target = recipient(fleet)
    refused = fleet.client.delete(f"/api/v1/notifications/me/targets/{target['id']}")
    assert refused.status_code == 409
    recipient(fleet, "second@example.test")
    assert (
        fleet.client.delete(f"/api/v1/notifications/me/targets/{target['id']}").status_code == 200
    )
