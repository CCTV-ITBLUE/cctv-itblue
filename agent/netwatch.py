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
INTERFACE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,14}")
# Tunnels and containers are never the probe's own link to its router.
NOT_OWN_LINK = ("wg", "docker", "br-", "veth", "tun", "lo")
# A step again within one loss only after this gap (a flapping link restarts nothing often).
STEP_GAP_S = {"reconnect": 10 * 60, "restart_network": 30 * 60}
UPDATE_UNIT = "cctv-probe-update.service"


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
    """(interface, gateway) of the probe's own default IPv4 route, or None."""
    done = run("ip", "-j", "-4", "route", "show", "default", timeout=10)
    try:
        routes = json.loads(done.stdout) if done and done.returncode == 0 else []
    except ValueError:
        routes = []
    for route in routes if isinstance(routes, list) else []:
        device, gateway = route.get("dev"), route.get("gateway")
        if (
            isinstance(device, str)
            and INTERFACE.fullmatch(device)
            and not device.startswith(NOT_OWN_LINK)
            and isinstance(gateway, str)
        ):
            return device, gateway
    return None


def router_answers(route):
    """The router answers ping, or the kernel saw it recently (routers may block ping)."""
    if not route:
        return False
    done = run("ping", "-n", "-q", "-c", "3", "-W", "2", "-I", route[0], route[1], timeout=20)
    if done and done.returncode == 0:
        return True
    # A router that blocks ping still answers the kernel's own address checks, which the ping
    # set off; they confirm it within a few seconds.
    for wait in (7, 4):
        sleep(wait)
        neigh = run("ip", "-j", "neigh", "show", route[1], "dev", route[0], timeout=10)
        try:
            entries = json.loads(neigh.stdout) if neigh and neigh.returncode == 0 else []
        except ValueError:
            entries = []
        if any(
            "REACHABLE" in (entry.get("state") or [])
            for entry in entries
            if isinstance(entry, dict)
        ):
            return True
    return False


def sleep(seconds):
    time.sleep(seconds)


def updating():
    done = run("systemctl", "is-active", "--quiet", UPDATE_UNIT, timeout=10)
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
        monotonic=time.monotonic,
        busy=updating,
    ):
        self.state_path, self.report_path = Path(state), Path(report)
        self.status, self.route, self.router = status, route, router
        self.act = act or self.perform
        self.uptime, self.clock, self.monotonic, self.busy = uptime, clock, monotonic, busy
        self.lost_at = None  # monotonic: clock jumps do not hurry the steps
        self.silent_since = None  # monotonic: the program has not reached the central yet
        self.last_step = {}
        self.state = self.load()

    def load(self):
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        try:
            actions = int(data.get("actions") or 0)
        except (TypeError, ValueError, OverflowError):
            actions = 0
        gateways = data.get("answered")
        return {
            "interface": data.get("interface") if isinstance(data.get("interface"), str) else None,
            "answered": [g for g in gateways if isinstance(g, str)][-8:]
            if isinstance(gateways, list)
            else [],
            "last_reboot": data.get("last_reboot")
            if isinstance(data.get("last_reboot"), str)
            else None,
            "lost_since": None,
            "done": [],
            "last_action": data.get("last_action")
            if isinstance(data.get("last_action"), dict)
            else None,
            "actions": actions,
        }

    def save(self):
        keep = {
            k: self.state[k]
            for k in ("interface", "answered", "last_reboot", "last_action", "actions")
        }
        self.state_path.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
        temporary = self.state_path.with_name(".state.tmp")
        with open(temporary, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(keep))
            handle.flush()
            os.fsync(handle.fileno())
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
        self.state["lost_since"], self.state["done"], self.lost_at = None, [], None

    def remember(self, route):
        """The link works: note the interface and that this router answers."""
        changed = False
        if route and route[0] != self.state["interface"]:
            self.state["interface"], changed = route[0], True
        if route and route[1] not in self.state["answered"]:
            self.state["answered"] = [*self.state["answered"], route[1]][-8:]
            changed = True
        if changed:
            self.save()

    def once(self):
        """One look; returns the phase for the log and the report."""
        now = self.clock()
        snapshot = self.status()
        written = age(snapshot.get("written_at"), now) if snapshot else None
        if written is None or written > STATUS_STALE_S:
            self.healthy()
            return "no_program"
        central = snapshot.get("central") if isinstance(snapshot.get("central"), dict) else {}
        if snapshot.get("phase") != "working":
            self.healthy()
            return "unknown"  # Pairing, refused or stopping: not a lost link.
        contact = age(central.get("last_ok_at"), now)
        if contact is None:
            # Started without the central yet (after a reboot, a power cut, an update): count
            # from the first such look. A known router that does not answer still decides.
            if self.silent_since is None:
                self.silent_since = self.monotonic()
            contact = self.monotonic() - self.silent_since
        else:
            self.silent_since = None
        route = self.route()
        if contact <= CENTRAL_STALE_S:
            fresh = route and (
                route[0] != self.state["interface"] or route[1] not in self.state["answered"]
            )
            if fresh and self.router(route):
                self.remember(route)
            self.healthy()
            return "ok"
        if self.router(route):
            self.remember(route)
            self.healthy()
            return "router_ok"  # The link works: the central or the internet is down, not us.
        known = route is None or route[1] in self.state["answered"]
        if route is None and not self.state["answered"]:
            known = False
        if not known:
            self.healthy()
            return "router_unknown"  # This router never answered: it may just block ping.
        if self.lost_at is None:
            self.lost_at = self.monotonic()
            self.state["lost_since"] = now.isoformat(timespec="seconds")
            print("Sonda nie widzi routera ani centrali; strażnik czeka.", flush=True)
            return "lost"
        if self.busy():
            return "update_running"
        lasted = self.monotonic() - self.lost_at
        for after, step in STEPS:
            if lasted < after or step in self.state["done"]:
                continue
            gap = STEP_GAP_S.get(step)
            previous = self.last_step.get(step)
            if gap and previous is not None and self.monotonic() - previous < gap:
                continue  # Done a moment ago: the next step may still help.
            if step == "reboot" and not self.may_reboot(now):
                return "reboot_held"  # Retried on the next look, once allowed.
            self.state["done"].append(step)
            interface = (route[0] if route else None) or self.state["interface"]
            print(f"Strażnik sieci: {step} ({interface or 'brak interfejsu'}).", flush=True)
            self.last_step[step] = self.monotonic()
            if step == "reconnect" and not interface:
                self.last_step["restart_network"] = self.monotonic()
            self.state["last_action"] = {"step": step, "at": now.isoformat(timespec="seconds")}
            self.state["actions"] += 1
            if step == "reboot":
                self.state["last_reboot"] = now.isoformat(timespec="seconds")
            try:
                self.save()
            except OSError:
                pass
            if self.act(step, interface) is True and step == "reconnect":
                self.last_step["restart_network"] = self.monotonic()  # fell back to it
            return step
        return "lost"

    def may_reboot(self, now):
        if self.uptime() < REBOOT_AFTER_BOOT_S:
            return False
        last = age(self.state["last_reboot"], now)
        if last is not None and last < 0:  # the clock went back: wait the full time again
            self.state["last_reboot"] = now.isoformat(timespec="seconds")
            return False
        return last is None or last >= REBOOT_EVERY_S

    @staticmethod
    def perform(step, interface):
        """Returns True when NetworkManager was restarted."""
        run("nmcli", "networking", "on", timeout=30)  # never left off by anyone
        if step == "reconnect" and interface:
            done = run("nmcli", "device", "connect", interface, timeout=120)
            if done is not None and done.returncode == 0:
                return False
            print(
                "Strażnik sieci: ponowne połączenie nieudane, restart NetworkManagera.", flush=True
            )
        if step in {"reconnect", "restart_network"}:
            run("systemctl", "restart", "NetworkManager", timeout=120)
            return True
        if step == "reboot":
            run("systemctl", "reboot")
        return False


def main():
    if os.geteuid() != 0:
        print("Strażnik sieci działa tylko jako root.", file=sys.stderr)
        return 2
    os.umask(0o022)
    run("nmcli", "networking", "on", timeout=30)
    watch = Watch()
    while True:
        try:
            watch.publish(watch.once())
        except Exception as exc:  # noqa: BLE001 - the watchdog must keep watching
            print(f"Strażnik sieci: błąd {type(exc).__name__}.", file=sys.stderr, flush=True)
        time.sleep(EVERY_S)


if __name__ == "__main__":
    raise SystemExit(main())
