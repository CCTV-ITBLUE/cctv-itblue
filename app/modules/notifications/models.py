import uuid
from datetime import date, datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    ForeignKey,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    false,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.kernel.models import BIG_ID, JSON_TYPE, Base, UTCDateTime, utc_now


class NotificationTarget(Base):
    __tablename__ = "notification_targets"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    owner_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("operators.id"))
    label: Mapped[str] = mapped_column(String(150))
    channel: Mapped[str] = mapped_column(String(30))
    fingerprint: Mapped[str] = mapped_column(String(64), unique=True)
    config_encrypted: Mapped[str] = mapped_column(Text)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    location_ids: Mapped[list | None] = mapped_column(JSON_TYPE)
    minimum_severity: Mapped[str] = mapped_column(String(20), default="warning")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)


class NotificationChannel(Base):
    __tablename__ = "notification_channels"
    channel: Mapped[str] = mapped_column(String(30), primary_key=True)
    config_encrypted: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)


class NotificationEvent(Base):
    __tablename__ = "notification_events"
    id: Mapped[int] = mapped_column(ForeignKey("kernel_events.id"), primary_key=True)
    kind: Mapped[str] = mapped_column(String(30))
    payload: Mapped[dict] = mapped_column(JSON_TYPE)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)
    fanned_out: Mapped[bool] = mapped_column(Boolean, default=False, index=True)


class NotificationDelivery(Base):
    __tablename__ = "notification_deliveries"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    event_id: Mapped[int] = mapped_column(ForeignKey("notification_events.id"), index=True)
    target_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("notification_targets.id"), index=True)
    dedup_key: Mapped[str] = mapped_column(String(140))
    status: Mapped[str] = mapped_column(String(30), default="pending", index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now, index=True)
    lease_until: Mapped[datetime | None] = mapped_column(UTCDateTime())
    accepted_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    error_code: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)
    __table_args__ = (
        UniqueConstraint("event_id", "target_id", name="uq_notification_delivery"),
        UniqueConstraint("dedup_key", "target_id", name="uq_notification_lifecycle"),
    )


class NotificationAttempt(Base):
    __tablename__ = "notification_attempts"
    id: Mapped[int] = mapped_column(BIG_ID, primary_key=True, autoincrement=True)
    delivery_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("notification_deliveries.id"), index=True
    )
    number: Mapped[int] = mapped_column(Integer)
    started_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    status: Mapped[str] = mapped_column(String(30), default="started")
    error_code: Mapped[str | None] = mapped_column(String(100))


class NotificationPreference(Base):
    """One person's settings. No row: today's behaviour (everything, central's reminders)."""

    __tablename__ = "notification_preferences"
    operator_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("operators.id", ondelete="RESTRICT"), primary_key=True
    )
    telegram_on: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())
    push_on: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())
    email_mode: Mapped[str] = mapped_column(String(10), default="live", server_default="live")
    site_alarms: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())
    camera_alarms: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())
    recorder_alarms: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())
    recoveries: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())
    system: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())
    reminder_every_s: Mapped[int | None] = mapped_column(Integer)
    delay_s: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    quiet_on: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    quiet_from: Mapped[int] = mapped_column(SmallInteger, default=1320, server_default="1320")
    quiet_until: Mapped[int] = mapped_column(SmallInteger, default=420, server_default="420")
    timezone_name: Mapped[str] = mapped_column(
        String(64), default="Europe/Warsaw", server_default="Europe/Warsaw"
    )
    paused_until: Mapped[datetime | None] = mapped_column(UTCDateTime())
    location_ids: Mapped[list | None] = mapped_column(JSON_TYPE)
    summary_sent_on: Mapped[date | None] = mapped_column(Date)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now, onupdate=utc_now)
    __table_args__ = (
        CheckConstraint(
            "email_mode IN ('live', 'daily', 'off')", name="ck_notification_preferences_email"
        ),
        CheckConstraint(
            "reminder_every_s IS NULL OR reminder_every_s IN (0, 1800, 3600, 14400)",
            name="ck_notification_preferences_reminder",
        ),
        CheckConstraint("delay_s IN (0, 300, 900)", name="ck_notification_preferences_delay"),
        CheckConstraint(
            "quiet_from BETWEEN 0 AND 1439 AND quiet_until BETWEEN 0 AND 1439",
            name="ck_notification_preferences_quiet",
        ),
    )
