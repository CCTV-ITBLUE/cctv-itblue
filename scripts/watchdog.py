"""Independent central watchdog. Install on another host/network, not on the central server."""

import argparse
import configparser
import json
import logging
import os
import smtplib
import ssl
import time
from datetime import UTC, datetime
from email.message import EmailMessage
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, build_opener


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def check(url):
    try:
        with build_opener(NoRedirects()).open(url.rstrip("/") + "/health", timeout=10) as response:
            return response.status == 200 and json.loads(response.read(4096)).get("status") == "ok"
    except (HTTPError, URLError, OSError, ValueError):
        return False


def evaluate(state, healthy, send, now):
    """Persist only after acceptance. A failed send remains due on the next check."""
    state.setdefault("failures", 0)
    state.setdefault("alerted", False)
    if healthy:
        state["failures"] = 0
        if state["alerted"]:
            send("Centrala IT-BLUE: działanie przywrócone")
            state["alerted"] = False
            state["last_alert"] = now
    else:
        state["failures"] += 1
        due = not state["alerted"] or now - state.get("last_alert", 0) >= 3600
        if state["failures"] >= 2 and due:
            send("AWARIA: centrala IT-BLUE lub jej alarmowanie nie odpowiada")
            state["alerted"], state["last_alert"] = True, now
    return state


def load_config(path):
    path = Path(path)
    if path.stat().st_mode & 0o077:
        raise ValueError("Configuration must have mode 600")
    parser = configparser.ConfigParser(interpolation=None)
    parser.read(path)
    cfg = parser["watchdog"]
    url = urlsplit(cfg["central_url"])
    if (
        url.scheme != "https"
        or not url.hostname
        or url.username
        or url.path not in ("", "/")
        or url.query
        or url.fragment
    ):
        raise ValueError("HTTPS origin required")
    if not Path(cfg.get("state_file", "/var/lib/cctv-watchdog/state.json")).is_absolute():
        raise ValueError("Absolute state path required")
    return cfg


def notify(cfg, title):
    message = EmailMessage()
    message["Subject"], message["From"], message["To"] = title, cfg["smtp_from"], cfg["alert_email"]
    message.set_content(
        title + "\n" + datetime.now(UTC).isoformat() + "\n" + cfg["central_url"] + "/#/operations"
    )
    with smtplib.SMTP(cfg["smtp_host"], cfg.getint("smtp_port", 587), timeout=10) as smtp:
        smtp.ehlo()
        smtp.starttls(context=ssl.create_default_context())
        smtp.ehlo()
        if cfg.get("smtp_user"):
            smtp.login(cfg["smtp_user"], cfg["smtp_password"])
        smtp.send_message(message)


def save(path, state):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    fd = os.open(temp, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as out:
        json.dump(state, out)
        out.flush()
        os.fsync(out.fileno())
    os.replace(temp, path)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default="/etc/cctv-watchdog.ini")
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    cfg = load_config(args.config)
    path = Path(cfg.get("state_file", "/var/lib/cctv-watchdog/state.json"))
    try:
        state = json.loads(path.read_text())
    except (OSError, ValueError):
        state = {}
    while True:
        try:
            evaluate(state, check(cfg["central_url"]), lambda text: notify(cfg, text), time.time())
            save(path, state)
        except Exception as exc:
            logging.error("Watchdog cycle failed (%s)", type(exc).__name__)
        if args.once:
            return
        time.sleep(30)


if __name__ == "__main__":
    main()
