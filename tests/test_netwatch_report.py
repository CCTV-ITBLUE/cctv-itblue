"""The probe's network watchdog reaches the central: only after the central says it reads it,
only known words and times, and shown in the panel's checklist and in Telegram's /sondy."""

import json
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from agent import main as agent_main
from agent.screen import netwatch_brief
from app.kernel.models import Probe, utc_now
from app.kernel.watchdog import watchdog_state
from tests.test_usage import beat, probe  # noqa: F401

API = "/api/v1"
NOW = datetime(2026, 12, 19, 20, 0, tzinfo=UTC)


def report(**changes):
    return {
        "phase": "ok",
        "lost_since": None,
        "last_action": {"step": "reconnect", "at": "2026-12-19T18:00:00+00:00"},
        "actions": [{"step": "reconnect", "at": "2026-12-19T18:00:00+00:00"}],
        "written_at": "2026-12-19T19:59:50+00:00",
    } | changes


def test_brief_keeps_only_known_words_and_times():
    odd = report(
        phase="<b>evil</b>",
        last_action={"step": "rm -rf", "at": "2026"},
        actions=[{"step": "reboot", "at": "nonsense"}, {"step": "reboot", "at": NOW.isoformat()}],
        token="secret",
    )
    brief = netwatch_brief(odd)
    assert brief["phase"] is None and brief["last_action"] is None
    assert brief["actions"] == [{"step": "reboot", "at": NOW.isoformat(timespec="seconds")}]
    assert "token" not in brief
    assert netwatch_brief(None) is None
    assert netwatch_brief({}) == {
        "phase": None,
        "written_at": None,
        "lost_since": None,
        "last_action": None,
        "actions": [],
    }


def test_probe_sends_it_only_to_a_central_that_reads_it(probe, monkeypatch):  # noqa: F811
    monkeypatch.setattr(agent_main, "netwatch_report", lambda: report())
    probe.heartbeat_once()
    probe.heartbeat_once()
    assert "netwatch" not in probe.bodies[0] and "netwatch" not in probe.bodies[1]
    probe.answer["accepts_netwatch"] = True
    probe.heartbeat_once()
    probe.heartbeat_once()
    assert probe.bodies[-1]["netwatch"]["phase"] == "ok"
    monkeypatch.setattr(agent_main, "netwatch_report", lambda: None)  # not installed
    probe.heartbeat_once()
    assert "netwatch" not in probe.bodies[-1]


def test_broken_report_never_costs_a_heartbeat(probe, monkeypatch):  # noqa: F811
    def broken():
        raise RuntimeError("disk")

    monkeypatch.setattr(agent_main, "netwatch_report", broken)
    probe.answer["accepts_netwatch"] = True
    probe.heartbeat_once()
    probe.heartbeat_once()
    assert "netwatch" not in probe.bodies[-1]


def test_central_stores_and_describes_it(fleet):
    answer = beat(fleet, [], netwatch=netwatch_brief(report(written_at=utc_now().isoformat())))
    assert answer.status_code == 200 and answer.json()["accepts_netwatch"] is True
    with fleet.sessions() as db:
        health = db.scalar(select(Probe)).system_health
    level, text = watchdog_state(health, utc_now())
    assert level == "ok" and text.startswith("czuwa; ostatnio ponowne połączenie")
    # Without the field (an older probe) nothing is shown, and nothing stale is kept.
    beat(fleet, [])
    with fleet.sessions() as db:
        assert watchdog_state(db.scalar(select(Probe)).system_health, utc_now()) is None


def test_silent_watchdog_is_reported_as_not_working(fleet):
    old = (utc_now() - timedelta(minutes=10)).isoformat()
    beat(fleet, [], netwatch=netwatch_brief(report(written_at=old)))
    with fleet.sessions() as db:
        level, text = watchdog_state(db.scalar(select(Probe)).system_health, utc_now())
    assert level == "warn" and text.startswith("nie działa")


def test_central_refuses_unknown_words(fleet):
    bad = netwatch_brief(report()) | {"last_action": {"step": "format", "at": NOW.isoformat()}}
    assert beat(fleet, [], netwatch=bad).status_code == 422
    assert beat(fleet, [], netwatch=bad | {"last_action": None, "extra": 1}).status_code == 422
    assert json.dumps(netwatch_brief(report()))  # what a real probe sends always fits


def test_a_refusing_central_gets_the_next_heartbeat_without_it(probe, monkeypatch):  # noqa: F811
    import httpx
    import pytest

    monkeypatch.setattr(agent_main, "netwatch_report", lambda: report())
    probe.answer["accepts_netwatch"] = True
    probe.heartbeat_once()
    probe.heartbeat_once()
    assert "netwatch" in probe.bodies[-1]
    probe.code = 422  # the central was rolled back to a version without the field
    with pytest.raises(httpx.HTTPStatusError):
        probe.heartbeat_once()
    probe.code = 200
    probe.answer.pop("accepts_netwatch")
    probe.heartbeat_once()
    assert "netwatch" not in probe.bodies[-1] and "usage" not in probe.bodies[-1]


def test_odd_times_never_break_anything():
    brief = netwatch_brief(
        report(
            written_at="0001-01-01T00:00:00+05:00",
            phase=["x"],
            last_action={"step": ["reboot"], "at": NOW.isoformat()},
        )
    )
    assert brief["written_at"] is None and brief["phase"] is None and brief["last_action"] is None
    naive = {"netwatch": {"phase": "ok", "written_at": "2026-12-19T10:00:00", "received_at": "x"}}
    assert watchdog_state(naive, utc_now())[0] == "warn"


def test_probe_clock_difference_is_taken_into_account():
    now = utc_now()
    health = {
        "netwatch": {
            "phase": "ok",
            "written_at": (now - timedelta(minutes=5)).isoformat(),  # probe clock 5 min behind
            "received_at": now.isoformat(),
        },
        "link": {"skew_ms": 300_000},
    }
    assert watchdog_state(health, now)[0] == "ok"
