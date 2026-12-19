"""Each person's notification settings: channels, kinds, reminders, delay, quiet hours, pause.

No row means today's behaviour, so nothing changes for anybody until they save settings.
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "notification_preferences",
        sa.Column("operator_id", sa.Uuid(), nullable=False),
        # Channels: the person's Telegram chats and phones on/off; e-mail live, daily or off.
        sa.Column("telegram_on", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("push_on", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("email_mode", sa.String(10), nullable=False, server_default="live"),
        # What comes: probe or whole location, cameras, recorders, recoveries, system matters.
        sa.Column("site_alarms", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("camera_alarms", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("recorder_alarms", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("recoveries", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("system", sa.Boolean(), nullable=False, server_default=sa.true()),
        # Reminders until somebody acknowledges: NULL = the central's schedule, 0 = none.
        sa.Column("reminder_every_s", sa.Integer(), nullable=True),
        # An alarm only when the outage lasts longer than this; shorter ones go to the summary.
        sa.Column("delay_s", sa.Integer(), nullable=False, server_default="0"),
        # Quiet hours, minutes after midnight in the person's time zone.
        sa.Column("quiet_on", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("quiet_from", sa.SmallInteger(), nullable=False, server_default="1320"),
        sa.Column("quiet_until", sa.SmallInteger(), nullable=False, server_default="420"),
        sa.Column("timezone_name", sa.String(64), nullable=False, server_default="Europe/Warsaw"),
        # "Wstrzymaj wszystko": nothing but nothing until then.
        sa.Column("paused_until", sa.DateTime(timezone=True), nullable=True),
        # A Użytkownik may narrow the locations given to them; NULL = all of them.
        sa.Column(
            "location_ids", sa.JSON().with_variant(postgresql.JSONB(), "postgresql"), nullable=True
        ),
        # The day the last daily e-mail summary went out, so it goes once.
        sa.Column("summary_sent_on", sa.Date(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["operator_id"], ["operators.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("operator_id"),
        sa.CheckConstraint(
            "email_mode IN ('live', 'daily', 'off')", name="ck_notification_preferences_email"
        ),
        sa.CheckConstraint(
            "reminder_every_s IS NULL OR reminder_every_s IN (0, 1800, 3600, 14400)",
            name="ck_notification_preferences_reminder",
        ),
        sa.CheckConstraint("delay_s IN (0, 300, 900)", name="ck_notification_preferences_delay"),
        sa.CheckConstraint(
            "quiet_from BETWEEN 0 AND 1439 AND quiet_until BETWEEN 0 AND 1439",
            name="ck_notification_preferences_quiet",
        ),
    )


def downgrade():
    op.drop_table("notification_preferences")
