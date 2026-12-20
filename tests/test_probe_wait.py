"""The doorbell: the central tells a waiting probe that there is something to fetch."""

import asyncio
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from agent import main as agent_main
from agent import probe_v2
from agent.queue import State
from app.kernel import probe_v2_api, probe_wait
from app.kernel.models import Probe, ProbeStatus
from app.kernel.services import check_stale_probes
from tests.conftest import post
from tests.test_agent import make_probe
from tests.test_probe_v2 import (
    OPERATOR,
    WORK,
    credentials,
    gateway_client,
    pair,
    station,  # noqa: F401  (fixture)
)


@pytest.fixture
def database_url(tmp_path):
    """A file, because threads here need separate connections and transactions."""
    return "sqlite:///" + str(tmp_path / "central.sqlite3")


@pytest.fixture
def site(station, tmp_path, monkeypatch):  # noqa: F811
    """An active probe with one camera, talking to the real API."""
    _, identity, probe_id = pair(station, tmp_path)
    client = station.client
    company = post(client, "/organizations", {"name": "Próba"})["id"]
    station.location = post(client, "/locations", {"name": "Dom", "organization_id": company})["id"]
    station.device = post(
        client,
        "/devices",
        {
            "name": "Brama",
            "location_id": station.location,
            "ip_address": "192.0.2.10",
            "username": "viewer",
            "password": "camera-test-password",
        },
    )["id"]
    station.control = f"{OPERATOR}/probes/{probe_id}"
    body = {"location_id": station.location}
    assert client.put(station.control + "/assignment", json=body).status_code == 200
    station.identity, station.probe_id = identity, uuid.UUID(probe_id)
    station.waits = client.app.state.probe_waits

    def make_client(self, cfg):
        headers = {"X-Probe-Instance": self.instance, "X-Probe-ONVIF": "1"}
        pem = self.enrollment.certificate_path
        return gateway_client(
            station, WORK, headers, refresh_certificate=lambda: pem.read_text(encoding="ascii")
        )

    monkeypatch.setattr(probe_v2.CertificateProbe, "make_client", make_client)
    monkeypatch.setattr(probe_v2, "device_macs", lambda: ["aa:bb:cc:dd:ee:ff"])
    station.cfg = {"state_dir": str(tmp_path), "server_url": "https://gateway.test"}
    return station


def activate(site):
    """A probe must have reported before its monitoring can be started."""
    probe = agent_for(site)
    probe.register()
    probe.heartbeat_once()
    finish(probe)
    answer = site.client.post(site.control + "/activate")
    assert answer.status_code == 200, answer.text


def ring_body(site, cursor=None):
    return site.client.post(
        WORK + "/wait", headers=credentials(site.identity), json={"cursor": cursor}
    )


def waited(site, cursor, action, monkeypatch, hold=10):
    """Start a held request, perform the action, return the answer and the time it took."""
    monkeypatch.setattr(probe_wait, "HOLD_S", hold)
    found = {}
    thread = threading.Thread(target=lambda: found.update(answer=ring_body(site, cursor)))
    thread.start()
    deadline = time.monotonic() + 5
    while site.probe_id not in site.waits.waiting:
        assert time.monotonic() < deadline
        time.sleep(0.01)
    started = time.monotonic()
    action()
    thread.join(hold + 5)
    return found["answer"], time.monotonic() - started


def test_first_call_returns_at_once_and_quiet_call_is_held(site, monkeypatch):
    first = ring_body(site).json()
    assert first["preview"] and first["control"]
    monkeypatch.setattr(probe_wait, "HOLD_S", 0.3)
    started = time.monotonic()
    quiet = ring_body(site, first["cursor"]).json()
    assert time.monotonic() - started >= 0.3
    assert quiet == {
        "cursor": first["cursor"],
        "preview": False,
        "control": False,
        "screen": False,
        "load": False,
    }
    assert site.waits.waiting == {}
    foreign = "0" * 16 + ":1:1"  # cursor of a central that has restarted since
    assert ring_body(site, foreign).json()["control"]


def test_changes_ring_the_probe_immediately(site, monkeypatch):
    client = site.client
    activate(site)
    cursor = ring_body(site).json()["cursor"]
    actions = {
        "command": lambda: client.post(site.control + "/commands", json={"command": "run_tests"}),
        "maintenance": lambda: client.post(
            f"{OPERATOR}/devices/{site.device}/maintenance",
            json={
                "starts_at": datetime.now(UTC).isoformat(),
                "ends_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
                "reason": "Test",
            },
        ),
        "drain": lambda: client.post(site.control + "/drain"),
    }
    for name, action in actions.items():
        result = {}
        answer, took = waited(
            site, cursor, lambda run=action, out=result: out.update(r=run()), monkeypatch
        )
        assert result["r"].status_code < 300, (name, result["r"].text)
        assert answer.json()["control"], name
        # Only a change of the assignment also concerns previews.
        assert answer.json()["preview"] is (name == "drain"), name
        assert took < 2, name
        cursor = answer.json()["cursor"]


def test_answer_never_carries_commands_or_secrets(site, monkeypatch):
    activate(site)
    cursor = ring_body(site).json()["cursor"]
    answer, _ = waited(
        site,
        cursor,
        lambda: site.client.post(site.control + "/commands", json={"command": "run_tests"}),
        monkeypatch,
    )
    assert set(answer.json()) == {"cursor", "preview", "control", "screen", "load"}


def test_revocation_ends_the_wait_and_access(site, monkeypatch):
    cursor = ring_body(site).json()["cursor"]
    _, took = waited(site, cursor, lambda: site.client.post(site.control + "/revoke"), monkeypatch)
    assert took < 2
    assert ring_body(site, cursor).status_code == 403


def test_wrong_instance_is_a_conflict_and_bad_cursors_are_refused(site):
    for cursor in ("x", "a" * 16, "a" * 16 + ":-1:0", "a" * 16 + ":1:" + "9" * 16):
        assert ring_body(site, cursor).status_code == 422
    headers = credentials(site.identity) | {"X-Probe-Instance": str(uuid.uuid4())}
    assert site.client.post(WORK + "/wait", headers=headers, json={}).status_code == 409
    assert site.client.post(WORK + "/wait", json={}).status_code == 401


def test_browser_headers_stay_on_the_panel_and_leave_the_probe_path(site):
    answer = ring_body(site)
    assert answer.headers["cache-control"] == "no-store"
    assert "content-security-policy" not in answer.headers
    for path in ("/", f"{OPERATOR}/probes"):
        headers = site.client.get(path).headers
        assert "content-security-policy" in headers and headers["x-frame-options"] == "DENY"


def test_waiting_holds_no_database_transaction(site):
    with site.sessions() as db:
        probe = db.get(Probe, site.probe_id)
        assert db.in_transaction()
        assert probe_v2_api.waiting_probe(probe, db) == site.probe_id
        assert not db.in_transaction()


def test_new_wait_replaces_the_old_one_and_rollback_does_not_ring(site):
    waits, probe_id = probe_wait.ProbeWaits(), uuid.uuid4()

    async def scenario():
        cursor = waits.cursor(probe_id)
        old = asyncio.create_task(waits.wait(probe_id, cursor, hold=5))
        await asyncio.sleep(0.05)
        new = asyncio.create_task(waits.wait(probe_id, cursor, hold=0.2))
        assert not (await asyncio.wait_for(old, 1))["control"]
        assert len(waits.waiting) == 1
        await new
        assert waits.waiting == {}

    asyncio.run(scenario())
    before = site.waits.cursor(site.probe_id)
    with site.sessions() as db:
        db.get(Probe, site.probe_id).token_revoked = True
        db.flush()
        db.rollback()
        db.commit()
    assert site.waits.cursor(site.probe_id) == before


def test_running_agent_tests_a_camera_within_a_second_of_the_command(site, monkeypatch):
    activate(site)
    tested, previews = [], []

    def diagnose(task, **kwargs):
        preview = kwargs.get("snapshot")
        (previews if preview else tested).append(time.monotonic())
        result = {"outcome": "online", "auth_ok": True, "frame_ok": True}
        return result | ({"image": b"\xff\xd8\xff\xd9"} if preview else {})

    monkeypatch.setattr(agent_main, "diagnose", diagnose)
    agent = probe_v2.CertificateProbe(site.cfg, site.identity)
    runner = threading.Thread(target=agent.run)
    runner.start()
    try:
        deadline = time.monotonic() + 20
        while not (tested and agent.waits and site.probe_id in site.waits.waiting):
            assert time.monotonic() < deadline
            time.sleep(0.02)
        time.sleep(1)  # everything idle; only the doorbell can explain a fast reaction
        count, clicked = len(tested), time.monotonic()
        answer = site.client.post(site.control + "/commands", json={"command": "run_tests"})
        assert answer.status_code == 201, answer.text
        while len(tested) == count:
            assert time.monotonic() - clicked < 1.5
            time.sleep(0.01)
        while site.client.get(site.control + "/commands").json()[0]["status"] != "completed":
            assert time.monotonic() - clicked < 3
            time.sleep(0.05)
        clicked = time.monotonic()
        assert site.client.post(f"{OPERATOR}/devices/{site.device}/snapshot").status_code == 202
        while not previews:
            assert time.monotonic() - clicked < 1.5
            time.sleep(0.01)
        clicked = time.monotonic()
        site.client.post(site.control + "/revoke")
        runner.join(5)
        # Seen once on a busy server and never again: say what was holding it.
        assert not runner.is_alive(), [x.name for x in threading.enumerate()]
        assert agent.invalid_token
        assert time.monotonic() - clicked < 5
    finally:
        agent.stop.set()
        runner.join(10)


def agent_for(site):
    probe = probe_v2.CertificateProbe(site.cfg, site.identity)
    probe.clock_ok = True
    return probe


def finish(probe):
    probe.client.close()
    probe.state.close()


@pytest.mark.parametrize(("status", "asks"), [(403, True), (409, True), (404, False), (502, False)])
def test_refused_wait_never_stops_the_probe_by_itself(site, monkeypatch, status, asks):
    probe = agent_for(site)
    delays = []

    def refuse(*_):
        response = httpx.Response(status, request=httpx.Request("POST", "https://test/wait"))
        raise httpx.HTTPStatusError("refused", request=response.request, response=response)

    def pause(_ready, seconds):
        delays.append(seconds)
        probe.finished = True

    monkeypatch.setattr(probe, "wait_once", refuse)
    monkeypatch.setattr(probe, "pause", pause)
    probe.wait_loop()
    assert not probe.invalid_token and not probe.stop.is_set() and not probe.waits
    assert probe.heartbeat_ready.is_set() is asks
    assert delays[0] == 300 if status == 404 else 0 < delays[0] <= 30
    finish(probe)


def test_renewed_certificate_gets_a_new_waiting_connection(site, monkeypatch):
    probe = agent_for(site)
    made, seen = [], []
    real = probe.make_client
    monkeypatch.setattr(probe, "make_client", lambda cfg: made.append(real(cfg)) or made[-1])

    def wait_once(waiting, _cursor):
        seen.append(waiting)
        if len(seen) == 2:
            probe.certificate = object()  # renewed by the heartbeat thread
        probe.finished = len(seen) == 3
        return "c"

    monkeypatch.setattr(probe, "wait_once", wait_once)
    monkeypatch.setattr(probe, "pause", lambda *_: None)
    probe.wait_loop()
    assert seen[0] is seen[1] is not seen[2] and made[0].is_closed and made[1].is_closed
    finish(probe)


def test_tasks_are_fetched_only_when_needed(site):
    probe = agent_for(site)
    beat = {"config_version": 3, "assignment_id": "a", "assignment_state": "active"}
    assert probe.refresh_due(beat)  # polling mode: always
    probe.waits = True
    assert probe.refresh_due(beat)
    probe.refresh()
    assert not probe.refresh_due(beat)
    assert probe.refresh_due(beat | {"config_version": 4})
    probe.refresh()
    probe.control_rang = True
    changed = beat | {"config_version": 4}
    assert probe.refresh_due(changed) and probe.refresh_due(changed)  # due until it succeeds
    probe.refresh()
    assert not probe.refresh_due(changed)
    probe.last_tasks -= 151
    assert probe.refresh_due(changed)
    finish(probe)


def test_pause_ends_on_event_and_on_shutdown(tmp_path):
    probe = make_probe(tmp_path)
    ready = threading.Event()
    threading.Timer(0.1, ready.set).start()
    started = time.monotonic()
    probe.pause(ready, 30)
    assert time.monotonic() - started < 1 and not ready.is_set()
    threading.Timer(0.1, probe.stop.set).start()
    started = time.monotonic()
    probe.pause(ready, 30)
    assert time.monotonic() - started < 2
    finish(probe)


def test_backoff_grows_is_random_and_bounded():
    assert all(2.5 <= agent_main.backoff(1) <= 5 for _ in range(50))
    assert all(30 <= agent_main.backoff(99) <= 60 for _ in range(50))
    assert len({agent_main.backoff(3) for _ in range(10)}) > 1


def test_backlog_sends_state_changes_first_in_time_order(tmp_path):
    state = State(tmp_path / "state.sqlite3")
    outcomes = ["online"] * 4 + ["offline"] * 3 + ["online"] * 3
    for number, outcome in enumerate(outcomes):
        for camera in ("a", "b"):
            state.add(
                {
                    "result_id": f"{camera}{number}",
                    "device_id": camera,
                    "outcome": outcome if camera == "a" else "online",
                }
            )
    assert [r["result_id"] for r in state.pending(4)] == ["a0", "b0", "a4", "a7"]
    everything = [r["result_id"] for r in state.pending()]
    assert len(everything) == len(set(everything)) == 20
    state.close()


@pytest.mark.parametrize(
    ("link", "silent_s", "offline"),
    [
        ({"heartbeat_s": 30}, 85, False),
        ({"heartbeat_s": 30}, 95, True),
        ({"heartbeat_s": 300}, 185, True),  # never slower than the configured limit
        ({"protocol": 2}, 95, False),
        ({}, 185, True),
        (None, 95, False),
    ],
)
def test_declared_pace_shortens_offline_detection(site, link, silent_s, offline):
    now = datetime.now(UTC)
    with site.sessions() as db:
        probe = db.get(Probe, site.probe_id)
        probe.status = ProbeStatus.ONLINE
        probe.system_health = {"link": link} if link is not None else None
        probe.last_seen_at = now - timedelta(seconds=silent_s)
        db.commit()
        check_stale_probes(db, 180, now)
        assert (probe.status == ProbeStatus.OFFLINE) is offline


def test_diagnostics_show_the_failed_stage_and_silences_without_secrets(site):
    from app.kernel.models import ProbeOutage, TestLog, TestOutcome

    now = datetime.now(UTC)
    url = site.control + "/diagnostics"
    assert site.client.get(url).json()["cameras"][0]["last"] is None
    with site.sessions() as db:
        for minutes, outcome, port in ((9, "online", True), (1, "offline", False)):
            db.add(
                TestLog(
                    result_id=uuid.uuid4(),
                    cycle_id=uuid.uuid4(),
                    device_id=uuid.UUID(site.device),
                    tested_at=now - timedelta(minutes=minutes),
                    outcome=TestOutcome(outcome),
                    ping_ok=True,
                    tcp_rtsp_ok=port,
                )
            )
        db.add(ProbeOutage(probe_id=site.probe_id, started_at=now - timedelta(hours=1)))
        db.commit()
    response = site.client.get(url)
    camera = response.json()["cameras"][0]
    assert camera["last"]["outcome"] == "offline" and camera["last"]["tcp_rtsp_ok"] is False
    assert "port 554 nie odpowiada" in camera["hint"]
    assert response.json()["outages"][0]["ended_at"] is None
    assert "camera-test-password" not in response.text and "viewer" not in response.text
    assert site.client.get(f"{OPERATOR}/probes/{uuid.uuid4()}/diagnostics").status_code == 404
    site.client.cookies.clear()
    assert site.client.get(url).status_code == 401


def test_activation_rings_previews_so_camera_discovery_works_at_once(site):
    seen = site.waits.answer(site.probe_id, "")["cursor"]
    activate(site)
    assert site.waits.answer(site.probe_id, seen)["preview"] is True


def test_probe_alarm_opens_at_the_probes_own_limit_and_never_in_the_future(site):
    from sqlalchemy import select

    from app.modules.alarms.models import Incident
    from app.modules.alarms.service import check_stale_probes as alarm_check

    now = datetime.now(UTC)
    last = now - timedelta(seconds=95)
    with site.sessions() as db:
        probe = db.get(Probe, site.probe_id)
        probe.status, probe.activated_at = ProbeStatus.ONLINE, now - timedelta(days=1)
        probe.system_health = {"link": {"heartbeat_s": 30}}
        probe.last_seen_at = last
        db.commit()
        alarm_check(db, 180, now)
        db.commit()
        incident = db.scalar(select(Incident).where(Incident.probe_id == site.probe_id))
        assert incident.opened_at == last + timedelta(seconds=90)


def test_queue_from_an_older_agent_is_upgraded_and_stays_fast(tmp_path):
    import sqlite3

    path = tmp_path / "state.sqlite3"
    old = sqlite3.connect(path)
    old.execute("CREATE TABLE results (id TEXT PRIMARY KEY, body TEXT NOT NULL, rejected TEXT)")
    body = '{"result_id":"%d","device_id":"a","outcome":"online"}'
    old.executemany(
        "INSERT INTO results(id,body) VALUES(?,?)", ((str(n), body % n) for n in range(50_000))
    )
    old.commit()
    old.close()
    state = State(path)
    state.add({"result_id": "new", "device_id": "a", "outcome": "offline"})
    started = time.perf_counter()
    first = [r["result_id"] for r in state.pending()]
    assert time.perf_counter() - started < 0.1
    assert first[:3] == ["new", "0", "1"] and len(first) == 200
    state.close()
