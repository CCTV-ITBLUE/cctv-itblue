from pathlib import Path

from app.kernel.contracts import Job, Module
from app.kernel.live_load import TOPIC as LOAD
from app.kernel.login_watch import TOPIC as LOGINS
from app.modules.notifications.api import router
from app.modules.notifications.backup_watch import TOPIC, watch_backup
from app.modules.notifications.daily import TOPIC as DAILY
from app.modules.notifications.daily import send_daily
from app.modules.notifications.health import health
from app.modules.notifications.people import router as people
from app.modules.notifications.service import dispatch, queue_event, resume_deliveries
from app.modules.notifications.settings import NotificationSettings
from app.modules.notifications.watch import TOPIC as CHANNEL_DOWN

module = Module(
    id="notifications",
    name="Powiadomienia",
    requires=("alarms",),
    routers=(router, people),
    handlers={
        "alarm.resumed.v1": resume_deliveries,
        "maintenance.cancelled.v1": resume_deliveries,
        **{
            name: queue_event
            for name in (
                "alarm.opened.v1",
                "alarm.closed.v1",
                "alarm.reminder.v1",
                "notification.test.v1",
                "picture.trial.v1",
                "notification.replay.v1",
                TOPIC,
                LOGINS,
                LOAD,
                DAILY,
                CHANNEL_DOWN,
            )
        },
    },
    jobs=(
        Job("dispatch", 5, dispatch),
        Job("backup_watch", 300, watch_backup),
        Job("daily_summary", 300, send_daily),
    ),
    settings_type=NotificationSettings,
    health=health,
    assets=Path(__file__).parent / "static",
    ui_entry="index.js",
)
