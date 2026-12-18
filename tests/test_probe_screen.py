import json
import os
import threading
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx

from agent import screen, status
from agent.main import Probe
from agent.probe_v2 import CertificateProbe
from tests.test_agent import make_probe

NOW = datetime(2026, 12, 13, 12, 0, 0, tzinfo=UTC)


def at(seconds):
    return (NOW + timedelta(seconds=seconds)).isoformat(timespec="seconds")


def snapshot(**changes):
    data = {
        "agent": "running",
        "phase": "working",
        "agent_version": "0.6.0",
        "identity": {
            "lan_ip": "192.0.2.157",
            "macs": ["02:00:00:d5:c7:56"],
            "central_host": "192.0.2.4",
            "central_port": 19443,
            "enrollment_port": 18443,
        },
        "central": {"last_ok_at": at(-20), "failures": 0, "last_error": None},
        "assignment": {"state": "active"},
        "certificate": {"days_left": 300, "not_after": at(86400 * 300)},
        "clock_ok": True,
        "health": {"queue_pending": 3, "queue_rejected": 1},
        "cameras": [
            {
                "id": "6f1c2a90",
                "address": "192.0.2.50",
                "port": 554,
                "profile": "onvif",
                "next_test_at": at(140),
                "last": {"tested_at": at(-160), "outcome": "online", "latency_ms": 7},
            },
            {"id": "b7d0e211", "address": "192.0.2.51", "port": 554, "profile": "rtsp"},
        ],
        "batches": [
            {
                "batch": "9f3a1c20",
                "sent_at": at(-4),
                "count": 2,
                "state": "acknowledged",
                "ms": 182,
                "accepted": 2,
                "rejected": 0,
            },
            {
                "batch": "1b7e55aa",
                "sent_at": at(-300),
                "count": 2,
                "state": "failed",
                "error": "ConnectError",
            },
            {
                "batch": "c04d9e11",
                "sent_at": at(-600),
                "count": 1,
                "state": "acknowledged",
                "ms": 150,
                "accepted": 0,
                "rejected": 1,
            },
        ],
        "events": [
            {"at": at(-60), "level": "WARNING", "text": "Heartbeat nieudany (ConnectError)."}
        ],
    }
    data.update(changes)
    return data


def well(**changes):
    """Everything known and good."""
    data = snapshot(health={"queue_pending": 0, "queue_rejected": 0})
    data["cameras"][1]["last"] = {"tested_at": at(-30), "outcome": "online"}
    return data | changes


HOST = {
    "hostname": "raspberrypi",
    "cpu": 7.0,
    "ram": 21.0,
    "temp": 48.0,
    "disk_gb": 22.3,
    "uptime_s": 90000,
    "route": ("wlan0", "192.0.2.1"),
    "wifi": {"interface": "wlan0", "level_dbm": -52},
}


def text(snap, view="main", height=50, width=110, check=None):
    return screen.render_text(snap, HOST, NOW, width, height, view, check)


def test_main_screen_says_the_state_first_and_only_then_the_details():
    out = text(snapshot()).splitlines()
    assert "DO SPRAWDZENIA: 1" in "".join(out[:3])
    out = "\n".join(out)
    assert "centrala odrzucila 1" in out and "192.0.2.50" in out
    assert "Dziala" in out and "Czeka na test" in out
    healthy = text(well())
    assert "WSZYSTKO DZIALA" in healthy and "DO SPRAWDZENIA" not in healthy
    log = text(snapshot(), "log")
    assert "Przyjeta przez centrale" in log and "182 ms" in log
    assert "Nieudana, ponowie (ConnectError)" in log and "Przyjeta, odrzucono 1" in log


def test_screen_names_the_failed_camera_and_says_what_to_do():
    snap = snapshot()
    snap["cameras"][1] |= {
        "name": "Wjazd",
        "last": {"tested_at": at(-9), "outcome": "offline", "ping_ok": True, "tcp_rtsp_ok": False},
    }
    snap["central"] = {"failures": 3, "last_error": "HTTP 502", "waits": False}
    lines = text(snap, width=140).splitlines()
    assert "problem: 1 z 2 (Wjazd)" in "\n".join(lines)
    failed = next(i for i, line in enumerate(lines) if line.startswith(" * Wjazd"))
    healthy = next(i for i, line in enumerate(lines) if line.startswith(" * 192.0.2.50"))
    assert failed < healthy and "port 554 nie odpowiada" in lines[failed + 1]
    out = "\n".join(lines)
    assert "brama dziala, ale centrala za nia nie (HTTP 502), nieudane proby: 3" in out
    weak = {**HOST, "undervoltage": True, "route": None}
    out = screen.render_text(snapshot(), weak, NOW, 140, 50)
    assert "za slabe zasilanie" in out and "brak polaczenia z siecia" in out


def test_many_cameras_turn_pages_without_a_keyboard():
    snap = snapshot()
    snap["cameras"] = [{**snap["cameras"][0], "address": f"10.0.0.{n}"} for n in range(90)]
    seen = set()
    for turn in range(12):
        now = NOW + timedelta(seconds=turn * screen.PAGE_S)
        rows = screen.build(snap, HOST, now, 160, 45)
        shown = "\n".join("".join(t for t, _ in line) for line in rows)
        assert "strona" in shown and len(rows) <= 43
        seen |= {n for n in range(90) if f"10.0.0.{n} " in shown}
    assert seen == set(range(90))
    assert all(f"10.0.0.{n} " in text(snap, "cameras", height=120) for n in range(90))


def test_every_size_fits_and_every_row_is_a_known_style():
    from app.kernel.probe_screen import ScreenPicture

    snap = snapshot(recorders=[recorder(stopped=["Hala"], recording=1)])
    snap["cameras"] = [
        {**snap["cameras"][n % 2], "address": f"10.0.0.{n}", "name": "Długa nazwa kamery " * 4}
        for n in range(40)
    ]
    snaps = [snap, {"agent": "missing"}, {"agent": "starting"}]
    snaps.append(snapshot(phase="waiting", waiting={"code": "A1B2C3D4"}))
    for one in snaps:
        for width in (60, 80, 99, 100, 130, 160, 240):
            for height in (5, 12, 24, 35, 36, 45, 60):
                rows = screen.build(one, HOST, NOW, width, height)
                assert len(rows) <= max(1, height - 2)
        ScreenPicture(lines=screen.picture(one, HOST, NOW))
    for line in screen.build(snap, HOST, NOW, 160, 45):
        assert sum(len(t) for t, _ in line) <= 175


def test_start_of_the_device_is_not_a_fault():
    assert screen.repaint_after({"uptime_s": 20}) == 10 and screen.repaint_after({}) == 10
    assert screen.repaint_after({"uptime_s": 900}) == 60
    assert screen.settle({"agent": "missing"}, {"uptime_s": 20}) == {"agent": "starting"}
    assert screen.settle({"agent": "missing"}, {"uptime_s": 900}) == {"agent": "missing"}
    assert screen.settle({"agent": "missing"}, {}) == {"agent": "missing"}
    assert "URUCHAMIANIE" in text({"agent": "starting"})


def test_each_state_has_one_readable_headline():
    cases = {
        "AGENT NIE DZIALA": {"agent": "missing"},
        "CZEKA NA DODANIE": {"phase": "waiting", "waiting": {"code": "A1B2C3D4"}},
        "USUNIETA W CENTRALI": {"phase": "removed"},
        "BRAK LACZNOSCI Z CENTRALA": {"central": {"failures": 2, "last_error": "ConnectError"}},
        "CERTYFIKAT WYGASL": {"certificate": {"days_left": -1}},
        "ZEGAR ROZSTROJONY": {"clock_ok": False},
        "BEZ LOKALIZACJI": {"assignment": {"state": "unassigned"}},
    }
    for headline, change in cases.items():
        assert headline in text(snapshot(**change)), headline
    assert "A1B2C3D4" in text(snapshot(phase="waiting", waiting={"code": "A1B2C3D4"}))


def test_waiting_and_stopped_screens_hide_camera_and_packet_tables():
    out = text(snapshot(phase="waiting", waiting={"code": "X"}))
    assert "OSTATNIE PACZKI" not in out
    assert "OSTATNIE PACZKI" not in text({"agent": "missing"})


def test_screen_fits_small_displays_and_is_ascii_for_the_linux_console():
    out = text(snapshot(), height=12, width=60)
    assert len(out.splitlines()) <= 12
    assert all(len(line) <= 60 for line in out.splitlines())
    assert screen.ascii_text("Łączność ● żółć →") == "Lacznosc * zolc >"
    assert all(ord(char) < 128 for char in text(snapshot()))


def test_other_views():
    assert "192.0.2.51" in text(snapshot(), "cameras")
    assert "Heartbeat nieudany" in text(snapshot(), "log")
    network = text(snapshot(), "network", check=[("Centrala (praca)", "192.0.2.4", 19443, True, 3)])
    assert "02:00:00:d5:c7:56" in network and "odpowiada" in network


def test_connection_check_targets_only_what_the_agent_reported():
    snap = snapshot()
    snap["cameras"].append({"id": "x", "address": "10.0.0.9", "port": 99999})
    found = screen.probe_targets(snap)
    assert ("Centrala (praca)", "192.0.2.4", 19443) in found
    assert all(port < 65536 for _l, _h, port in found)
    assert {h for _l, h, _p in found} == {"192.0.2.4", "192.0.2.50", "192.0.2.51"}


def test_stale_and_missing_snapshots(tmp_path):
    path = tmp_path / "status.json"
    assert screen.load_snapshot(path) == {"agent": "missing"}
    path.write_text(json.dumps({"phase": "working"}))
    assert screen.load_snapshot(path)["agent"] == "running"
    old = path.stat().st_mtime - screen.STALE_AFTER - 5
    os.utime(path, (old, old))
    assert screen.load_snapshot(path)["agent"] == "stale"
    path.write_text("{not json")
    assert screen.load_snapshot(path) == {"agent": "missing"}


def test_snapshot_lists_chosen_fields_and_never_secrets():
    secret = "haslo-kamery-123"
    task = {
        "id": "11111111-2222-3333-4444-555555555555",
        "ip_address": "192.0.2.50",
        "rtsp_port": 554,
        "rtsp_path": "/user:" + secret,
        "camera_profile": "rtsp",
        "username": "admin",
        "password": secret,
        "interval_s": 300,
        "policy_starts_at": (NOW - timedelta(days=1)).isoformat(),
    }
    fake = SimpleNamespace(
        lock=threading.Lock(),
        tasks=[task],
        assignment="a",
        assignment_state="active",
        last_results={task["id"]: {"tested_at": "t", "outcome": "online", "latency_ms": 4}},
        certificate=SimpleNamespace(not_valid_after_utc=datetime.now(UTC) + timedelta(days=100)),
        last_ok_at="x",
        last_error=None,
        failures=0,
        waits=True,
        cycle_duration_s=1.0,
        clock_ok=True,
        batches=[],
        quick_interval_s=10,
        screen_recorders=list,
        recorders_told=True,
        state=SimpleNamespace(
            count=lambda: 0,
            rejected_count=lambda: 0,
            rejected_reasons=dict,
            usage=lambda *_: [],
        ),
        link_report=lambda: {"rtt_ms": 12.0, "clock_offset_ms": -3.0},
    )
    dumped = json.dumps(CertificateProbe.status_snapshot(fake))
    assert secret not in dumped and "admin" not in dumped and "rtsp_path" not in dumped
    assert "192.0.2.50" in dumped and "next_test_at" in dumped


def test_publisher_writes_atomically_with_limited_permissions(tmp_path):
    publisher = status.Publisher(tmp_path, identity=lambda: {"hostname": "x"})
    publisher.write()
    data = json.loads((tmp_path / "status.json").read_text())
    assert data["schema"] == 1 and data["identity"] == {"hostname": "x"}
    assert not (tmp_path / "status.json.tmp").exists()
    if os.name == "posix":
        assert (tmp_path / "status.json").stat().st_mode & 0o777 == 0o640


def test_agent_remembers_sent_batches_and_what_the_central_answered(tmp_path):
    probe = make_probe(tmp_path)
    ids = [str(uuid.uuid4()) for _ in range(3)]
    for item in ids:
        probe.state.add({"result_id": item, "outcome": "unknown"})

    def answer(request):
        body = json.loads(request.content)
        decisions = [
            {"result_id": r["result_id"], "status": s}
            for r, s in zip(body["results"], ("accepted", "duplicate", "rejected"), strict=True)
        ]
        return httpx.Response(200, json={"batch_id": body["batch_id"], "decisions": decisions})

    probe.client.close()
    probe.client = httpx.Client(base_url="https://test/", transport=httpx.MockTransport(answer))
    probe.flush()
    first = probe.batches[0]
    assert (first["state"], first["count"], first["accepted"], first["rejected"]) == (
        "acknowledged",
        3,
        2,
        1,
    )
    assert first["ms"] is not None and len(first["batch"]) == 8
    probe.state.add({"result_id": str(uuid.uuid4()), "outcome": "unknown"})
    probe.client.close()
    probe.client = httpx.Client(
        base_url="https://test/", transport=httpx.MockTransport(lambda _: httpx.Response(503))
    )
    try:
        probe.flush()
    except httpx.HTTPStatusError:
        pass
    assert probe.batches[0]["state"] == "failed" and probe.batches[0]["error"] == "HTTP 503"
    assert probe.failures == 1 and probe.last_error == "HTTP 503"
    probe.client.close()
    probe.state.close()


def test_control_characters_from_the_network_never_reach_the_terminal():
    hostile = snapshot(
        events=[{"at": at(-1), "level": "INFO", "text": "ok\x1b[2J\x1b]0;x\x07 koniec"}]
    )
    hostile["cameras"][0]["profile"] = "rtsp\x1b[31m"
    out = text(hostile, "log") + text(hostile)
    assert "\x1b" not in out and "\x07" not in out
    assert "koniec" in out


def test_odd_snapshot_files_do_not_break_loading(tmp_path):
    path = tmp_path / "status.json"
    for content in ("[]", "null", '"text"', "123"):
        path.write_text(content)
        assert screen.load_snapshot(path) == {"agent": "missing"}


def test_publisher_close_waits_and_a_late_write_is_harmless(tmp_path):
    publisher = status.Publisher(tmp_path, interval=0.05)
    publisher.start()
    publisher.close()
    assert not publisher.is_alive()
    publisher.write()
    assert json.loads((tmp_path / "status.json").read_text())["schema"] == 1


def test_network_view_shows_link_numbers():
    snap = snapshot()
    snap["central"] = {"rtt_ms": 38.2, "clock_offset_ms": -4.6, "failures": 0}
    out = text(snap, "network")
    assert "opoznienie 38 ms" in out and "-5 ms" in out
    assert "brak pomiaru" in text(snapshot(), "network")


def lines(snap, height=45, view="main"):
    host = {"route": ("eth0", "192.0.2.1")}
    rows = screen.build(snap, host, NOW, 130, height, view)
    assert len(rows) <= height
    return ["".join(text for text, _style in row) for row in rows]


def recorder(**changes):
    data = dict(
        name="NVR Biuro",
        location="Biuro",
        address="192.0.2.150",
        at=at(-70),
        state="ok",
        channels=2,
        recording=2,
        stopped=[],
        unread=False,
        disk_ok=True,
        disk="sprawny",
        playback={"at": at(-70), "channel": 1, "outcome": "ok"},
    )
    return data | changes


def test_recorder_has_its_own_part_of_the_screen():
    text = "\n".join(lines(snapshot(recorders=[recorder(location="")])))
    assert "NVR Biuro" in text and "nagrywa 2 z 2" in text and "udane 70 s temu" in text
    broken = recorder(location="", recording=1, stopped=["Wejście"])
    text = "\n".join(lines(snapshot(recorders=[broken])))
    assert "problem: NVR Biuro" in text and "> Nie nagrywa: Wejście" in text
    text = "\n".join(
        lines(snapshot(recorders=[recorder(location="", state="onvif_timeout", channels=0)]))
    )
    assert "Rejestrator nie odpowiada" in text and "0 z 0" not in text


def test_screen_groups_by_location_and_a_fault_comes_first():
    cameras = [
        {"id": str(n), "address": f"192.0.2.{n}", "port": 554, "location": f"Obiekt {n % 4}"}
        for n in range(1, 13)
    ]
    snap = snapshot(cameras=cameras, recorders=[recorder(stopped=["Hala"], recording=1)])
    text = "\n".join(lines(snap, 60))
    assert all(f"OBIEKT {n}" in text for n in range(4)), text
    assert text.index(" BIURO") < text.index("OBIEKT 0")
    whole = "\n".join(lines(snap, 200, "cameras"))
    assert all(camera["address"] in whole for camera in cameras)


def test_removed_or_renamed_recorder_changes_on_the_screen_at_once():
    view = {"at": datetime.now(UTC).isoformat(), "state": "ok", "name": "Stara", "location": "A"}
    agent = SimpleNamespace(
        recorder_views={"1": view, "2": dict(view)},
        known_recorders={},
        views_lock=threading.Lock(),
    )
    agent.recent_recorders = lambda: Probe.recent_recorders(agent)
    Probe.keep_recorders(agent, None)  # a central that does not say
    assert len(agent.recorder_views) == 2
    Probe.keep_recorders(agent, [{"id": "2", "name": "Nowa", "location": "B"}])
    assert [(x["name"], x["location"]) for x in agent.recorder_views.values()] == [("Nowa", "B")]
    agent.recorder_views["2"]["at"] = "2020-01-01T00:00:00+00:00"  # reading stopped long ago
    (silent,) = Probe.screen_recorders(agent)
    assert silent["name"] == "Nowa" and silent["state"] == "unread"
    assert screen.recorder_level(silent) == "dim"
    Probe.keep_recorders(agent, [])
    assert agent.recorder_views == {} and Probe.screen_recorders(agent) == []


def test_never_green_while_something_is_unknown():
    def state(**changes):
        snap = well(**changes)
        found = screen.checks(snap, HOST, NOW)
        (title, style), _ = screen.banner(snap, NOW, found)
        lines(snap)
        return title, style, found

    assert state(recorders=[recorder()])[:2] == ("WSZYSTKO DZIAŁA", "ok")
    silent = {"name": "NVR", "location": "", "address": "", "at": None, "state": "unread"}
    for one in (
        recorder(unread=True, channels=0, recording=0, disk_ok=None, disk="brak danych"),
        recorder(state="onvif_response", channels=0, recording=0, unread=True, disk_ok=None),
        recorder(channels=4, recording=1),
        recorder(disk_ok=None),
        recorder(playback={"at": at(-70), "channel": 1, "outcome": "unavailable"}),
        silent | {"unread": True},
    ):
        title, style, _ = state(recorders=[recorder(), one])
        assert (title, style) == ("DZIAŁA, NIEPEŁNE DANE", "info"), one
        picture = screen.picture(well(recorders=[one]), HOST, NOW)
        tile = [s for line in picture[4:12] for t, s in line if s.endswith("bar")]
        assert "infobar" in tile
    cameras = well()["cameras"]
    for last, style in (
        (None, "info"),
        ({"tested_at": at(-30), "outcome": "skipped_maintenance"}, "info"),
        ({"tested_at": at(-86400 * 3), "outcome": "online"}, "warn"),
        ({"tested_at": None, "outcome": "online"}, "warn"),
    ):
        title, got, found = state(cameras=[cameras[0], cameras[1] | {"last": last}])
        assert got == style and title != "WSZYSTKO DZIAŁA"
        assert "działa 2" not in str(found)
    assert state(recorders=[], recorders_told=False)[1] == "info"
    assert "Brak testu" in text(
        well(cameras=[cameras[0] | {"last": {"tested_at": at(-86400), "outcome": "online"}}]),
        "cameras",
        width=140,
    )
    offline = {"tested_at": at(-30), "outcome": "offline"}
    for height in range(8, 46):
        for width in (80, 160):
            broken = well(cameras=[c | {"last": offline} for c in cameras * 2])
            assert "i 0 innych" not in text(broken, height=height, width=width)
    assert state(central={"last_ok_at": at(-7200), "failures": 0})[1] == "warn"
    assert state(central={"last_ok_at": None, "failures": 0})[1] == "info"


def test_widest_numbers_fit_what_the_central_accepts():
    from app.kernel.probe_screen import ScreenPicture

    one = well()["cameras"][0]
    for cameras in (8, 48, 80, 100, 188):
        for channels in (8, 48, 104):
            for ms in (4.0, 104.0, 1048.0):
                snap = well(
                    cameras=[one] * cameras,
                    recorders=[recorder(channels=channels, recording=channels)],
                    central={"last_ok_at": at(-5), "failures": 0, "rtt_ms": ms},
                )
                picture = screen.picture(snap, HOST, NOW)
                ScreenPicture(lines=picture)
                whole = screen.render_text(snap, HOST, NOW, 160, 45)
                assert "###" in whole
                for width in (100, 160):
                    tiles = screen.tiles(snap, HOST, NOW, screen.checks(snap, HOST, NOW), width)
                    assert {sum(len(t) for t, _ in line) for line in tiles} == {
                        4 * ((width - 3) // 4) + 3
                    }


def test_network_watchdog_on_the_screen(tmp_path):
    def guard(**report):
        return {**HOST, "netwatch": {"written_at": at(-10), **report}}

    assert "Strażnik sieci" not in text(well())  # not installed: no line at all
    calm = screen.render_text(well(), guard(phase="ok"), NOW, 110, 50, "main", None, False)
    assert "Strażnik sieci" in calm and "czuwa" in calm and "DO SPRAWDZENIA" not in calm

    busy = guard(
        phase="restart_network",
        lost_since=at(-400),
        last_action={"step": "reconnect", "at": at(-200)},
    )
    found = {name: (level, value) for name, level, value, _ in screen.checks(well(), busy, NOW)}
    level, value = found["Strażnik sieci"]
    assert level == "warn" and "restartuje" in value and "ponowne połączenie 3 min temu" in value

    silent = {**HOST, "netwatch": {}}
    found = {n: (lv, v) for n, lv, v, _ in screen.checks(well(), silent, NOW)}
    assert found["Strażnik sieci"] == ("warn", "nie działa")

    unit = tmp_path / "unit"
    assert screen.netwatch_report(tmp_path / "report", unit) is None
    unit.write_text("x")
    assert screen.netwatch_report(tmp_path / "report", unit) == {}
    (tmp_path / "report").write_text('{"phase": "ok"}')
    assert screen.netwatch_report(tmp_path / "report", unit) == {"phase": "ok"}
    (tmp_path / "report").write_text("[1]")
    assert screen.netwatch_report(tmp_path / "report", unit) == {}
