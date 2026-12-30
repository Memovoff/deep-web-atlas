from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from alembic import command
from tests.test_migration_0002 import NOW, alembic_config


def test_migration_0004_lease_queue_and_reservation_schema(tmp_path: Path, monkeypatch: Any) -> None:
    db_path = tmp_path / "mig0004.db"
    cfg = alembic_config(db_path, monkeypatch)
    command.upgrade(cfg, "0003")
    conn = sqlite3.connect(db_path)
    conn.execute(
        "INSERT INTO workspaces (id,title,query,description,seed_url,status,is_demo,tags,"
        "created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        ("ws-a", "A", None, None, None, "active", 0, "[]", NOW, NOW),
    )
    conn.execute(
        "INSERT INTO crawl_jobs (id,workspace_id,root_url,status,max_depth,max_pages,"
        "max_pages_per_domain,follow_external,request_delay_ms,pages_fetched,pages_failed,"
        "pages_skipped,nodes_discovered,config,created_at,updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("job-1", "ws-a", "https://example.test/", "completed", 1, 5, 5, 0, 250, 1, 0, 0, 1, "{}", NOW, NOW),
    )
    conn.commit()
    conn.close()

    command.upgrade(cfg, "head")
    command.check(cfg)
    conn = sqlite3.connect(db_path)
    job_cols = {row[1] for row in conn.execute("PRAGMA table_info('crawl_jobs')")}
    assert {"enqueued_at", "queue_error", "worker_id", "lease_until"} <= job_cols
    indexes = {
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND name LIKE 'ix_crawl_jobs_%'"
        )
    }
    assert {"ix_crawl_jobs_status_lease", "ix_crawl_jobs_worker_id"} <= indexes
    conn.execute(
        "INSERT INTO crawl_reservations (workspace_id,job_id,created_at) VALUES (?,?,?)",
        ("ws-a", "job-1", NOW),
    )
    conn.commit()
    # Unique job_id and cascade on workspace delete.
    try:
        conn.execute(
            "INSERT INTO crawl_reservations (workspace_id,job_id,created_at) VALUES (?,?,?)",
            ("ws-b", "job-1", NOW),
        )
        raise AssertionError("job_id must be unique in crawl_reservations")
    except sqlite3.IntegrityError:
        pass
    conn.rollback()
    assert conn.execute("SELECT COUNT(*) FROM crawl_jobs WHERE id='job-1'").fetchone()[0] == 1
    conn.close()

    command.downgrade(cfg, "0003")
    conn = sqlite3.connect(db_path)
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "crawl_reservations" not in tables
    job_cols_down = {row[1] for row in conn.execute("PRAGMA table_info('crawl_jobs')")}
    assert "worker_id" not in job_cols_down
    assert "lease_until" not in job_cols_down
    assert "enqueued_at" not in job_cols_down
    assert "queue_error" not in job_cols_down
    assert conn.execute("SELECT root_url,status FROM crawl_jobs WHERE id='job-1'").fetchone() == (
        "https://example.test/",
        "completed",
    )
    conn.close()

    command.upgrade(cfg, "head")
    command.check(cfg)
    conn = sqlite3.connect(db_path)
    assert conn.execute("SELECT COUNT(*) FROM crawl_jobs").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM crawl_reservations").fetchone()[0] == 0
    conn.close()
