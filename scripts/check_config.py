"""Validate settings; optionally check the database without changing its state."""

import argparse
from pathlib import Path

from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from alembic.util.exc import CommandError
from cryptography import x509
from cryptography.hazmat.primitives.serialization import load_pem_private_key
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.pool import NullPool

from app.kernel.config import get_settings
from app.kernel.models import Base
from scripts.migrate import configuration


def check_probe_ca(settings):
    """Run as the service account: the central itself notices a problem only during pairing."""
    ca = x509.load_pem_x509_certificate(Path(settings.probe_v2_ca_cert).read_bytes())
    key = load_pem_private_key(Path(settings.probe_v2_ca_key).read_bytes(), password=None)
    if ca.public_key() != key.public_key():
        raise ValueError("The key belongs to another certificate")


def check_database(settings):
    # Discover every installed module's migrations and models, including disabled ones.
    heads = set(ScriptDirectory.from_config(configuration()).get_heads())
    if not heads:
        raise ValueError("Missing migration files")
    postgres = make_url(settings.database_url).get_backend_name() == "postgresql"
    engine = create_engine(
        settings.database_url,
        echo=False,
        hide_parameters=True,
        poolclass=NullPool,
        connect_args={"connect_timeout": 5} if postgres else {},
    )
    try:
        with engine.connect() as conn:
            if postgres:
                conn.exec_driver_sql("SET TRANSACTION READ ONLY")
                conn.exec_driver_sql("SET LOCAL statement_timeout = '5s'")
            else:  # SQLite is permitted only for isolated tests by Settings.
                conn.exec_driver_sql("PRAGMA query_only=ON")
            conn.execute(text("SELECT 1"))
            current = set(MigrationContext.configure(conn).get_current_heads())
            if current != heads:
                return "migrations_required"
            if set(Base.metadata.tables) - set(inspect(conn).get_table_names()):
                return "schema_incomplete"
    finally:
        engine.dispose()
    return "ok"


def main(argv=None):
    parser = argparse.ArgumentParser(description="Kontrola konfiguracji centrali CCTV")
    parser.add_argument(
        "--check-database", action="store_true", help="Sprawdź bazę i migracje tylko do odczytu"
    )
    args = parser.parse_args(argv)
    try:
        settings = get_settings()
    except (ValueError, OSError):
        print("CONFIGURATION_INVALID: sprawdź ustawienia; dane dostępowe są ukryte.")
        return 1
    url = make_url(settings.database_url)
    print("Configuration is valid")
    print(f"Environment: {settings.app_env.value}")
    print(f"Database host: {url.host or 'local socket'}")
    print(f"Database port: {url.port or 5432}")
    print(f"Database name: {url.database}")
    print("Credentials and encryption key: hidden")
    if settings.probe_v2_ca_cert:
        try:
            check_probe_ca(settings)
        except (OSError, ValueError, TypeError):
            print("PROBE_CA_INVALID: brak pliku, praw odczytu albo klucz nie pasuje.")
            return 1
        print("PROBE_CA_OK: urząd certyfikatów sond jest czytelny, klucz pasuje.")
    if not args.check_database:
        print("Database connectivity and migrations: not checked (use --check-database)")
        return 0
    try:
        status = check_database(settings)
    except (SQLAlchemyError, OSError):
        print("DATABASE_UNAVAILABLE: sprawdź usługę bazy, adres i uprawnienia logowania.")
        return 1
    except (CommandError, ValueError):
        print("MIGRATION_CONFIGURATION_INVALID: sprawdź kompletność plików projektu.")
        return 1
    messages = {
        "ok": "DATABASE_OK: połączenie, wersje migracji i obecność tabel są poprawne.",
        "migrations_required": (
            "MIGRATIONS_REQUIRED: wersje bazy i plików różnią się; "
            "przejrzyj migracje według docs/SERWER.md. Niczego nie zmieniono."
        ),
        "schema_incomplete": (
            "SCHEMA_INCOMPLETE: brakuje wymaganych tabel mimo oznaczenia migracji. "
            "Sprawdź schemat; nie wykonuj automatycznie stamp ani downgrade."
        ),
    }
    print(messages[status])
    return 0 if status == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
