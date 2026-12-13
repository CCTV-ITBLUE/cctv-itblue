from io import StringIO

import pytest
from alembic.config import Config
from cryptography.fernet import Fernet
from sqlalchemy import create_engine, inspect

from alembic import command
from app.kernel.config import get_settings
from app.kernel.models import Base


def configure(monkeypatch, url, environment="test"):
    monkeypatch.setenv("APP_ENV", environment)
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setenv("FERNET_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("COOKIE_SECURE", "true")
    monkeypatch.setenv("ALLOW_PRODUCTION_MIGRATIONS", "false")
    get_settings.cache_clear()


def test_upgrade_matches_models_and_downgrade_in_isolated_sqlite(tmp_path, monkeypatch):
    url = "sqlite:///" + str(tmp_path / "migration.sqlite3")
    configure(monkeypatch, url)
    cfg = Config("alembic.ini")
    command.upgrade(cfg, "head")
    engine = create_engine(url)
    assert set(inspect(engine).get_table_names()) == set(Base.metadata.tables) | {"alembic_version"}
    for name, table in Base.metadata.tables.items():
        assert {c["name"] for c in inspect(engine).get_columns(name)} == set(table.columns.keys())
    command.check(cfg)
    command.downgrade(cfg, "base")
    assert inspect(engine).get_table_names() == ["alembic_version"]
    command.upgrade(cfg, "head")
    engine.dispose()
    get_settings.cache_clear()


def test_postgresql_sql_contains_protection_constraints(monkeypatch):
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://cctv.example.test")
    configure(
        monkeypatch,
        "postgresql+psycopg://test:password-of-16-characters@localhost/cctv_itblue",
        "production",
    )
    stream = StringIO()
    cfg = Config("alembic.ini", output_buffer=stream)
    command.upgrade(cfg, "head", sql=True)
    sql = stream.getvalue()
    assert "TIMESTAMP WITH TIME ZONE" in sql and "JSONB" in sql
    assert "CREATE UNIQUE INDEX uq_probes_one_primary_per_location" in sql
    assert "CREATE TABLE result_receipts" in sql and "CREATE TABLE scheduled_observations" in sql
    # The guard fires before any production database connection is attempted.
    with pytest.raises(RuntimeError, match="Production migrations are blocked"):
        command.upgrade(cfg, "head")
    get_settings.cache_clear()


def test_upgrade_preserves_existing_inventory_credentials_and_incident(tmp_path, monkeypatch):
    import uuid
    from datetime import UTC, datetime

    from sqlalchemy import MetaData, insert

    from app.kernel.database import make_sessions
    from app.kernel.models import Device
    from app.modules.alarms.models import Incident, IncidentCause

    url = "sqlite:///" + str(tmp_path / "upgrade-data.sqlite3")
    configure(monkeypatch, url)
    cfg = Config("alembic.ini")
    command.upgrade(cfg, "0001")
    engine = create_engine(url)
    old = MetaData()
    old.reflect(engine)
    ids = {k: uuid.uuid4() for k in ("organization", "location", "device", "incident")}
    now = datetime.now(UTC)
    encrypted = "encrypted-historical-secret-preserve-verbatim"
    with engine.begin() as conn:
        conn.execute(
            insert(old.tables["organizations"]).values(
                id=ids["organization"].hex, name="Historyczny klient"
            )
        )
        conn.execute(
            insert(old.tables["locations"]).values(
                id=ids["location"].hex, organization_id=ids["organization"].hex, name="Historia"
            )
        )
        conn.execute(
            insert(old.tables["devices"]).values(
                id=ids["device"].hex,
                location_id=ids["location"].hex,
                name="Historyczna kamera",
                ip_address="192.0.2.1",
                password_encrypted=encrypted,
                serial_number="SERIAL-OLD",
            )
        )
        conn.execute(
            insert(old.tables["incidents"]).values(
                id=ids["incident"].hex,
                location_id=ids["location"].hex,
                device_id=ids["device"].hex,
                cause="stream_error",
                opened_at=now,
                last_observed_at=now,
            )
        )
    command.upgrade(cfg, "head")
    with make_sessions(engine)() as db:
        device = db.get(Device, ids["device"])
        assert device.password_encrypted == encrypted and device.serial_number == "SERIAL-OLD"
        assert device.scan_interval_s is None and device.service_notes is None
        assert device.camera_profile == "rtsp" and device.onvif_port == 80
        assert device.onvif_tls is False
        incident = db.get(Incident, ids["incident"])
        assert incident.closed_at is None and incident.severity == "critical"
        incident.cause = IncidentCause.PROBE_NEVER_SEEN
        db.commit()  # Proves the old enum constraint was replaced, not left behind.
    engine.dispose()
    get_settings.cache_clear()
