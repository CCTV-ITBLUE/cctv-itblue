"""Validated environment configuration; secrets are never printed."""

import os
import re
from enum import StrEnum
from functools import lru_cache

from cryptography.fernet import Fernet
from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url

LOOPBACK = ("127.0.0.1", "::1", "localhost")


class AppEnvironment(StrEnum):
    DEVELOPMENT = "development"
    TEST = "test"
    PRODUCTION = "production"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore", hide_input_in_errors=True
    )
    app_env: AppEnvironment = AppEnvironment.DEVELOPMENT
    database_url: str = Field(min_length=1, repr=False)
    fernet_key: SecretStr
    allow_production_migrations: bool = False
    sql_echo: bool = False
    enabled_modules: str = "workspace,alarms,notifications,reports,operations,telegram_bot"
    public_base_url: str = ""
    module_overrides: dict = Field(default_factory=dict, repr=False)
    worker_stale_after_s: int = Field(default=90, ge=30)
    session_hours: int = Field(default=8, ge=1, le=24)
    cookie_secure: bool = True
    probe_offline_after_s: int = Field(default=180, ge=120)
    result_max_age_days: int = Field(default=7, ge=1, le=30)
    raw_retention_days: int = Field(default=30, ge=8)
    probe_v2_gateway_secret: SecretStr | None = None
    probe_v2_ca_cert: str = ""
    probe_v2_ca_key: str = ""
    probe_v2_enrollment_url: str = ""
    # Signed agent packages for updates from the panel (made by scripts/agent_package.py).
    agent_packages_dir: str = "/var/lib/cctv-itblue/agent-packages"

    @field_validator("public_base_url", "probe_v2_enrollment_url")
    @classmethod
    def validate_public_url(cls, value):
        from urllib.parse import urlsplit

        if value:
            parsed = urlsplit(value)
            if (
                parsed.scheme != "https"
                or not parsed.hostname
                or parsed.username
                or parsed.password
                or parsed.path not in {"", "/"}
                or parsed.query
                or parsed.fragment
            ):
                raise ValueError("Wymagany adres HTTPS bez ścieżki i sekretów")
        return value.rstrip("/")

    @field_validator("fernet_key")
    @classmethod
    def valid_key(cls, value):
        try:
            Fernet(value.get_secret_value().encode("ascii"))
        except (ValueError, TypeError) as exc:
            raise ValueError("Nieprawidłowy FERNET_KEY") from exc
        return value

    @model_validator(mode="after")
    def validate_database_target(self):
        try:
            url = make_url(self.database_url)
        except Exception as exc:
            raise ValueError("Nieprawidłowy DATABASE_URL") from exc
        if url.get_backend_name() == "sqlite":
            if self.app_env != AppEnvironment.TEST:
                raise ValueError("SQLite jest dozwolone tylko w izolowanych testach")
        else:
            if url.drivername != "postgresql+psycopg":
                raise ValueError("Wymagany sterownik postgresql+psycopg")
            expected = {
                AppEnvironment.DEVELOPMENT: "cctv_itblue_dev",
                AppEnvironment.TEST: "cctv_itblue_test",
                AppEnvironment.PRODUCTION: "cctv_itblue",
            }[self.app_env]
            if url.database != expected:
                raise ValueError(f"APP_ENV={self.app_env.value} requires database {expected!r}")
        if self.app_env == AppEnvironment.PRODUCTION:
            self._require_safe_production(url)
        if self.raw_retention_days <= self.result_max_age_days + 1:
            raise ValueError("Retencja musi być dłuższa od okna przyjmowania zaległych wyników")
        v2 = (
            self.probe_v2_gateway_secret,
            self.probe_v2_ca_cert,
            self.probe_v2_ca_key,
            self.probe_v2_enrollment_url,
        )
        if any(v2) and (
            not all(v2) or not re.fullmatch(r"[A-Za-z0-9_-]{43,128}", v2[0].get_secret_value())
        ):
            raise ValueError("Sondy v2 wymagają pełnej konfiguracji CA, HTTPS i sekretu bramy")
        return self

    def _require_safe_production(self, url):
        """The production central does not start with settings meant for development."""
        if not self.cookie_secure or self.sql_echo:
            raise ValueError("Produkcja wymaga COOKIE_SECURE=true i SQL_ECHO=false")
        if not self.public_base_url:
            raise ValueError("Produkcja wymaga PUBLIC_BASE_URL z adresem HTTPS panelu")
        if url.host not in LOOPBACK or {"host", "hostaddr", "service", "dbname", "port"} & set(
            url.query
        ):
            raise ValueError("Produkcja wymaga bazy na tym samym serwerze (127.0.0.1)")
        if len(url.password or "") < 16 or url.password == "CHANGE_ME":
            raise ValueError("Produkcja wymaga hasła bazy o długości co najmniej 16 znaków")

    @property
    def trial(self):
        """The development copy, labelled in the panel and in messages."""
        return self.app_env == AppEnvironment.DEVELOPMENT

    @property
    def database_name(self):
        return make_url(self.database_url).database or ""

    def assert_migrations_allowed(self):
        if self.app_env == AppEnvironment.PRODUCTION and not self.allow_production_migrations:
            raise RuntimeError(
                "Production migrations are blocked: ALLOW_PRODUCTION_MIGRATIONS=true"
            )


@lru_cache
def get_settings():
    return Settings(_env_file=os.environ.get("CCTV_ENV_FILE", ".env"))
