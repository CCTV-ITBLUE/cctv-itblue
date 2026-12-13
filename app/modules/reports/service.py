"""Transactions, schedules, incident lifecycle, and conservative SLA accounting."""

import math
from datetime import timedelta

from sqlalchemy import select

from app.kernel.models import (
    MaintenanceWindow,
    MonitoringPolicy,
    ProbeAssignmentPeriod,
    ProbeOutage,
    ScheduledObservation,
    TestOutcome,
    utc_now,
)


def probe_silence(db, device, start, end, now):
    """Intervals in which the probe serving this camera's location was silent.

    An outage only counts while that probe was assigned to the location, and an outage
    that is still open lasts until now.
    """
    if not device.location_id:
        return []
    periods = db.scalars(
        select(ProbeAssignmentPeriod).where(ProbeAssignmentPeriod.location_id == device.location_id)
    ).all()
    found = []
    for period in periods:
        for outage in db.scalars(
            select(ProbeOutage).where(
                ProbeOutage.probe_id == period.probe_id,
                ProbeOutage.started_at < end,
                (ProbeOutage.ended_at.is_(None) | (ProbeOutage.ended_at > start)),
            )
        ):
            begin = max(outage.started_at, period.created_at)
            finish = min(outage.ended_at or now, period.closed_at or now)
            if begin < finish:
                found.append((begin, finish))
    return found


def compute_sla(db, device, start, end, now=None):
    """Sample-based availability. Missing/unknown is never success; planned work excluded.

    Report only fully elapsed slots, to avoid marking an in-progress test missing.
    DST boundaries are converted by callers; slot scheduling is always UTC.
    """
    now = now or utc_now()
    end = min(end, now)
    policies = list(
        db.scalars(
            select(MonitoringPolicy)
            .where(
                MonitoringPolicy.device_id == device.id,
                MonitoringPolicy.starts_at < end,
                (MonitoringPolicy.ends_at.is_(None) | (MonitoringPolicy.ends_at > start)),
            )
            .order_by(MonitoringPolicy.starts_at)
        )
    )
    windows = list(
        db.scalars(
            select(MaintenanceWindow).where(
                MaintenanceWindow.covers_device(device.id, device.location_id),
                MaintenanceWindow.starts_at
                < end + timedelta(seconds=max((p.interval_s for p in policies), default=300)),
                MaintenanceWindow.ends_at > start,
                (
                    MaintenanceWindow.cancelled_at.is_(None)
                    | (MaintenanceWindow.cancelled_at > start)
                ),
            )
        )
    )
    observations = {
        (x.policy_id, x.scheduled_at): x
        for x in db.scalars(
            select(ScheduledObservation).where(
                ScheduledObservation.device_id == device.id,
                ScheduledObservation.scheduled_at >= start,
                ScheduledObservation.scheduled_at < end,
            )
        )
    }
    silence = probe_silence(db, device, start, end, now)
    expected = excluded = received = success = measured = failed = missing = probe_gap = 0
    counts = {"offline": 0, "auth_error": 0, "stream_error": 0}
    latencies = []
    outages = longest = run = 0
    last_slot_end = None
    for policy in policies:
        if not policy.enabled:
            run = 0
            continue
        k = max(0, math.ceil((start - policy.starts_at).total_seconds() / policy.interval_s))
        slot = policy.starts_at + timedelta(seconds=k * policy.interval_s)
        stop = min(end, policy.ends_at or end)
        while slot < stop:
            slot_end = min(
                slot + timedelta(seconds=policy.interval_s),
                policy.ends_at or (slot + timedelta(seconds=policy.interval_s)),
            )
            if slot_end > now:
                break
            if last_slot_end is not None and slot > last_slot_end:
                run = 0
            last_slot_end = slot_end
            expected += 1
            # Any overlap excludes the entire sampling slot; this is disclosed in reports.
            if any(
                w.starts_at < slot_end
                and min(w.ends_at, w.cancelled_at or w.ends_at) > slot
                and w.starts_at < min(w.ends_at, w.cancelled_at or w.ends_at)
                for w in windows
            ):
                excluded += 1
                run = 0
            else:
                observation = observations.get((policy.id, slot))
                outcome = observation.outcome if observation else None
                if outcome in counts:
                    counts[outcome] += 1
                if observation and observation.latency_ms is not None:
                    latencies.append(observation.latency_ms)
                received += bool(observation)
                missing += not bool(observation)
                # Missing during the probe's own silence: not evidence about the camera.
                probe_gap += not observation and any(b < slot_end and f > slot for b, f in silence)
                measured += outcome in (
                    TestOutcome.ONLINE,
                    TestOutcome.OFFLINE,
                    TestOutcome.AUTH_ERROR,
                    TestOutcome.STREAM_ERROR,
                )
                if outcome == TestOutcome.ONLINE:
                    success += 1
                    run = 0
                else:
                    failed += bool(observation)
                    if run == 0:
                        outages += 1
                    run += (slot_end - slot).total_seconds()
                    longest = max(longest, run)
            slot += timedelta(seconds=policy.interval_s)
    denominator = expected - excluded
    return {
        "device_id": str(device.id),
        "name": device.name,
        "expected_tests": expected,
        "excluded_tests": excluded,
        "received_tests": received,
        "successful_tests": success,
        "missing_tests": missing,
        "unavailable_tests": failed,
        # Additive split of "missing". uptime_percent stays conservative: a missing slot is
        # never a success. The camera-only figure leaves out slots lost to probe silence.
        "probe_unavailable_tests": probe_gap,
        "camera_missing_tests": missing - probe_gap,
        "uptime_percent_camera": round(100 * success / (denominator - probe_gap), 2)
        if denominator - probe_gap > 0
        else None,
        "uptime_percent": round(100 * success / denominator, 2) if denominator else None,
        "monitoring_coverage_percent": round(100 * measured / denominator, 2)
        if denominator
        else None,
        "incident_count": outages,
        "longest_outage_s": int(longest),
        "count_offline": counts["offline"],
        "count_auth_error": counts["auth_error"],
        "count_stream_error": counts["stream_error"],
        "avg_latency_ms": round(sum(latencies) / len(latencies), 2) if latencies else None,
    }
