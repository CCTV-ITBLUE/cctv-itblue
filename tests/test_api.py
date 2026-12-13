import uuid
from datetime import timedelta

from sqlalchemy import delete, func, select

from app.kernel.models import (
    Device,
    OperatorSession,
    Probe,
    ResultReceipt,
    ScheduledObservation,
    utc_now,
)
from app.kernel.models import TestLog as Log
from app.kernel.security import digest
from app.modules.alarms.models import Incident
from tests.conftest import post, result, send


def test_login_cookie_csrf_and_logout(env):
    c = env.client
    assert c.get("/api/v1/devices").status_code == 401
    assert (
        c.post("/api/v1/auth/login", json={"username": "operator", "password": "wrong"}).status_code
        == 401
    )
    response = c.post(
        "/api/v1/auth/login", json={"username": "operator", "password": "test-passphrase-long"}
    )
    assert (
        "HttpOnly" in response.headers["set-cookie"]
        and "SameSite=strict" in response.headers["set-cookie"]
    )
    assert c.post("/api/v1/organizations", json={"name": "Denied"}).status_code == 403
    csrf = response.json()["csrf_token"]
    c.headers["X-CSRF-Token"] = csrf
    assert c.post("/api/v1/organizations", json={"name": "Allowed"}).status_code == 201
    with env.sessions() as db:
        assert db.scalar(select(OperatorSession)).token_hash == digest(c.cookies["cctv_session"])
    assert c.post("/api/v1/auth/logout").status_code == 204
    assert c.get("/api/v1/auth/me").status_code == 401


def test_account_locks_after_five_bad_passwords(env):
    for _ in range(5):
        assert (
            env.client.post(
                "/api/v1/auth/login", json={"username": "operator", "password": "bad"}
            ).status_code
            == 401
        )
    assert (
        env.client.post(
            "/api/v1/auth/login", json={"username": "operator", "password": "test-passphrase-long"}
        ).status_code
        == 429
    )


def test_handshake_never_exposes_camera_secrets_and_db_encrypts(fleet):
    response = fleet.client.post(
        "/api/v1/probes/register", json=fleet.registration, headers=fleet.headers
    )
    assert "password" not in response.text and "camera-secret" not in response.text
    tasks = fleet.client.get("/api/v1/probes/tasks", headers=fleet.headers)
    assert tasks.status_code == 200 and tasks.json()["devices"][0]["password"] == "camera-secret"
    assert "camera-secret" not in fleet.client.get("/api/v1/devices").text
    with fleet.sessions() as db:
        device = db.get(Device, uuid.UUID(fleet.device))
        probe = db.get(Probe, uuid.UUID(fleet.probe))
        assert device.password_encrypted != "camera-secret"
        assert probe.auth_token_hash == digest(fleet.token)
    assert fleet.client.get("/api/v1/probes/tasks").status_code == 401


def test_conflict_blocks_tasks(fleet):
    copied = {**fleet.registration, "instance_id": str(uuid.uuid4())}
    assert (
        fleet.client.post("/api/v1/probes/register", json=copied, headers=fleet.headers).status_code
        == 409
    )
    assert fleet.client.get("/api/v1/probes/tasks", headers=fleet.headers).status_code == 409


def test_revocation_applies_to_every_probe_endpoint(fleet):
    assert fleet.client.post(f"/api/v1/probes/{fleet.probe}/revoke").status_code == 200
    assert fleet.client.get("/api/v1/probes/tasks", headers=fleet.headers).status_code == 403
    assert (
        fleet.client.post(
            "/api/v1/probes/register", json=fleet.registration, headers=fleet.headers
        ).status_code
        == 403
    )
    batch = {
        "batch_id": str(uuid.uuid4()),
        "instance_id": fleet.instance,
        "results": [result(fleet)],
    }
    assert (
        fleet.client.post("/api/v1/probes/results", json=batch, headers=fleet.headers).status_code
        == 403
    )
    heartbeat = {
        "instance_id": fleet.instance,
        "boot_id": "boot",
        "sent_at": utc_now().isoformat(),
        "software_version": "0.2",
        "health": {},
    }
    assert (
        fleet.client.post(
            "/api/v1/probes/heartbeat", json=heartbeat, headers=fleet.headers
        ).status_code
        == 403
    )
    assert (
        fleet.client.post(
            "/api/v1/probes/commands/" + str(uuid.uuid4()) + "/ack",
            json={"status": "completed"},
            headers=fleet.headers,
        ).status_code
        == 403
    )


def test_result_replay_collision_and_retention(fleet):
    item = result(fleet)
    assert send(fleet, [item])[0]["status"] == "accepted"
    assert send(fleet, [item])[0]["status"] == "duplicate"
    assert send(fleet, [{**item, "latency_ms": 30}])[0]["reason"] == "id_collision"
    with fleet.sessions() as db:
        assert db.scalar(select(func.count()).select_from(Log)) == 1
        db.execute(delete(Log))
        db.commit()
    assert send(fleet, [item])[0]["status"] == "duplicate"
    with fleet.sessions() as db:
        assert db.scalar(select(func.count()).select_from(ResultReceipt)) == 1
        assert db.scalar(select(func.count()).select_from(Log)) == 0


def test_batch_acknowledges_only_owned_valid_devices(fleet):
    wrong = result(fleet, device_id=str(uuid.uuid4()))
    good = result(fleet)
    decisions = {r["result_id"]: r for r in send(fleet, [wrong, good])}
    assert decisions[wrong["result_id"]]["reason"] == "device_not_assigned"
    assert decisions[good["result_id"]]["status"] == "accepted"


def test_auth_freeze_manual_reset_old_replay_and_incident(fleet):
    before = utc_now() - timedelta(seconds=10)
    send(
        fleet,
        [
            result(fleet, "auth_error", tested_at=before.isoformat()),
            result(fleet, "auth_error", tested_at=(before + timedelta(seconds=1)).isoformat()),
        ],
    )
    task = fleet.client.get("/api/v1/probes/tasks", headers=fleet.headers).json()["devices"][0]
    assert task["auth_suspended"] is True
    assert len([x for x in fleet.client.get("/api/v1/incidents").json() if not x["closed_at"]]) == 1
    assert fleet.client.post(f"/api/v1/devices/{fleet.device}/unfreeze").status_code == 200
    send(
        fleet, [result(fleet, "auth_error", tested_at=(before + timedelta(seconds=2)).isoformat())]
    )
    send(fleet, [result(fleet, "online", credential_version=2)])
    task = fleet.client.get("/api/v1/probes/tasks", headers=fleet.headers).json()["devices"][0]
    assert task["auth_suspended"] is False and task["credential_version"] == 2
    with fleet.sessions() as db:
        device = db.get(Device, uuid.UUID(fleet.device))
        assert device.consecutive_auth_failures == 0 and device.status.value == "online"
        assert db.scalar(select(Incident)).closed_at is not None


def test_scheduled_dedup_and_on_demand_separation(fleet):
    slot = fleet.starts_at
    kwargs = {
        "policy_id": fleet.policy_id,
        "scheduled_at": slot.isoformat(),
        "tested_at": (slot + timedelta(seconds=5)).isoformat(),
    }
    send(fleet, [result(fleet, "offline", **kwargs)])
    send(fleet, [result(fleet, "online", **kwargs)])
    send(fleet, [result(fleet, "online")])
    with fleet.sessions() as db:
        assert db.scalar(select(func.count()).select_from(ScheduledObservation)) == 1
        assert db.scalar(select(ScheduledObservation)).outcome.value == "offline"
        assert db.scalar(select(func.count()).select_from(Log)) == 3


def test_invalid_time_and_slot_rejected(fleet):
    assert (
        send(fleet, [result(fleet, tested_at=(utc_now() + timedelta(minutes=5)).isoformat())])[0][
            "reason"
        ]
        == "future_timestamp"
    )
    assert (
        send(fleet, [result(fleet, tested_at=(utc_now() - timedelta(days=8)).isoformat())])[0][
            "reason"
        ]
        == "result_too_old"
    )
    assert (
        send(
            fleet,
            [
                result(
                    fleet,
                    scheduled_at=(fleet.starts_at + timedelta(seconds=1)).isoformat(),
                    policy_id=fleet.policy_id,
                )
            ],
        )[0]["reason"]
        == "invalid_slot"
    )


def test_immutable_location_and_archive_preserve_evidence(fleet):
    send(fleet, [result(fleet)])
    assert fleet.client.post(f"/api/v1/locations/{fleet.location}/archive").status_code == 409
    assert (
        fleet.client.put(
            f"/api/v1/locations/{fleet.location}",
            json={"organization_id": fleet.organization, "name": "X", "timezone_name": "UTC"},
        ).status_code
        == 409
    )
    assert fleet.client.post(f"/api/v1/devices/{fleet.device}/archive").status_code == 200
    assert fleet.client.get("/api/v1/devices").json() == []
    assert len(fleet.client.get(f"/api/v1/devices/{fleet.device}/history").json()) == 1
    assert fleet.client.get("/api/v1/probes/tasks", headers=fleet.headers).json()["devices"] == []
    restored = post(
        fleet.client,
        "/devices",
        {
            "location_id": fleet.location,
            "ip_address": "192.0.2.10",
            "name": "Brama po serwisie",
            "rtsp_path": "/new-stream",
        },
    )
    assert restored == {"id": fleet.device, "restored": True}
    task = fleet.client.get("/api/v1/probes/tasks", headers=fleet.headers).json()["devices"][0]
    assert task["id"] == fleet.device and task["rtsp_path"] == "/new-stream"
    assert task["credential_version"] == 2 and task["password"] is None
    send(fleet, [result(fleet, credential_version=2)])
    assert len(fleet.client.get(f"/api/v1/devices/{fleet.device}/history").json()) == 2


def test_restore_shared_ip_only_matches_the_selected_channel(fleet):
    client = fleet.client
    payload = {"location_id": fleet.location, "ip_address": "192.0.2.10", "name": "Drugi kanał"}
    second = post(client, "/devices", {**payload, "rtsp_path": "/channel2"})
    assert second["id"] != fleet.device
    for camera in (fleet.device, second["id"]):
        assert client.post(f"/api/v1/devices/{camera}/archive").status_code == 200
    assert (
        client.post("/api/v1/devices", json={**payload, "rtsp_path": "/unknown"}).status_code == 409
    )
    restored = post(client, "/devices", {**payload, "rtsp_path": "/channel2"})
    assert restored == {"id": second["id"], "restored": True}


def test_command_lease_and_ack_are_idempotent(fleet):
    command = post(fleet.client, f"/probes/{fleet.probe}/commands", {"command": "run_tests"})["id"]
    heartbeat = {
        "instance_id": fleet.instance,
        "boot_id": "boot",
        "sent_at": utc_now().isoformat(),
        "software_version": "0.2",
        "health": {},
    }
    path = "/api/v1/probes/heartbeat"
    first = fleet.client.post(path, json=heartbeat, headers=fleet.headers).json()["commands"]
    second = fleet.client.post(path, json=heartbeat, headers=fleet.headers).json()["commands"]
    assert first[0]["id"] == command and second == []
    for _ in range(2):
        ack = fleet.client.post(
            f"/api/v1/probes/commands/{command}/ack",
            headers=fleet.headers,
            json={"status": "completed", "detail": "test_completed"},
        )
        assert ack.status_code == 200 and ack.json()["status"] == "completed"
    assert (
        fleet.client.post(
            f"/api/v1/probes/{fleet.probe}/commands", json={"command": "ota_update"}
        ).status_code
        == 422
    )


def test_second_primary_and_duplicate_camera_rejected(fleet):
    assert (
        fleet.client.post(
            "/api/v1/probes", json={"name": "Second", "location_id": fleet.location}
        ).status_code
        == 409
    )
    assert (
        fleet.client.post(
            "/api/v1/devices",
            json={"name": "Duplicate", "location_id": fleet.location, "ip_address": "192.0.2.10"},
        ).status_code
        == 409
    )


def test_login_body_password_not_echoed_in_validation(env):
    response = env.client.post(
        "/api/v1/auth/login",
        json={"username": "x", "password": "a-secret", "unexpected": "do-not-echo"},
    )
    assert response.status_code == 422
    assert "a-secret" not in response.text and "do-not-echo" not in response.text


def test_static_frontend_and_health(env):
    response = env.client.get("/")
    assert response.status_code == 200 and "IT-BLUE" in response.text
    assert "script-src 'self'" in response.headers["content-security-policy"]
    assert env.client.get("/health/live").json()["status"] == "ok"
    assert env.client.get("/health").status_code == 503
    assert env.client.get("/static/app.js").status_code == 200


def test_large_chunked_body_is_rejected_without_processing(env):
    response = env.client.post(
        "/api/v1/auth/login",
        content=iter([b"x" * 600000, b"y" * 600000]),
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 413
