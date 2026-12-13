"""Production refuses development settings; failed logins leave a trace and a warning."""

from datetime import timedelta

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import select

from app.kernel.config import AppEnvironment, Settings
from app.kernel.contracts import Context
from app.kernel.models import AuditEvent, KernelEvent
from app.kernel.runtime import consume
from app.main import create_app
from app.modules.notifications.service import dispatch
from tests.conftest import post

SAFE = {
    "app_env": "production",
    "database_url": "postgresql+psycopg://cctv_user:long-enough-password@127.0.0.1/cctv_itblue",
    "public_base_url": "https://cctv.example.test",
}


def settings(**changes):
    return Settings(_env_file=None, fernet_key=Fernet.generate_key().decode(), **SAFE | changes)


def test_safe_production_settings_are_accepted():
    assert not settings().trial


@pytest.mark.parametrize(
    "change",
    [
        {"cookie_secure": False},
        {"sql_echo": True},
        {"public_base_url": ""},
        {"database_url": SAFE["database_url"].replace("127.0.0.1", "192.0.2.5")},
        {"database_url": SAFE["database_url"].replace("long-enough-password", "short")},
        {"database_url": SAFE["database_url"].replace(":long-enough-password", "")},
    ],
)
def test_production_does_not_start_with_unsafe_settings(change):
    with pytest.raises(ValidationError, match="Produkcja wymaga") as failure:
        settings(**change)
    assert "long-enough-password" not in str(failure.value)


def test_production_answers_only_through_its_own_proxy():
    app = create_app(settings())

    def get(address, host):
        with TestClient(app, base_url=address) as client:
            return client.get("/", headers={"Host": host})

    answer = get("http://127.0.0.1:8000", "cctv.example.test")
    assert answer.status_code == 200
    assert answer.headers["Strict-Transport-Security"]
    assert "WERSJA TESTOWA" not in answer.text
    assert get("http://127.0.0.1:8000", "127.0.0.1:8000").status_code == 200  # probe gateway
    assert get("http://192.0.2.7:8000", "cctv.example.test").status_code == 421
    assert get("http://127.0.0.1:8000", "evil.example.test").status_code == 421


def test_development_copy_is_labelled(env):
    assert "WERSJA TESTOWA" not in env.client.get("/").text
    development = Settings(
        _env_file=None,
        app_env="development",
        database_url="postgresql+psycopg://u:p@127.0.0.1/cctv_itblue_dev",
        fernet_key=Fernet.generate_key().decode(),
    )
    with TestClient(create_app(development)) as client:
        page = client.get("/").text
        assert "WERSJA TESTOWA" in page and "<title>[TEST] " in page
        assert client.get("/manifest.webmanifest").json()["short_name"] == "TEST IT-BLUE"


def test_database_address_cannot_be_moved_by_a_parameter():
    with pytest.raises(ValidationError):
        settings(database_url=SAFE["database_url"] + "?host=192.0.2.5")


# ---------------------------------------------------------------- failed logins
def attempt(env, name="operator", password="wrong"):
    body = {"username": name, "password": password}
    return env.client.post("/api/v1/auth/login", json=body).status_code


def recorded(env, topic="system.logins.v1"):
    with env.sessions() as db:
        failures = db.scalars(select(AuditEvent).where(AuditEvent.action == "login_failed")).all()
        warnings = db.scalars(select(KernelEvent).where(KernelEvent.topic == topic)).all()
        return failures, [x.payload for x in warnings]


def test_failed_logins_are_recorded_without_what_was_typed(env):
    assert attempt(env) == attempt(env, "Tajne-haslo-w-zlym-polu") == 401
    failures, warnings = recorded(env)
    assert [x.actor for x in failures] == ["operator", "nieznane konto"]
    assert failures[0].details == {"address": "127.0.0.1"}
    assert "Tajne" not in str([(x.actor, x.details, x.target_id) for x in failures])
    assert warnings == []


def test_series_of_failures_warns_once_an_hour(env):
    codes = [attempt(env) for _ in range(8)]
    assert codes == [401] * 5 + [429] * 3
    _, warnings = recorded(env)
    assert len(warnings) == 1
    assert warnings[0] == {
        "attempts": 5, "minutes": 10, "accounts": ["operator"], "addresses": ["127.0.0.1"],
    }  # fmt: skip
    with env.sessions() as db:
        db.scalar(select(KernelEvent)).occurred_at -= timedelta(minutes=61)
        db.commit()
    attempt(env)
    assert len(recorded(env)[1]) == 2


def test_lock_does_not_reveal_accounts_or_reach_other_devices(env):
    answers = {}
    for name in ("operator", "nobody"):
        answers[name] = [attempt(env, name) for _ in range(6)]
    assert answers["operator"] == answers["nobody"] == [401] * 5 + [429]
    good = {"username": "operator", "password": "test-passphrase-long"}
    assert env.client.post("/api/v1/auth/login", json=good).status_code == 429
    other = TestClient(env.app, client=("192.0.2.9", 5000))
    assert other.post("/api/v1/auth/login", json=good).status_code == 200


def test_slow_guessing_is_noticed_too(env):
    for _ in range(20):
        env.app.state.login_attempts.clear()
        attempt(env, "nobody")
        with env.sessions() as db:
            for x in db.scalars(select(AuditEvent)):
                x.occurred_at -= timedelta(minutes=15)
            db.commit()
    (warning,) = recorded(env)[1]
    assert warning["minutes"] == 24 * 60 and warning["attempts"] == 20


def test_warning_reaches_the_phone_and_names_the_trial_copy(operator):
    operator.settings.public_base_url = "https://cctv.example.test"
    target = {"label": "x", "channel": "email", "address": "a@example.test"}
    post(operator.client, "/notifications/targets", target)
    for _ in range(5):
        attempt(operator)
    context = Context(
        operator.settings, operator.sessions, operator.app.state.modules, "notifications"
    )
    messages = []
    consume(context)
    operator.settings.app_env = AppEnvironment.DEVELOPMENT
    dispatch(context, sender=lambda cfg, t, m, id: messages.append(m))
    (message,) = messages
    assert message["title"] == "[TEST] IT-BLUE CCTV — NIEUDANE LOGOWANIA"
    assert "operator" in message["short"] and "127.0.0.1" in message["short"]
    assert message["path"] == "/#/events"
