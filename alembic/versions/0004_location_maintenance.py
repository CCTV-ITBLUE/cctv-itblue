"""Support location-wide maintenance while retaining existing camera windows."""

import sqlalchemy as sa

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("maintenance_windows") as batch:
        batch.add_column(sa.Column("location_id", sa.Uuid(), nullable=True))
        batch.create_foreign_key(
            "fk_maintenance_location", "locations", ["location_id"], ["id"], ondelete="RESTRICT"
        )
        batch.alter_column("device_id", existing_type=sa.Uuid(), nullable=True)
        batch.create_check_constraint(
            "ck_maintenance_scope", "(device_id IS NULL) <> (location_id IS NULL)"
        )
        batch.create_index("ix_maintenance_windows_location_id", ["location_id"])


def downgrade():
    # Restoring NOT NULL fails if any location windows exist, preserving their history.
    with op.batch_alter_table("maintenance_windows") as batch:
        batch.drop_index("ix_maintenance_windows_location_id")
        batch.drop_constraint("ck_maintenance_scope", type_="check")
        batch.drop_constraint("fk_maintenance_location", type_="foreignkey")
        batch.alter_column("device_id", existing_type=sa.Uuid(), nullable=False)
        batch.drop_column("location_id")
