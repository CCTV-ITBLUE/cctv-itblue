"""The scheduled backup: proven by a real restore, honest about every failure."""

import json
import logging
import threading
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import psutil
import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import create_engine, select, text

from app.kernel.contracts import Context
from app.kernel.models import Base, KernelEvent, Location, Organization, Recorder
from app.kernel.registry import installed
from app.kernel.runtime import consume
from app.modules.notifications import backup_watch
from app.modules.notifications.backup_watch import TOPIC, watch_backup
from app.modules.notifications.service import dispatch
from scripts import backup
from tests.conftest import post

try:
    TOOLS = backup.find_tools()
except backup.BackupError:
    TOOLS = None
needs_postgres = pytest.mark.skipif(TOOLS is None, reason="PostgreSQL server programs not found")


@pytest.fixture(scope="module")
def source(tmp_path_factory):
    """A private PostgreSQL server holding a small synthetic central."""
    installed()
    key = Fernet.generate_key().decode()
    with backup.trial_server(TOOLS, tmp_path_factory.mktemp("source")) as url:
        engine = create_engine(url)
        Base.metadata.create_all(engine)
        with engine.begin() as db:
            db.execute(text("CREATE TABLE alembic_version (version_num varchar(32))"))
            db.execute(text("INSERT INTO alembic_version VALUES ('0012')"))
            organization, location = uuid.uuid4(), uuid.uuid4()
            db.execute(Organization.__table__.insert().values(id=organization, name="Zażółć"))
            db.execute(
                Location.__table__.insert().values(
                    id=location, organization_id=organization, name="Gęślą"
                )
            )
            db.execute(
                Recorder.__table__.insert().values(
                    id=uuid.uuid4(),
                    location_id=location,
                    name="Rejestrator",
                    ip_address="192.0.2.1",
                    onvif_port=80,
                    password_encrypted=Fernet(key.encode()).encrypt(b"x").decode(),
                )
            )
        settings = SimpleNamespace(
            database_url=url.render_as_string(hide_password=False), fernet_key=SecretStr(key)
        )
        yield SimpleNamespace(settings=settings, engine=engine)
        engine.dispose()


def left_behind(directory):
    return [p.name for p in directory.iterdir() if not backup.NAME.match(p.name)]


@needs_postgres
def test_copy_is_restored_and_checked(source, tmp_path):
    final, rows = backup.back_up(source.settings, tmp_path, TOOLS)
    assert rows["organizations"] == rows["locations"] == 1 and rows["devices"] == 0
    digest, name = final.with_suffix(".dump.sha256").read_text().split()
    assert name == final.name and len(digest) == 64
    assert left_behind(tmp_path) == []  # no trial server, no draft


@needs_postgres
def test_copy_unreadable_with_the_current_key_is_not_a_backup(source, tmp_path):
    settings = SimpleNamespace(
        database_url=source.settings.database_url,
        fernet_key=SecretStr(Fernet.generate_key().decode()),
    )
    with pytest.raises(backup.BackupError, match="nie pasują do klucza"):
        backup.back_up(settings, tmp_path, TOOLS)
    assert list(tmp_path.iterdir()) == []


@needs_postgres
def test_damaged_dump_is_not_a_backup(source, tmp_path, monkeypatch):
    real = backup.run

    def damage(tools, name, *arguments, **options):
        real(tools, name, *arguments, **options)
        if name == "pg_dump":
            draft = arguments[-1]
            draft.write_bytes(draft.read_bytes()[:-3000])

    monkeypatch.setattr(backup, "run", damage)
    with pytest.raises(backup.BackupError, match="pg_restore"):
        backup.back_up(source.settings, tmp_path, TOOLS)
    assert list(tmp_path.iterdir()) == []


@needs_postgres
def test_next_run_cleans_after_a_power_cut(source, tmp_path):
    stuck = tmp_path / (backup.TRIAL + "x")
    (stuck / "data").mkdir(parents=True)
    (stuck / "data" / "postmaster.pid").write_text("999999\n")
    (tmp_path / "cctv-x.part").write_text("x")
    backup.back_up(source.settings, tmp_path, TOOLS)
    assert left_behind(tmp_path) == []


@needs_postgres
def test_only_the_server_of_the_folder_is_ever_stopped(tmp_path):
    with backup.trial_server(TOOLS, tmp_path) as url:
        (folder,) = tmp_path.glob(backup.TRIAL + "*")
        number = (folder / "data" / "postmaster.pid").read_text().split()[0]
        # Another folder naming the same process, as after a power cut.
        stale = tmp_path / "other" / (backup.TRIAL + "y") / "data"
        stale.mkdir(parents=True)
        (stale / "postmaster.pid").write_text(number + "\n")
        backup.clear_interrupted(TOOLS, tmp_path / "other")
        assert not stale.exists()
        engine = create_engine(url)
        with engine.connect() as db:
            assert db.scalar(text("SELECT 1")) == 1
        engine.dispose()
        # The abandoned server itself is stopped and removed.
        backup.clear_interrupted(TOOLS, tmp_path)
        assert not folder.exists() and not psutil.pid_exists(int(number))


def test_fewer_rows_than_in_the_live_database_are_noticed(monkeypatch):
    live = dict.fromkeys(backup.COUNTED, 10)
    for table, number in (("devices", 9), ("devices", 13), ("test_logs", 0)):
        copy = live | {table: number}
        monkeypatch.setattr(backup, "count", lambda _, copy=copy: (copy, "0012"))
        with pytest.raises(backup.BackupError, match=table):
            backup.check_restored(None, live, live | {"devices": 12}, "0012", "")
    with pytest.raises(backup.BackupError, match="schematu"):
        backup.check_restored(None, live, live, "0011", "")


def test_rotation_keeps_the_newest_and_every_foreign_file(tmp_path):
    now = datetime(2026, 12, 31, tzinfo=UTC)
    for days in range(60):
        name = f"cctv-{now - timedelta(days=days):%Y%m%dT%H%M%SZ}.dump"
        (tmp_path / name).touch()
        (tmp_path / (name + ".sha256")).touch()
    for foreign in ("central-8000-20200101T000000Z.dump", "cctv-20200101.dump", "kopie.log"):
        (tmp_path / foreign).touch()
    backup.rotate(tmp_path, now)
    assert len(list(tmp_path.glob("cctv-*Z.dump"))) == 31
    assert len(list(tmp_path.glob("*.sha256"))) == 31
    assert (tmp_path / "central-8000-20200101T000000Z.dump").exists()
    backup.rotate(tmp_path, now + timedelta(days=900))  # a central off for years
    assert len(list(tmp_path.glob("cctv-*Z.dump"))) == backup.KEEP_NEWEST


@pytest.mark.parametrize("arrives", [True, False])
def test_copy_outside_the_server_counts_only_when_it_arrived(tmp_path, monkeypatch, arrives):
    marker, calls = tmp_path / "state" / "backup.json", []
    final = tmp_path / "cctv-20260101T000000Z.dump"

    def run(tools, name, *arguments, **_):
        calls.append([name, *map(str, arguments)])
        if not arrives:
            raise backup.BackupError("rsync: kod 255.")

    final.touch()
    monkeypatch.setattr(backup, "back_up", lambda *_: (final, {}))
    monkeypatch.setattr(backup, "find_tools", lambda _: None)
    monkeypatch.setattr(backup, "get_settings", lambda: None)
    monkeypatch.setattr(backup, "run", run)
    monkeypatch.setattr(backup.shutil, "which", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr(
        backup, "OperationsSettings", lambda **_: SimpleNamespace(backup_marker=str(marker))
    )
    monkeypatch.setenv("CCTV_BACKUP_OFFSITE", "backup@nas.example.test:/cctv/")
    assert backup.main(["--directory", str(tmp_path)]) == (0 if arrives else 1)
    assert calls[0][0] == "rsync" and calls[0][-1] == "backup@nas.example.test:/cctv/"
    data = json.loads(marker.read_text())
    assert data["status"] == "ok" and data["offsite"] is arrives
    with pytest.raises(backup.BackupError, match="nieprawidłowy cel"):
        backup.send(final, "-e evil@host:/x/")


def test_second_run_waits_for_no_one_and_spoils_nothing(tmp_path):
    with backup.only_one(tmp_path):
        with pytest.raises(backup.Busy), backup.only_one(tmp_path):
            pass
    with backup.only_one(tmp_path):
        pass


def test_marker_is_written_although_somebody_reads_it(tmp_path):
    marker = tmp_path / "backup.json"
    marker.write_text("{}")
    reader = marker.open()
    threading.Timer(0.6, reader.close).start()
    backup.write_marker(marker, {"status": "ok"})
    assert json.loads(marker.read_text()) == {"status": "ok"}


@pytest.mark.parametrize("failure", [None, RuntimeError("postgresql://u:SECRET@h/db")])
def test_result_goes_to_the_marker_without_secrets(tmp_path, monkeypatch, failure):
    marker = tmp_path / "state" / "backup.json"

    def back_up(*_):
        if failure:
            raise failure
        (tmp_path / "cctv.dump").touch()
        return tmp_path / "cctv.dump", {"devices": 1}

    monkeypatch.setattr(backup, "back_up", back_up)
    monkeypatch.setattr(backup, "find_tools", lambda _: None)
    monkeypatch.setattr(backup, "get_settings", lambda: None)
    monkeypatch.setattr(
        backup, "OperationsSettings", lambda **_: SimpleNamespace(backup_marker=str(marker))
    )
    root = logging.getLogger()
    before, root.handlers = root.handlers, []
    try:
        assert backup.main(["--directory", str(tmp_path)]) == (1 if failure else 0)
    finally:
        for handler in root.handlers:
            handler.close()
        root.handlers = before
    data = json.loads(marker.read_text())
    assert data["status"] == ("failed" if failure else "ok")
    assert failure or data["offsite"] is False
    assert "SECRET" not in (tmp_path / "kopie.log").read_text(encoding="utf-8")


# ---------------------------------------------------------------- phone warning
@pytest.fixture
def watched(operator, tmp_path, monkeypatch):
    monkeypatch.setattr(backup_watch, "streak", 0)
    monkeypatch.setattr(backup_watch, "PATIENCE", 1)
    marker = tmp_path / "backup.json"
    operator.settings.public_base_url = "https://cctv.example.test"
    operator.settings.module_overrides["operations"] = {
        "backup_marker": str(marker),
        "require_offsite": False,
    }
    operator.settings.module_overrides["notifications"] = {"notify_initial_delay_s": 0}
    target = {"label": "x", "channel": "email", "address": "a@example.test"}
    post(operator.client, "/notifications/targets", target)
    context = Context(
        operator.settings, operator.sessions, operator.app.state.modules, "notifications"
    )
    messages = []

    def look():
        watch_backup(context)
        consume(context)
        dispatch(context, sender=lambda cfg, t, m, id: messages.append(m))
        return [m["title"].split("— ")[1] for m in messages]

    def done(hours=0):
        at = datetime.now(UTC) - timedelta(hours=hours)
        marker.write_text(
            json.dumps({"status": "ok", "completed_at": at.isoformat(), "offsite": False})
        )

    return SimpleNamespace(look=look, done=done, marker=marker, messages=messages, env=operator)


def test_missing_backup_is_reported_once_and_so_is_its_return(watched):
    watched.done()
    assert watched.look() == []
    watched.done(hours=40)
    for _ in range(3):
        assert watched.look() == ["BRAK AKTUALNEJ KOPII BAZY"]
    assert "Ostatnia udana kopia: 20" in watched.messages[0]["short"]
    assert watched.messages[0]["path"] == "/#/operations"
    watched.marker.write_text('{"status":"failed"}')
    assert len(watched.look()) == 1
    watched.done()
    for _ in range(2):
        assert watched.look()[1:] == ["Kopia bazy znów działa"]


def test_warning_returns_every_day_until_fixed(watched):
    watched.marker.write_text('{"status":"failed"}')
    watched.look()
    with watched.env.sessions() as db:
        event = db.scalar(select(KernelEvent).where(KernelEvent.topic == TOPIC))
        event.occurred_at -= timedelta(hours=25)
        db.commit()
    assert len(watched.look()) == 2 and len(watched.look()) == 2
    assert "KOPIA BAZY NIEUDANA" in watched.messages[0]["title"]


def test_computer_back_from_a_weekend_gets_time_to_catch_up(watched, monkeypatch):
    monkeypatch.setattr(backup_watch, "PATIENCE", 6)
    watched.done(hours=60)
    for _ in range(5):
        assert watched.look() == []
    watched.done()
    assert watched.look() == []
    watched.done(hours=60)
    for _ in range(5):
        watched.look()
    assert watched.look() == ["BRAK AKTUALNEJ KOPII BAZY"]


def test_message_names_the_actual_problem(watched):
    assert watched.look() == ["BRAK KOPII BAZY"]  # never made
    watched.env.settings.module_overrides["operations"]["require_offsite"] = True
    with watched.env.sessions() as db:
        db.scalar(select(KernelEvent).where(KernelEvent.topic == TOPIC)).occurred_at -= timedelta(
            hours=25
        )
        db.commit()
    watched.done()
    assert watched.look()[1:] == ["BRAK KOPII BAZY POZA SERWEREM"]


def test_no_warning_when_the_owner_requires_no_backup(watched):
    watched.env.settings.module_overrides["operations"]["require_backup"] = False
    assert watched.look() == []
