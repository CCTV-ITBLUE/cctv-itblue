"""Test double: a probe that signs in with a token instead of a client certificate.

The central accepts certificates only. These routes reach the same functions as
app.kernel.probe_v2_api without building a certificate for every test.
"""

import secrets
import uuid

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select

from agent import usage
from agent.main import KEEPALIVE
from agent.main import Probe as Worker
from app.kernel import camera_preview, probes, recorders, thumbnails
from app.kernel.admin import active_item
from app.kernel.database import get_db
from app.kernel.models import Location, Probe, ProbeStatus
from app.kernel.schemas import (
    CommandAck,
    HeartbeatRequest,
    ProbeInput,
    ProbeRegistrationRequest,
    ProbeRegistrationResponse,
    TestResultBatchRequest,
    TestResultBatchResponse,
)
from app.kernel.security import digest, require_operator
from app.kernel.services import audit

router = APIRouter(prefix="/api/v1/probes")


def probe_from_token(request, db):
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not 32 <= len(token) <= 256:
        raise HTTPException(401, "Nieprawidłowy token sondy")
    probe = db.scalar(
        select(Probe)
        .where(Probe.identity_version == 1, Probe.auth_token_hash == digest(token))
        .with_for_update()
    )
    if not probe:
        raise HTTPException(401, "Nieprawidłowy token sondy")
    if probe.token_revoked or probe.archived_at:
        raise HTTPException(403, "Token unieważniony")
    if probe.status == ProbeStatus.CONFLICT:
        raise HTTPException(409, "Konflikt tożsamości sondy")
    return probe


def require_probe(request: Request, db=Depends(get_db)):
    probe = probe_from_token(request, db)
    instance = request.headers.get("x-probe-instance", "")
    if probe.bound_instance_id is None or str(probe.bound_instance_id) != instance:
        raise HTTPException(409, "Najpierw zarejestruj tę instancję sondy")
    return probe


@router.post("", status_code=201)
def create_probe(body: ProbeInput, user=Depends(require_operator), db=Depends(get_db)):
    if body.location_id:
        active_item(db, Location, body.location_id)
    token = secrets.token_urlsafe(32)
    item = Probe(name=body.name, location_id=body.location_id, auth_token_hash=digest(token))
    db.add(item)
    db.flush()
    audit(db, user.username, "probe.create", item.id)
    db.commit()
    return {"id": item.id, "token": token}


@router.post("/register", response_model=ProbeRegistrationResponse)
def register(body: ProbeRegistrationRequest, request: Request, db=Depends(get_db)):
    return probes.register_probe(body, probe_from_token(request, db), db)


@router.post("/heartbeat")
def heartbeat(
    body: HeartbeatRequest, request: Request, probe=Depends(require_probe), db=Depends(get_db)
):
    return probes.heartbeat(body, request, probe, db)


@router.get("/tasks")
def tasks(request: Request, probe=Depends(require_probe), db=Depends(get_db)):
    return probes.tasks(request, probe, db)


@router.post("/results", response_model=TestResultBatchResponse)
def results(
    body: TestResultBatchRequest, request: Request, probe=Depends(require_probe), db=Depends(get_db)
):
    return probes.results(body, request, probe, db)


@router.post("/commands/{id}/ack")
def ack(id: uuid.UUID, body: CommandAck, probe=Depends(require_probe), db=Depends(get_db)):
    return probes.ack(id, body, probe, db)


@router.post("/camera-previews/claim")
def claim_preview(request: Request, probe=Depends(require_probe), db=Depends(get_db)):
    return camera_preview.claim_preview(request, probe, db)


@router.post("/camera-previews/{preview_id}/frame")
async def upload_frame(preview_id: uuid.UUID, request: Request, probe=Depends(require_probe)):
    return await camera_preview.upload_frame(preview_id, request, probe)


@router.post("/camera-previews/{job_id}/thumbnails/{device_id}")
async def upload_thumbnail(
    job_id: uuid.UUID, device_id: uuid.UUID, request: Request, probe=Depends(require_probe)
):
    return await thumbnails.upload(job_id, device_id, request, probe)


@router.post("/camera-previews/{preview_id}/result")
def finish_preview(
    preview_id: uuid.UUID,
    body: camera_preview.PreviewResult,
    request: Request,
    probe=Depends(require_probe),
):
    return camera_preview.finish_preview(preview_id, body, request, probe)


@router.get("/recorders/next")
def next_recorder(request: Request, probe=Depends(require_probe), db=Depends(get_db)):
    return recorders.recorder_monitor_task(request, probe, db)


@router.post("/recorders/{recorder_id}/status")
def recorder_status(
    recorder_id: uuid.UUID,
    body: recorders.RecorderMonitorResult,
    probe=Depends(require_probe),
    db=Depends(get_db),
):
    return recorders.save_recorder_monitor_result(recorder_id, body, probe, db)


class TokenProbe(Worker):
    """The shared work of a probe, without the certificate side of probe_v2."""

    def make_client(self, cfg):
        client = httpx.Client(
            base_url=cfg["server_url"].rstrip("/") + "/api/v1/probes/",
            headers={
                "Authorization": "Bearer " + cfg["token"],
                "X-Probe-Instance": self.instance,
                "X-Probe-ONVIF": "1",
            },
            limits=KEEPALIVE,
        )
        return usage.count(client, self.meter)

    def command(self, item):
        self.state.save_command(
            item["id"], "test_pending", "test_requested", self.boot, item.get("payload") or {}
        )

    def wait_loop(self):
        pass
