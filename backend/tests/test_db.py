from __future__ import annotations

from pathlib import Path

from sqlalchemy import text

from app.db import create_engine, init_database


async def test_sqlite_engine_uses_wal_memory_temp_and_busy_timeout(tmp_path: Path) -> None:
    """Regression guard: WAL + memory temp store keep crawler writes reliable.

    SQLite otherwise spills statement journals to the OS temp directory, which
    can fail with SQLITE_CANTOPEN on locked-down Windows hosts (%TEMP% not
    writable) and surface as "unable to open database file" while persisting a
    large crawled page.
    """
    engine = create_engine(f"sqlite+aiosqlite:///{(tmp_path / 'pragma.db').as_posix()}")
    try:
        await init_database(engine)
        async with engine.connect() as conn:
            assert str((await conn.execute(text("PRAGMA journal_mode"))).scalar_one()).lower() == "wal"
            assert (await conn.execute(text("PRAGMA temp_store"))).scalar_one() == 2  # MEMORY
            assert (await conn.execute(text("PRAGMA busy_timeout"))).scalar_one() == 30000
            assert (await conn.execute(text("PRAGMA foreign_keys"))).scalar_one() == 1
        # Pragmas are applied to every pooled connection, not only the first one.
        async with engine.connect() as conn:
            assert (await conn.execute(text("PRAGMA temp_store"))).scalar_one() == 2
            assert (await conn.execute(text("PRAGMA busy_timeout"))).scalar_one() == 30000
    finally:
        await engine.dispose()


async def test_init_database_is_idempotent(tmp_path: Path) -> None:
    engine = create_engine(f"sqlite+aiosqlite:///{(tmp_path / 'twice.db').as_posix()}")
    try:
        await init_database(engine)
        await init_database(engine)
        async with engine.connect() as conn:
            assert (await conn.execute(text("PRAGMA journal_mode"))).scalar_one().lower() == "wal"
    finally:
        await engine.dispose()
