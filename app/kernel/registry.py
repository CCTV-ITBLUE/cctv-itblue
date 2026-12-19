"""Discover manifests; the kernel never imports a concrete feature module."""

from importlib import import_module
from pathlib import Path
from pkgutil import iter_modules

from app.kernel.contracts import KERNEL_API, Module


def installed(only=None):
    package = import_module("app.modules")
    found = {}
    for item in sorted(iter_modules(package.__path__), key=lambda x: x.name):
        if not item.ispkg or item.name.startswith("_"):
            continue
        if only is not None and item.name not in only:
            continue
        module = import_module(f"app.modules.{item.name}.module").module
        if not isinstance(module, Module) or module.id != item.name or module.id in found:
            raise ValueError("Invalid or duplicate module manifest")
        if module.kernel_api != KERNEL_API:
            raise ValueError(f"Incompatible kernel API: {module.id}")
        found[module.id] = module
    return found


class Registry:
    def __init__(self, enabled):
        requested = {x.strip() for x in enabled.split(",") if x.strip()}
        available = installed(requested)
        if requested - available.keys():
            raise ValueError("Unknown module: " + ", ".join(sorted(requested - available.keys())))
        ordered, visiting = {}, set()

        def add(name):
            if name in visiting:
                raise ValueError("Module dependency cycle")
            if name in ordered:
                return
            visiting.add(name)
            for dep in available[name].requires:
                if dep not in requested:
                    raise ValueError(f"Module {name} requires enabled module {dep}")
                add(dep)
            visiting.remove(name)
            ordered[name] = available[name]

        for name in sorted(requested):
            add(name)
        self.by_id = ordered

    def mount(self, app):
        from fastapi.staticfiles import StaticFiles

        for module in self.by_id.values():
            for router in module.routers:
                app.include_router(router)
            if module.assets:
                app.mount(f"/modules/{module.id}/assets", StaticFiles(directory=module.assets))

    def public(self):
        return [
            {
                "id": m.id,
                "name": m.name,
                "version": m.version,
                "kernel_api": m.kernel_api,
                "requires": m.requires,
                "ui": f"/modules/{m.id}/assets/{m.ui_entry}" if m.ui_entry else None,
            }
            for m in self.by_id.values()
        ]

    def dashboard(self, db, locations=None):
        """locations: None for everything, else the ids a Użytkownik may see."""
        values = {}
        for module in self.by_id.values():
            if module.dashboard:
                values.update(module.dashboard(db, locations))
        return values


def migration_directories():
    root = Path(import_module("app.modules").__file__).parent
    return [
        str(root / key / "migrations")
        for key in installed()
        if (root / key / "migrations").is_dir()
    ]
