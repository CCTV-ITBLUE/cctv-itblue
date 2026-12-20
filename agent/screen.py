"""Live screen of the probe: python -m agent.screen  (curses, no server, no open port).

Reads the status snapshot written by the agent and the device's own counters directly from
/proc and /sys. Strictly read-only: it never talks to the agent, the central or the cameras,
except for the optional connection check, which only connects to addresses listed in the
snapshot. The drawing is separate from the text building, so the layout is testable.
"""

import argparse
import json
import os
import socket
import threading
import time
import unicodedata
from datetime import UTC, datetime
from pathlib import Path

from agent.hints import STAGES, camera_hint

STATUS = "/run/cctv-probe-v2/status.json"
NETWATCH = "/run/cctv-probe-netwatch/status.json"  # written by the network watchdog (root)
NETWATCH_UNIT = "/etc/systemd/system/cctv-probe-netwatch.service"
NETWATCH_STALE_S = 120  # it reports every 30 seconds
NETWATCH_PHASES = {  # phase -> (level, text)
    "ok": ("ok", "czuwa"),
    "router_ok": ("ok", "czuwa; router odpowiada, więc łącze sondy działa"),
    "unknown": ("dim", "czeka, aż sonda połączy się z centralą"),
    "no_program": ("dim", "czeka na program sondy"),
    "update_running": ("ok", "czeka na koniec aktualizacji"),
    "router_unknown": ("warn", "router tej sieci nigdy nie odpowiedział; strażnik nie zadziała"),
    "lost": ("warn", "sonda nie widzi routera; strażnik czeka"),
    "reconnect": ("warn", "ponownie łączy sieć"),
    "restart_network": ("warn", "restartuje obsługę sieci"),
    "reboot": ("warn", "restartuje sondę"),
    "reboot_held": ("warn", "restart sondy wstrzymany (najwyżej raz na 6 godzin)"),
}
NETWATCH_STEPS = {
    "reconnect": "ponowne połączenie",
    "restart_network": "restart sieci",
    "reboot": "restart sondy",
}
STARTING_S = 150  # after power on
SILENT_S = 180  # the central is asked every 30 seconds
STALE_AFTER = 30  # seconds without a new snapshot: the agent is not running
VIEWS = ("main", "cameras", "log", "network")
VIEW_NAMES = {"main": "Stan", "cameras": "Kamery", "log": "Dziennik", "network": "Sieć"}
OUTCOMES = {
    "online": ("Działa", "ok"),
    "offline": ("Brak łączności", "bad"),
    "auth_error": ("Błędne hasło", "bad"),
    "stream_error": ("Brak obrazu", "bad"),
    "unknown": ("Nieznany", "warn"),
    "skipped_auth_frozen": ("Wstrzymana", "warn"),
    "skipped_maintenance": ("Serwis", "dim"),
}
ERRORS = {
    "ConnectError": "centrala nie odpowiada lub jest wyłączona",
    "ConnectTimeout": "centrala nie odpowiada na czas",
    "ReadTimeout": "centrala przyjęła zapytanie, ale nie odpowiedziała na czas",
    "ReadError": "połączenie zerwane w trakcie",
    "WriteError": "połączenie zerwane w trakcie",
    "RemoteProtocolError": "centrala zerwała połączenie",
    "HTTP 401": "centrala nie rozpoznaje sondy",
    "HTTP 403": "centrala odmówiła dostępu (sonda unieważniona lub usunięta)",
    "HTTP 409": "konflikt: tej tożsamości używa inna sonda",
    "HTTP 422": "centrala nie rozumie danych (niezgodne wersje)",
    "HTTP 502": "brama działa, ale centrala za nią nie",
    "HTTP 503": "centrala nie jest gotowa",
}
REJECTED = {
    "assignment_not_active": "sonda nie była wtedy aktywna",
    "device_not_assigned": "kamera nie należy do tej lokalizacji",
    "result_too_old": "wynik zbyt stary",
    "future_timestamp": "czas z przyszłości",
    "id_collision": "powtórzony numer wyniku",
}
MARKS = {"ok": "OK", "warn": "UWAGA", "bad": "BŁĄD", "dim": "--"}
PL = str.maketrans("ąćęłńóśźżĄĆĘŁŃÓŚŹŻ●■→─│┌┐└┘█·°", "acelnoszzACELNOSZZ*#>-|++++#-o")


# ---------------------------------------------------------------- reading
def load_snapshot(path=STATUS):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        age = time.time() - Path(path).stat().st_mtime
    except (OSError, ValueError):
        return {"agent": "missing"}
    if not isinstance(data, dict):
        return {"agent": "missing"}
    data["agent"] = "running" if age <= STALE_AFTER else "stale"
    data["age_s"] = round(age)
    return data


def netwatch_report(path=NETWATCH, unit=NETWATCH_UNIT):
    """None when the watchdog is not installed; {} when it is installed but silent."""
    if not Path(unit).exists():
        return None
    try:
        raw = Path(path).read_bytes()[: 64 * 1024]
        data = json.loads(raw)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


NETWATCH_REPORTED = {"reconnect", "restart_network", "reboot"}


def netwatch_brief(report):
    """What the central gets about the watchdog: known words and timestamps only, never more.

    None when not installed. Anything odd is dropped, so a strange file can never make the
    central refuse the heartbeat.
    """
    if report is None:
        return None

    def moment(value):
        try:
            when = parse(value)
            return when.isoformat(timespec="seconds") if when else None
        except (OverflowError, TypeError, ValueError):
            return None

    def action(value):
        try:
            if isinstance(value, dict) and value.get("step") in NETWATCH_REPORTED:
                at = moment(value.get("at"))
                return {"step": value["step"], "at": at} if at else None
        except TypeError:  # an unhashable step
            pass
        return None

    phase = report.get("phase")
    phase = phase if isinstance(phase, str) else None
    actions = report.get("actions") if isinstance(report.get("actions"), list) else []
    return {
        "phase": phase if phase in NETWATCH_PHASES else None,
        "written_at": moment(report.get("written_at")),
        "lost_since": moment(report.get("lost_since")),
        "last_action": action(report.get("last_action")),
        "actions": [x for x in (action(a) for a in actions[-10:]) if x],
    }


def netwatch_state(report, now):
    """(level, value, hint) of the network watchdog for the screen."""
    written = parse(report.get("written_at"))
    if not written or (now - written).total_seconds() > NETWATCH_STALE_S:
        return (
            "warn",
            "nie działa",
            "Uruchom: sudo systemctl restart cctv-probe-netwatch, "
            "potem: journalctl -u cctv-probe-netwatch -n 30",
        )
    phase = report.get("phase")
    level, value = NETWATCH_PHASES.get(phase, ("dim", clean(phase or "--")[:30]))
    if phase in {"lost", "reconnect", "restart_network", "reboot", "reboot_held"}:
        since = report.get("lost_since")
        if parse(since):
            value += f", bez routera od {clock(since, now)}"
    last = report.get("last_action")
    if isinstance(last, dict) and last.get("step") in NETWATCH_STEPS and parse(last.get("at")):
        value += f"; ostatnio {NETWATCH_STEPS[last['step']]} {ago(last['at'], now)}"
    hint = None
    if level == "warn":
        hint = (
            "Strażnik sam przywraca łącze: ponowne połączenie, restart sieci, "
            "w ostateczności restart sondy."
        )
        if phase == "router_unknown":
            hint = "Sprawdź, czy sonda jest w dobrej sieci i czy router działa."
    return level, value, hint


def read_text(path):
    try:
        return Path(path).read_text().strip()
    except OSError:
        return None


def wifi_signal():
    try:
        line = Path("/proc/net/wireless").read_text().splitlines()[2].split()
        return {"interface": line[0].rstrip(":"), "level_dbm": float(line[3].rstrip("."))}
    except (OSError, IndexError, ValueError):
        return None


def default_route(path="/proc/net/route"):
    """(interface, gateway) of the default route; addresses there are little-endian hex."""
    for line in (read_text(path) or "").splitlines()[1:]:
        cells = line.split()
        if len(cells) > 3 and cells[1] == "00000000" and int(cells[3], 16) & 2:
            return cells[0], socket.inet_ntoa(bytes.fromhex(cells[2])[::-1])
    return None


def undervoltage(root="/sys/class/hwmon"):
    """True when the Raspberry Pi reports a too weak power supply; None if it cannot tell."""
    for name in Path(root).glob("*/name"):
        if read_text(name) == "rpi_volt":
            return read_text(name.with_name("in0_lcrit_alarm")) == "1"
    return None


def settle(snap, host):
    """Right after power on the program has not written anything yet, which is no fault."""
    if snap.get("agent") == "missing" and (host.get("uptime_s") or STARTING_S) < STARTING_S:
        return {"agent": "starting"}
    return snap


class Host:
    """Device counters read straight from the kernel; CPU load needs two samples."""

    def __init__(self):
        self.previous = None

    def cpu_percent(self):
        raw = read_text("/proc/stat")
        if not raw:
            return None
        values = [int(x) for x in raw.splitlines()[0].split()[1:]]
        idle, total = values[3] + values[4], sum(values)
        before, self.previous = self.previous, (idle, total)
        if not before or total == before[1]:
            return None
        return round(100 * (1 - (idle - before[0]) / (total - before[1])), 1)

    def read(self):
        info = {
            "hostname": socket.gethostname()[:40],
            "cpu": self.cpu_percent(),
            "wifi": wifi_signal(),
        }
        uptime = read_text("/proc/uptime")
        info["uptime_s"] = int(float(uptime.split()[0])) if uptime else None
        try:
            memory = {
                k: int(v.split()[0])
                for k, v in (line.split(":", 1) for line in read_text("/proc/meminfo").splitlines())
            }
            info["ram"] = round(100 * (1 - memory["MemAvailable"] / memory["MemTotal"]), 1)
        except (AttributeError, KeyError, ValueError, ZeroDivisionError):
            info["ram"] = None
        info["route"] = default_route()
        info["netwatch"] = netwatch_report()
        info["undervoltage"] = undervoltage()
        temperature = read_text("/sys/class/thermal/thermal_zone0/temp")
        info["temp"] = round(int(temperature) / 1000, 1) if temperature else None
        try:
            import shutil

            info["disk_gb"] = round(shutil.disk_usage("/").free / 2**30, 1)
        except OSError:
            info["disk_gb"] = None
        return info


def probe_targets(snapshot):
    """Only addresses the agent itself reported: the central and its cameras."""
    identity, found = snapshot.get("identity") or {}, []
    host = identity.get("central_host")
    for label, port in (
        ("Centrala (praca)", "central_port"),
        ("Centrala (dodawanie)", "enrollment_port"),
    ):
        if isinstance(host, str) and isinstance(identity.get(port), int):
            found.append((label, host, identity[port]))
    for camera in snapshot.get("cameras") or []:
        if isinstance(camera.get("address"), str) and isinstance(camera.get("port"), int):
            found.append((f"Kamera {camera.get('id')}", camera["address"], camera["port"]))
    return [t for t in found if 0 < t[2] < 65536][:32]


def connection_check(targets, results):
    for label, host, port in targets:
        started = time.monotonic()
        try:
            with socket.create_connection((host, port), timeout=3):
                results.append(
                    (label, host, port, True, round((time.monotonic() - started) * 1000))
                )
        except OSError as exc:
            results.append((label, host, port, False, type(exc).__name__))


# ---------------------------------------------------------------- formatting
def parse(value):
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)
    except (AttributeError, ValueError):
        return None


def clock(value, now):
    moment = parse(value)
    return moment.astimezone().strftime("%H:%M:%S") if moment else "--"


def ago(value, now):
    moment = parse(value)
    if not moment:
        return "--"
    seconds = max(0, int((now - moment).total_seconds()))
    if seconds < 90:
        return f"{seconds} s temu"
    return f"{seconds // 60} min temu" if seconds < 7200 else f"{seconds // 3600} godz. temu"


def until(value, now):
    moment = parse(value)
    if not moment:
        return "--"
    seconds = int((moment - now).total_seconds())
    if seconds <= 0:
        return "teraz"
    return f"za {seconds} s" if seconds < 120 else f"za {seconds // 60} min"


def span(seconds):
    if seconds is None:
        return "--"
    days, hours, minutes = seconds // 86400, seconds % 86400 // 3600, seconds % 3600 // 60
    return f"{days} d {hours} g" if days else f"{hours} g {minutes} min"


def clean(text):
    """Drop control characters, so text from the network cannot drive the terminal."""
    return "".join(ch for ch in str(text) if ch.isprintable())


def ascii_text(text):
    text = clean(text).translate(PL)
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()


# ---------------------------------------------------------------- layout
# A row is a list of (text, style); styles: plain dim ok warn bad title head
def row(*parts):
    return [(p, "plain") if isinstance(p, str) else p for p in parts]


def error_text(code):
    return f"{ERRORS[code]} ({code})" if code in ERRORS else str(code or "--")


def banner(snap, now, found=()):
    """One phrase that can be read from across the room, then one line of detail."""
    agent = snap.get("agent")
    if agent == "starting":
        return ("URUCHAMIANIE", "title"), "Program sondy startuje. Za chwilę pojawi się pełny stan."
    if agent != "running":
        detail = (
            f"Ostatnie dane sprzed {snap.get('age_s')} s." if agent == "stale" else "Brak danych."
        )
        return ("AGENT NIE DZIAŁA", "bad"), detail
    phase = snap.get("phase")
    if phase == "waiting":
        code = (snap.get("waiting") or {}).get("code", "--")
        return ("CZEKA NA DODANIE W CENTRALI", "title"), f"Kod porównania: {code}"
    if phase == "removed":
        return ("USUNIĘTA W CENTRALI", "warn"), "Sonda zgłosi się ponownie i poczeka na dodanie."
    if phase != "working":
        return ("URUCHAMIANIE", "warn"), "Za chwilę pojawi się pełny stan."
    central, cert = snap.get("central") or {}, snap.get("certificate") or {}
    if (cert.get("days_left") or 0) < 0:
        return ("CERTYFIKAT WYGASŁ", "bad"), "Sonda nie może łączyć się z centralą."
    last = central.get("last_ok_at")
    if central.get("failures"):
        return ("BRAK ŁĄCZNOŚCI Z CENTRALĄ", "bad"), (
            f"Ostatni udany kontakt: {clock(last, now)} ({ago(last, now)})"
        )
    if not snap.get("clock_ok", True):
        return ("ZEGAR ROZSTROJONY", "warn"), "Testy kamer są wstrzymane."
    state = (snap.get("assignment") or {}).get("state")
    if state == "unassigned":
        return ("POŁĄCZONA, BEZ LOKALIZACJI", "warn"), "Przypisz sondę do lokalizacji w panelu."
    if state == "draining":
        return ("OPRÓŻNIA KOLEJKĘ", "warn"), "Sonda kończy wysyłanie wyników przed odłączeniem."
    contact = f"Połączona z centralą, ostatni kontakt {ago(last, now)}"
    levels = [level for _name, level, _value, _hint in found]
    if problems := sum(level in {"warn", "bad"} for level in levels):
        return (f"DO SPRAWDZENIA: {problems}", "bad" if "bad" in levels else "warn"), contact
    unsure = [f"{name}: {value}" for name, level, value, _hint in found if level == "dim"]
    if unsure:  # never green while something is not known
        return ("DZIAŁA, NIEPEŁNE DANE", "info"), unsure[0]
    return ("WSZYSTKO DZIAŁA", "ok"), contact


def checks(snap, host, now):
    """(name, level, value, hint) in the order in which a fault should be looked for."""
    out = []

    def add(name, level, value, hint=None):
        out.append((name, level, value, hint if level in {"warn", "bad"} else None))

    running = snap.get("agent") == "running"
    if snap.get("agent") == "starting":
        return out
    add(
        "Agent",
        "ok" if running else "bad",
        f"działa, wersja {snap.get('agent_version', '--')}" if running else "nie działa",
        "Uruchom: sudo systemctl restart cctv-probe-v2, potem: journalctl -u cctv-probe-v2 -n 50",
    )
    identity = snap.get("identity") or {}
    route, wifi = host.get("route"), host.get("wifi")
    address = identity.get("lan_ip")
    if not route:
        add("Sieć", "bad", "brak połączenia z siecią", "Sprawdź kabel albo ustawienia Wi-Fi.")
    else:
        value = [address or "brak adresu", route[0], f"router {route[1]}"]
        level, hint = "ok", None
        if wifi and route[0] == wifi["interface"]:
            weak = wifi["level_dbm"] <= -75
            value.append(f"Wi-Fi {wifi['level_dbm']:.0f} dBm{' (słabe)' if weak else ''}")
            level = "warn" if weak else "ok"
            hint = "Słaby sygnał Wi-Fi. Przenieś sondę bliżej routera albo użyj kabla."
        add("Sieć", level, ", ".join(value), hint)
    if isinstance(host.get("netwatch"), dict):
        add("Strażnik sieci", *netwatch_state(host["netwatch"], now))
    device_check(add, host)
    load_check(add, snap)
    if not running or snap.get("phase") != "working":
        return out
    central = snap.get("central") or {}
    where = f"{identity.get('central_host', '--')}:{identity.get('central_port', '--')}"
    failing = bool(central.get("failures"))
    if failing:
        add(
            "Centrala",
            "bad",
            f"{where}, {error_text(central.get('last_error'))}, "
            f"nieudane próby: {central['failures']}",
            "Sprawdź, czy komputer z centralą jest włączony. Klawisz c testuje połączenia.",
        )
    elif not (seen := parse(central.get("last_ok_at"))):
        add("Centrala", "dim", f"{where}, jeszcze bez odpowiedzi")
    elif (now - seen).total_seconds() > SILENT_S:
        add(
            "Centrala",
            "warn",
            f"{where}, ostatni kontakt {ago(central['last_ok_at'], now)}",
            "Sonda przestała pytać centralę. Uruchom sondę ponownie, jeśli to nie minie.",
        )
    else:
        add("Centrala", "ok", f"{where}, {link_text(central)}")
    if central.get("waits") is not None:
        add(
            "Stałe połączenie",
            "ok" if central["waits"] else "warn",
            "otwarte, polecenia docierają od razu"
            if central["waits"]
            else "brak, sonda pyta centralę co 5 s",
            "Zwykle wraca samo po minucie. Jeśli nie, centrala może mieć starszą wersję.",
        )
    if spent := snap.get("usage_today"):
        main, live = (spent.get(k, 0) / 1e6 for k in ("monitoring", "preview"))
        add("Dane dziś", "ok", f"{main:.1f} MB monitoring, {live:.1f} MB podgląd i zdjęcia")
    cert = snap.get("certificate") or {}
    days = cert.get("days_left")
    if days is not None:
        add(
            "Certyfikat",
            "bad" if days < 0 else "warn" if days < 14 else "ok",
            "wygasł" if days < 0 else f"ważny jeszcze {days} dni",
            "Odnawia się sam przy połączeniu z centralą. Po wygaśnięciu dodaj sondę ponownie.",
        )
    if failing and not snap.get("clock_ok"):
        add("Zegar", "dim", "nieznany do czasu połączenia z centralą")
    else:
        add(
            "Zegar",
            "ok" if snap.get("clock_ok") else "bad",
            "zgodny z centralą" if snap.get("clock_ok") else "różni się o ponad 20 s",
            "Testy są wstrzymane. Sprawdź dostęp do internetu i: timedatectl",
        )
    state = (snap.get("assignment") or {}).get("state")
    add(
        "Przypisanie",
        {"active": "ok"}.get(state, "warn"),
        {
            "active": "monitoring uruchomiony",
            "prepared": "przypisana, monitoring nieuruchomiony",
            "unassigned": "bez lokalizacji",
            "draining": "kończy pracę w tej lokalizacji",
        }.get(state, str(state)),
        {
            "prepared": "W panelu: Sondy, Uruchom monitoring.",
            "unassigned": "W panelu: Sondy, Przypisz.",
        }.get(state, "Zmień to w panelu, w zakładce Sondy."),
    )
    cameras = snap.get("cameras") or []
    last = [c.get("last") or {} for c in cameras]
    failed = [
        camera_name(c) for c, r in zip(cameras, last, strict=True) if camera_hint(r) is not None
    ]
    states = [camera_state(c, now) for c in cameras]
    working, late = states.count("ok"), states.count("late")
    if not cameras:
        level = "warn" if state == "active" else "dim"
        add("Kamery", level, "brak kamer", "Dodaj kamerę w panelu i sprawdź, czy jest włączona.")
    elif failed:
        names = ", ".join(failed[:3]) + (f" i {len(failed) - 3} innych" if len(failed) > 3 else "")
        add(
            "Kamery",
            "bad",
            f"problem: {len(failed)} z {len(cameras)} ({names})",
            next(h for c in cameras if (h := camera_hint(c.get("last") or {}, c.get("port")))),
        )
    elif late:
        add(
            "Kamery",
            "warn",
            f"bez aktualnego testu: {late} z {len(cameras)}",
            "Zwykle mija po kilku minutach. Jeśli nie, uruchom sondę ponownie.",
        )
    else:
        waiting, service = states.count("untested"), states.count("service")
        more = f", czeka na pierwszy test: {waiting}" if waiting else ""
        more += f", w serwisie: {service}" if service else ""
        quick = snap.get("quick_interval_s")
        often = f", sprawdzane co {quick} s" if quick else ""
        level = "ok" if working == len(cameras) else "dim"
        add("Kamery", level, f"działa {working} z {len(cameras)}{more}{often}")
    recorders = snap.get("recorders") or []
    if not recorders and not snap.get("recorders_told", True):
        add("Rejestratory", "dim", "lista z centrali jeszcze nieznana")
    if recorders:
        wrong = [r for r in recorders if recorder_problem(r)]
        unsure = [str(r.get("name")) for r in recorders if recorder_level(r) == "dim"]
        if wrong:
            names = ", ".join(r["name"] for r in wrong[:2])
            names += f" i {len(wrong) - 2} innych" if len(wrong) > 2 else ""
            add("Rejestratory", "bad", f"problem: {names}", recorder_problem(wrong[0]))
        elif unsure:
            add("Rejestratory", "dim", f"niepełne dane: {', '.join(unsure[:2])}")
        else:
            add("Rejestratory", "ok", f"działa {len(recorders)} z {len(recorders)}")
    health = snap.get("health") or {}
    pending, rejected = health.get("queue_pending") or 0, health.get("queue_rejected") or 0
    if rejected:
        reasons = health.get("rejected_reasons") or {}
        text = ", ".join(f"{REJECTED.get(k, k)}: {v}" for k, v in list(reasons.items())[:3])
        add(
            "Wysyłka wyników",
            "warn",
            f"centrala odrzuciła {rejected}" + (f" ({text})" if text else ""),
            "Te wyniki nie trafią do raportów. Nowe są wysyłane normalnie.",
        )
    elif pending > 20:
        add(
            "Wysyłka wyników",
            "warn",
            f"czeka {pending}",
            "Wyniki są bezpieczne na sondzie i zostaną wysłane po powrocie łączności.",
        )
    else:
        add("Wysyłka wyników", "ok", f"czeka {pending}, odrzucone 0")
    return out


def device_check(add, host):
    value, level, hint = [], "ok", None
    for key, unit, label, warn, bad, advice in (
        ("cpu", "%", "procesor", 90, 101, "Procesor jest przeciążony."),
        ("ram", "%", "pamięć", 85, 95, "Kończy się pamięć. Uruchom sondę ponownie."),
        ("temp", " °C", "temperatura", 70, 80, "Sonda się przegrzewa. Popraw chłodzenie."),
    ):
        number = host.get(key)
        if number is None:
            continue
        value.append(f"{label} {number:.0f}{unit}")
        if number >= bad:
            level, hint = "bad", advice
        elif number >= warn and level == "ok":
            level, hint = "warn", advice
    free = host.get("disk_gb")
    if free is not None:
        value.append(f"wolne {free:.0f} GB")
        if free < 1:
            level, hint = "bad", "Brakuje miejsca na dysku."
    if host.get("undervoltage"):
        value.append("za słabe zasilanie")
        level, hint = "bad", "Użyj oryginalnego zasilacza Raspberry Pi."
    if not value:
        level = "dim"
    add("Urządzenie", level, ", ".join(value) or "brak odczytu", hint)


LOAD_NAMES = {
    "tests": "testy",
    "watch": "pilnowanie obrazu",
    "live": "podgląd",
    "thumbs": "miniatury",
    "on_demand": "zdjęcia na żądanie",
    "recorders": "rejestratory",
    "central": "łączność",
    "screen": "pomiary",
    "program": "program",
    "system": "reszta systemu",
}


def load_check(add, snap):
    """What uses the processor now, the three biggest kinds of work (probe 1.9.0)."""
    reading = snap.get("load") if isinstance(snap, dict) else None
    if not isinstance(reading, dict) or not isinstance(reading.get("parts"), dict):
        return
    parts = sorted(reading["parts"].items(), key=lambda item: -item[1])[:3]
    text = ", ".join(f"{LOAD_NAMES.get(k, k)} {v:.0f}%" for k, v in parts if v >= 0.5)
    add("Obciążenie", "ok", text or "prawie zerowe")


def check_rows(found):
    rows = []
    for name, level, value, hint in found:
        rows.append(row((f"  {MARKS[level]:<7}", level), f"{name:<18}", (value, "plain")))
        if hint:
            rows.append(row((" " * 27 + "> " + hint, "warn")))
    return rows


def plus_seconds(value, seconds):
    moment = parse(value)
    return datetime.fromtimestamp(moment.timestamp() + seconds, UTC).isoformat() if moment else None


def table(headers, rows, widths):
    out = [[(h.ljust(w)[:w] + " ", "head") for h, w in zip(headers, widths, strict=False)]]
    for cells in rows:
        out.append(
            [
                (str(text).ljust(w)[:w] + " ", style)
                for (text, style), w in zip(cells, widths, strict=False)
            ]
        )
    return out


def stage(value):
    return ("OK", "ok") if value else ("--", "dim") if value is None else ("BŁĄD", "bad")


def camera_lines(snap, now, limit=None):
    """Table with the stage at which each test stopped, and advice under a failed camera."""
    cameras = snap.get("cameras") or []
    lines = []
    for camera in cameras:
        last = camera.get("last") or {}
        label, style = OUTCOMES.get(last.get("outcome"), ("Czeka na test", "dim"))
        latency = last.get("latency_ms")
        cells = [
            (f"  {camera_name(camera)}", "plain"),
            (camera.get("address"), "dim"),
            (label, style),
            *(stage(last.get(key)) for key, _label in STAGES),
            (f"{round(latency)} ms" if latency is not None else "--", "plain"),
            (ago(last.get("tested_at"), now) if last else "--", "plain"),
            (until(camera.get("next_test_at"), now), "plain"),
            (f"{camera.get('profile', '')}:{camera.get('port')}", "dim"),
        ]
        hint = camera_hint(last, camera.get("port"))
        late = camera_state(camera, now) == "late"
        if late:
            cells[2] = ("Brak testu", "warn")
        # Cameras that need attention come first; the order is otherwise the central's.
        group = [table(CAMERA_HEAD, [cells], CAMERA_WIDTH)[1]]
        if hint:
            group.append(row(("    > " + hint, "warn")))
        lines.append((hint is None and not late, group))
    lines.sort(key=lambda item: item[0])
    out = table(CAMERA_HEAD, [], CAMERA_WIDTH)
    shown = 0
    for _ok, group in lines:
        if limit is not None and len(out) + len(group) > limit - 1 and shown:
            break
        out += group
        shown += 1
    if shown < len(cameras):
        out.append(row((f"  i {len(cameras) - shown} innych (klawisz 2)", "dim")))
    return out


def camera_state(camera, now):
    """ok, bad, late (the last test is too old), untested or service. Only ok is green."""
    last = camera.get("last") or {}
    if camera_hint(last) is not None:
        return "bad"
    if last.get("outcome") is None:
        return "untested"
    tested = parse(last.get("tested_at"))
    allowed = 3 * (camera.get("interval_s") or 300) + 60
    if not tested or not -120 <= (now - tested).total_seconds() <= allowed:
        return "late"
    return "ok" if last["outcome"] == "online" else "service"


def recorder_level(recorder):
    """ok only when every channel records and the disk is known to be good."""
    if recorder_problem(recorder):
        return "bad"
    channels = recorder.get("channels") or 0
    complete = (
        recorder.get("state") == "ok"
        and not recorder.get("unread")
        and recorder.get("disk_ok") is True
        and channels
        and recorder.get("recording") == channels
        and (recorder.get("playback") or {}).get("outcome") in (None, "ok")
    )
    return "ok" if complete else "dim"


def recording_level(recorder):
    if recorder.get("recording") == recorder.get("channels"):
        return "ok"
    return "bad" if recorder.get("stopped") else "dim"


def recorder_problem(recorder):
    """The fault in words, or nothing. Missing data is not a fault."""
    state = recorder.get("state")
    if state == "onvif_auth":
        return "Rejestrator odrzucił hasło. Popraw je w panelu."
    if state in {"onvif_transport", "onvif_timeout"}:
        return "Rejestrator nie odpowiada. Sprawdź zasilanie i sieć."
    if stopped := recorder.get("stopped"):
        more = f" i {len(stopped) - 3} innych" if len(stopped) > 3 else ""
        return f"Nie nagrywa: {', '.join(stopped[:3])}{more}"
    if recorder.get("disk_ok") is False:
        return "Sprawdź dysk w rejestratorze."
    if (recorder.get("playback") or {}).get("outcome") == "failed":
        return "Ostatnia próba odtworzenia nagrania się nie udała."
    return None


PLAYBACK = {
    "ok": ("udane", "ok"),
    "failed": ("nieudane", "bad"),
    "unavailable": ("niedostępne", "warn"),
    "no_recording": ("brak nagrania", "warn"),
}
RECORDER_HEAD = ("  Rejestrator", "Adres", "Nagrywa", "Dysk", "Próba odtworzenia", "Odczyt")
RECORDER_WIDTH = (24, 16, 12, 18, 27, 13)


def recorder_lines(recorders, now):
    """One row per recorder, with its fault underneath; those with a fault come first."""
    lines = table(RECORDER_HEAD, [], RECORDER_WIDTH)
    for recorder in sorted(recorders, key=lambda r: recorder_problem(r) is None):
        problem = recorder_problem(recorder)
        played = recorder.get("playback") or {}
        word, style = PLAYBACK.get(played.get("outcome"), ("jeszcze nie było", "dim"))
        reached = recorder.get("state") == "ok"
        total, good = recorder.get("channels") or 0, recorder.get("recording") or 0
        cells = [
            (f"  {recorder.get('name')}", "plain"),
            (recorder.get("address"), "plain"),
            (f"{good} z {total}", recording_level(recorder))
            if reached and total
            else ("brak danych", "dim"),
            (
                recorder.get("disk") or "brak danych",
                {True: "ok", False: "bad"}.get(recorder.get("disk_ok"), "dim"),
            )
            if reached
            else ("brak danych", "dim"),
            (word + (f", {ago(played['at'], now)}" if played else ""), style),
            (ago(recorder.get("at"), now), "plain"),
        ]
        lines.append(table(RECORDER_HEAD, [cells], RECORDER_WIDTH)[1])
        if problem:
            lines.append(row(("    > " + problem, "warn")))
    return lines


def places_of(snap, now):
    """(fine, name, cameras, recorders) of every location; those with a fault come first."""
    cameras, recorders = snap.get("cameras") or [], snap.get("recorders") or []
    out = []
    for name in {item.get("location") or "" for item in [*cameras, *recorders]}:
        mine = [c for c in cameras if (c.get("location") or "") == name]
        theirs = [r for r in recorders if (r.get("location") or "") == name]
        fine = all(camera_state(c, now) not in {"bad", "late"} for c in mine) and not any(
            recorder_problem(r) for r in theirs
        )
        out.append((fine, name, mine, theirs))
    return sorted(out, key=lambda x: (x[0], x[1]))


def place_title(name, cameras, now):
    working = sum(camera_state(c, now) == "ok" for c in cameras)
    count = f"   kamery: działa {working} z {len(cameras)}" if cameras else ""
    return row((f" {(name or 'URZĄDZENIA').upper()}", "title"), (count, "dim"))


def all_places(snap, now):
    """The whole list with every stage of every test, for the view opened with a key."""
    out = []
    for _fine, name, cameras, recorders in places_of(snap, now):
        out.append(place_title(name, cameras, now))
        out += recorder_lines(recorders, now) if recorders else []
        out += camera_lines({"cameras": cameras}, now) if cameras else []
        out.append([])
    return out


def camera_name(camera):
    return str(camera.get("name") or camera.get("address"))


def fit(text, width):
    """Exactly this many characters; a shortened text says so."""
    text = clean(text)
    return text.ljust(width) if len(text) <= width else text[: max(0, width - 1)] + "…"


def camera_cell(camera, now, width):
    last = camera.get("last") or {}
    label, style = OUTCOMES.get(last.get("outcome"), ("Czeka na test", "dim"))
    when = ago(last.get("tested_at"), now) if last else "--"
    if camera_state(camera, now) == "late":
        label, style = "Brak testu", "warn"
    name = max(10, width - 48)
    return [
        (" ● ", style),
        (fit(camera_name(camera), name) + " ", "plain"),
        (fit(camera.get("address"), 15) + " ", "dim"),
        (fit(label, 14) + " ", style),
        (fit(when, 13), "dim"),
    ]


def recorder_row(recorder, now, width):
    problem = recorder_problem(recorder)
    played = recorder.get("playback") or {}
    total, good = recorder.get("channels") or 0, recorder.get("recording") or 0
    reached = recorder.get("state") == "ok"
    facts = []
    if reached and total:
        facts += [(f"nagrywa {good} z {total}", recording_level(recorder))]
    elif reached:
        facts += [("nagrywanie nieznane", "dim")]
    elif not problem:
        facts += [("czeka na odczyt", "dim")]
    if reached and recorder.get("disk"):
        level = {True: "ok", False: "bad"}.get(recorder.get("disk_ok"), "dim")
        facts += [(f"dysk {recorder['disk']}", level)]
    if played:
        word, level = PLAYBACK.get(played.get("outcome"), ("nieznane", "dim"))
        facts += [(f"odtworzenie {word} {ago(played.get('at'), now)}", level)]
    if recorder.get("at"):
        facts += [(f"odczyt {ago(recorder['at'], now)}", "dim")]
    line = [
        (" ■ ", recorder_level(recorder)),
        (fit(recorder.get("name"), max(10, min(30, width - 48))) + " ", "plain"),
        (fit(recorder.get("address"), 15) + " ", "dim"),
    ]
    for index, fact in enumerate(facts):
        line += [("  ", "dim"), fact] if index else [fact]
    return line


def place_lines(snap, now, width):
    """Every location: its recorders, cameras with a fault and their advice, then the others."""
    out = []
    columns = 2 if width >= 130 else 1
    cell = width // columns
    for _fine, name, cameras, recorders in places_of(snap, now):
        out.append(("head", place_title(name, cameras, now)))
        for recorder in sorted(recorders, key=lambda r: recorder_problem(r) is None):
            out.append(("row", recorder_row(recorder, now, width)))
            if problem := recorder_problem(recorder):
                out.append(("more", row(("     > " + problem, "warn"))))
        healthy = []
        for camera in cameras:
            hint = camera_hint(camera.get("last") or {}, camera.get("port"))
            if hint:
                out.append(("row", camera_cell(camera, now, cell)))
                out.append(("more", row(("     > " + hint, "warn"))))
            else:
                healthy.append(camera)
        height = -(-len(healthy) // columns)
        for index in range(height):  # read down the first column, then down the second
            line = []
            for camera in healthy[index::height]:
                line += camera_cell(camera, now, cell)
            out.append(("row", line))
    return out


def page_of(lines, room, now):
    """The part of a long list to show now. There is usually no keyboard, so pages turn alone."""
    if len(lines) <= room:
        return [line for _kind, line in lines]
    if room < 3:
        return [line for kind, line in lines if kind == "head"][:room]
    pages, title = [[]], None
    for index, (kind, line) in enumerate(lines):
        title = line if kind == "head" else title
        follows = index + 1 < len(lines) and lines[index + 1][0] == "more"
        need = 2 if kind == "head" or follows else 1
        if pages[-1] and len(pages[-1]) + need > room - 1:
            pages.append([] if kind == "head" else [[*title[:1], (" (dalej)", "dim")]])
        pages[-1].append(line)
    turn = int(now.timestamp())
    number = turn // PAGE_S % len(pages)
    left = PAGE_S - turn % PAGE_S
    shown = pages[number][: room - 1]
    note = f"   strona {number + 1} z {len(pages)}, następna za {left} s"
    return [*shown, *[[]] * (room - 1 - len(shown)), row((note, "dim"))]


PAGE_S = 12


CAMERA_HEAD = (
    "  Kamera",
    "Adres",
    "Wynik",
    *(label for _key, label in STAGES),
    "Czas",
    "Ostatni test",
    "Następny",
    "Typ",
)
CAMERA_WIDTH = (26, 16, 15, 5, 5, 5, 5, 8, 13, 10, 12)


def batch_rows(snap, now, limit):
    rows = []
    for batch in (snap.get("batches") or [])[:limit]:
        state = batch.get("state")
        if state == "acknowledged":
            rejected = batch.get("rejected") or 0
            text, style = (
                (f"Przyjęta, odrzucono {rejected}", "warn")
                if rejected
                else ("Przyjęta przez centralę", "ok")
            )
        elif state == "failed":
            text, style = (f"Nieudana, ponowię ({batch.get('error')})", "bad")
        else:
            text, style = ("Wysyłana...", "warn")
        ms = batch.get("ms")
        rows.append(
            [
                (f"  {clock(batch.get('sent_at'), now)}", "plain"),
                (batch.get("count"), "plain"),
                (text, style),
                (f"{ms} ms" if ms is not None else "--", "plain"),
                (batch.get("batch", "--"), "dim"),
            ]
        )
    return rows


BATCH_HEAD = ("  Wysłano", "Wyniki", "Odpowiedź centrali", "Czas", "Numer")
BATCH_WIDTH = (11, 7, 36, 9, 9)


def system_line(snap, host, now):
    identity, version = snap.get("identity") or {}, snap.get("agent_version")
    # The version first: the line is cut to the screen width from the right.
    return (
        f" IT-BLUE CCTV {version or '--'}   {now.astimezone():%d.%m.%Y %H:%M:%S}"
        f"   {host.get('hostname', '--')}  {identity.get('lan_ip') or 'brak adresu'}"
        f"  działa od {span(host.get('uptime_s'))}"
    )


BIG = {  # each sign is 5 rows high; '#' is a filled cell
    "0": "### # # # # # # ###",
    "1": " #  ##   #   #  ###",
    "2": "###   # ### #   ###",
    "3": "###   # ###   # ###",
    "4": "# # # # ###   #   #",
    "5": "### #   ###   # ###",
    "6": "### #   ### # # ###",
    "7": "###   #   #   #   #",
    "8": "### # # ### # # ###",
    "9": "### # # ###   # ###",
    "A": "### # # ### # # # #",
    "B": "##  # # ##  # # ## ",
    "C": "### #   #   #   ###",
    "D": "##  # # # # # # ## ",
    "E": "### #   ##  #   ###",
    "F": "### #   ##  #   #  ",
    "/": "  #   #  #  #   #  ",
    "-": "        ###        ",
}


def big(text, style):
    """Digits made of filled cells, readable from the other end of a room: five rows."""
    rows = [[] for _ in range(5)]
    for place, sign in enumerate(text):
        shape = BIG[sign].ljust(19)
        for index, line in enumerate(rows):
            for mark in shape[index * 4 : index * 4 + 3]:
                line.append(("  ", style + "bar") if mark == "#" else ("  ", "plain"))
            if place < len(text) - 1:
                line.append((" ", "plain"))
    return rows


def big_width(text):
    return 7 * len(text) - 1


def tile(title, number, style, caption, width):
    """A framed box: a name, one large number and a line that explains it."""
    inner = width - 2
    if big_width(number) > inner - 2:  # what does not fit as a picture is said in words
        first, _, rest = number.partition("/")
        number, caption = first, f"z {rest}, {caption}" if rest else caption
    if big_width(number) > inner - 2:
        number, caption = "-", f"{number} {caption}"
    out = [
        [("┌─", "frame"), (f" {title} ", "title"), ("─" * (inner - len(title) - 3) + "┐", "frame")]
    ]
    for line in big(number, style):
        used = big_width(number) + 2
        out.append([("│  ", "frame"), *line, (" " * (inner - used), "plain"), ("│", "frame")])
    out.append([("│ ", "frame"), (fit(caption, inner - 1), "plain"), ("│", "frame")])
    out.append([("└" + "─" * inner + "┘", "frame")])
    return out


def tiles(snap, host, now, found, width):
    """Cameras, recorders, the central and the probe itself side by side."""
    levels = {name: level for name, level, _value, _hint in found}

    def style(name):
        level = levels.get(name)
        return level if level in {"ok", "warn", "bad"} else "info"

    cameras, recorders = snap.get("cameras") or [], snap.get("recorders") or []
    central = snap.get("central") or {}
    each = (width - 3) // 4
    states = [camera_state(c, now) for c in cameras]
    working, failed, late = states.count("ok"), states.count("bad"), states.count("late")
    waiting, service = states.count("untested"), states.count("service")
    say = "wszystkie działają"
    if not cameras:
        say = "brak kamer"
    elif failed:
        say = f"z problemem: {failed}"
    elif late:
        say = f"bez aktualnego testu: {late}"
    elif waiting:
        say = f"czeka na test: {waiting}"
    elif service:
        say = f"w serwisie: {service}"
    channels = sum(r.get("channels") or 0 for r in recorders)
    recording = sum(r.get("recording") or 0 for r in recorders)
    if not recorders:
        about = "brak odczytu rejestratora"
    elif not channels:
        about = "brak danych o kanałach"
    else:
        about = "kanałów nagrywa"
        if any(r.get("disk_ok") is False for r in recorders):
            about += ", sprawdź dysk"
        elif all(recorder_level(r) == "ok" for r in recorders):
            about += ", dysk sprawny"
        elif not any(recorder_problem(r) for r in recorders):
            about += ", dane niepełne"
    link = "-" if central.get("failures") else central.get("rtt_ms")
    reply = "brak łączności" if central.get("failures") else "ms opóźnienia, połączona"
    temperature = host.get("temp")
    load = [
        f"{label} {host[key]:.0f}%"
        for key, label in (("cpu", "procesor"), ("ram", "pamięć"))
        if host.get(key) is not None
    ]
    boxes = [
        tile(
            "KAMERY",
            f"{working}/{len(cameras)}" if cameras else "-",
            style("Kamery"),
            say,
            each,
        ),
        tile(
            "NAGRYWANIE",
            f"{recording}/{channels}" if channels else "-",
            style("Rejestratory"),
            about,
            each,
        ),
        tile(
            "CENTRALA",
            link if isinstance(link, str) else "-" if link is None else f"{link:.0f}",
            style("Centrala"),
            reply if link is not None else "połączona, brak pomiaru",
            each,
        ),
        tile(
            "TEMPERATURA SONDY",
            "-" if temperature is None else f"{temperature:.0f}",
            "info" if temperature is None else style("Urządzenie"),
            ", ".join(["°C", *load]),
            each,
        ),
    ]
    out = []
    for parts in zip(*boxes, strict=True):
        line = []
        for index, part in enumerate(parts):
            line += ([(" ", "plain")] if index else []) + part
        out.append(line)
    return out


def headline(title, style, detail, width, tall):
    """The state as a coloured strip across the whole screen."""
    strip = {"info": "infobar", "ok": "okbar", "warn": "warnbar", "bad": "badbar"}.get(style, "bar")
    room = width - len(title) - 6
    text = "  " + title + "    " + fit(detail, room).rjust(room)
    text = [(fit("  " + title + "    " + detail, width), strip)] if room < 10 else [(text, strip)]
    blank = [(" " * width, strip)]
    return [blank, text, blank] if tall else [text]


def problem_lines(found):
    out = []
    for name, level, value, hint in found:
        if level in {"warn", "bad"}:
            out.append(row((" ● ", level), (f"{name}: ", "title"), (value, "plain")))
            if hint:
                out.append(row(("     > " + hint, "warn")))
    return [row((" DO SPRAWDZENIA", "title")), *out, []] if out else []


QUIET = {"Agent", "Kamery", "Rejestratory", "Centrala", "Urządzenie"}  # shown larger above


def own_state(found, width):
    """What is fine about the probe itself, briefly, in two columns."""
    good = [x for x in found if x[1] in {"ok", "dim"} and x[0] not in QUIET]
    columns = 2 if width >= 120 else 1
    cell, height = width // columns, -(-len(good) // columns)
    out = []
    for index in range(height):
        line = []
        for name, level, value, _hint in good[index::height]:
            line += [(" ● ", level), (fit(name, 17), "dim"), (fit(value, cell - 21) + " ", "plain")]
        out.append(line)
    return [row((" SONDA", "title")), *out] if out else []


def event_lines(snap, limit):
    events = list(reversed(snap.get("events") or []))
    return [
        row((" ZDARZENIA (od najnowszych)", "title")),
        *(
            [_event(e) for e in events[: max(0, limit - 1)]]
            or [row(("  Brak ostrzeżeń od uruchomienia programu.", "dim"))]
        ),
    ]


def merged(line):
    """Neighbours of one style as one piece: less to draw and to send."""
    out = []
    for text, style in line:
        if out and out[-1][1] == style:
            out[-1] = (out[-1][0] + text, style)
        else:
            out.append((text, style))
    return out


def main_view(snap, host, now, width, room):
    found = checks(snap, host, now)
    (title, style), detail = banner(snap, now, found)
    wide, tall = width >= 100, room >= 34
    lines = headline(title, style, detail, width, tall)
    if snap.get("agent") == "starting":
        return lines
    if snap.get("agent") != "running" or snap.get("phase") != "working":
        code = str((snap.get("waiting") or {}).get("code") or "").upper()
        if code and tall and wide and set(code) <= set(BIG):
            lines += [[], row((" KOD PORÓWNANIA", "title")), []]
            lines += [[("  ", "plain"), *line] for line in big(code, "ok")]
        lines += [[], *check_rows(found)]
        left = room - len(lines)
        return lines + ([[], *event_lines(snap, left - 1)] if left >= 4 else [])
    if wide and tall:
        lines += [[], *tiles(snap, host, now, found, width)]
    trouble, own = problem_lines(found), own_state(found, width)
    places = place_lines(snap, now, width)
    if tall:
        lines.append([])
    left = room - len(lines)
    # Devices must not disappear under a long list of other matters.
    allowed = max(3, left - min(len(places), max(3, left // 2)))
    if len(trouble) > allowed and not trouble[-1]:
        trouble = trouble[:-1]
    if len(trouble) > allowed:
        rest = sum(line[0][0] == " ● " for line in trouble[allowed - 1 :] if line)
        trouble = [*trouble[: allowed - 1], row((f"   i {rest} innych spraw", "warn"))]
    lines += trouble
    left = room - len(lines)
    if places:
        below = len(own) + 1 if left - len(own) - 1 >= min(len(places), 6) else 0
        if not tall and len(places) > left - below:
            below = 0  # on a small screen the cameras are worth more
        shown = page_of(places, left - below, now)
        lines += shown
    left = room - len(lines)
    if own and left > len(own):
        lines += [[], *own]
    left = room - len(lines)
    if left >= 4:
        lines += [[], *event_lines(snap, left - 1)]
    return lines


def build(snap, host, now, width, height, view="main", check=None):
    """Return a list of rows for a screen of the given size."""
    room = max(1, height - 2)  # the two bottom rows are the system line and the keys
    if view == "main":
        return [merged(line) for line in main_view(snap, host, now, width, room)[:room]]
    (title, style), detail = banner(snap, now, checks(snap, host, now))
    lines = [*headline(title, style, detail, width, False), []]
    if view == "cameras":
        lines += (
            all_places(snap, now)
            if snap.get("cameras") or snap.get("recorders")
            else [row((" Brak przydzielonych kamer.", "dim"))]
        )
    elif view == "log":
        lines += event_lines(snap, room)
        rows = batch_rows(snap, now, 20)
        lines[2:2] = [
            row((" OSTATNIE PACZKI Z WYNIKAMI", "title")),
            *(
                table(BATCH_HEAD, rows[:8], BATCH_WIDTH)
                if rows
                else [row(("  Jeszcze nic nie wysłano.", "dim"))]
            ),
            [],
        ]
    else:
        identity = snap.get("identity") or {}
        lines += [
            row((" Nazwa: ", "dim"), host.get("hostname", "--")),
            row((" Adres IP: ", "dim"), str(identity.get("lan_ip") or "--")),
            row((" Adres MAC: ", "dim"), ", ".join(identity.get("macs") or []) or "--"),
            row(
                (" Centrala: ", "dim"),
                f"{identity.get('central_host', '--')}:{identity.get('central_port', '--')}",
            ),
            row((" Odcisk klucza: ", "dim"), str(identity.get("fingerprint") or "--")[:32]),
            row((" Łącze: ", "dim"), link_text(snap.get("central") or {})),
            row(
                (" Certyfikat do: ", "dim"),
                str((snap.get("certificate") or {}).get("not_after", "--")),
            ),
            [],
            row((" Naciśnij c, aby sprawdzić połączenia z centralą i kamerami.", "dim")),
        ]
        for label, address, port, ok, detail in check or []:
            lines.append(
                row(
                    (f" {label:<22} {address}:{port:<6} ", "plain"),
                    ("odpowiada, " + f"{detail} ms", "ok")
                    if ok
                    else (f"brak odpowiedzi ({detail})", "bad"),
                )
            )
    return lines[:room]


def link_text(central):
    rtt, offset = central.get("rtt_ms"), central.get("clock_offset_ms")
    if rtt is None:
        return "brak pomiaru"
    drift = "" if offset is None else f", różnica zegara {offset:+.0f} ms"
    return f"opóźnienie {rtt:.0f} ms{drift}"


def _event(event):
    style = {"WARNING": "warn", "ERROR": "bad"}.get(event.get("level"), "plain")
    stamp = parse(event.get("at"))
    return row(
        (f"  {stamp.astimezone():%d.%m %H:%M:%S}  " if stamp else "  --  ", "dim"),
        (str(event.get("text", "")), style),
    )


def picture(snap, host, now, width=160, height=45):
    """The same main view for the panel: lines of [text, style], without the key hints."""
    lines = build(snap, host, now, width, height)
    lines += [[], row((fit(system_line(snap, host, now), width), "bar"))]
    out = []
    for segments in lines:
        left, cells = width, []
        for text, style in segments:
            text = clean(text)[:left]
            left -= len(text)
            if text:
                cells.append([text, style])
        out.append(cells)
    return out


def footer(view, kiosk):
    keys = "  ".join(f"{i + 1} {VIEW_NAMES[v]}" for i, v in enumerate(VIEWS))
    return f" {keys}  c test połączeń" + ("" if kiosk else "  q wyjście")


def render_text(snap, host, now, width, height, view="main", check=None, ascii_only=True):
    """Plain-text screenshot, used by tests and for a quick look without a terminal."""
    out = []
    for segments in build(snap, host, now, width, height, view, check):
        # The large digits are coloured spaces, which plain text would lose.
        text = "".join(
            "#" * len(t) if t.isspace() and s.endswith("bar") and len(t) < width else t
            for t, s in segments
        )
        out.append((ascii_text(text) if ascii_only else text)[:width])
    out += [system_line(snap, host, now)[:width], footer(view, False)[:width]]
    out = [ascii_text(line) if ascii_only else line for line in out]
    return "\n".join(clean(line) for line in out)


# ---------------------------------------------------------------- terminal
def safe_read(host):
    try:
        return host.read()
    except (OSError, ValueError, KeyError):
        return {}


# The 16 colours of the Linux console, the same as in the panel (app/static/css/tokens.css).
CONSOLE = (
    "171b21 ef6b6b 4cc878 eab84e 253747 465465 aed8f3 e8ecf1 "
    "a0aab9 ef6b6b 4cc878 eab84e 5aa7d6 465465 aed8f3 ffffff"
).split()


def paint_console():
    os.write(1, "".join(f"\033]P{i:X}{color}" for i, color in enumerate(CONSOLE)).encode())


def repaint_after(host):
    """Seconds between full repaints: often after power on, then rarely, as it can flicker."""
    uptime = host.get("uptime_s")
    return 10 if uptime is None or uptime < 300 else 60


def run(screen, args):
    import curses

    curses.curs_set(0)
    curses.use_default_colors()
    styles = {
        "ok": (curses.COLOR_GREEN, -1),
        "warn": (curses.COLOR_YELLOW, -1),
        "bad": (curses.COLOR_RED, -1),
        "title": (curses.COLOR_CYAN, -1),
        "head": (curses.COLOR_CYAN, -1),
        "bar": (curses.COLOR_WHITE, curses.COLOR_BLUE),
        "infobar": (curses.COLOR_BLACK, curses.COLOR_CYAN),
        "okbar": (curses.COLOR_BLACK, curses.COLOR_GREEN),
        "warnbar": (curses.COLOR_BLACK, curses.COLOR_YELLOW),
        "badbar": (curses.COLOR_BLACK, curses.COLOR_RED),
    }
    attrs = {"plain": curses.A_NORMAL, "dim": curses.A_DIM, "frame": curses.A_DIM}
    if args.kiosk and os.environ.get("TERM") == "linux":
        paint_console()
        # Bold black is the muted grey of the palette above.
        styles |= {"dim": (curses.COLOR_BLACK, -1), "frame": (curses.COLOR_MAGENTA, -1)}
    for number, (name, colors) in enumerate(styles.items(), start=1):
        curses.init_pair(number, *colors)
        strong = name in {"ok", "warn", "bad", "title", "dim"}
        attrs[name] = curses.color_pair(number) | (curses.A_BOLD if strong else 0)
    screen.timeout(1000)
    host, view, check, running = Host(), "main", [], []
    ascii_only = args.ascii
    info = safe_read(host)
    refreshed = painted = 0.0
    while True:
        if time.monotonic() - refreshed >= 2:
            info, refreshed = safe_read(host), time.monotonic()
        height, width = screen.getmaxyx()
        snap = settle(load_snapshot(args.status), info)
        try:
            lines = build(snap, info, datetime.now(UTC), width, height, view, check)
            bottom = clean(system_line(snap, info, datetime.now(UTC)))
        except Exception as exc:  # noqa: BLE001 - a odd snapshot must not blank the monitor
            lines = [row((f" Błąd odczytu stanu ({type(exc).__name__}). Ponawiam.", "bad"))]
            bottom = ""
        screen.erase()
        for y, segments in enumerate(lines[: height - 2]):
            x = 0
            for text, style in segments:
                text = ascii_text(text) if ascii_only else clean(text)
                try:
                    screen.addnstr(y, x, text, max(0, width - x - 1), attrs.get(style, 0))
                except curses.error:
                    pass
                x += len(text)
        try:
            screen.addnstr(height - 2, 0, fit(bottom, width), width - 1, attrs["bar"])
            screen.addnstr(height - 1, 0, footer(view, args.kiosk), width - 1, attrs["head"])
        except curses.error:
            pass
        # The system also writes on this console, mostly while starting. Paint over it all.
        if args.kiosk and time.monotonic() - painted >= repaint_after(info):
            screen.clearok(True)
            painted = time.monotonic()
        screen.refresh()
        key = screen.getch()
        if key in (ord("q"), ord("Q")) and not args.kiosk:
            return
        if ord("1") <= key <= ord("4"):
            view = VIEWS[key - ord("1")]
        if key in (ord("c"), ord("C")) and not running:
            check.clear()
            view = "network"
            try:
                targets = probe_targets(snap)
            except (AttributeError, TypeError):
                targets = []
            worker = threading.Thread(target=connection_check, args=(targets, check), daemon=True)
            running.append(worker)
            worker.start()
        if running and not running[0].is_alive():
            running.clear()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--status", default=STATUS)
    parser.add_argument(
        "--kiosk", action="store_true", help="bez klawisza wyjscia (ekran na konsoli)"
    )
    parser.add_argument("--ascii", action="store_true", help="bez polskich znakow")
    parser.add_argument("--once", action="store_true", help="wypisz jeden ekran tekstem i zakoncz")
    args = parser.parse_args(argv)
    if args.once:
        size = os.get_terminal_size() if os.isatty(1) else os.terminal_size((100, 40))
        print(
            render_text(
                load_snapshot(args.status),
                Host().read(),
                datetime.now(UTC),
                size.columns,
                size.lines,
            )
        )
        return 0
    if args.kiosk:  # console: never blank the screen and never power the monitor down
        os.write(1, b"\033[9;0]\033[14;0]")
    import curses

    curses.wrapper(run, args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
