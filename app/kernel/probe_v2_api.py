"""Certificate-authenticated probe data plane behind the dedicated TLS gateway."""

import uuid
from datetime import timedelta
from types import SimpleNamespace
from urllib.parse import unquote_to_bytes

from cryptography import x509
from cryptography.hazmat.primitives import hashes
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import Field
from sqlalchemy import or_, select

from app.kernel import agent_packages, camera_preview, probes, recorders, thumbnails
from app.kernel.database import get_db
from app.kernel.models import Probe, ProbeInvitation, ProbeStatus, utc_now
from app.kernel.probe_enrollment import PEM, issue_certificate
from app.kernel.probe_screen import ScreenPicture
from app.kernel.schemas import (
    ApiModel,
    CommandAck,
    HeartbeatRequest,
    LiveLoad,
    ProbeRegistrationRequest,
    TestResultBatchRequest,
    TestResultBatchResponse,
    TestResultItem,
)
from app.kernel.security import require_probe_gateway
from app.kernel.services import audit

router = APIRouter(prefix="/api/v2/probes")
TASKS_TTL_S = 900


class HeartbeatV2(HeartbeatRequest):
    drained_assignment_id: uuid.UUID | None = None


class ResultV2(TestResultItem):
    assignment_id: uuid.UUID


class ResultsV2(TestResultBatchRequest):
    results: list[ResultV2] = Field(min_length=1, max_length=200)


class WaitRequest(ApiModel):
    cursor: str | None = Field(default=None, pattern=r"^[0-9a-f]{16}:[0-9]{1,15}:[0-9]{1,15}$")


def require_certificate(request: Request, db=Depends(get_db)):
    require_probe_gateway(request)
    forwarded = request.headers.getlist("x-itblue-probe-certificate")
    if len(forwarded) != 1 or len(forwarded[0]) > 4096:
        raise HTTPException(401, "Wymagany certyfikat sondy")
    try:
        cert = x509.load_pem_x509_certificate(unquote_to_bytes(forwarded[0]))
    except ValueError:
        raise HTTPException(401, "Nieprawidłowy certyfikat sondy") from None
    now = utc_now()
    if not cert.not_valid_before_utc <= now < cert.not_valid_after_utc:
        raise HTTPException(403, "Certyfikat sondy wygasł")
    fingerprint = cert.fingerprint(hashes.SHA256()).hex()
    probe = db.scalar(
        select(Probe)
        .where(
            Probe.identity_version == 2,
            or_(
                Probe.certificate_fingerprint == fingerprint,
                Probe.previous_certificate_fingerprint == fingerprint,
            ),
        )
        .with_for_update()
    )
    if not probe or probe.token_revoked or probe.archived_at:
        raise HTTPException(403, "Brak aktywnego certyfikatu sondy")
    if probe.status == ProbeStatus.CONFLICT:
        raise HTTPException(409, "Konflikt tożsamości sondy")
    instances = request.headers.getlist("x-probe-instance")
    try:
        instance = uuid.UUID(instances[0]) if len(instances) == 1 else None
    except ValueError:
        instance = None
    if instance is None:
        raise HTTPException(400, "Wymagany identyfikator instancji")
    if instance != probe.bound_instance_id:
        probe.status = ProbeStatus.CONFLICT
        probe.conflict_seen_at = now
        audit(db, "probe", "probe.conflict", probe.id)
        db.commit()
        raise HTTPException(409, "Konflikt tożsamości sondy")
    request.state.probe_certificate = cert
    request.state.probe_fingerprint = fingerprint
    return probe


def assignment(probe):
    if probe.draining_at:
        state = "draining"
    elif probe.activated_at:
        state = "active"
    elif probe.assignment_id:
        state = "prepared"
    else:
        state = "unassigned"
    return {"assignment_id": probe.assignment_id, "assignment_state": state}


@router.post("/register")
def register(
    body: ProbeRegistrationRequest, probe=Depends(require_certificate), db=Depends(get_db)
):
    if body.instance_id != probe.bound_instance_id:
        raise HTTPException(409, "Niezgodna instancja")
    answer = probes.register_probe(body, probe, db)
    return answer | assignment(probe) | {"protocol_version": 2}


@router.post("/heartbeat")
def heartbeat(
    body: HeartbeatV2, request: Request, probe=Depends(require_certificate), db=Depends(get_db)
):
    if probe.draining_at:
        probe.drained_at = (
            utc_now()
            if probe.assignment_id == body.drained_assignment_id
            and not body.health.queue_pending
            and not body.health.active_camera_tests
            else None
        )
    return probes.heartbeat(body, request, probe, db) | assignment(probe)


@router.get("/tasks")
def tasks(request: Request, probe=Depends(require_certificate), db=Depends(get_db)):
    return probes.tasks(request, probe, db) | assignment(probe) | {"tasks_ttl_s": TASKS_TTL_S}


@router.post("/results", response_model=TestResultBatchResponse)
def results(
    body: ResultsV2, request: Request, probe=Depends(require_certificate), db=Depends(get_db)
):
    return probes.results(body, request, probe, db)


@router.post("/commands/{id}/ack")
def acknowledge(
    id: uuid.UUID, body: CommandAck, probe=Depends(require_certificate), db=Depends(get_db)
):
    return probes.ack(id, body, probe, db)


@router.post("/certificates/renew")
def renew(request: Request, probe=Depends(require_certificate), db=Depends(get_db)):
    row = db.scalar(select(ProbeInvitation).where(ProbeInvitation.probe_id == probe.id))
    if not row:
        raise HTTPException(409, "Brak rejestracji certyfikatu sondy")
    cert = request.state.probe_certificate
    presented = request.state.probe_fingerprint
    if (
        presented == probe.certificate_fingerprint
        and cert.not_valid_after_utc <= utc_now() + timedelta(days=30)
    ):
        replacement = issue_certificate(request.app.state.settings, probe.id, row.public_key_pem)
        if replacement.not_valid_after_utc > cert.not_valid_after_utc + timedelta(days=1):
            probe.previous_certificate_fingerprint = presented
            probe.certificate_fingerprint = replacement.fingerprint(hashes.SHA256()).hex()
            row.certificate_pem = replacement.public_bytes(PEM).decode()
            db.commit()
    return {"certificate": row.certificate_pem}


@router.post("/certificates/confirm")
def confirm(request: Request, probe=Depends(require_certificate), db=Depends(get_db)):
    if request.state.probe_fingerprint != probe.certificate_fingerprint:
        raise HTTPException(400, "Potwierdzenie wymaga najnowszego certyfikatu")
    probe.previous_certificate_fingerprint = None
    db.commit()
    return {"confirmed": True}


def waiting_probe(probe=Depends(require_certificate), db=Depends(get_db)):
    """Authenticate, then give back the row lock and the connection before the long hold."""
    probe_id = probe.id
    db.rollback()
    db.close()
    return probe_id


# Deliberately not a contact: only a heartbeat proves that the probe works and has access.
@router.post("/wait")
async def wait(body: WaitRequest, request: Request, probe_id=Depends(waiting_probe)):
    return await request.app.state.probe_waits.wait(probe_id, body.cursor)


@router.post("/load/live")
def live_load(body: LiveLoad, request: Request, probe_id=Depends(waiting_probe)):
    return {"watched": request.app.state.probe_loads.put(probe_id, body.model_dump(mode="json"))}


@router.post("/screen")
def show_screen(body: ScreenPicture, request: Request, probe_id=Depends(waiting_probe)):
    return {"watched": request.app.state.probe_screens.put(probe_id, body.lines)}


# Operator-initiated camera work needs an assigned location, not running monitoring:
# the first camera is found and checked before the probe is activated.
@router.post("/camera-previews/claim")
def claim_preview(request: Request, probe=Depends(require_certificate), db=Depends(get_db)):
    return camera_preview.claim_preview(request, probe, db)


def frame_probe(probe=Depends(require_certificate), db=Depends(get_db)):
    """Frames are frequent: give back the probe's row lock before the picture is received."""
    identity = SimpleNamespace(id=probe.id, location_id=probe.location_id)
    db.rollback()
    db.close()
    return identity


@router.post("/camera-previews/{preview_id}/frame")
async def upload_frame(preview_id: uuid.UUID, request: Request, probe=Depends(frame_probe)):
    return await camera_preview.upload_frame(preview_id, request, probe)


@router.post("/camera-previews/{job_id}/thumbnails/{device_id}")
async def upload_thumbnail(
    job_id: uuid.UUID, device_id: uuid.UUID, request: Request, probe=Depends(frame_probe)
):
    return await thumbnails.upload(job_id, device_id, request, probe)


@router.post("/camera-previews/{preview_id}/result")
def finish_preview(
    preview_id: uuid.UUID,
    body: camera_preview.PreviewResult,
    request: Request,
    probe=Depends(require_certificate),
):
    return camera_preview.finish_preview(preview_id, body, request, probe)


@router.get("/recorders/next")
def next_recorder(request: Request, probe=Depends(require_certificate), db=Depends(get_db)):
    return recorders.recorder_monitor_task(request, probe, db)


@router.post("/recorders/{recorder_id}/status")
def recorder_status(
    recorder_id: uuid.UUID,
    body: recorders.RecorderMonitorResult,
    probe=Depends(require_certificate),
    db=Depends(get_db),
):
    return recorders.save_recorder_monitor_result(recorder_id, body, probe, db)


@router.get("/agent-package/{version}")
def agent_package(version: str, request: Request, probe=Depends(frame_probe)):
    """A signed program package; the probe checks the signature itself before using it."""
    found = agent_packages.package(request.app.state.settings.agent_packages_dir, version)
    if not found:
        raise HTTPException(404, "Brak paczki")
    return FileResponse(found["tar"], media_type="application/x-tar")
