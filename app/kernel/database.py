"""Engine per application; no connection or secret access on import."""

from fastapi import Request
from sqlalchemy import create_engine, event
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool


def make_engine(settings):
    kwargs = {"pool_pre_ping": True, "echo": settings.sql_echo, "hide_parameters": True}
    if settings.database_url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False}
        if make_url(settings.database_url).database in (None, "", ":memory:"):
            kwargs["poolclass"] = StaticPool
    engine = create_engine(settings.database_url, **kwargs)
    if engine.dialect.name == "sqlite":

        @event.listens_for(engine, "connect")
        def sqlite_fk(dbapi_connection, _):
            dbapi_connection.execute("PRAGMA foreign_keys=ON")

    return engine


def make_sessions(engine):
    return sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)


def get_db(request: Request):
    with request.app.state.sessions() as db:
        yield db
