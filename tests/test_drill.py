"""Stage 5: a drill goes along the real notification path, and a channel that stops is told."""

import uuid
from datetime import timedelta

from sqlalchemy import select

from app.kernel.models import Operator, utc_now
from app.modules.alarms.models import Incident, IncidentCause
from app.modules.alarms.service import DRILL_S, sweep
from app.modules.notifications.daily import summary
from app.modules.notifications.models import NotificationDelivery, NotificationTarget
from app.modules.notifications.preferences import preferences
from app.modules.notifications.transports import DeliveryError
from tests.conftest import failure, send
from tests.test_notifications import deliver, recipient
from tests.test_quieter_notifications import alarms
from tests.test_roles import ready_user


def drill(fleet):
    response = fleet.client.post(f"/api/v1/locations/{fleet.location}/drill")
    assert response.status_code == 201, response.text
    return response.json()["id"]


def test_drill_reaches_people_marked_as_a_test_and_shows_its_result(fleet):
    recipient(fleet)
    incident = drill(fleet)
    messages = []
    deliver(fleet, lambda cfg, t, m, id: messages.append(m))
    assert len(messages) == 1
    assert messages[0]["title"].startswith("PRÓBA ALARMU: Próbny alarm — Magazyn")
    assert "nic się nie zepsuło" in messages[0]["body"]
    assert "Ostatni poprawny test" not in messages[0]["body"]
    result = fleet.client.get(f"/api/v1/notifications/incidents/{incident}/deliveries").json()
    assert result["drill"] is True and not result["acknowledged_at"]
    (row,) = result["deliveries"]
    assert row["status"] == "sent" and row["channel"] == "email" and row["after_s"] >= 0
    # A second drill of the same place waits for the first.
    again = fleet.client.post(f"/api/v1/locations/{fleet.location}/drill")
    assert again.status_code == 409


def test_accepting_a_drill_ends_it_without_a_recovery_message(fleet):
    recipient(fleet)
    incident = drill(fleet)
    messages = []
    deliver(fleet, lambda cfg, t, m, id: messages.append(m))
    assert fleet.client.post(f"/api/v1/incidents/{incident}/ack").status_code == 200
    deliver(fleet, lambda cfg, t, m, id: messages.append(m))
    assert len(messages) == 1
    with fleet.sessions() as db:
        found = db.get(Incident, uuid.UUID(incident))
        assert found.closed_at is None and found.acknowledged_by  # keeps going to the others
        found.opened_at -= timedelta(seconds=DRILL_S + 1)  # its 10 minutes have passed
        db.commit()
    sweep(alarms(fleet))
    deliver(fleet, lambda cfg, t, m, id: messages.append(m))
    assert len(messages) == 1  # no "DZIAŁANIE PRZYWRÓCONE" for a test
    result = fleet.client.get(f"/api/v1/notifications/incidents/{incident}/deliveries").json()
    assert result["acknowledged_at"] and result["closed_kind"] == "drill_done"


def test_accepting_a_drill_at_once_does_not_cancel_held_messages(fleet):
    recipient(fleet)
    incident = drill(fleet)
    assert fleet.client.post(f"/api/v1/incidents/{incident}/ack").status_code == 200
    messages = []
    deliver(fleet, lambda cfg, t, m, id: messages.append(m))
    assert len(messages) == 1 and messages[0]["title"].startswith("PRÓBA ALARMU")


def test_unaccepted_drill_ends_by_itself_and_never_reminds(fleet):
    recipient(fleet)
    incident = drill(fleet)
    deliver(fleet, lambda cfg, t, m, id: None)
    sweep(alarms(fleet), utc_now() + timedelta(seconds=DRILL_S - 30))
    with fleet.sessions() as db:
        found = db.get(Incident, uuid.UUID(incident))
        assert found.closed_at is None and found.reminder_count == 0
    sweep(alarms(fleet), utc_now() + timedelta(seconds=DRILL_S + 1))
    with fleet.sessions() as db:
        found = db.get(Incident, uuid.UUID(incident))
        assert found.closed_kind == "drill_over" and found.reminder_count == 0


def test_drill_is_not_grouped_with_a_real_alarm(fleet):
    recipient(fleet)
    send(fleet, failure(fleet, "stream_error"))
    drill(fleet)
    messages = []
    deliver(fleet, lambda cfg, t, m, id: messages.append(m))
    titles = sorted(m["title"] for m in messages)
    assert len(titles) == 2
    assert titles[0].startswith("AWARIA: Brama") and titles[1].startswith("PRÓBA ALARMU")


def test_only_an_administrator_sends_a_drill_of_a_live_location(fleet):
    member, _ = ready_user(fleet, [fleet.location])
    assert member.post(f"/api/v1/locations/{fleet.location}/drill").status_code == 403
    assert member.get("/api/v1/notifications/incidents/x/deliveries").status_code in {403, 422}
    missing = fleet.client.post(f"/api/v1/locations/{uuid.uuid4()}/drill")
    assert missing.status_code == 404


def test_daily_summary_leaves_drills_out(fleet):
    drill(fleet)
    with fleet.sessions() as db:
        admin = db.scalar(select(Operator))
        _, short, body = summary(db, admin, preferences(db, admin.id), utc_now())
        assert short == "Bez awarii w ciągu ostatniej doby." and "Próbny" not in body
        assert db.scalar(select(Incident).where(Incident.cause == IncidentCause.DRILL))


def failing(code, permanent=True):
    def sender(cfg, target, message, delivery_id):
        if target.get("address") == "broken@example.test":
            raise DeliveryError(code, permanent=permanent)

    return sender


def test_a_channel_that_stops_is_told_through_the_other_and_shown(fleet):
    recipient(fleet, "broken@example.test")
    recipient(fleet, "works@example.test")
    send(fleet, failure(fleet))
    told = []

    def sender(cfg, target, message, delivery_id):
        if target.get("address") == "broken@example.test":
            raise DeliveryError("recipient_rejected", permanent=True)
        told.append(message)

    deliver(fleet, sender)
    deliver(fleet, sender)  # the warning goes out on the next pass
    titles = [m["title"] for m in told]
    assert any(t.startswith("AWARIA") for t in titles)
    warning = [m for m in told if "KANAŁ POWIADOMIEŃ NIE DZIAŁA" in m["title"]]
    assert len(warning) == 1 and "broken@example.test" in warning[0]["short"]
    shown = fleet.client.get("/api/v1/notifications/me/broken").json()
    assert [x["label"] for x in shown["broken"]] == ["broken@example.test"]
    # Told once a day, not at every failed message.
    send(fleet, failure(fleet, "stream_error"))
    deliver(fleet, sender)
    deliver(fleet, sender)
    assert len([m for m in told if "KANAŁ POWIADOMIEŃ" in m["title"]]) == 1


def test_a_blocked_bot_switches_the_channel_off_and_it_is_still_shown(fleet):
    recipient(fleet, "broken@example.test")
    send(fleet, failure(fleet))
    deliver(fleet, failing("telegram_blocked"))
    with fleet.sessions() as db:
        target = db.scalar(
            select(NotificationTarget).where(NotificationTarget.label == "broken@example.test")
        )
        assert target.enabled is False
        statuses = [d.status for d in db.scalars(select(NotificationDelivery))]
        assert "dead" in statuses
    shown = fleet.client.get("/api/v1/notifications/me/broken").json()
    assert shown["broken"][0]["enabled"] is False
    assert "zablokowany" in shown["broken"][0]["reason"]


def test_a_channel_switched_off_by_a_person_is_not_shown_as_broken(fleet):
    target = recipient(fleet, "works@example.test")
    send(fleet, failure(fleet))
    deliver(fleet, lambda cfg, t, m, id: None)
    assert fleet.client.delete(f"/api/v1/notifications/targets/{target['id']}").status_code
    assert fleet.client.get("/api/v1/notifications/me/broken").json()["broken"] == []


def test_panel_offers_the_drill_its_result_and_the_channel_warning():
    def text(path):
        return open(path, encoding="utf-8").read()

    place = text("app/modules/workspace/static/location.js")
    assert "button('Wyślij próbny alarm','location-drill',loc.id)" in place
    actions = text("app/modules/workspace/static/actions.js")
    assert "api(`/locations/${id}/drill`,'POST')" in actions
    incident = text("app/modules/alarms/static/index.js")
    assert "/notifications/incidents/${i.id}/deliveries" in incident
    assert "if(sdk.isAdmin())deliveries(i)" in incident
    channels = text("app/modules/notifications/static/index.js")
    assert "sdk.widget({id:'channels'" in channels and "top:true" in channels
    shell = text("app/static/app.js")
    assert "new Set(['channels'])" in shell and "Boolean(w.top)===top" in shell
    teraz = text("app/modules/workspace/static/now.js")
    assert teraz.index('id="dashboard-top"') < teraz.index('id="dashboard-widgets"')


def test_a_channel_connected_again_is_no_longer_shown(fleet):
    recipient(fleet, "broken@example.test")
    send(fleet, failure(fleet))
    deliver(fleet, failing("telegram_blocked"))
    with fleet.sessions() as db:
        target = db.scalar(
            select(NotificationTarget).where(NotificationTarget.label == "broken@example.test")
        )
        target.enabled = True  # the person connected the same chat or phone again
        db.commit()
    assert fleet.client.get("/api/v1/notifications/me/broken").json()["broken"] == []
