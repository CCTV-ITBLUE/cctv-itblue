"""Camera connection profiles."""

import sqlalchemy as sa

from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "devices", sa.Column("camera_profile", sa.String(10), server_default="rtsp", nullable=False)
    )
    op.add_column(
        "devices", sa.Column("onvif_port", sa.Integer(), server_default="80", nullable=False)
    )
    op.add_column(
        "devices", sa.Column("onvif_tls", sa.Boolean(), server_default=sa.false(), nullable=False)
    )


def downgrade():
    op.drop_column("devices", "onvif_tls")
    op.drop_column("devices", "onvif_port")
    op.drop_column("devices", "camera_profile")
