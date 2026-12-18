import uuid
from datetime import timedelta
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.kernel.config import Settings
from app.kernel.database import make_engine
from app.kernel.models import Base, MonitoringPolicy, Operator, utc_now
from app.kernel.registry import installed
from app.kernel.security import hash_password
from app.main import create_app
from tests import token_probe


@pytest.fixture
def database_url():
    return "sqlite://"


@pytest.fixture
def env(database_url):
    settings = Settings(
        _env_file=None,
        app_env="test",
        database_url=database_url,
        fernet_key=Fernet.generate_key().decode(),
        cookie_secure=False,
    )
    engine = make_engine(settings)
    installed()  # every module's tables
    Base.metadata.create_all(engine)
    app = create_app(settings, engine)
    app.include_router(token_probe.router)
    with app.state.sessions() as db:
        db.add(Operator(username="operator", password_hash=hash_password("test-passphrase-long")))
        db.commit()
    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        yield SimpleNamespace(
            client=client, sessions=app.state.sessions, settings=settings, app=app
        )
    engine.dispose()


@pytest.fixture
def operator(env):
    response = env.client.post(
        "/api/v1/auth/login", json={"username": "operator", "password": "test-passphrase-long"}
    )
    assert response.status_code == 200
    env.client.headers["X-CSRF-Token"] = response.json()["csrf_token"]
    return env


def post(client, path, body):
    response = client.post("/api/v1" + path, json=body)
    assert response.status_code == 201, response.text
    return response.json()


@pytest.fixture
def fleet(operator):
    client = operator.client
    organization = post(client, "/organizations", {"name": "Firma testowa"})["id"]
    location = post(client, "/locations", {"name": "Magazyn", "organization_id": organization})[
        "id"
    ]
    device = post(
        client,
        "/devices",
        {
            "name": "Brama",
            "location_id": location,
            "ip_address": "192.0.2.10",
            "username": "camera-user",
            "password": "camera-secret",
        },
    )["id"]
    probe = post(client, "/probes", {"name": "Sonda testowa", "location_id": location})
    response = client.post(f"/api/v1/probes/{probe['id']}/activate")
    assert response.status_code == 200, response.text
    instance = str(uuid.uuid4())
    headers = {"Authorization": "Bearer " + probe["token"], "X-Probe-Instance": instance}
    registration = {
        "instance_id": instance,
        "hardware_fingerprint": "f" * 64,
        "mac_addresses": ["aa:bb:cc:dd:ee:ff"],
        "software_version": "0.2.0",
    }
    response = client.post("/api/v1/probes/register", json=registration, headers=headers)
    assert response.status_code == 200, response.text
    with operator.sessions() as db:
        policy = db.scalar(
            select(MonitoringPolicy).where(MonitoringPolicy.device_id == uuid.UUID(device))
        )
        policy.starts_at = utc_now() - timedelta(hours=1)
        db.commit()
        policy_id = str(policy.id)
        starts_at = policy.starts_at
    return SimpleNamespace(
        **vars(operator),
        organization=organization,
        location=location,
        device=device,
        probe=probe["id"],
        token=probe["token"],
        instance=instance,
        headers=headers,
        registration=registration,
        policy_id=policy_id,
        starts_at=starts_at,
    )


def result(fleet, outcome="online", **kwargs):
    values = {
        "result_id": str(uuid.uuid4()),
        "cycle_id": str(uuid.uuid4()),
        "device_id": fleet.device,
        "tested_at": utc_now().isoformat(),
        "outcome": outcome,
        "credential_version": 1,
    }
    if outcome == "online":
        values.update(ping_ok=True, auth_ok=True, frame_ok=True)
    elif outcome == "offline":
        values.update(ping_ok=False, tcp_rtsp_ok=False)
    elif outcome == "auth_error":
        values.update(ping_ok=True, auth_ok=False)
    elif outcome == "stream_error":
        values.update(ping_ok=True, auth_ok=True, frame_ok=False)
    values.update(kwargs)
    return values


def failure(fleet, outcome="offline", **kwargs):
    """A failed test and the probe's quick repeat (seconds later on a real probe): an alarm."""
    first = utc_now()
    return [
        result(fleet, outcome, tested_at=first.isoformat(), **kwargs),
        result(fleet, outcome, tested_at=(first + timedelta(milliseconds=5)).isoformat(), **kwargs),
    ]


def send(fleet, items):
    response = fleet.client.post(
        "/api/v1/probes/results",
        headers=fleet.headers,
        json={"batch_id": str(uuid.uuid4()), "instance_id": fleet.instance, "results": items},
    )
    assert response.status_code == 200, response.text
    from app.kernel.runtime import run_cycle

    run_cycle(
        fleet.sessions, fleet.app.state.modules, fleet.settings, module_id="alarms", force=True
    )
    return response.json()["decisions"]
