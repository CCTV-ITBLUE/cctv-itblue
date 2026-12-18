"""Network watchdog of the probe: brings its own network link back when it is lost.

Runs as root in its own service (installed once as /usr/local/lib/itblue-probe-netwatch/
netwatch.py). It acts only when the probe program has lost the central AND the probe cannot
reach its own router: then the fault is the probe's link (Wi-Fi card, driver, cable), not the
central or the internet. The loss is seen after 3 minutes without the central; the steps,
each once per lost link, count from then (so about 5, 9 and 15 minutes after the link went):

  2 min   reconnect the network interface (NetworkManager),
  6 min   restart NetworkManager,
  12 min  reboot the probe: at most once in 6 hours, never in the first 20 minutes after start.

It never changes any setting: no Wi-Fi network, password or address is touched.
"""

import json
import os
import re
import stat
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

STATUS = Path("/run/cctv-probe-v2/status.json")  # written by the probe program
STATE = Path("/var/lib/cctv-probe-netwatch/state.json")
REPORT = Path("/run/cctv-probe-netwatch/status.json")  # read by the probe program and screen
EVERY_S = 30
CENTRAL_STALE_S = 180  # the probe program speaks to the central at least every 30 s
STATUS_STALE_S = 120  # older: the probe program itself is not running; systemd handles that
STEPS = ((120, "reconnect"), (360, "restart_network"), (720, "reboot"))
REBOOT_EVERY_S = 6 * 3600
REBOOT_AFTER_BOOT_S = 20 * 60
INTERFACE = re.compile(r"[A-Za-z0-9_.:-]{1,15}")


def run(*command, timeout=60):
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done


def read_status(path=STATUS, limit=1024 * 1024):
    """The probe program's own snapshot; a link, a FIFO or anything large is ignored."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        data = os.read(fd, limit + 1)
    finally:
        os.close(fd)
    if len(data) > limit:
        return None
    try:
        snapshot = json.loads(data)
    except ValueError:
        return None
    return snapshot if isinstance(snapshot, dict) else None


def age(value, now):
    try:
        return (now - datetime.fromisoformat(value)).total_seconds()
    except (TypeError, ValueError):
        return None


def default_route():
    """(interface, gateway) of the default IPv4 route, or None when there is none."""
    done = run("ip", "-j", "-4", "route", "show", "default", timeout=10)
    try:
        routes = json.loads(done.stdout) if done and done.returncode == 0 else []
    except ValueError:
        routes = []
    for route in routes:
        device, gateway = route.get("dev"), route.get("gateway")
        if isinstance(device, str) and INTERFACE.fullmatch(device):
            return device, gateway if isinstance(gateway, str) else None
    return None


def router_answers(route):
    if not route or not route[1]:
        return False
    done = run("ping", "-n", "-q", "-c", "3", "-W", "2", "-I", route[0], route[1], timeout=20)
    return bool(done and done.returncode == 0)


def uptime_s():
    try:
        return float(Path("/proc/uptime").read_text().split()[0])
    except (OSError, ValueError, IndexError):
        return 0.0


class Watch:
    def __init__(
        self,
        state=STATE,
        report=REPORT,
        status=read_status,
        route=default_route,
        router=router_answers,
        act=None,
        uptime=uptime_s,
        clock=lambda: datetime.now(UTC),
    ):
        self.state_path, self.report_path = Path(state), Path(report)
        self.status, self.route, self.router = status, route, router
        self.act = act or self.perform
        self.uptime, self.clock = uptime, clock
        self.state = self.load()

    def load(self):
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        return {
            "interface": data.get("interface"),
            "last_reboot": data.get("last_reboot"),
            "lost_since": None,
            "done": [],
            "last_action": data.get("last_action"),
            "actions": int(data.get("actions") or 0),
        }

    def save(self):
        keep = {k: self.state[k] for k in ("interface", "last_reboot", "last_action", "actions")}
        self.state_path.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
        temporary = self.state_path.with_name(".state.tmp")
        temporary.write_text(json.dumps(keep), encoding="utf-8")
        os.replace(temporary, self.state_path)

    def publish(self, phase):
        body = {
            "phase": phase,
            "lost_since": self.state["lost_since"],
            "last_action": self.state["last_action"],
            "actions": self.state["actions"],
            "written_at": self.clock().isoformat(timespec="seconds"),
        }
        try:
            self.report_path.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
            temporary = self.report_path.with_name(".status.tmp")
            temporary.write_text(json.dumps(body), encoding="utf-8")
            os.chmod(temporary, 0o644)
            os.replace(temporary, self.report_path)
        except OSError:
            pass

    def healthy(self):
        self.state["lost_since"], self.state["done"] = None, []

    def once(self):
        """One look; returns the phase for the log and the report."""
        now = self.clock()
        snapshot = self.status()
        written = age(snapshot.get("written_at"), now) if snapshot else None
        if written is None or written > STATUS_STALE_S:
            self.healthy()
            return "no_program"
        central = snapshot.get("central") if isinstance(snapshot.get("central"), dict) else {}
        contact = age(central.get("last_ok_at"), now)
        if contact is not None and contact <= CENTRAL_STALE_S:
            route = self.route()
            if route and route[0] != self.state["interface"]:
                self.state["interface"] = route[0]
                self.save()
            self.healthy()
            return "ok"
        route = self.route()
        if self.router(route):
            self.healthy()
            return "router_ok"  # The link works: the central or the internet is down, not us.
        lost = self.state["lost_since"]
        if lost is None:
            self.state["lost_since"] = now.isoformat(timespec="seconds")
            print("Sonda nie widzi routera ani centrali; strażnik czeka.", flush=True)
            return "lost"
        lasted = age(lost, now) or 0
        for after, step in STEPS:
            if lasted >= after and step not in self.state["done"]:
                self.state["done"].append(step)
                if step == "reboot" and not self.may_reboot(now):
                    return "reboot_held"
                interface = (route[0] if route else None) or self.state["interface"]
                print(f"Strażnik sieci: {step} ({interface or 'brak interfejsu'}).", flush=True)
                self.state["last_action"] = {"step": step, "at": now.isoformat(timespec="seconds")}
                self.state["actions"] += 1
                if step == "reboot":
                    self.state["last_reboot"] = now.isoformat(timespec="seconds")
                self.save()
                self.act(step, interface)
                return step
        return "lost"

    def may_reboot(self, now):
        if self.uptime() < REBOOT_AFTER_BOOT_S:
            return False
        last = age(self.state["last_reboot"], now)
        return last is None or last >= REBOOT_EVERY_S

    @staticmethod
    def perform(step, interface):
        if step == "reconnect":
            if interface:
                run("nmcli", "device", "reconnect", interface)
            else:
                run("nmcli", "networking", "off")
                time.sleep(5)
                run("nmcli", "networking", "on")
        elif step == "restart_network":
            run("systemctl", "restart", "NetworkManager", timeout=120)
        elif step == "reboot":
            run("systemctl", "reboot")


def main():
    if os.geteuid() != 0:
        print("Strażnik sieci działa tylko jako root.", file=sys.stderr)
        return 2
    os.umask(0o022)
    watch = Watch()
    while True:
        try:
            watch.publish(watch.once())
        except Exception as exc:  # noqa: BLE001 - the watchdog must keep watching
            print(f"Strażnik sieci: błąd {type(exc).__name__}.", file=sys.stderr, flush=True)
        time.sleep(EVERY_S)


if __name__ == "__main__":
    raise SystemExit(main())
