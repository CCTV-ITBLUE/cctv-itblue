"""SQLAlchemy 2.0 data model for IT-BLUE CCTV.

Schema for the first application release. All timestamps are timezone-aware and stored
in UTC. Calendar aggregation uses the IANA timezone configured on Location.
"""

from __future__ import annotations

import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    func,
    text,
)
from sqlalchemy import Uuid as UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.kernel.models import (
    BIG_ID,
    Base,
    Device,
    Location,
    UTCDateTime,
    db_enum,
    utc_now,
)


class IncidentCause(enum.StrEnum):
    DEVICE_OFFLINE = "device_offline"
    AUTH_ERROR = "auth_error"
    STREAM_ERROR = "stream_error"
    PROBE_OFFLINE = "probe_offline"
    UNKNOWN = "unknown"
    DATA_STALE = "data_stale"
    PROBE_CONFLICT = "probe_conflict"
    PROBE_NEVER_SEEN = "probe_never_seen"
    PROBE_HEALTH = "probe_health"
    RECORDER_OFFLINE = "recorder_offline"
    RECORDER_AUTH = "recorder_auth"
    RECORDER_NO_DATA = "recorder_no_data"
    NOT_RECORDED = "not_recorded"
    PLAYBACK_FAILED = "playback_failed"
    DISK_FAILED = "disk_failed"
    DISK_SMART = "disk_smart"
    RETENTION_SHORT = "retention_short"
    DRILL = "drill"  # a test alarm sent from the panel (migration 0018)
    IMAGE_COVERED = "image_covered"  # covered, painted or blinded: seconds (migration 0019)
    IMAGE_MOVED = "image_moved"  # turned or moved: the whole scene changed and stayed so
    IMAGE_FROZEN = "image_frozen"  # the same frame again and again
    IMAGE_BLURRY = "image_blurry"  # clearly less sharp than normal for this camera


class Incident(Base):
    __tablename__ = "incidents"

    severity: Mapped[str] = mapped_column(String(20), default="critical", server_default="critical")
    closed_kind: Mapped[str | None] = mapped_column(String(30))
    assigned_to: Mapped[str | None] = mapped_column(String(100))
    muted_until: Mapped[datetime | None] = mapped_column(UTCDateTime())
    next_reminder_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    reminder_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    location_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("locations.id", ondelete="RESTRICT"), nullable=False
    )
    device_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("devices.id", ondelete="RESTRICT")
    )
    probe_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("probes.id", ondelete="SET NULL"))
    recorder_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("recorders.id", ondelete="RESTRICT"), index=True
    )
    channel: Mapped[int | None] = mapped_column(Integer)  # of the recorder; empty = all of it
    cause: Mapped[IncidentCause] = mapped_column(
        db_enum(IncidentCause, "incident_cause"), nullable=False
    )
    opened_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    last_observed_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    closed_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    acknowledged_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    notification_sent_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    acknowledged_by: Mapped[str | None] = mapped_column(String(200))
    is_planned_maintenance: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false", nullable=False
    )
    detail: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utc_now, server_default=func.now(), nullable=False
    )

    location: Mapped[Location] = relationship()
    device: Mapped[Device | None] = relationship()

    __table_args__ = (
        CheckConstraint(
            "closed_at IS NULL OR closed_at >= opened_at",
            name="ck_incidents_closed_after_opened",
        ),
        Index("ix_incidents_location_opened", "location_id", "opened_at"),
        Index(
            "ix_incidents_open",
            "location_id",
            "cause",
            postgresql_where=text("closed_at IS NULL"),
        ),
    )


class AlarmState(Base):
    __tablename__ = "alarm_states"
    device_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("devices.id"), primary_key=True)
    last_event_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    unknown_since: Mapped[datetime | None] = mapped_column(UTCDateTime())
    unknown_count: Mapped[int] = mapped_column(Integer, default=0)


class LocationAlarmSettings(Base):
    """Per-location overrides for alarm detection timing. NULL = use the ALARM_* defaults."""

    __tablename__ = "alarm_location_settings"
    location_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("locations.id", ondelete="CASCADE"), primary_key=True
    )
    unknown_samples: Mapped[int | None] = mapped_column(Integer)
    unknown_after_s: Mapped[int | None] = mapped_column(Integer)
    stale_intervals: Mapped[int | None] = mapped_column(Integer)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utc_now, onupdate=utc_now, server_default=func.now(), nullable=False
    )

    __table_args__ = (
        CheckConstraint(
            "unknown_samples IS NULL OR unknown_samples >= 1", name="ck_alarm_loc_unknown_samples"
        ),
        CheckConstraint(
            "unknown_after_s IS NULL OR unknown_after_s >= 30", name="ck_alarm_loc_unknown_after_s"
        ),
        CheckConstraint(
            "stale_intervals IS NULL OR stale_intervals >= 2", name="ck_alarm_loc_stale_intervals"
        ),
    )


class IncidentNote(Base):
    __tablename__ = "incident_notes"
    id: Mapped[int] = mapped_column(BIG_ID, primary_key=True, autoincrement=True)
    incident_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("incidents.id"), index=True)
    actor: Mapped[str] = mapped_column(String(100))
    body: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)
