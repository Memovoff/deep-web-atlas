from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from alembic.config import Config

from alembic import command

BACKEND_DIR = Path(__file__).resolve().parents[1]
NOW = "2026-12-30 10:00:00"


def alembic_config(db_path: Path, monkeypatch: Any) -> Config:
    monkeypatch.setenv("ALEMBIC_DATABASE_URL", f"sqlite+aiosqlite:///{db_path.as_posix()}")
    return Config(str(BACKEND_DIR / "alembic.ini"))


def insert_node(
    conn: sqlite3.Connection,
    node_id: str,
    *,
    node_type: str = "PAGE",
    canonical_key: str | None = None,
    url: str | None = None,
    title: str = "Node",
    description: str | None = None,
    source_id: str | None = None,
    confidence: float = 1.0,
    status: str = "confirmed",
    is_demo: int = 0,
    meta: dict[str, Any] | None = None,
) -> None:
    conn.execute(
        "INSERT INTO nodes (id,type,canonical_key,url,domain,title,description,source_id,"
        "confidence,verification_status,is_demo,meta,discovered_at,updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            node_id,
            node_type,
            canonical_key or url or f"key:{node_id}",
            url,
            "x.test" if url else None,
            title,
            description,
            source_id,
            confidence,
            status,
            is_demo,
            json.dumps(meta or {}),
            NOW,
            NOW,
        ),
    )


def insert_workspace_node(
    conn: sqlite3.Connection,
    workspace_id: str,
    node_id: str,
    *,
    role: str = "discovered",
    meta: dict[str, Any] | None = None,
) -> None:
    conn.execute(
        "INSERT INTO workspace_nodes (workspace_id,node_id,role,tags,meta,added_at) VALUES (?,?,?,?,?,?)",
        (workspace_id, node_id, role, "[]", json.dumps(meta or {}), NOW),
    )


def insert_source(
    conn: sqlite3.Connection,
    source_id: str,
    workspace_id: str | None,
    node_id: str | None,
    *,
    kind: str = "crawl",
    url: str = "https://x.test/",
) -> None:
    conn.execute(
        "INSERT INTO sources (id,workspace_id,node_id,kind,url,title,status,http_status,"
        "content_type,retrieved_at,meta) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (
            source_id,
            workspace_id,
            node_id,
            kind,
            url,
            "source",
            "retrieved",
            200,
            "text/html",
            NOW,
            "{}",
        ),
    )


def insert_page(
    conn: sqlite3.Connection,
    node_id: str,
    *,
    source_id: str | None = None,
    title: str = "Page",
    description: str | None = "Description",
    text: str = "Text",
    content_hash: str | None = None,
    fetched_at: str = NOW,
    meta: dict[str, Any] | None = None,
    canonical_url: str | None = None,
    etag: str | None = "etag",
    last_modified: str | None = "Wed, 30 Dec 2026 10:00:00 GMT",
    url: str | None = None,
) -> None:
    actual_url = url or f"https://x.test/{node_id}"
    conn.execute(
        "INSERT INTO pages (node_id,source_id,requested_url,final_url,canonical_url,http_status,"
        "content_type,title,description,language,text_excerpt,content_hash,word_count,"
        "outlinks_count,fetched_at,etag,last_modified,meta) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            node_id,
            source_id,
            actual_url,
            actual_url,
            canonical_url,
            200,
            "text/html; charset=utf-8",
            title,
            description,
            "ru",
            text,
            content_hash or f"hash-{node_id}",
            12,
            3,
            fetched_at,
            etag,
            last_modified,
            json.dumps(meta or {}),
        ),
    )


def page_rows(conn: sqlite3.Connection) -> dict[tuple[str, str], dict[str, Any]]:
    conn.row_factory = sqlite3.Row
    rows = conn.execute("SELECT * FROM pages").fetchall()
    result: dict[tuple[str, str], dict[str, Any]] = {}
    for row in rows:
        data = dict(row)
        result[(data["workspace_id"], data["node_id"])] = data
    return result


def test_migration_0002_migrates_attributable_pages_and_archives_ambiguous_ones(
    tmp_path: Path, monkeypatch: Any
) -> None:
    db_path = tmp_path / "legacy.db"
    cfg = alembic_config(db_path, monkeypatch)
    command.upgrade(cfg, "0001")

    conn = sqlite3.connect(db_path)
    # Workspaces: A, B and demo.
    for ws_id, title, is_demo in (
        ("ws-a", "A", 0),
        ("ws-b", "B", 0),
        ("demo-atlas-workspace", "Demo", 1),
    ):
        conn.execute(
            "INSERT INTO workspaces (id,title,query,description,seed_url,status,is_demo,tags,"
            "created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (ws_id, title, None, None, None, "active", is_demo, "[]", NOW, NOW),
        )

    # Sources referenced by pages/nodes.
    insert_source(conn, "src-a", "ws-a", "page-a")
    insert_source(conn, "src-b", "ws-b", "page-b")
    insert_source(conn, "src-b5", "ws-b", "page-node-source")
    insert_source(conn, "src-conflict-a", "ws-a", "page-conflict")
    insert_source(conn, "src-conflict-b", "ws-b", "page-conflict")
    insert_source(conn, "src-demo", "demo-atlas-workspace", "page-demo")
    insert_source(conn, "src-null-ws", None, "page-null-source")

    # 1. Page A attributed by Page.source_id + Node.source_id.
    insert_node(
        conn,
        "page-a",
        url="https://x.test/a",
        title="OLD NODE A",
        description="OLD NODE DESC A",
        source_id="src-a",
        meta={"crawled": True, "site_name": "Site A"},
    )
    # 2. Page B attributed by source.
    insert_node(
        conn,
        "page-b",
        url="https://x.test/b",
        title="OLD NODE B",
        description="OLD NODE DESC B",
        source_id="src-b",
        meta={"crawled": True},
    )
    # 3. No source at all with multiple memberships -> page and node mutable archived.
    insert_node(
        conn,
        "page-legacy",
        url="https://x.test/legacy",
        title="LEGACY NODE",
        description="LEGACY NODE DESC",
        source_id=None,
        meta={"crawled": True, "site_name": "Legacy"},
    )
    # 4. Page.source_id (B) conflicts with Node.source_id (A) -> legacy.
    insert_node(
        conn,
        "page-conflict",
        url="https://x.test/conflict",
        title="CONFLICT NODE",
        description="CONFLICT NODE DESC",
        source_id="src-conflict-a",
        meta={"crawled": True},
    )
    # 5. Page.source_id is null, Node.source_id is valid -> attributed to B.
    insert_node(
        conn,
        "page-node-source",
        url="https://x.test/node-source",
        title="NODE SOURCE B",
        description="NODE SOURCE DESC",
        source_id="src-b5",
        meta={"crawled": True},
    )
    # 6. Dangling source reference -> legacy.
    insert_node(
        conn,
        "page-invalid",
        url="https://x.test/invalid",
        title="INVALID NODE",
        description="INVALID DESC",
        source_id="missing-source",
        meta={"crawled": True},
    )
    # 7. Source exists but has no workspace -> legacy.
    insert_node(
        conn,
        "page-null-source",
        url="https://x.test/null-source",
        title="NULL SOURCE NODE",
        source_id="src-null-ws",
        meta={},
    )
    # 8. Demo page: old demo code did not set Page.source_id, only Node.source_id.
    insert_node(
        conn,
        "page-demo",
        url="https://demo-searx.example/page",
        title="DEMO NODE",
        description="DEMO DESC",
        source_id="src-demo",
        is_demo=1,
        meta={"demo": True},
    )
    # 9. Shared semantic node with two memberships and no source -> ambiguous.
    insert_node(
        conn,
        "topic-shared",
        node_type="TOPIC",
        canonical_key="topic:shared",
        title="Shared Topic",
        description="SHARED TOPIC DESC",
        source_id=None,
        meta={"manual": True},
    )
    # 10. Single-membership domain node -> context copied to its workspace.
    insert_node(
        conn,
        "domain-a",
        node_type="DOMAIN",
        canonical_key="domain:a.test",
        url="https://a.test/",
        title="a.test",
        description="Domain A description",
        source_id=None,
        meta={"kind": "domain_node"},
    )

    insert_workspace_node(conn, "ws-a", "page-a", role="seed")
    # B also attached page-a (must not receive A's title/description/meta).
    insert_workspace_node(conn, "ws-b", "page-a", role="saved")
    insert_workspace_node(conn, "ws-b", "page-b", role="seed")
    insert_workspace_node(conn, "ws-a", "page-legacy")
    insert_workspace_node(conn, "ws-b", "page-legacy")
    insert_workspace_node(conn, "ws-a", "page-conflict")
    insert_workspace_node(conn, "ws-b", "page-conflict")
    insert_workspace_node(conn, "ws-b", "page-node-source")
    insert_workspace_node(conn, "ws-a", "page-invalid")
    insert_workspace_node(conn, "ws-b", "page-null-source")
    insert_workspace_node(conn, "demo-atlas-workspace", "page-demo", role="seed", meta={"demo": True})
    insert_workspace_node(conn, "ws-a", "topic-shared")
    insert_workspace_node(conn, "ws-b", "topic-shared")
    insert_workspace_node(conn, "ws-a", "domain-a")

    insert_page(
        conn,
        "page-a",
        source_id="src-a",
        title="PAGE TITLE A",
        description="PAGE DESC A",
        text="PAGE TEXT A",
        content_hash="hash-a",
        canonical_url="https://x.test/a",
        meta={"duplicate_of": None, "site_name": "Site A", "author": "Author A"},
        etag="A-etag",
        last_modified="LM-A",
    )
    insert_page(
        conn,
        "page-b",
        source_id="src-b",
        title="PAGE TITLE B",
        description="PAGE DESC B",
        text="PAGE TEXT B",
        content_hash="hash-b",
        meta={"duplicate_of": "page-a"},
        etag="B-etag",
        last_modified="LM-B",
    )
    insert_page(
        conn,
        "page-legacy",
        source_id=None,
        title="LEGACY PAGE TITLE",
        description="LEGACY PAGE DESC",
        text="LEGACY PAGE TEXT",
        meta={"crawled": True},
    )
    insert_page(
        conn,
        "page-conflict",
        source_id="src-conflict-b",
        title="CONFLICT PAGE TITLE",
        text="CONFLICT PAGE TEXT",
    )
    insert_page(
        conn,
        "page-node-source",
        source_id=None,
        title="NODE SOURCE PAGE",
        text="NODE SOURCE PAGE TEXT",
    )
    insert_page(
        conn,
        "page-invalid",
        source_id="missing-source",
        title="INVALID PAGE",
        text="INVALID PAGE TEXT",
    )
    insert_page(
        conn,
        "page-null-source",
        source_id="src-null-ws",
        title="NULL SOURCE PAGE",
        text="NULL SOURCE PAGE TEXT",
    )
    insert_page(
        conn,
        "page-demo",
        source_id=None,
        title="DEMO PAGE",
        description="DEMO PAGE DESC",
        text="DEMO PAGE TEXT",
        meta={"demo": True},
        url="https://demo-searx.example/page",
    )

    # Existing edges, notes and collections must survive untouched.
    conn.execute(
        "INSERT INTO edges (id,from_node_id,to_node_id,type,evidence_url,evidence_snippet,"
        "detection_method,discovered_at,confidence,status,workspace_id,meta) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            "edge-a",
            "page-a",
            "domain-a",
            "SAME_DOMAIN",
            "https://x.test/a",
            "domain",
            "structural",
            NOW,
            1.0,
            "confirmed",
            "ws-a",
            "{}",
        ),
    )
    conn.execute(
        "INSERT INTO edges (id,from_node_id,to_node_id,type,evidence_url,evidence_snippet,"
        "detection_method,discovered_at,confidence,status,workspace_id,meta) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            "edge-b",
            "page-b",
            "domain-a",
            "SAME_DOMAIN",
            "https://x.test/b",
            "domain",
            "structural",
            NOW,
            1.0,
            "confirmed",
            "ws-b",
            "{}",
        ),
    )
    conn.execute(
        "INSERT INTO notes (id,workspace_id,node_id,body,created_at,updated_at) VALUES (?,?,?,?,?,?)",
        ("note-a", "ws-a", "page-a", "Note A", NOW, NOW),
    )
    conn.execute(
        "INSERT INTO collections (id,workspace_id,name,description,is_default,created_at,updated_at) "
        "VALUES (?,?,?,?,?,?,?)",
        ("col-a", "ws-a", "Favorites A", None, 1, NOW, NOW),
    )
    conn.execute(
        "INSERT INTO collection_items (collection_id,node_id,note,added_at) VALUES (?,?,?,?)",
        ("col-a", "page-a", "saved", NOW),
    )
    conn.commit()
    conn.close()

    command.upgrade(cfg, "head")
    command.check(cfg)

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    # Schema: composite PK, FKs, indexes, legacy tables.
    page_columns = {row["name"]: row for row in conn.execute("PRAGMA table_info('pages')")}
    assert "workspace_id" in page_columns
    assert page_columns["workspace_id"]["pk"] == 1 and page_columns["node_id"]["pk"] == 2
    fk_targets = {
        (row["table"], row["from"], row["on_delete"])
        for row in conn.execute("PRAGMA foreign_key_list('pages')")
    }
    assert ("workspaces", "workspace_id", "CASCADE") in fk_targets
    assert ("nodes", "node_id", "CASCADE") in fk_targets
    index_names = {row["name"] for row in conn.execute("PRAGMA index_list('pages')")}
    assert {
        "ix_pages_node_id",
        "ix_pages_workspace_content_hash",
        "ix_pages_workspace_fetched_at",
    } <= index_names
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"legacy_pages", "legacy_node_snapshots"} <= tables

    pages = page_rows(conn)
    assert set(pages) == {
        ("ws-a", "page-a"),
        ("ws-b", "page-b"),
        ("ws-b", "page-node-source"),
        ("demo-atlas-workspace", "page-demo"),
    }
    assert ("ws-b", "page-a") not in pages  # no false attribution/copying
    page_a = pages[("ws-a", "page-a")]
    assert page_a["title"] == "PAGE TITLE A"
    assert page_a["description"] == "PAGE DESC A"
    assert page_a["text_excerpt"] == "PAGE TEXT A"
    assert page_a["content_hash"] == "hash-a"
    assert page_a["source_id"] == "src-a"
    assert page_a["http_status"] == 200
    assert page_a["language"] == "ru"
    assert page_a["etag"] == "A-etag"
    assert page_a["last_modified"] == "LM-A"
    assert page_a["canonical_url"] == "https://x.test/a"
    assert json.loads(page_a["meta"])["site_name"] == "Site A"
    page_b = pages[("ws-b", "page-b")]
    assert page_b["title"] == "PAGE TITLE B"
    assert json.loads(page_b["meta"])["duplicate_of"] == "page-a"
    assert pages[("ws-b", "page-node-source")]["title"] == "NODE SOURCE PAGE"
    assert pages[("ws-b", "page-node-source")]["source_id"] == "src-b5"
    demo_page = pages[("demo-atlas-workspace", "page-demo")]
    assert demo_page["title"] == "DEMO PAGE"
    assert demo_page["source_id"] == "src-demo"

    legacy = {row["node_id"]: dict(row) for row in conn.execute("SELECT * FROM legacy_pages").fetchall()}
    assert set(legacy) == {"page-legacy", "page-conflict", "page-invalid", "page-null-source"}
    assert legacy["page-legacy"]["legacy_reason"] == "no_source"
    assert legacy["page-legacy"]["text_excerpt"] == "LEGACY PAGE TEXT"
    assert legacy["page-conflict"]["legacy_reason"] == "source_conflict"
    assert legacy["page-invalid"]["legacy_reason"] == "source_unresolved"
    assert legacy["page-null-source"]["legacy_reason"] == "source_unresolved"

    snapshots = {
        row["node_id"]: dict(row) for row in conn.execute("SELECT * FROM legacy_node_snapshots").fetchall()
    }
    assert set(snapshots) == {
        "page-legacy",
        "page-conflict",
        "page-invalid",
        "page-null-source",
        "topic-shared",
    }
    assert snapshots["page-legacy"]["description"] == "LEGACY NODE DESC"
    assert snapshots["topic-shared"]["description"] == "SHARED TOPIC DESC"
    assert "page-a" not in snapshots and "page-b" not in snapshots

    # Workspace context rows.
    ws_rows = {
        (row["workspace_id"], row["node_id"]): dict(row)
        for row in conn.execute("SELECT * FROM workspace_nodes").fetchall()
    }
    a_ctx = ws_rows[("ws-a", "page-a")]
    assert a_ctx["title"] == "PAGE TITLE A"
    assert a_ctx["description"] == "PAGE DESC A"
    assert a_ctx["source_id"] == "src-a"
    assert a_ctx["confidence"] == 1.0
    assert a_ctx["verification_status"] == "confirmed"
    # B's attached membership of page-a must not receive A's page context.
    b_attached = ws_rows[("ws-b", "page-a")]
    assert b_attached["title"] is None
    assert b_attached["description"] is None
    assert b_attached["source_id"] is None
    assert b_attached["verification_status"] == "unverified"
    assert json.loads(b_attached["meta"]).get("crawled") is False
    # Legacy/ambiguous page memberships receive no content.
    for ws_id in ("ws-a", "ws-b"):
        legacy_ctx = ws_rows[(ws_id, "page-legacy")]
        assert legacy_ctx["title"] is None and legacy_ctx["description"] is None
        conflict_ctx = ws_rows[(ws_id, "page-conflict")]
        assert conflict_ctx["title"] is None and conflict_ctx["description"] is None
        topic_ctx = ws_rows[(ws_id, "topic-shared")]
        assert topic_ctx["description"] is None
    b_node_source = ws_rows[("ws-b", "page-node-source")]
    assert b_node_source["title"] == "NODE SOURCE PAGE"
    assert b_node_source["source_id"] == "src-b5"
    domain_ctx = ws_rows[("ws-a", "domain-a")]
    assert domain_ctx["description"] == "Domain A description"
    assert json.loads(domain_ctx["meta"]).get("kind") == "domain_node"
    demo_ctx = ws_rows[("demo-atlas-workspace", "page-demo")]
    assert demo_ctx["title"] == "DEMO PAGE"
    assert demo_ctx["description"] == "DEMO PAGE DESC"
    assert demo_ctx["source_id"] == "src-demo"

    # Global nodes are reset to identity-only values.
    nodes = {row["id"]: dict(row) for row in conn.execute("SELECT * FROM nodes").fetchall()}
    assert nodes["page-a"]["title"] == "https://x.test/a"
    assert nodes["page-a"]["description"] is None
    assert nodes["page-a"]["source_id"] is None
    assert json.loads(nodes["page-a"]["meta"]) == {}
    assert nodes["page-a"]["confidence"] == 0.6
    assert nodes["page-a"]["verification_status"] == "unverified"
    assert nodes["page-b"]["title"] == "https://x.test/b"
    assert nodes["topic-shared"]["title"] == "Shared Topic"  # canonical identity kept
    assert nodes["topic-shared"]["description"] is None
    assert nodes["topic-shared"]["source_id"] is None
    assert json.loads(nodes["topic-shared"]["meta"]) == {}
    assert nodes["domain-a"]["description"] is None
    demo_node = nodes["page-demo"]
    assert demo_node["title"] == "https://demo-searx.example/page"
    assert json.loads(demo_node["meta"]) == {"demo": True}

    # Existing data is preserved.
    assert conn.execute("SELECT COUNT(*) FROM edges").fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(*) FROM notes").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM collections").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM collection_items").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM sources").fetchone()[0] == 7
    assert conn.execute("SELECT COUNT(*) FROM nodes").fetchone()[0] == 10
    conn.close()

    # Downgrade to 0001 restores the old schema/data; re-upgrade isolates again.
    command.downgrade(cfg, "0001")
    conn = sqlite3.connect(db_path)
    old_columns = {row[1] for row in conn.execute("PRAGMA table_info('pages')")}
    assert "workspace_id" not in old_columns
    old_pages = {row[0]: row for row in conn.execute("SELECT * FROM pages").fetchall()}
    assert len(old_pages) == 8
    tables_after_downgrade = {
        row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    assert "legacy_pages" not in tables_after_downgrade
    assert "legacy_node_snapshots" not in tables_after_downgrade
    ws_cols = {row[1] for row in conn.execute("PRAGMA table_info('workspace_nodes')")}
    assert "title" not in ws_cols and "source_id" not in ws_cols
    conn.close()

    command.upgrade(cfg, "head")
    command.check(cfg)
    conn = sqlite3.connect(db_path)
    pages_after = page_rows(conn)
    assert set(pages_after) == {
        ("ws-a", "page-a"),
        ("ws-b", "page-b"),
        ("ws-b", "page-node-source"),
        ("demo-atlas-workspace", "page-demo"),
    }
    legacy_after = {
        row["node_id"]: row["legacy_reason"]
        for row in conn.execute("SELECT node_id, legacy_reason FROM legacy_pages").fetchall()
    }
    assert set(legacy_after) == {"page-legacy", "page-conflict", "page-invalid", "page-null-source"}
    snapshots_after = {row[0] for row in conn.execute("SELECT node_id FROM legacy_node_snapshots").fetchall()}
    assert {"page-legacy", "page-conflict", "page-invalid", "topic-shared"} <= snapshots_after

    # Deleting workspace A cascades its pages/memberships/edges/sources, keeps B
    # and keeps shared global nodes.
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("DELETE FROM workspaces WHERE id='ws-a'")
    conn.commit()
    assert conn.execute("SELECT COUNT(*) FROM pages WHERE workspace_id='ws-a'").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM pages WHERE workspace_id='ws-b'").fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(*) FROM workspace_nodes WHERE workspace_id='ws-a'").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM workspace_nodes WHERE workspace_id='ws-b'").fetchone()[0] >= 5
    assert conn.execute("SELECT COUNT(*) FROM edges WHERE workspace_id='ws-a'").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM edges WHERE workspace_id='ws-b'").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM sources WHERE workspace_id='ws-a'").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM nodes").fetchone()[0] == 10
    # Composite PK rejects a duplicate page for the same workspace+node.
    try:
        conn.execute(
            "INSERT INTO pages (workspace_id,node_id,requested_url,final_url,title,text_excerpt,"
            "content_hash,word_count,outlinks_count,fetched_at,meta) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            ("ws-b", "page-b", "https://x.test/b", "https://x.test/b", "DUP", "", "h", 0, 0, NOW, "{}"),
        )
        raise AssertionError("duplicate (workspace_id, node_id) page was accepted")
    except sqlite3.IntegrityError:
        pass
    conn.close()


def test_migration_0002_roundtrip_preserves_multiple_workspace_pages(
    tmp_path: Path, monkeypatch: Any
) -> None:
    db_path = tmp_path / "multi.db"
    cfg = alembic_config(db_path, monkeypatch)
    command.upgrade(cfg, "head")

    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA foreign_keys=ON")
    for ws_id, title in (("ws-a", "A"), ("ws-b", "B")):
        conn.execute(
            "INSERT INTO workspaces (id,title,status,is_demo,tags,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (ws_id, title, "active", 0, "[]", NOW, NOW),
        )
    insert_node(
        conn,
        "shared-page",
        url="https://x.test/shared",
        title="https://x.test/shared",
        source_id="src-a",
    )
    insert_source(conn, "src-a", "ws-a", "shared-page")
    insert_source(conn, "src-b", "ws-b", "shared-page")
    for ws_id, src_id, role in (("ws-a", "src-a", "seed"), ("ws-b", "src-b", "seed")):
        conn.execute(
            "INSERT INTO workspace_nodes (workspace_id,node_id,role,title,description,source_id,"
            "confidence,verification_status,tags,meta,added_at,updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                ws_id,
                "shared-page",
                role,
                f"TITLE {ws_id}",
                f"DESC {ws_id}",
                src_id,
                1.0,
                "confirmed",
                "[]",
                "{}",
                NOW,
                NOW,
            ),
        )
        conn.execute(
            "INSERT INTO pages (workspace_id,node_id,source_id,requested_url,final_url,title,"
            "description,language,text_excerpt,content_hash,word_count,outlinks_count,fetched_at,meta) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                ws_id,
                "shared-page",
                src_id,
                "https://x.test/shared",
                "https://x.test/shared",
                f"TITLE {ws_id}",
                f"DESC {ws_id}",
                "ru",
                f"CONTENT {ws_id}",
                f"hash-{ws_id}",
                2,
                0,
                "2026-12-30 11:00:00" if ws_id == "ws-b" else NOW,
                json.dumps({"workspace_marker": ws_id}),
            ),
        )
    conn.commit()
    conn.close()

    command.downgrade(cfg, "0001")
    conn = sqlite3.connect(db_path)
    old_pages = conn.execute("SELECT node_id,title,meta FROM pages").fetchall()
    assert len(old_pages) == 1
    old_meta = json.loads(old_pages[0][2])
    assert "_atlas_downgrade_0002" in old_meta
    assert [p["workspace_id"] for p in old_meta["_atlas_downgrade_0002"]["extra_pages"]] == ["ws-a"]
    conn.close()

    command.upgrade(cfg, "head")
    conn = sqlite3.connect(db_path)
    pages = page_rows(conn)
    assert set(pages) == {("ws-a", "shared-page"), ("ws-b", "shared-page")}
    assert pages[("ws-a", "shared-page")]["text_excerpt"] == "CONTENT ws-a"
    assert pages[("ws-b", "shared-page")]["text_excerpt"] == "CONTENT ws-b"
    conn.close()
