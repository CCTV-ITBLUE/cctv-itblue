"""Recording, disk and playback checks of recorders, with their alarms."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None

OLD = (
    "device_offline",
    "auth_error",
    "stream_error",
    "probe_offline",
    "unknown",
    "data_stale",
    "probe_conflict",
    "probe_never_seen",
    "probe_health",
)
NEW = (
    "recorder_offline",
    "recorder_auth",
    "recorder_no_data",
    "not_recorded",
    "playback_failed",
    "disk_failed",
    "disk_smart",
    "retention_short",
)


def cause_type(values):
    return sa.Enum(*values, name="incident_cause", native_enum=False, create_constraint=True)


def upgrade():
    json = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")
    moment = sa.DateTime(timezone=True)
    for column in (
        sa.Column("recording_mode", sa.String(20), server_default="continuous", nullable=False),
        sa.Column("min_days", sa.Integer()),
        sa.Column("failed_checks", sa.Integer(), server_default="0", nullable=False),
        sa.Column("data_failures", sa.Integer(), server_default="0", nullable=False),
        sa.Column("data_ok_at", moment),
        sa.Column("playback_ok_at", moment),
        sa.Column("disks_seen", json),
    ):
        op.add_column("recorders", column)
    op.create_table(
        "recorder_channels",
        sa.Column(
            "recorder_id",
            sa.Uuid(),
            sa.ForeignKey("recorders.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("channel", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("device_id", sa.Uuid(), sa.ForeignKey("devices.id", ondelete="SET NULL")),
        sa.Column("linked_by_hand", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("watched", sa.Boolean(), server_default="true", nullable=False),
        sa.Column("name", sa.String(100), server_default="", nullable=False),
        sa.Column("address", sa.String(128), server_default="", nullable=False),
        sa.Column("online", sa.Boolean()),
        sa.Column("recording", sa.Boolean()),
        sa.Column("recorded_at", moment),
        sa.Column("excused_at", moment),
        sa.Column("playback_at", moment),
        sa.Column("playback_state", sa.String(20)),
        sa.Column("playback_failures", sa.Integer(), server_default="0", nullable=False),
        sa.Column("oldest_day", sa.Date()),
        sa.Column("missing_days", sa.Integer()),
        sa.Column("created_at", moment, nullable=False),
    )
    op.create_index("ix_recorder_channels_device_id", "recorder_channels", ["device_id"])
    with op.batch_alter_table("incidents") as batch_op:
        batch_op.add_column(sa.Column("recorder_id", sa.Uuid()))
        batch_op.add_column(sa.Column("channel", sa.Integer()))
        batch_op.create_foreign_key(
            "fk_incidents_recorder_id", "recorders", ["recorder_id"], ["id"], ondelete="RESTRICT"
        )
        batch_op.create_index("ix_incidents_recorder_id", ["recorder_id"])
        batch_op.alter_column(
            "cause",
            existing_type=cause_type(OLD),
            type_=cause_type(OLD + NEW),
            existing_nullable=False,
        )


def downgrade():
    """Older versions cannot read recorder alarms, so these are removed with their notes."""
    incidents = sa.table("incidents", sa.column("id"), sa.column("cause"))
    notes = sa.table("incident_notes", sa.column("incident_id"))
    added = sa.select(incidents.c.id).where(incidents.c.cause.in_(NEW))
    op.execute(notes.delete().where(notes.c.incident_id.in_(added)))
    op.execute(incidents.delete().where(incidents.c.cause.in_(NEW)))
    with op.batch_alter_table("incidents") as batch_op:
        batch_op.alter_column(
            "cause",
            existing_type=cause_type(OLD + NEW),
            type_=cause_type(OLD),
            existing_nullable=False,
        )
        batch_op.drop_index("ix_incidents_recorder_id")
        batch_op.drop_constraint("fk_incidents_recorder_id", type_="foreignkey")
        batch_op.drop_column("channel")
        batch_op.drop_column("recorder_id")
    op.drop_table("recorder_channels")
    for name in (
        "disks_seen",
        "playback_ok_at",
        "data_ok_at",
        "data_failures",
        "failed_checks",
        "min_days",
        "recording_mode",
    ):
        op.drop_column("recorders", name)
