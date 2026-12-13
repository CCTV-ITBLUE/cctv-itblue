"""Per-location overrides for alarm detection timing (unknown/stale thresholds)."""

import sqlalchemy as sa
from sqlalchemy import func

from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "alarm_location_settings",
        sa.Column("location_id", sa.Uuid(), primary_key=True),
        sa.Column("unknown_samples", sa.Integer()),
        sa.Column("unknown_after_s", sa.Integer()),
        sa.Column("stale_intervals", sa.Integer()),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["location_id"], ["locations.id"], ondelete="CASCADE"),
        sa.CheckConstraint(
            "unknown_samples IS NULL OR unknown_samples >= 1", name="ck_alarm_loc_unknown_samples"
        ),
        sa.CheckConstraint(
            "unknown_after_s IS NULL OR unknown_after_s >= 30", name="ck_alarm_loc_unknown_after_s"
        ),
        sa.CheckConstraint(
            "stale_intervals IS NULL OR stale_intervals >= 2", name="ck_alarm_loc_stale_intervals"
        ),
    )


def downgrade():
    op.drop_table("alarm_location_settings")
