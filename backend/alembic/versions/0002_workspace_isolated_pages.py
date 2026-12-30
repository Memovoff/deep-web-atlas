"""workspace-isolated pages and node context

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-30 14:00:00.000000

Data migration policy (0.1.0 -> 0.1.1):
- Old `pages` rows become workspace-scoped rows only when their origin is proven
  by Source rows referenced from Page.source_id / Node.source_id. All explicit
  references must agree; invalid, dangling, missing or conflicting references are
  archived in `legacy_pages` instead of being copied into arbitrary workspaces.
- Old mutable Node fields (title/description/source_id/meta) are copied into
  WorkspaceNode context only when their owner workspace is unambiguous. Ambiguous
  snapshots are preserved in `legacy_node_snapshots`; global Node fields are reset
  to identity-only values.
- Both SQLite and PostgreSQL are supported via Alembic operations/reflected typed
  tables (no dialect-specific SQL is used).
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa

from alembic import op

revision: str = "0002"
down_revision: str | Sequence[str] | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

DOWNGRADE_META_KEY = "_atlas_downgrade_0002"


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _as_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    if isinstance(value, (bytes, str)) and value:
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _as_dt(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value.replace(tzinfo=None) if value.tzinfo else value
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).replace(tzinfo=None)
        except ValueError:
            pass
    return _utcnow()


def _serialize_page(row: dict[str, Any]) -> dict[str, Any]:
    data = dict(row)
    for key in ("fetched_at", "archived_at"):
        if isinstance(data.get(key), datetime):
            data[key] = data[key].isoformat()
    data["meta"] = _as_dict(data.get("meta"))
    return data


def _deserialize_page(row: dict[str, Any]) -> dict[str, Any]:
    data = dict(row)
    data["fetched_at"] = _as_dt(data.get("fetched_at"))
    if "archived_at" in data:
        data["archived_at"] = _as_dt(data.get("archived_at"))
    data["meta"] = _as_dict(data.get("meta"))
    return data


def _reflect(bind: sa.Connection, name: str) -> sa.Table:
    return sa.Table(name, sa.MetaData(), autoload_with=bind)


def _create_legacy_tables() -> None:
    op.create_table(
        "legacy_pages",
        sa.Column("node_id", sa.String(length=36), nullable=False),
        sa.Column("source_id", sa.String(length=36), nullable=True),
        sa.Column("requested_url", sa.String(length=2048), nullable=False),
        sa.Column("final_url", sa.String(length=2048), nullable=False),
        sa.Column("canonical_url", sa.String(length=2048), nullable=True),
        sa.Column("http_status", sa.Integer(), nullable=True),
        sa.Column("content_type", sa.String(length=120), nullable=True),
        sa.Column("title", sa.String(length=500), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("language", sa.String(length=24), nullable=True),
        sa.Column("text_excerpt", sa.Text(), nullable=True),
        sa.Column("content_hash", sa.String(length=64), nullable=True),
        sa.Column("word_count", sa.Integer(), nullable=False),
        sa.Column("outlinks_count", sa.Integer(), nullable=False),
        sa.Column("fetched_at", sa.DateTime(), nullable=False),
        sa.Column("etag", sa.String(length=300), nullable=True),
        sa.Column("last_modified", sa.String(length=120), nullable=True),
        sa.Column("meta", sa.JSON(), nullable=False),
        sa.Column("legacy_reason", sa.String(length=64), nullable=False),
        sa.Column("archived_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("node_id"),
    )
    op.create_table(
        "legacy_node_snapshots",
        sa.Column("node_id", sa.String(length=36), nullable=False),
        sa.Column("title", sa.String(length=500), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("source_id", sa.String(length=36), nullable=True),
        sa.Column("meta", sa.JSON(), nullable=False),
        sa.Column("legacy_reason", sa.String(length=64), nullable=False),
        sa.Column("archived_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("node_id"),
    )


def _create_new_pages_table() -> None:
    op.create_table(
        "pages",
        sa.Column("workspace_id", sa.String(length=36), nullable=False),
        sa.Column("node_id", sa.String(length=36), nullable=False),
        sa.Column("source_id", sa.String(length=36), nullable=True),
        sa.Column("requested_url", sa.String(length=2048), nullable=False),
        sa.Column("final_url", sa.String(length=2048), nullable=False),
        sa.Column("canonical_url", sa.String(length=2048), nullable=True),
        sa.Column("http_status", sa.Integer(), nullable=True),
        sa.Column("content_type", sa.String(length=120), nullable=True),
        sa.Column("title", sa.String(length=500), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("language", sa.String(length=24), nullable=True),
        sa.Column("text_excerpt", sa.Text(), nullable=True),
        sa.Column("content_hash", sa.String(length=64), nullable=True),
        sa.Column("word_count", sa.Integer(), nullable=False),
        sa.Column("outlinks_count", sa.Integer(), nullable=False),
        sa.Column("fetched_at", sa.DateTime(), nullable=False),
        sa.Column("etag", sa.String(length=300), nullable=True),
        sa.Column("last_modified", sa.String(length=120), nullable=True),
        sa.Column("meta", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["node_id"], ["nodes.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("workspace_id", "node_id"),
    )
    op.create_index("ix_pages_node_id", "pages", ["node_id"], unique=False)
    op.create_index(
        "ix_pages_workspace_content_hash",
        "pages",
        ["workspace_id", "content_hash"],
        unique=False,
    )
    op.create_index(
        "ix_pages_workspace_fetched_at",
        "pages",
        ["workspace_id", "fetched_at"],
        unique=False,
    )


def _load_state(bind: sa.Connection) -> dict[str, Any]:
    old_pages_tbl = _reflect(bind, "pages")
    nodes_tbl = _reflect(bind, "nodes")
    sources_tbl = _reflect(bind, "sources")
    workspaces_tbl = _reflect(bind, "workspaces")
    wn_tbl = _reflect(bind, "workspace_nodes")
    state = {
        "pages_tbl": old_pages_tbl,
        "nodes_tbl": nodes_tbl,
        "sources_tbl": sources_tbl,
        "workspaces_tbl": workspaces_tbl,
        "wn_tbl": wn_tbl,
        "pages": [dict(row._mapping) for row in bind.execute(sa.select(old_pages_tbl)).all()],
        "nodes": {
            row["id"]: dict(row)
            for row in (dict(r._mapping) for r in bind.execute(sa.select(nodes_tbl)).all())
        },
        "sources": {
            row["id"]: dict(row)
            for row in (dict(r._mapping) for r in bind.execute(sa.select(sources_tbl)).all())
        },
        "workspaces": {row for row in bind.execute(sa.select(workspaces_tbl.c.id)).scalars().all()},
        "ws_nodes": {
            (row["workspace_id"], row["node_id"]): dict(row)
            for row in (dict(r._mapping) for r in bind.execute(sa.select(wn_tbl)).all())
        },
    }
    return state


def _source_workspace(state: dict[str, Any], source_id: str | None, node_id: str) -> tuple[str | None, str]:
    if source_id is None:
        return None, "none"
    source = state["sources"].get(source_id)
    if source is None:
        return None, "unresolved"
    if source.get("node_id") not in (None, node_id):
        return None, "unresolved"
    workspace_id = source.get("workspace_id")
    if not workspace_id or workspace_id not in state["workspaces"]:
        return None, "unresolved"
    return workspace_id, "ok"


def _attribute_page(state: dict[str, Any], page: dict[str, Any]) -> tuple[str | None, str | None]:
    node_id = page["node_id"]
    node = state["nodes"].get(node_id)
    if node is None:
        return None, "node_missing"
    refs: set[str] = set()
    unresolved = False
    for source_id in (page.get("source_id"), node.get("source_id")):
        if source_id is None:
            continue
        workspace_id, status = _source_workspace(state, source_id, node_id)
        if status == "ok" and workspace_id is not None:
            refs.add(workspace_id)
        else:
            unresolved = True
    if unresolved:
        return None, "source_unresolved"
    if not refs:
        return None, "no_source"
    if len(refs) > 1:
        return None, "source_conflict"
    return next(iter(refs)), None


def _node_mutable_owner(
    state: dict[str, Any],
    node_id: str,
    page_workspaces: set[str],
    has_legacy_page: bool,
) -> tuple[str | None, str | None]:
    node = state["nodes"][node_id]
    node_type = node["type"]
    memberships = [ws for (ws, nid) in state["ws_nodes"] if nid == node_id]
    node_source = node.get("source_id")
    if node_source is not None:
        workspace_id, status = _source_workspace(state, node_source, node_id)
        if status != "ok" or workspace_id is None:
            return None, "source_unresolved"
        if workspace_id not in memberships:
            return None, "membership_missing"
        if node_type == "PAGE" and (page_workspaces or has_legacy_page):
            if workspace_id not in page_workspaces:
                return None, "page_owner_conflict"
        return workspace_id, None
    if node_type == "PAGE" and (page_workspaces or has_legacy_page):
        if len(page_workspaces) == 1 and len(memberships) == 1:
            only_page_ws = next(iter(page_workspaces))
            if only_page_ws == memberships[0]:
                return only_page_ws, None
        return None, "ambiguous_page_owner"
    if len(memberships) == 1:
        return memberships[0], None
    if not memberships:
        return None, "no_membership"
    return None, "ambiguous_membership"


def _mutable_fields_present(node: dict[str, Any]) -> bool:
    meta = _as_dict(node.get("meta"))
    if node.get("description") or node.get("source_id") or meta:
        return True
    if node.get("type") == "PAGE":
        neutral = node.get("url") or node.get("canonical_key") or ""
        return bool(node.get("title")) and node.get("title") != neutral
    return False


def _build_migration_plan(state: dict[str, Any]) -> dict[str, Any]:
    now = _utcnow()
    forced_active: list[dict[str, Any]] = []
    forced_legacy: list[dict[str, Any]] = []
    normal_pages: list[dict[str, Any]] = []

    for raw_page in state["pages"]:
        page = dict(raw_page)
        meta = _as_dict(page.get("meta"))
        marker = meta.pop(DOWNGRADE_META_KEY, None)
        page["meta"] = meta
        if isinstance(marker, dict):
            for extra in marker.get("extra_pages") or []:
                if isinstance(extra, dict):
                    forced_active.append(_deserialize_page(extra))
            for extra in marker.get("legacy_pages") or []:
                if isinstance(extra, dict):
                    forced_legacy.append(_deserialize_page(extra))
        normal_pages.append(page)

    active_by_key: dict[tuple[str, str], dict[str, Any]] = {}
    legacy_rows: list[dict[str, Any]] = []
    page_workspaces_by_node: dict[str, set[str]] = {}

    def add_active(page: dict[str, Any], workspace_id: str, source_id: str | None) -> None:
        node_id = page["node_id"]
        if node_id not in state["nodes"] or workspace_id not in state["workspaces"]:
            legacy_rows.append(
                {
                    **{
                        k: page[k]
                        for k in (
                            "node_id",
                            "requested_url",
                            "final_url",
                            "canonical_url",
                            "http_status",
                            "content_type",
                            "title",
                            "description",
                            "language",
                            "text_excerpt",
                            "content_hash",
                            "word_count",
                            "outlinks_count",
                            "etag",
                            "last_modified",
                        )
                    },
                    "source_id": page.get("source_id"),
                    "fetched_at": _as_dt(page.get("fetched_at")),
                    "meta": _as_dict(page.get("meta")),
                    "legacy_reason": "forced_owner_missing",
                    "archived_at": now,
                }
            )
            return
        key = (workspace_id, node_id)
        existing = active_by_key.get(key)
        if existing is not None:
            # Preserve the freshest row; keep the other one as legacy archive.
            old_dt = _as_dt(existing.get("fetched_at"))
            new_dt = _as_dt(page.get("fetched_at"))
            if new_dt < old_dt:
                loser, winner = page, existing
            else:
                loser, winner = existing, page
            active_by_key[key] = winner
            legacy_rows.append(
                {
                    **{
                        k: loser.get(k)
                        for k in (
                            "node_id",
                            "requested_url",
                            "final_url",
                            "canonical_url",
                            "http_status",
                            "content_type",
                            "title",
                            "description",
                            "language",
                            "text_excerpt",
                            "content_hash",
                            "word_count",
                            "outlinks_count",
                            "etag",
                            "last_modified",
                        )
                    },
                    "source_id": loser.get("source_id"),
                    "fetched_at": _as_dt(loser.get("fetched_at")),
                    "meta": _as_dict(loser.get("meta")),
                    "legacy_reason": "duplicate_workspace_node",
                    "archived_at": now,
                }
            )
            return
        clean = {k: v for k, v in page.items() if k != "workspace_id"}
        clean["source_id"] = source_id
        clean["meta"] = _as_dict(clean.get("meta"))
        clean["fetched_at"] = _as_dt(clean.get("fetched_at"))
        clean["workspace_id"] = workspace_id
        active_by_key[key] = clean
        page_workspaces_by_node.setdefault(node_id, set()).add(workspace_id)

    for page in normal_pages:
        workspace_id, reason = _attribute_page(state, page)
        if workspace_id is None:
            node = state["nodes"].get(page["node_id"], {})
            legacy_rows.append(
                {
                    **{
                        k: page.get(k)
                        for k in (
                            "node_id",
                            "requested_url",
                            "final_url",
                            "canonical_url",
                            "http_status",
                            "content_type",
                            "title",
                            "description",
                            "language",
                            "text_excerpt",
                            "content_hash",
                            "word_count",
                            "outlinks_count",
                            "etag",
                            "last_modified",
                        )
                    },
                    "source_id": page.get("source_id") or node.get("source_id"),
                    "fetched_at": _as_dt(page.get("fetched_at")),
                    "meta": _as_dict(page.get("meta")),
                    "legacy_reason": reason or "unattributed",
                    "archived_at": now,
                }
            )
            continue
        node = state["nodes"].get(page["node_id"], {})
        source_id = page.get("source_id")
        resolved, status = _source_workspace(state, source_id, page["node_id"])
        if status != "ok" or resolved != workspace_id:
            node_workspace, node_status = _source_workspace(state, node.get("source_id"), page["node_id"])
            source_id = (
                node.get("source_id") if node_status == "ok" and node_workspace == workspace_id else None
            )
        add_active(page, workspace_id, source_id)

    for page in forced_active:
        workspace_id = page.get("workspace_id")
        if not workspace_id:
            legacy_rows.append(
                {
                    **{
                        k: page.get(k)
                        for k in (
                            "node_id",
                            "requested_url",
                            "final_url",
                            "canonical_url",
                            "http_status",
                            "content_type",
                            "title",
                            "description",
                            "language",
                            "text_excerpt",
                            "content_hash",
                            "word_count",
                            "outlinks_count",
                            "etag",
                            "last_modified",
                        )
                    },
                    "source_id": page.get("source_id"),
                    "fetched_at": _as_dt(page.get("fetched_at")),
                    "meta": _as_dict(page.get("meta")),
                    "legacy_reason": "forced_workspace_missing",
                    "archived_at": now,
                }
            )
            continue
        resolved, status = _source_workspace(state, page.get("source_id"), page["node_id"])
        source_id = page.get("source_id") if status == "ok" and resolved == workspace_id else None
        add_active(page, workspace_id, source_id)

    for page in forced_legacy:
        legacy_rows.append(
            {
                **{
                    k: page.get(k)
                    for k in (
                        "node_id",
                        "requested_url",
                        "final_url",
                        "canonical_url",
                        "http_status",
                        "content_type",
                        "title",
                        "description",
                        "language",
                        "text_excerpt",
                        "content_hash",
                        "word_count",
                        "outlinks_count",
                        "etag",
                        "last_modified",
                        "legacy_reason",
                    )
                },
                "source_id": page.get("source_id"),
                "fetched_at": _as_dt(page.get("fetched_at")),
                "meta": _as_dict(page.get("meta")),
                "legacy_reason": page.get("legacy_reason") or "unattributed",
                "archived_at": _as_dt(page.get("archived_at") or now),
            }
        )

    node_owners: dict[str, tuple[str | None, str | None]] = {}
    node_snapshots: list[dict[str, Any]] = []
    legacy_page_nodes = {row["node_id"] for row in legacy_rows}
    for node_id, node in state["nodes"].items():
        owner, reason = _node_mutable_owner(
            state,
            node_id,
            page_workspaces_by_node.get(node_id, set()),
            node_id in legacy_page_nodes,
        )
        node_owners[node_id] = (owner, reason)
        if owner is None and _mutable_fields_present(node):
            node_snapshots.append(
                {
                    "node_id": node_id,
                    "title": node.get("title"),
                    "description": node.get("description"),
                    "source_id": node.get("source_id"),
                    "meta": _as_dict(node.get("meta")),
                    "legacy_reason": reason or "ambiguous_membership",
                    "archived_at": now,
                }
            )

    # Build context for every existing membership.
    ws_context_updates: list[dict[str, Any]] = []
    for (ws_id, node_id), old_ws in state["ws_nodes"].items():
        node = state["nodes"].get(node_id)
        if node is None:
            continue
        old_meta = _as_dict(old_ws.get("meta"))
        owner, _ = node_owners[node_id]
        page = active_by_key.get((ws_id, node_id))
        if node["type"] == "PAGE":
            if page is not None:
                node_meta_for_ws = _as_dict(node.get("meta")) if owner == ws_id else {}
                meta = {**node_meta_for_ws, **_as_dict(page.get("meta"))}
                if old_meta:
                    meta = {**old_meta, **meta}
                title = page.get("title") or node.get("url") or old_ws.get("title")
                description = page.get("description")
                source_id = page.get("source_id")
                confidence = node.get("confidence") if owner == ws_id else 1.0
                status = node.get("verification_status") if owner == ws_id else "confirmed"
                updated_at = _as_dt(page.get("fetched_at"))
            elif owner == ws_id:
                meta = {**old_meta, **_as_dict(node.get("meta"))}
                title = node.get("title")
                description = node.get("description")
                source_id = node.get("source_id")
                confidence = node.get("confidence")
                status = node.get("verification_status")
                updated_at = _as_dt(node.get("updated_at"))
            else:
                meta = {**old_meta, "crawled": False}
                title = None
                description = None
                source_id = None
                confidence = 0.6
                status = "unverified"
                updated_at = _as_dt(old_ws.get("added_at"))
        else:
            if owner == ws_id:
                meta = {**old_meta, **_as_dict(node.get("meta"))}
                title = node.get("title")
                description = node.get("description")
                source_id = node.get("source_id")
                confidence = node.get("confidence")
                status = node.get("verification_status")
                updated_at = _as_dt(old_ws.get("added_at"))
            else:
                meta = old_meta
                title = None
                description = None
                source_id = None
                confidence = node.get("confidence")
                status = node.get("verification_status")
                updated_at = _as_dt(old_ws.get("added_at"))
        ws_context_updates.append(
            {
                "workspace_id": ws_id,
                "node_id": node_id,
                "title": title[:500] if title else None,
                "description": description,
                "source_id": source_id,
                "confidence": confidence,
                "verification_status": status,
                "meta": meta,
                "updated_at": updated_at,
            }
        )

    return {
        "active_pages": list(active_by_key.values()),
        "legacy_pages": legacy_rows,
        "node_owners": node_owners,
        "node_snapshots": node_snapshots,
        "ws_context_updates": ws_context_updates,
        "now": now,
    }


def _page_row_for_insert(page: dict[str, Any]) -> dict[str, Any]:
    columns = (
        "workspace_id",
        "node_id",
        "source_id",
        "requested_url",
        "final_url",
        "canonical_url",
        "http_status",
        "content_type",
        "title",
        "description",
        "language",
        "text_excerpt",
        "content_hash",
        "word_count",
        "outlinks_count",
        "fetched_at",
        "etag",
        "last_modified",
        "meta",
    )
    row = {key: page.get(key) for key in columns}
    row["word_count"] = int(row.get("word_count") or 0)
    row["outlinks_count"] = int(row.get("outlinks_count") or 0)
    row["fetched_at"] = _as_dt(row.get("fetched_at"))
    row["meta"] = _as_dict(row.get("meta"))
    return row


def upgrade() -> None:
    bind = op.get_bind()
    state = _load_state(bind)
    plan = _build_migration_plan(state)

    _create_legacy_tables()

    for column in (
        sa.Column("title", sa.String(length=500), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("source_id", sa.String(length=36), nullable=True),
        sa.Column("confidence", sa.Float(), nullable=True),
        sa.Column("verification_status", sa.String(length=24), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
    ):
        op.add_column("workspace_nodes", column)

    # Rebuild pages with composite PK (workspace_id, node_id). Old rows were
    # already read into the Python migration plan; dropping the table avoids
    # PostgreSQL PK index-name collisions that a rename would leave behind.
    op.drop_table("pages")
    _create_new_pages_table()

    new_pages_tbl = _reflect(bind, "pages")
    legacy_pages_tbl = _reflect(bind, "legacy_pages")
    legacy_nodes_tbl = _reflect(bind, "legacy_node_snapshots")
    ws_tbl = _reflect(bind, "workspace_nodes")
    nodes_tbl = _reflect(bind, "nodes")

    active_rows = [_page_row_for_insert(page) for page in plan["active_pages"]]
    if active_rows:
        bind.execute(new_pages_tbl.insert(), active_rows)

    legacy_rows = [
        {
            "node_id": row["node_id"],
            "source_id": row.get("source_id"),
            "requested_url": row["requested_url"],
            "final_url": row["final_url"],
            "canonical_url": row.get("canonical_url"),
            "http_status": row.get("http_status"),
            "content_type": row.get("content_type"),
            "title": row.get("title"),
            "description": row.get("description"),
            "language": row.get("language"),
            "text_excerpt": row.get("text_excerpt"),
            "content_hash": row.get("content_hash"),
            "word_count": int(row.get("word_count") or 0),
            "outlinks_count": int(row.get("outlinks_count") or 0),
            "fetched_at": _as_dt(row.get("fetched_at")),
            "etag": row.get("etag"),
            "last_modified": row.get("last_modified"),
            "meta": _as_dict(row.get("meta")),
            "legacy_reason": row.get("legacy_reason") or "unattributed",
            "archived_at": _as_dt(row.get("archived_at") or plan["now"]),
        }
        for row in plan["legacy_pages"]
    ]
    if legacy_rows:
        bind.execute(legacy_pages_tbl.insert(), legacy_rows)

    for item in plan["ws_context_updates"]:
        bind.execute(
            ws_tbl.update()
            .where(
                ws_tbl.c.workspace_id == item["workspace_id"],
                ws_tbl.c.node_id == item["node_id"],
            )
            .values(
                title=item["title"],
                description=item["description"],
                source_id=item["source_id"],
                confidence=item["confidence"],
                verification_status=item["verification_status"],
                meta=item["meta"],
                updated_at=item["updated_at"],
            )
        )

    if plan["node_snapshots"]:
        snapshots = [
            {
                **row,
                "meta": _as_dict(row.get("meta")),
                "archived_at": _as_dt(row.get("archived_at") or plan["now"]),
            }
            for row in plan["node_snapshots"]
        ]
        bind.execute(legacy_nodes_tbl.insert(), snapshots)

    for node_id, node in state["nodes"].items():
        if node["type"] == "PAGE":
            title = (node.get("url") or node.get("canonical_key") or node.get("title") or "")[:500]
            confidence = 0.6
            status = "unverified"
        else:
            title = node.get("title") or node.get("canonical_key") or ""
            confidence = node.get("confidence")
            status = node.get("verification_status")
        meta = {"demo": True} if node.get("is_demo") else {}
        bind.execute(
            nodes_tbl.update()
            .where(nodes_tbl.c.id == node_id)
            .values(
                title=title,
                description=None,
                source_id=None,
                confidence=confidence,
                verification_status=status,
                meta=meta,
            )
        )

    with op.batch_alter_table("workspace_nodes", schema=None) as batch_op:
        batch_op.alter_column(
            "updated_at",
            existing_type=sa.DateTime(),
            nullable=False,
        )


def downgrade() -> None:
    bind = op.get_bind()
    new_pages_tbl = _reflect(bind, "pages")
    legacy_pages_tbl = _reflect(bind, "legacy_pages")
    snapshots_tbl = _reflect(bind, "legacy_node_snapshots")
    nodes_tbl = _reflect(bind, "nodes")
    ws_tbl = _reflect(bind, "workspace_nodes")

    active_pages = [
        dict(row) for row in (dict(r._mapping) for r in bind.execute(sa.select(new_pages_tbl)).all())
    ]
    legacy_pages = [
        dict(row) for row in (dict(r._mapping) for r in bind.execute(sa.select(legacy_pages_tbl)).all())
    ]
    snapshots = {
        row["node_id"]: dict(row)
        for row in (dict(r._mapping) for r in bind.execute(sa.select(snapshots_tbl)).all())
    }
    nodes = [dict(row) for row in (dict(r._mapping) for r in bind.execute(sa.select(nodes_tbl)).all())]
    ws_rows = [dict(row) for row in (dict(r._mapping) for r in bind.execute(sa.select(ws_tbl)).all())]

    active_by_node: dict[str, list[dict[str, Any]]] = {}
    for page in active_pages:
        active_by_node.setdefault(page["node_id"], []).append(page)
    legacy_by_node: dict[str, list[dict[str, Any]]] = {}
    for page in legacy_pages:
        legacy_by_node.setdefault(page["node_id"], []).append(page)

    ws_by_node: dict[str, list[dict[str, Any]]] = {}
    for row in ws_rows:
        ws_by_node.setdefault(row["node_id"], []).append(row)

    old_page_columns = (
        "source_id",
        "requested_url",
        "final_url",
        "canonical_url",
        "http_status",
        "content_type",
        "title",
        "description",
        "language",
        "text_excerpt",
        "content_hash",
        "word_count",
        "outlinks_count",
        "fetched_at",
        "etag",
        "last_modified",
    )

    def old_row_from(page: dict[str, Any], meta: dict[str, Any]) -> dict[str, Any]:
        row = {key: page.get(key) for key in old_page_columns}
        row["node_id"] = page["node_id"]
        row["word_count"] = int(row.get("word_count") or 0)
        row["outlinks_count"] = int(row.get("outlinks_count") or 0)
        row["fetched_at"] = _as_dt(row.get("fetched_at"))
        row["meta"] = meta
        return row

    old_pages_rows: list[dict[str, Any]] = []
    primary_by_node: dict[str, dict[str, Any]] = {}
    for node_id in set(active_by_node) | set(legacy_by_node):
        actives = sorted(
            active_by_node.get(node_id, []),
            key=lambda p: (_as_dt(p.get("fetched_at")), str(p.get("workspace_id") or "")),
            reverse=True,
        )
        legacies = legacy_by_node.get(node_id, [])
        if actives:
            primary = actives[0]
            extra_active = actives[1:]
            extra_legacy = legacies
        else:
            primary = legacies[0]
            extra_active = []
            extra_legacy = legacies[1:]
        meta = _as_dict(primary.get("meta"))
        if extra_active or extra_legacy:
            meta = dict(meta)
            meta[DOWNGRADE_META_KEY] = {
                "extra_pages": [_serialize_page(page) for page in extra_active],
                "legacy_pages": [
                    _serialize_page(
                        {
                            **page,
                            "legacy_reason": page.get("legacy_reason") or "unattributed",
                        }
                    )
                    for page in extra_legacy
                ],
            }
        old_page = old_row_from(primary, meta)
        old_pages_rows.append(old_page)
        primary_by_node[node_id] = primary

    # Restore pre-0.1.1 mutable Node fields as far as the old schema allows.
    for node in nodes:
        node_id = node["id"]
        snapshot = snapshots.get(node_id)
        if snapshot is not None:
            values = {
                "title": snapshot.get("title") or node.get("canonical_key") or "",
                "description": snapshot.get("description"),
                "source_id": snapshot.get("source_id"),
                "meta": _as_dict(snapshot.get("meta")),
            }
        else:
            primary = primary_by_node.get(node_id)
            ws_list = ws_by_node.get(node_id, [])
            ws_primary = None
            if primary is not None:
                ws_primary = next(
                    (row for row in ws_list if row["workspace_id"] == primary.get("workspace_id")),
                    None,
                )
            if ws_primary is None and primary is None and ws_list:
                ws_primary = sorted(ws_list, key=lambda row: str(row.get("workspace_id")))[0]
            if node["type"] == "PAGE":
                if primary is not None:
                    meta = _as_dict(primary.get("meta"))
                    if ws_primary is not None:
                        meta = {**_as_dict(ws_primary.get("meta")), **meta}
                    values = {
                        "title": primary.get("title") or node.get("url") or node.get("canonical_key"),
                        "description": primary.get("description"),
                        "source_id": primary.get("source_id"),
                        "meta": meta,
                    }
                elif ws_primary is not None:
                    values = {
                        "title": ws_primary.get("title") or node.get("url") or node.get("canonical_key"),
                        "description": ws_primary.get("description"),
                        "source_id": ws_primary.get("source_id"),
                        "meta": _as_dict(ws_primary.get("meta")),
                    }
                else:
                    values = {
                        "title": node.get("url") or node.get("canonical_key"),
                        "description": None,
                        "source_id": None,
                        "meta": {},
                    }
            else:
                if ws_primary is not None:
                    values = {
                        "title": ws_primary.get("title") or node.get("title"),
                        "description": ws_primary.get("description"),
                        "source_id": ws_primary.get("source_id"),
                        "meta": _as_dict(ws_primary.get("meta")),
                    }
                else:
                    values = {
                        "title": node.get("title"),
                        "description": None,
                        "source_id": None,
                        "meta": {},
                    }
        bind.execute(nodes_tbl.update().where(nodes_tbl.c.id == node_id).values(**values))

    op.drop_table("pages")
    op.create_table(
        "pages",
        sa.Column("node_id", sa.String(length=36), nullable=False),
        sa.Column("source_id", sa.String(length=36), nullable=True),
        sa.Column("requested_url", sa.String(length=2048), nullable=False),
        sa.Column("final_url", sa.String(length=2048), nullable=False),
        sa.Column("canonical_url", sa.String(length=2048), nullable=True),
        sa.Column("http_status", sa.Integer(), nullable=True),
        sa.Column("content_type", sa.String(length=120), nullable=True),
        sa.Column("title", sa.String(length=500), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("language", sa.String(length=24), nullable=True),
        sa.Column("text_excerpt", sa.Text(), nullable=True),
        sa.Column("content_hash", sa.String(length=64), nullable=True),
        sa.Column("word_count", sa.Integer(), nullable=False),
        sa.Column("outlinks_count", sa.Integer(), nullable=False),
        sa.Column("fetched_at", sa.DateTime(), nullable=False),
        sa.Column("etag", sa.String(length=300), nullable=True),
        sa.Column("last_modified", sa.String(length=120), nullable=True),
        sa.Column("meta", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(["node_id"], ["nodes.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("node_id"),
    )
    old_pages_tbl = _reflect(bind, "pages")
    if old_pages_rows:
        bind.execute(old_pages_tbl.insert(), old_pages_rows)

    op.drop_table("legacy_pages")
    op.drop_table("legacy_node_snapshots")

    with op.batch_alter_table("workspace_nodes", schema=None) as batch_op:
        batch_op.drop_column("updated_at")
        batch_op.drop_column("verification_status")
        batch_op.drop_column("confidence")
        batch_op.drop_column("source_id")
        batch_op.drop_column("description")
        batch_op.drop_column("title")
