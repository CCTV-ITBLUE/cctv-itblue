"""Two-stage probe lifecycle: prepared (paired, no camera tasks) vs activated (deployed)."""

import uuid
from datetime import timedelta

from app.kernel.contracts import Context
from app.kernel.models import Probe, utc_now
from tests.conftest import post


def ctx(fleet, name="alarms"):
    return Context(fleet.settings, fleet.sessions, fleet.app.state.modules, name)


def open_items(fleet):
    r = fleet.client.get("/api/v1/incidents?state=open")
    assert r.status_code == 200, r.text
    return r.json()


def prepared_probe(fleet, *, with_device=True):
    """A probe registered and assigned to a fresh location, but not yet activated."""
    location = post(
        fleet.client, "/locations", {"name": "Magazyn biura", "organization_id": fleet.organization}
    )["id"]
    device_id = None
    if with_device:
        device_id = post(
            fleet.client,
            "/devices",
            {
                "name": "Kamera przygotowana",
                "location_id": location,
                "ip_address": "192.0.2.20",
                "username": "camera-user",
                "password": "camera-secret",
            },
        )["id"]
    probe = post(
        fleet.client,
        "/probes",
        {"name": "Sonda biurowa " + uuid.uuid4().hex[:8], "location_id": location},
    )
    instance = str(uuid.uuid4())
    headers = {"Authorization": "Bearer " + probe["token"], "X-Probe-Instance": instance}
    registration = {
        "instance_id": instance,
        "hardware_fingerprint": "e" * 64,
        "mac_addresses": ["aa:bb:cc:dd:ee:ff"],
        "software_version": "0.3.0",
    }
    response = fleet.client.post("/api/v1/probes/register", json=registration, headers=headers)
    assert response.status_code == 200, response.text
    return {
        "id": probe["id"],
        "location": location,
        "device": device_id,
        "headers": headers,
    }


def test_new_probe_is_not_activated(fleet):
    probe = prepared_probe(fleet)
    rows = fleet.client.get("/api/v1/probes").json()
    row = next(r for r in rows if r["id"] == probe["id"])
    assert row["activated_at"] is None


def test_unactivated_probe_gets_no_device_tasks(fleet):
    probe = prepared_probe(fleet)
    tasks = fleet.client.get("/api/v1/probes/tasks", headers=probe["headers"]).json()
    assert tasks["devices"] == []


def test_activate_requires_assigned_location(fleet):
    probe = post(fleet.client, "/probes", {"name": "Sonda bez lokalizacji"})
    response = fleet.client.post(f"/api/v1/probes/{probe['id']}/activate")
    assert response.status_code == 409, response.text


def test_activation_enables_task_delivery(fleet):
    probe = prepared_probe(fleet)
    response = fleet.client.post(f"/api/v1/probes/{probe['id']}/activate")
    assert response.status_code == 200, response.text
    assert response.json()["activated_at"] is not None

    tasks = fleet.client.get("/api/v1/probes/tasks", headers=probe["headers"]).json()
    assert [d["id"] for d in tasks["devices"]] == [probe["device"]]


def test_activation_is_idempotent(fleet):
    probe = prepared_probe(fleet)
    first = fleet.client.post(f"/api/v1/probes/{probe['id']}/activate").json()["activated_at"]
    second = fleet.client.post(f"/api/v1/probes/{probe['id']}/activate").json()["activated_at"]
    assert first == second


def test_reassigning_location_resets_activation(fleet):
    probe = prepared_probe(fleet)
    fleet.client.post(f"/api/v1/probes/{probe['id']}/activate")

    other_location = post(
        fleet.client, "/locations", {"name": "Inny klient", "organization_id": fleet.organization}
    )["id"]
    response = fleet.client.put(
        f"/api/v1/probes/{probe['id']}/assignment", json={"location_id": other_location}
    )
    assert response.status_code == 200, response.text

    rows = fleet.client.get("/api/v1/probes").json()
    row = next(r for r in rows if r["id"] == probe["id"])
    assert row["activated_at"] is None

    tasks = fleet.client.get("/api/v1/probes/tasks", headers=probe["headers"]).json()
    assert tasks["devices"] == []


def test_unactivated_probe_never_seen_does_not_alarm(fleet):
    probe = prepared_probe(fleet, with_device=False)
    with fleet.sessions() as db:
        item = db.get(Probe, uuid.UUID(probe["id"]))
        item.created_at = utc_now() - timedelta(seconds=700)
        db.commit()
    sweep_module(fleet)
    assert all(i["cause"] != "probe_never_seen" for i in open_items(fleet))


def test_unactivated_probe_device_does_not_go_stale(fleet):
    probe = prepared_probe(fleet)
    sweep_module(fleet)
    assert not any(i.get("device_id") == probe["device"] for i in open_items(fleet))


def sweep_module(fleet):
    from app.modules.alarms.service import sweep

    sweep(ctx(fleet))
