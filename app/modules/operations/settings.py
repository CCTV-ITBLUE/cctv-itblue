from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class OperationsSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="OPS_", extra="ignore", hide_input_in_errors=True)
    backup_marker: str = "/var/lib/cctv-status/backup.json"
    require_backup: bool = True
    require_offsite: bool = True
    backup_max_age_h: int = Field(default=36, ge=1, le=168)
