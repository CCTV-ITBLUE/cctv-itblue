import uuid
from datetime import timedelta

from sqlalchemy import select

from app.kernel.contracts import Context
from app.kernel.models import Device, KernelJob, Probe, utc_now
from app.kernel.models import TestLog as ResultLog
from app.kernel.runtime import run_cycle
from app.modules.alarms.models import AlarmState, Incident, IncidentCause
from app.modules.alarms.service import sweep
from tests.conftest import failure, post, result, send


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

    send(fleet, failure(fleet))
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
    send(fleet, failure(fleet))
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


def camera(fleet, name, ip):
    return post(
        fleet.client,
        "/devices",
        {"location_id": fleet.location, "name": name, "ip_address": ip},
    )["id"]


def test_one_failed_test_is_no_alarm_until_the_repeat_confirms_it(fleet):
    send(fleet, [result(fleet, "stream_error")])
    assert open_items(fleet) == []
    send(fleet, [result(fleet)])
    assert open_items(fleet) == []

    first, repeat = failure(fleet, "offline")
    send(fleet, [first])
    assert open_items(fleet) == []
    send(fleet, [repeat])
    items = open_items(fleet)
    assert [i["cause"] for i in items] == ["device_offline"]
    assert items[0]["opened_at"].startswith(first["tested_at"][:19])  # from the first failure


def test_failure_without_a_repeat_becomes_an_alarm_after_a_minute(fleet):
    send(fleet, [result(fleet, "offline")])
    sweep(ctx(fleet))
    assert open_items(fleet) == []
    with fleet.sessions() as db:
        device = db.get(Device, uuid.UUID(fleet.device))
        device.last_tested_at = utc_now() - timedelta(seconds=61)
        db.commit()
    sweep(ctx(fleet))
    assert [i["cause"] for i in open_items(fleet)] == ["device_offline"]


def test_all_cameras_lost_together_is_one_alarm_of_the_probe_network(fleet):
    other = camera(fleet, "Rampa", "192.0.2.43")
    send(fleet, failure(fleet, "offline"))
    assert [i["cause"] for i in open_items(fleet)] == ["device_offline"]
    send(fleet, failure(fleet, "offline", device_id=other))
    items = open_items(fleet)
    assert len(items) == 1
    assert items[0]["device_id"] is None and "nie widzi żadnej kamery" in items[0]["description"]
    assert items[0]["detail"] is None
    with fleet.sessions() as db:
        closed = list(db.scalars(select(Incident).where(Incident.device_id.is_not(None))))
        assert [x.closed_kind for x in closed] == ["changed"]
    send(fleet, failure(fleet, "offline"))
    assert len(open_items(fleet)) == 1  # still the same fault, no camera alarms
    sweep(ctx(fleet))
    assert len(open_items(fleet)) == 1

    send(fleet, [result(fleet, device_id=other)])
    assert open_items(fleet) == []
    with fleet.sessions() as db:
        assert (
            db.scalar(select(Incident).where(Incident.detail == "cameras_unreachable")).closed_kind
            == "recovered"
        )


def test_one_camera_down_among_working_ones_stays_a_camera_alarm(fleet):
    other = camera(fleet, "Rampa", "192.0.2.43")
    send(fleet, [result(fleet, device_id=other)])
    send(fleet, failure(fleet, "offline"))
    items = open_items(fleet)
    assert [(i["cause"], i["device_id"]) for i in items] == [("device_offline", fleet.device)]


def test_single_unknown_waits_for_the_next_scheduled_test(fleet):
    send(
        fleet,
        [result(fleet, "unknown", tested_at=(utc_now() - timedelta(seconds=150)).isoformat())],
    )
    sweep(ctx(fleet))
    assert open_items(fleet) == []  # 2.5 minutes is less than the threshold plus one interval
    with fleet.sessions() as db:
        state = db.get(AlarmState, uuid.UUID(fleet.device))
        state.unknown_since = utc_now() - timedelta(minutes=8)
        db.commit()
    sweep(ctx(fleet))
    assert [i["cause"] for i in open_items(fleet)] == ["unknown"]


def test_result_keeps_only_a_short_failure_code(fleet):
    send(
        fleet,
        [
            result(fleet, "stream_error", detail="frame_timeout"),
            result(fleet, "unknown", detail="onvif_timeout:GetStreamUri"),
            result(fleet, "stream_error", detail="rtsp://user:secret@192.0.2.1/ failed"),
        ],
    )
    with fleet.sessions() as db:
        details = [x.detail for x in db.scalars(select(ResultLog).order_by(ResultLog.id))]
    assert details == ["frame_timeout", "onvif_timeout:GetStreamUri", None]


def test_site_alarm_ignores_cameras_that_were_failing_before(fleet):
    dead = camera(fleet, "Stara", "192.0.2.44")
    third = camera(fleet, "Rampa", "192.0.2.43")
    long_ago = utc_now() - timedelta(minutes=10)
    send(fleet, [result(fleet, "offline", device_id=dead, tested_at=long_ago.isoformat())])
    send(fleet, failure(fleet, "offline"))
    send(fleet, failure(fleet, "offline", device_id=third))
    items = [i for i in open_items(fleet) if i["device_id"] != dead]  # it has its own alarms
    assert [(i["cause"], i["device_id"]) for i in items] == [("device_offline", None)]


def test_second_camera_waits_for_the_site_check_instead_of_alarming(fleet):
    second = camera(fleet, "Rampa", "192.0.2.43")
    third = camera(fleet, "Wjazd", "192.0.2.45")
    send(fleet, [result(fleet, device_id=second), result(fleet, device_id=third)])
    send(fleet, failure(fleet, "offline"))  # first camera of the cycle: nothing to compare yet
    send(fleet, failure(fleet, "offline", device_id=second))
    assert [i["device_id"] for i in open_items(fleet)] == [fleet.device]
    sweep(ctx(fleet))
    assert [i["device_id"] for i in open_items(fleet)] == [fleet.device]
    send(fleet, failure(fleet, "offline", device_id=third))
    # The first camera's alarm was not sent yet, so it joins the one site alarm.
    assert [i["device_id"] for i in open_items(fleet)] == [None]


def test_answering_camera_lifts_the_wait_and_the_alarm_stands(fleet):
    second = camera(fleet, "Rampa", "192.0.2.43")
    third = camera(fleet, "Wjazd", "192.0.2.45")
    send(fleet, [result(fleet, device_id=third)])
    send(fleet, failure(fleet, "offline"))
    send(fleet, failure(fleet, "offline", device_id=second))
    assert {i["device_id"] for i in open_items(fleet)} == {fleet.device}
    send(fleet, [result(fleet, device_id=third)])  # the network works
    with fleet.sessions() as db:
        device = db.get(Device, uuid.UUID(second))
        device.last_tested_at = utc_now() - timedelta(seconds=61)
        db.commit()
    sweep(ctx(fleet))
    assert {i["device_id"] for i in open_items(fleet)} == {fleet.device, second}


def test_site_alarm_ends_when_its_cameras_are_switched_off(fleet):
    other = camera(fleet, "Rampa", "192.0.2.43")
    send(fleet, failure(fleet, "offline"))
    send(fleet, failure(fleet, "offline", device_id=other))
    assert [i["device_id"] for i in open_items(fleet)] == [None]
    with fleet.sessions() as db:
        for id in (fleet.device, other):
            db.get(Device, uuid.UUID(id)).is_active = False
        db.commit()
    sweep(ctx(fleet))
    assert open_items(fleet) == []


def test_camera_with_its_own_long_interval_does_not_block_the_site_alarm(fleet):
    second = camera(fleet, "Rampa", "192.0.2.43")
    rare = camera(fleet, "Rzadka", "192.0.2.46")
    old = (utc_now() - timedelta(minutes=30)).isoformat()
    send(fleet, [result(fleet, device_id=rare, tested_at=old)])
    send(fleet, failure(fleet, "offline"))
    send(fleet, failure(fleet, "offline", device_id=second))
    items = [i for i in open_items(fleet) if i["device_id"] != rare]
    assert [(i["cause"], i["device_id"]) for i in items] == [("device_offline", None)]


def test_wait_for_the_site_check_counts_from_when_the_camera_began_failing(fleet):
    second = camera(fleet, "Rampa", "192.0.2.43")
    third = camera(fleet, "Wjazd", "192.0.2.45")
    send(fleet, [result(fleet, device_id=third)])
    send(fleet, failure(fleet, "offline"))
    first, repeat = failure(fleet, "offline", device_id=second)
    send(fleet, [first])
    with fleet.sessions() as db:
        db.get(Device, uuid.UUID(second)).status_changed_at = utc_now() - timedelta(minutes=10)
        db.commit()
    send(fleet, [repeat])
    assert {i["device_id"] for i in open_items(fleet)} == {fleet.device, second}


def test_quick_check_results_wait_for_the_next_scheduled_tests(fleet):
    second = camera(fleet, "Rampa", "192.0.2.43")
    third = camera(fleet, "Wjazd", "192.0.2.45")
    earlier = (utc_now() - timedelta(seconds=260)).isoformat()
    # Quick checks: one result for each camera in one delivery, no repeat.
    send(
        fleet,
        [
            result(fleet, "offline", device_id=id, tested_at=earlier)
            for id in (fleet.device, second, third)
        ],
    )
    sweep(ctx(fleet))
    assert open_items(fleet) == []
    send(fleet, failure(fleet, "offline"))  # the first scheduled test, minutes later
    assert [i["device_id"] for i in open_items(fleet)] == [None]


def test_two_dead_cameras_next_to_working_ones_are_no_site_alarm(fleet):
    working = camera(fleet, "Rampa", "192.0.2.43")
    dead = camera(fleet, "Wjazd", "192.0.2.45")
    earlier = (utc_now() - timedelta(seconds=260)).isoformat()
    send(fleet, [result(fleet, device_id=working, tested_at=earlier)])
    send(fleet, failure(fleet, "offline"))
    send(fleet, failure(fleet, "offline", device_id=dead))
    assert [i["device_id"] for i in open_items(fleet)] == [fleet.device]


def test_unclear_answer_then_failure_is_confirmed(fleet):
    send(fleet, [result(fleet, "unknown")])
    send(fleet, [result(fleet, "offline")])
    assert [i["cause"] for i in open_items(fleet)] == ["device_offline"]


def test_working_camera_tested_rarely_still_counts_as_working(fleet):
    second = camera(fleet, "Rampa", "192.0.2.43")
    rare = camera(fleet, "Rzadka", "192.0.2.46")
    with fleet.sessions() as db:
        db.get(Device, uuid.UUID(rare)).scan_interval_s = 3600
        db.commit()
    old = (utc_now() - timedelta(minutes=20)).isoformat()
    send(fleet, [result(fleet, device_id=rare, tested_at=old)])
    send(fleet, failure(fleet, "offline"))
    send(fleet, failure(fleet, "offline", device_id=second))
    items = open_items(fleet)
    assert None not in {i["device_id"] for i in items}
    assert fleet.device in {i["device_id"] for i in items}
