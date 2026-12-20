import uuid
from datetime import timedelta
from urllib.parse import quote

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select

from agent import probe_v2
from app.kernel.models import (
    Probe,
    ProbeAssignmentPeriod,
    ProbeInvitation,
    ScheduledObservation,
    utc_now,
)
from app.kernel.models import TestLog as Measurement
from tests.conftest import post
from tests.tls_helper import Authority, mtls_server, private_key_pem

GATEWAY = {"X-ITBLUE-Probe-Gateway": "x" * 43}
OPERATOR = "/api/v1"
PAIR = "/api/v2/enrollment"
WORK = "/api/v2/probes"


@pytest.fixture
def station(operator, tmp_path, monkeypatch):
    ca = Authority("Probe enrollment test issuer")
    cert_path = tmp_path / "ca.pem"
    key_path = tmp_path / "ca.key"
    cert_path.write_text(ca.pem, encoding="ascii")
    key_path.write_bytes(private_key_pem(ca.key))
    for key, value in {
        "probe_v2_gateway_secret": SecretStr(GATEWAY["X-ITBLUE-Probe-Gateway"]),
        "probe_v2_ca_cert": str(cert_path),
        "probe_v2_ca_key": str(key_path),
        "probe_v2_enrollment_url": "https://pair.example.test",
    }.items():
        monkeypatch.setattr(operator.settings, key, value)
    operator.ca = ca
    operator.ca_path = cert_path
    return operator


def gateway_client(station, path, headers=None, refresh_certificate=None):
    def forward(request):
        merged = dict(request.headers) | GATEWAY | (headers or {})
        if refresh_certificate:
            merged["X-ITBLUE-Probe-Certificate"] = quote(refresh_certificate())
        response = station.client.request(
            request.method, request.url.path, content=request.content, headers=merged
        )
        return httpx.Response(response.status_code, content=response.content, request=request)

    return httpx.Client(
        base_url="https://gateway.test" + path + "/", transport=httpx.MockTransport(forward)
    )


def pair(station, tmp_path):
    invitation = post(station.client, "/probe-enrollment", {"name": "Sonda v2"})
    enrollment = probe_v2.Enrollment({"state_dir": str(tmp_path)})
    with gateway_client(station, PAIR) as transport:
        fingerprint = enrollment.pair(invitation["id"], invitation["secret"], transport)
        assert not enrollment.collect(transport)
        url = f"{OPERATOR}/probe-enrollment/{invitation['id']}/approve"
        assert station.client.post(url, json={"fingerprint": "0" * 64}).status_code == 409
        response = station.client.post(url, json={"fingerprint": fingerprint})
        assert response.status_code == 200, response.text
        probe_id = response.json()["id"]
        assert enrollment.collect(transport)
    return invitation, enrollment, probe_id


def credentials(enrollment):
    return GATEWAY | {
        "X-Probe-Instance": enrollment.instance_path.read_text(encoding="ascii"),
        "X-ITBLUE-Probe-Certificate": quote(
            enrollment.certificate_path.read_text(encoding="ascii")
        ),
    }


def test_onboard_probe_and_measure_with_existing_camera_pipeline(station, tmp_path, monkeypatch):
    invitation, identity, probe_id = pair(station, tmp_path)
    client = station.client
    with station.sessions() as db:
        saved = db.get(ProbeInvitation, uuid.UUID(invitation["id"]))
        assert saved.secret_hash != invitation["secret"]
        assert db.get(Probe, uuid.UUID(probe_id)).auth_token_hash is None

    company = post(client, "/organizations", {"name": "Próba v2"})["id"]
    loc = post(client, "/locations", {"name": "Magazyn", "organization_id": company})["id"]
    next_loc = post(client, "/locations", {"name": "Recepcja", "organization_id": company})["id"]
    device = post(
        client,
        "/devices",
        {
            "name": "Brama",
            "location_id": loc,
            "ip_address": "192.0.2.1",
            "username": "fake-user",
            "password": "test-camera-password",
        },
    )["id"]
    control = f"{OPERATOR}/probes/{probe_id}"
    assert client.get(WORK + "/tasks").status_code == 401
    assert client.get(WORK + "/tasks", headers=GATEWAY).status_code == 401

    def make_client(self, cfg):
        return gateway_client(
            station,
            WORK,
            {
                "X-Probe-Instance": self.instance,
                "X-Probe-ONVIF": "1",
            },
            refresh_certificate=lambda: self.enrollment.certificate_path.read_text(
                encoding="ascii"
            ),
        )

    monkeypatch.setattr(probe_v2.CertificateProbe, "make_client", make_client)
    monkeypatch.setattr("agent.main.identity", lambda: ("test", ["aa:bb:cc:dd:ee:ff"]))
    monkeypatch.setattr(probe_v2, "identity", lambda: ("test", ["aa:bb:cc:dd:ee:ff"]))
    diagnostics = []

    def diagnose(task, **_):
        diagnostics.append(task["id"])
        return {"outcome": "online", "auth_ok": True, "frame_ok": True}

    monkeypatch.setattr("agent.main.diagnose", diagnose)
    probe = probe_v2.CertificateProbe({"state_dir": str(tmp_path)}, identity)
    watched = []  # 1.7.0 never told the picture watch its cameras on this kind of probe
    monkeypatch.setattr(
        probe.picture,
        "update",
        lambda tasks, frozen: watched.append([t["id"] for t in tasks if not frozen(t)]),
    )
    try:
        probe.register()
        probe.refresh()
        assert probe.assignment_state == "unassigned" and probe.tasks == []
        assert client.put(control + "/assignment", json={"location_id": loc}).status_code == 200
        probe.refresh()
        assignment = probe.assignment
        assert probe.assignment_state == "prepared" and probe.tasks == []
        assert client.post(f"{OPERATOR}/devices/{device}/test").status_code == 409
        assert client.post(control + "/activate").status_code == 200
        assert client.post(control + "/archive").status_code == 409
        probe.heartbeat_once()
        assert probe.tasks[0]["password"] == "test-camera-password"
        assert probe.image_wanted and watched[-1] == [device]
        assert probe.tasks[0]["image_mode"] == "patrol"
        probe.cycle()
        assert diagnostics == [device]
        original = probe.state.pending()[0]
        probe.flush()
        assert not probe.state.pending()
        body = {"batch_id": str(uuid.uuid4()), "instance_id": probe.instance, "results": [original]}
        assert probe.request("POST", "results", json=body)["decisions"][0]["status"] == "duplicate"
        with station.sessions() as db:
            assert db.scalar(select(Measurement)).assignment_id == uuid.UUID(assignment)
            assert db.scalar(select(ScheduledObservation)).device_id == uuid.UUID(device)
        probe.last_tasks = probe_v2.time.monotonic() - 901
        assert not probe.may_test(probe.tasks[0])
        probe.cycle()
        assert diagnostics == [device]

        command = post(client, f"/probes/{probe_id}/commands", {"command": "run_tests"})["id"]
        probe.heartbeat_once()
        assert probe.pending_tests() == [command]
        assert probe.state.command(command)[0] == "test_running"
        probe.client.close()
        probe.state.close()
        probe = probe_v2.CertificateProbe({"state_dir": str(tmp_path)}, identity)
        probe.register()
        probe.heartbeat_once()
        assert probe.state.command(command)[:2] == ("failed", "interrupted")
        probe.cycle()
        assert diagnostics == [device]

        assert (
            client.put(control + "/assignment", json={"location_id": next_loc}).status_code == 409
        )
        assert client.post(control + "/drain").status_code == 200
        probe.heartbeat_once()
        assert probe.assignment_state == "draining" and probe.tasks == []
        probe.heartbeat_once()
        response = client.put(control + "/assignment", json={"location_id": next_loc})
        assert response.status_code == 200, response.text
        probe.refresh()
        assert probe.assignment != assignment and probe.tasks == []
        with station.sessions() as db:
            period = db.get(ProbeAssignmentPeriod, uuid.UUID(assignment))
            assert str(period.location_id) == loc and period.activated_at and period.closed_at
        original["result_id"] = str(uuid.uuid4())
        decision = probe.request("POST", "results", json=body)["decisions"][0]
        assert decision["reason"] == "assignment_not_active"
        assert client.post(control + "/activate").status_code == 200
        assert client.post(control + "/revoke").status_code == 200
        assert client.get(WORK + "/tasks", headers=credentials(identity)).status_code == 403
        assert client.post(control + "/archive").status_code == 200
        assert all(row["id"] != probe_id for row in client.get(OPERATOR + "/probes").json())
        (archived,) = client.get(OPERATOR + "/probes?archived=true").json()
        assert archived["id"] == probe_id and archived["archived_at"]
        replacement_dir = tmp_path / "replacement"
        replacement_dir.mkdir()
        _, _, replacement_id = pair(station, replacement_dir)
        assert replacement_id != probe_id
        assert (
            client.put(
                f"{OPERATOR}/probes/{replacement_id}/assignment",
                json={"location_id": next_loc},
            ).status_code
            == 200
        )
        with station.sessions() as db:
            assert db.scalar(select(Measurement)).probe_id == uuid.UUID(probe_id)
            assert db.scalar(select(ScheduledObservation)).device_id == uuid.UUID(device)
    finally:
        probe.client.close()
        probe.state.close()


def test_pairing_guards_and_instance_conflict(station, tmp_path):
    client = station.client
    invitation, identity, probe_id = pair(station, tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    with gateway_client(station, PAIR) as transport:
        with pytest.raises(httpx.HTTPStatusError) as error:
            probe_v2.Enrollment({"state_dir": str(other)}).pair(
                invitation["id"],
                invitation["secret"],
                transport,
            )
        assert error.value.response.status_code == 409
    assert (
        client.post(PAIR + "/challenge", json={"invitation_id": invitation["id"]}).status_code
        == 401
    )
    good = credentials(identity)
    assert client.get(WORK + "/tasks", headers=good).status_code == 200
    with TestClient(station.app, client=("192.0.2.2", 50100)) as direct:
        assert direct.get(WORK + "/tasks", headers=good).status_code == 401
    wrong = good | {"X-Probe-Instance": str(uuid.uuid4())}
    assert client.get(WORK + "/tasks", headers=wrong).status_code == 409
    assert client.get(WORK + "/tasks", headers=good).status_code == 409
    probe = next(row for row in client.get(OPERATOR + "/probes").json() if row["id"] == probe_id)
    assert probe["status"] == "conflict"


def test_renewal_survives_lost_response_and_revokes_prior_certificate(
    station, tmp_path, monkeypatch
):
    _, identity, probe_id = pair(station, tmp_path)
    client = station.client
    old = credentials(identity)
    cert = x509.load_pem_x509_certificate(identity.certificate_path.read_bytes())
    newer_ca = (
        x509.CertificateBuilder()
        .subject_name(station.ca.certificate.subject)
        .issuer_name(station.ca.certificate.subject)
        .public_key(station.ca.key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(utc_now() - timedelta(days=1))
        .not_valid_after(utc_now() + timedelta(days=180))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .sign(station.ca.key, hashes.SHA256())
    )
    station.ca_path.write_bytes(newer_ca.public_bytes(probe_v2.PEM))
    now = cert.not_valid_after_utc - timedelta(days=20)
    monkeypatch.setattr("app.kernel.probe_v2_api.utc_now", lambda: now)
    renew = WORK + "/certificates/renew"
    first = client.post(renew, headers=old)
    assert first.status_code == 200, first.text
    pem = first.json()["certificate"]
    assert pem != identity.certificate_path.read_text(encoding="ascii")
    assert client.post(renew, headers=old).json()["certificate"] == pem
    new = old | {"X-ITBLUE-Probe-Certificate": quote(pem)}
    assert client.post(WORK + "/certificates/confirm", headers=old).status_code == 400
    assert client.post(WORK + "/certificates/confirm", headers=new).status_code == 200
    assert client.get(WORK + "/tasks", headers=old).status_code == 403
    assert client.get(WORK + "/tasks", headers=new).status_code == 200
    assert client.post(f"{OPERATOR}/probes/{probe_id}/revoke").status_code == 200
    assert client.get(WORK + "/tasks", headers=new).status_code == 403


def test_real_tls_delivers_peer_identity_to_central(station, tmp_path):
    _, identity, _ = pair(station, tmp_path)
    server_ca = Authority("Probe transport test")
    server_ca_path = tmp_path / "server-ca.pem"
    server_ca_path.write_text(server_ca.pem, encoding="ascii")

    def respond(method, path, peer, instance, body):
        cert = x509.load_der_x509_certificate(peer)
        headers = GATEWAY | {
            "X-Probe-Instance": instance,
            "X-ITBLUE-Probe-Certificate": quote(cert.public_bytes(probe_v2.PEM).decode()),
        }
        response = station.client.request(method, path, headers=headers, json=body)
        return response.status_code, response.json()

    errors = []
    with mtls_server(server_ca, station.ca.pem, tmp_path, respond, errors) as gateway:
        cfg = {
            "state_dir": str(tmp_path),
            "server_url": gateway,
            "ca_file": str(server_ca_path),
        }
        with probe_v2.client(cfg["server_url"], probe_v2.tls_context(cfg)) as no_identity:
            with pytest.raises(httpx.TransportError):
                no_identity.get(WORK + "/tasks")
        for _ in range(2):
            probe = probe_v2.CertificateProbe(cfg, identity)
            try:
                probe.register()
                probe.refresh()
                assert probe.assignment_state == "unassigned"
                assert probe.tasks == []
            finally:
                probe.client.close()
                probe.state.close()
        assert errors == []
