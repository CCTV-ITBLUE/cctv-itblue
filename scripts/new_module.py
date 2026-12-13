"""Generate a separately owned module, screen and Alembic branch; never edit the kernel."""

import argparse
import json
import re
from pathlib import Path

FILES = {
    "__init__.py": "",
    "models.py": """import uuid
from datetime import datetime
from sqlalchemy import String
from sqlalchemy.orm import Mapped, mapped_column
from app.kernel.models import Base, UTCDateTime, utc_now

class Entry(Base):
    __tablename__ = "ext___MODULE___entries"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    note: Mapped[str] = mapped_column(String(1000))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)
""",
    "api.py": """from fastapi import APIRouter, Depends
from pydantic import Field
from sqlalchemy import select
from app.kernel.database import get_db
from app.kernel.schemas import ApiModel
from app.kernel.security import require_operator
from app.kernel.services import audit
from app.modules.__MODULE__.models import Entry

router=APIRouter(prefix="/api/v1/extensions/__MODULE__", tags=["__MODULE__"])

class EntryInput(ApiModel):
    note: str = Field(min_length=1,max_length=1000)

@router.get("/entries")
def entries(user=Depends(require_operator), db=Depends(get_db)):
    return [{"id":x.id,"note":x.note,"created_at":x.created_at}
            for x in db.scalars(select(Entry).order_by(Entry.created_at.desc()).limit(100))]

@router.post("/entries",status_code=201)
def create(body:EntryInput,user=Depends(require_operator),db=Depends(get_db)):
    item=Entry(note=body.note);db.add(item);db.flush()
    audit(db,user.username,"__MODULE__.create",item.id)
    db.commit()
    return {"id":item.id}
""",
    "module.py": """from pathlib import Path
from app.kernel.contracts import Module
from app.modules.__MODULE__.api import router

module=Module(id="__MODULE__",name=__TITLE__,version="1.0.0",kernel_api=1,
              routers=(router,),assets=Path(__file__).parent/"static",ui_entry="index.js")
""",
    "static/index.js": """export function register(sdk){
 const {$,api,esc,table,empty,formDialog,field,saved}=sdk;
 sdk.page({id:'__MODULE__',title:__TITLE__,order:100,
 description:'Przykładowe wpisy własnego modułu.',
 create(){formDialog('Nowy wpis',field('Treść','note','','text','',true),async body=>{
     await api('/extensions/__MODULE__/entries','POST',body);await saved();});},
 async render(){const entries=await api('/extensions/__MODULE__/entries');
     $('#page-body').innerHTML=entries.length?table(['Wpis'],entries.map(e=>[esc(e.note)])):
       empty('Brak wpisów','Dodaj pierwszy wpis własnego modułu.');}
 });
}
""",
    "migrations/x___MODULE___0001.py": '''"""First migration of __MODULE__."""
import sqlalchemy as sa
from alembic import op
revision="x___MODULE___0001"
down_revision="0002"
branch_labels=("__MODULE__",)
depends_on=None

def upgrade():
    op.create_table("ext___MODULE___entries",
        sa.Column("id",sa.Uuid(),primary_key=True),
        sa.Column("note",sa.String(1000),nullable=False),
        sa.Column("created_at",sa.DateTime(timezone=True),nullable=False))

def downgrade():
    op.drop_table("ext___MODULE___entries")
''',
    "README.md": """# __MODULE__

Osobny moduł zgodny z kernel API 1. Własne modele, API, ekran i migracje.
Przed użyciem zastąp przykładowe wpisy logiką danej funkcji i dodaj testy.
Przejrzyj migrację, wykonaj `python -m scripts.migrate upgrade heads`, dopisz
`__MODULE__` do ENABLED_MODULES i zrestartuj API. Nie zmieniaj plików jądra.
Moduł bez zadań lub handlerów nie wymaga procesu worker.
""",
}


def scaffold(root, name, title):
    if not re.fullmatch(r"[a-z][a-z0-9_]{1,19}", name):
        raise ValueError("Nazwa: 2–20 małych liter, cyfr lub podkreśleń, zaczyna się literą")
    directory = Path(root) / name
    directory.mkdir(parents=True, exist_ok=False)
    for path, contents in FILES.items():
        target = directory / path.replace("__MODULE__", name)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            contents.replace("__MODULE__", name).replace(
                "__TITLE__", json.dumps(title, ensure_ascii=False)
            ),
            encoding="utf-8",
        )
    return directory


def main():
    parser = argparse.ArgumentParser(description="Utwórz osobny moduł IT-BLUE CCTV")
    parser.add_argument("name")
    parser.add_argument("--title", required=True)
    args = parser.parse_args()
    try:
        path = scaffold(Path("app/modules"), args.name, args.title)
    except (ValueError, FileExistsError) as exc:
        raise SystemExit(str(exc)) from None
    print(f"Utworzono {path}. Przejrzyj kod i migrację przed włączeniem modułu.")


if __name__ == "__main__":
    main()
