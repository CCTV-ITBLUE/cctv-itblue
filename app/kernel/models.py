"""SQLAlchemy 2.0 data model for IT-BLUE CCTV.

Schema for the first application release. All timestamps are timezone-aware and stored
in UTC. Calendar aggregation uses the IANA timezone configured on Location.
"""

from __future__ import annotations

import enum
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    SmallInteger,
    String,
    Text,
    false,
    func,
    text,
    true,
)
from sqlalchemy import (
    Enum as SqlEnum,
)
from sqlalchemy import Uuid as UUID
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.types import TypeDecorator


def utc_now() -> datetime:
    """Return an aware UTC timestamp for client-side defaults."""
    return datetime.now(UTC)


def enum_values(enum_class: type[enum.Enum]) -> list[str]:
    """Persist enum values (lower-case API values), not Python member names."""
    return [str(item.value) for item in enum_class]


def db_enum(enum_class: type[enum.Enum], name: str) -> SqlEnum:
    return SqlEnum(
        enum_class,
        name=name,
        values_callable=enum_values,
        validate_strings=True,
        native_enum=False,
        create_constraint=True,
    )


class UTCDateTime(TypeDecorator):
    """UTC timestamp, also round-tripped correctly by SQLite tests."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def load_dialect_impl(self, dialect):
        return dialect.type_descriptor(DateTime(timezone=True))

    def process_bind_param(self, value, dialect):
        if value is not None:
            if value.tzinfo is None or value.utcoffset() is None:
                raise ValueError("Naive timestamps are forbidden")
            return value.astimezone(UTC)
        return None

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


JSON_TYPE = JSON().with_variant(JSONB(), "postgresql")


BIG_ID = BigInteger().with_variant(Integer, "sqlite")


class Base(DeclarativeBase):
    pass


class ProbeStatus(enum.StrEnum):
    UNASSIGNED = "unassigned"
    ONLINE = "online"
    OFFLINE = "offline"
    CONFLICT = "conflict"
    REVOKED = "revoked"


class DeviceStatus(enum.StrEnum):
    UNKNOWN = "unknown"
    ONLINE = "online"
    OFFLINE = "offline"
    AUTH_ERROR = "auth_error"
    STREAM_ERROR = "stream_error"


class TestOutcome(enum.StrEnum):
    UNKNOWN = "unknown"
    ONLINE = "online"
    OFFLINE = "offline"
    AUTH_ERROR = "auth_error"
    STREAM_ERROR = "stream_error"
    SKIPPED_AUTH_FROZEN = "skipped_auth_frozen"
    SKIPPED_MAINTENANCE = "skipped_maintenance"


class CommandType(enum.StrEnum):
    RUN_TESTS = "run_tests"
    REBOOT = "reboot"
    OTA_UPDATE = "ota_update"


class CommandStatus(enum.StrEnum):
    PENDING = "pending"
    DELIVERED = "delivered"
    COMPLETED = "completed"
    FAILED = "failed"


class Organization(Base):
    __tablename__ = "organizations"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    contact_email: Mapped[str | None] = mapped_column(String(200))
    contact_phone: Mapped[str | None] = mapped_column(String(50))
    sla_uptime_target: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    notes: Mapped[str | None] = mapped_column(Text)
    archived_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utc_now, server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        default=utc_now,
        server_default=func.now(),
        onupdate=utc_now,
        nullable=False,
    )

    locations: Mapped[list[Location]] = relationship(back_populates="organization")

    __table_args__ = (
        CheckConstraint(
            "sla_uptime_target IS NULL OR (sla_uptime_target >= 0 AND sla_uptime_target <= 100)",
            name="ck_organizations_sla_range",
        ),
    )


class Location(Base):
    __tablename__ = "locations"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="RESTRICT"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    address: Mapped[str | None] = mapped_column(String(300))
    config_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    timezone_name: Mapped[str] = mapped_column(
        String(64), default="Europe/Warsaw", server_default="Europe/Warsaw", nullable=False
    )
    scan_interval_s: Mapped[int] = mapped_column(
        Integer, default=300, server_default="300", nullable=False
    )
    # Reachability checks between full tests; 0 = off.
    quick_interval_s: Mapped[int] = mapped_column(
        Integer, default=10, server_default="10", nullable=False
    )
    archived_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utc_now, server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        default=utc_now,
        server_default=func.now(),
        onupdate=utc_now,
        nullable=False,
    )

    organization: Mapped[Organization] = relationship(back_populates="locations")
    probes: Mapped[list[Probe]] = relationship(back_populates="location")
    devices: Mapped[list[Device]] = relationship(back_populates="location")

    __table_args__ = (
        CheckConstraint(
            "scan_interval_s >= 30 AND scan_interval_s <= 86400",
            name="ck_locations_scan_interval",
        ),
        CheckConstraint(
            "quick_interval_s = 0 OR (quick_interval_s >= 5 AND quick_interval_s <= 300)",
            name="ck_locations_quick_interval",
        ),
        Index("ix_locations_organization_archived", "organization_id", "archived_at"),
    )


class Probe(Base):
    __tablename__ = "probes"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    location_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("locations.id", ondelete="SET NULL")
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    is_primary: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default="true", nullable=False
    )
    auth_token_hash: Mapped[str | None] = mapped_column(String(64), unique=True, index=True)
    identity_version: Mapped[int] = mapped_column(default=1, server_default="1")
    certificate_fingerprint: Mapped[str | None] = mapped_column(String(64), unique=True)
    previous_certificate_fingerprint: Mapped[str | None] = mapped_column(String(64), unique=True)
    assignment_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    draining_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    drained_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    token_revoked: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false", nullable=False
    )
    bound_instance_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), unique=True)
    hardware_fingerprint: Mapped[str | None] = mapped_column(String(128))
    mac_addresses: Mapped[list[str] | None] = mapped_column(JSON_TYPE)
    conflict_details: Mapped[dict[str, Any] | None] = mapped_column(JSON_TYPE)
    test_profile: Mapped[dict[str, Any] | None] = mapped_column(JSON_TYPE)  # etap 10
    conflict_seen_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    lan_ip: Mapped[str | None] = mapped_column(String(45))
    wan_ip: Mapped[str | None] = mapped_column(String(45))
    software_version: Mapped[str | None] = mapped_column(String(32))
    system_health: Mapped[dict[str, Any] | None] = mapped_column(JSON_TYPE)
    status: Mapped[ProbeStatus] = mapped_column(
        db_enum(ProbeStatus, "probe_status"),
        default=ProbeStatus.UNASSIGNED,
        server_default=ProbeStatus.UNASSIGNED.value,
        nullable=False,
    )
    status_changed_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    last_seen_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), index=True)
    # NULL = prepared (paired, no camera tasks yet); set = deployment confirmed in its location.
    activated_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    archived_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utc_now, server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        default=utc_now,
        server_default=func.now(),
        onupdate=utc_now,
        nullable=False,
    )

    location: Mapped[Location | None] = relationship(back_populates="probes")
    commands: Mapped[list[ProbeCommand]] = relationship(back_populates="probe")

    __table_args__ = (
        CheckConstraint(
            "(identity_version = 1 AND auth_token_hash IS NOT NULL AND "
            "certificate_fingerprint IS NULL) OR (identity_version = 2 AND "
            "auth_token_hash IS NULL AND certificate_fingerprint IS NOT NULL)",
            name="ck_probes_identity",
        ),
        Index(
            "uq_probes_v2_key",
            "hardware_fingerprint",
            unique=True,
            sqlite_where=text("identity_version = 2"),
            postgresql_where=text("identity_version = 2"),
        ),
        Index(
            "uq_probes_active_name",
            "name",
            unique=True,
            postgresql_where=text("archived_at IS NULL"),
            sqlite_where=text("archived_at IS NULL"),
        ),
        Index(
            "uq_probes_one_primary_per_location",
            "location_id",
            unique=True,
            postgresql_where=text(
                "is_primary = true AND location_id IS NOT NULL AND archived_at IS NULL"
            ),
            sqlite_where=text("is_primary = 1 AND location_id IS NOT NULL AND archived_at IS NULL"),
        ),
    )


class ProbeExtraLocation(Base):
    """A further location tested by a probe that stands in another one."""

    __tablename__ = "probe_extra_locations"

    location_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("locations.id", ondelete="RESTRICT"), primary_key=True
    )
    probe_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("probes.id", ondelete="RESTRICT"), index=True
    )
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)


class ProbeInvitation(Base):
    __tablename__ = "probe_invitations"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(100))
    secret_hash: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime(), index=True)
    rejected_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    instance_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    public_key_pem: Mapped[str | None] = mapped_column(Text)
    key_fingerprint: Mapped[str | None] = mapped_column(String(64))
    challenge: Mapped[str | None] = mapped_column(String(64))
    challenge_until: Mapped[datetime | None] = mapped_column(UTCDateTime())
    probe_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("probes.id", ondelete="RESTRICT"), unique=True
    )
    certificate_pem: Mapped[str | None] = mapped_column(Text)


class ProbeAssignmentPeriod(Base):
    __tablename__ = "probe_assignment_periods"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    probe_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("probes.id", ondelete="RESTRICT"), index=True
    )
    location_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("locations.id", ondelete="RESTRICT"))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)
    activated_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    closed_at: Mapped[datetime | None] = mapped_column(UTCDateTime())


class ProbeOutage(Base):
    """A stretch of probe silence: slots inside it are the probe's fault, not the camera's."""

    __tablename__ = "probe_outages"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    probe_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("probes.id", ondelete="RESTRICT"))
    started_at: Mapped[datetime] = mapped_column(UTCDateTime())
    ended_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    detected_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)

    __table_args__ = (
        CheckConstraint(
            "ended_at IS NULL OR ended_at >= started_at", name="ck_probe_outages_order"
        ),
        Index("ix_probe_outages_probe_started", "probe_id", "started_at"),
        Index(
            "uq_probe_outages_open",
            "probe_id",
            unique=True,
            postgresql_where=text("ended_at IS NULL"),
            sqlite_where=text("ended_at IS NULL"),
        ),
    )


class CentralLoad(Base):
    """What the central's server used in one minute, by service (0020). Kept a week."""

    __tablename__ = "central_load"

    started_at: Mapped[datetime] = mapped_column(UTCDateTime(), primary_key=True)
    period_s: Mapped[int] = mapped_column(Integer)
    cpu_avg: Mapped[float] = mapped_column(Float)
    cpu_max: Mapped[float] = mapped_column(Float)
    cores: Mapped[int] = mapped_column(SmallInteger)
    ram_used_mb: Mapped[int] = mapped_column(Integer)
    ram_total_mb: Mapped[int] = mapped_column(Integer)
    disk_free_mb: Mapped[int | None] = mapped_column(Integer)
    disk_total_mb: Mapped[int | None] = mapped_column(Integer)
    services: Mapped[dict | None] = mapped_column(JSON_TYPE)  # name -> {"cpu": %, "ram_mb"}
    requests: Mapped[int] = mapped_column(Integer)  # to the panel's and probes' API
    slow_ms: Mapped[float | None] = mapped_column(Float)  # 95 of 100 answered faster
    errors: Mapped[int] = mapped_column(Integer)  # answers 500 and above

    __table_args__ = (
        CheckConstraint("period_s >= 10 AND period_s <= 3600", name="ck_central_load_period"),
        CheckConstraint(
            "cpu_avg >= 0 AND cpu_avg <= 100 AND cpu_max >= 0 AND cpu_max <= 100",
            name="ck_central_load_cpu",
        ),
    )


class ProbeLoad(Base):
    """What one probe used over a few minutes, with how many cameras it watched (0019).

    Kept so the probe's capacity is judged from what it really did, not from a guess."""

    __tablename__ = "probe_load"

    probe_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("probes.id", ondelete="RESTRICT"), primary_key=True
    )
    started_at: Mapped[datetime] = mapped_column(UTCDateTime(), primary_key=True)
    period_s: Mapped[int] = mapped_column(Integer)
    cpu_avg: Mapped[float] = mapped_column(Float)
    cpu_max: Mapped[float] = mapped_column(Float)
    cores: Mapped[int] = mapped_column(SmallInteger)
    ram_used_mb: Mapped[int] = mapped_column(Integer)
    ram_total_mb: Mapped[int] = mapped_column(Integer)
    own_ram_mb: Mapped[int] = mapped_column(Integer)  # the probe program itself
    temp_max_c: Mapped[float | None] = mapped_column(Float)
    guarded: Mapped[int] = mapped_column(Integer)  # lasting connections
    patrolled: Mapped[int] = mapped_column(Integer)
    frames: Mapped[int] = mapped_column(Integer)  # frames looked at in the period
    frame_ms: Mapped[float | None] = mapped_column(Float)  # average work per frame
    lan_rx_kbps: Mapped[float | None] = mapped_column(Float)  # all cameras into the probe
    stream_drops: Mapped[int] = mapped_column(Integer)
    # 0020 (probe 1.9.0): average % of the whole probe by kind of work, memory by kind,
    # traffic out of the probe and live views at once. Empty in older rows.
    parts: Mapped[dict | None] = mapped_column(JSON_TYPE)
    ram_parts_mb: Mapped[dict | None] = mapped_column(JSON_TYPE)
    lan_tx_kbps: Mapped[float | None] = mapped_column(Float)
    live_streams: Mapped[int | None] = mapped_column(Integer)

    __table_args__ = (
        CheckConstraint("period_s >= 30 AND period_s <= 3600", name="ck_probe_load_period"),
        CheckConstraint(
            "cpu_avg >= 0 AND cpu_avg <= 100 AND cpu_max >= 0 AND cpu_max <= 100",
            name="ck_probe_load_cpu",
        ),
        CheckConstraint(
            "cores >= 1 AND ram_used_mb >= 0 AND ram_total_mb >= 1 AND own_ram_mb >= 0"
            " AND guarded >= 0 AND patrolled >= 0 AND frames >= 0 AND stream_drops >= 0"
            " AND (frame_ms IS NULL OR frame_ms >= 0)"
            " AND (lan_rx_kbps IS NULL OR lan_rx_kbps >= 0)",
            name="ck_probe_load_counts",
        ),
        Index("ix_probe_load_started_at", "started_at"),
    )


class ProbeUsage(Base):
    """Data exchanged between a probe and the central per day, as counted by the probe."""

    __tablename__ = "probe_usage"

    probe_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("probes.id", ondelete="RESTRICT"), primary_key=True
    )
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    # monitoring and preview cross the internet; network is everything on the probe's cards.
    category: Mapped[str] = mapped_column(String(16), primary_key=True)
    sent: Mapped[int] = mapped_column(BigInteger)
    received: Mapped[int] = mapped_column(BigInteger)
    first_at: Mapped[datetime] = mapped_column(UTCDateTime())
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime())

    __table_args__ = (
        CheckConstraint(
            "category IN ('monitoring', 'preview', 'network')", name="ck_probe_usage_category"
        ),
        CheckConstraint("sent >= 0 AND received >= 0", name="ck_probe_usage_bytes"),
    )


class Recorder(Base):
    __tablename__ = "recorders"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    location_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("locations.id", ondelete="RESTRICT"), index=True
    )
    name: Mapped[str] = mapped_column(String(200))
    ip_address: Mapped[str] = mapped_column(String(45))
    onvif_port: Mapped[int] = mapped_column(Integer)
    onvif_tls: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    username: Mapped[str | None] = mapped_column(String(100))
    password_encrypted: Mapped[str | None] = mapped_column(Text)
    config_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    last_checked_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    last_inspection: Mapped[dict | None] = mapped_column(JSON_TYPE)
    archived_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    recording_mode: Mapped[str] = mapped_column(
        String(20), default="continuous", server_default="continuous"
    )
    min_days: Mapped[int | None] = mapped_column(Integer)
    failed_checks: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    data_failures: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    data_ok_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    playback_ok_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    disks_seen: Mapped[list | None] = mapped_column(JSON_TYPE)
    test_profile: Mapped[dict[str, Any] | None] = mapped_column(JSON_TYPE)  # etap 10
    __table_args__ = (
        CheckConstraint("onvif_port BETWEEN 1 AND 65535", name="ck_recorder_port"),
        Index(
            "uq_recorders_active_endpoint",
            "location_id",
            "ip_address",
            "onvif_port",
            unique=True,
            postgresql_where=text("archived_at IS NULL"),
            sqlite_where=text("archived_at IS NULL"),
        ),
    )


class RecorderChannel(Base):
    """One camera input of a recorder and the last proof that it is being recorded."""

    __tablename__ = "recorder_channels"

    recorder_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("recorders.id", ondelete="CASCADE"), primary_key=True
    )
    channel: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    device_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("devices.id", ondelete="SET NULL"), index=True
    )
    linked_by_hand: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    watched: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    name: Mapped[str] = mapped_column(String(100), default="", server_default="")
    address: Mapped[str] = mapped_column(String(128), default="", server_default="")
    online: Mapped[bool | None] = mapped_column(Boolean)
    recording: Mapped[bool | None] = mapped_column(Boolean)
    recorded_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    excused_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    playback_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    playback_state: Mapped[str | None] = mapped_column(String(20))
    playback_failures: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    oldest_day: Mapped[date | None] = mapped_column(Date)
    missing_days: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)


class Device(Base):
    __tablename__ = "devices"

    service_notes: Mapped[str | None] = mapped_column(Text)
    scan_interval_s: Mapped[int | None] = mapped_column(Integer)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    location_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("locations.id", ondelete="RESTRICT"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    ip_address: Mapped[str] = mapped_column(String(45), nullable=False)
    rtsp_port: Mapped[int] = mapped_column(
        Integer, default=554, server_default="554", nullable=False
    )
    rtsp_path: Mapped[str] = mapped_column(
        String(300), default="/", server_default="/", nullable=False
    )
    camera_profile: Mapped[str] = mapped_column(String(10), default="rtsp", server_default="rtsp")
    onvif_port: Mapped[int] = mapped_column(Integer, default=80, server_default="80")
    onvif_tls: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    username: Mapped[str | None] = mapped_column(String(100))
    password_encrypted: Mapped[str | None] = mapped_column(Text)
    model: Mapped[str | None] = mapped_column(String(100))
    serial_number: Mapped[str | None] = mapped_column(String(150))
    status: Mapped[DeviceStatus] = mapped_column(
        db_enum(DeviceStatus, "device_status"),
        default=DeviceStatus.UNKNOWN,
        server_default=DeviceStatus.UNKNOWN.value,
        nullable=False,
    )
    status_changed_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    last_tested_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    last_success_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    credential_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    consecutive_auth_failures: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    auth_suspended_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    # Picture watching (migration 0019): off, patrol (a frame every 30-60 s) or guard (lasting).
    image_mode: Mapped[str] = mapped_column(String(10), default="patrol", server_default="patrol")
    # The normal picture is learned from results after this moment ("learn again").
    image_learn_from: Mapped[datetime | None] = mapped_column(UTCDateTime())
    # Etap 10: own exceptions from the probe's tests (empty: as the probe) and a running trial.
    test_profile: Mapped[dict[str, Any] | None] = mapped_column(JSON_TYPE)
    picture_trial: Mapped[dict[str, Any] | None] = mapped_column(JSON_TYPE)
    is_active: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default="true", nullable=False
    )
    archived_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utc_now, server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        default=utc_now,
        server_default=func.now(),
        onupdate=utc_now,
        nullable=False,
    )

    location: Mapped[Location] = relationship(back_populates="devices")
    logs: Mapped[list[TestLog]] = relationship(back_populates="device")

    __table_args__ = (
        CheckConstraint("rtsp_port >= 1 AND rtsp_port <= 65535", name="ck_devices_rtsp_port"),
        CheckConstraint(
            "scan_interval_s IS NULL OR (scan_interval_s >= 30 AND scan_interval_s <= 86400)",
            name="ck_devices_scan_interval",
        ),
        CheckConstraint(
            "consecutive_auth_failures >= 0",
            name="ck_devices_auth_failure_count",
        ),
        CheckConstraint("image_mode IN ('off', 'patrol', 'guard')", name="ck_devices_image_mode"),
        Index(
            "uq_devices_active_endpoint",
            "location_id",
            "ip_address",
            "rtsp_port",
            "rtsp_path",
            unique=True,
            postgresql_where=text("archived_at IS NULL"),
            sqlite_where=text("archived_at IS NULL"),
        ),
        Index("ix_devices_location_status", "location_id", "status"),
    )


class TestLog(Base):
    __tablename__ = "test_logs"

    id: Mapped[int] = mapped_column(BIG_ID, primary_key=True, autoincrement=True)
    result_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, unique=True)
    scheduled_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), index=True)
    policy_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("monitoring_policies.id", ondelete="RESTRICT")
    )
    cycle_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    device_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("devices.id", ondelete="RESTRICT"), nullable=False
    )
    probe_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("probes.id", ondelete="SET NULL"))
    assignment_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    tested_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    received_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utc_now, server_default=func.now(), nullable=False
    )
    ping_ok: Mapped[bool | None] = mapped_column(Boolean)
    tcp_rtsp_ok: Mapped[bool | None] = mapped_column(Boolean)
    auth_ok: Mapped[bool | None] = mapped_column(Boolean)
    frame_ok: Mapped[bool | None] = mapped_column(Boolean)
    latency_ms: Mapped[float | None] = mapped_column(Float)
    outcome: Mapped[TestOutcome] = mapped_column(
        db_enum(TestOutcome, "test_outcome"), nullable=False
    )
    detail: Mapped[str | None] = mapped_column(Text)
    # Numbers read from the decoded frame by the probe (migration 0019); never a picture.
    image_brightness: Mapped[float | None] = mapped_column(Float)
    image_contrast: Mapped[float | None] = mapped_column(Float)
    image_sharpness: Mapped[float | None] = mapped_column(Float)
    image_change: Mapped[float | None] = mapped_column(Float)  # between two frames
    image_night: Mapped[bool | None] = mapped_column(Boolean)

    device: Mapped[Device] = relationship(back_populates="logs")

    __table_args__ = (
        CheckConstraint("latency_ms IS NULL OR latency_ms >= 0", name="ck_test_logs_latency"),
        CheckConstraint(
            "(image_brightness IS NULL OR (image_brightness >= 0 AND image_brightness <= 255))"
            " AND (image_contrast IS NULL OR image_contrast >= 0)"
            " AND (image_sharpness IS NULL OR image_sharpness >= 0)"
            " AND (image_change IS NULL OR image_change >= 0)",
            name="ck_test_logs_image",
        ),
        Index("ix_test_logs_device_time", "device_id", "tested_at"),
        Index("ix_test_logs_tested_at", "tested_at"),
    )


class ProbeCommand(Base):
    __tablename__ = "probe_commands"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    probe_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("probes.id", ondelete="RESTRICT"), nullable=False
    )
    command: Mapped[CommandType] = mapped_column(
        db_enum(CommandType, "command_type"), nullable=False
    )
    payload: Mapped[dict[str, Any] | None] = mapped_column(JSON_TYPE)
    status: Mapped[CommandStatus] = mapped_column(
        db_enum(CommandStatus, "command_status"),
        default=CommandStatus.PENDING,
        server_default=CommandStatus.PENDING.value,
        nullable=False,
    )
    delivery_attempts: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    lease_until: Mapped[datetime | None] = mapped_column(UTCDateTime())
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utc_now, server_default=func.now(), nullable=False
    )
    delivered_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    completed_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    result_detail: Mapped[str | None] = mapped_column(Text)

    probe: Mapped[Probe] = relationship(back_populates="commands")

    __table_args__ = (
        CheckConstraint("delivery_attempts >= 0", name="ck_probe_commands_attempts"),
        Index("ix_probe_commands_pending", "probe_id", "status", "created_at"),
    )


class MonitoringPolicy(Base):
    """Immutable history; slots are anchored at starts_at, [start,end)."""

    __tablename__ = "monitoring_policies"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    device_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("devices.id", ondelete="RESTRICT"), index=True
    )
    starts_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    ends_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    interval_s: Mapped[int] = mapped_column(Integer, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False)
    __table_args__ = (
        CheckConstraint("interval_s >= 30 AND interval_s <= 86400", name="ck_policy_interval"),
        CheckConstraint("ends_at IS NULL OR ends_at >= starts_at", name="ck_policy_dates"),
        Index(
            "uq_policy_current",
            "device_id",
            unique=True,
            postgresql_where=text("ends_at IS NULL"),
            sqlite_where=text("ends_at IS NULL"),
        ),
    )


class MaintenanceWindow(Base):
    __tablename__ = "maintenance_windows"

    cancelled_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    device_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("devices.id", ondelete="RESTRICT"), index=True
    )
    location_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("locations.id", ondelete="RESTRICT", name="fk_maintenance_location"),
        index=True,
    )
    starts_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    ends_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    reason: Mapped[str] = mapped_column(String(300), nullable=False)
    __table_args__ = (
        CheckConstraint("ends_at > starts_at", name="ck_maintenance_dates"),
        CheckConstraint(
            "(device_id IS NULL) <> (location_id IS NULL)", name="ck_maintenance_scope"
        ),
    )

    @classmethod
    def covers_device(cls, device_id, location_id):
        return (cls.device_id == device_id) | (cls.location_id == location_id)


class ResultReceipt(Base):
    """Durable deduplication; survives raw-log retention."""

    __tablename__ = "result_receipts"
    result_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    payload_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    probe_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("probes.id", ondelete="RESTRICT"))
    received_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now, nullable=False)


class Operator(Base):
    __tablename__ = "operators"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    username: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(Text, nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    failed_logins: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    locked_until: Mapped[datetime | None] = mapped_column(UTCDateTime())
    # "admin": everything; "user": only the locations in operator_locations, no changes.
    role: Mapped[str] = mapped_column(String(20), default="admin", server_default="admin")
    display_name: Mapped[str | None] = mapped_column(String(150))
    panel_access: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())
    must_change_password: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false()
    )
    last_login_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    __table_args__ = (CheckConstraint("role IN ('admin', 'user')", name="ck_operators_role"),)


class OperatorLocation(Base):
    """A location a Użytkownik may see; administrators see every location."""

    __tablename__ = "operator_locations"
    operator_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("operators.id", ondelete="RESTRICT"), primary_key=True
    )
    location_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("locations.id", ondelete="RESTRICT"), primary_key=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)


class OperatorSession(Base):
    __tablename__ = "operator_sessions"
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    operator_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("operators.id", ondelete="RESTRICT"))
    csrf_token: Mapped[str] = mapped_column(String(64), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, index=True)


class AuditEvent(Base):
    __tablename__ = "audit_events"
    id: Mapped[int] = mapped_column(BIG_ID, primary_key=True, autoincrement=True)
    occurred_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now, index=True)
    actor: Mapped[str] = mapped_column(String(100), nullable=False)
    action: Mapped[str] = mapped_column(String(100), nullable=False)
    target_id: Mapped[str | None] = mapped_column(String(100))
    # Structured allowlisted metadata only; never credentials or raw request bodies.
    details: Mapped[dict | None] = mapped_column(JSON_TYPE)


class ScheduledObservation(Base):
    """Compact, durable SLA evidence after diagnostic logs have expired."""

    __tablename__ = "scheduled_observations"
    policy_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("monitoring_policies.id", ondelete="RESTRICT"), primary_key=True
    )
    scheduled_at: Mapped[datetime] = mapped_column(UTCDateTime(), primary_key=True)
    device_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("devices.id", ondelete="RESTRICT"), index=True
    )
    tested_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    latency_ms: Mapped[float | None] = mapped_column(Float)
    outcome: Mapped[TestOutcome] = mapped_column(
        db_enum(TestOutcome, "test_outcome"), nullable=False
    )


class KernelEvent(Base):
    """Transactional event log: facts without credentials, consumed independently."""

    __tablename__ = "kernel_events"
    id: Mapped[int] = mapped_column(BIG_ID, primary_key=True, autoincrement=True)
    topic: Mapped[str] = mapped_column(String(120), index=True)
    subject_id: Mapped[str] = mapped_column(String(100))
    occurred_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now, index=True)
    payload: Mapped[dict] = mapped_column(JSON_TYPE)


class EventReceipt(Base):
    __tablename__ = "kernel_event_receipts"
    module_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    event_id: Mapped[int] = mapped_column(ForeignKey("kernel_events.id"), primary_key=True)
    processed_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)


class KernelJob(Base):
    __tablename__ = "kernel_jobs"
    id: Mapped[str] = mapped_column(String(150), primary_key=True)
    last_started_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    last_success_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    last_error_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    error_code: Mapped[str | None] = mapped_column(String(100))
    run_count: Mapped[int] = mapped_column(Integer, default=0)
