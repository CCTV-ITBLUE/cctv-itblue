"""Etap 10 (central 1.21.0, probe 1.10.0): three groups of tests set on the probe, a camera's own
exceptions, what the probe is told to do, picture kinds turned off, and a sabotage trial."""

import uuid
from datetime import timedelta

from sqlalchemy import select

from agent import diagnostics, watch
from app.kernel import recorder_monitor
from app.kernel import test_profile as tp
from app.kernel.models import Device, KernelEvent, Location, MonitoringPolicy, Probe, utc_now
from app.modules.notifications.models import NotificationDelivery, NotificationTarget
from tests.test_notifications import deliver, recipient
from tests.test_picture_alarms import picture_alarms, seen
from tests.test_roles import person

API = "/api/v1"


def tasks(fleet):
    return fleet.client.get(f"{API}/probes/tasks", headers=fleet.headers).json()


def test_a_camera_follows_its_probe_unless_it_says_otherwise():
    probe = {"basic.ping": False, "picture_every_s": 0}
    values, sources = tp.effective(probe, {"picture_every_s": 120, "advanced": False})
    assert values["basic.ping"] is False and sources["basic.ping"] == "probe"
    assert values["picture_every_s"] == 120 and sources["picture_every_s"] == "own"
    assert values["advanced"] is False and sources["advanced"] == "own"
    assert sources["basic.port"] == "default" and values["basic.port"] is True
    checks = tp.camera_checks(values)
    assert checks == {"ping": False, "port": True, "quick": True, "auth": False, "frame": False}
    assert tp.image_mode(values) == "patrol"
    assert tp.image_mode(tp.effective(probe)[0]) == "guard"
    assert tp.image_mode(tp.effective(None, {"picture": False})[0]) == "off"
    off = {f"picture.{k}": False for k in tp.GROUPS["picture"]}
    assert tp.image_mode(tp.effective(None, off)[0]) == "off"
    assert not tp.tested(tp.effective(None, {"basic": False, "advanced": False})[0])
    assert tp.clean({"basic": "yes", "nope": True, "picture_every_s": 7}) == {}


def test_the_probe_is_told_which_parts_to_run(fleet):
    assert tasks(fleet)["devices"][0]["checks"]["ping"] is True
    saved = fleet.client.put(
        f"{API}/probes/{fleet.probe}/tests",
        json={"profile": {"basic.ping": False, "picture_every_s": 0}, "scan_interval_s": 600},
    )
    assert saved.status_code == 200, saved.text
    task = tasks(fleet)["devices"][0]
    assert task["checks"]["ping"] is False and task["image_mode"] == "guard"
    assert task["picture_every_s"] == 0 and task["interval_s"] == 600
    with fleet.sessions() as db:
        assert db.get(Location, uuid.UUID(fleet.location)).scan_interval_s == 600
        policy = db.scalar(
            select(MonitoringPolicy).where(
                MonitoringPolicy.device_id == uuid.UUID(fleet.device),
                MonitoringPolicy.ends_at.is_(None),
            )
        )
        assert policy.interval_s == 600
    own = fleet.client.put(
        f"{API}/devices/{fleet.device}/tests",
        json={"own": {"basic.ping": True, "picture": False, "basic.quick": False}},
    )
    assert own.status_code == 200, own.text
    view = own.json()
    assert view["sources"]["basic.ping"] == "own" and view["base"]["basic.ping"] is False
    task = tasks(fleet)["devices"][0]
    assert task["checks"]["ping"] is True and task["image_mode"] == "off" and not task["quick"]
    (found,) = fleet.client.get(f"{API}/devices").json()
    assert found["image_mode"] == "off"


def test_a_camera_tested_by_nothing_is_refused(fleet):
    nothing = {"basic": False, "advanced": False}
    response = fleet.client.put(f"{API}/devices/{fleet.device}/tests", json={"own": nothing})
    assert response.status_code == 422
    response = fleet.client.put(f"{API}/probes/{fleet.probe}/tests", json={"profile": nothing})
    assert response.status_code == 422
    bad = fleet.client.put(f"{API}/devices/{fleet.device}/tests", json={"own": {"x": True}})
    assert bad.status_code == 422
    bad = fleet.client.put(
        f"{API}/devices/{fleet.device}/tests", json={"own": {"picture_every_s": 7}}
    )
    assert bad.status_code == 422


def test_the_old_picture_mode_becomes_the_cameras_own_choice(fleet):
    assert (
        fleet.client.put(f"{API}/devices/{fleet.device}/image", json={"mode": "guard"}).status_code
        == 200
    )
    assert tasks(fleet)["devices"][0]["image_mode"] == "guard"
    with fleet.sessions() as db:
        assert db.get(Device, uuid.UUID(fleet.device)).test_profile["picture_every_s"] == 0
    assert fleet.client.get(f"{API}/devices/{fleet.device}/image").json()["mode"] == "guard"


def test_a_kind_turned_off_opens_nothing_and_ends_its_alarm(fleet):
    seen(fleet, "covered", brightness=200.0, contrast=2.0)
    assert picture_alarms(fleet) == [("image_covered", None)]
    fleet.client.put(
        f"{API}/devices/{fleet.device}/tests", json={"own": {"picture.covered": False}}
    )
    seen(fleet, "covered", brightness=200.0, contrast=2.0)
    assert picture_alarms(fleet) == [("image_covered", "changed")]
    seen(fleet, "frozen")
    assert ("image_frozen", None) in picture_alarms(fleet)


def test_a_trial_tells_only_whoever_started_it(fleet):
    recipient(fleet)  # the administrator's own e-mail
    other = person(fleet, [fleet.location])
    response = fleet.client.post(
        f"{API}/notifications/targets",
        json={
            "label": "jan",
            "channel": "email",
            "address": "jan@example.test",
            "owner_id": other["id"],
        },
    )
    assert response.status_code == 201, response.text
    started = fleet.client.post(f"{API}/devices/{fleet.device}/trial")
    assert started.status_code == 201, started.text
    assert started.json()["running"] is True
    task = tasks(fleet)["devices"][0]
    assert task["image_mode"] == "guard" and task["picture_every_s"] == 0
    seen(fleet, "covered", brightness=200.0, contrast=2.0)
    assert picture_alarms(fleet) == []  # a trial is no outage
    messages = []
    deliver(fleet, lambda cfg, t, m, id: messages.append(m))
    with fleet.sessions() as db:
        sent = db.scalars(select(NotificationDelivery).where(NotificationDelivery.status == "sent"))
        assert [db.get(NotificationTarget, d.target_id).label for d in sent] == [
            "first@example.test"
        ]
    assert len(messages) == 1
    assert "PRÓBA sabotażu" in messages[0]["title"] and "zakrycie" in messages[0]["title"]
    view = fleet.client.get(f"{API}/devices/{fleet.device}/trial").json()
    assert [x["kind"] for x in view["found"]] == ["covered"]
    seen(fleet, "ok")
    view = fleet.client.get(f"{API}/devices/{fleet.device}/trial").json()
    assert [x["kind"] for x in view["found"]] == ["covered", "ok"]
    stopped = fleet.client.delete(f"{API}/devices/{fleet.device}/trial").json()
    assert stopped["running"] is False
    assert tasks(fleet)["devices"][0]["image_mode"] == "patrol"


def test_a_finished_trial_is_told_to_the_probe(fleet):
    fleet.client.post(f"{API}/devices/{fleet.device}/trial")
    with fleet.sessions() as db:
        device = db.get(Device, uuid.UUID(fleet.device))
        device.picture_trial = {**device.picture_trial, "until": utc_now().isoformat()}
        before = db.get(Location, uuid.UUID(fleet.location)).config_version
        db.commit()
    with fleet.sessions() as db:
        tp.end_trials(db, utc_now() + timedelta(seconds=1))
        db.commit()
    with fleet.sessions() as db:
        assert db.get(Location, uuid.UUID(fleet.location)).config_version == before + 1
        assert db.get(Device, uuid.UUID(fleet.device)).picture_trial["ended"] is True
        assert not db.scalars(
            select(KernelEvent).where(KernelEvent.topic == "picture.trial.v1")
        ).all()


def test_the_location_tab_lists_what_is_checked(fleet):
    seen(fleet, "ok")
    view = fleet.client.get(f"{API}/locations/{fleet.location}/tests").json()
    assert [g["id"] for g in view["groups"]] == ["basic", "advanced", "picture", "recorder"]
    (camera,) = view["cameras"]
    assert camera["last"]["ping"] is True and camera["image_mode"] == "patrol"
    assert view["probe"]["id"] == fleet.probe


def test_a_recorder_part_turned_off_is_ruled_out(fleet, monkeypatch):
    found = {("disk_failed", None): "Dysk 1: błąd", ("recorder_offline", None): None}
    monkeypatch.setattr(recorder_monitor, "judged", lambda db, recorder, now: dict(found))
    rec = type("R", (), {"location_id": uuid.UUID(fleet.location), "test_profile": None})()
    with fleet.sessions() as db:
        assert recorder_monitor.assess(db, rec, utc_now())[("disk_failed", None)] == "Dysk 1: błąd"
        probe = db.get(Probe, uuid.UUID(fleet.probe))
        probe.test_profile = {"recorder.disks": False}
        db.flush()
        assert recorder_monitor.assess(db, rec, utc_now())[("disk_failed", None)] is None


# The probe's side.


def test_the_probe_runs_only_the_parts_it_is_given(monkeypatch):
    calls = []
    monkeypatch.setattr(diagnostics, "ping", lambda host: calls.append("ping") or (False, None))
    monkeypatch.setattr(diagnostics, "tcp", lambda host, port: calls.append("port") or True)
    monkeypatch.setattr(diagnostics, "authenticate", lambda task: calls.append("auth") or True)
    monkeypatch.setattr(diagnostics, "frame", lambda task, **k: calls.append("frame") or True)
    task = {"ip_address": "192.0.2.1", "rtsp_port": 554, "rtsp_path": "/"}
    assert diagnostics.diagnose(task)["outcome"] == "online"
    assert calls == ["ping", "port", "auth", "frame"]
    calls.clear()
    no_ping = task | {"checks": {"ping": False, "frame": False}}
    result = diagnostics.diagnose(no_ping)
    assert result["outcome"] == "online" and calls == ["port", "auth"] and result["ping_ok"] is None
    calls.clear()
    picture_only = task | {"checks": {"ping": False, "port": False, "auth": False}}
    assert diagnostics.diagnose(picture_only)["outcome"] == "online" and calls == ["frame"]
    calls.clear()
    nothing = task | {"checks": dict.fromkeys(("ping", "port", "auth", "frame"), False)}
    diagnostics.diagnose(nothing)
    assert calls == ["ping", "port", "auth", "frame"]  # never a test of nothing


def test_a_camera_is_looked_at_as_often_as_chosen():
    cam = watch.Camera.__new__(watch.Camera)
    cam.task = {"picture_every_s": 120}
    assert cam.every == 120
    cam.task = {"picture_every_s": 5}
    assert cam.every == 15
    cam.task = {}
    assert cam.every == watch.PATROL_EVERY_S
    assert watch.same_stream({"picture_every_s": 45}, {"picture_every_s": 45})
    assert not watch.same_stream({"picture_every_s": 45}, {"picture_every_s": 60})


# After the independent review.


def full(monkeypatch, more_guard=0, guarded=0):
    from app.kernel import picture_api, test_settings_api

    found = {"more_guard": more_guard, "guarded": guarded}
    monkeypatch.setattr(picture_api, "room", lambda db, probe, now: found)
    monkeypatch.setattr(test_settings_api, "room", lambda db, probe, now: found)


def test_a_new_camera_never_overloads_a_probe_watching_without_a_break(fleet, monkeypatch):
    with fleet.sessions() as db:
        db.get(Probe, uuid.UUID(fleet.probe)).test_profile = {"picture_every_s": 0}
        db.commit()
    full(monkeypatch, more_guard=1, guarded=0)
    added = fleet.client.post(
        f"{API}/devices",
        json={"name": "Kasa", "location_id": fleet.location, "ip_address": "192.0.2.90"},
    )
    assert added.status_code == 201, added.text
    with fleet.sessions() as db:
        # Brama is set to look without a break but not measured yet: it takes the one place.
        new = db.get(Device, uuid.UUID(added.json()["id"]))
        assert new.test_profile == {"picture_every_s": tp.DEFAULT_EVERY_S}
        assert db.get(Device, uuid.UUID(fleet.device)).test_profile is None


def test_a_trial_needs_room_unless_the_camera_is_watched_already(fleet, monkeypatch):
    full(monkeypatch, more_guard=0)
    refused = fleet.client.post(f"{API}/devices/{fleet.device}/trial")
    assert refused.status_code == 409
    with fleet.sessions() as db:
        db.get(Device, uuid.UUID(fleet.device)).test_profile = {"picture_every_s": 0}
        db.commit()
    assert fleet.client.post(f"{API}/devices/{fleet.device}/trial").status_code == 201


def test_a_result_taken_during_a_trial_stays_a_trial(fleet):
    from app.kernel.services import picture_settings

    now = utc_now()
    device = Device(
        test_profile=None,
        picture_trial={
            "started_at": (now - timedelta(minutes=10)).isoformat(),
            "until": (now - timedelta(seconds=5)).isoformat(),
        },
    )
    assert picture_settings(device, None, now - timedelta(seconds=30))["trial"]
    assert picture_settings(device, None, now)["trial"] is None
    assert picture_settings(device, None, now - timedelta(minutes=11))["trial"] is None


def test_a_good_picture_during_a_trial_ends_an_earlier_alarm(fleet):
    seen(fleet, "frozen")
    fleet.client.post(f"{API}/devices/{fleet.device}/trial")
    seen(fleet, "ok")
    assert picture_alarms(fleet) == [("image_frozen", "recovered")]


def test_a_blocked_ping_alone_is_no_outage_when_login_is_checked(monkeypatch):
    calls = []
    monkeypatch.setattr(diagnostics, "ping", lambda host: calls.append("ping") or (False, None))
    monkeypatch.setattr(diagnostics, "tcp", lambda host, port: calls.append("port") or True)
    monkeypatch.setattr(diagnostics, "authenticate", lambda task: calls.append("auth") or True)
    monkeypatch.setattr(diagnostics, "frame", lambda task, **k: calls.append("frame") or True)
    task = {"ip_address": "192.0.2.1", "rtsp_port": 554, "rtsp_path": "/"}
    ping_only = task | {"checks": {"port": False}}
    assert diagnostics.diagnose(ping_only)["outcome"] == "online"
    assert calls == ["ping", "auth", "frame"]
    calls.clear()
    monkeypatch.setattr(diagnostics, "frame", lambda task, **k: calls.append("frame") or False)
    monkeypatch.setattr(diagnostics, "tcp", lambda host, port: calls.append("port") or False)
    picture = task | {"checks": {"port": False, "auth": False}}
    assert diagnostics.diagnose(picture)["outcome"] == "offline"  # nothing answers at all
    calls.clear()
    live = task | {"checks": {"auth": False}}
    monkeypatch.setattr(diagnostics, "ping", lambda host: calls.append("ping") or (True, 3.0))
    found = diagnostics.diagnose(live, connect_only=True)
    assert found["outcome"] == "online" and "auth" not in calls


def test_a_refused_password_stops_only_the_tests_that_use_it():
    from agent.main import logs_in

    assert logs_in({})
    assert logs_in({"checks": {"auth": False}})
    assert not logs_in({"checks": {"auth": False, "frame": False}})


def test_a_replacing_probe_takes_over_the_choice_of_tests(fleet):
    from app.kernel.models import ProbeAssignmentPeriod

    with fleet.sessions() as db:
        old = db.get(Probe, uuid.UUID(fleet.probe))
        old.test_profile = {"basic.ping": False}
        new = Probe(id=uuid.uuid4(), name="Nowa", is_primary=False)
        db.add(
            ProbeAssignmentPeriod(
                id=uuid.uuid4(), probe_id=old.id, location_id=uuid.UUID(fleet.location)
            )
        )
        db.flush()
        tp.inherit_from_predecessor(db, new, uuid.UUID(fleet.location))
        assert new.test_profile == {"basic.ping": False}
