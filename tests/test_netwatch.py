"""Network watchdog of the probe: when it acts, and when it must not."""

import json
from datetime import UTC, datetime, timedelta

from agent import netwatch

START = datetime(2026, 12, 18, 17, 0, tzinfo=UTC)


class Site:
    """A probe whose program, router and clock the test controls."""

    def __init__(self, tmp_path, uptime=3600.0):
        self.now = START
        self.contact = START  # last answer from the central
        self.written = START  # last snapshot of the probe program
        self.router = True
        self.central = True  # the central answers whenever the probe can reach it
        self.routed = ("wlan0", "192.168.1.1")
        self.actions = []
        self.up = uptime
        self.updating = False
        self.ticks = 0.0
        self.watch = self.make(tmp_path)

    def make(self, tmp_path):
        return netwatch.Watch(
            state=tmp_path / "state.json",
            report=tmp_path / "report.json",
            status=lambda: {
                "phase": "working",
                "written_at": self.written.isoformat(),
                "central": {"last_ok_at": self.contact and self.contact.isoformat()},
            },
            route=lambda: self.routed,
            router=lambda route: self.router,
            act=lambda step, interface: self.actions.append((step, interface)),
            uptime=lambda: self.up,
            clock=lambda: self.now,
            monotonic=lambda: self.ticks,
            busy=lambda: self.updating,
        )

    def wait(self, seconds, program_runs=True):
        self.now += timedelta(seconds=seconds)
        self.ticks += seconds
        self.up += seconds
        if program_runs:
            self.written = self.now
            if self.router and self.central:
                self.contact = self.now
        return self.watch.once()


def lose_link(site, minutes):
    if not site.watch.state["answered"]:
        site.wait(30)  # the router answered at least once while all worked
    site.router, site.routed = False, None
    return [site.wait(30) for _ in range(minutes * 2)]


def test_working_probe_is_left_alone(tmp_path):
    site = Site(tmp_path)
    assert {site.wait(30) for _ in range(40)} == {"ok"}
    assert site.actions == []


def test_lost_link_reconnects_then_restarts_the_network_then_the_probe(tmp_path):
    site = Site(tmp_path)
    site.wait(30)  # remembers wlan0 while all works
    lose_link(site, 16)
    assert site.actions == [
        ("reconnect", "wlan0"),
        ("restart_network", "wlan0"),
        ("reboot", "wlan0"),
    ]


def test_central_down_but_router_answers_changes_nothing(tmp_path):
    site = Site(tmp_path)
    site.central = False
    phases = [site.wait(30) for _ in range(60)]  # no contact for 30 minutes
    assert phases[-1] == "router_ok" and site.actions == []


def test_link_back_after_reconnect_starts_over(tmp_path):
    site = Site(tmp_path)
    lose_link(site, 6)
    assert [a[0] for a in site.actions] == ["reconnect"]
    site.router, site.routed = True, ("wlan0", "192.168.1.1")
    assert site.wait(30) == "ok"
    lose_link(site, 6)
    assert [a[0] for a in site.actions] == ["reconnect"]  # not twice within 10 minutes
    site.router, site.routed = True, ("wlan0", "192.168.1.1")
    for _ in range(10):
        site.wait(30)
    lose_link(site, 6)
    assert [a[0] for a in site.actions] == ["reconnect", "reconnect"]


def test_no_reboot_soon_after_start_or_twice_in_six_hours(tmp_path):
    site = Site(tmp_path, uptime=60)
    lose_link(site, 16)
    assert "reboot" not in [a[0] for a in site.actions]  # within 20 minutes of the start

    site = Site(tmp_path / "second")
    lose_link(site, 16)
    assert [a[0] for a in site.actions].count("reboot") == 1
    again = site.make(tmp_path / "second")  # after the reboot: state from disk
    site.watch, site.up, site.actions = again, 3600.0, []
    lose_link(site, 16)
    assert "reboot" not in [a[0] for a in site.actions]


def test_stopped_probe_program_is_not_the_network(tmp_path):
    site = Site(tmp_path)
    site.router, site.routed = False, None
    phases = [site.wait(30, program_runs=False) for _ in range(40)]
    assert phases[-1] == "no_program" and site.actions == []


def test_report_for_the_screen(tmp_path):
    site = Site(tmp_path)
    site.watch.publish(site.wait(30))
    report = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    assert report["phase"] == "ok" and report["actions"] == 0


def test_router_that_never_answered_is_not_blamed(tmp_path):
    site = Site(tmp_path)
    site.router = False  # blocks ping from the start
    site.central = False
    phases = [site.wait(30) for _ in range(40)]
    assert phases[-1] == "router_unknown" and site.actions == []


def test_probe_not_connected_yet_with_a_working_router_is_left_alone(tmp_path):
    site = Site(tmp_path)
    site.wait(30)
    site.contact, site.central = None, False
    phases = [site.wait(30) for _ in range(40)]
    assert phases[-1] == "router_ok" and site.actions == []


def test_after_a_restart_a_dead_link_is_still_brought_back(tmp_path):
    site = Site(tmp_path)
    site.wait(30)  # the router answered once; remembered on disk
    site.watch = site.make(tmp_path)  # the probe restarted: no contact yet in this run
    site.contact = None
    lose_link(site, 8)
    assert [a[0] for a in site.actions] == ["reconnect"]


def test_reboot_held_after_start_comes_once_allowed(tmp_path):
    site = Site(tmp_path, uptime=60)
    lose_link(site, 16)
    assert "reboot" not in [a[0] for a in site.actions]
    lose_link(site, 6)  # now more than 20 minutes after the start
    assert [a[0] for a in site.actions].count("reboot") == 1


def test_nothing_is_restarted_while_the_probe_updates(tmp_path):
    site = Site(tmp_path)
    site.wait(30)
    site.updating = True
    assert lose_link(site, 16)[-1] == "update_running" and site.actions == []


def test_a_flapping_link_restarts_the_network_rarely(tmp_path):
    site = Site(tmp_path)
    site.wait(30)
    for _ in range(3):
        lose_link(site, 10)
        site.router, site.routed = True, ("wlan0", "192.168.1.1")
        site.wait(30)
    assert [a[0] for a in site.actions].count("restart_network") == 1


def test_clock_jump_does_not_hurry_the_steps(tmp_path):
    site = Site(tmp_path)
    site.wait(30)
    lose_link(site, 6)
    site.now += timedelta(hours=3)  # NTP catches up; the monotonic clock does not jump
    lose_link(site, 1)
    assert [a[0] for a in site.actions] == ["reconnect"]


def test_tunnels_and_routes_without_router_are_not_the_own_link(monkeypatch):
    routes = [
        {"dst": "default", "dev": "wg0"},
        {"dst": "default", "dev": "docker0", "gateway": "172.17.0.1"},
        {"dst": "default", "dev": "eth0", "gateway": "192.168.1.1"},
    ]
    done = type("Done", (), {"returncode": 0, "stdout": json.dumps(routes)})
    monkeypatch.setattr(netwatch, "run", lambda *a, **k: done)
    assert netwatch.default_route() == ("eth0", "192.168.1.1")


def test_damaged_state_file_starts_clean(tmp_path):
    (tmp_path / "state.json").write_text("[1, 2]", encoding="utf-8")
    assert Site(tmp_path).watch.state["actions"] == 0
    (tmp_path / "state.json").write_text('{"actions": "x"}', encoding="utf-8")
    assert Site(tmp_path).watch.state["actions"] == 0


def test_failed_reconnect_counts_as_a_network_restart(tmp_path, monkeypatch):
    calls = []

    def run(*command, timeout=60):
        calls.append(command[:3])
        failed = command[:3] == ("nmcli", "device", "connect")
        return type("Done", (), {"returncode": 4 if failed else 0, "stdout": ""})

    monkeypatch.setattr(netwatch, "run", run)
    assert netwatch.Watch.perform("reconnect", "wlan0") is True
    assert ("systemctl", "restart", "NetworkManager") in calls
    site = Site(tmp_path)
    site.watch.act = lambda step, interface: site.actions.append(step) or step == "reconnect"
    lose_link(site, 16)
    assert site.actions == ["reconnect", "reboot"]  # no second NM restart 4 minutes later


def test_router_blocking_ping_found_by_address_check(monkeypatch):
    def run(*command, timeout=60):
        reply = '[{"dst": "192.168.1.1", "state": ["REACHABLE"]}]' if command[1] == "-j" else ""
        return type("Done", (), {"returncode": 1 if command[0] == "ping" else 0, "stdout": reply})

    monkeypatch.setattr(netwatch, "run", run)
    monkeypatch.setattr(netwatch, "sleep", lambda s: None)
    assert netwatch.router_answers(("wlan0", "192.168.1.1"))
