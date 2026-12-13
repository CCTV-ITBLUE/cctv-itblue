import pytest

import app.main as main
from app.releases import (
    RELEASES,
    VERSION,
    Release,
    deployment_times,
    public_releases,
    warsaw_time,
)


def version_key(version):
    return tuple(int(part) for part in version.split("."))


def test_registry_is_newest_first_unique_and_described():
    versions = [release.version for release in RELEASES]
    assert VERSION == versions[0]
    assert len(set(versions)) == len(versions)
    assert versions == sorted(versions, key=version_key, reverse=True)
    for release in RELEASES:
        assert release.changes and all(change.strip() for change in release.changes)


def test_registry_deployment_times_are_valid_utc():
    for release in RELEASES:
        if release.deployed_at is not None:
            assert warsaw_time(release.deployed_at)


def test_one_version_for_application_health_and_panel(operator, monkeypatch):
    assert operator.app.version == VERSION
    assert operator.client.get("/health/live").json()["version"] == VERSION
    assert operator.client.get("/api/v1/releases").json()["version"] == VERSION
    # Both the degraded and the ready answer must carry the same number.
    for ready, status in ((False, 503), (True, 200)):
        monkeypatch.setattr(main, "operational_health", lambda *args, r=ready: {"ready": r})
        response = operator.client.get("/health")
        assert response.status_code == status
        assert response.json()["version"] == VERSION


def test_history_requires_operator_session(env):
    response = env.client.get("/api/v1/releases")
    assert response.status_code == 401
    assert "releases" not in response.json()


def test_history_api_keeps_registry_order(operator):
    response = operator.client.get("/api/v1/releases")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    items = response.json()["releases"]
    assert [item["version"] for item in items] == [release.version for release in RELEASES]
    assert [item["current"] for item in items] == [True] + [False] * (len(items) - 1)
    assert [item["changes"] for item in items] == [list(release.changes) for release in RELEASES]


def test_probe_token_does_not_open_history(fleet):
    fleet.client.cookies.clear()
    assert fleet.client.get("/api/v1/releases", headers=fleet.headers).status_code == 401


def test_missing_deployment_time_is_not_invented():
    releases = (Release("2.0.0", ("Nowe",)), Release("1.0.0", ("Stare",)))
    items = public_releases(releases)["releases"]
    assert [item["deployed_at"] for item in items] == [None, None]
    assert items[0]["deployed_label"] == "oczekuje na potwierdzenie"
    assert items[1]["deployed_label"] == "brak danych"


def test_recorded_deployment_time_is_returned_in_utc_and_described_in_warsaw_time():
    stamp = "2026-01-31T23:30:00Z"
    item = public_releases((Release("2.0.0", ("Nowe",), stamp),))["releases"][0]
    assert item["deployed_at"] == stamp
    assert item["deployed_label"] == "1 lutego 2026, 00:30 czasu warszawskiego"


def test_warsaw_time_follows_daylight_saving():
    assert warsaw_time("2026-07-01T10:05:00+00:00") == "1 lipca 2026, 12:05 czasu warszawskiego"
    assert warsaw_time("2026-12-01T10:05:00+00:00") == "1 grudnia 2026, 11:05 czasu warszawskiego"


@pytest.mark.parametrize("value", ["2026-07-01T10:05:00", "2026-07-01T10:05:00+02:00", "wczoraj"])
def test_deployment_time_must_be_iso_utc(value):
    with pytest.raises(ValueError):
        warsaw_time(value)


def test_panel_has_accessible_version_button_without_hardcoded_number(env):
    page = env.client.get("/").text
    assert 'id="version"' in page and 'aria-label="Wersja centrali – historia zmian"' in page
    assert VERSION not in page
    assert VERSION not in env.client.get("/static/app.js").text


def test_panel_scripts_and_styles_are_revalidated(env):
    for path in ("/static/styles.css", "/static/app.js", "/modules/workspace/assets/index.js"):
        assert env.client.get(path).headers["Cache-Control"] == "no-cache"


def test_deployment_time_appears_without_a_restart(operator, monkeypatch, tmp_path):
    path = tmp_path / "deployments.json"
    monkeypatch.setattr("app.releases.DEPLOYMENTS", path)

    def label():
        return operator.client.get("/api/v1/releases").json()["releases"][0]["deployed_label"]

    assert label() == "oczekuje na potwierdzenie"
    path.write_text(f'{{"{VERSION}": "2026-12-13T12:00:00Z"}}', encoding="utf-8")
    assert label() == "13 grudnia 2026, 13:00 czasu warszawskiego"
    path.write_text(f'{{"0.1": "x", "{VERSION}": "2026-12-13T12:00:00Z"}}', encoding="utf-8-sig")
    assert label() == "13 grudnia 2026, 13:00 czasu warszawskiego"
    for broken in (
        "{",
        "[]",
        f'{{"{VERSION}": "wczoraj"}}',
        f'{{"{VERSION}": 5}}',
        f'{{"{VERSION}": "9999-12-31T23:59:00Z"}}',
    ):
        path.write_text(broken, encoding="utf-8")
        assert label() == "oczekuje na potwierdzenie"


def test_recorded_deployments_belong_to_known_releases():
    recorded = deployment_times()
    assert set(recorded) <= {release.version for release in RELEASES}
