"""Channel settings entered in the panel. They are stored encrypted and win over the server file,
so the owner never needs a command line; secrets go in and never come back out."""

import smtplib
import ssl
from datetime import datetime

from cryptography.fernet import InvalidToken
from pydantic import SecretStr
from sqlalchemy import select

from app.kernel.models import utc_now
from app.modules.notifications.crypto import decrypt, encrypt
from app.modules.notifications.models import NotificationChannel, NotificationTarget

SECRETS = {"telegram_bot_token", "smtp_password"}


def stored(settings, db, channel):
    row = db.get(NotificationChannel, channel)
    try:
        return decrypt(settings, row.config_encrypted) if row else {}
    except InvalidToken:
        return {}  # Another encryption key: the channel simply needs to be set again.


def effective(context, db):
    """Settings of the server file with the panel's channels on top."""
    cfg = context.config()
    for channel in ("telegram", "email"):
        values = stored(context.settings, db, channel)
        if values:
            cfg = cfg.model_copy(
                update={
                    key: SecretStr(value) if key in SECRETS and value else value
                    for key, value in values.items()
                    if key in type(cfg).model_fields
                }
            )
    return cfg


def save(settings, db, channel, values):
    row = db.get(NotificationChannel, channel)
    if not row:
        row = NotificationChannel(channel=channel)
        db.add(row)
    row.config_encrypted, row.updated_at = encrypt(settings, values), utc_now()


def invited_until(settings, target):
    """Until when a Telegram invitation waits for its person; None for an ordinary recipient."""
    if target.enabled or target.channel != "telegram":
        return None
    until = decrypt(settings, target.config_encrypted).get("invited_until")
    return datetime.fromisoformat(until) if until else None


def disconnect(settings, db, channel):
    """Nobody can be reached through the old settings: switch its people off, cancel its links.

    The address from the server file (no owner) stays, it belongs to that file."""
    for target in db.scalars(
        select(NotificationTarget).where(
            NotificationTarget.channel == channel, NotificationTarget.owner_id.is_not(None)
        )
    ):
        if invited_until(settings, target):
            db.delete(target)
        target.enabled = False


def bot_id(cfg):
    token = cfg.telegram_bot_token
    return token.get_secret_value().split(":")[0] if token else None


def smtp_connection(host, port, timeout=10):
    """Port 465 speaks TLS from the start, every other one must upgrade before anything else."""
    tls = ssl.create_default_context()
    if port == 465:
        return smtplib.SMTP_SSL(host, port, timeout=timeout, context=tls)
    smtp = smtplib.SMTP(host, port, timeout=timeout)
    try:
        smtp.ehlo()
        smtp.starttls(context=tls)
        smtp.ehlo()
    except BaseException:
        smtp.close()
        raise
    return smtp


def smtp_problem(host, port, user, password):
    """Log in without sending anything. None when it works, otherwise what to correct."""
    try:
        with smtp_connection(host, port) as smtp:
            if user:
                smtp.login(user, password)
    except smtplib.SMTPAuthenticationError:
        return "Serwer poczty odrzucił login lub hasło."
    except ssl.SSLError:
        return "Serwer poczty nie ma prawidłowego certyfikatu dla tego adresu."
    except UnicodeEncodeError:
        return "Login lub hasło ma znaki, których poczta nie przyjmie (np. polskie litery)."
    except (smtplib.SMTPException, OSError, UnicodeError):
        return "Nie udało się połączyć z serwerem poczty. Sprawdź adres i port."
    return None
