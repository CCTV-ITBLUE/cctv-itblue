from app.kernel.contracts import Job, Module
from app.modules.notifications.settings import NotificationSettings
from app.modules.telegram_bot.api import router
from app.modules.telegram_bot.bot import poll

# A module of its own: waiting for Telegram must never hold back the alarm queue.
module = Module(
    id="telegram_bot",
    name="Bot Telegram",
    requires=("alarms", "notifications"),
    routers=(router,),
    jobs=(Job("updates", 0, poll, critical=False),),
    settings_type=NotificationSettings,
)
