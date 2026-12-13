from fastapi import APIRouter, Depends, Request
from sqlalchemy import select

from app.kernel.contracts import Context
from app.kernel.health import operational_health
from app.kernel.models import KernelJob
from app.kernel.security import require_operator
from app.modules.operations.health import backup_status

router = APIRouter(prefix="/api/v1/operations", tags=["operations"])


@router.get("/status")
def status(request: Request, user=Depends(require_operator)):
    state = request.app.state
    data = operational_health(state.sessions, state.modules, state.settings)
    data["public_base_url"] = state.settings.public_base_url
    with state.sessions() as db:
        data["jobs"] = [
            {
                "id": x.id,
                "last_success_at": x.last_success_at,
                "last_error_at": x.last_error_at,
                "error_code": x.error_code,
                "runs": x.run_count,
            }
            for x in db.scalars(select(KernelJob))
        ]
    data["backup"] = backup_status(
        Context(state.settings, state.sessions, state.modules, "operations").config()
    )
    return data
