"""Two roles (Administrator, Użytkownik) and the locations a Użytkownik may see.

Every existing account becomes an Administrator, so nobody loses access on upgrade.
"""

import sqlalchemy as sa

from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("operators") as batch:
        batch.add_column(sa.Column("role", sa.String(20), nullable=False, server_default="admin"))
        batch.add_column(sa.Column("display_name", sa.String(150), nullable=True))
        # False: the person only receives notifications (Telegram, e-mail), no panel login.
        batch.add_column(
            sa.Column("panel_access", sa.Boolean(), nullable=False, server_default=sa.true())
        )
        # A temporary password set by an administrator must be changed at first login.
        batch.add_column(
            sa.Column(
                "must_change_password", sa.Boolean(), nullable=False, server_default=sa.false()
            )
        )
        batch.add_column(sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True))
        batch.create_check_constraint("ck_operators_role", "role IN ('admin', 'user')")
    op.create_table(
        "operator_locations",
        sa.Column("operator_id", sa.Uuid(), nullable=False),
        sa.Column("location_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["operator_id"], ["operators.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["location_id"], ["locations.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("operator_id", "location_id"),
    )
    op.create_index("ix_operator_locations_location_id", "operator_locations", ["location_id"])


def downgrade():
    op.drop_index("ix_operator_locations_location_id", table_name="operator_locations")
    op.drop_table("operator_locations")
    with op.batch_alter_table("operators") as batch:
        batch.drop_constraint("ck_operators_role", type_="check")
        batch.drop_column("last_login_at")
        batch.drop_column("must_change_password")
        batch.drop_column("panel_access")
        batch.drop_column("display_name")
        batch.drop_column("role")
