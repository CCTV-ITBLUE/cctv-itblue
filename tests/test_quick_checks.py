"""Quick checks between full tests: noticing a lost or returned camera within seconds."""

import threading
import time
import uuid
from datetime import timedelta
from types import SimpleNamespace

import pytest

from agent import quick
from app.kernel.models import utc_now
from app.kernel.schemas import LocationInput
from tests.test_agent import make_probe

API = "/api/v1"
REAL_LINK_UP = quick.own_link_up


def task(**extra):
    return {
        "id": "11111111-aaaa",
        "ip_address": "192.0.2.10",
        "rtsp_port": 554,
        "camera_profile": "rtsp",
        "credential_version": 1,
        "auth_suspended": False,
        "maintenance": [],
        **extra,
    }


@pytest.fixture
def site(tmp_path, monkeypatch):
    probe = make_probe(tmp_path)
    probe.clock_ok, probe.last_tasks = True, time.monotonic()
    probe.tasks = [task()]
    network = SimpleNamespace(ping=True, port=True, outcome="online", tests=0, link=True)

    def diagnose(_task, **_):
        network.tests += 1
        return {"outcome": network.outcome}

    monkeypatch.setattr("agent.main.diagnose", diagnose)
    monkeypatch.setattr(quick, "ping", lambda _ip: (network.ping, 1.0))
    monkeypatch.setattr(quick, "tcp", lambda _ip, _port: network.port)
    monkeypatch.setattr(quick, "CONFIRM_S", 0)
    monkeypatch.setattr(quick, "SETTLE_S", 0)
    monkeypatch.setattr(quick, "own_link_up", lambda: network.link)

    def known(outcome):
        probe.last_results[probe.tasks[0]["id"]] = {"outcome": outcome}

    def look(cooled=True):
        if cooled:
            probe.quick.tested_at.clear()
        before = network.tests
        probe.quick.check(probe.tasks[0])
        return network.tests - before

    yield SimpleNamespace(probe=probe, network=network, known=known, look=look)
    probe.client.close()
    probe.state.close()


def test_working_camera_costs_no_full_test_and_no_result(site):
    site.known("online")
    assert site.look() == 0 and site.probe.state.count() == 0


def test_lost_camera_is_reported_at_once_and_only_once(site):
    site.known("online")
    site.network.ping = site.network.port = False
    site.network.outcome = "offline"
    assert site.look() == 1
    (result,) = site.probe.state.pending()
    assert result["outcome"] == "offline" and result["policy_id"] is None
    assert site.look() == 0 and site.probe.state.count() == 1


def test_one_lost_packet_is_not_an_outage(site, monkeypatch):
    site.known("online")
    answers = iter([False, True])
    monkeypatch.setattr(quick, "reachable", lambda _task: next(answers))
    assert site.look() == 0


def test_camera_without_ping_is_judged_by_its_port(site):
    site.known("online")
    site.network.ping = False
    assert site.look() == 0


def test_returned_camera_is_followed_until_it_gives_a_picture(site):
    site.known("offline")
    site.network.port = False
    assert site.look() == 0  # answers to ping, but video is not ready yet
    site.network.port, site.network.outcome = True, "stream_error"
    assert site.look() == 1
    assert site.look(cooled=False) == 0  # not more often than every 30 s
    site.network.outcome = "online"
    assert site.look() == 1 and site.look() == 0


def test_returned_camera_gets_time_to_start(site, monkeypatch):
    monkeypatch.setattr(quick, "SETTLE_S", 10)
    site.known("offline")
    assert site.look() == 0
    site.probe.quick.ready_since["11111111-aaaa"] -= 11
    assert site.look() == 1


def test_passing_fault_is_cleared_without_waiting_for_the_schedule(site, monkeypatch):
    site.known("online")
    answers = iter([False, False, True])
    monkeypatch.setattr(quick, "reachable", lambda _task: next(answers))
    site.network.outcome = "stream_error"  # the network returned during the full test
    assert site.look() == 1
    site.network.outcome = "online"
    assert site.look() == 1
    assert site.probe.last_results["11111111-aaaa"]["outcome"] == "online"


def test_probe_without_its_own_network_blames_no_camera(site):
    site.known("online")
    site.network.ping = site.network.port = site.network.link = False
    assert site.look() == 0


def test_own_link_state(tmp_path):
    assert REAL_LINK_UP(tmp_path)  # unknown system: assume it works
    for name in ("eth0", "wlan0"):
        (tmp_path / name / "device").mkdir(parents=True)
        (tmp_path / name / "operstate").write_text("down\n")
    assert not REAL_LINK_UP(tmp_path)
    (tmp_path / "wlan0" / "operstate").write_text("up\n")
    assert REAL_LINK_UP(tmp_path)


def test_many_lost_cameras_neither_stop_the_watching_nor_delay_the_shutdown(site, monkeypatch):
    lost = [task(id=f"lost-{n:04}") for n in range(60)]
    healthy = [task(id=f"fine-{n:04}") for n in range(5)]
    site.probe.tasks = lost + healthy
    for item in site.probe.tasks:
        site.probe.last_results[item["id"]] = {"outcome": "online"}
    looked, busy, most = [], [], []

    def reachable(item):
        looked.append(item["id"])
        return item["id"].startswith("fine")

    def slow(_task, **_):
        busy.append(1)
        most.append(len(busy))
        time.sleep(0.4)
        busy.pop()
        return {"outcome": "offline"}

    monkeypatch.setattr(quick, "reachable", reachable)
    monkeypatch.setattr("agent.main.diagnose", slow)
    site.probe.quick_interval_s = 1
    thread = threading.Thread(target=site.probe.quick.loop)
    thread.start()
    time.sleep(2.5)
    assert looked.count("fine-0000") >= 2  # still watched while the tests wait in line
    assert max(most) == quick.FULL_TESTS
    started = time.monotonic()
    site.probe.stop.set()
    thread.join(5)
    assert time.monotonic() - started < 1 and not thread.is_alive()
    for result in site.probe.state.pending():
        assert result["outcome"] == "offline"


def test_waiting_test_checks_the_rules_again(site):
    site.known("online")
    site.probe.invalid_token = True
    site.probe.quick.full_test(site.probe.tasks[0])
    assert site.network.tests == 0


def test_failed_round_does_not_end_the_quick_checks(site, monkeypatch):
    rounds = []

    def broken(_submit):
        rounds.append(1)
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(site.probe.quick, "round", broken)
    site.probe.quick_interval_s = 1
    thread = threading.Thread(target=site.probe.quick.loop)
    thread.start()
    time.sleep(1.5)
    site.probe.stop.set()
    thread.join(5)
    assert len(rounds) == 2


def test_follow_ups_are_limited(site):
    site.known("offline")
    site.network.outcome = "stream_error"
    assert sum(site.look() for _ in range(20)) == 1 + quick.FOLLOW_UPS


def test_changing_faults_do_not_renew_the_limit(site):
    site.known("offline")
    tests = 0
    for n in range(30):
        site.network.outcome = ("stream_error", "unknown")[n % 2]
        tests += site.look()
    assert tests == 1 + quick.FOLLOW_UPS


def test_wrong_password_is_never_repeated_by_quick_checks(site):
    site.known("offline")
    site.network.outcome = "auth_error"
    assert [site.look() for _ in range(3)] == [1, 0, 0]


@pytest.mark.parametrize(
    "change", ["untested", "maintenance", "frozen", "clock", "stale_tasks", "revoked"]
)
def test_quick_checks_respect_the_rules_of_full_tests(site, change):
    site.known("online")
    site.network.ping = site.network.port = False
    if change == "untested":
        site.probe.last_results.clear()
    if change == "maintenance":
        now = utc_now()
        window = {
            "starts_at": (now - timedelta(hours=1)).isoformat(),
            "ends_at": (now + timedelta(hours=1)).isoformat(),
        }
        site.probe.tasks = [task(maintenance=[window])]
    if change == "frozen":
        site.probe.tasks = [task(auth_suspended=True)]
    if change == "clock":
        site.probe.clock_ok = False
    if change == "stale_tasks":
        site.probe.last_tasks -= 90_000
    if change == "revoked":
        site.probe.invalid_token = True
    assert site.look() == 0 and site.probe.state.count() == 0


def test_cameras_are_checked_side_by_side_and_never_twice_at_once(site, monkeypatch):
    site.probe.tasks = [task(id=f"{n:08}-x") for n in range(20)]
    for item in site.probe.tasks:
        site.probe.last_results[item["id"]] = {"outcome": "online"}
    release, calls = threading.Event(), []

    def slow(item):
        calls.append(item["id"])
        release.wait(5)
        return True

    monkeypatch.setattr(quick, "reachable", slow)
    site.probe.quick_interval_s = 5
    thread = threading.Thread(target=site.probe.quick.loop)
    thread.start()
    time.sleep(0.5)
    site.probe.quick.round(lambda *_: pytest.fail("already running"))
    assert len(calls) == 20
    site.probe.stop.set()
    release.set()
    thread.join(5)
    assert not thread.is_alive() and not site.probe.quick.running


def test_interval_from_the_central_is_bounded(site):
    for value, expected in ((10, 10), (0, 0), (1, 0), (9999, 0), ("x", 0), (None, 0)):
        site.probe.note_quick_interval({"quick_interval_s": value})
        assert site.probe.quick_interval_s == expected
    site.probe.quick_interval_s = 10
    site.probe.note_quick_interval({})  # an older central
    assert site.probe.quick_interval_s == 0


# ---------------------------------------------------------------- central
def location(fleet, **extra):
    body = {
        "organization_id": fleet.organization,
        "name": "Magazyn",
        "timezone_name": "Europe/Warsaw",
        "scan_interval_s": 300,
    }
    return fleet.client.put(f"{API}/locations/{fleet.location}", json=body | extra).status_code


def quick_interval(fleet):
    return fleet.client.get(f"{API}/probes/tasks", headers=fleet.headers).json()["quick_interval_s"]


def test_time_zone_is_stored_without_spaces():
    body = {"organization_id": uuid.uuid4(), "name": "X", "timezone_name": "Europe/Warsaw "}
    assert LocationInput(**body).timezone_name == "Europe/Warsaw"


def test_operator_sets_the_interval_and_an_old_tab_keeps_it(fleet):
    assert quick_interval(fleet) == 10
    assert location(fleet, quick_interval_s=20) == 200
    assert location(fleet) == 200 and quick_interval(fleet) == 20
    assert location(fleet, quick_interval_s=0) == 200 and quick_interval(fleet) == 0
    assert location(fleet, quick_interval_s=3) == 422
    assert location(fleet, quick_interval_s=301) == 422
