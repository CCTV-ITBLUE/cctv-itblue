import hashlib
import tarfile

import pytest

from scripts.package_probe import build
from tests.tls_helper import Authority, private_key_pem


def test_package_contains_only_public_configuration(tmp_path):
    ca = Authority("Package test")
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    (runtime / "pilot-ca.pem").write_text(ca.pem, encoding="ascii")
    (runtime / "probe.ini").write_text("[probe]\n", encoding="utf-8")
    (runtime / "gateway.conf").write_text("secret", encoding="ascii")
    archive = build(runtime, tmp_path / "out", None)
    with tarfile.open(archive, "r:gz") as package:
        names = {member.name.split("/", 1)[1] for member in package.getmembers()}
    assert {"agent/probe_v2.py", "install-probe-v2.sh", "probe.ini", "pilot-ca.pem"} <= names
    assert not any(name.endswith((".key", "gateway.conf")) for name in names)
    expected = hashlib.sha256(archive.read_bytes()).hexdigest()
    assert archive.with_suffix(".gz.sha256").read_text().split()[0] == expected


def test_package_refuses_private_key(tmp_path):
    ca = Authority("Package test")
    (tmp_path / "pilot-ca.pem").write_bytes(ca.pem.encode() + private_key_pem(ca.key))
    with pytest.raises(ValueError):
        build(tmp_path, tmp_path / "out", None)
