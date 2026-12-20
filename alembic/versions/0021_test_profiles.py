"""Three groups of tests set on the probe and inherited by its cameras (central 1.21.0).

probes.test_profile holds the probe's choice, devices.test_profile and recorders.test_profile a
camera's or recorder's own exceptions (empty: as the probe). devices.picture_trial is a running
sabotage trial. A camera's former picture mode becomes its own exception, so every camera keeps
being watched as before: "guard" looks without a break, "off" turns the picture tests off,
"patrol" simply follows the probe (every 45 s, as before). image_mode stays for a rollback.
Nothing here holds an address, a picture or a password.
"""

import json

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None

JSON = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade():
    with op.batch_alter_table("probes") as batch_op:
        batch_op.add_column(sa.Column("test_profile", JSON, nullable=True))
    with op.batch_alter_table("devices") as batch_op:
        batch_op.add_column(sa.Column("test_profile", JSON, nullable=True))
        batch_op.add_column(sa.Column("picture_trial", JSON, nullable=True))
    with op.batch_alter_table("recorders") as batch_op:
        batch_op.add_column(sa.Column("test_profile", JSON, nullable=True))
    # Plain SQL literals, so the offline script (--sql) shows exactly what is written.
    op.execute(
        "UPDATE devices SET test_profile = '{\"picture_every_s\": 0}' WHERE image_mode = 'guard'"
    )
    op.execute("UPDATE devices SET test_profile = '{\"picture\": false}' WHERE image_mode = 'off'")


def downgrade():
    """Each camera's own picture choice goes back to image_mode; probe-wide choices are lost."""
    bind = op.get_bind()
    for id, profile in bind.execute(sa.text("SELECT id, test_profile FROM devices")):
        if isinstance(profile, str):
            profile = json.loads(profile)
        profile = profile or {}
        parts = [profile.get(f"picture.{k}") for k in ("covered", "moved", "frozen", "blurry")]
        if profile.get("picture") is False or (parts and all(p is False for p in parts)):
            mode = "off"
        elif profile.get("picture_every_s") == 0:
            mode = "guard"
        else:
            mode = "patrol"
        bind.execute(
            sa.text("UPDATE devices SET image_mode = :mode WHERE id = :id"),
            {"mode": mode, "id": id},
        )
    with op.batch_alter_table("recorders") as batch_op:
        batch_op.drop_column("test_profile")
    with op.batch_alter_table("devices") as batch_op:
        batch_op.drop_column("picture_trial")
        batch_op.drop_column("test_profile")
    with op.batch_alter_table("probes") as batch_op:
        batch_op.drop_column("test_profile")
