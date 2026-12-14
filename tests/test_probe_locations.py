"""One probe that tests more than the location where it stands."""

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from agent.main import Probe as ProbeAgent
from agent.recordings import recorder_view
from app.kernel.camera_preview import DetectedConnection
from app.kernel.contracts import Context
from app.kernel.models import (
    Device,
    Location,
    MaintenanceWindow,
    MonitoringPolicy,
    Probe,
    ProbeAssignmentPeriod,
    ProbeExtraLocation,
    ProbeOutage,
    Recorder,
    utc_now,
)
from app.kernel.services import served_locations
from app.modules.alarms import service as alarms
from app.modules.alarms.models import Incident
from app.modules.reports.service import probe_silence
from tests.test_notifications import deliver, recipient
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
    assert two.client.get(url, headers=two.headers).json() == {"recorder": None, "known": []}
    serve(two, two.garage)
    task = two.client.get(url, headers=two.headers).json()["recorder"]
    assert (task["name"], task["location"]) == ("NVR", "Garaż")
    body = {"config_version": task["config_version"], "inspection": reading(source())}
    answer = two.client.post(
        f"/api/v1/probes/recorders/{made}/status", json=body, headers=two.headers
    )
    assert answer.json() == {"accepted": True}
    known = [{"id": made, "name": "NVR", "location": "Garaż"}]
    assert two.client.get(url, headers=two.headers).json() == {"recorder": None, "known": known}
    send(two, "post", f"/recorders/{made}/archive")
    assert two.client.get(url, headers=two.headers).json() == {"recorder": None, "known": []}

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


def test_one_address_in_two_locations_is_refused_also_later(two):
    serve(two, two.garage)
    camera = {"name": "Kopia", "location_id": two.garage, "ip_address": "192.0.2.10"}
    detail = send(two, "post", "/devices", camera | {"rtsp_path": "/inna"}, 409)["detail"]
    assert "192.0.2.10" in detail and "Magazyn" in detail
    moved = camera | {"name": "Wjazd"}
    send(two, "put", f"/devices/{two.camera}", moved, 409)
    assert {x["name"] for x in send(two, "get", "/devices")} == {"Brama", "Wjazd"}
    recorder = {"name": "NVR", "location_id": two.garage, "ip_address": "192.0.2.200"}
    made = send(two, "post", "/recorders", recorder, 201)["id"]
    other = recorder | {"name": "NVR 2", "location_id": two.location}
    send(two, "post", "/recorders", other, 409)
    free = send(two, "post", "/recorders", other | {"ip_address": "192.0.2.201"}, 201)["id"]
    send(two, "put", f"/recorders/{free}", other, 409)
    send(two, "post", f"/recorders/{made}/archive")
    send(two, "put", f"/recorders/{free}", other)


def test_only_locations_of_one_client(two):
    client = send(two, "post", "/organizations", {"name": "Inna firma"}, 201)["id"]
    place = {"name": "Obcy", "organization_id": client}
    other = send(two, "post", "/locations", place, 201)["id"]
    assert "jednego klienta" in serve(two, other, code=409)["detail"]


def test_quick_checks_stay_off_where_they_were_turned_off(two):
    serve(two, two.garage)
    with two.sessions() as db:
        db.get(Location, uuid.UUID(two.garage)).quick_interval_s = 0
        db.get(Location, uuid.UUID(two.location)).quick_interval_s = 10
        db.commit()
    answer = tasks(two)
    assert answer["quick_interval_s"] == 10
    assert {x["location"]: x["quick"] for x in answer["devices"]} == {
        "Magazyn": True,
        "Garaż": False,
    }


def test_late_result_is_history_and_not_the_present_state(two):
    serve(two, two.garage)
    report(two, two.camera)
    tested = utc_now()
    serve(two)
    assert report(two, two.camera, "offline", tested)["status"] == "accepted"
    with two.sessions() as db:
        assert db.get(Device, uuid.UUID(two.camera)).status == "online"


def test_service_work_where_the_probe_stands_does_not_hide_the_other_place(two):
    serve(two, two.garage)
    recipient(two)
    now = utc_now()
    with two.sessions() as db:
        probe = db.scalar(select(Probe))
        probe.last_seen_at = now - timedelta(minutes=12)
        db.get(Device, uuid.UUID(two.camera)).last_tested_at = now - timedelta(minutes=12)
        db.add(
            MaintenanceWindow(
                location_id=uuid.UUID(two.location),
                starts_at=now - timedelta(hours=2),
                ends_at=now + timedelta(hours=1),
                reason="Serwis",
            )
        )
        db.commit()
    alarms.sweep(Context(two.settings, two.sessions, two.app.state.modules, "alarms"), now)
    with two.sessions() as db:
        assert [str(x.device_id) for x in db.scalars(select(Incident))] == [two.camera]
    sent = []
    deliver(two, lambda cfg, target, message, id: sent.append((message["title"], message["body"])))
    assert [title for title, _body in sent] == ["AWARIA: Wjazd — Garaż"]


def test_recorder_of_an_added_location_gets_time_for_the_first_reading(two, monkeypatch):
    body = {
        "name": "NVR",
        "location_id": two.garage,
        "ip_address": "198.51.100.9",
        "username": "u",
        "password": "p",
    }
    send(two, "post", "/recorders", body, 201)
    serve(two, two.garage)
    later = utc_now() + timedelta(hours=5)
    monkeypatch.setattr(alarms, "STARTED_AT", later - timedelta(days=9))
    with two.sessions() as db:
        db.scalar(select(Recorder)).last_checked_at = later - timedelta(days=9)
        probe = db.scalar(select(Probe))
        probe.activated_at, probe.last_seen_at = later - timedelta(days=9), later
        row = db.scalar(select(ProbeExtraLocation))
        by_location = {row.location_id: probe}
        row.created_at = later - timedelta(minutes=1)
        db.flush()
        alarms.sweep_recorders(db, by_location, later)
        assert not db.scalar(select(Incident))
        row.created_at = later - timedelta(days=2)
        db.flush()
        alarms.sweep_recorders(db, by_location, later)
        assert db.scalar(select(Incident)).cause == "recorder_no_data"


def test_old_incident_does_not_take_the_new_place_of_the_probe(two):
    now = utc_now()
    with two.sessions() as db:
        db.scalar(select(Probe)).last_seen_at = now - timedelta(hours=1)
        db.commit()
        alarms.check_stale_probes(db, 180, now)
        db.commit()
    send(two, "put", f"/probes/{two.probe}/assignment", {"location_id": two.garage})
    with two.sessions() as db:
        about = alarms.snapshot(db, db.scalar(select(Incident)))
        assert about["location_ids"] == [two.location] and "Dotyczy" not in about["description"]


def test_old_outage_does_not_take_a_location_added_later(two):
    now = utc_now()
    with two.sessions() as db:
        db.scalar(select(Probe)).last_seen_at = now - timedelta(hours=1)
        db.commit()
        alarms.check_stale_probes(db, 180, now)
        db.commit()
    tasks(two)  # the probe is back
    with two.sessions() as db:
        alarms.check_stale_probes(db, 180, utc_now())
        db.commit()
    serve(two, two.garage)
    with two.sessions() as db:
        incident = db.scalar(select(Incident))
        assert incident.closed_at and alarms.snapshot(db, incident)["location_ids"] == [
            two.location
        ]


def test_preview_of_a_location_taken_away_is_dropped(two):
    serve(two, two.garage)
    headers = two.headers | {"X-Probe-Discovery": "1"}
    claim = "/api/v1/probes/camera-previews/claim"
    two.client.post(claim, headers=headers)
    wish = {"location_id": two.garage, "ip_address": "198.51.100.8"}
    waiting = send(two, "post", "/camera-previews/discover", wish, 202)["id"]
    serve(two)
    assert two.client.post(claim, headers=headers).json() == {"test": None}
    assert send(two, "get", f"/camera-previews/{waiting}")["state"] == "completed"


def test_removed_recorder_leaves_the_screen():
    now = datetime.now(UTC)
    ages = {"new": ("ok", 5), "old": ("ok", 45), "hour": ("onvif_auth", 65), "gone": ("ok", 200)}
    views = {
        key: {"state": state, "at": (now - timedelta(minutes=age)).isoformat()}
        for key, (state, age) in ages.items()
    }
    agent = SimpleNamespace(recorder_views=views)
    assert set(ProbeAgent.recent_recorders(agent)) == {"new", "hour"}


def test_broken_character_in_a_name_does_not_stop_the_screen():
    task = {"id": "1", "name": "NVR \ud83d", "ip_address": "198.51.100.9"}
    str(recorder_view(task, reading(source()), "t1")).encode("utf-8")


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
