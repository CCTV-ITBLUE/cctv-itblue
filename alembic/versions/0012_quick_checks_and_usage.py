"""Quick camera checks per location and data usage per probe."""

import sqlalchemy as sa

from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("locations") as table:
        table.add_column(
            sa.Column("quick_interval_s", sa.Integer(), nullable=False, server_default="10")
        )
        table.create_check_constraint(
            "ck_locations_quick_interval",
            "quick_interval_s = 0 OR (quick_interval_s >= 5 AND quick_interval_s <= 300)",
        )
    op.create_table(
        "probe_usage",
        sa.Column(
            "probe_id", sa.Uuid(), sa.ForeignKey("probes.id", ondelete="RESTRICT"), nullable=False
        ),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("category", sa.String(16), nullable=False),
        sa.Column("sent", sa.BigInteger(), nullable=False),
        sa.Column("received", sa.BigInteger(), nullable=False),
        sa.Column("first_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("probe_id", "day", "category"),
        sa.CheckConstraint(
            "category IN ('monitoring', 'preview', 'network')", name="ck_probe_usage_category"
        ),
        sa.CheckConstraint("sent >= 0 AND received >= 0", name="ck_probe_usage_bytes"),
    )


def downgrade():
    op.drop_table("probe_usage")
    with op.batch_alter_table("locations") as table:
        table.drop_constraint("ck_locations_quick_interval", type_="check")
        table.drop_column("quick_interval_s")
