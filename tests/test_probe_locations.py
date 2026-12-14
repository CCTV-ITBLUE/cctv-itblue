"""One probe that tests more than the location where it stands."""

import uuid
from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from agent.recordings import recorder_view
from app.kernel.camera_preview import DetectedConnection
from app.kernel.models import (
    MonitoringPolicy,
    Probe,
    ProbeAssignmentPeriod,
    ProbeOutage,
    utc_now,
)
from app.kernel.services import served_locations
from app.modules.alarms import service as alarms
from app.modules.alarms.models import Incident
from app.modules.reports.service import probe_silence
from tests.test_recorder_monitor import reading, source


def send(nvr, method, path, body=None, code=200):
    response = getattr(nvr.client, method)("/api/v1" + path, **({"json": body} if body else {}))
    assert response.status_code == code, response.text
    return response.json()


@pytest.fixture
def two(fleet):
    """The probe stands in Magazyn and also tests one camera in Garaż."""
    fleet.garage = send(
        fleet,
        "post",
        "/locations",
        {"name": "Garaż", "organization_id": fleet.organization},
        201,
    )["id"]
    fleet.camera = send(
        fleet,
        "post",
        "/devices",
        {"name": "Wjazd", "location_id": fleet.garage, "ip_address": "198.51.100.7"},
        201,
    )["id"]
    with fleet.sessions() as db:
        fleet.probe = str(db.scalar(select(Probe.id)))
        policy = db.scalar(
            select(MonitoringPolicy).where(MonitoringPolicy.device_id == uuid.UUID(fleet.camera))
        )
        policy.starts_at = utc_now() - timedelta(hours=1)
        fleet.policy = SimpleNamespace(id=str(policy.id))
        db.commit()
    return fleet


def serve(two, *locations, code=200):
    return send(two, "put", f"/probes/{two.probe}/locations", {"location_ids": locations}, code)


def tasks(two):
    return two.client.get("/api/v1/probes/tasks", headers=two.headers).json()


def report(two, device, outcome="online", at=None):
    at = (at or utc_now()).isoformat()
    ok = outcome == "online"
    body = {
        "instance_id": two.headers["X-Probe-Instance"],
        "batch_id": str(uuid.uuid4()),
        "results": [
            {
                "result_id": str(uuid.uuid4()),
                "cycle_id": str(uuid.uuid4()),
                "device_id": device,
                "tested_at": at,
                "ping_ok": ok,
                "tcp_rtsp_ok": ok,
                "auth_ok": ok or None,
                "frame_ok": ok or None,
                "outcome": outcome,
            }
        ],
    }
    answer = two.client.post("/api/v1/probes/results", json=body, headers=two.headers)
    assert answer.status_code == 200, answer.text
    return answer.json()["decisions"][0]


def test_tasks_and_results_of_a_further_location(two):
    before = tasks(two)
    assert [x["location"] for x in before["devices"]] == ["Magazyn"]
    assert report(two, two.camera)["reason"] == "device_not_assigned"
    serve(two, two.garage)
    after = tasks(two)
    assert {x["location"] for x in after["devices"]} == {"Magazyn", "Garaż"}
    assert after["config_version"] != before["config_version"]
    assert report(two, two.camera)["status"] == "accepted"
    view = send(two, "get", "/probes")[0]
    assert view["extra_location_ids"] == [two.garage]
    cameras = send(two, "get", f"/probes/{two.probe}/diagnostics")["cameras"]
    assert {x["location_id"] for x in cameras} == {two.location, two.garage}
    assert send(two, "post", f"/devices/{two.camera}/test", code=201)["id"]


def test_location_taken_away_still_takes_the_tests_made_before(two):
    serve(two, two.garage)
    tested = utc_now()
    serve(two)
    assert [x["location"] for x in tasks(two)["devices"]] == ["Magazyn"]
    assert report(two, two.camera, at=tested)["status"] == "accepted"
    with two.sessions() as db:
        for period in db.scalars(
            select(ProbeAssignmentPeriod).where(
                ProbeAssignmentPeriod.location_id == uuid.UUID(two.garage)
            )
        ):
            period.closed_at = utc_now() - timedelta(minutes=30)
        db.commit()
    assert report(two, two.camera)["reason"] == "device_not_assigned"


def test_one_location_has_one_probe(two):
    serve(two, two.garage)
    other = send(two, "post", "/probes", {"name": "Druga"}, 201)["id"]
    body = {"location_id": two.garage}
    refused = send(two, "put", f"/probes/{other}/assignment", body, 409)
    assert "Sonda testowa" in refused["detail"]
    serve(two)
    send(two, "put", f"/probes/{other}/assignment", body)
    assert "Druga" in serve(two, two.garage, code=409)["detail"]


def test_two_cameras_under_one_address_are_refused(two):
    body = {"name": "Druga brama", "location_id": two.garage, "ip_address": "192.0.2.10"}
    send(two, "post", "/devices", body, 201)
    assert "192.0.2.10" in serve(two, two.garage, code=409)["detail"]


def test_moving_the_probe_releases_the_further_locations(two):
    serve(two, two.garage)
    office = send(
        two, "post", "/locations", {"name": "Biuro", "organization_id": two.organization}, 201
    )["id"]
    send(two, "put", f"/probes/{two.probe}/assignment", {"location_id": office})
    with two.sessions() as db:
        probe = db.scalar(select(Probe).where(Probe.id == uuid.UUID(two.probe)))
        assert [x.name for x in served_locations(db, probe)] == ["Biuro"]
        assert all(
            x.closed_at
            for x in db.scalars(
                select(ProbeAssignmentPeriod).where(
                    ProbeAssignmentPeriod.location_id == uuid.UUID(two.garage)
                )
            )
        )


def test_it_may_move_into_a_location_that_it_already_tests(two):
    serve(two, two.garage)
    send(two, "put", f"/probes/{two.probe}/assignment", {"location_id": two.garage})
    with two.sessions() as db:
        probe = db.scalar(select(Probe).where(Probe.id == uuid.UUID(two.probe)))
        assert [x.name for x in served_locations(db, probe)] == ["Garaż"]


def test_location_in_use_is_not_archived(two):
    serve(two, two.garage)
    send(two, "post", f"/devices/{two.camera}/archive")
    assert (
        "odłącz sondę" in send(two, "post", f"/locations/{two.garage}/archive", code=409)["detail"]
    )
    serve(two)
    send(two, "post", f"/locations/{two.garage}/archive")


def test_silence_of_the_probe_explains_both_locations(two):
    serve(two, two.garage)
    now = utc_now()
    with two.sessions() as db:
        probe = db.scalar(select(Probe))
        probe.last_seen_at = now - timedelta(hours=1)
        db.commit()
        alarms.check_stale_probes(db, 180, now)
        db.commit()
        (incident,) = db.scalars(select(Incident))
        about = alarms.snapshot(db, incident)
        assert about["location_ids"] == [two.location, two.garage]
        assert about["description"].endswith("Dotyczy też: Garaż")
        # Both reports count the silence as the probe's fault, not the camera's.
        period = db.scalar(
            select(ProbeAssignmentPeriod).where(
                ProbeAssignmentPeriod.location_id == uuid.UUID(two.garage)
            )
        )
        period.created_at = now - timedelta(days=1)
        db.flush()
        device = SimpleNamespace(location_id=uuid.UUID(two.garage))
        assert db.scalar(select(ProbeOutage))
        assert probe_silence(db, device, now - timedelta(hours=2), now, now)


def test_previews_and_recorders_of_a_further_location(two):
    recorder = {
        "name": "NVR",
        "location_id": two.garage,
        "ip_address": "198.51.100.9",
        "username": "u",
        "password": "p",
    }
    made = send(two, "post", "/recorders", recorder, 201)["id"]
    url = "/api/v1/probes/recorders/next"
    assert two.client.get(url, headers=two.headers).json()["recorder"] is None
    serve(two, two.garage)
    task = two.client.get(url, headers=two.headers).json()["recorder"]
    assert (task["name"], task["location"]) == ("NVR", "Garaż")
    body = {"config_version": task["config_version"], "inspection": reading(source())}
    answer = two.client.post(
        f"/api/v1/probes/recorders/{made}/status", json=body, headers=two.headers
    )
    assert answer.json() == {"accepted": True}

    headers = two.headers | {"X-Probe-Discovery": "1"}
    claim = "/api/v1/probes/camera-previews/claim"
    assert two.client.post(claim, headers=headers).json() == {"test": None}
    wish = {"location_id": two.garage, "ip_address": "198.51.100.8"}
    job = send(two, "post", "/camera-previews/discover", wish, 202)["id"]
    test = two.client.post(claim, headers=headers).json()["test"]
    assert test["id"] == job and test["task"]["ip_address"] == "198.51.100.8"
    found = DetectedConnection(protocol="onvif", port=80, certainty="confirmed")
    done = two.client.post(
        f"/api/v1/probes/camera-previews/{job}/result",
        json={"outcome": "online", "detail": None, "connections": [found.model_dump()]},
        headers=headers,
    )
    assert done.status_code == 200, done.text


def test_probe_screen_gets_no_secret_of_the_recorder():
    task = {
        "id": "1",
        "name": "NVR",
        "location": "Garaż",
        "ip_address": "198.51.100.9",
        "username": "konto",
        "password": "tajne-haslo",
        "recording_mode": "continuous",
    }
    inspection = reading(
        source(1), source(2, recording=False, age=None), playback={"channel": 1, "outcome": "ok"}
    )
    view = recorder_view(task, inspection, "t1")
    assert (view["channels"], view["recording"], view["stopped"]) == (2, 1, ["K2"])
    assert view["disk_ok"] and view["playback"] == {"at": "t1", "channel": 1, "outcome": "ok"}
    assert "tajne" not in str(view) and "konto" not in str(view)
    # The last playback test stays on the screen until the next one.
    later = recorder_view(task, reading(source(1)), "t2", view)
    assert later["playback"]["at"] == "t1" and later["at"] == "t2"
    silent = recorder_view(task, {"checks": [], "recordings": []}, "t3")
    assert silent["unread"] and silent["disk_ok"] is None and silent["state"] == "unknown"
