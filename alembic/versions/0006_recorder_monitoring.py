"""Store the last periodic read of each recorder."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "recorders", sa.Column("config_version", sa.Integer(), server_default="1", nullable=False)
    )
    op.add_column("recorders", sa.Column("last_checked_at", sa.DateTime(timezone=True)))
    op.add_column(
        "recorders",
        sa.Column("last_inspection", sa.JSON().with_variant(postgresql.JSONB(), "postgresql")),
    )


def downgrade():
    op.drop_column("recorders", "last_inspection")
    op.drop_column("recorders", "last_checked_at")
    op.drop_column("recorders", "config_version")
