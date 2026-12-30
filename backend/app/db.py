"""Async database engine, session factory and schema bootstrap."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import StaticPool

from .models import Base


def _ensure_sqlite_dir(database_url: str) -> None:
    prefix = "sqlite+aiosqlite:///"
    if not database_url.startswith(prefix):
        return
    raw_path = database_url[len(prefix) :]
    if not raw_path or raw_path == ":memory:":
        return
    path = Path(raw_path)
    path.parent.mkdir(parents=True, exist_ok=True)


def create_engine(database_url: str) -> AsyncEngine:
    kwargs: dict[str, object] = {"echo": False, "pool_pre_ping": True}
    if database_url.startswith("sqlite"):
        _ensure_sqlite_dir(database_url)
        if ":memory:" in database_url:
            kwargs["connect_args"] = {"check_same_thread": False}
            kwargs["poolclass"] = StaticPool
        else:
            # Wait for short write transactions instead of failing immediately when the
            # API and the crawler touch the same SQLite file concurrently.
            kwargs["connect_args"] = {"check_same_thread": False, "timeout": 30}
    engine = create_async_engine(database_url, **kwargs)
    if database_url.startswith("sqlite"):

        @event.listens_for(engine.sync_engine, "connect")
        def _set_sqlite_pragma(dbapi_connection, _connection_record):  # type: ignore[no-untyped-def]
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA busy_timeout=30000")
            # Keep SQLite temporary structures (statement journals, sorts) in memory:
            # writing them to the OS temp directory can fail with SQLITE_CANTOPEN in
            # locked-down Windows environments where %TEMP% is not writable.
            cursor.execute("PRAGMA temp_store=MEMORY")
            cursor.close()

    return engine


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False, autoflush=False)


async def init_database(engine: AsyncEngine) -> None:
    """Create tables for local/dev mode and tune SQLite/PostgreSQL specifics once."""
    if engine.dialect.name == "sqlite":
        # WAL is a persistent database property: switch once at startup. Doing it on
        # every new pooled connection races with concurrent crawler writes on Windows
        # (SQLite raises "unable to open database file" while changing journal mode).
        async with engine.connect() as conn:
            autocommit = await conn.execution_options(isolation_level="AUTOCOMMIT")
            await autocommit.exec_driver_sql("PRAGMA journal_mode=WAL")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        if conn.dialect.name == "postgresql":
            await conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_nodes_fts ON nodes USING GIN "
                    "(to_tsvector('simple', coalesce(title, '') || ' ' || "
                    "coalesce(description, '') || ' ' || coalesce(url, '')))"
                )
            )


async def session_scope(factory: async_sessionmaker[AsyncSession]) -> AsyncIterator[AsyncSession]:
    async with factory() as session:
        yield session
