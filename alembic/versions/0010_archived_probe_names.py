"""Keep probe names unique among active inventory while preserving archives."""

import sqlalchemy as sa

from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade():
    if op.get_context().dialect.name == "sqlite":
        naming = {"uq": "uq_%(table_name)s_%(column_0_name)s"}
        with op.batch_alter_table("probes", naming_convention=naming) as batch:
            batch.drop_constraint("uq_probes_name", type_="unique")
    else:
        op.drop_constraint("probes_name_key", "probes", type_="unique")
    active = sa.text("archived_at IS NULL")
    op.create_index(
        "uq_probes_active_name",
        "probes",
        ["name"],
        unique=True,
        postgresql_where=active,
        sqlite_where=active,
    )


def downgrade():
    if not op.get_context().as_sql and op.get_bind().scalar(
        sa.text("SELECT 1 FROM probes GROUP BY name HAVING count(*) > 1 LIMIT 1")
    ):
        raise RuntimeError("Cofnięcie migracji wymaga rozróżnienia powtórzonych nazw sond")
    op.drop_index("uq_probes_active_name", table_name="probes")
    name = "uq_probes_name" if op.get_context().dialect.name == "sqlite" else "probes_name_key"
    with op.batch_alter_table("probes") as batch:
        batch.create_unique_constraint(name, ["name"])
