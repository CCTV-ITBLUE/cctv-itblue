"""Calls to the Telegram Bot API. The address contains the token, so errors carry only a code."""

import re

import httpx


class TelegramError(Exception):
    def __init__(self, code, retry_after=0):
        super().__init__(code)
        self.code = code
        self.retry_after = retry_after


def call(token, method, payload=None, timeout=10):
    if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token):
        raise TelegramError("token")
    try:
        with httpx.Client(timeout=timeout, trust_env=False, follow_redirects=False) as client:
            response = client.post(f"https://api.telegram.org/bot{token}/{method}", json=payload)
        data = response.json()
        if response.status_code == 200 and data.get("ok"):
            return data["result"]
        wait = int((data.get("parameters") or {}).get("retry_after", 0))
    except (httpx.HTTPError, ValueError, KeyError, AttributeError, TypeError):
        raise TelegramError("transport") from None
    raise TelegramError(
        {401: "token", 404: "token", 409: "conflict", 429: "rate_limit"}.get(
            response.status_code, "rejected"
        ),
        min(60, max(0, wait)),
    )
