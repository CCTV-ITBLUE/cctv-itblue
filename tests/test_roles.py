"""Two roles: an Administrator does everything, a Użytkownik sees only the given locations."""

import uuid

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.kernel.models import AuditEvent, Operator, utc_now
from app.modules.notifications.models import NotificationTarget
from app.modules.telegram_bot.bot import in_scope, open_incidents, state_text
from app.modules.telegram_bot.invites import chat_target
from tests.conftest import failure, post, send
from tests.test_notifications import deliver

NEW_PASSWORD = "user-own-passphrase-1"


def person(fleet, locations, role="user", username="jan", panel=True):
    return post(
        fleet.client,
        "/users",
        {
            "username": username,
            "display_name": "Jan Kowalski",
            "role": role,
            "location_ids": locations,
            "panel_access": panel,
        },
    )


def signed_in(fleet, username, password):
    client = TestClient(fleet.app, client=("127.0.0.1", 50001))
    response = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    client.headers["X-CSRF-Token"] = response.json()["csrf_token"]
    return client, response.json()


def ready_user(fleet, locations):
    created = person(fleet, locations)
    client, me = signed_in(fleet, "jan", created["temporary_password"])
    assert me["role"] == "user" and me["must_change_password"]
    changed = client.post(
        "/api/v1/auth/password",
        json={"current": created["temporary_password"], "new": NEW_PASSWORD},
    )
    assert changed.status_code == 200 and not changed.json()["must_change_password"]
    return client, created


def second_location(fleet):
    location = post(
        fleet.client, "/locations", {"name": "Letnia", "organization_id": fleet.organization}
    )["id"]
    device = post(
        fleet.client,
        "/devices",
        {"name": "Winda", "location_id": location, "ip_address": "192.0.2.77"},
    )["id"]
    return location, device


def test_temporary_password_must_be_changed_first(fleet):
    created = person(fleet, [fleet.location])
    assert len(created["temporary_password"]) >= 12
    client, _ = signed_in(fleet, "jan", created["temporary_password"])
    assert client.get("/api/v1/devices").status_code == 403
    wrong = client.post("/api/v1/auth/password", json={"current": "nope", "new": NEW_PASSWORD})
    assert wrong.status_code == 422
    client.post(
        "/api/v1/auth/password",
        json={"current": created["temporary_password"], "new": NEW_PASSWORD},
    )
    assert client.get("/api/v1/devices").status_code == 200
    with fleet.sessions() as db:
        row = db.scalar(select(Operator).where(Operator.username == "jan"))
        assert created["temporary_password"] not in row.password_hash


def test_user_sees_only_given_locations(fleet):
    other_location, other_device = second_location(fleet)
    client, _ = ready_user(fleet, [other_location])
    assert [x["id"] for x in client.get("/api/v1/locations").json()] == [other_location]
    devices = client.get("/api/v1/devices").json()
    assert [x["id"] for x in devices] == [other_device]
    assert "username" not in devices[0] and "rtsp_path" not in devices[0]
    assert len(client.get("/api/v1/organizations").json()) == 1
    for path in (
        f"/api/v1/devices/{fleet.device}/history",
        f"/api/v1/devices/{fleet.device}/maintenance",
        f"/api/v1/locations/{fleet.location}/maintenance",
        f"/api/v1/reports?location_id={fleet.location}&month=2026-12",
    ):
        assert client.get(path).status_code in (404, 422), path
    assert client.post(f"/api/v1/devices/{fleet.device}/test").status_code == 404
    assert client.post(f"/api/v1/devices/{fleet.device}/snapshot").status_code == 404
    send(fleet, failure(fleet))  # an outage in the location the user does not see
    assert client.get("/api/v1/incidents").json() == []
    assert client.get("/api/v1/dashboard").json()["incidents"] == 0
    admin_view = fleet.client.get("/api/v1/incidents").json()
    assert len(admin_view) == 1
    incident = admin_view[0]["id"]
    assert client.get(f"/api/v1/incidents/{incident}").status_code == 404
    assert client.post(f"/api/v1/incidents/{incident}/ack").status_code == 404


def test_user_works_in_own_location(fleet):
    client, _ = ready_user(fleet, [fleet.location])
    send(fleet, failure(fleet))
    incidents = client.get("/api/v1/incidents").json()
    assert len(incidents) == 1
    assert client.post(f"/api/v1/incidents/{incidents[0]['id']}/ack").status_code == 200
    assert client.post(f"/api/v1/devices/{fleet.device}/test").status_code == 201


def test_admin_routes_are_closed_and_logged(fleet):
    client, _ = ready_user(fleet, [fleet.location])
    for method, path in (
        ("get", "/api/v1/probes"),
        ("get", "/api/v1/users"),
        ("get", "/api/v1/events"),
        ("get", "/api/v1/notifications/targets"),
        ("post", f"/api/v1/locations/{fleet.location}/maintenance"),
        ("put", f"/api/v1/devices/{fleet.device}"),
        ("post", f"/api/v1/probes/{fleet.probe}/commands"),
    ):
        call = getattr(client, method)
        response = call(path) if method == "get" else call(path, json={})
        assert response.status_code == 403, (path, response.status_code)
    with fleet.sessions() as db:
        denied = list(db.scalars(select(AuditEvent).where(AuditEvent.action == "access.denied")))
        assert len(denied) == 7 and denied[0].actor == "jan"


def test_last_administrator_stays(fleet):
    me = next(x for x in fleet.client.get("/api/v1/users").json() if x["username"] == "operator")
    body = {
        "display_name": "Admin",
        "role": "user",
        "location_ids": [fleet.location],
        "active": True,
    }
    response = fleet.client.put(f"/api/v1/users/{me['id']}", json=body)
    assert response.status_code == 409
    response = fleet.client.put(
        f"/api/v1/users/{me['id']}",
        json={"display_name": "Admin", "role": "admin", "active": False},
    )
    assert response.status_code == 409


def test_role_change_signs_out_and_takes_effect(fleet):
    other_location, _ = second_location(fleet)
    client, created = ready_user(fleet, [fleet.location])
    body = {"display_name": "Jan", "role": "user", "location_ids": [other_location], "active": True}
    assert fleet.client.put(f"/api/v1/users/{created['id']}", json=body).status_code == 200
    # Locations change at once, without signing in again.
    assert [x["id"] for x in client.get("/api/v1/locations").json()] == [other_location]
    body = {**body, "active": False}
    fleet.client.put(f"/api/v1/users/{created['id']}", json=body)
    assert client.get("/api/v1/locations").status_code == 401


def test_user_without_locations_is_refused(fleet):
    response = fleet.client.post(
        "/api/v1/users",
        json={"username": "pusty", "display_name": "P", "role": "user", "location_ids": []},
    )
    assert response.status_code == 422


def test_notification_only_person_cannot_sign_in(fleet):
    created = person(fleet, [fleet.location], panel=False)
    assert created["temporary_password"] is None
    reset = fleet.client.post(f"/api/v1/users/{created['id']}/password")
    assert reset.status_code == 409


def test_user_recipient_hears_only_own_locations(fleet):
    other_location, _ = second_location(fleet)
    created = person(fleet, [other_location])
    post(
        fleet.client,
        "/notifications/targets",
        {
            "label": "Jan",
            "channel": "email",
            "address": "jan@example.test",
            "owner_id": created["id"],
        },
    )
    refused = fleet.client.post(
        "/api/v1/notifications/targets",
        json={
            "label": "Jan 2",
            "channel": "email",
            "address": "jan2@example.test",
            "owner_id": created["id"],
            "location_ids": [fleet.location],
        },
    )
    assert refused.status_code == 422
    messages = []
    send(fleet, failure(fleet))  # in fleet.location, not Jan's
    deliver(fleet, lambda cfg, t, m, id: messages.append(id))
    assert messages == []


def test_user_recipient_gets_own_location(fleet):
    created = person(fleet, [fleet.location])
    post(
        fleet.client,
        "/notifications/targets",
        {
            "label": "Jan",
            "channel": "email",
            "address": "jan@example.test",
            "owner_id": created["id"],
        },
    )
    messages = []
    send(fleet, failure(fleet))
    deliver(fleet, lambda cfg, t, m, id: messages.append(m["title"]))
    assert len(messages) == 1 and messages[0].startswith("AWARIA")


def test_telegram_chat_of_user_sees_own_locations(fleet):
    other_location, _ = second_location(fleet)
    created = person(fleet, [other_location])
    send(fleet, failure(fleet))
    deliver(fleet, lambda *a: None)
    with fleet.sessions() as db:
        target = NotificationTarget(
            owner_id=uuid.UUID(created["id"]),
            label="Jan",
            channel="telegram",
            fingerprint=__import__("hashlib").sha256(b"telegram:555").hexdigest(),
            config_encrypted="unused",
            enabled=True,
        )
        db.add(target)
        db.commit()
        chat = chat_target(db, 555)
        assert chat is not None
        assert not in_scope(chat, uuid.UUID(fleet.location))
        assert in_scope(chat, uuid.UUID(other_location))
        assert open_incidents(db, chat) == []
        assert "Magazyn" not in state_text(db, chat)


def test_user_opens_the_panel(fleet):
    client, _ = ready_user(fleet, [fleet.location])
    assert client.get("/api/v1/modules").status_code == 200
    assert client.get("/api/v1/releases").status_code == 200
    brief = client.get("/api/v1/probes/brief").json()
    assert [x["id"] for x in brief] == [fleet.probe] and "lan_ip" not in brief[0]


def test_login_ignores_letter_case(fleet):
    created = person(fleet, [fleet.location])
    signed_in(fleet, "JAN", created["temporary_password"])


def test_archived_location_does_not_block_switching_off(fleet):
    other_location, other_device = second_location(fleet)
    created = person(fleet, [fleet.location, other_location])
    assert fleet.client.post(f"/api/v1/devices/{other_device}/archive").status_code == 200
    archived = fleet.client.post(f"/api/v1/locations/{other_location}/archive")
    assert archived.status_code == 200, archived.text
    body = {
        "display_name": "Jan",
        "role": "user",
        "location_ids": created["location_ids"],
        "active": False,
    }
    response = fleet.client.put(f"/api/v1/users/{created['id']}", json=body)
    assert response.status_code == 200, response.text
    # Kept on the list: it comes back to the person if the location is restored.
    assert set(response.json()["location_ids"]) == {fleet.location, other_location}


def test_user_with_only_archived_locations_can_be_switched_off(fleet):
    other_location, other_device = second_location(fleet)
    created = person(fleet, [other_location])
    fleet.client.post(f"/api/v1/devices/{other_device}/archive")
    fleet.client.post(f"/api/v1/locations/{other_location}/archive")
    body = {"display_name": "Jan", "role": "user", "location_ids": [other_location]}
    off = fleet.client.put(f"/api/v1/users/{created['id']}", json={**body, "active": False})
    assert off.status_code == 200, off.text
    on = fleet.client.put(f"/api/v1/users/{created['id']}", json={**body, "active": True})
    assert on.status_code == 422


def test_probe_outage_elsewhere_stays_with_administrators(fleet):
    """A probe standing in location A also tests B: its outage names A and its client."""
    from app.kernel.models import KernelEvent, Probe
    from app.modules.alarms.models import Incident
    from app.modules.notifications.models import NotificationDelivery, NotificationEvent
    from app.modules.telegram_bot.bot import concerns

    other_location, _ = second_location(fleet)
    created = person(fleet, [other_location])
    target = post(
        fleet.client,
        "/notifications/targets",
        {
            "label": "Jan",
            "channel": "email",
            "address": "jan@example.test",
            "owner_id": created["id"],
        },
    )
    with fleet.sessions() as db:
        payload = {
            "incident_id": str(uuid.uuid4()),
            "location_id": fleet.location,
            "location_ids": [fleet.location, other_location],
            "severity": "critical",
        }
        kernel = KernelEvent(topic="alarm.opened.v1", subject_id="x", payload=payload)
        db.add(kernel)
        db.flush()
        db.add(NotificationEvent(id=kernel.id, kind="opened", payload=payload))
        db.commit()
    deliver(fleet, lambda *a: None)
    with fleet.sessions() as db:
        assert not db.scalar(
            select(NotificationDelivery.id).where(
                NotificationDelivery.target_id == uuid.UUID(target["id"])
            )
        )
        probe = db.get(Probe, uuid.UUID(fleet.probe))
        incident = Incident(
            location_id=uuid.UUID(fleet.location),
            probe_id=probe.id,
            cause="probe_offline",
            severity="critical",
            opened_at=probe.last_seen_at or utc_now(),
        )
        chat = NotificationTarget(
            owner_id=uuid.UUID(created["id"]),
            label="Jan",
            channel="telegram",
            fingerprint="f" * 64,
            config_encrypted="unused",
            enabled=True,
        )
        chat.allowed = {other_location}
        assert not concerns(db, chat, incident)


def test_repeated_refusals_are_logged_once(fleet):
    client, _ = ready_user(fleet, [fleet.location])
    for _ in range(5):
        assert client.get("/api/v1/users").status_code == 403
    with fleet.sessions() as db:
        assert (
            len(list(db.scalars(select(AuditEvent).where(AuditEvent.action == "access.denied"))))
            == 1
        )
