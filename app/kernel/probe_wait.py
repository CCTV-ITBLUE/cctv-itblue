"""A doorbell for probes: a held request that returns as soon as there is something to fetch.

It carries no commands, tasks or secrets. It only says which of the ordinary, authenticated
requests is worth making now, so a lost or duplicated ring can never lose or repeat work: the
periodic heartbeat and claim remain the source of truth.

State lives in this process, like camera previews; the API runs as a single worker.
"""

import asyncio
import secrets
import threading
import uuid

from sqlalchemy import event, inspect, select

from app.kernel.models import Location, Probe, ProbeCommand, ProbeExtraLocation

HOLD_S = 25
# Changes of these columns alter what the probe may do, including losing access entirely.
WATCHED = (
    "token_revoked",
    "archived_at",
    "location_id",
    "assignment_id",
    "activated_at",
    "draining_at",
)
PREVIEW, CONTROL = 0, 1


class ProbeWaits:
    def __init__(self):
        self.lock = threading.Lock()
        self.epoch = secrets.token_hex(8)
        self.rings: dict[uuid.UUID, list[int]] = {}
        self.screens: set[uuid.UUID] = set()  # asked to show its screen; told once
        self.loads: set[uuid.UUID] = set()  # asked for its load every 2 s (1.19.0); told once
        self.waiting: dict[uuid.UUID, tuple[asyncio.AbstractEventLoop, asyncio.Event]] = {}

    def cursor(self, probe_id):
        preview, control = self.rings.get(probe_id, (0, 0))
        return f"{self.epoch}:{preview}:{control}"

    def ring(self, probe_id, *kinds):
        with self.lock:
            rings = self.rings.setdefault(probe_id, [0, 0])
            for kind in kinds:
                rings[kind] += 1
            waiter = self.waiting.get(probe_id)
        self.release(waiter)

    def ask_screen(self, probe_id):
        with self.lock:
            self.screens.add(probe_id)
            waiter = self.waiting.get(probe_id)
        self.release(waiter)

    def ask_load(self, probe_id):
        with self.lock:
            self.loads.add(probe_id)
            waiter = self.waiting.get(probe_id)
        self.release(waiter)

    @staticmethod
    def release(waiter):
        if waiter:
            loop, bell = waiter
            try:
                loop.call_soon_threadsafe(bell.set)
            except RuntimeError:
                pass  # That event loop is already closed; its request is gone too.

    def answer(self, probe_id, seen):
        """What rang since the cursor; an unknown cursor (restart) means: check everything."""
        with self.lock:
            rings = self.rings.get(probe_id, (0, 0))
            answer = {
                "cursor": self.cursor(probe_id),
                "screen": probe_id in self.screens,
                "load": probe_id in self.loads,
            }
            self.screens.discard(probe_id)
            self.loads.discard(probe_id)
        epoch, _, counters = (seen or "").partition(":")
        if epoch != self.epoch:
            return answer | {"preview": True, "control": True}
        preview, control = (int(x) for x in counters.split(":"))
        return answer | {
            "preview": preview != rings[PREVIEW],
            "control": control != rings[CONTROL],
        }

    async def wait(self, probe_id, seen, hold=None):
        entry = (asyncio.get_running_loop(), asyncio.Event())
        with self.lock:
            # One held request per probe: a reconnecting probe replaces its abandoned one.
            previous, self.waiting[probe_id] = self.waiting.get(probe_id), entry
        self.release(previous)
        try:
            # Registered first, then compared, so a ring in between cannot be missed.
            result = self.answer(probe_id, seen)
            if not any(result[key] for key in ("preview", "control", "screen", "load")):
                try:
                    await asyncio.wait_for(entry[1].wait(), HOLD_S if hold is None else hold)
                except TimeoutError:
                    pass
                result = self.answer(probe_id, seen)
            return result
        finally:
            with self.lock:
                if self.waiting.get(probe_id) is entry:
                    del self.waiting[probe_id]


def watch_commits(sessions, waits):
    """Ring after a commit that concerns a probe, wherever in the API it was made."""

    @event.listens_for(sessions, "after_flush")
    def collect(session, _context):
        probes = session.info.setdefault("ring_probes", set())
        # A new assignment also changes which camera previews the probe may claim.
        previews = session.info.setdefault("ring_previews", set())
        locations = set()
        for item in session.new:
            if isinstance(item, ProbeCommand):
                probes.add(item.probe_id)
        for item in session.dirty:
            if isinstance(item, Probe):
                state = inspect(item)
                if any(state.attrs[name].history.has_changes() for name in WATCHED):
                    probes.add(item.id)
                    previews.add(item.id)
            elif isinstance(item, Location):
                if inspect(item).attrs.config_version.history.has_changes():
                    locations.add(item.id)
        if locations:
            probes.update(
                session.connection().scalars(
                    select(Probe.id)
                    .where(Probe.location_id.in_(locations))
                    .union(
                        select(ProbeExtraLocation.probe_id).where(
                            ProbeExtraLocation.location_id.in_(locations)
                        )
                    )
                )
            )

    @event.listens_for(sessions, "after_commit")
    def ring(session):
        probes = session.info.pop("ring_probes", set())
        previews = session.info.pop("ring_previews", set())
        for probe_id in probes | previews:  # together, so one answer carries both
            kinds = [CONTROL] * (probe_id in probes) + [PREVIEW] * (probe_id in previews)
            waits.ring(probe_id, *kinds)

    @event.listens_for(sessions, "after_rollback")
    def forget(session):
        session.info.pop("ring_probes", None)
        session.info.pop("ring_previews", None)
