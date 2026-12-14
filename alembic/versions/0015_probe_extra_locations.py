"""One probe may test more than one location."""

import sqlalchemy as sa

from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "probe_extra_locations",
        sa.Column("location_id", sa.Uuid(), nullable=False),
        sa.Column("probe_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["location_id"], ["locations.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["probe_id"], ["probes.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("location_id"),
    )
    op.create_index("ix_probe_extra_locations_probe_id", "probe_extra_locations", ["probe_id"])


def downgrade():
    op.drop_index("ix_probe_extra_locations_probe_id", table_name="probe_extra_locations")
    op.drop_table("probe_extra_locations")
