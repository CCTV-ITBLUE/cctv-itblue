"""Certificate identities and one-time probe enrollment."""

import sqlalchemy as sa

from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("probes") as batch:
        batch.alter_column("auth_token_hash", existing_type=sa.String(64), nullable=True)
        batch.add_column(
            sa.Column("identity_version", sa.Integer(), server_default="1", nullable=False)
        )
        batch.add_column(sa.Column("certificate_fingerprint", sa.String(64)))
        batch.add_column(sa.Column("previous_certificate_fingerprint", sa.String(64)))
        batch.add_column(sa.Column("assignment_id", sa.Uuid()))
        batch.add_column(sa.Column("draining_at", sa.DateTime(timezone=True)))
        batch.add_column(sa.Column("drained_at", sa.DateTime(timezone=True)))
        batch.create_unique_constraint("uq_probes_certificate", ["certificate_fingerprint"])
        batch.create_unique_constraint(
            "uq_probes_previous_certificate", ["previous_certificate_fingerprint"]
        )
        batch.create_check_constraint(
            "ck_probes_identity",
            "(identity_version = 1 AND auth_token_hash IS NOT NULL AND "
            "certificate_fingerprint IS NULL) OR (identity_version = 2 AND "
            "auth_token_hash IS NULL AND certificate_fingerprint IS NOT NULL)",
        )
    op.create_index(
        "uq_probes_v2_key",
        "probes",
        ["hardware_fingerprint"],
        unique=True,
        sqlite_where=sa.text("identity_version = 2"),
        postgresql_where=sa.text("identity_version = 2"),
    )
    op.add_column("test_logs", sa.Column("assignment_id", sa.Uuid()))
    op.create_table(
        "probe_invitations",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("secret_hash", sa.String(64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("rejected_at", sa.DateTime(timezone=True)),
        sa.Column("instance_id", sa.Uuid()),
        sa.Column("public_key_pem", sa.Text()),
        sa.Column("key_fingerprint", sa.String(64)),
        sa.Column("challenge", sa.String(64)),
        sa.Column("challenge_until", sa.DateTime(timezone=True)),
        sa.Column(
            "probe_id", sa.Uuid(), sa.ForeignKey("probes.id", ondelete="RESTRICT"), unique=True
        ),
        sa.Column("certificate_pem", sa.Text()),
    )
    op.create_index("ix_probe_invitations_expires_at", "probe_invitations", ["expires_at"])
    op.create_table(
        "probe_assignment_periods",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "probe_id", sa.Uuid(), sa.ForeignKey("probes.id", ondelete="RESTRICT"), nullable=False
        ),
        sa.Column(
            "location_id",
            sa.Uuid(),
            sa.ForeignKey("locations.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("activated_at", sa.DateTime(timezone=True)),
        sa.Column("closed_at", sa.DateTime(timezone=True)),
    )
    op.create_index(
        "ix_probe_assignment_periods_probe_id", "probe_assignment_periods", ["probe_id"]
    )


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT count(*) FROM probes WHERE identity_version = 2")):
        raise RuntimeError("Cofnięcie migracji wymaga odtworzenia kopii sprzed rejestracji sond v2")
    op.drop_table("probe_invitations")
    op.drop_table("probe_assignment_periods")
    op.drop_column("test_logs", "assignment_id")
    op.drop_index("uq_probes_v2_key", table_name="probes")
    with op.batch_alter_table("probes") as batch:
        batch.drop_constraint("ck_probes_identity", type_="check")
        batch.drop_constraint("uq_probes_certificate", type_="unique")
        batch.drop_constraint("uq_probes_previous_certificate", type_="unique")
        batch.drop_column("assignment_id")
        batch.drop_column("draining_at")
        batch.drop_column("drained_at")
        batch.drop_column("certificate_fingerprint")
        batch.drop_column("previous_certificate_fingerprint")
        batch.drop_column("identity_version")
        batch.alter_column("auth_token_hash", existing_type=sa.String(64), nullable=False)
