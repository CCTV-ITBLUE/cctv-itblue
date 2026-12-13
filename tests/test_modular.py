import ast
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.kernel.contracts import Context, Module
from app.kernel.events import publish
from app.kernel.models import EventReceipt, KernelEvent, KernelJob
from app.kernel.registry import Registry
from app.kernel.runtime import consume, run_cycle
from app.main import create_app
from tests import token_probe


def test_kernel_has_no_concrete_module_imports():
    for path in Path("app/kernel").glob("*.py"):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            names = (
                [node.module]
                if isinstance(node, ast.ImportFrom)
                else [a.name for a in node.names]
                if isinstance(node, ast.Import)
                else []
            )
            assert not any(
                name and (name.startswith("app.modules.") or name in {"app.models", "app.services"})
                for name in names
            ), path


def test_disabled_modules_do_not_import_and_kernel_accepts_sensors(fleet, monkeypatch):
    import app.kernel.registry as registry

    original = registry.import_module

    def guarded(name):
        assert not name.startswith("app.modules."), "Disabled module imported"
        return original(name)

    monkeypatch.setattr(registry, "import_module", guarded)
    core = create_app(
        fleet.settings.model_copy(update={"enabled_modules": ""}), fleet.app.state.engine
    )
    core.include_router(token_probe.router)
    with TestClient(core) as client:
        assert client.get("/api/v1/incidents").status_code == 404
        assert client.get("/api/v1/probes/tasks", headers=fleet.headers).status_code == 200
        assert client.get("/health").status_code == 200


def test_version_and_dependency_validation(monkeypatch):
    import app.kernel.registry as registry

    with pytest.raises(ValueError, match="requires"):
        Registry("notifications")
    with pytest.raises(ValueError, match="Unknown"):
        Registry("missing_module")
    monkeypatch.setattr(registry, "KERNEL_API", 2)
    with pytest.raises(ValueError, match="Incompatible"):
        Registry("alarms")


def test_out_of_order_commits_and_transactional_receipts(env, monkeypatch):
    seen = []
    module = Module(
        id="demo",
        name="Demo",
        handlers={"example.observed.v1": lambda db, event, ctx: seen.append(event.id)},
    )
    monkeypatch.setattr("app.kernel.registry.installed", lambda only=None: {"demo": module})
    registry = Registry("demo")
    ctx = Context(env.settings, env.sessions, registry, "demo")
    with env.sessions() as db:
        db.add(KernelEvent(id=100, topic="example.observed.v1", subject_id="a", payload={}))
        db.commit()
    assert consume(ctx) == 1
    with env.sessions() as db:
        db.add(KernelEvent(id=99, topic="example.observed.v1", subject_id="b", payload={}))
        db.commit()
    assert consume(ctx) == 1 and seen == [100, 99]
    assert consume(ctx) == 0
    with env.sessions() as db:
        assert len(list(db.scalars(select(EventReceipt)))) == 2


def test_module_failure_rolls_back_receipt_and_other_module_continues(env, monkeypatch):
    def broken(db, event, ctx):
        raise RuntimeError("private details must not be stored")

    manifests = {
        "broken": Module(id="broken", name="Broken", handlers={"example.failure.v1": broken}),
        "healthy": Module(
            id="healthy", name="Healthy", handlers={"example.failure.v1": lambda *_: None}
        ),
    }
    monkeypatch.setattr("app.kernel.registry.installed", lambda only=None: manifests)
    registry = Registry("broken,healthy")
    with env.sessions() as db:
        publish(db, "example.failure.v1", "x", {})
        db.commit()
    assert run_cycle(env.sessions, registry, env.settings, force=True) is False
    with env.sessions() as db:
        assert [r.module_id for r in db.scalars(select(EventReceipt))] == ["healthy"]
        assert db.get(KernelJob, "broken:events").error_code == "RuntimeError"


def test_event_payload_rejects_secrets(env):
    with env.sessions() as db:
        with pytest.raises(ValueError):
            publish(db, "example.bad.v1", "x", {"nested": {"password": "no"}})
        with pytest.raises(ValueError):
            publish(db, "example.bad", "x", {})


def test_generated_module_loads_routes_ui_and_migration_without_kernel_edit(
    tmp_path, monkeypatch, operator
):
    import importlib
    import sys

    from alembic.script import ScriptDirectory

    import app.modules
    from scripts.migrate import configuration
    from scripts.new_module import scaffold

    original = {str(p): p.read_bytes() for p in Path("app/kernel").glob("*.py")}
    name = "acceptance_extension"
    directory = scaffold(tmp_path, name, "Próba rozszerzenia")
    monkeypatch.setattr(app.modules, "__path__", [*app.modules.__path__, str(tmp_path)])
    importlib.invalidate_caches()
    try:
        registry = Registry(name)
        assert registry.public()[0]["ui"] == f"/modules/{name}/assets/index.js"
        model = importlib.import_module(f"app.modules.{name}.models").Entry
        model.__table__.create(operator.app.state.engine)
        app = create_app(
            operator.settings.model_copy(update={"enabled_modules": name}),
            operator.app.state.engine,
        )
        with TestClient(app) as client:
            response = client.post(
                "/api/v1/auth/login",
                json={"username": "operator", "password": "test-passphrase-long"},
            )
            client.headers["X-CSRF-Token"] = response.json()["csrf_token"]
            created = client.post(
                f"/api/v1/extensions/{name}/entries", json={"note": "Nowa funkcjonalność"}
            )
            assert created.status_code == 201
            assert (
                client.get(f"/api/v1/extensions/{name}/entries").json()[0]["note"]
                == "Nowa funkcjonalność"
            )
            assert client.get(f"/modules/{name}/assets/index.js").status_code == 200
        cfg = configuration()
        cfg.set_main_option(
            "version_locations",
            str(Path("alembic/versions").resolve())
            + __import__("os").pathsep
            + str(directory / "migrations"),
        )
        assert f"x_{name}_0001" in ScriptDirectory.from_config(cfg).get_heads()
        assert original == {str(p): p.read_bytes() for p in Path("app/kernel").glob("*.py")}
    finally:
        from app.kernel.models import Base

        if "model" in locals():
            Base.metadata.remove(model.__table__)
        for key in list(sys.modules):
            if key.startswith("app.modules." + name):
                sys.modules.pop(key, None)
