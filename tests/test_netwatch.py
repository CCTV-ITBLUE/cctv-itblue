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
        self.watch = self.make(tmp_path)

    def make(self, tmp_path):
        return netwatch.Watch(
            state=tmp_path / "state.json",
            report=tmp_path / "report.json",
            status=lambda: {
                "written_at": self.written.isoformat(),
                "central": {"last_ok_at": self.contact and self.contact.isoformat()},
            },
            route=lambda: self.routed,
            router=lambda route: self.router,
            act=lambda step, interface: self.actions.append((step, interface)),
            uptime=lambda: self.up,
            clock=lambda: self.now,
        )

    def wait(self, seconds, program_runs=True):
        self.now += timedelta(seconds=seconds)
        self.up += seconds
        if program_runs:
            self.written = self.now
            if self.router and self.central:
                self.contact = self.now
        return self.watch.once()


def lose_link(site, minutes):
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
