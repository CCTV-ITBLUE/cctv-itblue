"""One isolated worker per enabled module; no feature logic in this entry point."""

import argparse
import logging
import time

from app.kernel.config import get_settings
from app.kernel.database import make_engine, make_sessions
from app.kernel.registry import Registry
from app.kernel.runtime import run_cycle


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--module", required=True)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    settings = get_settings()
    registry = Registry(settings.enabled_modules)
    if args.module not in registry.by_id:
        parser.error("Module is not enabled")
    sessions = make_sessions(make_engine(settings))
    while True:
        successful = run_cycle(sessions, registry, settings, args.module)
        if args.once:
            return 0 if successful else 1
        time.sleep(2)


if __name__ == "__main__":
    raise SystemExit(main())
