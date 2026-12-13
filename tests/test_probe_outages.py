import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app.kernel.models import Device, Probe, ProbeAssignmentPeriod, ProbeOutage, ProbeStatus
from app.kernel.models import TestOutcome as Outcome
from app.kernel.services import touch_probe
from app.modules.alarms.service import check_stale_probes
from app.modules.reports.service import compute_sla
from tests.test_sla import observation, setup_policy

START = datetime(2026, 1, 1, tzinfo=UTC)


def assign(db, fleet, created, closed=None):
    probe = db.get(Probe, uuid.UUID(fleet.probe))
    db.add(
        ProbeAssignmentPeriod(
            id=uuid.uuid4(),
            probe_id=probe.id,
            location_id=db.get(Device, uuid.UUID(fleet.device)).location_id,
            created_at=created,
            closed_at=closed,
        )
    )
    db.flush()
    return probe


def test_silence_is_recorded_from_last_contact_and_closed_on_return(fleet):
    now = datetime.now(UTC)
    with fleet.sessions() as db:
        probe = db.get(Probe, uuid.UUID(fleet.probe))
        seen = now - timedelta(minutes=10)
        probe.last_seen_at = seen
        probe.status = ProbeStatus.ONLINE
        db.commit()
        for _ in range(2):  # the second check must not open a second outage
            check_stale_probes(db, 180, now)
            db.commit()
        outage = db.scalar(select(ProbeOutage))
        assert db.query(ProbeOutage).count() == 1
        assert outage.started_at == seen and outage.ended_at is None and outage.detected_at >= seen
        touch_probe(db, probe, now + timedelta(seconds=30))
        db.commit()
        assert outage.ended_at == now + timedelta(seconds=30)
        touch_probe(db, probe, now + timedelta(seconds=90))  # ordinary heartbeat: nothing changes
        db.commit()
        assert db.query(ProbeOutage).count() == 1


def test_missing_slots_during_probe_silence_are_split_from_camera_gaps(fleet):
    end = START + timedelta(minutes=40)  # eight 5-minute slots
    with fleet.sessions() as db:
        device, policy = setup_policy(fleet, db, START)
        probe = assign(db, fleet, START - timedelta(days=1))
        # Slots 0-1 measured, 2-4 lost while the probe was silent, 5 lost with the probe up,
        # 6 measured offline, 7 measured online.
        for i, outcome in (
            (0, Outcome.ONLINE),
            (1, Outcome.ONLINE),
            (6, Outcome.OFFLINE),
            (7, Outcome.ONLINE),
        ):
            observation(db, device, policy, START + timedelta(minutes=5 * i), outcome)
        db.add(
            ProbeOutage(
                probe_id=probe.id,
                started_at=START + timedelta(minutes=9),
                ended_at=START + timedelta(minutes=24, seconds=30),
                detected_at=START + timedelta(minutes=12),
            )
        )
        db.commit()
        stats = compute_sla(db, device, START, end, now=end)
        assert stats["expected_tests"] == 8 and stats["missing_tests"] == 4
        assert stats["probe_unavailable_tests"] == 3 and stats["camera_missing_tests"] == 1
        assert stats["uptime_percent"] == 37.5  # conservative figure is unchanged: 3 / 8
        assert stats["uptime_percent_camera"] == 60.0  # 3 / (8 - 3)


def test_open_outage_runs_until_now_and_foreign_or_late_outages_do_not_count(fleet):
    end = START + timedelta(minutes=20)  # four slots, none measured
    with fleet.sessions() as db:
        device, policy = setup_policy(fleet, db, START)
        probe = assign(db, fleet, START - timedelta(days=1))
        db.add(
            ProbeOutage(
                probe_id=probe.id,
                started_at=START + timedelta(minutes=10),
                detected_at=START + timedelta(minutes=13),
            )
        )
        db.commit()
        stats = compute_sla(db, device, START, end, now=end)
        assert stats["missing_tests"] == 4 and stats["probe_unavailable_tests"] == 2
        # The same outage before the probe was assigned to this location is not its silence.
        period = db.scalar(select(ProbeAssignmentPeriod))
        period.created_at = START + timedelta(minutes=20)
        db.commit()
        again = compute_sla(db, device, START, end, now=end)
        assert again["probe_unavailable_tests"] == 0
        assert again["uptime_percent_camera"] == 0.0  # nothing succeeded, none excused


def test_report_has_no_probe_split_without_outages(fleet):
    with fleet.sessions() as db:
        device, policy = setup_policy(fleet, db, START)
        assign(db, fleet, START - timedelta(days=1))
        observation(db, device, policy, START, Outcome.ONLINE)
        db.commit()
        stats = compute_sla(
            db, device, START, START + timedelta(minutes=5), now=START + timedelta(minutes=5)
        )
        assert (
            stats["probe_unavailable_tests"] == 0
            and stats["uptime_percent_camera"] == stats["uptime_percent"]
        )
