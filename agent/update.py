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
PROBE_USER = "cctv-probe"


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
            if (
                member.name.startswith("/")
                or not parts
                or parts[0] != "agent"
                or ".." in parts
                or not (member.isfile() or member.isdir())
            ):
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


def read_small(path, limit):
    """Read a file the unprivileged program wrote, refusing links and oversized files."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        if not os.fstat(fd).st_mode & 0o100000:  # a regular file only
            raise Rejected("update_package")
        with os.fdopen(fd, "rb", closefd=False) as handle:
            data = handle.read(limit + 1)
    finally:
        os.close(fd)
    if len(data) > limit:
        raise Rejected("update_package")
    return data


def write_result(results, command_id, status, detail, version):
    results.mkdir(mode=0o755, exist_ok=True)
    body = {
        "command_id": command_id,
        "status": status,
        "detail": detail,
        "version": version,
        "finished_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    temporary = results / f".{command_id}.tmp"
    temporary.write_text(json.dumps(body), encoding="utf-8")
    os.chmod(temporary, 0o644)
    os.replace(temporary, results / f"{command_id}.json")


def switch(base, release):
    link = base / ".current.new"
    if link.is_symlink() or link.exists():
        link.unlink()
    link.symlink_to(release)
    os.replace(link, base / "current")


def restart(services=SERVICES):
    subprocess.run(["systemctl", "restart", *services], check=False, timeout=120)


def healthy(version, since, status=STATUS, within=HEALTHY_WITHIN_S, sleep=time.sleep):
    """The new program runs and has reached the central after the switch."""
    deadline = time.monotonic() + within
    while time.monotonic() < deadline:
        sleep(5)
        try:
            data = json.loads(status.read_text(encoding="utf-8"))
            central = data.get("central") or {}
            last = central.get("last_ok_at")
            if (
                data.get("agent_version") == version
                and last
                and datetime.fromisoformat(last) >= since
                and not central.get("failures")
            ):
                return True
        except (OSError, ValueError, TypeError):
            continue
    return False


def check_release(release):
    """The new program must at least start its modules as the probe user."""
    python = release / ".venv" / "bin" / "python"
    try:
        done = subprocess.run(
            [
                "runuser",
                "-u",
                PROBE_USER,
                "--",
                str(python),
                "-c",
                "import agent.probe_v2, agent.screen, agent.recordings",
            ],
            cwd=release,
            env={"PATH": "/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1"},
            capture_output=True,
            timeout=90,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise Rejected("update_check") from None
    if done.returncode:
        raise Rejected("update_check")


def own_by_root(path):
    for root, dirs, files in os.walk(path):
        for name in [*dirs, *files]:
            os.lchown(os.path.join(root, name), 0, 0)
    os.lchown(path, 0, 0)


def install(
    spool=SPOOL,
    base=BASE,
    results=RESULTS,
    public_key=PUBLIC_KEY,
    restart=restart,
    healthy=healthy,
    check=check_release,
    own=own_by_root,
):
    """Install one requested package. Returns (status, detail)."""
    request_path = spool / "request.json"
    if not request_path.exists() and not request_path.is_symlink():
        return None
    try:
        request = json.loads(read_small(request_path, 1024))
        command_id = str(request["command_id"])
        if not re.fullmatch(r"[0-9a-f-]{36}", command_id):
            raise ValueError
    except (OSError, ValueError, KeyError, TypeError, Rejected):
        request_path.unlink(missing_ok=True)
        return None
    version = None
    try:
        manifest_bytes = read_small(spool / "manifest.json", MAX_MANIFEST)
        signature = read_small(spool / "manifest.sig", 64)
        data = read_small(spool / "package.tar", MAX_PACKAGE)
    except (OSError, Rejected):
        manifest_bytes = signature = data = None
    finally:
        for name in ("request.json", "manifest.json", "manifest.sig", "package.tar"):
            (spool / name).unlink(missing_ok=True)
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
        since = datetime.now(UTC).replace(microsecond=0)
        switch(base, release)
        restart()
        if not healthy(version, since):
            switch(base, current)
            restart()
            raise Rejected("update_rolled_back")
        write_result(results, command_id, "completed", "update_installed", version)
        return "completed", "update_installed"
    except Rejected as exc:
        write_result(results, command_id, "failed", exc.code, version)
        return "failed", exc.code
    except Exception:  # noqa: BLE001 - the panel gets a short code, the journal the rest
        write_result(results, command_id, "failed", "update_failed", version)
        raise


def main():
    if os.geteuid() != 0:
        print("Program instalujący działa tylko jako root.", file=sys.stderr)
        return 2
    os.umask(0o022)
    outcome = install()
    if outcome:
        print("Aktualizacja sondy:", *outcome)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
