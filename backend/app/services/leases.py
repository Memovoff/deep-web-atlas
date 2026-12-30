"""Worker lease ownership and expired-lease recovery for CrawlJob (0.2.1).

Ownership model:
- A worker process has a stable `worker_id` and claims CrawlJob rows with an
  atomic conditional UPDATE (status + owner + lease guard). PostgreSQL row locks
  and SQLite's write lock both serialize conflicting claims; the loser sees
  rowcount 0 and must not touch the job.
- Every state-changing operation first renews/validates the ownership lease in
  the same transaction, so a stale worker cannot mutate a job recovered by a
  newer owner.
- Recovery only touches `status='running'` rows whose non-null `lease_until` is
  strictly in the past. Running rows without a lease (legacy/manual rows) and
  jobs with live leases are never touched.
"""

from __future__ import annotations

import os
import socket
from datetime import datetime, timedelta
from uuid import uuid4

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ..enums import JobStatus, TaskStatus
from ..models import CrawlEvent, CrawlJob, CrawlTask, utcnow


def make_worker_id(prefix: str = "worker") -> str:
    return f"{prefix}:{socket.gethostname()}:{os.getpid()}:{uuid4().hex[:8]}"[:64]


def lease_deadline(now: datetime, ttl_s: float) -> datetime:
    return now + timedelta(seconds=max(0.2, float(ttl_s)))


def _add_lease_event(
    session: AsyncSession,
    job_id: str,
    event_type: str,
    message: str,
    *,
    level: str = "warning",
    data: dict[str, object] | None = None,
) -> None:
    session.add(
        CrawlEvent(
            job_id=job_id,
            level=level,
            event_type=event_type,
            message=message[:1000],
            data=data or {},
            created_at=utcnow(),
        )
    )


async def claim_job_lease(
    session: AsyncSession,
    job_id: str,
    worker_id: str,
    *,
    ttl_s: float,
    now: datetime | None = None,
) -> CrawlJob | None:
    """Atomically claim a queued/running job or renew this worker's lease.

    Returns the refreshed job on success, None if the job is terminal, paused,
    or actively owned by another worker.
    """
    moment = (now or utcnow()).replace(microsecond=0)
    deadline = lease_deadline(moment, ttl_s)
    # An ownerless row is claimable, and so is our own row or an expired lease.
    # A row owned by another worker with a NULL lease is NOT claimable: NULL is
    # not proof of expiry (legacy rows have worker_id NULL as well).
    claimable = or_(
        CrawlJob.worker_id.is_(None),
        CrawlJob.worker_id == worker_id,
        CrawlJob.lease_until < moment,
    )
    result = await session.execute(
        update(CrawlJob)
        .where(
            CrawlJob.id == job_id,
            CrawlJob.status.in_([JobStatus.QUEUED.value, JobStatus.RUNNING.value]),
            claimable,
        )
        .values(
            worker_id=worker_id,
            lease_until=deadline,
            status=JobStatus.RUNNING.value,
            started_at=func.coalesce(CrawlJob.started_at, moment),
            updated_at=moment,
        )
        .execution_options(synchronize_session=False)
    )
    if int(result.rowcount or 0) != 1:
        return None
    return await session.scalar(
        select(CrawlJob).where(CrawlJob.id == job_id).execution_options(populate_existing=True)
    )


async def guard_owned_lease(
    session: AsyncSession,
    job_id: str,
    worker_id: str,
    *,
    ttl_s: float,
    allow_paused: bool = False,
    now: datetime | None = None,
) -> CrawlJob | None:
    """Atomically validate ownership and renew the lease in this transaction.

    The UPDATE is intentionally the first write of the operation: on SQLite it
    acquires the write lock, on PostgreSQL it row-locks CrawlJob until commit,
    so recovery cannot steal the lease between the guard and the write.
    """
    moment = (now or utcnow()).replace(microsecond=0)
    deadline = lease_deadline(moment, ttl_s)
    statuses = [JobStatus.RUNNING.value]
    if allow_paused:
        statuses.append(JobStatus.PAUSED.value)
    result = await session.execute(
        update(CrawlJob)
        .where(
            CrawlJob.id == job_id,
            CrawlJob.worker_id == worker_id,
            CrawlJob.lease_until.is_not(None),
            CrawlJob.lease_until >= moment,
            CrawlJob.status.in_(statuses),
        )
        .values(lease_until=deadline, updated_at=moment)
        .execution_options(synchronize_session=False)
    )
    if int(result.rowcount or 0) != 1:
        return None
    return await session.scalar(
        select(CrawlJob).where(CrawlJob.id == job_id).execution_options(populate_existing=True)
    )


async def renew_worker_leases(
    session_factory: async_sessionmaker[AsyncSession],
    worker_id: str,
    *,
    ttl_s: float,
    active_job_ids: set[str] | None = None,
    now: datetime | None = None,
) -> tuple[list[str], list[str]]:
    """Renew leases of RUNNING and PAUSED jobs owned by this worker.

    Returns (renewed_ids, lost_ids). Paused jobs owned by this worker keep their
    lease renewed on purpose: a fetch that was already in flight when the user
    paused the job may still finish and must pass
    `guard_owned_lease(..., allow_paused=True)` to persist its result. Paused
    jobs are never reported in `lost_ids` (they stay paused until explicit
    resume or graceful release) and `recover_expired_jobs` only touches
    RUNNING rows. `lost_ids` are requested active controls whose job row was
    deleted or reassigned to another worker.
    """
    moment = (now or utcnow()).replace(microsecond=0)
    deadline = lease_deadline(moment, ttl_s)
    renewed: list[str] = []
    lost: list[str] = []
    async with session_factory() as session:
        # Includes PAUSED so an in-flight fetch retains ownership across pause.
        owned_rows = (
            await session.execute(
                select(CrawlJob.id, CrawlJob.status).where(
                    CrawlJob.worker_id == worker_id,
                    CrawlJob.status.in_([JobStatus.RUNNING.value, JobStatus.PAUSED.value]),
                )
            )
        ).all()
        owned_ids = [row.id for row in owned_rows]
        if owned_ids:
            await session.execute(
                update(CrawlJob)
                .where(
                    CrawlJob.id.in_(owned_ids),
                    CrawlJob.worker_id == worker_id,
                    CrawlJob.status.in_([JobStatus.RUNNING.value, JobStatus.PAUSED.value]),
                )
                .values(lease_until=deadline, updated_at=moment)
                .execution_options(synchronize_session=False)
            )
            renewed = list(owned_ids)
        if active_job_ids:
            renewed_set = set(renewed)
            pending = [job_id for job_id in active_job_ids if job_id not in renewed_set]
            if pending:
                rows = (
                    await session.execute(
                        select(
                            CrawlJob.id,
                            CrawlJob.status,
                            CrawlJob.worker_id,
                            CrawlJob.lease_until,
                        ).where(CrawlJob.id.in_(pending))
                    )
                ).all()
                by_id = {row.id: row for row in rows}
                for job_id in pending:
                    row = by_id.get(job_id)
                    # Only a missing row or a job reassigned to another worker
                    # means our control provably lost ownership. Terminal jobs
                    # exit on their own; an ownerless running/queued job is a
                    # just-resumed/requeued job this worker may claim again.
                    if row is None:
                        lost.append(job_id)
                    elif row.worker_id is not None and row.worker_id != worker_id:
                        lost.append(job_id)
        await session.commit()
    return renewed, lost


async def recover_expired_jobs(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    now: datetime | None = None,
    limit: int = 200,
    message: str = "Lease воркера истёк: обход возвращён в очередь для повторного выполнения.",
) -> list[str]:
    """Move running jobs with a non-null expired lease back to queued."""
    moment = (now or utcnow()).replace(microsecond=0)
    async with session_factory() as session:
        candidate_ids = list(
            (
                await session.scalars(
                    select(CrawlJob.id)
                    .where(
                        CrawlJob.status == JobStatus.RUNNING.value,
                        CrawlJob.lease_until.is_not(None),
                        CrawlJob.lease_until < moment,
                    )
                    .order_by(CrawlJob.lease_until.asc(), CrawlJob.id.asc())
                    .limit(limit)
                )
            ).all()
        )
    recovered: list[str] = []
    for job_id in candidate_ids:
        async with session_factory() as session:
            result = await session.execute(
                update(CrawlJob)
                .where(
                    CrawlJob.id == job_id,
                    CrawlJob.status == JobStatus.RUNNING.value,
                    CrawlJob.lease_until.is_not(None),
                    CrawlJob.lease_until < moment,
                )
                .values(
                    status=JobStatus.QUEUED.value,
                    worker_id=None,
                    lease_until=None,
                    updated_at=moment,
                )
                .execution_options(synchronize_session=False)
            )
            if int(result.rowcount or 0) != 1:
                await session.rollback()
                continue
            await session.execute(
                update(CrawlTask)
                .where(
                    CrawlTask.job_id == job_id,
                    CrawlTask.status == TaskStatus.RUNNING.value,
                )
                .values(status=TaskStatus.QUEUED.value, error=None, processed_at=None)
            )
            _add_lease_event(
                session,
                job_id,
                "job_lease_expired",
                message,
                data={"recovered_at": moment.replace(microsecond=0).isoformat() + "Z"},
            )
            await session.commit()
            recovered.append(job_id)
    return recovered


async def release_owned_jobs(
    session_factory: async_sessionmaker[AsyncSession],
    worker_id: str,
    *,
    now: datetime | None = None,
) -> list[str]:
    """Release this worker's jobs on graceful shutdown.

    Running jobs return to queued (ready for immediate recovery/requeue) and
    their running tasks are reset to queued. Paused jobs stay paused but lose
    their owner lease so a future resume can be claimed by any worker.
    """
    moment = (now or utcnow()).replace(microsecond=0)
    released: list[str] = []
    async with session_factory() as session:
        rows = (
            await session.execute(
                select(CrawlJob.id, CrawlJob.status).where(
                    CrawlJob.worker_id == worker_id,
                    CrawlJob.status.in_([JobStatus.RUNNING.value, JobStatus.PAUSED.value]),
                )
            )
        ).all()
        for job_id, status in rows:
            if status == JobStatus.RUNNING.value:
                await session.execute(
                    update(CrawlJob)
                    .where(
                        CrawlJob.id == job_id,
                        CrawlJob.worker_id == worker_id,
                        CrawlJob.status == JobStatus.RUNNING.value,
                    )
                    .values(
                        status=JobStatus.QUEUED.value,
                        worker_id=None,
                        lease_until=None,
                        updated_at=moment,
                    )
                    .execution_options(synchronize_session=False)
                )
                await session.execute(
                    update(CrawlTask)
                    .where(
                        CrawlTask.job_id == job_id,
                        CrawlTask.status == TaskStatus.RUNNING.value,
                    )
                    .values(status=TaskStatus.QUEUED.value, error=None, processed_at=None)
                )
                _add_lease_event(
                    session,
                    job_id,
                    "worker_shutdown_requeue",
                    "Воркер остановлен: обход возвращён в очередь.",
                    level="info",
                )
                released.append(job_id)
            else:
                await session.execute(
                    update(CrawlJob)
                    .where(CrawlJob.id == job_id, CrawlJob.worker_id == worker_id)
                    .values(worker_id=None, lease_until=None, updated_at=moment)
                    .execution_options(synchronize_session=False)
                )
        await session.commit()
    return released
