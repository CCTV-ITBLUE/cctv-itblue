"""Signed agent packages: checked by the probe, installed by a small root service.

The probe program runs without privileges and its files belong to root, so it cannot replace
itself. It only downloads a package the central offers, checks it and leaves it in its own
state directory. The root service (this file, copied once to INSTALLER) checks the signature
again with the key root keeps, unpacks the new release next to the current one, switches to it
and goes back when the new program does not reach the central. Only the agent directory is ever
replaced: never the system, its services or the probe's configuration.

The central keeps the signing key root-only; the panel never sees it.
"""

import hashlib
import io
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tarfile
import time
from datetime import UTC, datetime
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import load_pem_public_key

PRODUCT = "itblue-probe-agent"
MAX_PACKAGE = 20 * 1024 * 1024
MAX_MANIFEST = 4096
MAX_MEMBERS = 2000
VERSION = re.compile(r"\d{1,3}\.\d{1,3}\.\d{1,3}")
AGENT_VERSION = re.compile(r'^__version__ = "(\d{1,3}\.\d{1,3}\.\d{1,3})"$', re.M)

SPOOL = Path("/var/lib/cctv-probe-v2/update")  # written by the probe program
RESULTS = Path("/var/lib/cctv-probe-update")  # written by the root service only
PUBLIC_KEY = Path("/etc/cctv-probe-v2/update-signing.pub")
INSTALLER = Path("/usr/local/lib/itblue-probe-update/probe_update.py")
BASE = Path("/opt/itblue-probe-v2")
STATUS = Path("/run/cctv-probe-v2/status.json")
SERVICES = ("cctv-probe-v2", "cctv-probe-screen")
HEALTHY_WITHIN_S = 150
# After a power cut the router may come back later than the probe.
RECOVER_WITHIN_S = 600
PROBE_USER = "cctv-probe"
SPOOL_FILES = ("request.json", "manifest.json", "manifest.sig", "package.tar")
RELEASE_NAME = re.compile(r"\.?agent-\d{1,3}\.\d{1,3}\.\d{1,3}(\.new)?")


class Rejected(Exception):
    """A package that must not be installed; `code` is the short reason for the panel."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def version_key(version):
    return tuple(int(part) for part in version.split("."))


def read_manifest(manifest, signature, public_key_pem):
    """Return the manifest once its signature is right; anything else is rejected."""
    if len(manifest) > MAX_MANIFEST or len(signature) != 64:
        raise Rejected("update_signature")
    try:
        key = load_pem_public_key(public_key_pem)
    except ValueError:
        raise Rejected("update_key") from None
    if not isinstance(key, Ed25519PublicKey):
        raise Rejected("update_key")
    try:
        key.verify(signature, manifest)
    except InvalidSignature:
        raise Rejected("update_signature") from None
    try:
        data = json.loads(manifest)
    except ValueError:
        raise Rejected("update_signature") from None
    if (
        not isinstance(data, dict)
        or data.get("product") != PRODUCT
        or not isinstance(data.get("version"), str)
        or not VERSION.fullmatch(data["version"])
        or not isinstance(data.get("sha256"), str)
        or not re.fullmatch(r"[0-9a-f]{64}", data["sha256"])
        or not isinstance(data.get("size"), int)
        or not 0 < data["size"] <= MAX_PACKAGE
    ):
        raise Rejected("update_signature")
    return data


def check_package(manifest, data):
    if len(data) != manifest["size"] or hashlib.sha256(data).hexdigest() != manifest["sha256"]:
        raise Rejected("update_package")


def unpack(data, target, version):
    """Unpack only plain files under agent/; links, devices and paths outside are refused."""
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as archive:
        members = archive.getmembers()
        if not members or len(members) > MAX_MEMBERS:
            raise Rejected("update_package")
        for member in members:
            parts = Path(member.name).parts
            folder = parts == ("agent",) and member.isdir()
            module = (
                len(parts) == 2
                and parts[0] == "agent"
                and parts[1].endswith(".py")
                and member.isfile()
            )
            if member.name.startswith("/") or ".." in parts or not (folder or module):
                raise Rejected("update_package")
        archive.extractall(target, filter="data")
    init = Path(target) / "agent" / "__init__.py"
    found = AGENT_VERSION.search(init.read_text(encoding="utf-8")) if init.is_file() else None
    if not found or found.group(1) != version:
        raise Rejected("update_package")


def installed_version(release):
    init = Path(release) / "agent" / "__init__.py"
    found = AGENT_VERSION.search(init.read_text(encoding="utf-8")) if init.is_file() else None
    return found.group(1) if found else "0.0.0"


def read_small(name, limit, dir_fd=None):
    """Read a file the unprivileged program wrote: a plain file only, never a link, a FIFO or
    anything larger than the limit."""
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
    chunks, size = [], 0
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise Rejected("update_package")
        while size <= limit:
            chunk = os.read(fd, min(1 << 20, limit + 1 - size))
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
    finally:
        os.close(fd)
    if size > limit:
        raise Rejected("update_package")
    return b"".join(chunks)


def open_spool(spool, owner=PROBE_USER):
    """The spool directory itself, not a link put in its place; later reads go through it."""
    fd = os.open(spool, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    if owner is not None:
        import pwd

        try:
            uid = pwd.getpwnam(owner).pw_uid
        except KeyError:
            uid = None
        if os.fstat(fd).st_uid != uid:
            os.close(fd)
            raise Rejected("update_package")
    return fd


def clear_spool(fd):
    for name in SPOOL_FILES:
        try:
            if stat.S_ISDIR(os.stat(name, dir_fd=fd, follow_symlinks=False).st_mode):
                shutil.rmtree(name, dir_fd=fd)
            else:
                os.unlink(name, dir_fd=fd)
        except FileNotFoundError:
            pass
        except OSError:
            pass  # Nothing else to do; the next request replaces it.


def write_json(path, body):
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.unlink(missing_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(temporary, flags, 0o644)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(json.dumps(body))
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)
    sync()


def sync():
    """On the card before the next step: a power cut must not leave half-written files."""
    if hasattr(os, "sync"):
        os.sync()


def discard_spool(spool):
    """A spool that is not the probe's own directory: take it away so it cannot fire again."""
    try:
        parent = os.open(spool.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        return
    try:
        if stat.S_ISDIR(os.stat(spool.name, dir_fd=parent, follow_symlinks=False).st_mode):
            shutil.rmtree(spool.name, dir_fd=parent)
        else:
            os.unlink(spool.name, dir_fd=parent)
    except OSError:
        pass
    finally:
        os.close(parent)


def write_result(results, command_id, status, detail, version):
    results.mkdir(mode=0o755, exist_ok=True)
    body = {
        "command_id": command_id,
        "status": status,
        "detail": detail,
        "version": version,
        "finished_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    write_json(results / f"{command_id}.json", body)


def switch(base, release):
    link = base / ".current.new"
    if link.is_symlink() or link.exists():
        link.unlink()
    link.symlink_to(release)
    os.replace(link, base / "current")


def restart(services=SERVICES):
    try:
        subprocess.run(["systemctl", "restart", *services], check=False, timeout=240)
    except subprocess.TimeoutExpired:
        pass  # systemd keeps going; the health check decides.


def healthy(version, since, status=STATUS, within=HEALTHY_WITHIN_S, sleep=time.sleep):
    """The new program runs and has reached the central after the switch."""
    deadline = time.monotonic() + within
    while time.monotonic() < deadline:
        sleep(5)
        try:
            data = json.loads(read_small(status, 1024 * 1024))
            central = data.get("central") if isinstance(data, dict) else None
            if not isinstance(central, dict):
                continue
            last = central.get("last_ok_at")
            if (
                data.get("agent_version") == version
                and isinstance(last, str)
                and datetime.fromisoformat(last) >= since
                and not central.get("failures")
            ):
                return True
        except (OSError, ValueError, TypeError, Rejected):
            continue
    return False


def check_release(release):
    """The new program must at least load its modules as the probe user."""
    try:
        done = subprocess.run(
            [
                str(release / ".venv" / "bin" / "python"),
                "-c",
                "import agent.probe_v2, agent.screen, agent.recordings",
            ],
            cwd=release,
            env={"PATH": "/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1"},
            user=PROBE_USER,
            group=PROBE_USER,
            extra_groups=[],
            capture_output=True,
            timeout=90,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        raise Rejected("update_check") from None
    if done.returncode:
        raise Rejected("update_check")


def own_by_root(path):
    for root, dirs, files in os.walk(path):
        for name in [*dirs, *files]:
            os.lchown(os.path.join(root, name), 0, 0)
    os.lchown(path, 0, 0)


def prune(base, keep):
    """Keep the running release and the one before it; a venv copy is large."""
    for path in (base / "releases").iterdir():
        if (
            RELEASE_NAME.fullmatch(path.name)
            and path.is_dir()
            and not path.is_symlink()
            and path.resolve() not in keep
        ):
            shutil.rmtree(path, ignore_errors=True)


def go_back(base, previous, restart):
    try:
        switch(base, previous)
        sync()
    finally:
        restart()


def recover(base, results, restart, healthy):
    """An install cut short (power loss, timeout): finish it or go back, once."""
    marker = results / "pending.json"
    if not marker.is_file():
        return None
    current = (base / "current").resolve()
    try:
        pending = json.loads(marker.read_text(encoding="utf-8"))
        command_id, version = pending["command_id"], pending["version"]
        release, previous = Path(pending["release"]), Path(pending["previous"])
    except (OSError, ValueError, KeyError, TypeError):
        # Unreadable: if the newest release runs, the switch happened, so go back to the
        # newest older one (also an on-site release such as agent.XXXXXXXX). Otherwise the
        # switch never happened and there is nothing to undo.
        releases = [
            path
            for path in (base / "releases").iterdir()
            if not path.name.startswith(".") and path.is_dir() and not path.is_symlink()
        ]
        running = version_key(installed_version(current))
        newest = max((version_key(installed_version(p)) for p in releases), default=running)
        older = [p for p in releases if version_key(installed_version(p)) < running]
        if running >= newest and older:
            go_back(base, max(older, key=lambda p: version_key(installed_version(p))), restart)
        marker.unlink(missing_ok=True)
        sync()
        return None
    since = datetime.now(UTC).replace(microsecond=0)
    if current == release and healthy(version, since, within=RECOVER_WITHIN_S):
        outcome = ("completed", "update_installed")
    else:
        if current != previous and previous.is_dir():
            go_back(base, previous, restart)
        outcome = ("failed", "update_rolled_back")
    write_result(results, command_id, *outcome, version)
    marker.unlink(missing_ok=True)
    return outcome


def install(
    spool=SPOOL,
    base=BASE,
    results=RESULTS,
    public_key=PUBLIC_KEY,
    restart=restart,
    healthy=healthy,
    check=check_release,
    own=own_by_root,
    owner=PROBE_USER,
):
    """Install one requested package. Returns (status, detail), or None with nothing to do."""
    results.mkdir(mode=0o755, exist_ok=True)
    try:
        recovered = recover(base, results, restart, healthy)
    except Exception as exc:  # noqa: BLE001 - a new request must still be handled
        print("Dokończenie przerwanej instalacji nieudane:", type(exc).__name__, file=sys.stderr)
        recovered = None
    try:
        folder = open_spool(spool, owner)
    except FileNotFoundError:
        return recovered
    except (OSError, Rejected):
        discard_spool(spool)
        return recovered
    try:
        try:
            request = json.loads(read_small("request.json", 1024, dir_fd=folder))
            command_id = str(request["command_id"])
            if not re.fullmatch(r"[0-9a-f-]{36}", command_id):
                raise ValueError
        except (OSError, ValueError, KeyError, TypeError, AttributeError, Rejected):
            return recovered
        try:
            manifest_bytes = read_small("manifest.json", MAX_MANIFEST, dir_fd=folder)
            signature = read_small("manifest.sig", 64, dir_fd=folder)
            data = read_small("package.tar", MAX_PACKAGE, dir_fd=folder)
        except (OSError, Rejected):
            manifest_bytes = signature = data = None
    finally:
        clear_spool(folder)
        os.close(folder)
    version = None
    try:
        if data is None:
            raise Rejected("update_package")
        manifest = read_manifest(manifest_bytes, signature, public_key.read_bytes())
        check_package(manifest, data)
        version = manifest["version"]
        current = (base / "current").resolve()
        if version_key(version) <= version_key(installed_version(current)):
            raise Rejected("update_not_newer")
        release = base / "releases" / f"agent-{version}"
        building = base / "releases" / f".agent-{version}.new"
        for path in (building, release):
            if path.exists() and path != current:
                shutil.rmtree(path)
        building.mkdir(mode=0o755)
        try:
            unpack(data, building, version)
            shutil.copytree(current / ".venv", building / ".venv", symlinks=True)
            own(building)
            for root, dirs, files in os.walk(building / "agent"):
                for name in dirs:
                    os.chmod(os.path.join(root, name), 0o755)
                for name in files:
                    os.chmod(os.path.join(root, name), 0o644)
            os.chmod(building, 0o755)
            check(building)
        except BaseException:
            shutil.rmtree(building, ignore_errors=True)
            raise
        os.replace(building, release)
        sync()
        marker = results / "pending.json"
        write_json(
            marker,
            {
                "command_id": command_id,
                "version": version,
                "release": str(release),
                "previous": str(current),
            },
        )
        since = datetime.now(UTC).replace(microsecond=0)
        try:
            switch(base, release)
            sync()
            restart()
            ok = healthy(version, since)
        except BaseException:
            go_back(base, current, restart)
            marker.unlink(missing_ok=True)
            write_result(results, command_id, "failed", "update_rolled_back", version)
            raise
        if not ok:
            go_back(base, current, restart)
            marker.unlink(missing_ok=True)
            raise Rejected("update_rolled_back")
        marker.unlink(missing_ok=True)
        prune(base, {release.resolve(), current})
        write_result(results, command_id, "completed", "update_installed", version)
        return "completed", "update_installed"
    except Rejected as exc:
        write_result(results, command_id, "failed", exc.code, version)
        return "failed", exc.code
    except Exception:  # noqa: BLE001 - the panel gets a short code, the journal the rest
        if not (results / f"{command_id}.json").exists():
            write_result(results, command_id, "failed", "update_failed", version)
        raise


def main():
    if os.geteuid() != 0:
        print("Program instalujący działa tylko jako root.", file=sys.stderr)
        return 2
    os.umask(0o022)

    def stop(*_):
        raise SystemExit(1)  # So a stop or a timeout still goes back to the old release.

    signal.signal(signal.SIGTERM, stop)
    outcome = install()
    if outcome:
        print("Aktualizacja sondy:", *outcome)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
