from pathlib import Path

from app.kernel.contracts import Module
from app.modules.operations.api import router
from app.modules.operations.health import health
from app.modules.operations.settings import OperationsSettings

module = Module(
    id="operations",
    health=health,
    settings_type=OperationsSettings,
    name="Stan systemu",
    routers=(router,),
    assets=Path(__file__).parent / "static",
    ui_entry="index.js",
)
