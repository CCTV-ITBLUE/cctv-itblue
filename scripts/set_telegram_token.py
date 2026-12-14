"""Store the Telegram bot token in the private notification settings without showing it."""

import argparse
import getpass
import os
import re
import tempfile
from pathlib import Path

from app.modules.telegram_bot.client import TelegramError, call


def store(path, token):
    """Replace only the token line; the file keeps its owner and mode."""
    path = Path(path)
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    lines = [x for x in text.splitlines() if not x.startswith("TELEGRAM_BOT_TOKEN=")]
    lines.append(f'TELEGRAM_BOT_TOKEN="{token}"')
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".")  # Mode 600.
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            out.write("\n".join(lines) + "\n")
            out.flush()
            os.fsync(out.fileno())
        if path.exists() and hasattr(os, "chown"):
            was = path.stat()
            os.chown(temporary, was.st_uid, was.st_gid)
            os.chmod(temporary, was.st_mode & 0o777)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def main():
    parser = argparse.ArgumentParser(description="Token bota Telegram")
    parser.add_argument("--file", default="/etc/cctv-notifications.env")
    args = parser.parse_args()
    token = getpass.getpass("Wklej token od @BotFather (nie będzie widoczny) i naciśnij Enter: ")
    token = token.strip()
    if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token):
        raise SystemExit("To nie wygląda na token bota. Nic nie zmieniono.")
    try:
        username = call(token, "getMe")["username"]
    except TelegramError as exc:
        raise SystemExit(
            "Telegram nie przyjął tokenu. Nic nie zmieniono."
            if exc.code == "token"
            else "Telegram nie odpowiada. Nic nie zmieniono, spróbuj za chwilę."
        ) from None
    store(args.file, token)
    print(f"Zapisano token bota @{username}.")


if __name__ == "__main__":
    main()
