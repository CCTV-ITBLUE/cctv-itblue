"""History of probe silence, so SLA can tell a dead probe from a dead camera."""

import sqlalchemy as sa

from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "probe_outages",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "probe_id", sa.Uuid(), sa.ForeignKey("probes.id", ondelete="RESTRICT"), nullable=False
        ),
        # Last contact before the silence began; the outage is never earlier than this.
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        # NULL while the probe is still silent.
        sa.Column("ended_at", sa.DateTime(timezone=True)),
        sa.Column("detected_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "ended_at IS NULL OR ended_at >= started_at", name="ck_probe_outages_order"
        ),
    )
    op.create_index("ix_probe_outages_probe_started", "probe_outages", ["probe_id", "started_at"])
    open_only = sa.text("ended_at IS NULL")
    op.create_index(
        "uq_probe_outages_open",
        "probe_outages",
        ["probe_id"],
        unique=True,
        postgresql_where=open_only,
        sqlite_where=open_only,
    )


def downgrade():
    op.drop_index("uq_probe_outages_open", table_name="probe_outages")
    op.drop_index("ix_probe_outages_probe_started", table_name="probe_outages")
    op.drop_table("probe_outages")
