import uuid
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from app.kernel.models import (
    Device,
    MaintenanceWindow,
    MonitoringPolicy,
    Probe,
    ProbeStatus,
    ScheduledObservation,
    utc_now,
)
from app.kernel.models import TestOutcome as Outcome
from app.kernel.services import revise_policy, touch_probe
from app.modules.alarms.service import check_stale_probes
from app.modules.reports.jobs import aggregate_days, retain
from app.modules.reports.models import DailyStat
from app.modules.reports.service import compute_sla
from tests.conftest import result, send


def setup_policy(fleet, db, start, interval=300):
    device = db.get(Device, uuid.UUID(fleet.device))
    policy = db.get(MonitoringPolicy, uuid.UUID(fleet.policy_id))
    policy.starts_at = start
    policy.interval_s = interval
    device.created_at = start
    db.flush()
    return device, policy


def observation(db, device, policy, slot, outcome, latency=None):
    db.add(
        ScheduledObservation(
            device_id=device.id,
            policy_id=policy.id,
            scheduled_at=slot,
            tested_at=slot + timedelta(seconds=3),
            outcome=outcome,
            latency_ms=latency,
        )
    )


@pytest.mark.parametrize("scope", ["device_id", "location_id"])
def test_missing_unknown_failed_and_maintenance_have_distinct_counts(fleet, scope):
    start = datetime(2026, 1, 1, tzinfo=UTC)
    end = start + timedelta(minutes=30)
    with fleet.sessions() as db:
        device, policy = setup_policy(fleet, db, start)
        outcomes = [Outcome.ONLINE, Outcome.AUTH_ERROR, Outcome.UNKNOWN, Outcome.OFFLINE]
        for i, outcome in enumerate(outcomes):
            observation(
                db,
                device,
                policy,
                start + timedelta(minutes=5 * i),
                outcome,
                20 if i == 0 else None,
            )
        db.add(
            MaintenanceWindow(
                **{scope: device.id if scope == "device_id" else device.location_id},
                starts_at=start + timedelta(minutes=20),
                ends_at=start + timedelta(minutes=25),
                reason="Przegląd",
            )
        )
        db.commit()
        stats = compute_sla(db, device, start, end, now=end)
        assert stats["expected_tests"] == 6 and stats["excluded_tests"] == 1
        assert stats["received_tests"] == 4 and stats["missing_tests"] == 1
        assert stats["uptime_percent"] == 20 and stats["monitoring_coverage_percent"] == 60
        assert stats["count_auth_error"] == 1 and stats["count_offline"] == 1
        assert stats["avg_latency_ms"] == 20
        assert stats["incident_count"] == 2 and stats["longest_outage_s"] == 900


def test_policy_history_cannot_be_rewritten_by_new_interval(fleet):
    start = datetime(2026, 1, 1, tzinfo=UTC)
    with fleet.sessions() as db:
        device, policy = setup_policy(fleet, db, start)
        revise_policy(db, device, 600, start + timedelta(minutes=15))
        device.is_active = False
        revise_policy(db, device, 600, start + timedelta(minutes=35))
        db.commit()
        stats = compute_sla(
            db, device, start, start + timedelta(hours=1), now=start + timedelta(hours=2)
        )
        assert stats["expected_tests"] == 5
        assert len(list(db.scalars(select(MonitoringPolicy)))) == 3


def test_only_elapsed_slots_count_and_empty_is_null(fleet):
    start = datetime(2026, 1, 1, tzinfo=UTC)
    with fleet.sessions() as db:
        device, policy = setup_policy(fleet, db, start)
        assert (
            compute_sla(
                db, device, start, start + timedelta(days=1), now=start + timedelta(seconds=90)
            )["uptime_percent"]
            is None
        )
        stats = compute_sla(
            db, device, start, start + timedelta(days=1), now=start + timedelta(seconds=310)
        )
        assert stats["expected_tests"] == 1 and stats["uptime_percent"] == 0


def test_dst_days_have_23_and_25_hours(fleet):
    tz = ZoneInfo("Europe/Warsaw")
    for day, hours in [(date(2026, 3, 29), 23), (date(2026, 10, 25), 25)]:
        start = datetime.combine(day, time.min, tzinfo=tz).astimezone(UTC)
        end = datetime.combine(day + timedelta(days=1), time.min, tzinfo=tz).astimezone(UTC)
        with fleet.sessions() as db:
            device, policy = setup_policy(fleet, db, start, 3600)
            stats = compute_sla(db, device, start, end, now=end + timedelta(days=1))
            assert stats["expected_tests"] == hours


def test_midnight_slot_belongs_to_day_it_started(fleet):
    start = datetime(2026, 1, 1, 23, 59, tzinfo=UTC)
    midnight = start + timedelta(minutes=1)
    with fleet.sessions() as db:
        device, policy = setup_policy(fleet, db, start)
        db.add(
            MaintenanceWindow(
                device_id=device.id,
                starts_at=midnight + timedelta(minutes=1),
                ends_at=midnight + timedelta(minutes=2),
                reason="Serwis",
            )
        )
        db.flush()
        stats = compute_sla(db, device, start, midnight, now=midnight + timedelta(hours=1))
        assert stats["expected_tests"] == 1 and stats["excluded_tests"] == 1


def test_raw_retention_preserves_sla_and_receipts(fleet):
    slot = fleet.starts_at
    send(
        fleet,
        [
            result(
                fleet,
                policy_id=fleet.policy_id,
                scheduled_at=slot.isoformat(),
                tested_at=(slot + timedelta(seconds=10)).isoformat(),
            )
        ],
    )
    with fleet.sessions() as db:
        device = db.get(Device, uuid.UUID(fleet.device))
        before = compute_sla(db, device, slot, slot + timedelta(minutes=5))
        deleted = retain(db, fleet.settings, now=utc_now() + timedelta(days=32))
        db.commit()
        after = compute_sla(db, device, slot, slot + timedelta(minutes=5))
        assert deleted == 1 and before == after


def test_worker_opens_and_closes_one_probe_incident(fleet):
    now = utc_now()
    with fleet.sessions() as db:
        probe = db.get(Probe, uuid.UUID(fleet.probe))
        probe.last_seen_at = now - timedelta(minutes=10)
        db.commit()
        check_stale_probes(db, 180, now)
        db.commit()
        check_stale_probes(db, 180, now)
        db.commit()
        assert probe.status == ProbeStatus.OFFLINE
        touch_probe(db, probe, now + timedelta(seconds=10))
        db.commit()
        check_stale_probes(db, 180, now + timedelta(seconds=10))
        db.commit()
        assert probe.status == ProbeStatus.ONLINE
    rows = fleet.client.get("/api/v1/incidents").json()
    assert len(rows) == 1 and rows[0]["closed_at"] is not None


def test_daily_aggregation_is_repeatable(fleet):
    now = utc_now()
    with fleet.sessions() as db:
        device, policy = setup_policy(fleet, db, now - timedelta(days=2))
        db.commit()
        aggregate_days(db, fleet.settings, now)
        db.commit()
        first = [(x.date, x.expected_tests) for x in db.scalars(select(DailyStat))]
        aggregate_days(db, fleet.settings, now)
        db.commit()
        assert first == [(x.date, x.expected_tests) for x in db.scalars(select(DailyStat))]
        assert len(first) == 2
