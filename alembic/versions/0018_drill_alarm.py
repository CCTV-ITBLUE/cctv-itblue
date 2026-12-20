"""A drill: a test alarm sent from the panel along the real notification path.

Only the list of allowed incident causes changes; no table or column is added.
"""

import sqlalchemy as sa

from alembic import op

revision = "0018"
down_revision = "0017"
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
    "recorder_offline",
    "recorder_auth",
    "recorder_no_data",
    "not_recorded",
    "playback_failed",
    "disk_failed",
    "disk_smart",
    "retention_short",
)
NEW = ("drill",)


def cause_type(values):
    return sa.Enum(*values, name="incident_cause", native_enum=False, create_constraint=True)


def upgrade():
    with op.batch_alter_table("incidents") as batch_op:
        batch_op.alter_column(
            "cause",
            existing_type=cause_type(OLD),
            type_=cause_type(OLD + NEW),
            existing_nullable=False,
        )


def downgrade():
    """Older versions cannot read drills, so these are removed with their notes."""
    incidents = sa.table("incidents", sa.column("id"), sa.column("cause"))
    notes = sa.table("incident_notes", sa.column("incident_id"))
    drills = sa.select(incidents.c.id).where(incidents.c.cause.in_(NEW))
    op.execute(notes.delete().where(notes.c.incident_id.in_(drills)))
    op.execute(incidents.delete().where(incidents.c.cause.in_(NEW)))
    with op.batch_alter_table("incidents") as batch_op:
        batch_op.alter_column(
            "cause",
            existing_type=cause_type(OLD + NEW),
            type_=cause_type(OLD),
            existing_nullable=False,
        )
