"""Signed agent packages: signing, checking, unpacking and the root installer."""

import io
import json
import os
import tarfile
from types import SimpleNamespace

import pytest

from agent import update
from app.kernel import agent_packages
from scripts import agent_package

LINUX = pytest.mark.skipif(os.name == "nt", reason="symlinks and O_NOFOLLOW need Linux")


def release(root, version, body="x = 1\n"):
    (root / "agent").mkdir(parents=True)
    (root / "agent" / "__init__.py").write_text(f'__version__ = "{version}"\n', encoding="utf-8")
    (root / "agent" / "main.py").write_text(body, encoding="utf-8")
    return root


@pytest.fixture
def signed(tmp_path):
    key, public = tmp_path / "signing.key", tmp_path / "signing.pub"
    agent_package.keygen(key, public)
    out = tmp_path / "packages"
    agent_package.build(key, release(tmp_path / "source", "9.0.0"), out)
    return SimpleNamespace(
        key=key,
        public=public,
        out=out,
        manifest=(out / "agent-9.0.0.json").read_bytes(),
        signature=(out / "agent-9.0.0.sig").read_bytes(),
        tar=(out / "agent-9.0.0.tar").read_bytes(),
    )


def test_signed_package_is_accepted_and_repeatable(signed, tmp_path):
    manifest = update.read_manifest(signed.manifest, signed.signature, signed.public.read_bytes())
    assert manifest["version"] == "9.0.0" and manifest["product"] == update.PRODUCT
    update.check_package(manifest, signed.tar)
    again = tmp_path / "again"
    agent_package.build(signed.key, tmp_path / "source", again)
    assert (again / "agent-9.0.0.tar").read_bytes() == signed.tar
    agent_package.build(signed.key, tmp_path / "source", signed.out)  # same content: kept


def test_key_stays_private(signed):
    assert b"PRIVATE" not in signed.public.read_bytes()
    if os.name != "nt":
        assert signed.key.stat().st_mode & 0o077 == 0
    with pytest.raises(FileExistsError):
        agent_package.keygen(signed.key, signed.public)


def test_changed_manifest_other_key_or_damaged_package_is_refused(signed, tmp_path):
    public = signed.public.read_bytes()
    changed = signed.manifest.replace(b"9.0.0", b"9.0.1")
    with pytest.raises(update.Rejected, match="update_signature"):
        update.read_manifest(changed, signed.signature, public)
    agent_package.keygen(tmp_path / "other.key", tmp_path / "other.pub")
    with pytest.raises(update.Rejected, match="update_signature"):
        update.read_manifest(
            signed.manifest, signed.signature, (tmp_path / "other.pub").read_bytes()
        )
    manifest = update.read_manifest(signed.manifest, signed.signature, public)
    with pytest.raises(update.Rejected, match="update_package"):
        update.check_package(manifest, signed.tar + b"\0")
    with pytest.raises(update.Rejected, match="update_key"):
        update.read_manifest(signed.manifest, signed.signature, b"not a key")


def test_same_version_with_other_content_is_not_signed_again(signed, tmp_path):
    (tmp_path / "source" / "agent" / "main.py").write_text("x = 2\n", encoding="utf-8")
    with pytest.raises(SystemExit):
        agent_package.build(signed.key, tmp_path / "source", signed.out)


def tar_with(*members):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        for name, kind in members:
            info = tarfile.TarInfo(name)
            if kind == "link":
                info.type, info.linkname = tarfile.SYMTYPE, "/etc/shadow"
                tar.addfile(info)
            else:
                data = b'__version__ = "9.0.0"\n'
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


@pytest.mark.parametrize(
    "members",
    [
        [("agent/__init__.py", "file"), ("agent/evil.py", "link")],
        [("agent/__init__.py", "file"), ("agent/../../etc/cron.d/x", "file")],
        [("agent/__init__.py", "file"), ("etc/passwd", "file")],
        [("/agent/__init__.py", "file")],
        [("agent/__init__.py", "file"), ("agent/sub/x.py", "file")],
        [("agent/__init__.py", "file"), ("agent/run.sh", "file")],
    ],
)
def test_unpack_refuses_anything_but_plain_agent_files(members, tmp_path):
    with pytest.raises(update.Rejected, match="update_package"):
        update.unpack(tar_with(*members), tmp_path, "9.0.0")
    assert not (tmp_path / "agent").exists()


def test_unpack_checks_the_version_inside(signed, tmp_path):
    update.unpack(signed.tar, tmp_path / "ok", "9.0.0")
    assert update.installed_version(tmp_path / "ok") == "9.0.0"
    with pytest.raises(update.Rejected, match="update_package"):
        update.unpack(signed.tar, tmp_path / "other", "9.0.1")


def test_central_offers_only_complete_packages(signed):
    found = agent_packages.latest(signed.out)
    assert found["version"] == "9.0.0" and found["size"] == len(signed.tar)
    (signed.out / "agent-9.1.0.json").write_bytes(signed.manifest)  # no tar, no signature
    assert agent_packages.latest(signed.out)["version"] == "9.0.0"
    assert agent_packages.package(signed.out, "../x") is None
    assert agent_packages.latest(signed.out.parent / "none") is None
    assert agent_packages.updatable("1.5.0") and not agent_packages.updatable("1.4.3")


@pytest.fixture
def site(signed, tmp_path):
    base = tmp_path / "opt"
    old = release(base / "releases" / "agent-1.5.0", "1.5.0")
    (old / ".venv").mkdir()
    (old / ".venv" / "marker").write_text("venv", encoding="utf-8")
    os.symlink(old, base / "current")
    spool = tmp_path / "spool"
    spool.mkdir()
    calls = []

    def run(
        healthy=True,
        command_id="0" * 8 + "-0000-4000-8000-" + "0" * 12,
        signature=None,
        restart=None,
    ):
        for name, data in (
            ("package.tar", signed.tar),
            ("manifest.json", signed.manifest),
            ("manifest.sig", signature or signed.signature),
            ("request.json", json.dumps({"command_id": command_id}).encode()),
        ):
            (spool / name).write_bytes(data)
        return update.install(
            spool=spool,
            base=base,
            results=tmp_path / "results",
            public_key=signed.public,
            restart=restart or (lambda: calls.append("restart")),
            healthy=lambda version, since, **_: healthy,
            check=lambda path: calls.append("check"),
            own=lambda path: None,
            owner=None,
        )

    return SimpleNamespace(base=base, old=old, spool=spool, calls=calls, run=run, tmp=tmp_path)


@LINUX
def test_install_switches_to_the_new_release_and_reports(site):
    assert site.run() == ("completed", "update_installed")
    new = site.base / "releases" / "agent-9.0.0"
    assert (site.base / "current").resolve() == new
    assert (new / ".venv" / "marker").read_text(encoding="utf-8") == "venv"
    assert site.calls == ["check", "restart"]
    assert not list(site.spool.iterdir())
    result = json.loads(next((site.tmp / "results").glob("*.json")).read_text(encoding="utf-8"))
    assert result["status"] == "completed" and result["version"] == "9.0.0"
    assert site.run() == ("failed", "update_not_newer")  # no reinstall, no downgrade


@LINUX
def test_install_goes_back_when_the_new_program_does_not_reach_the_central(site):
    assert site.run(healthy=False) == ("failed", "update_rolled_back")
    assert (site.base / "current").resolve() == site.old
    assert site.calls == ["check", "restart", "restart"]


@LINUX
def test_install_refuses_unsigned_package_and_linked_files(site, tmp_path):
    assert site.run(signature=b"\0" * 64) == ("failed", "update_signature")
    assert (site.base / "current").resolve() == site.old
    assert not list(site.spool.iterdir())
    os.symlink(tmp_path / "elsewhere", site.spool / "request.json")
    assert (
        update.install(spool=site.spool, base=site.base, results=tmp_path / "r", owner=None) is None
    )
    assert not (site.spool / "request.json").is_symlink()
    assert site.calls == []


@LINUX
def test_failure_after_the_switch_goes_back_too(site):
    def broken():
        site.calls.append("restart")
        if len(site.calls) == 2:
            raise RuntimeError("systemctl")

    with pytest.raises(RuntimeError):
        site.run(restart=broken)
    assert (site.base / "current").resolve() == site.old
    result = json.loads(next((site.tmp / "results").glob("0*.json")).read_text(encoding="utf-8"))
    assert result["detail"] == "update_rolled_back"
    assert not (site.tmp / "results" / "pending.json").exists()


@LINUX
def test_install_cut_short_is_finished_or_undone_at_next_start(site):
    new = release(site.base / "releases" / "agent-9.0.0", "9.0.0")
    update.switch(site.base, new)
    results = site.tmp / "results"
    results.mkdir()
    update.write_json(
        results / "pending.json",
        {
            "command_id": "1" * 8 + "-0000-4000-8000-" + "1" * 12,
            "version": "9.0.0",
            "release": str(new),
            "previous": str(site.old),
        },
    )
    assert update.install(
        spool=site.spool,
        base=site.base,
        results=results,
        owner=None,
        restart=lambda: site.calls.append("restart"),
        healthy=lambda v, s, **_: False,
    ) == ("failed", "update_rolled_back")
    assert (site.base / "current").resolve() == site.old
    assert not (results / "pending.json").exists()


@LINUX
def test_only_the_running_and_the_previous_release_are_kept(site):
    older = release(site.base / "releases" / "agent-1.4.2", "1.4.2")
    keep = release(site.base / "releases" / "notes", "0.0.1")
    assert site.run() == ("completed", "update_installed")
    names = sorted(p.name for p in (site.base / "releases").iterdir())
    assert names == ["agent-1.5.0", "agent-9.0.0", "notes"]
    assert not older.exists() and keep.exists()


@LINUX
def test_unreadable_marker_goes_back_to_the_older_release(site):
    new = release(site.base / "releases" / "agent-9.0.0", "9.0.0")
    update.switch(site.base, new)
    results = site.tmp / "results"
    results.mkdir()
    (results / "pending.json").write_bytes(b"")
    restarts = []
    assert update.recover(site.base, results, lambda: restarts.append(1), None) is None
    assert (site.base / "current").resolve() == site.old and restarts == [1]
    assert not (results / "pending.json").exists()


@LINUX
def test_unreadable_marker_before_the_switch_changes_nothing(site):
    release(site.base / "releases" / "agent-9.0.0", "9.0.0")  # unpacked, never switched to
    results = site.tmp / "results"
    results.mkdir()
    (results / "pending.json").write_bytes(b"")
    assert update.recover(site.base, results, lambda: None, None) is None
    assert (site.base / "current").resolve() == site.old
