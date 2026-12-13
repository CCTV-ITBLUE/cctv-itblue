"""Recorder inventory within a location."""

import sqlalchemy as sa

from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "recorders",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "location_id",
            sa.Uuid(),
            sa.ForeignKey("locations.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("ip_address", sa.String(45), nullable=False),
        sa.Column("onvif_port", sa.Integer(), nullable=False),
        sa.Column("onvif_tls", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("username", sa.String(100)),
        sa.Column("password_encrypted", sa.Text()),
        sa.Column("archived_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("onvif_port BETWEEN 1 AND 65535", name="ck_recorder_port"),
    )
    op.create_index("ix_recorders_location_id", "recorders", ["location_id"])
    op.create_index(
        "uq_recorders_active_endpoint",
        "recorders",
        ["location_id", "ip_address", "onvif_port"],
        unique=True,
        postgresql_where=sa.text("archived_at IS NULL"),
        sqlite_where=sa.text("archived_at IS NULL"),
    )


def downgrade():
    op.drop_table("recorders")
