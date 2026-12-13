"""Alembic entry point discovering migration directories of trusted installed modules."""

import argparse
from pathlib import Path

from alembic.config import Config

from alembic import command
from app.kernel.registry import migration_directories


def configuration(output_buffer=None):
    cfg = Config("alembic.ini", output_buffer=output_buffer)
    paths = [str(Path("alembic/versions").resolve()), *migration_directories()]
    cfg.set_main_option("path_separator", "os")
    import os

    cfg.set_main_option("version_locations", os.pathsep.join(paths))
    return cfg


def main():
    parser = argparse.ArgumentParser(description="Migracje jądra i zainstalowanych modułów")
    parser.add_argument("command", choices=["upgrade", "current", "heads", "check"])
    parser.add_argument("target", nargs="?", default="heads")
    parser.add_argument("--sql", action="store_true")
    args = parser.parse_args()
    cfg = configuration()
    if args.command == "upgrade":
        command.upgrade(cfg, args.target, sql=args.sql)
    else:
        getattr(command, args.command)(cfg)


if __name__ == "__main__":
    main()
