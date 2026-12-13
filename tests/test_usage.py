"""Data usage: counted by the probe, stored once per day by the central, used for a forecast."""

import http.server
import threading
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest

from agent import usage
from agent.queue import State
from app.kernel import probe_usage
from app.kernel.models import utc_now
from tests.test_agent import make_probe

API = "/api/v1"


def beat(fleet, rows, **extra):
    body = {
        "instance_id": fleet.instance,
        "boot_id": "b",
        "sent_at": utc_now().isoformat(),
        "software_version": "0.9.0",
        "health": {"clock_ok": True},
        "usage": rows,
    }
    return fleet.client.post(f"{API}/probes/heartbeat", json=body | extra, headers=fleet.headers)


def row(day, sent, received, category="monitoring"):
    return {"day": str(day), "category": category, "sent": sent, "received": received}


def report(fleet):
    (one,) = fleet.client.get(f"{API}/probe-usage").json()
    return one


def test_totals_are_stored_once_and_never_go_down(fleet):
    today = date.today()
    answer = beat(fleet, [row(today, 700, 300), row(today, 50, 5, "preview")])
    assert answer.status_code == 200 and answer.json()["accepts_usage"] is True
    beat(fleet, [row(today, 700, 300)])  # repeated
    beat(fleet, [row(today, 600, 900)])  # late
    assert report(fleet)["days"][0] == {
        "day": str(today),
        "monitoring": 1600,
        "preview": 55,
        "network": 0,
    }


def test_odd_days_are_ignored_but_the_contact_counts(fleet):
    rows = [row("1970-01-01", 1, 1), row(date.today() + timedelta(days=9), 1, 1)]
    assert beat(fleet, rows).status_code == 200
    assert report(fleet)["days"] == []


@pytest.mark.parametrize(
    "bad", [{"sent": -1}, {"category": "other"}, {"sent": 2**60}, {"day": "x"}]
)
def test_invalid_rows_are_refused(fleet, bad):
    assert beat(fleet, [row(date.today(), 1, 1) | bad]).status_code == 422


def test_report_needs_a_session(fleet):
    fleet.client.cookies.clear()
    assert fleet.client.get(f"{API}/probe-usage").status_code == 401


def stored(day, category, total, first, last):
    return SimpleNamespace(
        day=day, category=category, sent=total, received=0, first_at=first, updated_at=last
    )


def test_forecast_follows_measured_time_not_calendar_days():
    start = datetime(2026, 12, 1, 12, tzinfo=UTC)
    rows = [
        stored(date(2026, 12, 1), "monitoring", 10_000_000, start, start + timedelta(hours=12)),
        stored(
            date(2026, 12, 2),
            "monitoring",
            10_000_000,
            start + timedelta(hours=12),
            start + timedelta(hours=24),
        ),
        stored(date(2026, 12, 2), "preview", 1_000_000_000, start, start + timedelta(hours=24)),
        stored(date(2026, 12, 2), "network", 9 * 10**12, start, start + timedelta(hours=24)),
    ]
    result = probe_usage.summary(rows, date(2026, 12, 2))
    assert result["per_day"] == {"monitoring": 20_000_000, "preview": 1_000_000_000}
    assert result["forecast"] == 30 * 1_020_000_000  # the local network is not the internet
    assert result["plan_gb"] == 40  # 30.6 GB and 30% of reserve
    assert result["month"] == 1_020_000_000


def test_days_delivered_together_are_not_one_hour():
    now = datetime(2026, 12, 9, 12, tzinfo=UTC)
    rows = [
        stored(date(2026, 12, n), "monitoring", 20_000_000, now, now + timedelta(hours=1))
        for n in range(1, 9)
    ]
    result = probe_usage.summary(rows, date(2026, 12, 9))
    assert 0.5e9 < result["forecast"] < 0.9e9 and result["plan_gb"] <= 2


def test_no_forecast_from_a_few_minutes():
    now = datetime(2026, 12, 1, 12, tzinfo=UTC)
    rows = [stored(now.date(), "monitoring", 10**9, now, now + timedelta(minutes=20))]
    result = probe_usage.summary(rows, now.date())
    assert result["forecast"] is None and result["plan_gb"] is None
    assert probe_usage.summary([], now.date())["days"] == []


# ---------------------------------------------------------------- agent
@pytest.fixture
def server():
    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self):  # noqa: N802
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.send_header("Content-Length", "5000")
            self.end_headers()
            self.wfile.write(b"x" * 5000)

        def log_message(self, *_):
            pass

    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler) as running:
        running.daemon_threads = True
        threading.Thread(target=running.serve_forever, daemon=True).start()
        yield f"http://127.0.0.1:{running.server_port}/"
        running.shutdown()


def test_every_byte_is_counted_once_under_its_category(server):
    meter = usage.Meter()
    with usage.count(httpx.Client(base_url=server, trust_env=False), meter) as client:
        client.post("a", content=b"y" * 20_000)
        usage.settle(client, usage.PREVIEW)
        first = meter.pending[usage.PREVIEW]
        assert 20_000 < first[0] < 23_000 and 5_000 < first[1] < 7_000
        usage.settle(client)
        assert usage.MONITORING not in meter.pending  # nothing new
        client.post("a", content=b"y" * 1_000)  # the same connection
    # Closing the client settles the rest.
    assert 1_000 < meter.pending[usage.MONITORING][0] < 3_000
    assert meter.pending[usage.PREVIEW] == first and not client.tap.streams


def test_kernel_counters_include_packets(monkeypatch):
    info = bytearray(256)
    info[128:136] = (1000).to_bytes(8, "little")
    info[136:140], info[140:144] = (10).to_bytes(4, "little"), (5).to_bytes(4, "little")
    info[200:208] = (9000).to_bytes(8, "little")
    monkeypatch.setattr(usage.sys, "platform", "linux")
    sock = SimpleNamespace(getsockopt=lambda *_: bytes(info))
    assert usage.tcp_totals(sock) == (9000 + 520, 1000 + 260)
    assert usage.tcp_totals(SimpleNamespace(getsockopt=lambda *_: b"short")) is None


def test_interface_counter_survives_a_reset(tmp_path, monkeypatch):
    monkeypatch.setattr(usage, "interface_totals", lambda: next(readings))
    readings = iter([(100, 100), (150, 300), (10, 20)])
    meter = usage.Meter()
    for _ in range(3):
        meter.read_interfaces()
    assert meter.pending[usage.NETWORK] == (60, 220)


def test_only_physical_interfaces_are_read(tmp_path):
    for name, physical in (("eth0", True), ("docker0", False)):
        statistics = tmp_path / name / "statistics"
        statistics.mkdir(parents=True)
        (statistics / "tx_bytes").write_text("5\n")
        (statistics / "rx_bytes").write_text("7\n")
        if physical:
            (tmp_path / name / "device").mkdir()
    assert usage.interface_totals(tmp_path) == (5, 7)


def test_daily_totals_survive_restart_and_are_reported_until_confirmed(tmp_path):
    state = State(tmp_path / "s.sqlite3")
    state.add_usage("2026-12-01", {"monitoring": (10, 5)})
    state.add_usage("2026-12-01", {"monitoring": (1, 1), "preview": (3, 0)})
    state.close()
    state = State(tmp_path / "s.sqlite3")
    rows = state.usage()
    assert {(r["category"], r["sent"], r["received"]) for r in rows} == {
        ("monitoring", 11, 6),
        ("preview", 3, 0),
    }
    state.add_usage("2026-12-01", {"preview": (1, 0)})  # meanwhile
    state.usage_reported(rows)
    assert [r["category"] for r in state.usage()] == ["preview"]
    state.add_usage("2027-03-01", {"monitoring": (1, 0)})
    assert {r["day"] for r in state.usage("1")} == {"2027-03-01"}
    state.close()


@pytest.fixture
def probe(tmp_path):
    probe = make_probe(tmp_path)
    probe.client.close()
    probe.bodies, probe.answer = [], {"commands": [], "server_time": utc_now().isoformat()}
    probe.code = 200

    def respond(request):
        if request.url.path.endswith("tasks"):
            return httpx.Response(200, json={"devices": [], "server_time": utc_now().isoformat()})
        import json

        probe.bodies.append(json.loads(request.content))
        return httpx.Response(probe.code, json=probe.answer)

    probe.client = httpx.Client(base_url="https://t/", transport=httpx.MockTransport(respond))
    probe.clock_ok = True
    probe.meter.add("monitoring", 5, 5)
    yield probe
    probe.client.close()
    probe.state.close()


def test_older_central_never_gets_the_new_field(probe):
    for _ in range(3):
        probe.heartbeat_once()
    assert not any("usage" in body for body in probe.bodies)


def test_usage_is_sent_every_ten_minutes_not_with_every_heartbeat(probe):
    probe.answer["accepts_usage"] = True
    for _ in range(4):
        probe.meter.add("monitoring", 1, 0)
        probe.heartbeat_once()
    assert ["usage" in body for body in probe.bodies] == [False, True, False, False]
    probe.usage_sent_at -= 601
    probe.heartbeat_once()
    # A computer with a real network card also reports the category "network".
    sent = {row["category"]: row["sent"] for row in probe.bodies[-1]["usage"]}
    assert sent["monitoring"] == 9


def test_refused_report_does_not_block_the_next_heartbeat(probe):
    probe.usage_wanted, probe.code = True, 422
    with pytest.raises(httpx.HTTPStatusError):
        probe.heartbeat_once()
    probe.code = 200
    probe.heartbeat_once()
    assert ["usage" in body for body in probe.bodies] == [True, False]
    assert probe.state.usage()  # still waiting to be delivered


def test_counting_failure_never_stops_the_heartbeat(probe, monkeypatch):
    monkeypatch.setattr(probe.state, "add_usage", lambda *_: 1 / 0)
    probe.heartbeat_once()
    assert len(probe.bodies) == 1 and probe.meter.pending["monitoring"] == (5, 5)


def test_unknown_day_keeps_the_totals_in_memory(probe):
    probe.clock_ok = False
    probe.save_usage()
    assert probe.state.usage("1") == [] and probe.meter.pending["monitoring"] == (5, 5)


def test_real_client_is_counted(tmp_path):
    """httpx offers no public way to do this, so an upgrade must not break it silently."""
    probe = make_probe(tmp_path)
    assert probe.client._transport._pool._network_backend is probe.client.tap
    with probe.stream_client() as stream:
        assert stream.tap.category == usage.PREVIEW
    assert probe.client.tap.category == usage.MONITORING
    probe.client.close()
    probe.state.close()
