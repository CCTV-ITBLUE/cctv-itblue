"""Modular kernel and reliable alarms"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade():
    # Frozen migration; no imports from live application models.
    op.create_table(
        "kernel_events",
        sa.Column(
            "id",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            autoincrement=True,
            nullable=False,
        ),
        sa.Column("topic", sa.String(length=120), nullable=False),
        sa.Column("subject_id", sa.String(length=100), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "payload",
            sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("kernel_events", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_kernel_events_occurred_at"), ["occurred_at"], unique=False
        )
        batch_op.create_index(batch_op.f("ix_kernel_events_topic"), ["topic"], unique=False)

    op.create_table(
        "kernel_jobs",
        sa.Column("id", sa.String(length=150), nullable=False),
        sa.Column("last_started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_success_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_code", sa.String(length=100), nullable=True),
        sa.Column("run_count", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "kernel_event_receipts",
        sa.Column("module_id", sa.String(length=100), nullable=False),
        sa.Column("event_id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["event_id"],
            ["kernel_events.id"],
        ),
        sa.PrimaryKeyConstraint("module_id", "event_id"),
    )
    op.create_table(
        "notification_events",
        sa.Column("id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False),
        sa.Column("kind", sa.String(length=30), nullable=False),
        sa.Column(
            "payload",
            sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
            nullable=False,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("fanned_out", sa.Boolean(), nullable=False),
        sa.ForeignKeyConstraint(
            ["id"],
            ["kernel_events.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("notification_events", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_notification_events_fanned_out"), ["fanned_out"], unique=False
        )

    op.create_table(
        "notification_targets",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=True),
        sa.Column("label", sa.String(length=150), nullable=False),
        sa.Column("channel", sa.String(length=30), nullable=False),
        sa.Column("fingerprint", sa.String(length=64), nullable=False),
        sa.Column("config_encrypted", sa.Text(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column(
            "location_ids",
            sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
            nullable=True,
        ),
        sa.Column("minimum_severity", sa.String(length=20), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["operators.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("fingerprint"),
    )
    op.create_table(
        "notification_deliveries",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("event_id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False),
        sa.Column("target_id", sa.Uuid(), nullable=False),
        sa.Column("dedup_key", sa.String(length=140), nullable=False),
        sa.Column("status", sa.String(length=30), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_code", sa.String(length=100), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["event_id"],
            ["notification_events.id"],
        ),
        sa.ForeignKeyConstraint(
            ["target_id"],
            ["notification_targets.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("dedup_key", "target_id", name="uq_notification_lifecycle"),
        sa.UniqueConstraint("event_id", "target_id", name="uq_notification_delivery"),
    )
    with op.batch_alter_table("notification_deliveries", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_notification_deliveries_event_id"), ["event_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_notification_deliveries_next_attempt_at"),
            ["next_attempt_at"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_notification_deliveries_status"), ["status"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_notification_deliveries_target_id"), ["target_id"], unique=False
        )

    op.create_table(
        "alarm_states",
        sa.Column("device_id", sa.Uuid(), nullable=False),
        sa.Column("last_event_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("unknown_since", sa.DateTime(timezone=True), nullable=True),
        sa.Column("unknown_count", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["device_id"],
            ["devices.id"],
        ),
        sa.PrimaryKeyConstraint("device_id"),
    )
    op.create_table(
        "notification_attempts",
        sa.Column(
            "id",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            autoincrement=True,
            nullable=False,
        ),
        sa.Column("delivery_id", sa.Uuid(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(length=30), nullable=False),
        sa.Column("error_code", sa.String(length=100), nullable=True),
        sa.ForeignKeyConstraint(
            ["delivery_id"],
            ["notification_deliveries.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("notification_attempts", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_notification_attempts_delivery_id"), ["delivery_id"], unique=False
        )

    op.create_table(
        "incident_notes",
        sa.Column(
            "id",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            autoincrement=True,
            nullable=False,
        ),
        sa.Column("incident_id", sa.Uuid(), nullable=False),
        sa.Column("actor", sa.String(length=100), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["incident_id"],
            ["incidents.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("incident_notes", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_incident_notes_incident_id"), ["incident_id"], unique=False
        )

    with op.batch_alter_table("devices", schema=None) as batch_op:
        batch_op.add_column(sa.Column("service_notes", sa.Text(), nullable=True))
        batch_op.add_column(sa.Column("scan_interval_s", sa.Integer(), nullable=True))
        batch_op.create_check_constraint(
            "ck_devices_scan_interval",
            "scan_interval_s IS NULL OR (scan_interval_s >= 30 AND scan_interval_s <= 86400)",
        )
        batch_op.alter_column(
            "serial_number",
            existing_type=sa.VARCHAR(length=100),
            type_=sa.String(length=150),
            existing_nullable=True,
        )

    with op.batch_alter_table("incidents", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("severity", sa.String(length=20), server_default="critical", nullable=False)
        )
        batch_op.add_column(sa.Column("closed_kind", sa.String(length=30), nullable=True))
        batch_op.add_column(sa.Column("assigned_to", sa.String(length=100), nullable=True))
        batch_op.add_column(sa.Column("muted_until", sa.DateTime(timezone=True), nullable=True))
        batch_op.add_column(
            sa.Column("next_reminder_at", sa.DateTime(timezone=True), nullable=True)
        )
        batch_op.add_column(
            sa.Column("reminder_count", sa.Integer(), server_default="0", nullable=False)
        )
        batch_op.alter_column(
            "cause",
            existing_type=sa.Enum(
                "device_offline",
                "auth_error",
                "stream_error",
                "probe_offline",
                "unknown",
                name="incident_cause",
                native_enum=False,
                create_constraint=True,
            ),
            type_=sa.Enum(
                "device_offline",
                "auth_error",
                "stream_error",
                "probe_offline",
                "unknown",
                "data_stale",
                "probe_conflict",
                "probe_never_seen",
                "probe_health",
                name="incident_cause",
                native_enum=False,
                create_constraint=True,
            ),
            existing_nullable=False,
        )

    with op.batch_alter_table("maintenance_windows", schema=None) as batch_op:
        batch_op.add_column(sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True))


def downgrade():
    # Frozen migration; no imports from live application models.
    with op.batch_alter_table("maintenance_windows", schema=None) as batch_op:
        batch_op.drop_column("cancelled_at")

    with op.batch_alter_table("incidents", schema=None) as batch_op:
        batch_op.alter_column(
            "cause",
            existing_type=sa.Enum(
                "device_offline",
                "auth_error",
                "stream_error",
                "probe_offline",
                "unknown",
                "data_stale",
                "probe_conflict",
                "probe_never_seen",
                "probe_health",
                name="incident_cause",
                native_enum=False,
                create_constraint=True,
            ),
            type_=sa.Enum(
                "device_offline",
                "auth_error",
                "stream_error",
                "probe_offline",
                "unknown",
                name="incident_cause",
                native_enum=False,
                create_constraint=True,
            ),
            existing_nullable=False,
        )
        batch_op.drop_column("reminder_count")
        batch_op.drop_column("next_reminder_at")
        batch_op.drop_column("muted_until")
        batch_op.drop_column("assigned_to")
        batch_op.drop_column("closed_kind")
        batch_op.drop_column("severity")

    with op.batch_alter_table("devices", schema=None) as batch_op:
        batch_op.alter_column(
            "serial_number",
            existing_type=sa.String(length=150),
            type_=sa.VARCHAR(length=100),
            existing_nullable=True,
        )
        batch_op.drop_constraint("ck_devices_scan_interval", type_="check")
        batch_op.drop_column("scan_interval_s")
        batch_op.drop_column("service_notes")

    with op.batch_alter_table("incident_notes", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_incident_notes_incident_id"))

    op.drop_table("incident_notes")
    with op.batch_alter_table("notification_attempts", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_notification_attempts_delivery_id"))

    op.drop_table("notification_attempts")
    op.drop_table("alarm_states")
    with op.batch_alter_table("notification_deliveries", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_notification_deliveries_target_id"))
        batch_op.drop_index(batch_op.f("ix_notification_deliveries_status"))
        batch_op.drop_index(batch_op.f("ix_notification_deliveries_next_attempt_at"))
        batch_op.drop_index(batch_op.f("ix_notification_deliveries_event_id"))

    op.drop_table("notification_deliveries")
    op.drop_table("notification_targets")
    with op.batch_alter_table("notification_events", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_notification_events_fanned_out"))

    op.drop_table("notification_events")
    op.drop_table("kernel_event_receipts")
    op.drop_table("kernel_jobs")
    with op.batch_alter_table("kernel_events", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_kernel_events_topic"))
        batch_op.drop_index(batch_op.f("ix_kernel_events_occurred_at"))

    op.drop_table("kernel_events")
