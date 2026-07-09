"""Konfiguracja połączenia z PostgreSQL (SQLAlchemy 2.0)."""

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.config import settings

engine = create_engine(
    settings.database_url,
    pool_pre_ping=True,   # weryfikacja połączenia przed użyciem (odporność na restarty bazy)
    echo=False,           # ustaw True podczas debugowania, żeby widzieć generowany SQL
)

SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)


def get_db():
    """Dependency dla FastAPI — sesja bazy per żądanie, zawsze zamykana."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
