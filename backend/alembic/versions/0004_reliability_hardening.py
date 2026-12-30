"""crawl leases, queue dispatch state and atomic crawl reservations

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-30 20:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0004"
down_revision: str | Sequence[str] | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("crawl_jobs", sa.Column("enqueued_at", sa.DateTime(), nullable=True))
    op.add_column("crawl_jobs", sa.Column("queue_error", sa.String(length=500), nullable=True))
    op.add_column("crawl_jobs", sa.Column("worker_id", sa.String(length=64), nullable=True))
    op.add_column("crawl_jobs", sa.Column("lease_until", sa.DateTime(), nullable=True))
    op.create_index(
        "ix_crawl_jobs_status_lease",
        "crawl_jobs",
        ["status", "lease_until"],
        unique=False,
    )
    op.create_index("ix_crawl_jobs_worker_id", "crawl_jobs", ["worker_id"], unique=False)

    op.create_table(
        "crawl_reservations",
        sa.Column("workspace_id", sa.String(length=36), nullable=False),
        sa.Column("job_id", sa.String(length=36), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["job_id"], ["crawl_jobs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("workspace_id"),
        sa.UniqueConstraint("job_id"),
    )


def downgrade() -> None:
    op.drop_table("crawl_reservations")
    op.drop_index("ix_crawl_jobs_worker_id", table_name="crawl_jobs")
    op.drop_index("ix_crawl_jobs_status_lease", table_name="crawl_jobs")
    with op.batch_alter_table("crawl_jobs", schema=None) as batch_op:
        batch_op.drop_column("lease_until")
        batch_op.drop_column("worker_id")
        batch_op.drop_column("queue_error")
        batch_op.drop_column("enqueued_at")
