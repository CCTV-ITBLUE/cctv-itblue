from contextlib import contextmanager

import pytest
from alembic.util.exc import CommandError
from cryptography.fernet import Fernet
from sqlalchemy import create_engine, event, text
from sqlalchemy.exc import OperationalError

from alembic import command
from app.kernel.config import Settings, get_settings
from scripts import check_config
from scripts.migrate import configuration


@pytest.fixture
def database(tmp_path, monkeypatch):
    path = tmp_path / "startup.sqlite3"
    settings = Settings(
        _env_file=None,
        app_env="test",
        database_url="sqlite:///" + str(path),
        fernet_key=Fernet.generate_key().decode(),
        cookie_secure=False,
    )
    monkeypatch.setenv("CCTV_ENV_FILE", str(tmp_path / "unused.env"))
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("DATABASE_URL", settings.database_url)
    monkeypatch.setenv("FERNET_KEY", settings.fernet_key.get_secret_value())
    get_settings.cache_clear()
    monkeypatch.setattr(check_config, "get_settings", lambda: settings)
    yield settings, path
    get_settings.cache_clear()


def test_default_config_check_does_not_connect(database, monkeypatch, capsys):
    def forbidden(*args, **kwargs):
        pytest.fail("Connection without explicit flag")

    monkeypatch.setattr(check_config, "create_engine", forbidden)
    assert check_config.main([]) == 0
    assert "not checked" in capsys.readouterr().out


def test_probe_ca_is_checked_before_the_first_pairing(database, tmp_path, capsys):
    settings, _ = database
    settings.probe_v2_ca_cert = str(tmp_path / "brak.pem")
    assert check_config.main([]) == 1
    assert "PROBE_CA_INVALID" in capsys.readouterr().out


def test_migrated_database_check_is_read_only(database, monkeypatch, capsys):
    settings, path = database
    command.upgrade(configuration(), "heads")
    before = path.read_bytes()
    engine = create_engine(settings.database_url)
    statements = []

    @event.listens_for(engine, "before_cursor_execute")
    def record(conn, cursor, statement, params, context, many):
        statements.append(statement.strip().split()[0].upper())

    monkeypatch.setattr(check_config, "create_engine", lambda *a, **k: engine)
    assert check_config.main(["--check-database"]) == 0
    assert "DATABASE_OK" in capsys.readouterr().out
    assert set(statements) <= {"SELECT", "PRAGMA"}
    assert path.read_bytes() == before


@pytest.mark.parametrize("revision", [None, "0001"])
def test_empty_or_old_database_needs_migrations(database, revision, capsys):
    settings, _ = database
    if revision:
        command.upgrade(configuration(), revision)
    else:
        engine = create_engine(settings.database_url)
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        engine.dispose()
    assert check_config.main(["--check-database"]) == 1
    assert "MIGRATIONS_REQUIRED" in capsys.readouterr().out


def test_unknown_database_revision_is_not_treated_as_current(database, capsys):
    settings, _ = database
    command.upgrade(configuration(), "heads")
    engine = create_engine(settings.database_url)
    with engine.begin() as conn:
        conn.execute(text("UPDATE alembic_version SET version_num = 'unknown_revision'"))
    engine.dispose()
    assert check_config.main(["--check-database"]) == 1
    assert "MIGRATIONS_REQUIRED" in capsys.readouterr().out


def test_missing_table_is_detected_even_with_current_revision(database, capsys):
    settings, _ = database
    command.upgrade(configuration(), "heads")
    engine = create_engine(settings.database_url)
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE operator_sessions"))
    engine.dispose()
    assert check_config.main(["--check-database"]) == 1
    assert "SCHEMA_INCOMPLETE" in capsys.readouterr().out


def test_all_module_migration_heads_are_required(database, tmp_path, monkeypatch, capsys):
    cfg = configuration()
    extra = tmp_path / "module_migrations"
    extra.mkdir()
    (extra / "branch.py").write_text(
        'revision = "startup_module_1"\ndown_revision = "0001"\n'
        "branch_labels = None\ndepends_on = None\n"
        "def upgrade():\n    pass\ndef downgrade():\n    pass\n"
    )
    import os

    cfg.set_main_option(
        "version_locations", cfg.get_main_option("version_locations") + os.pathsep + str(extra)
    )
    monkeypatch.setattr(check_config, "configuration", lambda: cfg)
    command.upgrade(cfg, "heads")
    assert check_config.main(["--check-database"]) == 0
    assert "DATABASE_OK" in capsys.readouterr().out
    engine = create_engine(database[0].database_url)
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM alembic_version WHERE version_num = 'startup_module_1'"))
    engine.dispose()
    assert check_config.main(["--check-database"]) == 1
    assert "MIGRATIONS_REQUIRED" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (OperationalError("secret-dsn", {}, Exception("private-password")), "DATABASE_UNAVAILABLE"),
        (CommandError("private-password"), "MIGRATION_CONFIGURATION_INVALID"),
    ],
)
def test_database_errors_do_not_expose_details(database, monkeypatch, capsys, error, code):
    def fail(_):
        raise error

    monkeypatch.setattr(check_config, "check_database", fail)
    assert check_config.main(["--check-database"]) == 1
    output = capsys.readouterr()
    assert code in output.out
    assert "private-password" not in output.out + output.err
    assert "secret-dsn" not in output.out + output.err
    assert database[0].fernet_key.get_secret_value() not in output.out + output.err


def test_invalid_settings_do_not_print_validation_input(monkeypatch, capsys):
    def fail():
        raise ValueError("private-password private-key")

    monkeypatch.setattr(check_config, "get_settings", fail)
    assert check_config.main([]) == 1
    output = capsys.readouterr()
    assert "CONFIGURATION_INVALID" in output.out
    assert "private-password" not in output.out + output.err


def test_postgresql_diagnostic_uses_read_only_and_bounded_queries(monkeypatch):
    from types import SimpleNamespace

    settings = Settings(
        _env_file=None,
        database_url="postgresql+psycopg://user:private-password@db/cctv_itblue_dev",
        fernet_key=Fernet.generate_key().decode(),
    )
    statements, options = [], {}

    class Engine:
        @contextmanager
        def connect(self):
            yield self

        def exec_driver_sql(self, statement):
            statements.append(statement)

        def execute(self, statement):
            statements.append(str(statement))
            raise OperationalError("SELECT 1", {}, Exception("private-password"))

        def dispose(self):
            options["disposed"] = True

    def factory(url, **kwargs):
        options.update(kwargs)
        return Engine()

    monkeypatch.setattr(check_config, "create_engine", factory)
    monkeypatch.setattr(
        check_config.ScriptDirectory,
        "from_config",
        lambda cfg: SimpleNamespace(get_heads=lambda: ["0002"]),
    )
    with pytest.raises(OperationalError):
        check_config.check_database(settings)
    assert statements == [
        "SET TRANSACTION READ ONLY",
        "SET LOCAL statement_timeout = '5s'",
        "SELECT 1",
    ]
    assert options["connect_args"] == {"connect_timeout": 5}
    assert options["echo"] is False and options["hide_parameters"] is True
    assert options["disposed"] is True
