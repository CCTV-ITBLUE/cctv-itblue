from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class AlarmSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="ALARM_", extra="ignore")
    unknown_samples: int = Field(default=3, ge=1, le=100)
    unknown_after_s: int = Field(default=120, ge=30)
    stale_intervals: int = Field(default=2, ge=2, le=10)
    first_probe_grace_s: int = Field(default=600, ge=60)
    remind_after_s: int = Field(default=1800, ge=60)
    escalate_after_s: int = Field(default=3600, ge=120)
    min_disk_mb: int = Field(default=512, ge=100)
    max_queue: int = Field(default=1000, ge=1)
