"""Load by kind of work, every minute, for a week (central 1.19.0, probe 1.9.0).

probe_load gets what each kind of work used (tests, picture watching, live view, ...), the
probe's own traffic out and its live streams. central_load is the same for the central's
server: processor, memory and disk, each service on its own, requests and their speed.
Older rows keep empty new columns. Nothing here holds an address, a picture or a password.
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None

JSON = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade():
    with op.batch_alter_table("probe_load") as batch_op:
        batch_op.add_column(sa.Column("parts", JSON, nullable=True))
        batch_op.add_column(sa.Column("ram_parts_mb", JSON, nullable=True))
        batch_op.add_column(sa.Column("lan_tx_kbps", sa.Float(), nullable=True))
        batch_op.add_column(sa.Column("live_streams", sa.Integer(), nullable=True))
    op.create_table(
        "central_load",
        sa.Column("started_at", sa.DateTime(timezone=True), primary_key=True),
        sa.Column("period_s", sa.Integer(), nullable=False),
        sa.Column("cpu_avg", sa.Float(), nullable=False),
        sa.Column("cpu_max", sa.Float(), nullable=False),
        sa.Column("cores", sa.SmallInteger(), nullable=False),
        sa.Column("ram_used_mb", sa.Integer(), nullable=False),
        sa.Column("ram_total_mb", sa.Integer(), nullable=False),
        sa.Column("disk_free_mb", sa.Integer(), nullable=True),
        sa.Column("disk_total_mb", sa.Integer(), nullable=True),
        sa.Column("services", JSON, nullable=True),
        sa.Column("requests", sa.Integer(), nullable=False),
        sa.Column("slow_ms", sa.Float(), nullable=True),
        sa.Column("errors", sa.Integer(), nullable=False),
        sa.CheckConstraint("period_s >= 10 AND period_s <= 3600", name="ck_central_load_period"),
        sa.CheckConstraint(
            "cpu_avg >= 0 AND cpu_avg <= 100 AND cpu_max >= 0 AND cpu_max <= 100",
            name="ck_central_load_cpu",
        ),
    )


def downgrade():
    """The central's load history and the split of the probes' load are lost."""
    op.drop_table("central_load")
    with op.batch_alter_table("probe_load") as batch_op:
        batch_op.drop_column("live_streams")
        batch_op.drop_column("lan_tx_kbps")
        batch_op.drop_column("ram_parts_mb")
        batch_op.drop_column("parts")
