from pathlib import Path

from app.kernel.contracts import Job, Module
from app.modules.reports.api import router
from app.modules.reports.jobs import daily

module = Module(
    id="reports",
    name="Raporty SLA",
    routers=(router,),
    jobs=(Job("daily", 86400, daily, critical=False),),
    assets=Path(__file__).parent / "static",
    ui_entry="index.js",
)
