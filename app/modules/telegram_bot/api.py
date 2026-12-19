import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import Field, SecretStr

from app.kernel.contracts import Context
from app.kernel.database import get_db
from app.kernel.models import Location
from app.kernel.schemas import ApiModel
from app.kernel.security import require_operator
from app.kernel.services import audit
from app.modules.notifications.api import person, within
from app.modules.notifications.channels import bot_id, disconnect, effective, save
from app.modules.telegram_bot.client import TelegramError, call
from app.modules.telegram_bot.invites import invite

router = APIRouter(prefix="/api/v1/telegram", tags=["telegram"])


class InviteInput(ApiModel):
    label: str = Field(min_length=1, max_length=80)
    location_ids: list[uuid.UUID] = Field(default_factory=list, max_length=200)
    minimum_severity: str = Field(default="warning", pattern="^(warning|critical)$")
    hide_customer: bool = False
    system: bool = False  # Failed logins and backups, with account names and addresses.
    owner_id: uuid.UUID | None = None  # For another person: the link is then theirs to open.


class InviteOutput(ApiModel):
    link: str
    valid_until: datetime


def context(state):
    return Context(state.settings, state.sessions, state.modules, "telegram_bot")


def refused(error):
    if error.code == "token":
        return HTTPException(422, "Telegram odrzuca ten token. Skopiuj go ponownie z @BotFather.")
    return HTTPException(503, "Telegram nie odpowiada. Spróbuj za chwilę.")


class BotInput(ApiModel):
    token: SecretStr = Field(min_length=10, max_length=200)


@router.put("/bot")
def set_bot(body: BotInput, request: Request, user=Depends(require_operator), db=Depends(get_db)):
    state, token = request.app.state, body.token.get_secret_value().strip()
    username = user.username
    db.rollback()  # No database connection is held while waiting for Telegram.
    try:
        bot = call(token, "getMe", timeout=6)["username"]
    except TelegramError as exc:
        raise refused(exc) from None
    old = bot_id(effective(context(state), db))
    if old and old != token.split(":")[0]:
        # People talk to the old bot; the new one may write only to those who start it.
        disconnect(state.settings, db, "telegram")
    save(state.settings, db, "telegram", {"telegram_bot_token": token, "username": bot})
    audit(db, username, "notification.channel", details={"channel": "telegram"})
    db.commit()
    return {"username": bot}


@router.post("/invites", status_code=201, response_model=InviteOutput)
def create_invite(
    body: InviteInput, request: Request, user=Depends(require_operator), db=Depends(get_db)
):
    state = request.app.state
    cfg = effective(context(state), db)
    if not cfg.telegram_bot_token:
        raise HTTPException(409, "Najpierw ustaw bota")
    if any(not db.get(Location, id) for id in body.location_ids):
        raise HTTPException(422, "Nieznana lokalizacja")
    owner_id = person(db, body.owner_id, user).id
    within(db, person(db, body.owner_id, user), body.location_ids)
    db.rollback()  # No database connection is held while waiting for Telegram.
    try:
        username = call(cfg.telegram_bot_token.get_secret_value(), "getMe", timeout=6)["username"]
    except TelegramError as exc:
        raise refused(exc) from None
    owner = person(db, owner_id, user)
    _, code, until = invite(
        db,
        state.settings,
        owner,
        body.label,
        body.location_ids,
        body.minimum_severity,
        body.hide_customer,
        body.system and owner.role == "admin",
        actor=user,
    )
    db.commit()
    return InviteOutput(link=f"https://t.me/{username}?start={code}", valid_until=until)
