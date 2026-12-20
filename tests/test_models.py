from sqlalchemy import BigInteger, Date
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import configure_mappers
from sqlalchemy.schema import CreateTable

from app.kernel.models import Base, Device
from app.kernel.models import TestLog as LogModel
from app.modules.reports.models import DailyStat


def test_schema_preserves_reporting_and_security_history() -> None:
    assert set(Base.metadata.tables) == {
        "organizations",
        "locations",
        "operator_locations",
        "probes",
        "probe_invitations",
        "probe_assignment_periods",
        "probe_extra_locations",
        "probe_outages",
        "probe_usage",
        "probe_load",
        "central_load",
        "devices",
        "test_logs",
        "daily_stats",
        "incidents",
        "probe_commands",
        "monitoring_policies",
        "maintenance_windows",
        "result_receipts",
        "operators",
        "operator_sessions",
        "audit_events",
        "scheduled_observations",
        "kernel_events",
        "kernel_event_receipts",
        "kernel_jobs",
        "alarm_states",
        "incident_notes",
        "notification_targets",
        "notification_preferences",
        "notification_events",
        "notification_deliveries",
        "notification_attempts",
        "notification_channels",
        "recorder_channels",
        "recorders",
        "alarm_location_settings",
    }


def test_mass_tables_use_bigint_keys() -> None:
    assert isinstance(LogModel.__table__.c.id.type, BigInteger)
    assert isinstance(DailyStat.__table__.c.id.type, BigInteger)


def test_daily_stat_uses_calendar_date() -> None:
    assert isinstance(DailyStat.__table__.c.date.type, Date)


def test_enums_persist_api_values() -> None:
    assert Device.__table__.c.status.type.enums == [
        "unknown",
        "online",
        "offline",
        "auth_error",
        "stream_error",
    ]


def test_timestamps_are_timezone_aware() -> None:
    assert Device.__table__.c.created_at.type.timezone is True
    assert LogModel.__table__.c.tested_at.type.timezone is True


def test_result_id_is_unique_for_idempotent_replay() -> None:
    assert LogModel.__table__.c.result_id.unique is True


def test_all_mappers_and_postgresql_ddl_compile() -> None:
    configure_mappers()
    dialect = postgresql.dialect()
    for table in Base.metadata.sorted_tables:
        assert str(CreateTable(table).compile(dialect=dialect))
