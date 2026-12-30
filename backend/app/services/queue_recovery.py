"""Reconciliation between durable CrawlJob rows and the Redis queue (0.2.1).

Redis is transport, not the source of truth: every queued CrawlJob is also in
PostgreSQL/SQLite. Reconciliation re-enqueues queued DB jobs whose Redis list
entry was lost (eviction/flush/crash between commit and enqueue), recovers only
expired worker leases, preserves live workers' in-flight items and removes
stale terminal/paused items from the shared processing list.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ..enums import JobStatus, TaskStatus
from ..logging_setup import redact_text
from ..models import CrawlEvent, CrawlJob, CrawlTask, utcnow
from .job_state import TERMINAL_JOB_STATUSES
from .leases import recover_expired_jobs
from .reservations import cleanup_stale_reservations

logger = logging.getLogger("atlas.queue")


async def _set_queue_state(
    session_factory: async_sessionmaker[AsyncSession],
    job_id: str,
    *,
    enqueued: bool,
    error: str | None = None,
    now: datetime,
) -> None:
    async with session_factory() as session:
        values: dict[str, object] = {"updated_at": now}
        if enqueued:
            values["enqueued_at"] = now
            values["queue_error"] = None
        else:
            values["queue_error"] = redact_text(error or "redis_enqueue_failed")[:500]
        await session.execute(update(CrawlJob).where(CrawlJob.id == job_id).values(**values))
        await session.commit()


async def reconcile_queued_jobs(
    session_factory: async_sessionmaker[AsyncSession],
    bridge: object,
    *,
    now: datetime | None = None,
    limit: int = 500,
) -> list[str]:
    """Ensure every DB queued job has an idempotent Redis queue/processing entry."""
    if not getattr(bridge, "connected", False):
        return []
    moment = (now or utcnow()).replace(tzinfo=None, microsecond=0)
    async with session_factory() as session:
        jobs = list(
            (
                await session.scalars(
                    select(CrawlJob)
                    .where(CrawlJob.status == "queued")
                    .order_by(CrawlJob.created_at.asc(), CrawlJob.id.asc())
                    .limit(limit)
                )
            ).all()
        )
    if not jobs:
        return []
    queue_items_fn = getattr(bridge, "queue_items", None)
    processing_items_fn = getattr(bridge, "processing_items", None)
    existing: set[str] = set()
    if callable(queue_items_fn) and callable(processing_items_fn):
        existing = set(await queue_items_fn()) | set(await processing_items_fn())
    enqueued: list[str] = []
    for job in jobs:
        if job.id in existing:
            if job.enqueued_at is None or job.queue_error:
                try:
                    await _set_queue_state(session_factory, job.id, enqueued=True, now=moment)
                except Exception:
                    logger.warning("Could not update queue state for job %s", job.id)
            continue
        try:
            ok = await bridge.enqueue_job(job.id)  # type: ignore[attr-defined]
        except Exception as exc:
            ok = False
            error = redact_text(exc)
        else:
            error = getattr(bridge, "last_error", None) or "redis_enqueue_failed"
        if ok:
            existing.add(job.id)
            enqueued.append(job.id)
            try:
                await _set_queue_state(session_factory, job.id, enqueued=True, now=moment)
            except Exception:
                logger.warning("Could not update queue state for job %s", job.id)
        else:
            try:
                await _set_queue_state(session_factory, job.id, enqueued=False, error=error, now=moment)
            except Exception:
                logger.warning("Could not update queue error state for job %s", job.id)
            break
    return enqueued


async def recover_worker_queue_state(
    session_factory: async_sessionmaker[AsyncSession],
    bridge: object,
    *,
    now: datetime | None = None,
    preserve_ids: set[str] | None = None,
) -> dict[str, int]:
    """Expire dead leases and reconcile Redis queue/processing with the DB."""
    moment = (now or utcnow()).replace(tzinfo=None, microsecond=0)
    recovered = await recover_expired_jobs(session_factory, now=moment)
    reservations_cleaned = await cleanup_stale_reservations(session_factory)
    stats = {
        "recovered": len(recovered),
        "requeued": 0,
        "acked": 0,
        "enqueued": 0,
        "reservations_cleaned": reservations_cleaned,
    }
    if not getattr(bridge, "connected", False):
        return stats

    preserve = set(preserve_ids or set())
    processing_items_fn = getattr(bridge, "processing_items", None)
    processing = list(await processing_items_fn()) if callable(processing_items_fn) else []
    active_ids: set[str] = set()
    drop_ids: set[str] = set()
    for job_id in set(processing):
        if job_id in preserve and job_id not in recovered:
            active_ids.add(job_id)
            continue
        async with session_factory() as session:
            job = await session.get(CrawlJob, job_id)
            if job is None or job.status in TERMINAL_JOB_STATUSES or job.status == "paused":
                drop_ids.add(job_id)
            elif (
                job.status == "running"
                and job.worker_id is not None
                and job.lease_until is not None
                and job.lease_until >= moment
            ):
                active_ids.add(job_id)
            else:
                # Queued, resumed/expired running or lease-less rows are moved
                # back into the queue so a worker can atomically claim them.
                continue
    ack_fn = getattr(bridge, "ack_job", None)
    if callable(ack_fn):
        for job_id in drop_ids:
            if await ack_fn(job_id):
                stats["acked"] += 1
    requeue_fn = getattr(bridge, "requeue_inflight", None)
    if callable(requeue_fn):
        try:
            stats["requeued"] = int(await requeue_fn(preserve=active_ids))
        except TypeError:
            # Lightweight test doubles may not accept the preserve keyword.
            stats["requeued"] = int(await requeue_fn())
    stats["enqueued"] = len(await reconcile_queued_jobs(session_factory, bridge, now=moment))
    return stats


async def recover_inline_jobs_on_startup(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    now: datetime | None = None,
) -> list[str]:
    """Inline single-process mode: requeue everything interrupted by restart.

    With no separate worker process, every `running` row is orphaned at startup.
    Tasks left in `running` are reset to `queued` so reprocessing is idempotent;
    already-persisted snapshots/links/history are kept. Paused jobs stay paused.
    """
    moment = (now or utcnow()).replace(tzinfo=None, microsecond=0)
    recovered: list[str] = []
    async with session_factory() as session:
        jobs = list(
            (
                await session.scalars(
                    select(CrawlJob)
                    .where(CrawlJob.status.in_([JobStatus.QUEUED.value, JobStatus.RUNNING.value]))
                    .order_by(CrawlJob.created_at.asc(), CrawlJob.id.asc())
                )
            ).all()
        )
        for job in jobs:
            if job.status == JobStatus.RUNNING.value:
                job.status = JobStatus.QUEUED.value
                job.worker_id = None
                job.lease_until = None
                job.updated_at = moment
                await session.execute(
                    update(CrawlTask)
                    .where(
                        CrawlTask.job_id == job.id,
                        CrawlTask.status == TaskStatus.RUNNING.value,
                    )
                    .values(status=TaskStatus.QUEUED.value, error=None, processed_at=None)
                )
                session.add(
                    CrawlEvent(
                        job_id=job.id,
                        level="warning",
                        event_type="server_restart",
                        message="Сервер перезапущен: незавершённый обход возвращён в очередь.",
                        data={"requeued": True},
                        created_at=moment,
                    )
                )
            recovered.append(job.id)
        await session.commit()
    await cleanup_stale_reservations(session_factory)
    return recovered


async def run_maintenance(
    session_factory: async_sessionmaker[AsyncSession],
    bridge: object,
    manager: object | None = None,
    *,
    redis_queue_mode: bool = False,
    now: datetime | None = None,
) -> dict[str, int]:
    """One recovery tick: expired leases, stale reservations, queue reconcile."""
    moment = (now or utcnow()).replace(tzinfo=None, microsecond=0)
    if redis_queue_mode and getattr(bridge, "connected", False):
        return await recover_worker_queue_state(session_factory, bridge, now=moment)
    recovered = await recover_expired_jobs(session_factory, now=moment)
    reservations_cleaned = await cleanup_stale_reservations(session_factory)
    dispatched: list[str] = []
    if manager is not None:
        active = manager.active_job_ids() if hasattr(manager, "active_job_ids") else set()
        async with session_factory() as session:
            queued_ids = list(
                (
                    await session.scalars(
                        select(CrawlJob.id)
                        .where(CrawlJob.status == JobStatus.QUEUED.value)
                        .order_by(CrawlJob.created_at.asc(), CrawlJob.id.asc())
                    )
                ).all()
            )
        for job_id in queued_ids:
            if job_id in active:
                continue
            try:
                await manager.dispatch(job_id)  # type: ignore[attr-defined]
                dispatched.append(job_id)
            except Exception:
                logger.warning("Could not redispatch queued job %s", job_id)
                break
    return {
        "recovered": len(recovered),
        "reservations_cleaned": reservations_cleaned,
        "dispatched": len(dispatched),
    }


async def maintenance_loop(
    session_factory: async_sessionmaker[AsyncSession],
    bridge: object,
    manager: object,
    stop_event: asyncio.Event,
    *,
    interval_s: float,
    redis_queue_mode: bool = False,
) -> None:
    interval = max(0.5, float(interval_s))
    while not stop_event.is_set():
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=interval)
            break
        except TimeoutError:
            pass
        try:
            await run_maintenance(
                session_factory,
                bridge,
                manager,
                redis_queue_mode=redis_queue_mode,
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Queue maintenance tick failed")
