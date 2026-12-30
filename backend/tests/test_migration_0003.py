from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from alembic import command
from tests.test_migration_0002 import NOW, alembic_config, insert_node


def test_migration_0003_schema_backfill_and_downgrade(tmp_path: Path, monkeypatch: Any) -> None:
    db_path = tmp_path / "mig0003.db"
    cfg = alembic_config(db_path, monkeypatch)
    command.upgrade(cfg, "0002")
    conn = sqlite3.connect(db_path)
    conn.execute(
        "INSERT INTO workspaces (id,title,query,description,seed_url,status,is_demo,tags,"
        "created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        ("ws-a", "A", None, None, None, "active", 0, "[]", NOW, NOW),
    )
    insert_node(conn, "topic-1", node_type="TOPIC", canonical_key="topic:one", title="One")
    insert_node(conn, "topic-2", node_type="TOPIC", canonical_key="topic:two", title="Two")
    history = [
        {"from": "unverified", "to": "confirmed", "at": "2026-12-29T10:00:00Z", "note": "ok"},
        {"from": "confirmed", "to": "rejected", "at": "2026-12-29T11:00:00Z", "note": "recheck"},
    ]
    conn.execute(
        "INSERT INTO edges (id,from_node_id,to_node_id,type,evidence_url,evidence_snippet,"
        "detection_method,discovered_at,confidence,status,workspace_id,meta) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            "edge-1",
            "topic-1",
            "topic-2",
            "ABOUT",
            "https://example.test/evidence",
            "quote",
            "manual",
            NOW,
            0.7,
            "rejected",
            "ws-a",
            json.dumps({"verification_history": history}),
        ),
    )
    conn.commit()
    conn.close()

    command.upgrade(cfg, "head")
    command.check(cfg)
    conn = sqlite3.connect(db_path)
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {
        "page_snapshots",
        "page_snapshot_links",
        "crawl_schedules",
        "edge_review_events",
        "worker_heartbeats",
    } <= tables
    page_cols = {row[1] for row in conn.execute("PRAGMA table_info('pages')")}
    assert {
        "availability_status",
        "freshness_status",
        "availability_checked_at",
        "last_success_at",
        "last_error_code",
    } <= page_cols
    job_cols = {row[1] for row in conn.execute("PRAGMA table_info('crawl_jobs')")}
    assert {"pages_not_modified", "pages_changed", "pages_removed"} <= job_cols
    snapshot_fks = {
        (row[2], row[3], row[6]) for row in conn.execute("PRAGMA foreign_key_list('page_snapshots')")
    }
    assert ("workspaces", "workspace_id", "CASCADE") in snapshot_fks
    assert ("nodes", "node_id", "CASCADE") in snapshot_fks
    assert ("crawl_jobs", "crawl_job_id", "CASCADE") in snapshot_fks
    assert ("crawl_tasks", "crawl_task_id", "CASCADE") in snapshot_fks
    indexes = {
        row[0]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type='index' AND name LIKE 'ix_%'")
    }
    assert {
        "ix_page_snapshots_workspace_node_fetched",
        "ix_page_snapshots_workspace_job",
        "ix_page_snapshots_job",
        "ix_page_snapshot_links_snapshot_id",
        "ix_page_snapshot_links_target_node_id",
        "ix_crawl_schedules_next_run_at",
        "ix_edge_review_events_workspace_id",
        "ix_edge_review_events_edge_created",
        "ix_edge_review_events_batch_id",
        "ix_pages_workspace_availability",
    } <= indexes
    events = conn.execute(
        "SELECT from_status,to_status,comment,action_type,created_at FROM edge_review_events "
        "ORDER BY created_at ASC"
    ).fetchall()
    assert len(events) == 2
    assert events[0][:4] == ("unverified", "confirmed", "ok", "status_change")
    assert events[1][:4] == ("confirmed", "rejected", "recheck", "status_change")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("DELETE FROM workspaces WHERE id='ws-a'")
    conn.commit()
    assert conn.execute("SELECT COUNT(*) FROM edge_review_events").fetchone()[0] == 0
    conn.close()

    command.downgrade(cfg, "0002")
    conn = sqlite3.connect(db_path)
    tables_after = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "page_snapshots" not in tables_after
    assert "edge_review_events" not in tables_after
    page_cols_after = {row[1] for row in conn.execute("PRAGMA table_info('pages')")}
    assert "availability_status" not in page_cols_after
    job_cols_after = {row[1] for row in conn.execute("PRAGMA table_info('crawl_jobs')")}
    assert "pages_changed" not in job_cols_after
    conn.close()

    command.upgrade(cfg, "head")
    command.check(cfg)
    conn = sqlite3.connect(db_path)
    assert conn.execute("SELECT COUNT(*) FROM page_snapshots").fetchone()[0] == 0
    conn.close()
