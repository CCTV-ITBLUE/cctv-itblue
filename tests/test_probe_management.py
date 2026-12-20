import re

from tests.conftest import post

URL = "/api/v1/probes"


def workspace_script(client):
    """The served workspace module with all parts it imports (etap D)."""
    entry = client.get("/modules/workspace/assets/index.js").text
    parts = re.findall(r"from '\./([a-z]+\.js)'", entry)
    return entry + "".join(client.get(f"/modules/workspace/assets/{p}").text for p in parts)


def test_archived_probe_releases_its_name(operator):
    first = post(operator.client, "/probes", {"name": "Sonda"})["id"]
    assert operator.client.post(f"{URL}/{first}/archive").status_code == 200
    second = post(operator.client, "/probes", {"name": "Sonda"})["id"]
    assert second != first


def test_hardware_change_is_reported_as_conflict(fleet):
    changed = {**fleet.registration, "hardware_fingerprint": "e" * 64}
    response = fleet.client.post(URL + "/register", json=changed, headers=fleet.headers)
    assert response.status_code == 409
    assert response.json()["detail"] == "Konflikt. Operator musi wymienić token sondy."


def test_panel_and_api_have_no_built_in_probe(operator):
    assert operator.client.get("/api/v1/local-probe").status_code in (404, 405)
    script = workspace_script(operator.client)
    for text in ("localProbe", "isLocalProbe", "local_probe", "local-start", "ondy lokalnej"):
        assert text not in script
