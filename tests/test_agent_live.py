import io
import queue
import struct
import threading

import agent.live as live
from agent.image_limits import MAX_JPEG_BYTES
from agent.live import read_frames, relay


def framed(*payloads):
    buf = bytearray()
    for payload in payloads:
        buf += struct.pack("!I", len(payload)) + payload
    return bytes(buf)


def test_read_frames_delivers_well_formed_frames_and_sets_finished_at_eof():
    pipe = io.BytesIO(framed(b"jpeg-one", b"jpeg-two"))
    frames = queue.Queue(maxsize=4)
    finished = threading.Event()
    read_frames(pipe, frames, finished)
    assert finished.is_set()
    assert [frames.get_nowait(), frames.get_nowait()] == [b"jpeg-one", b"jpeg-two"]


def test_read_frames_keeps_only_the_newest_frame_for_a_slow_link():
    pipe = io.BytesIO(framed(b"first", b"second"))
    frames = queue.Queue(maxsize=1)
    finished = threading.Event()
    read_frames(pipe, frames, finished)
    assert frames.get_nowait() == b"second"
    assert frames.empty()


def test_read_frames_stops_on_oversized_length_header():
    payload_len = MAX_JPEG_BYTES + 1
    pipe = io.BytesIO(struct.pack("!I", payload_len) + b"x" * 10)
    frames = queue.Queue(maxsize=4)
    finished = threading.Event()
    read_frames(pipe, frames, finished)
    assert finished.is_set()
    assert frames.empty()


def test_read_frames_stops_on_truncated_payload():
    pipe = io.BytesIO(struct.pack("!I", 100) + b"short")
    frames = queue.Queue(maxsize=4)
    finished = threading.Event()
    read_frames(pipe, frames, finished)
    assert finished.is_set()
    assert frames.empty()


class FakeProcess:
    def __init__(self, stdout_data=b""):
        self.stdin = io.BytesIO()
        self.stdout = io.BytesIO(stdout_data)
        self._poll = None

    def poll(self):
        return self._poll

    def kill(self):
        self._poll = -9

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False


def test_relay_returns_online_once_stopping_flag_is_set(monkeypatch):
    monkeypatch.setattr(live.subprocess, "Popen", lambda *a, **k: FakeProcess())
    outcome = relay({"id": "cam-1"}, send=lambda _jpeg: True, stopping=lambda: True)
    assert outcome == "online"


def test_relay_sends_frames_and_returns_online_when_send_declines_further_frames(monkeypatch):
    sent = []
    monkeypatch.setattr(live.subprocess, "Popen", lambda *a, **k: FakeProcess(framed(b"frame-a")))

    def send(jpeg):
        sent.append(jpeg)
        return False  # viewer has disconnected; stop after the first frame

    outcome = relay({"id": "cam-1"}, send=send, stopping=lambda: False)
    assert outcome == "online"
    assert sent == [b"frame-a"]


def test_relay_reports_stream_error_when_no_frame_arrives_before_deadline(monkeypatch):
    monkeypatch.setattr(live.subprocess, "Popen", lambda *a, **k: FakeProcess(b""))
    clock = {"n": 0}

    def fake_monotonic():
        clock["n"] += 1
        return 0 if clock["n"] == 1 else 1000

    monkeypatch.setattr(live.time, "monotonic", fake_monotonic)
    outcome = relay({"id": "cam-1"}, send=lambda _jpeg: True, stopping=lambda: False)
    assert outcome == "stream_error"


def test_relay_kills_process_still_running_after_loop_exits(monkeypatch):
    class StubbornProcess(FakeProcess):
        def __init__(self):
            super().__init__(b"")
            self.killed = False

        def kill(self):
            self.killed = True
            self._poll = -9

    process = StubbornProcess()
    monkeypatch.setattr(live.subprocess, "Popen", lambda *a, **k: process)
    relay({"id": "cam-1"}, send=lambda _jpeg: True, stopping=lambda: True)
    assert process.killed is True
