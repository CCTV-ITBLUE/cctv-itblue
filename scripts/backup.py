"""Daily database backup, proven by a real restore and then copied to another machine.

The dump is restored into a throwaway PostgreSQL server that listens on loopback only, with a
random password, and is deleted afterwards. The live database is only ever read. The result
goes to OPS_BACKUP_MARKER, which the panel and the phone warning read.

A copy on the same disk does not survive the loss of that disk. "offsite" is true only after
rsync has delivered the file to CCTV_BACKUP_OFFSITE.
"""

import argparse
import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psutil
from cryptography.fernet import Fernet
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app.kernel.config import get_settings
from app.modules.operations.settings import OperationsSettings

log = logging.getLogger("cctv-backup")
NAME = re.compile(r"cctv-(\d{8}T\d{6}Z)\.dump")
KEEP_DAYS = 30
KEEP_NEWEST = 7  # never deleted, however old
TRIAL = ".proba-"
# The copy must hold a number between two live counts. Measurements come and go meanwhile, so
# for them it is enough that they are there.
COUNTED = ("organizations", "locations", "devices", "probes", "operators", "test_logs")
MOVING = ("test_logs",)
SECRETS = (("devices", "password_encrypted"), ("recorders", "password_encrypted"))
OFFSITE = re.compile(r"[a-zA-Z0-9_][\w-]*@[a-zA-Z0-9][a-zA-Z0-9.-]*:/[a-zA-Z0-9/_-]+/")
WINDOW = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}


class BackupError(Exception):
    """Carries a description that is safe to write to the log."""


class Busy(Exception):
    """Another backup is running."""


def find_tools(directory=None):
    """The folder with the PostgreSQL programs; the newest installation by default."""
    places = [Path(directory)] if directory else []
    if not directory:
        found = shutil.which("initdb")
        places = [Path(found).parent] if found else []
        roots = (Path("C:/Program Files/PostgreSQL"), Path("/usr/lib/postgresql"))
        installed = [p for root in roots if root.is_dir() for p in root.glob("*/bin")]
        numbered = [p for p in installed if p.parent.name.isdigit()]
        places += sorted(numbered, key=lambda p: int(p.parent.name), reverse=True)
    for place in places:
        if all(shutil.which(name, path=str(place)) for name in ("initdb", "pg_ctl", "pg_dump")):
            return place
    raise BackupError("nie znaleziono programów PostgreSQL")


def run(tools, name, *arguments, password=None, timeout=1800):
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith("PG")}
    if password:
        env["PGPASSWORD"] = password
    # The server started by pg_ctl inherits a pipe and would keep it open, hence a file.
    with tempfile.TemporaryFile() as errors:
        try:
            code = subprocess.run(
                [shutil.which(name, path=str(tools)), *map(str, arguments)],
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=errors,
                timeout=timeout,
                **WINDOW,
            ).returncode
        except subprocess.TimeoutExpired:
            raise BackupError(f"{name}: przekroczony czas") from None
        if code:
            errors.seek(0)
            lines = errors.read().decode("utf-8", "replace").strip().splitlines()
            raise BackupError(f"{name}: kod {code}. {lines[-1][:200] if lines else ''}")


def connection(url):
    """The address for a command line, without the password."""
    return url.set(drivername="postgresql")._replace(password=None).render_as_string()


def is_running(data):
    """True only for the server of this very folder.

    After a power cut the number in postmaster.pid may belong to another process, even to the
    live database, and pg_ctl would stop it.
    """
    try:
        number = int((data / "postmaster.pid").read_text().split()[0])
        command = psutil.Process(number).cmdline()
    except (OSError, ValueError, IndexError, psutil.Error):
        return False
    return str(data).replace("\\", "/").lower() in " ".join(command).replace("\\", "/").lower()


def stop_server(tools, data):
    if is_running(data):
        run(tools, "pg_ctl", "stop", "-D", data, "-m", "immediate", "-w", timeout=60)


@contextmanager
def trial_server(tools, parent):
    """An empty private server. Yields the address of its database."""
    folder = Path(tempfile.mkdtemp(prefix=TRIAL, dir=parent))
    data = folder / "data"
    try:
        password = secrets.token_urlsafe(32)
        password_file = folder / "password"
        password_file.write_text(password, encoding="ascii")
        run(
            tools, "initdb", "-D", data, "-U", "trial", f"--pwfile={password_file}",
            "--auth=scram-sha-256", "--encoding=UTF8", "--no-locale", "--no-sync",
        )  # fmt: skip
        password_file.unlink()
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            port = free.getsockname()[1]
        options = (
            f"-p {port} -c listen_addresses=127.0.0.1 -c unix_socket_directories= -c fsync=off"
        )
        run(
            tools, "pg_ctl", "start", "-D", data, "-l", folder / "server.log",
            "-o", options, "-w", timeout=120,
        )  # fmt: skip
        yield make_url(f"postgresql+psycopg://trial:{password}@127.0.0.1:{port}/postgres")
    finally:
        try:
            stop_server(tools, data)
        finally:
            shutil.rmtree(folder, ignore_errors=True)


def clear_interrupted(tools, directory):
    """Remove what a run left behind when the computer went down in the middle of it."""
    for folder in directory.glob(TRIAL + "*"):
        try:
            stop_server(tools, folder / "data")
        except BackupError as exc:
            log.warning("Pozostałość po przerwanej próbie: %s", exc)
        shutil.rmtree(folder, ignore_errors=True)
    for unfinished in directory.glob("cctv-*.part"):
        unfinished.unlink(missing_ok=True)


def count(engine):
    with engine.connect() as db:
        rows = {t: db.scalar(text(f"SELECT count(*) FROM {t}")) for t in COUNTED}
        return rows, db.scalar(text("SELECT version_num FROM alembic_version"))


def check_restored(engine, before, after, revision, key):
    rows, restored_revision = count(engine)
    if restored_revision != revision:
        raise BackupError("odtworzona baza ma inną wersję schematu")
    for table, number in rows.items():
        low, high = sorted((before[table], after[table]))
        if not (number or not low if table in MOVING else low <= number <= high):
            raise BackupError(f"odtworzona tabela {table} ma inną liczbę wierszy")
    cipher = Fernet(key.encode())
    with engine.connect() as db:
        for table, column in SECRETS:
            query = f"SELECT {column} FROM {table} WHERE {column} IS NOT NULL"
            for value in db.scalars(text(query)):
                try:
                    cipher.decrypt(value.encode())
                except Exception:
                    raise BackupError("hasła kamer z kopii nie pasują do klucza centrali") from None
    return rows


def rotate(directory, now):
    """Delete old copies made by this program; every other file stays."""
    copies = sorted(p for p in directory.iterdir() if NAME.fullmatch(p.name))
    for path in copies[:-KEEP_NEWEST]:
        made = datetime.strptime(NAME.fullmatch(path.name)[1], "%Y%m%dT%H%M%SZ")
        if now - made.replace(tzinfo=UTC) > timedelta(days=KEEP_DAYS):
            path.unlink()
            path.with_suffix(".dump.sha256").unlink(missing_ok=True)


def write_marker(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    draft = path.with_name(path.name + ".part")
    draft.write_text(json.dumps(data) + "\n", encoding="utf-8")
    draft.chmod(0o644)  # read by the central, which runs as another user
    for attempt in range(20):
        try:
            return os.replace(draft, path)
        except PermissionError:  # Windows: the central is reading it right now.
            if attempt == 19:
                raise
            time.sleep(0.25)


@contextmanager
def only_one(directory):
    """A manual run must not disturb a scheduled one. The system drops the lock with the process."""
    with (directory / "kopie.lock").open("a+b") as file:
        try:
            file.seek(0)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise Busy from None
        yield


def back_up(settings, directory, tools):
    url = make_url(settings.database_url)
    if url.get_backend_name() != "postgresql":
        raise BackupError("kopia działa tylko dla PostgreSQL")
    clear_interrupted(tools, directory)
    now = datetime.now(UTC)
    final = directory / f"cctv-{now:%Y%m%dT%H%M%SZ}.dump"
    draft = final.with_suffix(".part")
    live = create_engine(url, hide_parameters=True)
    try:
        before, revision = count(live)
        run(
            tools, "pg_dump", "--format=custom", "--no-owner", "--no-acl", "--no-password",
            "--lock-wait-timeout=60000", "--dbname", connection(url),
            "--file", draft, password=url.password,
        )  # fmt: skip
        after, _ = count(live)
        with trial_server(tools, directory) as trial:
            run(
                tools, "pg_restore", "--no-owner", "--no-acl", "--exit-on-error",
                "--no-password", "--dbname", connection(trial), draft, password=trial.password,
            )  # fmt: skip
            restored = create_engine(trial, hide_parameters=True)
            try:
                key = settings.fernet_key.get_secret_value()
                rows = check_restored(restored, before, after, revision, key)
            finally:
                restored.dispose()
        with draft.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        os.replace(draft, final)
        final.with_suffix(".dump.sha256").write_text(f"{digest}  {final.name}\n", encoding="ascii")
    finally:
        live.dispose()
        draft.unlink(missing_ok=True)
    rotate(directory, now)
    return final, rows


def send(path, target):
    """Copy the finished dump to a separate machine. True when it has arrived."""
    if not target:
        return False
    if not OFFSITE.fullmatch(target):
        raise BackupError("nieprawidłowy cel kopii poza serwerem")
    ssh = "ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=15"
    program = shutil.which("rsync")
    if not program:
        raise BackupError("brak programu rsync")
    run(
        Path(program).parent, "rsync", "--protect-args", "--chmod=F600", "-e", ssh, "--",
        path, path.with_suffix(".dump.sha256"), target,
    )  # fmt: skip
    return True


def main(arguments=None):
    parser = argparse.ArgumentParser(description="Codzienna kopia bazy z próbą odtworzenia")
    parser.add_argument("--directory", required=True, type=Path)
    parser.add_argument("--pg-bin", type=Path, help="Katalog programów PostgreSQL")
    args = parser.parse_args(arguments)
    args.directory.mkdir(parents=True, exist_ok=True)
    handlers = [logging.FileHandler(args.directory / "kopie.log", encoding="utf-8")]
    if sys.stderr:  # absent in a scheduled run without a window
        handlers.append(logging.StreamHandler())
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", handlers=handlers
    )
    marker = None
    try:
        settings = get_settings()
        env = os.environ.get("CCTV_ENV_FILE", ".env")
        marker = Path(OperationsSettings(_env_file=env).backup_marker)
        directory = args.directory.resolve()
        with only_one(directory):
            final, rows = back_up(settings, directory, find_tools(args.pg_bin))
            done = datetime.now(UTC).isoformat()
            copy = {"status": "ok", "completed_at": done, "offsite": False}
            write_marker(marker, copy)  # the local copy counts even if sending it fails
            try:
                offsite = send(final, os.environ.get("CCTV_BACKUP_OFFSITE", ""))
            except BackupError as exc:
                log.error("Kopia lokalna udana, wysyłka poza serwer nie: %s", exc)
                return 1
            write_marker(marker, copy | {"offsite": offsite})
    except Busy:
        log.warning("Inna kopia jest w toku, ta nie została rozpoczęta.")
        return 2
    except Exception as exc:
        # Other messages may quote an address or a setting.
        log.error("Kopia nieudana: %s", exc if isinstance(exc, BackupError) else type(exc).__name__)
        if marker:
            write_marker(marker, {"status": "failed"})
        return 1
    log.info(
        "Kopia %s (%d kB) odtworzona próbnie: %s", final.name, final.stat().st_size // 1024, rows
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
