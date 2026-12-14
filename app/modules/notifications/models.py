import uuid
from datetime import datetime

from sqlalchemy import Boolean, ForeignKey, Integer, String, Text, UniqueConstraint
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
