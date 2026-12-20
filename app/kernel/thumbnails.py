"""Camera thumbnails: small pictures taken only while somebody looks at the panel.

The panel asks for the thumbnails of one location. Fresh ones come from memory; for the rest the
central gives the probe one job with all of those cameras. The probe answers with a small JPEG per
camera (from picture watching when it has a fresh frame, otherwise from a short connection).
Pictures live only in this process's memory, for a few minutes, never in the database, backups
or logs, and only people who see the location get them.
"""

import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Annotated

from cryptography.fernet import InvalidToken
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from agent.image_limits import THUMB_MAX_BYTES
from app.kernel.database import get_db
from app.kernel.models import Device, Location, Operator, Probe, ProbeStatus
from app.kernel.probe_wait import PREVIEW
from app.kernel.schemas import ApiModel
from app.kernel.security import can_see, cipher, require_member
from app.kernel.services import served_locations, serves

router = APIRouter(prefix="/api/v1")
FRESH_S = 150  # the panel asks every 3 minutes: a thumbnail this young is not taken again
KEEP_S = 300  # then it is forgotten
AGAIN_S = 15  # "Odśwież obraz": not more often than this for one camera
JOB_S = 90  # the probe has this long for the whole job
MAX_CAMERAS = 500  # on one screen
JOB_CAMERAS = 12  # in one job: the next ones come with the next question
STEP_S = 30  # each picture gives the probe this long for the next one
MAX_BYTES = 10 * 1024 * 1024  # all thumbnails in memory together
TASK_KEYS = (
    "ip_address",
    "rtsp_port",
    "rtsp_path",
    "camera_profile",
    "onvif_port",
    "onvif_tls",
    "username",
    "password_encrypted",
)


class ThumbnailRequest(ApiModel):
    device_ids: list[uuid.UUID] | None = Field(default=None, max_length=MAX_CAMERAS)
    again: bool = False  # the person pressed "Odśwież obraz"


@dataclass
class Thumb:
    jpeg: bytes
    taken_at: datetime
    stored: float  # monotonic


@dataclass
class ThumbJob:
    probe_id: uuid.UUID
    location_id: uuid.UUID
    tasks: dict  # device id -> camera connection (password still encrypted)
    expires_at: float
    claimed: bool = False
    standing: uuid.UUID | None = None
    answered: set = field(default_factory=set)


class Thumbnails:
    def __init__(self):
        self.lock = threading.Lock()
        self.pictures: dict[uuid.UUID, Thumb] = {}
        self.jobs: dict[uuid.UUID, ThumbJob] = {}
        self.missed: dict[uuid.UUID, float] = {}  # no picture: not asked again too soon

    def prune(self, now):
        self.pictures = {k: v for k, v in self.pictures.items() if now - v.stored < KEEP_S}
        self.missed = {k: v for k, v in self.missed.items() if now - v < KEEP_S}
        self.jobs = {
            k: job
            for k, job in self.jobs.items()
            if job.expires_at > now and len(job.answered) < len(job.tasks)
        }

    def tried(self, device_id, now):
        """Seconds since the last picture or failed try of this camera."""
        times = [self.missed.get(device_id)]
        if device_id in self.pictures:
            times.append(self.pictures[device_id].stored)
        times = [t for t in times if t is not None]
        return now - max(times) if times else float("inf")

    def store(self, device_id, jpeg, now):
        self.missed.pop(device_id, None)
        self.pictures[device_id] = Thumb(jpeg, datetime.now(UTC), now)
        total = sum(len(x.jpeg) for x in self.pictures.values())
        for key, old in sorted(self.pictures.items(), key=lambda item: item[1].stored):
            if total <= MAX_BYTES:
                break
            total -= len(old.jpeg)
            del self.pictures[key]

    def drop(self, probe_id, location_ids):
        """The probe no longer tests these locations: its unfinished jobs end."""
        with self.lock:
            for key in [
                k
                for k, job in self.jobs.items()
                if job.probe_id == probe_id and job.location_id in location_ids
            ]:
                del self.jobs[key]


def probe_of(db, location):
    return db.scalar(
        select(Probe).where(
            serves(location.id),
            Probe.draining_at.is_(None),
            Probe.is_primary.is_(True),
            Probe.archived_at.is_(None),
            Probe.token_revoked.is_(False),
            Probe.status == ProbeStatus.ONLINE,
        )
    )


def answer(store, devices, pending, supported):
    return {
        "thumbnails": {
            str(d.id): {"at": store.pictures[d.id].taken_at.isoformat(timespec="seconds")}
            for d in devices
            if d.id in store.pictures
        },
        "pending": pending,
        "supported": supported,
    }


@router.post("/locations/{location_id}/thumbnails")
def ask_thumbnails(
    location_id: uuid.UUID,
    request: Request,
    operator: Annotated[Operator, Depends(require_member)],
    db: Annotated[Session, Depends(get_db)],
    body: ThumbnailRequest | None = None,
):
    body = body or ThumbnailRequest()
    location = db.get(Location, location_id)
    if not location or location.archived_at or not can_see(db, operator, location.id):
        raise HTTPException(404, "Nie znaleziono lokalizacji")
    query = select(Device).where(
        Device.location_id == location.id,
        Device.archived_at.is_(None),
        Device.is_active.is_(True),
        # A refused password: more logins could lock the camera; the tests are frozen too.
        Device.auth_suspended_at.is_(None),
    )
    if body.device_ids is not None:
        query = query.where(Device.id.in_(body.device_ids))
    devices = db.scalars(query.order_by(Device.name).limit(MAX_CAMERAS)).all()
    probe = probe_of(db, location)
    previews = request.app.state.camera_previews
    store = request.app.state.thumbnails
    now = time.monotonic()
    with previews.lock:
        previews.prune(now)
        poll = previews.polls.get(probe.id) if probe else None
    # None: the probe has not asked for work lately (busy or away), so nobody can tell its version.
    supported = None if not poll else "Thumbnails" in poll[1]
    with store.lock:
        store.prune(now)
        running = any(job.location_id == location.id for job in store.jobs.values())
        # "Odśwież obraz" is for one camera; a whole location keeps the usual pace.
        one = body.again and body.device_ids is not None and len(body.device_ids) == 1
        limit = AGAIN_S if one else FRESH_S
        # Never tried (or tried longest ago) first, so a big location gets every camera in turn.
        wanted = sorted(
            (d for d in devices if store.tried(d.id, now) >= limit),
            key=lambda d: -store.tried(d.id, now),
        )[:JOB_CAMERAS]
        if not supported or running or not wanted:
            return answer(store, devices, running, supported)
        store.jobs[uuid.uuid4()] = ThumbJob(
            probe.id,
            location.id,
            {d.id: {key: getattr(d, key) for key in TASK_KEYS} for d in wanted},
            now + JOB_S,
        )
        result = answer(store, devices, True, supported)
    request.app.state.probe_waits.ring(probe.id, PREVIEW)
    return result


@router.get("/devices/{device_id}/thumbnail")
def thumbnail(
    device_id: uuid.UUID,
    request: Request,
    operator: Annotated[Operator, Depends(require_member)],
    db: Annotated[Session, Depends(get_db)],
):
    device = db.get(Device, device_id)
    if not device or device.archived_at or not can_see(db, operator, device.location_id):
        raise HTTPException(404, "Nie znaleziono kamery")
    store = request.app.state.thumbnails
    with store.lock:
        store.prune(time.monotonic())
        picture = store.pictures.get(device.id)
    if picture is None:
        raise HTTPException(404, "Brak obrazu")
    return Response(
        content=picture.jpeg,
        media_type="image/jpeg",
        headers={
            "Cache-Control": "private, no-store",
            "X-Taken-At": picture.taken_at.isoformat(timespec="seconds"),
        },
    )


# The probe's side: called from claim_preview and its own upload route in probe_v2_api.


def claim(request, probe, db, supported):
    """A thumbnail job for this probe, with the passwords it needs, or None."""
    if "Thumbnails" not in supported:
        return None
    store = request.app.state.thumbnails
    places = {x.id for x in served_locations(db, probe)}
    with store.lock:
        store.prune(time.monotonic())
        for job_id, job in store.jobs.items():
            if job.probe_id != probe.id or job.claimed or job.location_id not in places:
                continue
            items = []
            now = time.monotonic()
            for device_id, task in list(job.tasks.items()):
                task = dict(task)
                encrypted = task.pop("password_encrypted")
                try:
                    task["password"] = (
                        cipher(request).decrypt(encrypted.encode()).decode() if encrypted else None
                    )
                except InvalidToken:  # a password the central cannot read: no picture
                    del job.tasks[device_id]
                    store.missed[device_id] = now
                    continue
                items.append({"device_id": device_id, "task": {"id": device_id, **task}})
            job.claimed, job.standing = True, probe.location_id
            job.expires_at = now + JOB_S  # counted from now: the probe may have been busy
            if not items:
                continue
            return {"id": job_id, "thumbnails": items}
    return None


def valid_thumbnail(image):
    return (
        len(image) <= THUMB_MAX_BYTES
        and image.startswith(b"\xff\xd8")
        and image.endswith(b"\xff\xd9")
    )


async def upload(job_id, device_id, request, probe):
    jpeg = await request.body()
    # Empty: the probe could not take this camera's picture.
    if jpeg and not valid_thumbnail(jpeg):
        raise HTTPException(422, "Nieprawidłowa miniatura JPEG")
    store = request.app.state.thumbnails
    with store.lock:
        now = time.monotonic()
        store.prune(now)
        job = store.jobs.get(job_id)
        if (
            not job
            or not job.claimed
            or job.probe_id != probe.id
            or job.standing != probe.location_id
            or device_id not in job.tasks
        ):
            return {"active": False}
        job.answered.add(device_id)
        job.expires_at = max(job.expires_at, now + STEP_S)
        if jpeg:
            store.store(device_id, jpeg, now)
        else:
            store.missed[device_id] = now
        store.prune(now)
        return {"active": job_id in store.jobs}
