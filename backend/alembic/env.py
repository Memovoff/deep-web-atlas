"""Alembic environment: uses the same Settings/DATABASE_URL as the application."""

from __future__ import annotations

import asyncio
import os
from logging.config import fileConfig
from pathlib import Path

from alembic import context
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine

from app.config import Settings
from app.models import Base

config = context.config
if config.config_file_name is not None:
    # Never disable application loggers when migrations run in-process (tests,
    # CLI maintenance); the app configures its own sanitized logging handler.
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata
BACKEND_DIR = Path(__file__).resolve().parents[1]


def _database_url() -> str:
    override = os.getenv("ALEMBIC_DATABASE_URL", "").strip()
    settings = Settings(
        _env_file=(BACKEND_DIR / ".env", BACKEND_DIR.parent / ".env"),
        **({"database_url": override} if override else {}),
    )
    return settings.database_url


def _include_object(
    obj: object,
    name: str | None,
    type_: str,
    reflected: bool,
    compare_to: object | None,
) -> bool:
    # ix_nodes_fts is a PostgreSQL-only functional GIN index created in
    # do_run_migrations/db.init_database outside SQLAlchemy metadata. Without
    # this filter autogenerate reports it as a removed index on PostgreSQL.
    if type_ == "index" and reflected and name == "ix_nodes_fts":
        return False
    return True


def run_migrations_offline() -> None:
    context.configure(
        url=_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
        include_object=_include_object,
    )
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        compare_type=True,
        render_as_batch=connection.dialect.name == "sqlite",
        include_object=_include_object,
    )
    with context.begin_transaction():
        context.run_migrations()
        if connection.dialect.name == "postgresql":
            # FTS helper index for future search acceleration; search currently
            # ranks in Python for identical SQLite/PostgreSQL behavior.
            connection.exec_driver_sql(
                "CREATE INDEX IF NOT EXISTS ix_nodes_fts ON nodes USING GIN "
                "(to_tsvector('simple', coalesce(title, '') || ' ' || "
                "coalesce(description, '') || ' ' || coalesce(url, '')))"
            )


async def run_async_migrations() -> None:
    engine = create_async_engine(_database_url(), poolclass=pool.NullPool)
    async with engine.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await engine.dispose()


def run_migrations_online() -> None:
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
