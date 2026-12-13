"""The probe's screen in the panel: sent only while an operator is looking."""

import json
import uuid

from agent import main as agent_main
from agent import probe_v2
from agent.screen import picture
from app.kernel import probe_screen
from app.kernel.models import Probe, utc_now
from tests.test_probe_wait import (  # noqa: F401  (fixtures)
    OPERATOR,
    WORK,
    agent_for,
    credentials,
    database_url,
    finish,
    ring_body,
    site,
    station,
)

LINES = [[["POŁĄCZONA Z CENTRALĄ", "ok"]], [], [["192.0.2.10", "plain"]]]


def supports(site, *capabilities):  # noqa: F811
    with site.sessions() as db:
        health = {"link": {"capabilities": list(capabilities)}}
        db.get(Probe, site.probe_id).system_health = health
        db.commit()


def look(site):  # noqa: F811
    return site.client.get(f"{OPERATOR}/probes/{site.probe_id}/screen")


def send(site, lines=LINES):  # noqa: F811
    headers = credentials(site.identity)
    return site.client.post(f"{WORK}/screen", headers=headers, json={"lines": lines})


def test_screen_is_kept_only_while_somebody_looks(site, monkeypatch):  # noqa: F811
    supports(site, "wait", "screen")
    assert send(site).json() == {"watched": False}
    assert look(site).json() == {"supported": True, "received_at": None, "lines": []}
    assert send(site).json() == {"watched": True}
    seen = look(site).json()
    assert seen["lines"] == LINES and seen["received_at"]
    monkeypatch.setattr(probe_screen.time, "monotonic", lambda: 1e12)
    assert send(site, [[["nowy", "ok"]]]).json() == {"watched": False}
    assert look(site).json()["lines"] == LINES  # The last picture stays, with its time.


def test_probe_is_asked_once_and_again_only_without_a_picture(site, monkeypatch):  # noqa: F811
    supports(site, "screen")
    cursor = ring_body(site).json()["cursor"]
    clock = [1000.0]
    monkeypatch.setattr(probe_screen.time, "monotonic", lambda: clock[0])
    asked, ask = [], site.waits.ask_screen
    monkeypatch.setattr(site.waits, "ask_screen", asked.append)
    for _ in range(3):
        look(site)
    assert asked == [site.probe_id]
    clock[0] += probe_screen.ASK_S
    look(site)
    assert len(asked) == 2  # No picture came: the first request may have been lost.
    send(site)
    clock[0] += probe_screen.ASK_S - 1
    look(site)
    assert len(asked) == 2
    ask(site.probe_id)
    answer = ring_body(site, cursor).json()
    assert answer["screen"] and not answer["preview"] and not answer["control"]
    assert site.waits.answer(site.probe_id, cursor)["screen"] is False


def test_older_probe_is_not_asked(site):  # noqa: F811
    supports(site, "wait")
    assert look(site).json() == {"supported": False, "received_at": None, "lines": []}
    assert not site.waits.screens


def test_screen_needs_an_operator_and_a_valid_probe(site):  # noqa: F811
    supports(site, "screen")
    assert site.client.get(f"{OPERATOR}/probes/{uuid.uuid4()}/screen").status_code == 404
    assert site.client.post(f"{WORK}/screen", json={"lines": LINES}).status_code == 401
    look(site)
    for wrong in (
        [],
        [[["x", "blink"]]],
        [[["x" * 201, "ok"]]],
        [[["x", "ok"]]] * 61,
        [[["x", "ok"]] * 17],
    ):
        assert send(site, wrong).status_code == 422
    with site.sessions() as db:
        db.get(Probe, site.probe_id).token_revoked = True
        db.commit()
    assert send(site).status_code == 403
    site.client.cookies.clear()
    assert look(site).status_code == 401


def test_agent_sends_its_screen_until_nobody_looks(site, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(probe_v2, "SCREEN_EVERY_S", 0.01)
    site.cfg["status_dir"] = str(tmp_path / "stan")
    probe = agent_for(site)
    assert "screen" not in probe.link_report()["capabilities"]
    (tmp_path / "stan").mkdir()
    snapshot = {"schema": 1, "phase": "working", "agent_version": "1.1.0", "cameras": []}
    (tmp_path / "stan" / "status.json").write_text(json.dumps(snapshot), encoding="utf-8")
    probe.register()
    probe.heartbeat_once()
    assert "screen" in probe.link_report()["capabilities"]
    probe.stream_client = lambda: probe.make_client(site.cfg)
    look(site)
    put, taken = site.client.app.state.probe_screens.put, []

    def counted(probe_id, lines):
        taken.append(lines)
        return put(probe_id, lines) and len(taken) < 3

    monkeypatch.setattr(site.client.app.state.probe_screens, "put", counted)
    waiting = probe.make_client(site.cfg)
    probe.wait_once(waiting, None)
    probe.screen_thread.join(timeout=10)
    assert not probe.screen_thread.is_alive() and len(taken) == 3
    text = "\n".join("".join(t for t, _ in line) for line in look(site).json()["lines"])
    assert "Agent" in text and "działa, wersja 1.1.0" in text
    waiting.close()
    finish(probe)


def test_picture_fits_what_the_central_accepts():
    snap = {
        "agent": "running",
        "phase": "working",
        "events": [{"at": utc_now().isoformat(), "level": "INFO", "text": "zł\x1b[2J" * 80}] * 50,
    }
    lines = picture(snap, {"hostname": "sonda"}, utc_now())
    probe_screen.ScreenPicture(lines=lines)
    assert all(sum(len(t) for t, _ in line) <= 160 for line in lines)
    assert "\x1b" not in json.dumps(lines, ensure_ascii=False)


def test_address_is_taken_from_the_local_network_not_the_tunnel(monkeypatch):
    def local(_family, target):
        return {"10.66.0.1": "10.66.0.2", "192.0.2.1": "192.0.2.157"}[target[0]]

    monkeypatch.setattr(agent_main, "local_address", local)
    monkeypatch.setattr(agent_main, "default_route", lambda: ("wlan0", "192.0.2.1"))
    assert agent_main.lan_address("https://10.66.0.1") == "192.0.2.157"
    monkeypatch.setattr(agent_main, "default_route", lambda: None)
    assert agent_main.lan_address("https://10.66.0.1") == "10.66.0.2"
