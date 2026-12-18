import configparser
import socketserver
import threading
import uuid
from contextlib import nullcontext
from datetime import timedelta

import httpx
import pytest

from agent import diagnostics
from agent.main import utcnow
from agent.queue import QueueFullError, State
from tests.conftest import result
from tests.token_probe import TokenProbe


@pytest.fixture
def task():
    return {
        "id": str(uuid.uuid4()),
        "ip_address": "127.0.0.1",
        "rtsp_port": 554,
        "rtsp_path": "/live",
        "username": "user",
        "password": "camera-secret",
        "credential_version": 1,
        "auth_suspended": False,
        "policy_id": str(uuid.uuid4()),
        "policy_starts_at": (utcnow() - timedelta(hours=1)).isoformat(),
        "interval_s": 300,
        "maintenance": [],
    }


def test_queue_survives_restart_and_partial_ack(tmp_path, task):
    path = tmp_path / "queue.sqlite3"
    state = State(path)
    results = [{"result_id": str(uuid.uuid4()), "outcome": "unknown"} for _ in range(3)]
    for r in results:
        state.add(r)
    state.close()
    state = State(path)
    state.acknowledge(
        [
            {"result_id": results[0]["result_id"], "status": "accepted"},
            {
                "result_id": results[1]["result_id"],
                "status": "rejected",
                "reason": "result_too_old",
            },
            {"result_id": str(uuid.uuid4()), "status": "accepted"},
        ],
        results,
    )
    assert state.pending() == [results[2]]
    assert (
        state.db.execute("select count(*) from results where rejected is not null").fetchone()[0]
        == 1
    )
    state.close()


def test_queue_rejects_secrets_and_never_discards_when_full(tmp_path):
    state = State(tmp_path / "queue.sqlite3", limit=1)
    with pytest.raises(ValueError):
        state.add({"result_id": "x", "password": "camera-secret"})
    state.add({"result_id": "a", "outcome": "unknown"})
    with pytest.raises(QueueFullError):
        state.add({"result_id": "b", "outcome": "unknown"})
    assert state.count() == 1
    state.close()


def test_legacy_onvif_offline_result_does_not_block_the_queue(tmp_path):
    state = State(tmp_path / "queue.sqlite3")
    try:
        state.add({"result_id": "old", "ping_ok": False, "tcp_rtsp_ok": None, "outcome": "offline"})
        state.add(
            {"result_id": "next", "ping_ok": False, "tcp_rtsp_ok": False, "outcome": "offline"}
        )
        assert [row["outcome"] for row in state.pending()] == ["unknown", "offline"]
        assert state.count() == 2
    finally:
        state.close()


def test_failed_onvif_checks_rtsp_before_marking_offline(monkeypatch, task):
    task.update(camera_profile="onvif", onvif_port=80)
    monkeypatch.setattr(diagnostics, "ping", lambda _: (False, None))
    monkeypatch.setattr(diagnostics, "tcp", lambda _, port: port == 554)
    result = diagnostics.diagnose(task)
    assert result["outcome"] == "unknown" and result["tcp_rtsp_ok"] is True
    monkeypatch.setattr(diagnostics, "tcp", lambda *_: False)
    result = diagnostics.diagnose(task)
    assert result["outcome"] == "offline" and result["tcp_rtsp_ok"] is False


def test_local_auth_freeze_survives_offline_restart(tmp_path, task):
    path = tmp_path / "queue.sqlite3"
    state = State(path)
    assert not state.frozen(task)
    state.record_auth(task, "auth_error")
    state.record_auth(task, "auth_error")
    state.close()
    state = State(path)
    assert state.frozen(task)
    assert not state.frozen({**task, "credential_version": 2})
    assert state.frozen({**task, "credential_version": 2, "auth_suspended": True})
    state.close()


@pytest.mark.parametrize("keep_connection", [False, True])
def test_rtsp_basic_socket_challenge_is_not_a_failed_login(task, keep_connection):
    requests = []

    class Handler(socketserver.BaseRequestHandler):
        def handle(self):
            reader = self.request.makefile("rb")
            with reader:
                data = self.read_request(reader)
                requests.append(data)
                if b"Authorization: Basic " not in data:
                    self.request.sendall(
                        b"RTSP/1.0 401 Unauthorized\r\n"
                        b'WWW-Authenticate: Basic realm="Camera"\r\n\r\n'
                    )
                    if not keep_connection:
                        return
                    data = self.read_request(reader)
                    requests.append(data)
                if b"Authorization: Basic " in data:
                    self.request.sendall(b"RTSP/1.0 200 OK\r\nCSeq: 2\r\n\r\n")

        def read_request(self, reader):
            data = bytearray()
            for line in reader:
                data.extend(line)
                if line == b"\r\n":
                    break
            return bytes(data)

    with socketserver.TCPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        assert diagnostics.authenticate({**task, "rtsp_port": server.server_address[1]}) is True
        server.shutdown()
        thread.join()
    assert len(requests) == 2 and b"Authorization:" not in requests[0]


@pytest.mark.parametrize("algorithm", ["MD5", "SHA-256", "MD5-sess", "SHA-256-sess"])
def test_digest_challenge_generates_header_without_plaintext_password(task, algorithm):
    header = diagnostics.auth_header(
        f'Digest realm="Camera", nonce="abc", qop="auth,auth-int", algorithm={algorithm}', task
    )
    assert header.startswith("Digest ") and "response=" in header and "qop=auth" in header
    assert "camera-secret" not in header


def test_unsupported_auth_and_stale_nonce_are_not_bad_password(task, monkeypatch):
    monkeypatch.setattr(diagnostics.socket, "create_connection", lambda *_, **__: nullcontext())
    monkeypatch.setattr(diagnostics.select, "select", lambda *_, **__: ([], [], []))
    monkeypatch.setattr(
        diagnostics, "describe", lambda *_: (401, {"www-authenticate": "Negotiate abc"})
    )
    assert diagnostics.authenticate(task) is None
    responses = iter(
        [
            (401, {"www-authenticate": 'Digest realm="x", nonce="x"'}),
            (401, {"www-authenticate": 'Digest realm="x", nonce="y", stale=true'}),
        ]
    )
    monkeypatch.setattr(diagnostics, "describe", lambda *_: next(responses))
    assert diagnostics.authenticate(task) is None


def test_auth_denial_never_opens_decoder(task, monkeypatch):
    monkeypatch.setattr(diagnostics, "ping", lambda *_: (True, 10))
    monkeypatch.setattr(diagnostics, "authenticate", lambda *_: False)
    monkeypatch.setattr(diagnostics, "frame", lambda *_: pytest.fail("Decoder must not run"))
    data = diagnostics.diagnose(task)
    assert data["outcome"] == "auth_error" and data["frame_ok"] is None


def test_blocked_icmp_uses_configured_tcp_port_and_can_be_online(task, monkeypatch):
    task["rtsp_port"] = 8554
    ports = []
    monkeypatch.setattr(diagnostics, "ping", lambda *_: (False, None))
    monkeypatch.setattr(diagnostics, "tcp", lambda host, port: ports.append(port) or True)
    monkeypatch.setattr(diagnostics, "authenticate", lambda *_: True)
    monkeypatch.setattr(diagnostics, "frame", lambda *_, **__: True)
    assert diagnostics.diagnose(task)["outcome"] == "online" and ports == [8554]


def make_probe(tmp_path, task=None):
    cfg = configparser.ConfigParser(interpolation=None)
    cfg["probe"] = {
        "server_url": "https://central.example.test",
        "token": "x" * 43,
        "instance_id": str(uuid.uuid4()),
        "state_dir": str(tmp_path),
    }
    return TokenProbe(cfg["probe"])


@pytest.mark.parametrize("status", [401, 403, 409, 500])
def test_http_failure_never_removes_queued_result(tmp_path, status):
    probe = make_probe(tmp_path)
    probe.state.add({"result_id": str(uuid.uuid4()), "outcome": "unknown"})
    probe.client.close()
    probe.client = httpx.Client(
        base_url="https://test/",
        transport=httpx.MockTransport(lambda _: httpx.Response(status, json={"detail": "error"})),
    )
    with pytest.raises(httpx.HTTPStatusError):
        probe.flush()
    assert probe.state.count() == 1
    probe.client.close()
    probe.state.close()


def test_full_probe_queue_to_central_pipeline(fleet, tmp_path):
    probe = make_probe(tmp_path)
    item = result(fleet)
    probe.state.add(item)
    probe.client.close()
    probe.instance = fleet.instance

    # Real FastAPI authentication, schema, database transaction, and acknowledgement.
    class Bridge:
        def request(self, method, path, **kwargs):
            return fleet.client.request(
                method, "/api/v1/probes/" + path, headers=fleet.headers, **kwargs
            )

    probe.client = Bridge()
    probe.flush()
    assert probe.state.count() == 0
    assert fleet.client.get("/api/v1/devices").json()[0]["status"] == "online"
    probe.state.close()


def test_ping_latency_excludes_process_startup(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(
        diagnostics.subprocess,
        "run",
        lambda *_a, **_k: SimpleNamespace(
            returncode=0, stdout=b"64 bytes from 192.0.2.1: icmp_seq=1 ttl=64 time=2.37 ms\n"
        ),
    )
    assert diagnostics.ping("192.0.2.1") == (True, 2.37)


def test_result_is_transmitted_while_another_camera_is_blocked(tmp_path, task, monkeypatch):
    import time

    probe = make_probe(tmp_path)
    probe.clock_ok = True
    first_sent = threading.Event()
    slow_started = threading.Event()
    release = threading.Event()
    second = {**task, "id": str(uuid.uuid4()), "policy_id": str(uuid.uuid4())}

    def diagnose(item, **_):
        if item["id"] == second["id"]:
            slow_started.set()
            assert release.wait(3)
        return {"outcome": "online", "auth_ok": True, "frame_ok": True}

    monkeypatch.setattr("agent.main.diagnose", diagnose)

    def request(method, path, **kwargs):
        assert path == "results"
        body = kwargs["json"]
        if any(r["device_id"] == task["id"] for r in body["results"]):
            first_sent.set()
        return {
            "batch_id": body["batch_id"],
            "decisions": [
                {"result_id": r["result_id"], "status": "accepted"} for r in body["results"]
            ],
        }

    monkeypatch.setattr(probe, "request", request)
    probe.tasks = [task, second]
    probe.last_tasks = time.monotonic()
    sender = threading.Thread(target=probe.sender_loop)
    cycle = threading.Thread(target=probe.cycle)
    sender.start()
    cycle.start()
    try:
        assert slow_started.wait(2)
        assert first_sent.wait(2), "First result waited for slow second camera"
        assert cycle.is_alive()
    finally:
        release.set()
        cycle.join(timeout=3)
        probe.stop.set()
        probe.send_ready.set()
        sender.join(timeout=3)
        probe.client.close()
        probe.state.close()


def test_targeted_command_is_durable_and_does_not_retest_other_camera(tmp_path, task, monkeypatch):
    import math
    import time

    probe = make_probe(tmp_path)
    command = {
        "id": str(uuid.uuid4()),
        "command": "run_tests",
        "payload": {"device_ids": [task["id"]]},
    }
    probe.command(command)
    probe.client.close()
    probe.state.close()
    probe = make_probe(tmp_path)
    probe.clock_ok = True
    second = {**task, "id": str(uuid.uuid4()), "policy_id": str(uuid.uuid4())}
    probe.tasks = [task, second]
    probe.last_tasks = time.monotonic()
    from agent.main import parse_time

    for item in probe.tasks:
        start = parse_time(item["policy_starts_at"])
        slot = start + timedelta(
            seconds=math.floor((utcnow() - start).total_seconds() / item["interval_s"])
            * item["interval_s"]
        )
        probe.state.add(
            {
                "result_id": str(uuid.uuid4()),
                "policy_id": item["policy_id"],
                "scheduled_at": slot.isoformat(),
            }
        )
    seen = []
    monkeypatch.setattr(
        "agent.main.diagnose", lambda item, **_: seen.append(item["id"]) or {"outcome": "online"}
    )
    probe.cycle()
    assert seen == [task["id"]]
    assert probe.state.command(command["id"])[0] == "completed"
    probe.client.close()
    probe.state.close()


def test_quick_confirmation_does_not_retry_auth_error(tmp_path, task, monkeypatch):
    probe = make_probe(tmp_path)
    calls = []
    monkeypatch.setattr(probe, "run_test", lambda *args: calls.append(args) or "auth_error")
    probe.test_with_confirmation(task, "cycle")
    assert len(calls) == 1
    probe.client.close()
    probe.state.close()


def test_quick_repeat_also_for_unclear_answer(tmp_path, task, monkeypatch):
    probe = make_probe(tmp_path)
    calls = []
    monkeypatch.setattr(probe, "run_test", lambda *args: calls.append(args) or "unknown")
    monkeypatch.setattr(probe.stop, "wait", lambda _: False)
    probe.clock_ok = True
    probe.test_with_confirmation(task, "cycle")
    assert len(calls) == 2
    probe.client.close()
    probe.state.close()


def test_scheduled_result_carries_one_short_code(task, monkeypatch):
    from agent.main import result_fields

    monkeypatch.setattr(diagnostics, "ping", lambda *_: (True, 10))
    monkeypatch.setattr(diagnostics, "authenticate", lambda *_: True)

    def stuck(task, *, snapshot=False, why=None):
        why.append("frame_timeout")
        return False

    monkeypatch.setattr(diagnostics, "frame", stuck)
    data = result_fields(diagnostics.diagnose(task, explain=True))
    assert data["outcome"] == "stream_error" and data["detail"] == "frame_timeout"
    assert result_fields(
        {
            "outcome": "unknown",
            "detail": "onvif_timeout",
            "onvif_operation": "GetStreamUri",
            "onvif_http_status": 500,
            "image": b"x",
        }
    ) == {"outcome": "unknown", "detail": "onvif_timeout:GetStreamUri"}


def test_frame_failure_codes_never_carry_decoder_text(task, monkeypatch):
    import subprocess

    def run(*args, **kwargs):
        raise subprocess.TimeoutExpired("frame", 12)

    monkeypatch.setattr(diagnostics.subprocess, "run", run)
    why = []
    assert diagnostics.frame(task, why=why) is False and why == ["frame_timeout"]
    monkeypatch.setattr(
        diagnostics.subprocess,
        "run",
        lambda *a, **k: subprocess.CompletedProcess(a, 3, b"", b"rtsp://secret"),
    )
    why = []
    assert diagnostics.frame(task, why=why) is False and why == ["frame_open"]


def test_panel_test_of_a_camera_without_picture_sends_no_frame_code(monkeypatch):
    import threading

    from agent.main import Probe
    from app.kernel.camera_preview import PreviewResult

    sent = []

    def request(method, path, **kwargs):
        if path.endswith("claim"):
            return {"test": {"id": "x", "task": {}}}
        sent.append(kwargs["json"])
        return {}

    monkeypatch.setattr(
        "agent.main.diagnose",
        lambda task, **_: {"outcome": "stream_error", "detail": "frame_open", "frame_ok": False},
    )
    probe = Probe.__new__(Probe)
    probe.diagnostic_lock = threading.Lock()
    probe.request = request
    assert probe.preview_once()
    assert sent == [{"outcome": "stream_error"}]
    PreviewResult(**sent[0])
