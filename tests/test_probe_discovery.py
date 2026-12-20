import re
import threading
from datetime import timedelta

import httpx
import pytest

from agent import probe_v2
from app.kernel import probe_discovery
from app.kernel.models import Probe, ProbeInvitation, utc_now
from tests.test_probe_v2 import (
    GATEWAY,
    OPERATOR,
    PAIR,
    WORK,
    credentials,
    gateway_client,
    station,  # noqa: F401  (fixture)
)

MAC = "d8:3a:dd:00:00:01"
ADD = OPERATOR + "/probe-enrollment/found"


@pytest.fixture(autouse=True)
def device(monkeypatch):
    monkeypatch.setattr(probe_v2, "device_macs", lambda: [MAC])
    monkeypatch.setattr(probe_v2.socket, "gethostname", lambda: "raspberry pi")


def discovered(station):  # noqa: F811
    return station.client.get(OPERATOR + "/probe-enrollment").json()["discovered"]


def enrollment(path):
    path.mkdir(exist_ok=True)
    return probe_v2.Enrollment({"state_dir": str(path)})


def test_probe_found_by_mac_is_added_without_secret(station, tmp_path):  # noqa: F811
    item = enrollment(tmp_path / "pi")
    with gateway_client(station, PAIR, {"X-ITBLUE-Probe-Address": "192.0.2.7"}) as transport:
        assert item.announce(transport) == "waiting"
        (found,) = discovered(station)
        assert found["mac_addresses"] == [MAC] and found["ip_address"] == "192.0.2.7"
        assert found["hostname"] == "raspberry-pi" and found["duplicate_mac"] is False
        assert "public_key" not in found and "instance_id" not in found
        # Being visible grants nothing.
        with station.sessions() as db:
            assert db.query(Probe).count() == db.query(ProbeInvitation).count() == 0
        body = {"fingerprint": found["fingerprint"], "name": "Magazyn"}
        added = station.client.post(ADD, json=body)
        assert added.status_code == 201, added.text
        assert discovered(station) == []
        assert item.wait_until_added(transport, threading.Event(), interval=0)
    assert station.client.get(WORK + "/tasks", headers=credentials(item)).status_code == 200
    (probe,) = station.client.get(OPERATOR + "/probes").json()
    assert probe["name"] == "Magazyn" and probe["activated_at"] is None


def test_only_operator_with_csrf_adds_and_only_gateway_announces(station, tmp_path):  # noqa: F811
    item = enrollment(tmp_path / "pi")
    with gateway_client(station, PAIR) as transport:
        item.announce(transport)
    (found,) = discovered(station)
    body = {"fingerprint": found["fingerprint"], "name": "X"}
    csrf = station.client.headers.pop("X-CSRF-Token")
    assert station.client.post(ADD, json=body).status_code == 403
    station.client.headers["X-CSRF-Token"] = csrf
    _, instance, csr = item.request_identity()
    report = {
        "instance_id": instance,
        "csr": csr,
        "hostname": "pi",
        "mac_addresses": [MAC],
        "software_version": "1",
    }
    url = PAIR + "/announce"
    assert station.client.post(url, json=report).status_code == 401
    for change in ({"hostname": "<b>"}, {"mac_addresses": ["zz"]}, {"csr": "x"}):
        bad = station.client.post(url, json=report | change, headers=GATEWAY)
        assert bad.status_code == 422
    assert station.client.post(ADD, json=body | {"fingerprint": "0" * 64}).status_code == 404


def test_another_device_cannot_take_over_the_added_key(station, tmp_path):  # noqa: F811
    real, fake = enrollment(tmp_path / "real"), enrollment(tmp_path / "fake")
    with gateway_client(station, PAIR) as transport:
        real.announce(transport)
        fake.announce(transport)
        assert [x["duplicate_mac"] for x in discovered(station)] == [True, True]
        fingerprint = real.fingerprint(real.key())
        body = {"fingerprint": fingerprint, "name": "Prawdziwa"}
        assert station.client.post(ADD, json=body).status_code == 201
        assert real.announce(transport) == "approved"
        assert fake.announce(transport) == "waiting"
        # Knowing the identifier is not enough: the approved key must sign the challenge.
        fake.invitation_path.write_bytes(real.invitation_path.read_bytes())
        with pytest.raises(httpx.HTTPStatusError) as refused:
            fake.collect(transport)
        assert refused.value.response.status_code == 403
        assert not fake.certificate_path.exists()


def test_late_probe_still_collects_its_certificate(station, tmp_path):  # noqa: F811
    item = enrollment(tmp_path / "pi")
    with gateway_client(station, PAIR) as transport:
        item.announce(transport)
        body = {"fingerprint": item.fingerprint(item.key()), "name": "Późna"}
        assert station.client.post(ADD, json=body).status_code == 201
        with station.sessions() as db:
            db.query(ProbeInvitation).one().expires_at = utc_now() - timedelta(days=1)
            db.commit()
        assert item.wait_until_added(transport, threading.Event(), interval=0)


def test_removed_probe_gets_new_identity_and_can_be_added_again(
    station,  # noqa: F811
    tmp_path,
    monkeypatch,
):
    directory = tmp_path / "pi"
    item = enrollment(directory)
    terminated, stop = threading.Event(), threading.Event()
    keys = []

    class Worker:
        """Stands for the measuring loop; the second removal check ends the test."""

        def __init__(self, cfg, owner):
            self.invalid_token = not keys
            keys.append(owner.fingerprint(owner.key()))

        def run(self):
            if self.invalid_token:
                id = station.client.get(OPERATOR + "/probes").json()[0]["id"]
                path = f"{OPERATOR}/probes/{id}/archive"
                assert station.client.post(path).status_code == 200
                self.stop.set()
                return 2
            return 0

    def add():
        body = {"fingerprint": item.fingerprint(item.key()), "name": "Sonda"}
        assert station.client.post(ADD, json=body).status_code == 201

    original = probe_v2.Enrollment.announce

    def announce(self, transport):
        state = original(self, transport)
        if state == "waiting":
            add()
        return state

    monkeypatch.setattr(probe_v2.Enrollment, "announce", announce)
    monkeypatch.setattr(probe_v2, "CertificateProbe", Worker)
    wait = item.wait_until_added
    item.wait_until_added = lambda transport, event: wait(transport, event, interval=0)
    with gateway_client(station, PAIR) as transport:
        assert probe_v2.run_probe({}, item, transport, stop, terminated) == 0
    assert len(set(keys)) == 2
    assert len(station.client.get(OPERATOR + "/probes").json()) == 1


def test_list_is_bounded_and_forgets_silent_devices(monkeypatch):
    found = probe_discovery.Discovery()
    entry = {"hostname": "pi", "mac_addresses": [MAC], "ip_address": "192.0.2.200"}
    share = probe_discovery.LIMIT_PER_ADDRESS
    for number in range(share):
        assert found.report(f"flood{number}", entry)
    assert not found.report("flood", entry) and found.overflowed()
    for number in range(probe_discovery.LIMIT - share):
        assert found.report(str(number), entry | {"ip_address": f"192.0.2.{number}"})
    assert not found.report("extra", entry | {"ip_address": "192.0.2.201"})
    assert found.report("flood0", entry)
    assert found.take("0") and found.take("0") is None
    later = utc_now() + probe_discovery.VISIBLE_FOR + timedelta(seconds=1)
    monkeypatch.setattr(probe_discovery, "utc_now", lambda: later)
    assert found.visible() == [] and found.report("extra", entry)


def test_panel_offers_search_and_add(operator):
    script = workspace_script(operator.client)
    for text in ("Sondy znalezione w sieci", "probe-search", "add-found-probe", "duplicate_mac"):
        assert text in script


def test_copied_mac_of_added_probe_is_reported(station, tmp_path):  # noqa: F811
    real, fake = enrollment(tmp_path / "real"), enrollment(tmp_path / "fake")
    with gateway_client(station, PAIR) as transport:
        real.announce(transport)
        body = {"fingerprint": real.fingerprint(real.key()), "name": "Prawdziwa"}
        assert station.client.post(ADD, json=body).status_code == 201
        with station.sessions() as db:
            db.query(Probe).one().mac_addresses = [MAC]
            db.commit()
        fake.announce(transport)
    (found,) = discovered(station)
    assert found["known_as"] == "Prawdziwa"


def test_wrong_clock_delays_but_does_not_stop_probe(
    station,  # noqa: F811
    tmp_path,
    monkeypatch,
):
    item = enrollment(tmp_path / "pi")
    answers = iter([utc_now() - timedelta(days=1), utc_now()])
    monkeypatch.setattr(probe_v2, "utcnow", lambda: next(answers))
    with gateway_client(station, PAIR) as transport:
        item.announce(transport)
        body = {"fingerprint": item.fingerprint(item.key()), "name": "Zegar"}
        assert station.client.post(ADD, json=body).status_code == 201
        assert item.wait_until_added(transport, threading.Event(), interval=0)


def test_unknown_probe_keeps_key_and_results(tmp_path, monkeypatch):
    item = enrollment(tmp_path / "pi")
    item.request_identity()
    queue = item.directory / "state.sqlite3"
    for path in (item.certificate_path, queue):
        path.write_bytes(b"x")
    monkeypatch.setattr(item, "expired", lambda: False)
    states = iter(["approved", "waiting"])
    monkeypatch.setattr(item, "announce", lambda _: next(states))
    probe_v2.wait_until_removed(item, None, threading.Event(), interval=0)
    assert not item.certificate_path.exists()
    assert item.private_path.exists() and queue.exists()


def workspace_script(client):
    """The served workspace module with all parts it imports (etap D)."""
    entry = client.get("/modules/workspace/assets/index.js").text
    parts = re.findall(r"from '\./([a-z]+\.js)'", entry)
    return entry + "".join(client.get(f"/modules/workspace/assets/{p}").text for p in parts)
