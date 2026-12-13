"""Administration on the Ubuntu host; passwords entered via a hidden prompt."""

import argparse
import getpass

from sqlalchemy import delete, select

from app.kernel.config import get_settings
from app.kernel.database import make_engine, make_sessions
from app.kernel.models import Operator, OperatorSession
from app.kernel.security import hash_password


def main():
    parser = argparse.ArgumentParser(description="Zarządzanie operatorami IT-BLUE CCTV")
    parser.add_argument("command", choices=["create-admin", "reset-password", "disable-user"])
    parser.add_argument("--username", default="admin")
    args = parser.parse_args()
    if not 1 <= len(args.username) <= 100:
        raise SystemExit("Login musi zawierać 1–100 znaków")
    sessions = make_sessions(make_engine(get_settings()))
    with sessions() as db:
        operator = db.scalar(select(Operator).where(Operator.username == args.username))
        if args.command == "create-admin" and operator:
            raise SystemExit("Operator już istnieje")
        if args.command != "create-admin" and not operator:
            raise SystemExit("Operator nie istnieje")
        if args.command == "disable-user":
            operator.active = False
        else:
            password = getpass.getpass("Nowe hasło (minimum 12 znaków): ")
            if password != getpass.getpass("Powtórz hasło: "):
                raise SystemExit("Hasła nie są zgodne")
            try:
                encoded = hash_password(password)
            except ValueError as exc:
                raise SystemExit(str(exc)) from exc
            if operator:
                operator.password_hash = encoded
                operator.failed_logins = 0
                operator.locked_until = None
            else:
                operator = Operator(username=args.username, password_hash=encoded)
                db.add(operator)
                db.flush()
        db.execute(delete(OperatorSession).where(OperatorSession.operator_id == operator.id))
        db.commit()
    print("Zapisano. Poprzednie sesje tego operatora zostały unieważnione.")


if __name__ == "__main__":
    main()
