import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import Field

from app.kernel.contracts import Context
from app.kernel.database import get_db
from app.kernel.models import Location
from app.kernel.schemas import ApiModel
from app.kernel.security import require_operator
from app.modules.telegram_bot.client import TelegramError, call
from app.modules.telegram_bot.invites import invite

router = APIRouter(prefix="/api/v1/telegram", tags=["telegram"])


class InviteInput(ApiModel):
    label: str = Field(min_length=1, max_length=80)
    location_ids: list[uuid.UUID] = Field(default_factory=list, max_length=200)
    minimum_severity: str = Field(default="warning", pattern="^(warning|critical)$")
    hide_customer: bool = False
    system: bool = False  # Failed logins and backups, with account names and addresses.


class InviteOutput(ApiModel):
    link: str
    valid_until: datetime


@router.post("/invites", status_code=201, response_model=InviteOutput)
def create_invite(
    body: InviteInput, request: Request, user=Depends(require_operator), db=Depends(get_db)
):
    state = request.app.state
    cfg = Context(state.settings, state.sessions, state.modules, "telegram_bot").config()
    if not cfg.telegram_bot_token:
        raise HTTPException(409, "Najpierw wpisz token bota na serwerze")
    if any(not db.get(Location, id) for id in body.location_ids):
        raise HTTPException(422, "Nieznana lokalizacja")
    db.rollback()  # No database connection is held while waiting for Telegram.
    try:
        username = call(cfg.telegram_bot_token.get_secret_value(), "getMe", timeout=6)["username"]
    except TelegramError as exc:
        raise HTTPException(
            503,
            "Telegram odrzuca token bota. Wpisz go ponownie na serwerze."
            if exc.code == "token"
            else "Telegram nie odpowiada. Spróbuj za chwilę.",
        ) from None
    _, code, until = invite(
        db,
        state.settings,
        user,
        body.label,
        body.location_ids,
        body.minimum_severity,
        body.hide_customer,
        body.system,
    )
    db.commit()
    return InviteOutput(link=f"https://t.me/{username}?start={code}", valid_until=until)
