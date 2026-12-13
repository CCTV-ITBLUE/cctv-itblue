from pathlib import Path

from app.kernel.contracts import Module

module = Module(
    id="workspace",
    name="Klienci, kamery i sondy",
    assets=Path(__file__).parent / "static",
    ui_entry="index.js",
)
