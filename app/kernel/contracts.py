"""The stable extension interface. Kernel API 1; modules are trusted local code."""

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

KERNEL_API = 1


@dataclass(frozen=True)
class Job:
    name: str
    interval_s: int
    run: Callable
    critical: bool = True


@dataclass(frozen=True)
class Module:
    id: str
    name: str
    version: str = "1.0.0"
    kernel_api: int = KERNEL_API
    requires: tuple[str, ...] = ()
    routers: tuple = ()
    handlers: dict[str, Callable] = field(default_factory=dict)
    jobs: tuple[Job, ...] = ()
    dashboard: Callable | None = None
    health: Callable | None = None
    assets: Path | None = None
    ui_entry: str | None = None
    settings_type: type | None = None


@dataclass
class Context:
    settings: object
    sessions: Callable
    modules: object
    module_id: str

    def config(self):
        definition = self.modules.by_id[self.module_id]
        if definition.settings_type is None:
            return None
        import os

        env = None if self.settings.app_env == "test" else os.environ.get("CCTV_ENV_FILE", ".env")
        return definition.settings_type(
            _env_file=env, **self.settings.module_overrides.get(self.module_id, {})
        )
