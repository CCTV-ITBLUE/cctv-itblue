import pytest
from cryptography.fernet import Fernet
from pydantic import ValidationError

from app.kernel.config import AppEnvironment, Settings


def make_settings(environment: AppEnvironment, database: str, **kwargs) -> Settings:
    return Settings(
        _env_file=None,
        app_env=environment,
        database_url=f"postgresql+psycopg://user:password-of-16-characters@127.0.0.1:5432/{database}",
        fernet_key=Fernet.generate_key().decode("ascii"),
        public_base_url="https://cctv.example.test",
        **kwargs,
    )


def test_development_can_only_use_development_database() -> None:
    settings = make_settings(AppEnvironment.DEVELOPMENT, "cctv_itblue_dev")
    assert settings.database_name == "cctv_itblue_dev"


def test_development_rejects_production_database() -> None:
    with pytest.raises(ValidationError, match="requires database 'cctv_itblue_dev'"):
        make_settings(AppEnvironment.DEVELOPMENT, "cctv_itblue")


def test_production_migrations_are_blocked_by_default() -> None:
    settings = make_settings(AppEnvironment.PRODUCTION, "cctv_itblue")
    with pytest.raises(RuntimeError, match="Production migrations are blocked"):
        settings.assert_migrations_allowed()


def test_production_migrations_require_explicit_switch() -> None:
    settings = make_settings(
        AppEnvironment.PRODUCTION,
        "cctv_itblue",
        allow_production_migrations=True,
    )
    settings.assert_migrations_allowed()
