import uuid
from datetime import timedelta

import pytest
from sqlalchemy import select

from app.kernel.contracts import Context
from app.kernel.models import KernelEvent, MaintenanceWindow, Operator, utc_now
from app.kernel.runtime import consume
from app.modules.alarms.models import Incident
from app.modules.alarms.service import sweep
from app.modules.notifications.models import (
    NotificationAttempt,
    NotificationDelivery,
    NotificationEvent,
    NotificationTarget,
)
from app.modules.notifications.service import dispatch
from app.modules.notifications.settings import NotificationSettings
from app.modules.notifications.transports import DeliveryError, validate_push_endpoint
from tests.conftest import failure, post, result, send


def context(fleet):
    fleet.settings.public_base_url = "https://cctv.example.test"
    fleet.settings.module_overrides["notifications"] = {
        "notify_initial_delay_s": 0,
        "smtp_host": None,
        "smtp_from": None,
        "telegram_bot_token": None,
        "vapid_private_key": None,
    }
    return Context(fleet.settings, fleet.sessions, fleet.app.state.modules, "notifications")


def recipient(fleet, address="first@example.test"):
    return post(
        fleet.client,
        "/notifications/targets",
        {"label": address, "channel": "email", "address": address},
    )


def deliver(fleet, sender):
    ctx = context(fleet)
    consume(ctx)
    dispatch(ctx, sender=sender)


def deliveries(fleet):
    with fleet.sessions() as db:
        return list(
            db.scalars(select(NotificationDelivery).order_by(NotificationDelivery.created_at))
        )


def test_a1_full_context_link_and_recovery(fleet):
    recipient(fleet)
    messages = []
    send(fleet, failure(fleet))
    deliver(fleet, lambda cfg, t, m, id: messages.append(m))
    assert len(messages) == 1
    assert all(
        s in messages[0]["body"]
        for s in ["Firma testowa", "Magazyn", "Brama", "https://cctv.example.test/#/incidents/"]
    )
    assert "AWARIA" in messages[0]["title"]
    send(fleet, [result(fleet)])
    deliver(fleet, lambda cfg, t, m, id: messages.append(m))
    assert len(messages) == 2 and "PRZYWRÓCONE" in messages[1]["title"]
    assert "Czas przerwy:" in messages[1]["body"]
    assert "camera-secret" not in str(messages)


def test_a5_failure_does_not_rollback_other_recipient_or_retry_success(fleet):
    recipient(fleet)
    recipient(fleet, "second@example.test")
    sent = []
    send(fleet, failure(fleet))

    def sender(cfg, target, message, id):
        if target["address"].startswith("second"):
            raise DeliveryError("smtp_failed")
        sent.append(id)

    deliver(fleet, sender)
    rows = deliveries(fleet)
    assert sorted(x.status for x in rows) == ["retry", "sent"]
    assert len(sent) == 1
    with fleet.sessions() as db:
        retry = db.scalar(
            select(NotificationDelivery).where(NotificationDelivery.status == "retry")
        )
        retry.next_attempt_at = utc_now() - timedelta(seconds=1)
        db.commit()
    deliver(fleet, lambda cfg, t, m, id: sent.append(id))
    assert len(sent) == 2 and len(set(sent)) == 2
    assert all(x.status == "sent" for x in deliveries(fleet))
    with fleet.sessions() as db:
        assert len(list(db.scalars(select(NotificationAttempt)))) == 3


def test_a7_maintenance_delays_existing_incident_without_erasing_it(fleet):
    recipient(fleet)
    sent = []
    send(fleet, failure(fleet))
    with fleet.sessions() as db:
        db.add(
            MaintenanceWindow(
                device_id=uuid.UUID(fleet.device),
                starts_at=utc_now() - timedelta(seconds=1),
                ends_at=utc_now() + timedelta(minutes=10),
                reason="Test",
            )
        )
        db.commit()
    deliver(fleet, lambda *args: sent.append(args))
    assert not sent and deliveries(fleet)[0].attempts == 0
    with fleet.sessions() as db:
        db.scalar(select(MaintenanceWindow)).cancelled_at = utc_now()
        db.scalar(select(NotificationDelivery)).next_attempt_at = utc_now() - timedelta(seconds=1)
        db.commit()
    deliver(fleet, lambda *args: sent.append(args))
    assert len(sent) == 1


def test_unannounced_outage_one_summary_and_replay_deduplication(fleet):
    send(fleet, failure(fleet))
    with fleet.sessions() as db:
        db.scalar(select(Incident)).opened_at = utc_now() - timedelta(minutes=5)
        db.commit()
    recipient(fleet)
    # Create/replay the same endpoint twice while its original opening is still pending.
    recipient(fleet)
    send(fleet, [result(fleet)])
    messages = []
    deliver(fleet, lambda cfg, t, m, id: messages.append(m))
    assert len(messages) == 1 and "KRÓTKA PRZERWA" in messages[0]["title"]
    rows = deliveries(fleet)
    assert len(rows) == 2 and sorted(x.status for x in rows) == ["cancelled", "sent"]


def test_short_unannounced_break_stays_in_history_only(fleet):
    recipient(fleet)
    send(fleet, failure(fleet))
    send(fleet, [result(fleet)])
    messages = []
    deliver(fleet, lambda cfg, t, m, id: messages.append(m))
    assert messages == []
    rows = deliveries(fleet)
    assert sorted((x.status, x.error_code or "") for x in rows) == [
        ("cancelled", ""),
        ("cancelled", "short_break"),
    ]


def test_new_recipient_gets_no_old_outages(fleet):
    send(fleet, failure(fleet))
    send(fleet, [result(fleet)])
    messages = []
    sender = lambda cfg, t, m, id: messages.append(m)  # noqa: E731
    deliver(fleet, sender)
    recipient(fleet)
    deliver(fleet, sender)
    recipient(fleet, "second@example.test")
    deliver(fleet, sender)
    assert messages == []
    # What happens afterwards reaches both.
    send(fleet, failure(fleet))
    deliver(fleet, sender)
    send(fleet, [result(fleet)])
    deliver(fleet, sender)
    assert len(messages) == 4
    assert "Czas przerwy: 0 min" in messages[-1]["short"]


def test_new_recipient_gets_one_alarm_without_old_reminders(fleet):
    send(fleet, failure(fleet))
    messages = []
    sender = lambda cfg, t, m, id: messages.append(m["title"])  # noqa: E731
    deliver(fleet, sender)
    with fleet.sessions() as db:
        opened = db.scalar(select(NotificationEvent).where(NotificationEvent.kind == "opened"))
        event = KernelEvent(topic="alarm.reminder.v1", subject_id="x", payload=dict(opened.payload))
        db.add(event)
        db.commit()
    deliver(fleet, sender)
    recipient(fleet)
    for _ in range(3):
        deliver(fleet, sender)
    assert [title.split(":")[0] for title in messages] == ["AWARIA"]


def test_new_recipient_hears_about_the_end_of_a_running_outage(fleet):
    send(fleet, failure(fleet))
    messages = []
    sender = lambda cfg, t, m, id: messages.append(m["title"])  # noqa: E731
    deliver(fleet, sender)
    recipient(fleet)
    deliver(fleet, sender)
    send(fleet, [result(fleet)])
    deliver(fleet, sender)
    assert [title.split(":")[0] for title in messages] == ["AWARIA", "DZIAŁANIE PRZYWRÓCONE"]


def test_cause_change_and_archive_are_not_reported_as_recovery(fleet):
    recipient(fleet)
    messages = []
    send(fleet, failure(fleet))
    deliver(fleet, lambda cfg, t, m, id: messages.append(m))
    send(fleet, [result(fleet, "stream_error")])
    deliver(fleet, lambda cfg, t, m, id: messages.append(m))
    assert len(messages) == 2 and all("AWARIA" in m["title"] for m in messages)
    assert fleet.client.post("/api/v1/devices/" + fleet.device + "/archive").status_code == 200
    ctx = Context(fleet.settings, fleet.sessions, fleet.app.state.modules, "alarms")
    consume(ctx)
    deliver(fleet, lambda cfg, t, m, id: messages.append(m))
    assert len(messages) == 2


def test_reminders_escalate_and_acknowledgement_stops_them(fleet):
    recipient(fleet)
    messages = []
    send(fleet, failure(fleet))
    deliver(fleet, lambda cfg, t, m, id: messages.append(m))
    with fleet.sessions() as db:
        incident = db.scalar(select(Incident))
        id = str(incident.id)
        incident.opened_at = utc_now() - timedelta(minutes=65)
        incident.notification_sent_at = utc_now() - timedelta(minutes=65)  # urgent after an hour
        incident.next_reminder_at = utc_now() - timedelta(seconds=1)
        db.commit()
    sweep(Context(fleet.settings, fleet.sessions, fleet.app.state.modules, "alarms"))
    deliver(fleet, lambda cfg, t, m, id: messages.append(m))
    assert len(messages) == 2 and messages[-1]["title"].startswith("PILNE")
    fleet.client.post("/api/v1/incidents/" + id + "/ack")
    with fleet.sessions() as db:
        db.get(Incident, uuid.UUID(id)).next_reminder_at = utc_now() - timedelta(seconds=1)
        db.commit()
    sweep(Context(fleet.settings, fleet.sessions, fleet.app.state.modules, "alarms"))
    deliver(fleet, lambda cfg, t, m, id: messages.append(m))
    assert len(messages) == 2


def other_id(fleet):
    with fleet.sessions() as db:
        return db.scalar(select(Operator.id).where(Operator.username == "other"))


def test_target_encryption_auth_scope_and_test_button(fleet):
    target = recipient(fleet)
    with fleet.sessions() as db:
        row = db.get(NotificationTarget, uuid.UUID(target["id"]))
        assert "first@example.test" not in row.config_encrypted
        other = Operator(username="other", password_hash="unused", active=True)
        db.add(other)
        db.flush()
        row.owner_id = other.id
        db.commit()
    # An administrator looks after everyone's recipients (Użytkownicy → a person).
    listed = fleet.client.get(f"/api/v1/notifications/targets?owner_id={other_id(fleet)}").json()
    assert [x["id"] for x in listed] == [target["id"]]
    own = recipient(fleet, "own@example.test")
    assert fleet.client.post(f"/api/v1/notifications/targets/{own['id']}/test").status_code == 201
    messages = []
    deliver(fleet, lambda cfg, t, m, id: messages.append(m))
    assert len(messages) == 1 and "test powiadomienia" in messages[0]["title"]


@pytest.mark.parametrize(
    "url",
    [
        "http://fcm.googleapis.com/a",
        "https://127.0.0.1/x",
        "https://fcm.googleapis.com.evil.test/x",
        "https://fcm.googleapis.com:8443/x",
        "https://user@fcm.googleapis.com/x",
    ],
)
def test_push_endpoint_cannot_target_arbitrary_network(url):
    with pytest.raises(ValueError):
        validate_push_endpoint(url, NotificationSettings(_env_file=None))


def test_expired_lease_can_be_retried_and_old_sent_never_replays(fleet):
    recipient(fleet)
    send(fleet, failure(fleet))
    deliver(fleet, lambda *args: (_ for _ in ()).throw(DeliveryError("temporary")))
    with fleet.sessions() as db:
        item = db.scalar(select(NotificationDelivery))
        item.status = "sending"
        item.lease_until = utc_now() - timedelta(seconds=1)
        item.next_attempt_at = utc_now() - timedelta(seconds=1)
        db.commit()
    sent = []
    deliver(fleet, lambda *args: sent.append(args))
    deliver(fleet, lambda *args: sent.append(args))
    assert len(sent) == 1 and deliveries(fleet)[0].status == "sent"


def test_real_push_encoding_uses_generated_keys_and_no_redirects(monkeypatch):
    import base64

    import requests

    from app.modules.notifications.transports import webpush
    from scripts.configure_notifications import vapid_keys

    private, public = vapid_keys()
    _, subscriber_public = vapid_keys()
    cfg = NotificationSettings(
        _env_file=None,
        vapid_private_key=private,
        vapid_public_key=public,
        vapid_subject="mailto:admin@example.test",
    )
    captured = []

    def request(session, method, url, **kwargs):
        captured.append((method, url, kwargs))
        response = requests.Response()
        response.status_code = 201
        response._content = b""
        return response

    monkeypatch.setattr(requests.Session, "request", request)
    webpush(
        cfg,
        {
            "endpoint": "https://fcm.googleapis.com/test-only",
            "keys": {
                "p256dh": subscriber_public,
                "auth": base64.urlsafe_b64encode(b"0123456789abcdef").decode(),
            },
        },
        {"title": "Próba", "short": "Wiadomość kontrolna", "path": "/#/notifications"},
        uuid.uuid4(),
    )
    assert len(captured) == 1
    method, url, kwargs = captured[0]
    assert kwargs["allow_redirects"] is False
    assert "authorization" in {k.lower() for k in kwargs["headers"]}
    assert {k.lower(): v for k, v in kwargs["headers"].items()}["urgency"] == "high"
    assert b"Wiadomo" not in bytes(kwargs["data"])  # Body was actually encrypted.


def test_smtp_adapter_starttls_and_message_id_without_network(monkeypatch):
    from app.modules.notifications.transports import email

    calls = []

    class SMTP:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def ehlo(self):
            calls.append("ehlo")

        def starttls(self, context):
            calls.append("tls")

        def login(self, *args):
            calls.append("login")

        def send_message(self, msg):
            calls.append(msg)

    monkeypatch.setattr("app.modules.notifications.transports.smtplib.SMTP", SMTP)
    cfg = NotificationSettings(
        _env_file=None,
        smtp_host="test",
        smtp_from="sender@example.test",
        smtp_user="test",
        smtp_password="fake-test-only",
    )
    id = uuid.uuid4()
    email(cfg, {"address": "receiver@example.test"}, {"title": "Alarm", "body": "Kamera Brama"}, id)
    assert calls[:4] == ["ehlo", "tls", "ehlo", "login"]
    assert str(id) in calls[-1]["Message-ID"] and "Kamera Brama" in calls[-1].get_content()


def test_telegram_rate_limit_is_retryable_without_real_request(monkeypatch):
    import httpx

    from app.modules.notifications.transports import telegram

    class Client:
        def __init__(self, **kwargs):
            assert kwargs["follow_redirects"] is False

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def post(self, *args, **kwargs):
            return httpx.Response(429, json={"parameters": {"retry_after": 120}})

    monkeypatch.setattr("app.modules.notifications.transports.httpx.Client", Client)
    cfg = NotificationSettings(_env_file=None, telegram_bot_token="123:fake_test_token")
    with pytest.raises(DeliveryError) as error:
        telegram(cfg, {"chat_id": "123"}, {"title": "Próba", "body": "Test"}, uuid.uuid4())
    assert error.value.retry_after == 120 and not error.value.permanent


def test_unmute_wakes_deferred_delivery(fleet):
    recipient(fleet)
    send(fleet, failure(fleet))
    id = fleet.client.get("/api/v1/incidents?state=open").json()[0]["id"]
    fleet.client.post("/api/v1/incidents/" + id + "/mute", json={"minutes": 60})
    sent = []
    deliver(fleet, lambda *args: sent.append(args))
    assert not sent
    fleet.client.post("/api/v1/incidents/" + id + "/mute", json={"minutes": 0})
    deliver(fleet, lambda *args: sent.append(args))
    assert len(sent) == 1


def test_site_alarm_waits_while_the_probe_itself_is_out_of_contact(fleet):
    from app.kernel.models import Probe

    recipient(fleet)
    other = post(
        fleet.client,
        "/devices",
        {"location_id": fleet.location, "name": "Rampa", "ip_address": "192.0.2.43"},
    )["id"]
    send(fleet, failure(fleet))
    send(fleet, failure(fleet, device_id=other))
    with fleet.sessions() as db:
        probe = db.get(Probe, uuid.UUID(fleet.probe))
        probe.last_seen_at = utc_now() - timedelta(minutes=10)
        db.commit()
    sweep(Context(fleet.settings, fleet.sessions, fleet.app.state.modules, "alarms"))
    messages = []
    deliver(fleet, lambda cfg, t, m, id: messages.append(m["short"] + m["body"]))
    assert messages and all("Utrata kontaktu z sondą" in m for m in messages)
    with fleet.sessions() as db:
        site = db.scalar(select(Incident).where(Incident.detail == "cameras_unreachable"))
        assert site.closed_at is None and site.notification_sent_at is None
