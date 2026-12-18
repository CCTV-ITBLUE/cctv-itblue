"""Updating the probe program from the panel, end to end over the v2 probe protocol."""

import base64
import uuid

from sqlalchemy import select

from agent import probe_v2, update
from app.kernel.models import ProbeCommand
from scripts import agent_package
from tests.conftest import post
from tests.test_agent_update import release
from tests.test_probe_v2 import OPERATOR, WORK, gateway_client, pair, station  # noqa: F401


def test_operator_updates_the_probe_and_sees_the_result(station, tmp_path, monkeypatch):  # noqa: F811
    key, public = tmp_path / "signing.key", tmp_path / "signing.pub"
    agent_package.keygen(key, public)
    packages = tmp_path / "packages"
    monkeypatch.setattr(station.settings, "agent_packages_dir", str(packages))
    _, identity, probe_id = pair(station, tmp_path)
    client = station.client
    company = post(client, "/organizations", {"name": "Aktualizacja"})["id"]
    loc = post(client, "/locations", {"name": "Biuro", "organization_id": company})["id"]
    control = f"{OPERATOR}/probes/{probe_id}"

    def make_client(self, cfg):
        return gateway_client(
            station,
            WORK,
            {"X-Probe-Instance": self.instance},
            refresh_certificate=lambda: self.enrollment.certificate_path.read_text(
                encoding="ascii"
            ),
        )

    monkeypatch.setattr(probe_v2.CertificateProbe, "make_client", make_client)
    monkeypatch.setattr("agent.main.identity", lambda: ("test", ["aa:bb:cc:dd:ee:ff"]))
    monkeypatch.setattr(probe_v2, "identity", lambda: ("test", ["aa:bb:cc:dd:ee:ff"]))
    installer = tmp_path / "probe_update.py"
    installer.write_text("", encoding="utf-8")
    monkeypatch.setattr(update, "INSTALLER", installer)
    monkeypatch.setattr(update, "PUBLIC_KEY", public)
    monkeypatch.setattr(update, "SPOOL", tmp_path / "spool")
    monkeypatch.setattr(update, "RESULTS", tmp_path / "results")
    probe = probe_v2.CertificateProbe({"state_dir": str(tmp_path / "state")}, identity)
    try:
        probe.register()
        assert client.put(control + "/assignment", json={"location_id": loc}).status_code == 200
        assert client.post(control + "/activate").status_code == 200
        probe.heartbeat_once()
        assert client.get(control + "/update").json()["reason"] == "no_package"
        assert client.post(control + "/update").status_code == 409

        agent_package.build(key, release(tmp_path / "source", "9.0.0"), packages)
        offer = client.get(control + "/update").json()
        assert offer["current"] == probe_v2.__version__ and offer["available"] == "9.0.0"
        assert offer["reason"] is None
        assert client.post(control + "/update").status_code == 201
        assert client.get(control + "/update").json()["reason"] == "running"
        assert client.post(control + "/update").status_code == 409

        probe.heartbeat_once()  # gets the command, downloads and hands over the package
        spool = tmp_path / "spool"
        assert (spool / "package.tar").read_bytes() == (packages / "agent-9.0.0.tar").read_bytes()
        command_id = __import__("json").loads((spool / "request.json").read_text())["command_id"]
        assert probe.state.command(command_id)[0] == "update_waiting"
        probe.heartbeat_once()  # the root service has not answered yet
        assert probe.state.command(command_id)[0] == "update_waiting"

        update.write_result(
            tmp_path / "results", command_id, "completed", "update_installed", "9.0.0"
        )
        probe.heartbeat_once()
        probe.heartbeat_once()
        last = client.get(control + "/update").json()["last"]
        assert last["status"] == "completed" and last["result_detail"] == "update_installed"
        history = client.get(control + "/commands").json()
        assert history[0]["command"] == "ota_update"
    finally:
        probe.client.close()
        probe.state.close()


def test_probe_refuses_a_command_with_a_forged_signature(station, tmp_path, monkeypatch):  # noqa: F811
    key, public = tmp_path / "signing.key", tmp_path / "signing.pub"
    agent_package.keygen(key, public)
    packages = tmp_path / "packages"
    agent_package.build(key, release(tmp_path / "source", "9.0.0"), packages)
    monkeypatch.setattr(station.settings, "agent_packages_dir", str(packages))
    _, identity, probe_id = pair(station, tmp_path)
    client = station.client
    company = post(client, "/organizations", {"name": "Podpis"})["id"]
    loc = post(client, "/locations", {"name": "Hala", "organization_id": company})["id"]
    control = f"{OPERATOR}/probes/{probe_id}"

    def make_client(self, cfg):
        return gateway_client(
            station,
            WORK,
            {"X-Probe-Instance": self.instance},
            refresh_certificate=lambda: self.enrollment.certificate_path.read_text(
                encoding="ascii"
            ),
        )

    monkeypatch.setattr(probe_v2.CertificateProbe, "make_client", make_client)
    monkeypatch.setattr("agent.main.identity", lambda: ("test", ["aa:bb:cc:dd:ee:ff"]))
    monkeypatch.setattr(probe_v2, "identity", lambda: ("test", ["aa:bb:cc:dd:ee:ff"]))
    installer = tmp_path / "probe_update.py"
    installer.write_text("", encoding="utf-8")
    monkeypatch.setattr(update, "INSTALLER", installer)
    monkeypatch.setattr(update, "PUBLIC_KEY", public)
    monkeypatch.setattr(update, "SPOOL", tmp_path / "spool")
    monkeypatch.setattr(update, "RESULTS", tmp_path / "results")
    probe = probe_v2.CertificateProbe({"state_dir": str(tmp_path / "state")}, identity)
    try:
        probe.register()
        assert client.put(control + "/assignment", json={"location_id": loc}).status_code == 200
        assert client.post(control + "/activate").status_code == 200
        probe.heartbeat_once()
        assert client.post(control + "/update").status_code == 201
        with station.sessions() as db:
            command = db.scalar(
                select(ProbeCommand).where(ProbeCommand.probe_id == uuid.UUID(probe_id))
            )
            command.payload = command.payload | {"signature": base64.b64encode(b"\0" * 64).decode()}
            db.commit()
        probe.heartbeat_once()
        probe.heartbeat_once()
        assert not (tmp_path / "spool" / "request.json").exists()
        last = client.get(control + "/update").json()["last"]
        assert last["status"] == "failed" and last["result_detail"] == "update_signature"
    finally:
        probe.client.close()
        probe.state.close()
