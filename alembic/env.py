"""Every Alembic invocation validates the target; online PROD changes require opt-in."""

from alembic import context
from app.kernel.config import get_settings
from app.kernel.database import make_engine
from app.kernel.models import Base
from app.kernel.registry import installed

installed()  # Register every installed module schema, including disabled modules.

settings = get_settings()
target_metadata = Base.metadata
if context.is_offline_mode():
    context.configure(
        url=settings.database_url,
        target_metadata=target_metadata,
        literal_binds=True,
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()
else:
    settings.assert_migrations_allowed()
    engine = make_engine(settings)
    with engine.connect() as connection:
        if engine.dialect.name == "sqlite":
            # SQLite is test-only. Batch table rebuilds require disabled FK enforcement.
            connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
            connection.commit()
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
            render_as_batch=engine.dialect.name == "sqlite",
        )
        with context.begin_transaction():
            context.run_migrations()

        if engine.dialect.name == "sqlite":
            if connection.exec_driver_sql("PRAGMA foreign_key_check").fetchall():
                raise RuntimeError("Migration violated foreign keys")
            connection.commit()
            connection.exec_driver_sql("PRAGMA foreign_keys=ON")
