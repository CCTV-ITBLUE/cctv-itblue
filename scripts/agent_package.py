"""Podpisane paczki programu sondy do zdalnej aktualizacji z panelu.

Uruchamiaj wyłącznie jako root na serwerze centrali:
  keygen  tworzy klucz podpisu (tylko root może go czytać) i zapisuje klucz publiczny,
  build   pakuje katalog agent/ wydania, podpisuje opis paczki i zapisuje ją dla centrali.
Panel i usługi centrali nigdy nie czytają klucza prywatnego.
"""

import argparse
import hashlib
import io
import json
import os
import re
import tarfile
from datetime import UTC, datetime
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

PRODUCT = "itblue-probe-agent"
AGENT_VERSION = re.compile(r'^__version__ = "(\d{1,3}\.\d{1,3}\.\d{1,3})"$', re.M)


def keygen(key_path, public_path):
    key_path, public_path = Path(key_path), Path(public_path)
    key = Ed25519PrivateKey.generate()
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(pem)
    public_path.write_bytes(public_pem(key_path))
    os.chmod(public_path, 0o644)
    print(f"Klucz utworzony. Klucz publiczny: {public_path}")


def public_pem(key_path):
    key = serialization.load_pem_private_key(Path(key_path).read_bytes(), password=None)
    return key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )


def prepare(output, group=None):
    """root:<group> 0750: the central's services read packages, only root writes them."""
    output.mkdir(mode=0o750, parents=True, exist_ok=True)
    if os.name == "nt":
        return
    info = output.lstat()
    if output.is_symlink() or info.st_uid != os.geteuid():
        raise SystemExit("Katalog paczek musi należeć do roota i nie może być dowiązaniem.")
    if group:
        import grp

        os.chown(output, 0, grp.getgrnam(group).gr_gid)
    os.chmod(output, 0o750)


def archive(source):
    """A repeatable tar of agent/*.py: same files, same bytes, whoever builds it."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.PAX_FORMAT) as tar:
        folder = tarfile.TarInfo("agent")
        folder.type, folder.mode, folder.mtime = tarfile.DIRTYPE, 0o755, 0
        tar.addfile(folder)
        for path in sorted((Path(source) / "agent").glob("*.py")):
            data = path.read_bytes()
            info = tarfile.TarInfo(f"agent/{path.name}")
            info.size, info.mode, info.mtime = len(data), 0o644, 0
            tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def build(key_path, source, output, group=None):
    source, output = Path(source), Path(output)
    found = AGENT_VERSION.search((source / "agent" / "__init__.py").read_text(encoding="utf-8"))
    if not found:
        raise SystemExit("Brak wersji programu sondy w agent/__init__.py.")
    version = found.group(1)
    data = archive(source)
    prepare(output, group)
    tar_path = output / f"agent-{version}.tar"
    if tar_path.exists():
        if tar_path.read_bytes() != data:
            raise SystemExit(f"Paczka {version} już istnieje i ma inną treść. Podnieś wersję.")
        print(f"Paczka {version} już jest.")
        return version
    manifest = json.dumps(
        {
            "product": PRODUCT,
            "version": version,
            "sha256": hashlib.sha256(data).hexdigest(),
            "size": len(data),
            "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    key = serialization.load_pem_private_key(Path(key_path).read_bytes(), password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise SystemExit("Klucz podpisu musi być typu Ed25519.")
    signature = key.sign(manifest)
    # The manifest goes last: the central offers a version only when all three files are there.
    for suffix, content in (("tar", data), ("sig", signature), ("json", manifest)):
        temporary = output / f".agent-{version}.{suffix}.tmp"
        temporary.unlink(missing_ok=True)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        with os.fdopen(os.open(temporary, flags, 0o644), "wb") as handle:
            handle.write(content)
        os.replace(temporary, output / f"agent-{version}.{suffix}")
    print(f"Paczka {version} podpisana ({len(data)} B).")
    return version


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    make_key = sub.add_parser("keygen")
    make_key.add_argument("--key", required=True)
    make_key.add_argument("--public", required=True)
    pack = sub.add_parser("build")
    pack.add_argument("--key", required=True)
    pack.add_argument("--source", required=True)
    pack.add_argument("--output", required=True)
    pack.add_argument("--group", default="cctv", help="grupa usług centrali (odczyt paczek)")
    args = parser.parse_args(argv)
    if args.action == "keygen":
        keygen(args.key, args.public)
    else:
        build(args.key, args.source, args.output, args.group)


if __name__ == "__main__":
    main()
