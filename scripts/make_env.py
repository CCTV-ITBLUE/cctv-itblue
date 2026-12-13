"""Create a private configuration interactively, without shell history secrets."""

import argparse
import getpass
import os

from cryptography.fernet import Fernet
from sqlalchemy.engine import URL


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--production", action="store_true")
    parser.add_argument("--output", default=".env")
    args = parser.parse_args()
    if os.path.exists(args.output):
        raise SystemExit("Plik już istnieje; nic nie zmieniono. Zachowaj klucz Fernet.")
    mode = "production" if args.production else "development"
    database = "cctv_itblue" if args.production else "cctv_itblue_dev"
    user = input("Użytkownik PostgreSQL [cctv_user]: ").strip() or "cctv_user"
    password = getpass.getpass("Hasło użytkownika PostgreSQL: ")
    if args.production and len(password) < 16:
        raise SystemExit("Hasło bazy na serwerze musi mieć co najmniej 16 znaków.")
    panel = (
        input("Adres HTTPS panelu, np. https://cctv.example.pl: ").strip()
        if args.production
        else ""
    )
    url = URL.create(
        "postgresql+psycopg",
        username=user,
        password=password,
        host="127.0.0.1",
        port=5432,
        database=database,
    )
    lines = [
        f"APP_ENV={mode}",
        f"DATABASE_URL={url.render_as_string(hide_password=False)}",
        "FERNET_KEY=" + Fernet.generate_key().decode(),
        "COOKIE_SECURE=" + ("true" if args.production else "false"),
        "SQL_ECHO=false",
        "ALLOW_PRODUCTION_MIGRATIONS=false",
        "RAW_RETENTION_DAYS=30",
        "RESULT_MAX_AGE_DAYS=7",
        "PROBE_OFFLINE_AFTER_S=180",
    ]
    if panel:
        lines.append(f"PUBLIC_BASE_URL={panel}")
    fd = os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        stream.write("\n".join(lines) + "\n")
    print("Utworzono prywatny plik konfiguracji (600). Zrób bezpieczną kopię klucza Fernet.")


if __name__ == "__main__":
    main()
