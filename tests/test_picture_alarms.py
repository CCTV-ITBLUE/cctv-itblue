"""Central 1.17.0: picture alarms from the probe's report, camera modes and the probe's room."""

import uuid
from datetime import timedelta
from types import SimpleNamespace

from sqlalchemy import select

from app.kernel import probe_load
from app.kernel.models import Device, ProbeLoad, TestLog, TestOutcome, utc_now
from app.modules.alarms.models import Incident, IncidentCause
from app.modules.alarms.picture import PICTURE
from app.modules.notifications.preferences import defaults, verdict
from tests.conftest import result, send
from tests.test_notifications import deliver, recipient


def picture(state, since=None, watched=None, **numbers):
    now = utc_now()
    return {
        "brightness": 80.0,
        "contrast": 40.0,
        "sharpness": 300.0,
        "change": 1.5,
        "night": False,
        "state": state,
        "since": (since or now).isoformat(),
        "watched_since": (watched or now - timedelta(hours=1)).isoformat(),
        **numbers,
    }


def seen(fleet, state, at=None, **kwargs):
    at = at or utc_now()
    return send(fleet, [result(fleet, tested_at=at.isoformat(), image=picture(state, **kwargs))])


def picture_alarms(fleet):
    with fleet.sessions() as db:
        return sorted(
            (i.cause.value, i.closed_kind)
            for i in db.scalars(select(Incident).where(Incident.cause.in_(PICTURE)))
        )


def history(fleet, days, contrast=40.0, sharpness=300.0, hour_of=None):
    """Earlier results of the camera with picture numbers, every hour."""
    now = utc_now()
    with fleet.sessions() as db:
        for hours in range(24 * days, 20, -1):
            at = now - timedelta(hours=hours)
            dark = hour_of is not None and abs((at - hour_of) % timedelta(days=1)) < timedelta(
                minutes=30
            )
            db.add(
                TestLog(
                    result_id=uuid.uuid4(),
                    cycle_id=uuid.uuid4(),
                    device_id=uuid.UUID(fleet.device),
                    tested_at=at,
                    received_at=at,
                    outcome=TestOutcome.ONLINE,
                    image_brightness=80.0,
                    image_contrast=3.0 if dark else contrast,
                    image_sharpness=sharpness,
                    image_night=False,
                )
            )
        db.commit()


def test_tasks_carry_the_picture_mode_and_numbers_are_stored(fleet):
    tasks = fleet.client.get("/api/v1/probes/tasks", headers=fleet.headers).json()
    assert tasks["accepts_image"] is True
    assert tasks["devices"][0]["image_mode"] == "patrol"
    seen(fleet, "ok")
    with fleet.sessions() as db:
        row = db.scalar(select(TestLog).where(TestLog.image_sharpness.is_not(None)))
        assert row.image_contrast == 40.0 and row.image_night is False


def test_numbers_only_with_a_picture(fleet):
    response = fleet.client.post(
        "/api/v1/probes/results",
        headers=fleet.headers,
        json={
            "batch_id": str(uuid.uuid4()),
            "instance_id": fleet.instance,
            "results": [result(fleet, "offline", image=picture("ok"))],
        },
    )
    assert response.status_code == 422


def test_a_covered_camera_opens_an_urgent_alarm_and_closes_when_seen_again(fleet):
    recipient(fleet)
    since = utc_now() - timedelta(seconds=12)
    seen(fleet, "covered", since=since)
    with fleet.sessions() as db:
        incident = db.scalar(select(Incident).where(Incident.cause == IncidentCause.IMAGE_COVERED))
        assert abs((incident.opened_at - since).total_seconds()) < 1
        assert incident.severity == "critical"
    messages = []
    deliver(fleet, lambda cfg, t, m, id: messages.append(m))
    assert messages and messages[0]["title"].startswith("ZAKRYCIE KAMERY: Brama")
    assert "Ostatni poprawny test" not in messages[0]["body"]
    seen(fleet, "ok")
    assert picture_alarms(fleet) == [("image_covered", "recovered")]


def test_an_online_result_alone_does_not_close_a_picture_alarm(fleet):
    seen(fleet, "frozen")
    send(fleet, [result(fleet)])  # an older probe, or no fresh picture
    assert picture_alarms(fleet) == [("image_frozen", None)]


def test_dark_at_this_hour_on_earlier_days_is_a_light_switched_off(fleet):
    now = utc_now()
    history(fleet, 3, hour_of=now)
    seen(fleet, "covered", at=now)
    assert picture_alarms(fleet) == []


def test_a_dark_cover_of_a_new_camera_is_not_an_alarm_yet(fleet):
    """Review: on rollout every camera is new; a light switched off must not wake anyone."""
    seen(fleet, "covered", brightness=5.0, contrast=2.0)
    assert picture_alarms(fleet) == []
    seen(fleet, "covered", brightness=200.0, contrast=2.0)  # bright and flat: paint or cloth
    assert picture_alarms(fleet) == [("image_covered", None)]


def test_a_long_cover_does_not_teach_that_darkness_is_normal(fleet):
    now = utc_now()
    history(fleet, 4)
    seen(fleet, "covered", brightness=200.0)
    with fleet.sessions() as db:  # covered 3 days ago and still: dark results every hour since
        incident = db.scalar(select(Incident).where(Incident.cause == IncidentCause.IMAGE_COVERED))
        incident.opened_at = now - timedelta(days=3)
        incident.closed_at, incident.closed_kind = now - timedelta(minutes=1), "recovered"
        for row in db.scalars(select(TestLog).where(TestLog.tested_at >= now - timedelta(days=3))):
            row.image_contrast = 2.0
        db.commit()
    seen(fleet, "covered")  # covered again: the dark days were the cover, not night
    with fleet.sessions() as db:
        assert db.scalar(
            select(Incident).where(
                Incident.cause == IncidentCause.IMAGE_COVERED, Incident.closed_at.is_(None)
            )
        )


def test_an_old_cover_replayed_after_an_outage_opens_nothing(fleet):
    old = utc_now() - timedelta(hours=1)
    seen(fleet, "covered", at=old, since=old)
    assert picture_alarms(fleet) == []


def test_a_turned_camera_needs_the_old_place_or_learning_again(fleet):
    seen(fleet, "moved")
    # The probe restarted after the move: it does not know the old place, so nothing closes.
    seen(fleet, "ok", watched=utc_now())
    assert picture_alarms(fleet) == [("image_moved", None)]
    response = fleet.client.post(f"/api/v1/devices/{fleet.device}/image/learn")
    assert response.status_code == 200
    from app.kernel.runtime import run_cycle

    run_cycle(fleet.sessions, fleet.app.state.modules, fleet.settings, "alarms", force=True)
    assert picture_alarms(fleet) == [("image_moved", "changed")]
    tasks = fleet.client.get("/api/v1/probes/tasks", headers=fleet.headers).json()
    assert tasks["devices"][0]["image_learn_from"]


def test_switching_the_picture_off_ends_its_alarms(fleet):
    seen(fleet, "covered")
    response = fleet.client.put(f"/api/v1/devices/{fleet.device}/image", json={"mode": "off"})
    assert response.status_code == 200
    from app.kernel.runtime import run_cycle

    run_cycle(fleet.sessions, fleet.app.state.modules, fleet.settings, "alarms", force=True)
    assert picture_alarms(fleet) == [("image_covered", "changed")]
    tasks = fleet.client.get("/api/v1/probes/tasks", headers=fleet.headers).json()
    assert tasks["devices"][0]["image_mode"] == "off"


def test_a_blurred_picture_after_a_week_of_learning(fleet):
    history(fleet, 8, sharpness=300.0)
    for minutes in (15, 10, 5):
        seen(fleet, "ok", at=utc_now() - timedelta(minutes=minutes), sharpness=50.0)
    assert picture_alarms(fleet) == [("image_blurry", None)]
    with fleet.sessions() as db:
        incident = db.scalar(select(Incident).where(Incident.cause == IncidentCause.IMAGE_BLURRY))
        assert incident.severity == "warning"
    seen(fleet, "ok", sharpness=280.0)
    assert picture_alarms(fleet) == [("image_blurry", "recovered")]


def test_no_blurred_alarm_while_learning(fleet):
    history(fleet, 2, sharpness=300.0)
    for minutes in (15, 10, 5):
        seen(fleet, "ok", at=utc_now() - timedelta(minutes=minutes), sharpness=50.0)
    assert picture_alarms(fleet) == []


def test_covering_is_heard_in_quiet_hours_and_without_the_personal_delay():
    prefs = defaults()
    prefs.quiet_on, prefs.quiet_from, prefs.quiet_until = True, 0, 1439
    prefs.delay_s = 600
    event = SimpleNamespace(
        kind="opened",
        payload={"cause": "image_covered", "device_id": "x", "location_id": "y"},
    )
    incident = SimpleNamespace(opened_at=utc_now(), closed_at=None)
    for role in ("admin", "user"):
        assert verdict(prefs, role, "email", event, "opened", incident, utc_now()) == (
            "send",
            None,
        )
    event.payload["cause"] = "device_offline"
    assert verdict(prefs, "user", "email", event, "opened", incident, utc_now())[0] == "wait"


def load_sample(at, guarded=0, patrolled=0, cpu=5.0, own=150, temp=55.0):
    return {
        "started_at": at.isoformat(),
        "period_s": 300,
        "cpu_avg": cpu,
        "cpu_max": cpu + 5,
        "cores": 4,
        "ram_used_mb": 500,
        "ram_total_mb": 4000,
        "own_ram_mb": own,
        "temp_max_c": temp,
        "guarded": guarded,
        "patrolled": patrolled,
        "frames": 300 * guarded,
        "frame_ms": 4.0 if guarded else None,
        "lan_rx_kbps": 800.0,
        "stream_drops": 0,
    }


def heartbeat(fleet, load):
    body = {
        "instance_id": fleet.instance,
        "boot_id": "boot",
        "sent_at": utc_now().isoformat(),
        "software_version": "1.7.0",
        "health": {},
        "load": load,
    }
    response = fleet.client.post("/api/v1/probes/heartbeat", headers=fleet.headers, json=body)
    assert response.status_code == 200, response.text
    return response.json()


def test_load_samples_are_kept_once_and_give_the_probe_room(fleet):
    now = utc_now()
    samples = [
        load_sample(now - timedelta(minutes=5 * i), guarded=4, cpu=13.0, own=250) for i in range(8)
    ]
    assert heartbeat(fleet, samples)["accepts_load"] is True
    heartbeat(fleet, samples[:2])  # sent again after a lost answer
    with fleet.sessions() as db:
        assert len(db.scalars(select(ProbeLoad)).all()) == 8
    found = fleet.client.get(f"/api/v1/probes/{fleet.probe}/load").json()
    room = found["capacity"]
    assert room["measured"] is True and room["guarded"] == 4
    # (13 - 3) / 4 = 2.5 % a camera, 57 % left: 22 more; memory allows far more.
    assert room["per_guard"]["cpu"] == 2.5 and room["more_guard"] == 22
    assert room["limit"] == "cpu" and len(found["series"]) == 8


def test_room_is_a_guess_before_measuring_and_none_when_hot():
    now = utc_now()

    def rows(**kwargs):
        return [
            ProbeLoad(probe_id=uuid.uuid4(), **load_sample(now, **kwargs) | {"started_at": now})
        ]

    guess = probe_load.capacity(rows(cpu=10.0))
    assert guess["measured"] is False and guess["more_guard"] == 30  # (70 - 10) / 2
    hot = probe_load.capacity(rows(cpu=10.0, temp=78.0))
    assert hot["more_guard"] == 0 and hot["limit"] == "temp"
    assert probe_load.capacity([]) is None


def test_guard_is_refused_when_the_probe_is_full(fleet):
    now = utc_now()
    full = [load_sample(now - timedelta(minutes=5 * i), guarded=1, cpu=69.5) for i in range(8)]
    heartbeat(fleet, full)
    response = fleet.client.put(f"/api/v1/devices/{fleet.device}/image", json={"mode": "guard"})
    assert response.status_code == 409
    response = fleet.client.put(f"/api/v1/devices/{fleet.device}/image", json={"mode": "patrol"})
    assert response.status_code == 200
    info = fleet.client.get(f"/api/v1/devices/{fleet.device}/image").json()
    assert info["mode"] == "patrol" and info["learning"] is True and info["more_guard"] == 0
    with fleet.sessions() as db:
        assert db.get(Device, uuid.UUID(fleet.device)).image_mode == "patrol"
