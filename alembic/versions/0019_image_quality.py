"""Picture watching: alarms for a covered, turned, frozen or blurred camera, and probe load.

Only numbers are stored, never a picture: brightness, contrast, sharpness, the change between
two frames, and whether the camera was in night mode. Each camera is watched in one of three
modes: off, patrol (a frame every 30-60 s) or guard (a lasting connection, alarm in seconds).
probe_load keeps what watching costs the probe, so its capacity can be judged from facts.
"""

import sqlalchemy as sa

from alembic import op

revision = "0019"
down_revision = "0018"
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
    "drill",
)
NEW = ("image_covered", "image_moved", "image_frozen", "image_blurry")
MODES = "image_mode IN ('off', 'patrol', 'guard')"
IMAGE_CHECK = (
    "(image_brightness IS NULL OR (image_brightness >= 0 AND image_brightness <= 255))"
    " AND (image_contrast IS NULL OR image_contrast >= 0)"
    " AND (image_sharpness IS NULL OR image_sharpness >= 0)"
    " AND (image_change IS NULL OR image_change >= 0)"
)


def cause_type(values):
    return sa.Enum(*values, name="incident_cause", native_enum=False, create_constraint=True)


def upgrade():
    with op.batch_alter_table("test_logs") as batch_op:
        batch_op.add_column(sa.Column("image_brightness", sa.Float(), nullable=True))
        batch_op.add_column(sa.Column("image_contrast", sa.Float(), nullable=True))
        batch_op.add_column(sa.Column("image_sharpness", sa.Float(), nullable=True))
        batch_op.add_column(sa.Column("image_change", sa.Float(), nullable=True))
        batch_op.add_column(sa.Column("image_night", sa.Boolean(), nullable=True))
        batch_op.create_check_constraint("ck_test_logs_image", IMAGE_CHECK)
    with op.batch_alter_table("devices") as batch_op:
        batch_op.add_column(
            sa.Column("image_mode", sa.String(10), nullable=False, server_default="patrol")
        )
        batch_op.add_column(
            sa.Column("image_learn_from", sa.DateTime(timezone=True), nullable=True)
        )
        batch_op.create_check_constraint("ck_devices_image_mode", MODES)
    op.create_table(
        "probe_load",
        sa.Column(
            "probe_id", sa.Uuid(), sa.ForeignKey("probes.id", ondelete="RESTRICT"), nullable=False
        ),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("period_s", sa.Integer(), nullable=False),
        sa.Column("cpu_avg", sa.Float(), nullable=False),
        sa.Column("cpu_max", sa.Float(), nullable=False),
        sa.Column("cores", sa.SmallInteger(), nullable=False),
        sa.Column("ram_used_mb", sa.Integer(), nullable=False),
        sa.Column("ram_total_mb", sa.Integer(), nullable=False),
        sa.Column("own_ram_mb", sa.Integer(), nullable=False),
        sa.Column("temp_max_c", sa.Float(), nullable=True),
        sa.Column("guarded", sa.Integer(), nullable=False),
        sa.Column("patrolled", sa.Integer(), nullable=False),
        sa.Column("frames", sa.Integer(), nullable=False),
        sa.Column("frame_ms", sa.Float(), nullable=True),
        sa.Column("lan_rx_kbps", sa.Float(), nullable=True),
        sa.Column("stream_drops", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("probe_id", "started_at"),
        sa.CheckConstraint("period_s >= 30 AND period_s <= 3600", name="ck_probe_load_period"),
        sa.CheckConstraint(
            "cpu_avg >= 0 AND cpu_avg <= 100 AND cpu_max >= 0 AND cpu_max <= 100",
            name="ck_probe_load_cpu",
        ),
        sa.CheckConstraint(
            "cores >= 1 AND ram_used_mb >= 0 AND ram_total_mb >= 1 AND own_ram_mb >= 0"
            " AND guarded >= 0 AND patrolled >= 0 AND frames >= 0 AND stream_drops >= 0"
            " AND (frame_ms IS NULL OR frame_ms >= 0)"
            " AND (lan_rx_kbps IS NULL OR lan_rx_kbps >= 0)",
            name="ck_probe_load_counts",
        ),
    )
    op.create_index("ix_probe_load_started_at", "probe_load", ["started_at"])
    with op.batch_alter_table("incidents") as batch_op:
        batch_op.alter_column(
            "cause",
            existing_type=cause_type(OLD),
            type_=cause_type(OLD + NEW),
            existing_nullable=False,
        )


def downgrade():
    """Older versions cannot read picture alarms, so these are removed with their notes.

    The camera modes and the probe load history are lost.
    """
    incidents = sa.table("incidents", sa.column("id"), sa.column("cause"))
    notes = sa.table("incident_notes", sa.column("incident_id"))
    picture = sa.select(incidents.c.id).where(incidents.c.cause.in_(NEW))
    op.execute(notes.delete().where(notes.c.incident_id.in_(picture)))
    op.execute(incidents.delete().where(incidents.c.cause.in_(NEW)))
    with op.batch_alter_table("incidents") as batch_op:
        batch_op.alter_column(
            "cause",
            existing_type=cause_type(OLD + NEW),
            type_=cause_type(OLD),
            existing_nullable=False,
        )
    op.drop_index("ix_probe_load_started_at", table_name="probe_load")
    op.drop_table("probe_load")
    with op.batch_alter_table("devices") as batch_op:
        batch_op.drop_constraint("ck_devices_image_mode", type_="check")
        batch_op.drop_column("image_learn_from")
        batch_op.drop_column("image_mode")
    with op.batch_alter_table("test_logs") as batch_op:
        batch_op.drop_constraint("ck_test_logs_image", type_="check")
        for name in (
            "image_night",
            "image_change",
            "image_sharpness",
            "image_contrast",
            "image_brightness",
        ):
            batch_op.drop_column(name)
