"""Write new private notification configuration without echoing tokens or passwords."""

import argparse
import base64
import getpass
import os
import re
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec


def vapid_keys():
    key = ec.generate_private_key(ec.SECP256R1())
    private = key.private_bytes(
        serialization.Encoding.DER,
        serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption(),
    )
    public = key.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    return tuple(base64.urlsafe_b64encode(x).rstrip(b"=").decode() for x in (private, public))


def main():
    parser = argparse.ArgumentParser(description="Konfiguracja e-mail, Telegram i Web Push")
    parser.add_argument("--output", default="notifications.env")
    args = parser.parse_args()
    url = input("Stały adres HTTPS panelu: ").strip().rstrip("/")
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.path
        or parsed.username
        or parsed.query
        or parsed.fragment
    ):
        raise SystemExit("Podaj adres HTTPS bez ścieżki i poświadczeń")
    host = input("Serwer SMTP (puste = bez e-mail): ").strip()
    values = {"PUBLIC_BASE_URL": url}
    if host:
        values.update(
            SMTP_HOST=host,
            SMTP_PORT="587",
            SMTP_FROM=input("Adres nadawcy: ").strip(),
            SMTP_USER=input("Użytkownik SMTP: ").strip(),
            SMTP_PASSWORD=getpass.getpass("Hasło SMTP: "),
        )
    token = getpass.getpass("Token bota Telegram (puste = bez Telegrama): ").strip()
    if token:
        if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token):
            raise SystemExit("Nieprawidłowy format tokenu")
        values["TELEGRAM_BOT_TOKEN"] = token
    if input("Włączyć Web Push? [t/N]: ").strip().lower() == "t":
        contact = input("E-mail administratora dla usługi push: ").strip()
        if not re.fullmatch(r"[^\s<>@]+@[^\s<>@]+\.[^\s<>@]+", contact):
            raise SystemExit("Nieprawidłowy e-mail")
        private, public = vapid_keys()
        values.update(
            VAPID_PRIVATE_KEY=private, VAPID_PUBLIC_KEY=public, VAPID_SUBJECT="mailto:" + contact
        )
    if any("\n" in v or "\r" in v for v in values.values()):
        raise SystemExit("Niedozwolony znak nowej linii")

    # systemd EnvironmentFile and python-dotenv both accept double quoted escaped strings.
    def quote(value):
        return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'

    fd = os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as out:
        out.write("".join(f"{k}={quote(v)}\n" for k, v in values.items()))
    print("Zapisano prywatną konfigurację. Podłącz ją jako EnvironmentFile usług API i modułów.")
    print("Odbiorców dodaj w panelu Powiadomienia i sprawdź odbiór testu.")


if __name__ == "__main__":
    main()
