"""SQLAlchemy 2.0 data model for IT-BLUE CCTV.

Schema for the first application release. All timestamps are timezone-aware and stored
in UTC. Calendar aggregation uses the IANA timezone configured on Location.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint,
    Date,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.kernel.models import (
    BIG_ID,
    Base,
    Device,
    UTCDateTime,
    utc_now,
)


class DailyStat(Base):
    __tablename__ = "daily_stats"

    id: Mapped[int] = mapped_column(BIG_ID, primary_key=True, autoincrement=True)
    device_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("devices.id", ondelete="RESTRICT"), nullable=False
    )
    date: Mapped[date] = mapped_column(Date, nullable=False)
    expected_tests: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    received_tests: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    successful_tests: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    missing_tests: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    excluded_tests: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    unavailable_tests: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    uptime_percent: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    monitoring_coverage_percent: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    avg_latency_ms: Mapped[float | None] = mapped_column(Float)
    count_offline: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    count_auth_error: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    count_stream_error: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    incident_count: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    longest_outage_s: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    calculated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utc_now, server_default=func.now(), nullable=False
    )

    device: Mapped[Device] = relationship()

    __table_args__ = (
        Index("ix_daily_stats_device_date", "device_id", "date", unique=True),
        CheckConstraint(
            "expected_tests >= 0 AND received_tests >= 0 AND successful_tests >= 0 "
            "AND missing_tests >= 0 AND excluded_tests >= 0 AND unavailable_tests >= 0 "
            "AND incident_count >= 0 AND longest_outage_s >= 0",
            name="ck_daily_stats_nonnegative",
        ),
        CheckConstraint(
            "uptime_percent IS NULL OR (uptime_percent >= 0 AND uptime_percent <= 100)",
            name="ck_daily_stats_uptime_range",
        ),
        CheckConstraint(
            "monitoring_coverage_percent IS NULL OR "
            "(monitoring_coverage_percent >= 0 AND monitoring_coverage_percent <= 100)",
            name="ck_daily_stats_coverage_range",
        ),
    )
