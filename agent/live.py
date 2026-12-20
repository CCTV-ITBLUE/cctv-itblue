"""Relay JPEG frames while the central viewer is active."""

import json
import queue
import struct
import subprocess
import sys
import threading
import time
from contextlib import suppress

from agent.image_limits import MAX_JPEG_BYTES


def read_frames(pipe, frames, finished):
    try:
        while len(header := pipe.read(4)) == 4:
            (length,) = struct.unpack("!I", header)
            if not 0 < length <= MAX_JPEG_BYTES:
                return
            jpeg = pipe.read(length)
            if len(jpeg) != length:
                return
            # Keep only the newest: on a slow link the viewer sees fewer frames, not old ones.
            with suppress(queue.Empty):
                while frames.full():
                    frames.get_nowait()
            frames.put_nowait(jpeg)
    finally:
        finished.set()


def relay(task, send, stopping, watched=lambda: True):
    """Without a picture nothing else tells the probe that the viewer left, so ask `watched`."""
    with subprocess.Popen(
        [sys.executable, "-m", "agent.frame", "--for=live"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    ) as process:
        frames = queue.Queue(maxsize=1)
        finished = threading.Event()
        reader = threading.Thread(
            target=read_frames, args=(process.stdout, frames, finished), name="live-read"
        )
        reader.start()
        try:
            with process.stdin:
                process.stdin.write(json.dumps({**task, "live": True}).encode())
            deadline, asked = time.monotonic() + 12, time.monotonic()
            while not stopping():
                try:
                    jpeg = frames.get(timeout=0.25)
                except queue.Empty:
                    if finished.is_set() or time.monotonic() >= deadline:
                        return "stream_error"
                    if time.monotonic() - asked >= 1:
                        if not watched():
                            return "online"
                        asked = time.monotonic()
                    continue
                if not send(jpeg):
                    return "online"
                deadline = time.monotonic() + 12
            return "online"
        finally:
            if process.poll() is None:
                process.kill()
            reader.join()
