import uuid
from datetime import timedelta

from app.kernel.contracts import Context
from app.kernel.models import Device, KernelJob, Probe, utc_now
from app.kernel.runtime import run_cycle
from app.modules.alarms.models import Incident, IncidentCause
from app.modules.alarms.service import sweep
from tests.conftest import post, result, send


def ctx(fleet, name="alarms"):
    return Context(fleet.settings, fleet.sessions, fleet.app.state.modules, name)


def open_items(fleet):
    r = fleet.client.get("/api/v1/incidents?state=open")
    assert r.status_code == 200, r.text
    return r.json()


def test_a2_live_agent_stale_camera_is_incident(fleet):
    with fleet.sessions() as db:
        device = db.get(Device, uuid.UUID(fleet.device))
        device.last_tested_at = utc_now() - timedelta(minutes=11)
        db.commit()
    sweep(ctx(fleet))
    assert [i["cause"] for i in open_items(fleet)] == ["data_stale"]
    send(fleet, [result(fleet)])
    assert not open_items(fleet)


def test_location_alarm_override_shortens_unknown_threshold(fleet):
    r = fleet.client.get(f"/api/v1/locations/{fleet.location}/alarm-settings")
    assert r.status_code == 200, r.text
    assert r.json()["unknown_samples"] is None
    assert r.json()["defaults"]["unknown_samples"] == 3

    r = fleet.client.put(
        f"/api/v1/locations/{fleet.location}/alarm-settings",
        json={"unknown_samples": 1, "unknown_after_s": 30, "stale_intervals": None},
    )
    assert r.status_code == 200, r.text

    send(fleet, [result(fleet, "unknown", tested_at=utc_now().isoformat())])
    assert [i["cause"] for i in open_items(fleet)] == ["unknown"]


def test_location_alarm_override_rejects_values_below_minimum(fleet):
    r = fleet.client.put(
        f"/api/v1/locations/{fleet.location}/alarm-settings",
        json={"unknown_samples": 0, "unknown_after_s": None, "stale_intervals": None},
    )
    assert r.status_code == 422, r.text


def test_a3_repeated_unknown_and_time_threshold(fleet):
    now = utc_now() - timedelta(seconds=5)
    for i in range(3):
        send(fleet, [result(fleet, "unknown", tested_at=(now + timedelta(seconds=i)).isoformat())])
    assert any(i["cause"] == "unknown" for i in open_items(fleet))


def test_a4_old_open_incident_is_not_hidden_by_new_closed_history(fleet):
    now = utc_now()
    with fleet.sessions() as db:
        old = Incident(
            location_id=uuid.UUID(fleet.location),
            device_id=uuid.UUID(fleet.device),
            cause=IncidentCause.STREAM_ERROR,
            opened_at=now - timedelta(days=5),
            last_observed_at=now,
        )
        db.add(old)
        db.flush()
        id = str(old.id)
        for i in range(210):
            db.add(
                Incident(
                    location_id=uuid.UUID(fleet.location),
                    device_id=uuid.UUID(fleet.device),
                    cause=IncidentCause.DEVICE_OFFLINE,
                    opened_at=now - timedelta(minutes=i + 1),
                    last_observed_at=now,
                    closed_at=now,
                )
            )
        db.commit()
    response = fleet.client.get("/api/v1/incidents")
    assert response.json()[0]["id"] == id and response.headers["x-total-count"] == "211"
    assert len(fleet.client.get("/api/v1/incidents?state=closed&offset=200&limit=50").json()) == 10
    assert [x["id"] for x in open_items(fleet)] == [id]


def test_a8_probe_conflict_becomes_named_incident(fleet):
    response = fleet.client.post(
        "/api/v1/probes/register",
        headers=fleet.headers,
        json={
            "instance_id": str(uuid.uuid4()),
            "hardware_fingerprint": "a" * 64,
            "mac_addresses": ["aa:bb:cc:dd:ee:01"],
            "software_version": "test",
        },
    )
    assert response.status_code == 409
    sweep(ctx(fleet))
    assert any(
        i["cause"] == "probe_conflict" and i["probe"] == "Sonda testowa" for i in open_items(fleet)
    )


def test_health_requires_module_workers_and_delivery_readiness(fleet):
    assert fleet.client.get("/health/live").status_code == 200
    assert fleet.client.get("/health").status_code == 503
    run_cycle(fleet.sessions, fleet.app.state.modules, fleet.settings, force=True)
    status = fleet.client.get("/api/v1/operations/status").json()
    assert any(c["job"] == "recipients" and not c["ready"] for c in status["checks"])
    with fleet.sessions() as db:
        job = db.get(KernelJob, "alarms:events")
        job.last_success_at = utc_now() - timedelta(minutes=5)
        db.commit()
    status = fleet.client.get("/api/v1/operations/status").json()
    assert any(
        c["module"] == "alarms" and c["job"] == "events" and not c["ready"]
        for c in status["checks"]
    )


def test_maintenance_cancel_and_individual_interval(fleet):
    data = fleet.client.get("/api/v1/devices").json()[0]
    response = fleet.client.put(
        "/api/v1/devices/" + fleet.device,
        json={
            "location_id": fleet.location,
            "name": data["name"],
            "ip_address": data["ip_address"],
            "scan_interval_s": 60,
            "service_notes": "Szafa A",
            "serial_number": "SERIAL-123",
        },
    )
    assert response.status_code == 200, response.text
    task = fleet.client.get("/api/v1/probes/tasks", headers=fleet.headers).json()["devices"][0]
    assert task["interval_s"] == 60
    now = utc_now() + timedelta(minutes=1)
    window = post(
        fleet.client,
        f"/devices/{fleet.device}/maintenance",
        {
            "starts_at": now.isoformat(),
            "ends_at": (now + timedelta(hours=1)).isoformat(),
            "reason": "Planowy serwis",
        },
    )
    assert fleet.client.post(f"/api/v1/maintenance/{window['id']}/cancel").status_code == 200
    tasks = fleet.client.get("/api/v1/probes/tasks", headers=fleet.headers).json()
    assert tasks["devices"][0]["maintenance"] == []


def test_location_maintenance_covers_cameras_added_after_scheduling(fleet):
    from app.modules.alarms.service import maintenance_until

    start = utc_now() - timedelta(seconds=5)
    window = post(
        fleet.client,
        f"/locations/{fleet.location}/maintenance",
        {
            "starts_at": start.isoformat(),
            "ends_at": (start + timedelta(hours=1)).isoformat(),
            "reason": "Przegląd lokalizacji",
        },
    )
    camera = post(
        fleet.client,
        "/devices",
        {"location_id": fleet.location, "name": "Druga kamera", "ip_address": "192.0.2.42"},
    )
    history = fleet.client.get(f"/api/v1/locations/{fleet.location}/maintenance").json()
    assert history[0]["id"] == window["id"] and history[0]["camera"] is None
    tasks = fleet.client.get("/api/v1/probes/tasks", headers=fleet.headers).json()["devices"]
    assert {item["id"] for item in tasks if item["maintenance"]} == {fleet.device, camera["id"]}

    send(fleet, [result(fleet, "offline")])
    assert open_items(fleet) == []
    with fleet.sessions() as db:
        assert maintenance_until(db, None, location_id=uuid.UUID(fleet.location)) is not None
        probe = db.get(Probe, uuid.UUID(fleet.probe))
        probe.last_seen_at = utc_now() - timedelta(minutes=10)
        db.commit()
    sweep(ctx(fleet))
    assert open_items(fleet) == []
    assert fleet.client.post(f"/api/v1/maintenance/{window['id']}/cancel").status_code == 200
    sweep(ctx(fleet))
    assert any(item["cause"] == "probe_offline" for item in open_items(fleet))
    tasks = fleet.client.get("/api/v1/probes/tasks", headers=fleet.headers).json()["devices"]
    assert all(not item["maintenance"] for item in tasks)


def test_ack_assignment_notes_and_targeted_test(fleet):
    send(fleet, [result(fleet, "offline")])
    id = open_items(fleet)[0]["id"]
    assert fleet.client.post(f"/api/v1/incidents/{id}/ack").status_code == 200
    assert (
        fleet.client.post(
            f"/api/v1/incidents/{id}/notes", json={"body": "Sprawdzono PoE"}
        ).status_code
        == 201
    )
    details = fleet.client.get("/api/v1/incidents/" + id).json()
    assert details["assigned_to"] == "operator" and details["notes"][0]["body"] == "Sprawdzono PoE"
    assert fleet.client.post("/api/v1/devices/" + fleet.device + "/test").status_code == 201
    heartbeat = fleet.client.post(
        "/api/v1/probes/heartbeat",
        headers=fleet.headers,
        json={
            "instance_id": fleet.instance,
            "boot_id": "test",
            "sent_at": utc_now().isoformat(),
            "software_version": "test",
            "health": {},
        },
    )
    assert any(
        c["payload"].get("device_ids") == [fleet.device] for c in heartbeat.json()["commands"]
    )


def test_optional_telemetry_none_and_actual_health_warnings(fleet):
    for health in ({}, {"disk_free_mb": 100, "clock_ok": False, "queue_rejected": 3}):
        response = fleet.client.post(
            "/api/v1/probes/heartbeat",
            headers=fleet.headers,
            json={
                "instance_id": fleet.instance,
                "boot_id": "test",
                "sent_at": utc_now().isoformat(),
                "software_version": "0.3.0",
                "health": health,
            },
        )
        assert response.status_code == 200
        sweep(ctx(fleet))
    alarm = next(i for i in open_items(fleet) if i["cause"] == "probe_health")
    assert all(code in alarm["detail"] for code in ["disk_low", "clock_skew", "queue_quarantine"])
