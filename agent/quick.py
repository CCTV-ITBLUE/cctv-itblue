"""Quick reachability checks between full camera tests.

They only decide WHEN a full test is worth making: a camera that stopped answering, or one that
came back. The result itself always comes from the ordinary full test, so the central receives
the same evidence as from the schedule and nothing at all while nothing changes.
"""

import logging
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from pathlib import Path

from agent.diagnostics import ping, tcp

log = logging.getLogger("cctv.probe")
WORKERS = 32
FULL_TESTS = 4  # at once
CONFIRM_S = 3  # a second look before a camera is called unreachable
SETTLE_S = 10  # from the first answer of a returning camera to its full test
COOLDOWN_S = 30  # between full tests of one camera started from here
FOLLOW_UPS = 5  # a starting camera answers before it gives a picture
SETTLED = {"online", "auth_error"}
WAKE_GAP_S = 5  # between tests of one camera asked for by the picture watch


def ports(task):
    first = [task["onvif_port"]] if task.get("camera_profile") == "onvif" else []
    return [*first, task["rtsp_port"]]


def reachable(task):
    return ping(task["ip_address"])[0] or any(tcp(task["ip_address"], p) for p in ports(task))


def ready(task):
    """Answers on its video port, so a full test has a chance."""
    return tcp(task["ip_address"], task["rtsp_port"])


def own_link_up(root="/sys/class/net"):
    """False when the probe's own cable or Wi-Fi is down, so no camera can be judged."""
    cards = [path.parent for path in Path(root).glob("*/device")]
    return not cards or any(read_state(card) != "down" for card in cards)


def read_state(card):
    try:
        return (card / "operstate").read_text().strip()
    except OSError:
        return "unknown"


class QuickChecks:
    def __init__(self, probe):
        self.probe = probe
        self.lock = threading.Lock()
        self.running = set()
        self.waking = set()  # cameras with a wake waiting to be tried again
        self.testing = set()
        self.tested_at = {}
        self.ready_since = {}
        self.follow_ups = {}
        self.start_test = self.full_test

    def loop(self):
        looks = ThreadPoolExecutor(WORKERS, thread_name_prefix="quick")
        # Separate, so many cameras lost at once do not stop the watching of the others.
        tests = ThreadPoolExecutor(FULL_TESTS, thread_name_prefix="quick-test")
        self.start_test = lambda task: tests.submit(self.full_test, task)
        try:
            while not self.probe.closing():
                started = time.monotonic()
                interval = self.probe.quick_interval_s
                if interval:
                    try:
                        self.round(looks.submit)
                    except Exception as exc:
                        log.warning("Szybkie sprawdzanie przerwane (%s).", type(exc).__name__)
                self.probe.stop.wait(max(1, (interval or 5) - (time.monotonic() - started)))
        finally:
            # Only what has already begun is finished; waiting checks are dropped.
            looks.shutdown(cancel_futures=True)
            tests.shutdown(cancel_futures=True)
            self.running.clear()

    def round(self, submit):
        with self.probe.lock:
            tasks = [task for task in self.probe.tasks if task.get("quick", True)]
        known = {task["id"] for task in tasks}
        for memory in (self.tested_at, self.ready_since, self.follow_ups):
            for id in set(memory) - known:
                memory.pop(id, None)
        for task in tasks:
            with self.lock:
                if task["id"] in self.running:
                    continue  # The previous check or test of this camera is not finished.
                self.running.add(task["id"])
            try:
                submit(self.check, task)
            except Exception:
                self.done(task)
                raise

    def wake(self, task):
        """Something the picture watch saw: test this camera now, not at the next look.

        When it cannot run now (a test of it just ran or still runs) it is tried again
        shortly, so the change reaches the central in seconds, not at the next test."""
        id = task["id"]
        with self.lock:
            busy = id in self.running or (
                time.monotonic() - self.tested_at.get(id, -WAKE_GAP_S) < WAKE_GAP_S
            )
            if busy:
                if id not in self.waking:
                    self.waking.add(id)
                    timer = threading.Timer(WAKE_GAP_S, self.wake_again, [task])
                    timer.daemon = True
                    timer.start()
                return
            self.running.add(id)
        try:
            self.start_test(task)
        except Exception:
            self.done(task)
            raise

    def wake_again(self, task):
        with self.lock:
            self.waking.discard(task["id"])
        try:
            self.wake(task)
        except Exception as exc:
            log.warning("Ponowny test po zmianie obrazu nieudany (%s).", type(exc).__name__)

    def done(self, task):
        with self.lock:
            self.running.discard(task["id"])

    def check(self, task):
        handed_over = False
        try:
            if self.due(task):
                self.start_test(task)
                handed_over = True
        except Exception as exc:
            log.warning("Szybkie sprawdzenie kamery nieudane (%s).", type(exc).__name__)
        finally:
            if not handed_over:
                self.done(task)

    def last(self, task):
        return (self.probe.last_results.get(task["id"]) or {}).get("outcome")

    def due(self, task):
        """True when a full test would probably change what is known about the camera."""
        id = task["id"]
        last = self.last(task)
        if last is None or not self.probe.may_test_now(task):
            return False  # The schedule makes the first test.
        if time.monotonic() - self.tested_at.get(id, -COOLDOWN_S) < COOLDOWN_S:
            return False
        if last == "offline":
            if not ready(task):
                self.ready_since.pop(id, None)
                return False
            # A starting camera opens its port before it can give a picture.
            since = self.ready_since.setdefault(id, time.monotonic())
            return time.monotonic() - since >= SETTLE_S
        if reachable(task):
            return bool(self.follow_ups.get(id)) and ready(task)
        return not self.probe.stop.wait(CONFIRM_S) and not reachable(task) and own_link_up()

    def full_test(self, task):
        id = task["id"]
        try:
            # It may have waited for its turn: the rules are checked again now.
            if self.probe.closing() or not self.probe.may_test_now(task):
                return
            before = self.last(task)
            with self.lock:
                self.testing.add(id)
            try:
                outcome = self.probe.run_test(task, str(uuid.uuid4()), gate=nullcontext())
            finally:
                with self.lock:
                    self.testing.discard(id)
            self.tested_at[id] = time.monotonic()
            self.ready_since.pop(id, None)
            if outcome in SETTLED or outcome == "offline":
                self.follow_ups.pop(id, None)
            elif before in SETTLED or before == "offline":
                # Perhaps only a passing state: look again soon, not at the next scheduled test.
                self.follow_ups[id] = FOLLOW_UPS
            elif id in self.follow_ups:
                self.follow_ups[id] -= 1
            if outcome != before:
                log.info("Szybkie sprawdzenie: stan kamery %s zmienił się na %s.", id[:8], outcome)
        except Exception as exc:
            log.warning("Pełny test po szybkim sprawdzeniu nieudany (%s).", type(exc).__name__)
        finally:
            self.done(task)
