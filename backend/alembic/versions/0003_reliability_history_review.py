"""crawl history, schedules, evidence review and observability

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-30 18:00:00.000000
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import sqlalchemy as sa

from alembic import op

revision: str = "0003"
down_revision: str | Sequence[str] | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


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


def _as_dt(value: Any, default: datetime | None = None) -> datetime:
    if isinstance(value, datetime):
        return value.replace(tzinfo=None) if value.tzinfo else value
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).replace(tzinfo=None)
        except ValueError:
            pass
    return default or _utcnow()


def upgrade() -> None:
    bind = op.get_bind()

    # Page availability/freshness are separate from verification_status.
    op.add_column(
        "pages",
        sa.Column("availability_status", sa.String(length=24), nullable=False, server_default="unknown"),
    )
    op.add_column(
        "pages",
        sa.Column("freshness_status", sa.String(length=24), nullable=False, server_default="unknown"),
    )
    op.add_column("pages", sa.Column("availability_checked_at", sa.DateTime(), nullable=True))
    op.add_column("pages", sa.Column("last_success_at", sa.DateTime(), nullable=True))
    op.add_column("pages", sa.Column("last_error_code", sa.String(length=64), nullable=True))
    op.execute(
        sa.text(
            "UPDATE pages SET availability_status='available', freshness_status='current', "
            "availability_checked_at=fetched_at, last_success_at=fetched_at"
        )
    )
    op.create_index(
        "ix_pages_workspace_availability",
        "pages",
        ["workspace_id", "availability_status"],
        unique=False,
    )

    op.add_column(
        "crawl_jobs",
        sa.Column("pages_not_modified", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "crawl_jobs",
        sa.Column("pages_changed", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "crawl_jobs",
        sa.Column("pages_removed", sa.Integer(), nullable=False, server_default="0"),
    )

    op.create_table(
        "page_snapshots",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("workspace_id", sa.String(length=36), nullable=False),
        sa.Column("node_id", sa.String(length=36), nullable=False),
        sa.Column("crawl_job_id", sa.String(length=36), nullable=False),
        sa.Column("crawl_task_id", sa.String(length=36), nullable=False),
        sa.Column("source_id", sa.String(length=36), nullable=True),
        sa.Column("outcome", sa.String(length=24), nullable=False),
        sa.Column("availability_status", sa.String(length=24), nullable=False),
        sa.Column("freshness_status", sa.String(length=24), nullable=False),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("requested_url", sa.String(length=2048), nullable=False),
        sa.Column("final_url", sa.String(length=2048), nullable=False),
        sa.Column("canonical_url", sa.String(length=2048), nullable=True),
        sa.Column("fetched_at", sa.DateTime(), nullable=False),
        sa.Column("http_status", sa.Integer(), nullable=True),
        sa.Column("content_type", sa.String(length=120), nullable=True),
        sa.Column("title", sa.String(length=500), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("language", sa.String(length=24), nullable=True),
        sa.Column("text_excerpt", sa.Text(), nullable=True),
        sa.Column("content_hash", sa.String(length=64), nullable=True),
        sa.Column("word_count", sa.Integer(), nullable=False),
        sa.Column("etag", sa.String(length=300), nullable=True),
        sa.Column("last_modified", sa.String(length=120), nullable=True),
        sa.Column("meta", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["node_id"], ["nodes.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["crawl_job_id"], ["crawl_jobs.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["crawl_task_id"], ["crawl_tasks.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("crawl_job_id", "crawl_task_id", name="uq_page_snapshots_job_task"),
    )
    op.create_index(
        "ix_page_snapshots_workspace_node_fetched",
        "page_snapshots",
        ["workspace_id", "node_id", "fetched_at"],
        unique=False,
    )
    op.create_index(
        "ix_page_snapshots_workspace_job",
        "page_snapshots",
        ["workspace_id", "crawl_job_id"],
        unique=False,
    )
    op.create_index("ix_page_snapshots_job", "page_snapshots", ["crawl_job_id"], unique=False)

    op.create_table(
        "page_snapshot_links",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("snapshot_id", sa.String(length=36), nullable=False),
        sa.Column("normalized_url", sa.String(length=2048), nullable=False),
        sa.Column("target_node_id", sa.String(length=36), nullable=True),
        sa.Column("anchor", sa.Text(), nullable=True),
        sa.Column("is_external", sa.Boolean(), nullable=False),
        sa.Column("meta", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(["snapshot_id"], ["page_snapshots.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["target_node_id"], ["nodes.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("snapshot_id", "normalized_url", name="uq_snapshot_link_url"),
    )
    op.create_index(
        "ix_page_snapshot_links_snapshot_id",
        "page_snapshot_links",
        ["snapshot_id"],
        unique=False,
    )
    op.create_index(
        "ix_page_snapshot_links_target_node_id",
        "page_snapshot_links",
        ["target_node_id"],
        unique=False,
    )

    op.create_table(
        "crawl_schedules",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("workspace_id", sa.String(length=36), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("root_url", sa.String(length=2048), nullable=False),
        sa.Column("interval_minutes", sa.Integer(), nullable=False),
        sa.Column("timezone", sa.String(length=64), nullable=False),
        sa.Column("max_depth", sa.Integer(), nullable=False),
        sa.Column("max_pages", sa.Integer(), nullable=False),
        sa.Column("max_pages_per_domain", sa.Integer(), nullable=False),
        sa.Column("follow_external", sa.Boolean(), nullable=False),
        sa.Column("request_delay_ms", sa.Integer(), nullable=False),
        sa.Column("next_run_at", sa.DateTime(), nullable=False),
        sa.Column("last_run_at", sa.DateTime(), nullable=True),
        sa.Column("last_job_id", sa.String(length=36), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("workspace_id", name="uq_crawl_schedules_workspace"),
    )
    op.create_index("ix_crawl_schedules_next_run_at", "crawl_schedules", ["next_run_at"], unique=False)

    op.create_table(
        "edge_review_events",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("edge_id", sa.String(length=36), nullable=False),
        sa.Column("workspace_id", sa.String(length=36), nullable=False),
        sa.Column("from_status", sa.String(length=24), nullable=True),
        sa.Column("to_status", sa.String(length=24), nullable=True),
        sa.Column("comment", sa.Text(), nullable=True),
        sa.Column("action_type", sa.String(length=32), nullable=False),
        sa.Column("batch_id", sa.String(length=36), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["edge_id"], ["edges.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_edge_review_events_workspace_id", "edge_review_events", ["workspace_id"], unique=False
    )
    op.create_index(
        "ix_edge_review_events_edge_created",
        "edge_review_events",
        ["edge_id", "created_at"],
        unique=False,
    )
    op.create_index("ix_edge_review_events_batch_id", "edge_review_events", ["batch_id"], unique=False)

    op.create_table(
        "worker_heartbeats",
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(), nullable=False),
        sa.Column("info", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("name"),
    )

    # Backfill legacy meta.verification_history into the structured audit table.
    edges_tbl = sa.Table("edges", sa.MetaData(), autoload_with=bind)
    events_tbl = sa.Table("edge_review_events", sa.MetaData(), autoload_with=bind)
    rows: list[dict[str, Any]] = []
    now = _utcnow()
    for edge in (dict(r._mapping) for r in bind.execute(sa.select(edges_tbl)).all()):
        workspace_id = edge.get("workspace_id")
        if not workspace_id:
            continue
        history = _as_dict(edge.get("meta")).get("verification_history")
        if not isinstance(history, list):
            continue
        for entry in history:
            if not isinstance(entry, dict):
                continue
            rows.append(
                {
                    "id": str(uuid4()),
                    "edge_id": edge["id"],
                    "workspace_id": workspace_id,
                    "from_status": entry.get("from"),
                    "to_status": entry.get("to"),
                    "comment": entry.get("note"),
                    "action_type": "status_change",
                    "batch_id": None,
                    "created_at": _as_dt(entry.get("at"), now),
                }
            )
    if rows:
        bind.execute(events_tbl.insert(), rows)


def downgrade() -> None:
    op.drop_table("worker_heartbeats")
    op.drop_table("edge_review_events")
    op.drop_table("crawl_schedules")
    op.drop_table("page_snapshot_links")
    op.drop_table("page_snapshots")

    with op.batch_alter_table("crawl_jobs", schema=None) as batch_op:
        batch_op.drop_column("pages_removed")
        batch_op.drop_column("pages_changed")
        batch_op.drop_column("pages_not_modified")

    op.drop_index("ix_pages_workspace_availability", table_name="pages")
    with op.batch_alter_table("pages", schema=None) as batch_op:
        batch_op.drop_column("last_error_code")
        batch_op.drop_column("last_success_at")
        batch_op.drop_column("availability_checked_at")
        batch_op.drop_column("freshness_status")
        batch_op.drop_column("availability_status")
