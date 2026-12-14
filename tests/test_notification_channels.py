import pytest
from sqlalchemy import select

from app.kernel.models import AuditEvent
from app.modules.notifications import api, channels
from app.modules.notifications.channels import effective
from app.modules.notifications.models import NotificationChannel, NotificationTarget
from tests.test_notifications import context, recipient

MAIL = {
    "host": "smtp.example.test",
    "port": 587,
    "user": "alarmy@example.test",
    "password": "mail-secret",
    "sender": "alarmy@example.test",
}


@pytest.fixture
def mail(fleet, monkeypatch):
    context(fleet)
    checked = []
    monkeypatch.setattr(api, "smtp_problem", lambda *args: checked.append(args))
    return checked


def save(fleet, **changes):
    body = {k: v for k, v in {**MAIL, **changes}.items() if v is not None}
    return fleet.client.put("/api/v1/notifications/channels/email", json=body)


def test_mail_is_checked_encrypted_and_used(fleet, mail):
    assert save(fleet).status_code == 200
    assert mail == [("smtp.example.test", 587, "alarmy@example.test", "mail-secret")]
    config = fleet.client.get("/api/v1/notifications/config")
    assert config.json()["channels"]["email"] and config.json()["email"]["password_set"]
    assert "mail-secret" not in config.text
    ctx = context(fleet)
    with fleet.sessions() as db:
        assert "mail-secret" not in db.get(NotificationChannel, "email").config_encrypted
        assert "mail-secret" not in str([x.details for x in db.scalars(select(AuditEvent))])
        cfg = effective(ctx, db)
    assert cfg.smtp_password.get_secret_value() == "mail-secret" and cfg.ready("email")
    assert "mail-secret" not in repr(cfg)


def test_saved_password_never_goes_to_another_server(fleet, mail):
    save(fleet)
    assert save(fleet, password=None, sender="serwis@example.test").status_code == 200
    assert mail[-1][3] == "mail-secret"
    count = len(mail)
    assert save(fleet, password=None, host="evil.example.test").status_code == 422
    assert save(fleet, password=None, user="other@example.test").status_code == 422
    assert len(mail) == count


def test_wrong_settings_are_not_saved(fleet, mail, monkeypatch):
    monkeypatch.setattr(api, "smtp_problem", lambda *args: "Serwer odrzucił hasło.")
    assert "odrzucił" in save(fleet).json()["detail"]
    for wrong in ({"port": 25}, {"host": "a b"}, {"host": "x/y"}, {"sender": "a\nBcc: b@c.pl"}):
        assert save(fleet, **wrong).status_code == 422
    with fleet.sessions() as db:
        assert db.get(NotificationChannel, "email") is None


def test_removed_mail_switches_its_recipients_off(fleet, mail):
    save(fleet)
    recipient(fleet)
    assert fleet.client.delete("/api/v1/notifications/channels/email").status_code == 200
    assert fleet.client.delete("/api/v1/notifications/channels/email").status_code == 409
    assert not fleet.client.get("/api/v1/notifications/targets").json()[0]["enabled"]
    assert not fleet.client.get("/api/v1/notifications/config").json()["channels"]["email"]


def test_unreadable_settings_do_not_stop_other_channels(fleet, mail):
    with fleet.sessions() as db:
        db.add(NotificationChannel(channel="email", config_encrypted="other key"))
        db.commit()
    assert fleet.client.get("/api/v1/notifications/config").json()["channels"]["email"] is False


def test_mail_without_encryption_never_gets_the_password(monkeypatch):
    class Plain:
        def __init__(self, *args, **kwargs):
            self.closed = False

        def ehlo(self):
            pass

        def starttls(self, context):
            raise channels.smtplib.SMTPNotSupportedError("no tls")

        def close(self):
            self.closed = True

        def login(self, *args):
            raise AssertionError("password sent without encryption")

    monkeypatch.setattr(channels.smtplib, "SMTP", Plain)
    assert "połączyć" in channels.smtp_problem("mail.example.test", 587, "u", "p")


def test_polish_letters_in_password_are_explained(monkeypatch):
    class Server:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def login(self, user, password):
            password.encode("ascii")

    monkeypatch.setattr(channels, "smtp_connection", lambda host, port: Server())
    assert "polskie litery" in channels.smtp_problem("mail.example.test", 587, "u", "hasło")


def test_address_from_the_server_file_survives_disconnecting(fleet, mail):
    save(fleet)
    with fleet.sessions() as db:
        db.add(
            NotificationTarget(
                label="Z pliku", channel="email", fingerprint="f", config_encrypted="x"
            )
        )
        db.commit()
    fleet.client.delete("/api/v1/notifications/channels/email")
    with fleet.sessions() as db:
        assert db.scalar(select(NotificationTarget)).enabled
