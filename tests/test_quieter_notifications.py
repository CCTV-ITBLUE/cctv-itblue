"""Fewer messages for one fault: grouped by location, no storm after a probe returns,
reminders that space out, and a standing backup warning once a week."""

import uuid
from datetime import timedelta

from sqlalchemy import select

from app.kernel.contracts import Context
from app.kernel.models import Device, KernelEvent, utc_now
from app.modules.alarms.models import Incident, IncidentCause
from app.modules.alarms.service import sweep
from app.modules.notifications.backup_watch import TOPIC
from app.modules.notifications.models import NotificationDelivery
from tests.conftest import failure, post, result, send
from tests.test_backup import watched  # noqa: F401
from tests.test_notifications import deliver, recipient


def camera(fleet, name, ip):
    return post(
        fleet.client,
        "/devices",
        {"location_id": fleet.location, "name": name, "ip_address": ip},
    )["id"]


def alarms(fleet):
    return Context(fleet.settings, fleet.sessions, fleet.app.state.modules, "alarms")


def open_causes(fleet):
    with fleet.sessions() as db:
        return sorted(
            (i.cause.value, str(i.device_id))
            for i in db.scalars(select(Incident).where(Incident.closed_at.is_(None)))
        )


def test_alarms_of_one_location_come_as_one_message(fleet):
    recipient(fleet)
    second = camera(fleet, "Winda", "192.0.2.43")
    messages = []
    send(fleet, failure(fleet, "stream_error"))
    send(fleet, failure(fleet, "stream_error", device_id=second))
    deliver(fleet, lambda cfg, t, m, id: messages.append(m))
    assert len(messages) == 1
    assert messages[0]["title"].startswith("AWARIA: 2 urządzenia — Magazyn")
    assert "• Brama:" in messages[0]["body"] and "• Winda:" in messages[0]["body"]
    with fleet.sessions() as db:
        statuses = [d.status for d in db.scalars(select(NotificationDelivery))]
        assert statuses == ["sent", "sent"]
        assert all(i.notification_sent_at for i in db.scalars(select(Incident)))
    send(fleet, [result(fleet), result(fleet, device_id=second)])
    deliver(fleet, lambda cfg, t, m, id: messages.append(m))
    assert len(messages) == 2
    assert messages[1]["title"].startswith("DZIAŁANIE PRZYWRÓCONE: 2 urządzenia")
    assert "przerwa" in messages[1]["body"]


def test_a_single_alarm_keeps_its_own_message_and_buttons(fleet):
    recipient(fleet)
    messages = []
    send(fleet, failure(fleet))
    deliver(fleet, lambda cfg, t, m, id: messages.append(m))
    assert len(messages) == 1 and messages[0]["title"].startswith("AWARIA: Brama")


def lost_probe(fleet, minutes_ago, back_minutes_ago=None):
    """The central lost the probe some minutes ago (and regained it, if given)."""
    now = utc_now()
    with fleet.sessions() as db:
        incident = Incident(
            location_id=uuid.UUID(fleet.location),
            probe_id=uuid.UUID(fleet.probe),
            cause=IncidentCause.PROBE_OFFLINE,
            opened_at=now - timedelta(minutes=minutes_ago),
            last_observed_at=now,
            severity="critical",
        )
        if back_minutes_ago is not None:
            incident.closed_at = now - timedelta(minutes=back_minutes_ago)
            incident.closed_kind = "recovered"
        db.add(incident)
        db.commit()


def test_tests_kept_during_a_probe_outage_open_no_new_alarms(fleet):
    second = camera(fleet, "Winda", "192.0.2.43")
    lost_probe(fleet, minutes_ago=30, back_minutes_ago=0)
    old = utc_now() - timedelta(minutes=20)
    kept = []
    for device in (fleet.device, second):
        for n in range(3):
            at = (old + timedelta(seconds=n)).isoformat()
            kept.append(result(fleet, "offline", device_id=device, tested_at=at))
    send(fleet, kept)
    sweep(alarms(fleet))
    assert open_causes(fleet) == []
    # A fresh failure after the return still counts.
    send(fleet, failure(fleet, "stream_error"))
    assert ("stream_error", fleet.device) in open_causes(fleet)


def test_no_missing_data_alarm_right_after_the_probe_returns(fleet):
    with fleet.sessions() as db:
        db.get(Device, uuid.UUID(fleet.device)).last_tested_at = utc_now() - timedelta(minutes=40)
        db.commit()
    lost_probe(fleet, minutes_ago=45, back_minutes_ago=1)
    sweep(alarms(fleet))
    assert "data_stale" not in [c for c, _ in open_causes(fleet)]
    with fleet.sessions() as db:  # still nothing many intervals after the return
        db.scalar(select(Incident)).closed_at = utc_now() - timedelta(minutes=30)
        db.commit()
    sweep(alarms(fleet))
    assert "data_stale" in [c for c, _ in open_causes(fleet)]


def test_reminders_wait_for_the_alarm_and_then_space_out(fleet):
    recipient(fleet)
    send(fleet, failure(fleet))
    sweep(alarms(fleet))  # not yet sent to anybody: no reminder
    with fleet.sessions() as db:
        incident = db.scalar(select(Incident))
        assert incident.reminder_count == 0 and incident.next_reminder_at is None
    deliver(fleet, lambda *a: None)
    gaps = []
    for _ in range(5):
        with fleet.sessions() as db:
            incident = db.scalar(select(Incident))
            incident.next_reminder_at = utc_now() - timedelta(seconds=1)
            db.commit()
        sweep(alarms(fleet))
        with fleet.sessions() as db:
            incident = db.scalar(select(Incident))
            gaps.append(round((incident.next_reminder_at - utc_now()).total_seconds() / 60))
    assert gaps == [60, 120, 240, 240, 240]


def test_reminders_of_one_location_go_out_together(fleet):
    second = camera(fleet, "Winda", "192.0.2.43")
    send(fleet, failure(fleet, "stream_error"))
    send(fleet, failure(fleet, "stream_error", device_id=second))
    now = utc_now()
    with fleet.sessions() as db:
        first, other = list(db.scalars(select(Incident).order_by(Incident.opened_at)))
        first.notification_sent_at = other.notification_sent_at = now - timedelta(hours=1)
        first.next_reminder_at = now - timedelta(seconds=1)
        other.next_reminder_at = now + timedelta(minutes=10)
        db.commit()
    sweep(alarms(fleet))
    with fleet.sessions() as db:
        reminders = db.scalars(
            select(KernelEvent).where(KernelEvent.topic == "alarm.reminder.v1")
        ).all()
        assert len(reminders) == 2


def test_standing_offsite_warning_comes_once_a_week(watched):  # noqa: F811
    watched.env.settings.module_overrides["operations"]["require_offsite"] = True
    watched.done()
    assert watched.look() == ["BRAK KOPII BAZY POZA SERWEREM"]

    def age(**ago):
        with watched.env.sessions() as db:
            event = db.scalar(
                select(KernelEvent)
                .where(KernelEvent.topic == TOPIC)
                .order_by(KernelEvent.id.desc())
                .limit(1)
            )
            event.occurred_at -= timedelta(**ago)
            db.commit()

    age(hours=25)
    assert len(watched.look()) == 1  # a day later: no repeat of a known choice
    age(days=7)
    assert len(watched.look()) == 2


def test_live_failure_while_the_probe_alarm_is_still_open_counts(fleet):
    lost_probe(fleet, minutes_ago=10)  # the central has not yet closed the probe alarm
    send(fleet, failure(fleet, "stream_error"))  # sent at once: not kept, so it counts
    assert ("stream_error", fleet.device) in open_causes(fleet)


def test_reminders_become_urgent_an_hour_after_the_alarm_went_out(fleet):
    recipient(fleet)
    send(fleet, failure(fleet))
    deliver(fleet, lambda *a: None)
    titles = []
    for sent_ago in (35, 65):
        with fleet.sessions() as db:
            incident = db.scalar(select(Incident))
            incident.opened_at = utc_now() - timedelta(hours=5)  # a start far back
            incident.notification_sent_at = utc_now() - timedelta(minutes=sent_ago)
            incident.next_reminder_at = utc_now() - timedelta(seconds=1)
            db.commit()
        sweep(alarms(fleet))
        deliver(fleet, lambda cfg, t, m, id: titles.append(m["title"]))
    assert titles[0].startswith("PRZYPOMNIENIE") and titles[1].startswith("PILNE")
