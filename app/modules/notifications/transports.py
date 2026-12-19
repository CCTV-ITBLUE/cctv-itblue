"""Channel adapters. Errors contain only fixed codes, never addresses or credentials."""

import json
import re
import smtplib
from email.message import EmailMessage
from urllib.parse import urlsplit

import httpx

from app.modules.notifications.channels import smtp_connection


class DeliveryError(Exception):
    def __init__(self, code, permanent=False, retry_after=None):
        self.code, self.permanent, self.retry_after = code, permanent, retry_after
        super().__init__(code)


def validate_push_endpoint(endpoint, cfg):
    parsed = urlsplit(endpoint)
    hosts = [s.strip().lower() for s in cfg.notify_push_hosts.split(",") if s.strip()]
    host = (parsed.hostname or "").lower()
    if (
        parsed.scheme != "https"
        or parsed.username
        or parsed.password
        or parsed.fragment
        or parsed.port not in (None, 443)
        or not any(host.endswith(x) if x.startswith(".") else host == x for x in hosts)
    ):
        raise ValueError("Nieobsługiwany adres usługi push")


def email(cfg, target, message, delivery_id):
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = cfg.smtp_from, target["address"], message["title"]
    msg["Message-ID"] = f"<{delivery_id}@cctv-itblue.local>"
    msg.set_content(message["body"])
    try:
        with smtp_connection(cfg.smtp_host, cfg.smtp_port) as smtp:
            if cfg.smtp_user and cfg.smtp_password:
                smtp.login(cfg.smtp_user, cfg.smtp_password.get_secret_value())
            smtp.send_message(msg)
    except smtplib.SMTPRecipientsRefused as exc:
        raise DeliveryError("recipient_rejected", permanent=True) from exc
    except (smtplib.SMTPException, OSError) as exc:
        raise DeliveryError("smtp_failed") from exc


def alarm_buttons(incident_id, waiting, muted=False, device_id=None):
    row = [{"text": "Przyjmuję", "callback_data": f"ack:{incident_id}"}] if waiting else []
    row.append(
        {"text": "Wznów powiadomienia", "callback_data": f"unmute:{incident_id}"}
        if muted
        else {"text": "Wycisz na godzinę", "callback_data": f"mute:{incident_id}"}
    )
    rows = [row]
    if device_id:  # The person may test the camera from here, as in the panel.
        rows.append([{"text": "Testuj teraz", "callback_data": f"test:{device_id}"}])
    return {"inline_keyboard": rows}


def telegram(cfg, target, message, delivery_id):
    token = cfg.telegram_bot_token.get_secret_value()
    if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token):
        raise DeliveryError("telegram_configuration", permanent=True)
    body = message["body"]
    if target.get("hide_customer"):
        body = "\n".join(x for x in body.splitlines() if not x.startswith("Klient: "))
    payload = {
        "chat_id": target["chat_id"],
        "text": message["title"] + "\n" + body,
        "link_preview_options": {"is_disabled": True},
    }
    # In a group (negative number) anybody could press, so buttons go to private chats only.
    if message.get("incident") and not str(target["chat_id"]).startswith("-"):
        payload["reply_markup"] = alarm_buttons(
            message["incident"]["id"],
            message["incident"]["waiting"],
            device_id=message["incident"].get("device_id"),
        )
    try:
        with httpx.Client(timeout=10, trust_env=False, follow_redirects=False) as client:
            response = client.post(f"https://api.telegram.org/bot{token}/sendMessage", json=payload)
        if response.status_code == 429:
            wait = response.json().get("parameters", {}).get("retry_after", 60)
            raise DeliveryError("telegram_rate_limit", retry_after=min(3600, max(1, int(wait))))
        if response.status_code == 403:
            raise DeliveryError("telegram_blocked", permanent=True)
        if response.status_code in {400, 401, 404}:
            raise DeliveryError("telegram_rejected", permanent=True)
        if response.status_code != 200 or not response.json().get("ok"):
            raise DeliveryError("telegram_failed")
    except (httpx.HTTPError, ValueError) as exc:
        raise DeliveryError("telegram_transport") from exc


def webpush(cfg, target, message, delivery_id):
    from pywebpush import WebPushException
    from pywebpush import webpush as push
    from requests import Session

    class NoRedirects(Session):
        def request(self, *args, **kwargs):
            kwargs["allow_redirects"] = False
            return super().request(*args, **kwargs)

    try:
        validate_push_endpoint(target["endpoint"], cfg)
        with NoRedirects() as session:
            session.trust_env = False
            response = push(
                subscription_info=target,
                data=json.dumps(
                    {
                        "title": message["title"],
                        "body": message["short"],
                        "path": message["path"],
                        "tag": str(delivery_id),
                    }
                ),
                vapid_private_key=cfg.vapid_private_key.get_secret_value(),
                vapid_claims={"sub": cfg.vapid_subject},
                # A sleeping phone holds back anything less urgent.
                headers={"Urgency": "high"},
                ttl=86400,
                timeout=10,
                requests_session=session,
            )
            if response.status_code not in {200, 201, 202}:
                raise DeliveryError("push_rejected")
    except WebPushException as exc:
        status = exc.response.status_code if exc.response is not None else None
        raise DeliveryError(
            "push_expired" if status in {404, 410} else "push_failed",
            permanent=status in {400, 401, 403, 404, 410},
        ) from exc
    except (ValueError, OSError) as exc:
        raise DeliveryError("push_configuration") from exc


CHANNELS = {"email": email, "telegram": telegram, "webpush": webpush}
