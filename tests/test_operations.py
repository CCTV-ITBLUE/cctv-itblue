import json
from datetime import timedelta
from types import SimpleNamespace

from app.kernel.models import utc_now
from app.modules.operations.health import backup_status
from scripts.watchdog import evaluate


def test_watchdog_debounces_repeats_and_reports_recovery():
    sent = []
    state = {}
    evaluate(state, False, sent.append, 0)
    assert not sent
    evaluate(state, False, sent.append, 30)
    assert len(sent) == 1
    evaluate(state, False, sent.append, 60)
    assert len(sent) == 1
    evaluate(state, False, sent.append, 3631)
    assert len(sent) == 2
    evaluate(state, True, sent.append, 3660)
    assert len(sent) == 3 and "przywrócone" in sent[-1]
    evaluate(state, True, sent.append, 3690)
    assert len(sent) == 3


def test_backup_marker_fresh_stale_failed_and_offsite(tmp_path):
    path = tmp_path / "marker.json"
    cfg = SimpleNamespace(backup_marker=str(path), backup_max_age_h=36)
    assert backup_status(cfg)["status"] == "not_configured"
    path.write_text(
        json.dumps({"status": "ok", "completed_at": utc_now().isoformat(), "offsite": True})
    )
    assert backup_status(cfg)["status"] == "ok" and backup_status(cfg)["offsite"]
    path.write_text(
        json.dumps(
            {
                "status": "ok",
                "completed_at": (utc_now() - timedelta(hours=40)).isoformat(),
                "offsite": True,
            }
        )
    )
    assert backup_status(cfg)["status"] == "stale"
    path.write_text('{"status":"failed"}')
    assert backup_status(cfg)["status"] == "failed"
