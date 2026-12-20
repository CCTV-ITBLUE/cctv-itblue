"""Short-lived, operator-initiated camera tests outside the monitoring history."""

import asyncio
import base64
import binascii
import hashlib
import json
import threading
import time
import unicodedata
import uuid
from dataclasses import dataclass, field
from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import Field, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from agent.image_limits import MAX_JPEG_BASE64, MAX_JPEG_BYTES
from app.kernel import thumbnails
from app.kernel.database import get_db
from app.kernel.models import Device, Location, Operator, Probe, ProbeStatus
from app.kernel.probe_wait import PREVIEW, ProbeWaits
from app.kernel.schemas import ApiModel, CameraConnection, valid_ip, valid_rtsp_path
from app.kernel.security import can_see, cipher, require_member, require_operator
from app.kernel.services import served_locations, serves

router = APIRouter(prefix="/api/v1")
TEST_TIMEOUT = 75
POLL_FRESHNESS = 90
MAX_SNAPSHOTS = 32
LIVE_VIEWER_TIMEOUT = 15
FRAME_HOLD = 10  # shorter than the viewer timeout, so a waiting viewer never expires
VIEW_LIMIT = 360  # one view; the panel asks "still watching?" earlier and starts another
MAX_VIEWERS = 8  # of one camera; the probe sends the picture once for all of them
MAX_LIVE_PER_PROBE = 4
LIVE_SILENCE = 40  # no picture for this long: the probe restarted or lost the camera


class PreviewRequest(CameraConnection):
    location_id: uuid.UUID
    device_id: uuid.UUID | None = None
    read_parameters: bool = False


class DiscoveryRequest(ApiModel):
    location_id: uuid.UUID
    ip_address: str
    rtsp_port: int = Field(default=554, ge=1, le=65535)
    rtsp_path: str = Field(default="/", min_length=1, max_length=300)
    onvif_port: int = Field(default=80, ge=1, le=65535)
    onvif_tls: bool = False
    _ip = field_validator("ip_address")(valid_ip)
    _path = field_validator("rtsp_path")(valid_rtsp_path)


class DetectedConnection(ApiModel):
    protocol: Literal["onvif", "rtsp"]
    port: int = Field(ge=1, le=65535)
    certainty: Literal["confirmed", "auth_required", "possible_onvif"]
    tls: bool = False
    path: str | None = Field(default=None, max_length=300)
    requires_login: bool | None = None
    suggested_kind: Literal["recorder"] | None = None

    _path = field_validator("path")(valid_rtsp_path)


class LiveOptions(ApiModel):
    profile_token: str | None = Field(default=None, min_length=1, max_length=160)


class VideoProfile(ApiModel):
    token: str = Field(min_length=1, max_length=160)
    name: str = Field(max_length=120)
    codec: str = Field(max_length=24)
    width: int | None
    height: int | None
    fps: int | None
    bitrate_kbps: int | None


class CameraParameters(ApiModel):
    manufacturer: str = Field(max_length=120)
    model: str = Field(max_length=100)
    firmware: str = Field(max_length=120)
    serial_number: str = Field(max_length=150)
    profiles: list[VideoProfile] = Field(max_length=24)


class RecorderCheck(ApiModel):
    operation: str = Field(max_length=60)
    state: str = Field(max_length=40)
    http_status: int | None = Field(default=None, ge=100, le=599)


class RecorderRecording(ApiModel):
    name: str = Field(max_length=120)
    latest_recording: str = Field(max_length=120)
    status: str = Field(max_length=120)


class RecorderDisk(ApiModel):
    id: int = Field(ge=0)
    total_mb: int | None = Field(ge=0)
    free_mb: int | None = Field(ge=0)
    status_code: int | None = Field(ge=0)
    smart_status: str | None = Field(default=None, max_length=80)


class RecorderChannel(ApiModel):
    id: int = Field(ge=0)
    status_code: int | None = Field(ge=0)
    record_type: int | None = Field(ge=0)
    bitrate_kbps: int | None = Field(ge=0)


class RecorderSource(ApiModel):
    """A camera input as the recorder itself reports it."""

    id: int = Field(ge=0, le=2**31 - 1)
    name: str = Field(max_length=100)
    address: str = Field(max_length=128)
    online: bool | None
    recording: bool | None
    searched: bool
    last_recording_age_s: int | None = Field(ge=0, le=10**8)


class RecorderPlayback(ApiModel):
    channel: int = Field(ge=0)
    outcome: Literal["ok", "failed", "unavailable", "no_recording"]


class RecorderCoverage(ApiModel):
    channel: int = Field(ge=0)
    oldest_day: date | None
    missing_days: int = Field(ge=0, le=10000)


def printable(value):
    """Names typed into a recorder may hold characters that the database refuses."""
    if isinstance(value, str):
        return "".join(" " if unicodedata.category(x) in {"Cc", "Cs"} else x for x in value)
    if isinstance(value, dict):
        return {key: printable(item) for key, item in value.items()}
    return [printable(item) for item in value] if isinstance(value, list) else value


class RecorderInspection(ApiModel):
    @model_validator(mode="before")
    @classmethod
    def clean(cls, value):
        return printable(value)

    checks: list[RecorderCheck] = Field(max_length=24)
    recordings: list[RecorderRecording] = Field(max_length=8)
    manufacturer: str = Field(default="", max_length=120)
    model: str = Field(default="", max_length=120)
    firmware: str = Field(default="", max_length=120)
    storage_configurations: int | None = Field(default=None, ge=0)
    video_sources: int | None = Field(default=None, ge=0)
    recording_count: int | None = Field(default=None, ge=0)
    recording_jobs: int | None = Field(default=None, ge=0)
    oldest_recording: str = Field(default="", max_length=120)
    latest_recording: str = Field(default="", max_length=120)
    disks: list[RecorderDisk] | None = Field(default=None, max_length=128)
    channel_statuses: list[RecorderChannel] | None = Field(default=None, max_length=128)
    other_storage: bool | None = None
    clock_skew_s: int | None = Field(default=None, ge=-(10**10), le=10**10)
    channels: list[RecorderSource] | None = Field(default=None, max_length=128)
    playback: RecorderPlayback | None = None
    coverage: RecorderCoverage | None = None


class PreviewResult(ApiModel):
    outcome: Literal["online", "offline", "auth_error", "stream_error", "unknown"]
    detail: (
        Literal[
            "onvif_auth",
            "onvif_clock",
            "onvif_fault",
            "onvif_no_media",
            "onvif_response",
            "onvif_timeout",
            "onvif_transport",
            "onvif_unsupported",
            "onvif_no_profile",
            "onvif_no_stream",
            "rtsp_unreachable",
            "rtsp_response",
        ]
        | None
    ) = None
    onvif_operation: (
        Literal["GetDeviceInformation", "GetCapabilities", "GetProfiles", "GetStreamUri"] | None
    ) = None
    onvif_http_status: int | None = Field(default=None, ge=100, le=599)
    image: str | None = Field(default=None, max_length=MAX_JPEG_BASE64)
    parameters: CameraParameters | None = None
    connections: list[DetectedConnection] | None = Field(default=None, max_length=12)
    recorder_inspection: RecorderInspection | None = None


@dataclass
class Viewer:
    operator_id: uuid.UUID
    expires_at: float
    ends_at: float
    bell: tuple[asyncio.AbstractEventLoop, asyncio.Event] | None = None


@dataclass
class Preview:
    probe_id: uuid.UUID
    location_id: uuid.UUID
    operator_id: uuid.UUID
    expires_at: float
    task: dict | None
    state: str = "pending"
    outcome: str | None = None
    detail: str | None = None
    onvif_operation: str | None = None
    onvif_http_status: int | None = None
    snapshot: bool = False
    image: bytes | None = None
    live: bool = False
    image_version: int = 0
    read_parameters: bool = False
    parameters: CameraParameters | None = None
    discover: bool = False
    connections: list[DetectedConnection] | None = None
    inspect_recorder: bool = False
    recorder_inspection: RecorderInspection | None = None
    standing: uuid.UUID | None = None  # where the probe stood when it took the job
    key: str = ""  # same camera, stream and settings: viewers share one live job
    viewers: dict[uuid.UUID, Viewer] = field(default_factory=dict)
    heard_at: float = field(default_factory=time.monotonic)

    def ring(self):
        for viewer in self.viewers.values():
            ProbeWaits.release(viewer.bell)


class CameraPreviews:
    def __init__(self):
        self.lock = threading.Lock()
        self.jobs: dict[uuid.UUID, Preview] = {}
        # probe -> (fresh until, what it supports, live streams at once)
        self.polls: dict[uuid.UUID, tuple[float, frozenset[str], int]] = {}

    def prune(self, now):
        for job in self.jobs.values():
            if job.live:
                for key in [k for k, v in job.viewers.items() if v.expires_at <= now]:
                    ProbeWaits.release(job.viewers.pop(key).bell)
                if job.state != "completed" and now - job.heard_at > LIVE_SILENCE:
                    # Otherwise every new viewer would join the same dead stream.
                    job.state, job.outcome, job.image = "completed", "stream_error", None
                    job.task = None  # Too late for the probe to take it.
                    job.ring()
        self.jobs = {
            key: job
            for key, job in self.jobs.items()
            if (job.viewers if job.live else job.expires_at > now)
        }
        self.polls = {key: poll for key, poll in self.polls.items() if poll[0] > now}

    def drop(self, probe_id, location_ids):
        """The probe no longer tests these locations: its frames and results are refused."""
        with self.lock:
            for job in self.jobs.values():
                if (
                    job.probe_id == probe_id
                    and job.location_id in location_ids
                    and job.state != "completed"
                ):
                    job.state, job.outcome, job.image = "completed", "stream_error", None
                    job.task = None
                    job.ring()

    def operator_job(self, preview_id, operator_id):
        self.prune(time.monotonic())
        job = self.jobs.get(preview_id)
        if not job or job.operator_id != operator_id:
            raise HTTPException(404, "Test wygasł lub jest niedostępny")
        return job

    def view(self, viewer_id, operator_id, *, extend=False):
        """The live job and this viewer of it. The probe knows only the job, never a viewer."""
        now = time.monotonic()
        self.prune(now)
        for job in self.jobs.values():
            viewer = job.viewers.get(viewer_id)
            if viewer and viewer.operator_id == operator_id:
                if extend and job.state != "completed":
                    viewer.expires_at = min(now + LIVE_VIEWER_TIMEOUT, viewer.ends_at)
                return job, viewer
        raise HTTPException(404, "Podgląd wygasł lub jest niedostępny")

    @staticmethod
    def add_viewer(job, operator_id):
        now, viewer_id = time.monotonic(), uuid.uuid4()
        job.viewers[viewer_id] = Viewer(operator_id, now + LIVE_VIEWER_TIMEOUT, now + VIEW_LIMIT)
        return viewer_id


def enqueue(
    request,
    db,
    operator,
    location_id,
    task,
    *,
    snapshot=False,
    live=False,
    read_parameters=False,
    discover=False,
    inspect_recorder=False,
):
    location = db.get(Location, location_id)
    if not location or location.archived_at:
        raise HTTPException(404, "Nie znaleziono aktywnej lokalizacji")
    probe = db.scalar(
        select(Probe).where(
            serves(location.id),
            Probe.draining_at.is_(None),
            Probe.is_primary.is_(True),
            Probe.archived_at.is_(None),
            Probe.token_revoked.is_(False),
            Probe.status == ProbeStatus.ONLINE,
        )
    )
    if probe is None:
        raise HTTPException(409, "Wybierz lokalizację z działającą sondą")
    previews = request.app.state.camera_previews
    now = time.monotonic()
    with previews.lock:
        previews.prune(now)
        poll = previews.polls.get(probe.id)
        if not poll:
            raise HTTPException(409, "Sonda nie odbiera testów. Sprawdź sondę i jej wersję.")
        supported = poll[1]
        if snapshot and "Snapshot" not in supported:
            raise HTTPException(409, "Zaktualizuj sondę, aby mogła wysyłać obraz.")
        if live and "Live" not in supported:
            raise HTTPException(409, "Zaktualizuj sondę, aby uruchomić podgląd na żywo.")
        if read_parameters and "Parameters" not in supported:
            raise HTTPException(409, "Zaktualizuj sondę, aby odczytać parametry kamery.")
        if discover and "Discovery" not in supported:
            raise HTTPException(409, "Zaktualizuj sondę, aby wykrywać połączenie z kamerą.")
        if inspect_recorder and "Recorder" not in supported:
            raise HTTPException(409, "Zaktualizuj sondę, aby odczytać rejestrator.")
        active = [
            job
            for job in previews.jobs.values()
            if job.probe_id == probe.id and job.live == live and job.state != "completed"
        ]
        key = hashlib.sha256(json.dumps(task, sort_keys=True).encode()).hexdigest() if live else ""
        for job in active if live else ():
            if job.key == key and job.location_id == location.id:
                if len(job.viewers) >= MAX_VIEWERS:
                    raise HTTPException(409, "Tę kamerę ogląda już maksymalna liczba osób")
                return {"id": previews.add_viewer(job, operator.id)}
        if live and len(active) >= poll[2]:
            raise HTTPException(
                409,
                f"Limit podglądów z tej sondy naraz: {poll[2]}. Zamknij inny podgląd i ponów.",
            )
        if active and not live:
            raise HTTPException(409, "Sonda ma już aktywne zlecenie tego typu")
        if len(previews.jobs) >= 512 or (
            (snapshot or live)
            and sum(job.snapshot or job.live for job in previews.jobs.values()) >= MAX_SNAPSHOTS
        ):
            raise HTTPException(429, "Zbyt wiele testów połączenia. Spróbuj za chwilę.")
        preview_id = uuid.uuid4()
        job = previews.jobs[preview_id] = Preview(
            probe.id,
            location.id,
            operator.id,
            now + TEST_TIMEOUT,  # a live job lasts as long as it has viewers
            task,
            key=key,
            snapshot=snapshot,
            live=live,
            read_parameters=read_parameters,
            discover=discover,
            inspect_recorder=inspect_recorder,
        )
        answer = previews.add_viewer(job, operator.id) if live else preview_id
    request.app.state.probe_waits.ring(probe.id, PREVIEW)
    return {"id": answer}


@router.post("/camera-previews/discover", status_code=202)
def request_discovery(
    body: DiscoveryRequest,
    request: Request,
    operator: Annotated[Operator, Depends(require_operator)],
    db: Annotated[Session, Depends(get_db)],
):
    return enqueue(
        request,
        db,
        operator,
        body.location_id,
        body.model_dump(exclude={"location_id"}),
        discover=True,
    )


@router.post("/camera-previews", status_code=202)
def create_preview(
    body: PreviewRequest,
    request: Request,
    operator: Annotated[Operator, Depends(require_operator)],
    db: Annotated[Session, Depends(get_db)],
):
    device = db.get(Device, body.device_id) if body.device_id else None
    if body.device_id and (
        not device or device.archived_at or device.location_id != body.location_id
    ):
        raise HTTPException(404, "Nie znaleziono kamery w tej lokalizacji")
    encrypted = (
        cipher(request).encrypt(body.password.get_secret_value().encode()).decode()
        if body.password is not None
        else device.password_encrypted
        if device
        else None
    )
    task = body.model_dump(exclude={"location_id", "device_id", "password", "read_parameters"})
    if body.read_parameters:
        task["camera_profile"] = "onvif"
    task["password_encrypted"] = encrypted
    return enqueue(
        request, db, operator, body.location_id, task, read_parameters=body.read_parameters
    )


@router.post("/devices/{device_id}/snapshot", status_code=202)
def request_snapshot(
    device_id: uuid.UUID,
    request: Request,
    operator: Annotated[Operator, Depends(require_member)],
    db: Annotated[Session, Depends(get_db)],
):
    return request_camera_image(device_id, request, operator, db, live=False)


@router.post("/devices/{device_id}/live", status_code=202)
def request_live(
    device_id: uuid.UUID,
    request: Request,
    operator: Annotated[Operator, Depends(require_member)],
    db: Annotated[Session, Depends(get_db)],
    options: LiveOptions | None = None,
):
    return request_camera_image(
        device_id,
        request,
        operator,
        db,
        live=True,
        profile_token=options.profile_token if options else None,
    )


def request_camera_image(device_id, request, operator, db, *, live, profile_token=None):
    device = db.get(Device, device_id)
    if not device or device.archived_at or not can_see(db, operator, device.location_id):
        raise HTTPException(404, "Nie znaleziono kamery")
    if not device.is_active or device.auth_suspended_at:
        raise HTTPException(409, "Włącz kamerę i odblokuj jej testy, aby pobrać obraz")
    task = {
        key: getattr(device, key)
        for key in (
            "ip_address",
            "rtsp_port",
            "rtsp_path",
            "camera_profile",
            "onvif_port",
            "onvif_tls",
            "username",
            "password_encrypted",
        )
    }
    if profile_token is not None:
        task["camera_profile"] = "onvif"
        task["profile_token"] = profile_token
    return enqueue(request, db, operator, device.location_id, task, snapshot=not live, live=live)


@router.get("/camera-previews/{preview_id}")
def preview_status(
    preview_id: uuid.UUID,
    request: Request,
    operator: Annotated[Operator, Depends(require_member)],
):
    previews = request.app.state.camera_previews
    with previews.lock:
        job = previews.operator_job(preview_id, operator.id)
        result = {"state": job.state, "outcome": job.outcome}
        if job.detail:
            result["detail"] = job.detail
        if job.onvif_operation is not None:
            result["onvif_operation"] = job.onvif_operation
        if job.onvif_http_status is not None:
            result["onvif_http_status"] = job.onvif_http_status
        if job.snapshot:
            result["image_available"] = job.image is not None
        if job.parameters is not None:
            result["parameters"] = job.parameters
        if job.connections is not None:
            result["connections"] = job.connections
        if job.recorder_inspection is not None:
            result["recorder_inspection"] = job.recorder_inspection
        return result


@router.get("/camera-previews/{preview_id}/image")
def snapshot_image(
    preview_id: uuid.UUID,
    request: Request,
    operator: Annotated[Operator, Depends(require_member)],
):
    previews = request.app.state.camera_previews
    with previews.lock:
        job = previews.operator_job(preview_id, operator.id)
        if job.live or job.image is None:
            raise HTTPException(404, "Obraz jest niedostępny")
        jpeg = job.image
    return Response(content=jpeg, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@router.post("/camera-previews/{preview_id}/watch")
def watch_live(
    preview_id: uuid.UUID,
    request: Request,
    operator: Annotated[Operator, Depends(require_member)],
):
    previews = request.app.state.camera_previews
    with previews.lock:
        job, _viewer = previews.view(preview_id, operator.id, extend=True)
        return {
            "state": job.state,
            "outcome": job.outcome,
            "detail": job.detail,
            "onvif_operation": job.onvif_operation,
            "onvif_http_status": job.onvif_http_status,
            "image_version": job.image_version,
        }


@router.delete("/camera-previews/{preview_id}/watch", status_code=204)
def stop_live(
    preview_id: uuid.UUID,
    request: Request,
    operator: Annotated[Operator, Depends(require_member)],
):
    previews = request.app.state.camera_previews
    with previews.lock:
        try:
            job, viewer = previews.view(preview_id, operator.id)
        except HTTPException:
            return  # Already gone.
        del job.viewers[preview_id]
        ProbeWaits.release(viewer.bell)
        previews.prune(time.monotonic())


def watching_operator(
    operator: Annotated[Operator, Depends(require_member)],
    db: Annotated[Session, Depends(get_db)],
):
    """Check the session for every frame, but hold no database connection while waiting."""
    operator_id = operator.id
    db.rollback()
    db.close()
    return operator_id


@router.get("/camera-previews/{preview_id}/frame")
async def next_frame(
    preview_id: uuid.UUID,
    request: Request,
    operator_id: Annotated[uuid.UUID, Depends(watching_operator)],
    after: Annotated[int, Query(ge=0)] = 0,
):
    """The newest frame after the given one, as soon as it arrives. 204: ask /watch why not."""
    previews = request.app.state.camera_previews
    bell = (asyncio.get_running_loop(), asyncio.Event())

    def ready(job):
        return job.state == "completed" or (job.image is not None and job.image_version > after)

    with previews.lock:
        job, viewer = previews.view(preview_id, operator_id, extend=True)
        waiting = not ready(job)
        if waiting:
            previous, viewer.bell = viewer.bell, bell
            ProbeWaits.release(previous)  # One waiting request per viewer.
    if waiting:
        try:
            await asyncio.wait_for(bell[1].wait(), FRAME_HOLD)
        except TimeoutError:
            pass
        finally:
            with previews.lock:
                if viewer.bell is bell:
                    viewer.bell = None
    with previews.lock:
        job, viewer = previews.view(preview_id, operator_id, extend=True)
        if job.state == "completed" or not ready(job):
            return Response(status_code=204, headers={"Cache-Control": "no-store"})
        jpeg, version = job.image, job.image_version
    return Response(
        content=jpeg,
        media_type="image/jpeg",
        headers={"Cache-Control": "no-store", "X-Frame-Version": str(version)},
    )


def valid_jpeg(image):
    return (
        len(image) <= MAX_JPEG_BYTES
        and image.startswith(b"\xff\xd8")
        and image.endswith(b"\xff\xd9")
    )


async def upload_frame(
    preview_id: uuid.UUID,
    request: Request,
    probe: Probe,
):
    jpeg = await request.body()
    # Empty: the probe has no picture yet and asks whether anybody is still watching.
    if jpeg and not valid_jpeg(jpeg):
        raise HTTPException(422, "Nieprawidłowa klatka JPEG")
    previews = request.app.state.camera_previews
    with previews.lock:
        previews.prune(time.monotonic())
        job = previews.jobs.get(preview_id)
        if not job or job.probe_id != probe.id or job.standing != probe.location_id:
            return {"active": False}
        if not job.live or job.state != "running":
            return {"active": False}
        job.heard_at = time.monotonic()
        if not jpeg:
            return {"active": True}
        job.image = jpeg
        job.image_version += 1
        job.ring()
        return {"active": True}


def claim_preview(
    request: Request,
    probe: Probe,
    db: Annotated[Session, Depends(get_db)],
):
    previews = request.app.state.camera_previews
    places = {x.id for x in served_locations(db, probe)}
    now = time.monotonic()
    with previews.lock:
        previews.prune(now)
        if probe.location_id not in places or probe.draining_at:
            return {"test": None}
        supported = frozenset(
            name
            for name in ("Snapshot", "Live", "Parameters", "Discovery", "Recorder", "Thumbnails")
            if request.headers.get("X-Probe-" + name) == "1"
        )
        # Added in agent 0.8.0; an older one shows a single camera at a time.
        declared = request.headers.get("X-Probe-Live-Streams", "1")
        streams = int(declared) if declared in {"1", "2", "3", "4"} else 1
        previews.polls[probe.id] = (
            now + POLL_FRESHNESS,
            supported,
            min(streams, MAX_LIVE_PER_PROBE),
        )
        for preview_id, job in previews.jobs.items():
            if job.probe_id != probe.id or job.location_id not in places or job.task is None:
                continue
            if job.snapshot and "Snapshot" not in supported:
                continue
            if job.live and "Live" not in supported:
                continue
            if job.read_parameters and "Parameters" not in supported:
                continue
            if job.discover and "Discovery" not in supported:
                continue
            if job.inspect_recorder and "Recorder" not in supported:
                continue
            task = dict(job.task)
            if not job.discover:
                encrypted = task.pop("password_encrypted")
                task["password"] = (
                    cipher(request).decrypt(encrypted.encode()).decode() if encrypted else None
                )
            job.task = None
            job.state = "running"
            job.standing = probe.location_id
            job.heard_at = now
            return {
                "test": {
                    "id": preview_id,
                    "task": task,
                    "snapshot": job.snapshot,
                    "live": job.live,
                    "read_parameters": job.read_parameters,
                    "discover": job.discover,
                    "inspect_recorder": job.inspect_recorder,
                }
            }
    # Thumbnails after any work a person waits for in a window.
    return {"test": thumbnails.claim(request, probe, db, supported)}


def finish_preview(
    preview_id: uuid.UUID,
    body: PreviewResult,
    request: Request,
    probe: Probe,
):
    previews = request.app.state.camera_previews
    with previews.lock:
        previews.prune(time.monotonic())
        job = previews.jobs.get(preview_id)
        if not job or job.probe_id != probe.id or job.standing != probe.location_id:
            raise HTTPException(404, "Test wygasł lub jest niedostępny")
        if job.state == "pending":
            raise HTTPException(409, "Sonda nie pobrała testu")
        if job.state == "running":
            if job.inspect_recorder != (body.recorder_inspection is not None):
                raise HTTPException(422, "Wynik odczytu rejestratora nie pasuje do zlecenia")
            if job.discover != (body.connections is not None):
                raise HTTPException(422, "Wynik wykrywania nie pasuje do zlecenia")
            if body.parameters is not None and (
                not job.read_parameters or body.outcome != "online"
            ):
                raise HTTPException(422, "Parametry nie pasują do zlecenia")
            if job.read_parameters and body.outcome == "online" and body.parameters is None:
                raise HTTPException(422, "Brak parametrów kamery")
            if body.image is not None:
                if not job.snapshot or body.outcome != "online":
                    raise HTTPException(422, "Obraz nie pasuje do zlecenia")
                try:
                    image = base64.b64decode(body.image, validate=True)
                except (ValueError, binascii.Error):
                    raise HTTPException(422, "Nieprawidłowy obraz") from None
                if not valid_jpeg(image):
                    raise HTTPException(422, "Nieprawidłowy obraz JPEG")
                job.image = image
            elif job.snapshot and body.outcome == "online":
                raise HTTPException(422, "Brak klatki JPEG")
            job.state = "completed"
            job.outcome = body.outcome
            job.detail = body.detail
            job.onvif_operation = body.onvif_operation
            job.onvif_http_status = body.onvif_http_status
            job.parameters = body.parameters
            job.connections = body.connections
            job.recorder_inspection = body.recorder_inspection
            job.image = None if job.live else job.image
            job.ring()
    return {"ok": True}
