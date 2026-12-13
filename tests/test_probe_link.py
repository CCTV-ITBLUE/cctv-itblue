import json
import uuid
from datetime import timedelta

import httpx
import pytest

from agent import main as agent_main
from app.kernel.models import utc_now
from tests.conftest import result
from tests.test_agent import make_probe


def test_agent_estimates_rtt_and_clock_offset_and_prefers_the_fastest_sample(tmp_path):
    probe = make_probe(tmp_path)
    sent = agent_main.utcnow()
    server = (sent + timedelta(seconds=2.05)).isoformat()  # 2 s ahead, plus half of 100 ms
    probe.note_link(server, sent, 0.1)
    probe.note_link((sent + timedelta(seconds=2.5)).isoformat(), sent, 1.0)  # slow, distorted
    report = probe.link_report()
    assert report["protocol"] == 3 and "results.sent_at" in report["capabilities"]
    assert report["rtt_ms"] == 100.0 and report["clock_offset_ms"] == pytest.approx(2000, abs=5)
    probe.note_link("not a time", sent, 0.1)  # ignored, never raises
    assert len(probe.samples) == 2
    probe.client.close()
    probe.state.close()


def test_agent_sends_link_report_and_batch_time(tmp_path):
    probe = make_probe(tmp_path)
    seen = {}

    def answer(request):
        body = json.loads(request.content)
        seen[request.url.path.rsplit("/", 1)[-1]] = body
        if request.url.path.endswith("results"):
            decisions = [
                {"result_id": r["result_id"], "status": "accepted"} for r in body["results"]
            ]
            return httpx.Response(200, json={"batch_id": body["batch_id"], "decisions": decisions})
        return httpx.Response(200, json={})

    probe.state.add({"result_id": str(uuid.uuid4()), "outcome": "unknown"})
    probe.client.close()
    probe.client = httpx.Client(base_url="https://test/", transport=httpx.MockTransport(answer))
    probe.flush()
    assert seen["results"]["sent_at"].endswith("+00:00")
    assert probe.heartbeat_body()["link"]["protocol"] == 3
    probe.client.close()
    probe.state.close()


def test_central_stores_link_and_delivery_and_old_probes_still_work(fleet):
    headers = fleet.headers
    health = {"clock_ok": True}
    base = {
        "instance_id": fleet.instance,
        "boot_id": "b1",
        "sent_at": (utc_now() - timedelta(milliseconds=250)).isoformat(),
        "software_version": "0.6.2",
        "health": health,
    }
    old = fleet.client.post("/api/v1/probes/heartbeat", headers=headers, json=base)
    assert old.status_code == 200
    new = fleet.client.post(
        "/api/v1/probes/heartbeat",
        headers=headers,
        json=base
        | {
            "link": {
                "protocol": 2,
                "capabilities": ["link.metrics"],
                "rtt_ms": 40.0,
                "clock_offset_ms": -12.5,
            }
        },
    )
    assert new.status_code == 200
    stored = {p["id"]: p for p in fleet.client.get("/api/v1/probes").json()}[fleet.probe]
    link = stored["system_health"]["link"]
    assert link["protocol"] == 2 and link["rtt_ms"] == 40.0 and link["skew_ms"] >= 200


def test_results_record_delivery_lag_and_heartbeat_keeps_it(fleet):
    late = utc_now() - timedelta(seconds=90)
    item = result(fleet, tested_at=late.isoformat())
    response = fleet.client.post(
        "/api/v1/probes/results",
        headers=fleet.headers,
        json={
            "batch_id": str(uuid.uuid4()),
            "instance_id": fleet.instance,
            "sent_at": (utc_now() - timedelta(milliseconds=300)).isoformat(),
            "results": [item],
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["decisions"][0]["status"] == "accepted"
    fleet.client.post(
        "/api/v1/probes/heartbeat",
        headers=fleet.headers,
        json={
            "instance_id": fleet.instance,
            "boot_id": "b1",
            "sent_at": utc_now().isoformat(),
            "software_version": "0.6.2",
            "health": {},
        },
    )
    stats = fleet.client.get(f"/api/v1/probes/{fleet.probe}/delivery").json()
    assert stats["results"] == 1 and stats["lag_s"]["p95"] >= 89 and stats["late_over_60s"] == 1
    assert stats["last_delivery"]["accepted"] == 1
    assert stats["last_delivery"]["lag_s"] >= 89 and stats["last_delivery"]["transit_ms"] >= 250
    assert fleet.client.get(f"/api/v1/probes/{uuid.uuid4()}/delivery").status_code == 404


@pytest.mark.parametrize(
    "link",
    [
        {"protocol": 0},
        {"capabilities": ["Bad Name"]},
        {"capabilities": ["x"] * 17},
        {"rtt_ms": -1},
        {"unknown": 1},
    ],
)
def test_central_rejects_malformed_link_reports(fleet, link):
    response = fleet.client.post(
        "/api/v1/probes/heartbeat",
        headers=fleet.headers,
        json={
            "instance_id": fleet.instance,
            "boot_id": "b1",
            "sent_at": utc_now().isoformat(),
            "software_version": "0.6.2",
            "health": {},
            "link": link,
        },
    )
    assert response.status_code == 422


def test_wrong_clock_for_days_never_blocks_the_heartbeat(fleet, tmp_path):
    probe = make_probe(tmp_path)
    sent = agent_main.utcnow()
    probe.note_link((sent + timedelta(days=3)).isoformat(), sent, 0.1)
    assert "clock_offset_ms" not in probe.link_report()
    probe.client.close()
    probe.state.close()
    # Agent 0.6.2 still sends such a value; the central drops it and keeps the heartbeat.
    body = {
        "instance_id": fleet.instance,
        "boot_id": "b1",
        "sent_at": utc_now().isoformat(),
        "software_version": "0.6.2",
        "health": {"clock_ok": False},
        "link": {"protocol": 2, "rtt_ms": 12.0, "clock_offset_ms": 259_200_000.0},
    }
    response = fleet.client.post("/api/v1/probes/heartbeat", json=body, headers=fleet.headers)
    assert response.status_code == 200
    stored = next(p for p in fleet.client.get("/api/v1/probes").json() if p["id"] == fleet.probe)
    assert stored["system_health"]["link"]["clock_offset_ms"] is None
