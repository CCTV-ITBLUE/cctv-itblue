"""Two-stage probe lifecycle: prepared (paired, no camera tasks) vs activated (deployed)."""

import sqlalchemy as sa

from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("probes", sa.Column("activated_at", sa.DateTime(timezone=True)))
    # Preserve current behavior for probes already assigned to a location: they were
    # already receiving camera tasks under the single-stage model, so treat them as
    # already deployed/activated rather than silently cutting off their monitoring.
    probes = sa.table(
        "probes", sa.column("activated_at"), sa.column("location_id"), sa.column("created_at")
    )
    op.execute(
        probes.update()
        .where(probes.c.location_id.is_not(None))
        .values(activated_at=probes.c.created_at)
    )


def downgrade():
    op.drop_column("probes", "activated_at")
