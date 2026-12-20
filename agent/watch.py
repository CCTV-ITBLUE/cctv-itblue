"""Picture watching child: one process for all cameras, so memory grows slowly with their number.

Started by the probe program. Reads the cameras to watch from stdin (with credentials, never in
argv or the environment) and writes short JSON lines to stdout: picture states, numbers and its
own work counters. No address is ever written out, and no frame is saved: once a minute a small
thumbnail (480×270, JPEG) of each camera goes to the probe program, which keeps only the newest
in memory for the panel's tiles.

guard: a lasting connection to the camera's lighter stream, a frame looked at every second.
patrol: short visits, two frames about two seconds apart, every PATROL_EVERY_S, sooner when a
look suggested trouble.
"""

import base64
import json
import os
import random
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from agent.diagnostics import light_path, rtsp_url
from agent.frame import encode_jpeg
from agent.image_limits import THUMB_MAX_BYTES, THUMB_QUALITIES, THUMB_SIZE
from agent.picture import Judge, look

PATROL_EVERY_S = 45
PATROL_AGAIN_S = 10  # a second look soon after one that suggested trouble
PATROL_WORKERS = 4  # visits at once
VISIT_GAP_S = 2
GUARD_EVERY_S = 1.0
SAMPLE_EVERY_S = 30  # numbers for the probe's results
THUMB_EVERY_S = 60  # a thumbnail for the panel
STATS_EVERY_S = 60
TIMEOUT_MS = 5000
RETRY_S = (2, 5, 10, 30, 60)  # after a stream that worked broke
# After a stream that would not open (each try is a login): a camera may lock out repeated
# logins, and a camera off the network is reported by the regular tests anyway.
OPEN_RETRY_S = (30, 60, 120, 300)

out_lock = threading.Lock()


def emit(**message):
    with out_lock:
        sys.stdout.write(json.dumps(message, separators=(",", ":")) + "\n")
        sys.stdout.flush()


def wall(monotonic):
    return time.time() - (time.monotonic() - monotonic)


def variants(task):
    """The lighter stream first; the camera's main one when the lighter does not work."""
    if task.get("camera_profile") == "onvif":
        return [{**task, "light": True}, task]
    path = light_path(task["rtsp_path"])
    return [{**task, "rtsp_path": path}, task] if path else [task]


def open_stream(cv2, task):
    for variant in variants(task):
        try:
            if variant.get("camera_profile") == "onvif":
                from agent.onvif import stream_task

                variant = stream_task(variant)
            capture = cv2.VideoCapture(
                rtsp_url(variant, credentials=True),
                cv2.CAP_FFMPEG,
                [
                    cv2.CAP_PROP_OPEN_TIMEOUT_MSEC,
                    TIMEOUT_MS,
                    cv2.CAP_PROP_READ_TIMEOUT_MSEC,
                    TIMEOUT_MS,
                ],
            )
        except Exception:
            continue  # Its text may contain the address; only the outcome matters.
        if capture.isOpened():
            return capture
        capture.release()
    return None


class Counters:
    def __init__(self):
        self.lock = threading.Lock()
        self.frames = self.drops = 0
        self.work_ms = 0.0

    def frame(self, ms):
        with self.lock:
            self.frames += 1
            self.work_ms += ms

    def drop(self):
        with self.lock:
            self.drops += 1

    def take(self):
        with self.lock:
            taken = (self.frames, self.work_ms, self.drops)
            self.frames = self.drops = 0
            self.work_ms = 0.0
        return taken


class Camera:
    def __init__(self, cv2, task, counters, stopping):
        self.cv2, self.task, self.counters = cv2, task, counters
        self.id = task["id"]
        self.stop = threading.Event()
        self.stopping = stopping
        self.lock = threading.Lock()
        self.judge = Judge(time.monotonic())
        self.sampled = 0.0
        self.thumbed = -THUMB_EVERY_S
        self.live = None
        self.due = time.monotonic() + random.uniform(1, self.every)
        self.visiting = False
        self.refused = 0  # visits in a row whose stream would not open
        self.thread = None

    @property
    def mode(self):
        return self.task.get("image_mode")

    @property
    def every(self):
        """Seconds between two looks at a camera not watched without a break (central 1.21.0)."""
        value = self.task.get("picture_every_s")
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            return min(max(value, 15), 3600)
        return PATROL_EVERY_S

    def halted(self):
        return self.stop.is_set() or self.stopping.is_set()

    def observe(self, image):
        started = time.monotonic()
        with self.lock:
            seen = look(self.cv2, image, started)
            changed = self.judge.see(seen)
            judge = self.judge
        self.counters.frame((time.monotonic() - started) * 1000)
        if changed:
            emit(
                t="state",
                id=self.id,
                state=changed,
                since=round(wall(judge.since), 3),
                started=round(wall(judge.started), 3),
            )
        if changed or started - self.sampled >= SAMPLE_EVERY_S:
            self.sampled = started
            emit(
                t="sample",
                id=self.id,
                at=round(time.time(), 3),
                state=judge.state,
                change=None if judge.change is None else round(judge.change, 2),
                **seen.numbers(),
            )
        if started - self.thumbed >= THUMB_EVERY_S:
            self.thumbed = started
            self.thumb(image)

    def thumb(self, image):
        try:
            jpeg = encode_jpeg(self.cv2, image, THUMB_QUALITIES, THUMB_SIZE, THUMB_MAX_BYTES)
        except Exception:
            return  # The tiles keep the previous picture; watching goes on.
        if jpeg and len(jpeg) <= THUMB_MAX_BYTES:
            emit(
                t="thumb",
                id=self.id,
                at=round(time.time(), 3),
                jpeg=base64.b64encode(jpeg).decode(),
            )

    def relearn(self):
        with self.lock:
            self.judge = Judge(time.monotonic())

    def set_live(self, live):
        if live != self.live:
            self.live = live
            emit(t="stream", id=self.id, live=live)
            if not live:
                self.counters.drop()

    def guard(self):
        failures = refused = 0
        while not self.halted():
            capture = open_stream(self.cv2, self.task)
            if capture is None:
                self.set_live(False)
                self.stop.wait(OPEN_RETRY_S[min(refused, len(OPEN_RETRY_S) - 1)])
                refused += 1
                continue
            refused = 0
            next_look = 0.0
            try:
                while not self.halted():
                    if not capture.grab():
                        break
                    if self.live is not True:
                        self.set_live(True)
                        failures = 0
                    if time.monotonic() >= next_look:
                        ok, image = capture.retrieve()
                        if ok and image is not None and image.size:
                            self.observe(image)
                        next_look = time.monotonic() + GUARD_EVERY_S
            finally:
                capture.release()
            if not self.halted():
                self.set_live(False)
                self.stop.wait(RETRY_S[min(failures, len(RETRY_S) - 1)])
                failures += 1

    def visit(self):
        try:
            capture = open_stream(self.cv2, self.task)
            if capture is None:
                self.refused += 1
                return
            self.refused = 0
            try:
                ok, image = capture.read()
                if not ok or image is None or not image.size:
                    return
                self.observe(image)
                until = time.monotonic() + VISIT_GAP_S
                while time.monotonic() < until and not self.halted():
                    if not capture.grab():
                        return
                ok, image = capture.retrieve()
                if ok and image is not None and image.size:
                    self.observe(image)
            finally:
                capture.release()
        except Exception:
            pass  # One visit lost; the next one comes on time.
        finally:
            soon = bool(self.judge.suspect) or self.judge.state in {"covered", "frozen", "moved"}
            wait = PATROL_AGAIN_S if soon else self.every
            if self.refused:
                wait = OPEN_RETRY_S[min(self.refused - 1, len(OPEN_RETRY_S) - 1)]
            self.due = time.monotonic() + wait
            self.visiting = False

    def start(self):
        if self.mode == "guard":
            self.thread = threading.Thread(target=self.guard, name="guard", daemon=True)
            self.thread.start()

    def close(self):
        self.stop.set()


def same_stream(a, b):
    keys = ("ip_address", "rtsp_port", "rtsp_path", "camera_profile", "onvif_port", "onvif_tls")
    keys += ("username", "password", "credential_version", "image_mode", "picture_every_s")
    return all(a.get(k) == b.get(k) for k in keys)


class Watch:
    def __init__(self, cv2):
        self.cv2 = cv2
        self.cameras = {}
        self.lock = threading.Lock()
        self.stopping = threading.Event()
        self.counters = Counters()

    def update(self, tasks):
        wanted = {t["id"]: t for t in tasks if t.get("image_mode") in {"guard", "patrol"}}
        with self.lock:
            for id in set(self.cameras) - set(wanted):
                self.cameras.pop(id).close()
            for id, task in wanted.items():
                camera = self.cameras.get(id)
                if camera and not same_stream(camera.task, task):
                    camera.close()
                    camera = None
                if camera is None:
                    camera = self.cameras[id] = Camera(self.cv2, task, self.counters, self.stopping)
                    camera.start()
                elif camera.task.get("image_learn_from") != task.get("image_learn_from"):
                    camera.relearn()
                camera.task = task

    def patrol(self):
        pool = ThreadPoolExecutor(PATROL_WORKERS, thread_name_prefix="patrol")
        try:
            while not self.stopping.is_set():
                now = time.monotonic()
                with self.lock:
                    due = [
                        c
                        for c in self.cameras.values()
                        if c.mode == "patrol" and not c.visiting and c.due <= now
                    ]
                for camera in sorted(due, key=lambda c: c.due)[:PATROL_WORKERS]:
                    camera.visiting = True
                    pool.submit(camera.visit)
                self.stopping.wait(0.5)
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

    def report(self):
        while not self.stopping.wait(STATS_EVERY_S):
            frames, work_ms, drops = self.counters.take()
            with self.lock:
                modes = [c.mode for c in self.cameras.values()]
            emit(
                t="stats",
                frames=frames,
                frame_ms=round(work_ms / frames, 2) if frames else None,
                drops=drops,
                guarded=modes.count("guard"),
                patrolled=modes.count("patrol"),
            )

    def close(self):
        self.stopping.set()
        with self.lock:
            for camera in self.cameras.values():
                camera.close()


def main():
    os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = "rtsp_transport;tcp|timeout;5000000"
    os.environ["OPENCV_LOG_LEVEL"] = "SILENT"
    if hasattr(os, "nice"):
        os.nice(5)  # Scheduled camera tests come first.
    import cv2

    watch = Watch(cv2)
    threading.Thread(target=watch.patrol, name="patrol", daemon=True).start()
    threading.Thread(target=watch.report, name="report", daemon=True).start()
    try:
        for line in sys.stdin:
            try:
                message = json.loads(line)
                watch.update(message.get("cameras", []))
            except (ValueError, TypeError, KeyError, AttributeError):
                continue  # A broken line changes nothing.
    finally:
        watch.close()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        sys.exit(2)
