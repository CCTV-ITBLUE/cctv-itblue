"""Load in real time (central 1.19.0, probe 1.9.0): split by work, a week of minutes, alarms."""

import collections
import threading
import uuid
from datetime import timedelta
from types import SimpleNamespace

from sqlalchemy import select

from agent import cost
from agent.load import BASIC, LoadMeter
from app.kernel import live_load, probe_load
from app.kernel.contracts import Context
from app.kernel.live_load import CentralMeter, ProbeLoads
from app.kernel.models import CentralLoad, KernelEvent, Probe, ProbeLoad, utc_now
from app.kernel.probe_wait import ProbeWaits
from app.modules.alarms.models import Incident, IncidentCause
from app.modules.alarms.service import sweep
from app.modules.notifications.service import describe_load
from tests.test_picture_alarms import heartbeat, load_sample
from tests.test_usage import probe  # noqa: F401

# The probe's side.


Times = collections.namedtuple("Times", "user idle iowait")


class FakePs:
    """psutil as agent.cost uses it: one process, its threads and its children."""

    Error = RuntimeError

    def __init__(self):
        self.threads, self.kids, self.busy = [], [], 0.0

    def cpu_count(self):
        return 2

    def cpu_times(self):
        return Times(self.busy, 1000.0, 0.0)

    def virtual_memory(self):
        return SimpleNamespace(percent=50.0, total=2 * 1048576 * 1024, available=1048576 * 1024)

    def Process(self):  # noqa: N802 - the name psutil uses
        ps = self

        class Own:
            def threads(self):
                return ps.threads

            def memory_info(self):
                return SimpleNamespace(rss=100 * 1048576)

            def children(self, recursive):
                return ps.kids

        return Own()


def child(pid, cmdline, spent):
    class Child:
        def __init__(self):
            self.pid = pid

        def oneshot(self):
            return threading.Lock()

        def cpu_times(self):
            return SimpleNamespace(user=spent, system=0.0)

        def cmdline(self):
            return cmdline

        def memory_info(self):
            return SimpleNamespace(rss=50 * 1048576)

    return Child()


def test_probe_load_is_split_by_kind_of_work(monkeypatch):
    ps = FakePs()
    me = threading.current_thread()
    monkeypatch.setattr(cost.usage, "interface_totals", lambda: (0, 0))
    monkeypatch.setattr(cost, "temperature", lambda: 51.0)
    clock = iter([100.0, 102.0])
    monkeypatch.setattr(cost.time, "monotonic", lambda: next(clock))
    ps.threads = [SimpleNamespace(id=me.native_id, user_time=1.0, system_time=0.0)]
    ps.kids = [child(7, ["python", "-m", "agent.watch"], 3.0)]
    meter = cost.Costs(ps)
    assert meter.read() is None  # the first reading only sets the start
    ps.threads = [SimpleNamespace(id=me.native_id, user_time=1.4, system_time=0.0)]
    ps.kids = [
        child(7, ["python", "-m", "agent.watch"], 3.8),
        child(9, ["python", "-m", "agent.frame", "--for=live"], 0.2),
    ]
    ps.busy = 2.0  # of 4 processor-seconds (2 s, 2 cores): 50 %
    reading = meter.read()
    parts = reading["parts"]
    assert parts["watch"] == 20.0 and parts["live"] == 5.0
    assert parts[cost.part_of_thread(me.name)] == 10.0
    assert reading["cpu"] == 50.0 and parts["system"] == 15.0
    assert reading["live_streams"] == 1 and reading["temp_c"] == 51.0
    assert cost.part_of_child(["ping", "-c", "1"]) == "tests"
    assert cost.part_of_child(["python", "-m", "agent.frame", "--for=evil"]) == "program"


def test_a_minute_sample_carries_the_split_and_older_centrals_get_the_basics(monkeypatch):
    meter = LoadMeter()
    monkeypatch.setattr(meter, "lan_received", lambda: None)
    reading = {
        "cpu": 30.0,
        "parts": {"tests": 10.0, "watch": 20.0},
        "ram_parts_mb": {"program": 90},
        "temp_c": 50.0,
        "tx_kbps": 12.0,
        "live_streams": 2,
    }
    meter.add(reading)
    meter.add(reading | {"parts": {"tests": 20.0, "watch": 0.0}, "live_streams": 0})
    sample = meter.measure(60)
    assert sample["parts"] == {"tests": 15.0, "watch": 10.0} and sample["live_streams"] == 2
    assert sample["cpu_avg"] == 30.0 and sample["lan_tx_kbps"] == 12.0
    assert set(BASIC) < set(sample) and not {"parts", "live_streams"} & set(BASIC)


# The central's side.


def test_minute_samples_keep_the_split_and_the_central_says_so(fleet):
    now = utc_now()
    sample = load_sample(now, guarded=1) | {
        "period_s": 60,
        "parts": {"tests": 3.5, "watch": 7.0},
        "ram_parts_mb": {"watch": 80},
        "lan_tx_kbps": 20.0,
        "live_streams": 1,
    }
    assert heartbeat(fleet, [sample])["accepts_load_parts"] is True
    series = fleet.client.get(f"/api/v1/probes/{fleet.probe}/load").json()["series"]
    assert series[0]["parts"] == {"tests": 3.5, "watch": 7.0} and series[0]["live_streams"] == 1
    bad = sample | {"started_at": (now - timedelta(minutes=1)).isoformat(), "parts": {"x": 1}}
    body = {
        "instance_id": fleet.instance,
        "boot_id": "boot",
        "sent_at": utc_now().isoformat(),
        "software_version": "1.9.0",
        "health": {},
        "load": [bad],
    }
    response = fleet.client.post("/api/v1/probes/heartbeat", headers=fleet.headers, json=body)
    assert response.status_code == 422  # an unknown kind of work is refused


def test_live_readings_come_only_while_somebody_watches():
    waits = ProbeWaits()
    loads = ProbeLoads(waits)
    who = uuid.uuid4()
    assert not loads.put(who, {"cpu": 1})  # nobody looks: the probe stops
    assert loads.look(who) == []
    assert waits.answer(who, None)["load"] is True  # rang once
    assert waits.answer(who, None)["load"] is False
    assert loads.put(who, {"cpu": 2})
    assert [r["cpu"] for r in loads.look(who)] == [2]
    assert waits.answer(who, None)["load"] is False  # a reading came: no second ring


def test_panel_live_route_knows_older_probes(fleet):
    url = f"/api/v1/probes/{fleet.probe}/load/live"
    assert fleet.client.get(url).json() == {"supported": False, "online": True, "readings": []}
    with fleet.sessions() as db:
        probe = db.get(Probe, uuid.UUID(fleet.probe))
        probe.system_health = {"link": {"capabilities": ["load_live"]}}
        db.commit()
    assert fleet.client.get(url).json()["supported"] is True
    assert fleet.app.state.probe_waits.answer(uuid.UUID(fleet.probe), None)["load"] is True


def test_central_reads_its_server_by_service(monkeypatch, tmp_path):
    for unit in live_load.SERVICES.values():
        folder = tmp_path / unit
        folder.mkdir(parents=True)
        (folder / "memory.current").write_text(str(64 * 1048576))
        (folder / "cpu.stat").write_text("usage_usec 0\nuser_usec 0\n")
    monkeypatch.setattr(live_load, "CGROUP", tmp_path)
    stats = iter([(0, 1000), (100, 1200)])
    monkeypatch.setattr(live_load, "machine_cpu", lambda: next(stats))
    monkeypatch.setattr(live_load, "memory", lambda: (1000, 4000))
    clock = iter([10.0, 15.0])
    monkeypatch.setattr(live_load.time, "monotonic", lambda: next(clock))
    meter = CentralMeter(sessions=None, start=False)
    meter.cores = 2
    assert meter.read() is None
    (tmp_path / live_load.SERVICES["api"] / "cpu.stat").write_text("usage_usec 2000000\n")
    meter.request(0.05, 200)
    meter.request(0.2, 502)
    reading = meter.read()
    assert reading["cpu"] == 50.0 and reading["parts"]["api"] == 20.0
    assert reading["parts"]["system"] == 30.0 and reading["ram_pct"] == 25.0
    assert reading["requests"] == 2 and reading["errors"] == 1 and reading["slow_ms"] == 200.0
    assert reading["ram_parts_mb"]["database"] == 64


def minutes(db, count, cpu, now):
    for n in range(count):
        db.add(
            CentralLoad(
                started_at=now - timedelta(minutes=count - n),
                period_s=60,
                cpu_avg=cpu,
                cpu_max=cpu,
                cores=2,
                ram_used_mb=1000,
                ram_total_mb=4000,
                disk_free_mb=20000,
                disk_total_mb=40000,
                services={},
                requests=10,
                slow_ms=50.0,
                errors=0,
            )
        )
    db.flush()


def test_a_lasting_central_overload_is_told_once_and_its_end_too(env):
    now = utc_now()
    with env.sessions() as db:
        minutes(db, 9, 95.0, now)
        live_load.judge(db, now)
        assert not db.scalars(select(KernelEvent)).all()  # nine minutes: not yet
        minutes(db, 1, 95.0, now + timedelta(minutes=1))
        later = now + timedelta(minutes=1)
        live_load.judge(db, later)
        live_load.judge(db, later)
        (event,) = db.scalars(select(KernelEvent).where(KernelEvent.topic == live_load.TOPIC))
        assert event.payload["ok"] is False and event.payload["problems"] == ["cpu_busy"]
        for n in range(1, 6):
            minutes(db, 1, 20.0, later + timedelta(minutes=n))
        live_load.judge(db, later + timedelta(minutes=5))
        events = db.scalars(select(KernelEvent).where(KernelEvent.topic == live_load.TOPIC))
        assert [e.payload["ok"] for e in events] == [False, True]


def test_central_load_message_names_the_problem():
    settings = SimpleNamespace(public_base_url="https://cctv.example")
    message = describe_load({"ok": False, "problems": ["cpu_busy"], "cpu": 93.0}, settings)
    assert "PRZECIĄŻONA" in message["title"] and "85%" in message["short"]
    assert "procesor 93%" in message["short"] and message["path"] == "/#/load"
    assert "znów" in describe_load({"ok": True, "problems": []}, settings)["title"]


def test_lasting_probe_overload_raises_its_health_alarm(fleet):
    now = utc_now()
    busy = [load_sample(now - timedelta(minutes=n), cpu=90.0) | {"period_s": 60} for n in range(10)]
    heartbeat(fleet, busy)
    rows = probe_load.recent(fleet.sessions(), uuid.UUID(fleet.probe), now, timedelta(minutes=11))
    assert probe_load.load_issues(rows, now) == ["cpu_busy"]
    with fleet.sessions() as db:
        db.get(Probe, uuid.UUID(fleet.probe)).status = "online"
        db.commit()
    sweep(Context(fleet.settings, fleet.sessions, fleet.app.state.modules, "alarms"))
    with fleet.sessions() as db:
        alarm = db.scalar(select(Incident).where(Incident.cause == IncidentCause.PROBE_HEALTH))
        assert alarm is not None and "cpu_busy" in (alarm.detail or "")


def row(now, minutes_ago, cpu, temp=50.0, drops=0, period=60, ram=500):
    return ProbeLoad(
        **load_sample(now, cpu=cpu, temp=temp)
        | {
            "started_at": now - timedelta(minutes=minutes_ago),
            "period_s": period,
            "stream_drops": drops,
            "ram_used_mb": ram,
        }
    )


def test_short_spikes_raise_nothing():
    now = utc_now()
    spike = [row(now, n, 95.0 if n == 3 else 20.0) for n in range(12, 0, -1)]
    assert probe_load.load_issues(spike, now) == []
    hot = [row(now, n, 20.0, temp=77.0) for n in range(12, 0, -1)]
    assert probe_load.load_issues(hot, now) == ["cpu_warm"]
    assert probe_load.load_issues([row(now, 1, 20.0, drops=6)], now) == ["streams_dropping"]
    assert probe_load.load_issues([row(now, 1, 20.0, ram=3700)], now) == ["ram_full"]
    old = [row(now, n, 95.0) for n in range(30, 18, -1)]
    assert probe_load.load_issues(old, now) == []  # nothing new: no judgement


def test_an_open_load_alarm_ends_only_after_calm_minutes():
    now = utc_now()
    border = [row(now, n, 95.0) for n in range(12, 1, -1)] + [row(now, 1, 84.0)]
    assert probe_load.load_issues(border, now, held={"cpu_busy"}) == ["cpu_busy"]
    calm = [row(now, n, 95.0) for n in range(12, 5, -1)] + [
        row(now, n, 40.0) for n in range(5, 0, -1)
    ]
    assert probe_load.load_issues(calm, now, held={"cpu_busy"}) == []
    ram = [row(now, n, 20.0, ram=3500) for n in range(6, 0, -1)]  # 87 %: not yet calm
    assert probe_load.load_issues(ram, now, held={"ram_full"}) == ["ram_full"]


def test_five_minute_samples_of_older_probes_do_not_flap():
    start = utc_now()
    samples = [row(start, -5 * k, 95.0, period=300) for k in range(8)]  # 0, 5, 10 ... 35 min
    held, seen = set(), []
    for minute in range(10, 41):  # each sample lands five minutes after it started
        now = start + timedelta(minutes=minute)
        arrived = [r for r in samples if r.started_at + timedelta(minutes=5) <= now]
        held = set(probe_load.load_issues(arrived, now, held))
        seen.append("cpu_busy" in held)
    first = seen.index(True)
    assert first <= 6 and all(seen[first:])  # raised once and held while it lasts


def test_a_long_outage_sends_the_samples_a_day_at_a_time(probe):  # noqa: F811
    probe.answer["accepts_load"] = True
    probe.heartbeat_once()
    for n in range(40):
        probe.load.samples.append({"started_at": f"s{n}", "period_s": 60, "cpu_avg": 1.0})
    probe.heartbeat_once()
    assert len(probe.bodies[-1]["load"]) == 24 and probe.bodies[-1]["load"][0]["started_at"] == "s0"
    probe.load.samples.append({"started_at": "late", "period_s": 60, "cpu_avg": 1.0})
    probe.heartbeat_once()
    assert [s["started_at"] for s in probe.bodies[-1]["load"]][-1] == "late"
    assert len(probe.bodies[-1]["load"]) == 17
    probe.heartbeat_once()
    assert "load" not in probe.bodies[-1]
