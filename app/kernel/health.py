"""Readiness of enabled extension workers, separate from API liveness."""

from sqlalchemy import select

from app.kernel.contracts import Context
from app.kernel.models import KernelJob, Operator, utc_now


def operational_health(sessions, registry, settings):
    checks = []
    now = utc_now()
    with sessions() as db:
        db.execute(select(Operator.id).limit(1))
        for module in registry.by_id.values():
            if module.health:
                try:
                    checks.extend(
                        module.health(Context(settings, sessions, registry, module.id), db)
                    )
                except Exception:
                    checks.append(
                        {
                            "module": module.id,
                            "job": "configuration",
                            "ready": False,
                            "critical": True,
                            "error_code": "configuration_failed",
                        }
                    )
            jobs = [("events", settings.worker_stale_after_s, True)] if module.handlers else []
            jobs += [
                (j.name, max(settings.worker_stale_after_s, 2 * j.interval_s), j.critical)
                for j in module.jobs
            ]
            for name, threshold, critical in jobs:
                row = db.get(KernelJob, module.id + ":" + name)
                ok = bool(
                    row
                    and row.last_success_at
                    and not row.error_code
                    and (now - row.last_success_at).total_seconds() <= threshold
                )
                checks.append(
                    {
                        "module": module.id,
                        "job": name,
                        "ready": ok,
                        "critical": critical,
                        "last_success_at": row.last_success_at if row else None,
                        "error_code": row.error_code if row else "not_started",
                    }
                )
    return {"ready": all(x["ready"] for x in checks if x["critical"]), "checks": checks}
