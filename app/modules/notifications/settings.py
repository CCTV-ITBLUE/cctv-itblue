from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class NotificationSettings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore", hide_input_in_errors=True)
    smtp_host: str | None = None
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_user: str | None = None
    smtp_password: SecretStr | None = None
    smtp_from: str | None = None
    alert_email: str | None = None
    telegram_bot_token: SecretStr | None = None
    vapid_private_key: SecretStr | None = None
    vapid_public_key: str | None = None
    vapid_subject: str | None = None
    notify_initial_delay_s: int = Field(default=20, ge=0, le=120)
    notify_max_attempts: int = Field(default=20, ge=1, le=100)
    notify_push_hosts: str = (
        "fcm.googleapis.com,updates.push.services.mozilla.com,"
        "web.push.apple.com,.notify.windows.com"
    )

    def ready(self, channel):
        if channel == "email":
            return bool(self.smtp_host and self.smtp_from)
        if channel == "telegram":
            return bool(self.telegram_bot_token)
        if channel == "webpush":
            return bool(self.vapid_private_key and self.vapid_public_key and self.vapid_subject)
        return False
