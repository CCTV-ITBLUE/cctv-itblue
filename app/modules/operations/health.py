import json
from datetime import datetime
from pathlib import Path

from app.kernel.models import utc_now


def backup_status(cfg):
    path = Path(cfg.backup_marker)
    try:
        if path.stat().st_size > 8192:
            raise ValueError("Invalid marker")
        data = json.loads(path.read_text())
        if data.get("status") != "ok":
            return {"status": "failed"}
        at = datetime.fromisoformat(data["completed_at"].replace("Z", "+00:00"))
        age = (utc_now() - at).total_seconds() / 3600
        return {
            "status": "ok" if 0 <= age <= cfg.backup_max_age_h else "stale",
            "completed_at": at,
            "offsite": data.get("offsite") is True,
        }
    except (OSError, ValueError, KeyError, TypeError):
        return {"status": "not_configured"}


def health(context, db):
    cfg = context.config()
    state = backup_status(cfg)
    problem = None if state["status"] == "ok" else state["status"]
    if not problem and cfg.require_offsite and not state.get("offsite"):
        problem = "no_offsite"
    return [
        {
            "module": context.module_id,
            "job": "backup",
            "ready": not problem,
            "critical": cfg.require_backup,
            "error_code": "backup_unverified" if problem else None,
            "problem": problem,
            "last_success_at": state.get("completed_at"),
        }
    ]
