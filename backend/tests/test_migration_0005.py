"""Migration 0005: legacy data preservation, first-user adoption and downgrade safety."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import select

from alembic import command
from app.models import Workspace, WorkspaceMember
from tests.conftest import make_settings, register_user, running_unsigned_client
from tests.test_migration_0002 import NOW, alembic_config

MISSING_ID = "00000000-0000-0000-0000-000000000000"


def _insert_legacy_data(conn: sqlite3.Connection) -> None:
    conn.execute(
        "INSERT INTO workspaces (id,title,query,description,seed_url,status,is_demo,tags,"
        "created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        ("ws-legacy", "Legacy research", None, None, None, "active", 0, "[]", NOW, NOW),
    )
    conn.execute(
        "INSERT INTO workspaces (id,title,query,description,seed_url,status,is_demo,tags,"
        "created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        ("demo-atlas-workspace", "Demo", None, None, None, "demo", 1, "[]", NOW, NOW),
    )
    conn.execute(
        "INSERT INTO nodes (id,type,canonical_key,url,domain,title,description,source_id,"
        "confidence,verification_status,is_demo,meta,discovered_at,updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            "node-1",
            "PAGE",
            "https://legacy.test/page",
            "https://legacy.test/page",
            "legacy.test",
            "https://legacy.test/page",
            None,
            None,
            0.6,
            "unverified",
            0,
            "{}",
            NOW,
            NOW,
        ),
    )
    conn.execute(
        "INSERT INTO workspace_nodes (workspace_id,node_id,role,title,description,source_id,"
        "confidence,verification_status,tags,meta,added_at,updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            "ws-legacy",
            "node-1",
            "saved",
            "LEGACY_TITLE",
            "LEGACY_DESC",
            "source-legacy",
            0.9,
            "unverified",
            "[]",
            "{}",
            NOW,
            NOW,
        ),
    )
    conn.execute(
        "INSERT INTO sources (id,workspace_id,node_id,kind,url,title,status,http_status,"
        "content_type,retrieved_at,meta) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (
            "source-legacy",
            "ws-legacy",
            "node-1",
            "crawl",
            "https://legacy.test/page",
            "Legacy source",
            "retrieved",
            200,
            "text/html",
            NOW,
            "{}",
        ),
    )
    conn.execute(
        "INSERT INTO sources (id,workspace_id,node_id,kind,url,title,status,http_status,"
        "content_type,retrieved_at,meta) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (
            "source-null",
            None,
            "node-1",
            "crawl",
            "https://legacy.test/orphan",
            "LEGACY_ORPHAN_SOURCE",
            "retrieved",
            200,
            "text/html",
            NOW,
            "{}",
        ),
    )
    conn.execute(
        "INSERT INTO edges (id,from_node_id,to_node_id,type,evidence_url,evidence_snippet,"
        "detection_method,discovered_at,confidence,status,workspace_id,meta) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            "edge-legacy",
            "node-1",
            "node-1",
            "MENTIONS",
            "https://legacy.test/evidence",
            "LEGACY_EDGE_SNIPPET",
            "manual",
            NOW,
            0.8,
            "unverified",
            "ws-legacy",
            "{}",
        ),
    )
    conn.execute(
        "INSERT INTO edges (id,from_node_id,to_node_id,type,evidence_url,evidence_snippet,"
        "detection_method,discovered_at,confidence,status,workspace_id,meta) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            "edge-null",
            "node-1",
            "node-1",
            "RELATED_TO",
            "https://legacy.test/orphan-edge",
            "LEGACY_ORPHAN_EDGE",
            "manual",
            NOW,
            0.8,
            "unverified",
            None,
            "{}",
        ),
    )
    conn.execute(
        "INSERT INTO collections (id,workspace_id,name,description,is_default,created_at,updated_at) "
        "VALUES (?,?,?,?,?,?,?)",
        ("coll-legacy", "ws-legacy", "Legacy collection", None, 1, NOW, NOW),
    )
    conn.execute(
        "INSERT INTO collections (id,workspace_id,name,description,is_default,created_at,updated_at) "
        "VALUES (?,?,?,?,?,?,?)",
        ("coll-null", None, "LEGACY_NULL_COLLECTION", None, 0, NOW, NOW),
    )
    conn.execute(
        "INSERT INTO crawl_jobs (id,workspace_id,root_url,status,max_depth,max_pages,"
        "max_pages_per_domain,follow_external,request_delay_ms,pages_fetched,pages_failed,"
        "pages_skipped,nodes_discovered,config,created_at,updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            "job-legacy",
            "ws-legacy",
            "https://legacy.test/page",
            "completed",
            1,
            5,
            5,
            0,
            250,
            1,
            0,
            0,
            1,
            "{}",
            NOW,
            NOW,
        ),
    )
    conn.execute(
        "INSERT INTO crawl_schedules (id,workspace_id,enabled,status,root_url,interval_minutes,"
        "timezone,max_depth,max_pages,max_pages_per_domain,follow_external,request_delay_ms,"
        "next_run_at,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            "schedule-legacy",
            "ws-legacy",
            1,
            "active",
            "https://legacy.test/page",
            60,
            "UTC",
            1,
            5,
            5,
            0,
            250,
            NOW,
            NOW,
            NOW,
        ),
    )


def test_migration_0005_preserves_data_and_enforces_first_user_claim(
    tmp_path: Path, monkeypatch: Any
) -> None:
    db_path = tmp_path / "mig0005.db"
    cfg = alembic_config(db_path, monkeypatch)
    command.upgrade(cfg, "0004")
    conn = sqlite3.connect(db_path)
    _insert_legacy_data(conn)
    conn.commit()
    conn.close()

    command.upgrade(cfg, "head")
    command.check(cfg)
    conn = sqlite3.connect(db_path)
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"users", "sessions", "workspace_members", "instance_state"} <= tables
    job_cols = {row[1] for row in conn.execute("PRAGMA table_info('crawl_jobs')")}
    schedule_cols = {row[1] for row in conn.execute("PRAGMA table_info('crawl_schedules')")}
    assert "created_by_user_id" in job_cols
    assert "created_by_user_id" in schedule_cols
    indexes = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
    assert {
        "ix_sessions_user_id",
        "ix_sessions_expires_at",
        "ix_workspace_members_user_id",
        "ix_crawl_jobs_created_by_user_id",
        "ix_crawl_schedules_created_by_user_id",
    } <= indexes
    # Existing 0.2.x rows survive untouched; legacy NULL ownership stays NULL.
    assert conn.execute("SELECT COUNT(*) FROM workspaces").fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(*) FROM nodes").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM edges WHERE workspace_id IS NULL").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM collections WHERE workspace_id IS NULL").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM sources WHERE workspace_id IS NULL").fetchone()[0] == 1
    assert (
        conn.execute("SELECT title FROM workspaces WHERE id='ws-legacy'").fetchone()[0] == "Legacy research"
    )
    assert (
        conn.execute("SELECT created_by_user_id FROM crawl_jobs WHERE id='job-legacy'").fetchone()[0] is None
    )
    assert (
        conn.execute("SELECT created_by_user_id FROM crawl_schedules WHERE id='schedule-legacy'").fetchone()[
            0
        ]
        is None
    )
    assert conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM workspace_members").fetchone()[0] == 0
    conn.close()

    # First registered user adopts unowned workspaces including demo; second user
    # only gets read-only implicit access to the synthetic demo workspace.
    settings = make_settings(
        tmp_path / "app",
        database_url=f"sqlite+aiosqlite:///{db_path.as_posix()}",
        auto_create_tables=False,
        demo_auto_seed=False,
        scheduler_enabled=False,
    )
    import asyncio

    async def exercise_app() -> None:
        async with running_unsigned_client(settings) as (alice, app):
            alice_data = await register_user(
                alice,
                email="alice@example.test",
                display_name="Alice",
                password="AlicePassw0rd!123",
            )
            alice_id = alice_data["user"]["id"]
            workspaces = (await alice.get("/api/workspaces")).json()
            by_id = {item["id"]: item for item in workspaces}
            assert by_id["ws-legacy"]["role"] == "owner"
            assert by_id["demo-atlas-workspace"]["role"] == "owner"
            assert by_id["demo-atlas-workspace"]["is_demo"] is True
            # Legacy data is visible through local workspace scope.
            note_list = (await alice.get("/api/workspaces/ws-legacy/notes")).json()
            assert note_list == []
            graph = (
                await alice.get("/api/graph", params={"mode": "local", "workspace_id": "ws-legacy"})
            ).json()
            assert "LEGACY_TITLE" in json.dumps(graph, ensure_ascii=False)
            detail = (await alice.get("/api/nodes/node-1", params={"workspace_id": "ws-legacy"})).json()
            assert detail["node"]["title"] == "LEGACY_TITLE"
            assert [source["id"] for source in detail["sources"]] == ["source-legacy"]
            assert "LEGACY_ORPHAN" not in json.dumps(detail, ensure_ascii=False)
            # Legacy NULL collections/edges remain unreachable.
            assert (await alice.delete("/api/collections/coll-null")).status_code == 404
            assert (
                await alice.get("/api/edges/edge-null", params={"workspace_id": "ws-legacy"})
            ).status_code == 404
            assert (
                await alice.get("/api/edges/edge-legacy", params={"workspace_id": "ws-legacy"})
            ).status_code == 200

            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as bob:
                await register_user(
                    bob,
                    email="bob@example.test",
                    display_name="Bob",
                    password="BobPassw0rd!456",
                )
                bob_list = (await bob.get("/api/workspaces")).json()
                assert [item["id"] for item in bob_list] == ["demo-atlas-workspace"]
                assert bob_list[0]["role"] == "viewer"
                assert (await bob.get("/api/workspaces/ws-legacy")).status_code == 404
                assert (
                    await bob.get("/api/graph", params={"mode": "local", "workspace_id": "ws-legacy"})
                ).status_code == 404
                assert (
                    await bob.get("/api/nodes/node-1", params={"workspace_id": "ws-legacy"})
                ).status_code == 404
                assert (await bob.get("/api/nodes/node-1")).status_code == 404

            async with app.state.session_factory() as session:
                members = (
                    await session.scalars(select(WorkspaceMember).where(WorkspaceMember.user_id == alice_id))
                ).all()
                assert {member.workspace_id for member in members} == {
                    "ws-legacy",
                    "demo-atlas-workspace",
                }
                assert all(member.role == "owner" for member in members)
                workspaces_rows = (await session.scalars(select(Workspace))).all()
                assert len(workspaces_rows) == 2

    asyncio.run(exercise_app())

    command.downgrade(cfg, "0004")
    conn = sqlite3.connect(db_path)
    tables_down = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert not ({"users", "sessions", "workspace_members", "instance_state"} & tables_down)
    assert "created_by_user_id" not in {row[1] for row in conn.execute("PRAGMA table_info('crawl_jobs')")}
    assert "created_by_user_id" not in {
        row[1] for row in conn.execute("PRAGMA table_info('crawl_schedules')")
    }
    assert conn.execute("SELECT COUNT(*) FROM workspaces").fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(*) FROM edges").fetchone()[0] == 2
    assert (
        conn.execute("SELECT title FROM workspaces WHERE id='ws-legacy'").fetchone()[0] == "Legacy research"
    )
    conn.close()

    command.upgrade(cfg, "head")
    command.check(cfg)
    conn = sqlite3.connect(db_path)
    assert conn.execute("SELECT COUNT(*) FROM workspaces").fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(*) FROM crawl_jobs WHERE id='job-legacy'").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM crawl_schedules WHERE id='schedule-legacy'").fetchone()[0] == 1
    conn.close()
