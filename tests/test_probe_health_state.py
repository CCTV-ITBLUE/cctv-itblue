"""A probe that is online but unwell makes its locations "Uwaga" in the panel: the same rule
as the central's alarm "Problem działania sondy", also for a Użytkownik (words only)."""

import uuid
from pathlib import Path

from sqlalchemy import select

from app.kernel.models import Probe
from app.kernel.probe_health import health_issues
from app.kernel.runtime import run_cycle
from app.modules.alarms.models import Incident
from tests.test_roles import ready_user
from tests.test_usage import beat

ALL = {
    "clock_ok": False,
    "disk_free_mb": 10,
    "queue_pending": 5000,
    "queue_rejected": 2,
    "queue_full": True,
    "cycle_overdue": True,
    "cpu_temp_c": 85,
}


def issues_of(client, path, probe):
    (row,) = [x for x in client.get("/api/v1" + path).json() if x["id"] == probe]
    return row["health_issues"]


def test_rule_words_in_fixed_order():
    assert health_issues(ALL) == [
        "clock_skew",
        "disk_low",
        "queue_backlog",
        "queue_quarantine",
        "queue_full",
        "cycle_overdue",
        "cpu_hot",
    ]
    assert health_issues({"clock_ok": True, "queue_pending": 45, "cpu_temp_c": 60}) == []
    assert health_issues(None) == []


def test_panel_and_alarm_say_the_same(fleet):
    assert beat(fleet, [], health={"cycle_overdue": True, "queue_pending": 45}).status_code == 200
    assert issues_of(fleet.client, "/probes", fleet.probe) == ["cycle_overdue"]
    run_cycle(
        fleet.sessions, fleet.app.state.modules, fleet.settings, module_id="alarms", force=True
    )
    with fleet.sessions() as db:
        alarm = db.scalar(select(Incident).where(Incident.cause == "probe_health"))
        assert alarm is not None and alarm.closed_at is None
    beat(fleet, [], health={"clock_ok": True})
    assert issues_of(fleet.client, "/probes", fleet.probe) == []


def test_user_gets_the_words_but_no_details(fleet):
    beat(fleet, [], health={"queue_full": True, "cpu_temp_c": 50})
    client, _ = ready_user(fleet, [fleet.location])
    (row,) = client.get("/api/v1/probes/brief").json()
    assert row["health_issues"] == ["queue_full"] and "system_health" not in row


def test_offline_probe_has_no_health_words(fleet):
    beat(fleet, [], health={"queue_full": True})
    with fleet.sessions() as db:
        db.get(Probe, uuid.UUID(fleet.probe)).status = "offline"
        db.commit()
    assert issues_of(fleet.client, "/probes", fleet.probe) == []


def test_panel_has_a_sentence_for_every_word():
    script = "".join(
        f.read_text(encoding="utf-8") for f in Path("app/modules/workspace/static").glob("*.js")
    )
    for word in health_issues(ALL):
        assert f"{word}:'" in script, word


def test_changed_limits_reach_the_panel_and_wrong_ones_never_break_it(fleet):
    beat(fleet, [], health={"disk_free_mb": 2000})
    assert issues_of(fleet.client, "/probes", fleet.probe) == []
    fleet.settings.module_overrides["alarms"] = {"min_disk_mb": 4000}
    assert issues_of(fleet.client, "/probes", fleet.probe) == ["disk_low"]
    fleet.settings.module_overrides["alarms"] = {"min_disk_mb": 5}  # below the allowed minimum
    assert issues_of(fleet.client, "/probes", fleet.probe) == []  # defaults, not an error
    client, _ = ready_user(fleet, [fleet.location])
    assert client.get("/api/v1/probes/brief").status_code == 200
