"""Standalone crawler worker for Redis queue mode (`python -m app.worker`).

Reliability model (0.2.1):
- Redis queue is consumed atomically with BLMOVE into a processing list;
- each job execution is owned by one worker through a DB lease
  (`CrawlJob.worker_id`, `lease_until`) renewed in the background;
- on startup/reconnect the worker recovers only expired leases, preserves jobs
  actively owned by live workers, moves leftover in-flight ids back to the queue
  and re-enqueues DB queued jobs missing from Redis;
- periodic reconciliation performs the same repair while the worker is running;
- temporary Redis outages keep the worker alive and trigger reconnects; no DB
  work is lost because CrawlJob rows are the source of truth;
- graceful shutdown releases owned jobs to queued and returns their in-flight
  queue items to the queue;
- the worker writes a DB heartbeat used by /api/health.
"""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import time
from contextlib import suppress
from datetime import datetime

from .config import Settings, get_settings
from .db import create_engine, create_session_factory, init_database
from .enums import JobStatus
from .logging_setup import configure_logging, log_event
from .models import CrawlJob, utcnow
from .services.crawler import CrawlManager
from .services.heartbeat import record_worker_heartbeat
from .services.queue_recovery import recover_worker_queue_state
from .services.redis_bridge import RedisBridge

logger = logging.getLogger("atlas.worker")

ACK_TERMINAL_OR_PAUSED = {
    JobStatus.PAUSED.value,
    JobStatus.COMPLETED.value,
    JobStatus.FAILED.value,
    JobStatus.CANCELLED.value,
}


async def _job_status(session_factory, job_id: str) -> str | None:
    info = await _job_snapshot(session_factory, job_id)
    return info["status"] if info is not None else None


async def _job_snapshot(session_factory, job_id: str) -> dict[str, object] | None:
    try:
        async with session_factory() as session:
            job = await session.get(CrawlJob, job_id)
            if job is None:
                return None
            return {
                "status": job.status,
                "worker_id": job.worker_id,
                "lease_until": job.lease_until,
            }
    except Exception:
        return None


def _should_trigger(
    info: dict[str, object],
    *,
    own_worker_id: str,
    now: datetime,
) -> bool:
    status = info["status"]
    if status == JobStatus.QUEUED.value:
        return True
    if status != JobStatus.RUNNING.value:
        return False
    worker_id = info["worker_id"]
    lease_until = info["lease_until"]
    if worker_id is None or worker_id == own_worker_id or lease_until is None:
        return True
    return isinstance(lease_until, datetime) and lease_until < now


async def _ack_when_finished(
    job_id: str,
    session_factory,
    bridge: RedisBridge,
    stop: asyncio.Event,
) -> None:
    while not stop.is_set():
        status = await _job_status(session_factory, job_id)
        if status in ACK_TERMINAL_OR_PAUSED or status is None:
            if bridge.connected and await bridge.ack_job(job_id):
                log_event(
                    logger,
                    "worker_job_acked",
                    service="worker",
                    crawl_job_id=job_id,
                    result=status or "missing",
                )
                return
        await asyncio.sleep(0.5)


async def _reconcile(
    session_factory,
    bridge: RedisBridge,
    manager: CrawlManager,
) -> dict[str, int]:
    return await recover_worker_queue_state(
        session_factory,
        bridge,
        preserve_ids=manager.running_job_ids(),
    )


async def run_worker(
    settings: Settings | None = None,
    *,
    stop_event: asyncio.Event | None = None,
    max_empty_polls: int | None = None,
) -> int:
    """Consume crawl job ids from Redis until stopped. Returns jobs received."""
    app_settings = settings or get_settings()
    configure_logging(app_settings)
    engine = create_engine(app_settings.database_url)
    session_factory = create_session_factory(engine)
    bridge = RedisBridge(app_settings)
    stop = stop_event or asyncio.Event()
    processed = 0
    manager: CrawlManager | None = None
    ack_tasks: dict[str, asyncio.Task[None]] = {}
    try:
        if app_settings.auto_create_tables:
            await init_database(engine)
        if not await bridge.connect():
            raise RuntimeError(
                "Redis недоступен: worker не может читать очередь. "
                "Проверьте параметры подключения REDIS_URL и доступность Redis."
            )
        manager = CrawlManager(app_settings, session_factory, redis_bridge=bridge)
        startup_stats = await _reconcile(session_factory, bridge, manager)
        if startup_stats["requeued"]:
            log_event(
                logger,
                "worker_requeued_inflight",
                service="worker",
                result="requeued",
                count=startup_stats["requeued"],
            )
        heartbeat_info = {"pid": os.getpid(), "mode": "redis", "worker_id": manager.worker_id}
        await record_worker_heartbeat(session_factory, info=heartbeat_info)
        log_event(logger, "worker_started", service="worker", result="started")
        last_heartbeat = time.monotonic()
        last_reconcile = time.monotonic()
        empty_polls = 0
        idle_timeout = 2
        heartbeat_interval = max(0.2, float(app_settings.worker_heartbeat_interval_s))
        reconcile_interval = float(app_settings.queue_reconcile_interval_s)
        while not stop.is_set():
            if not bridge.connected:
                # Transient Redis outage: try to reconnect, stay alive, keep DB state.
                if await bridge.connect():
                    stats = await _reconcile(session_factory, bridge, manager)
                    last_reconcile = time.monotonic()
                    log_event(
                        logger,
                        "worker_redis_reconnected",
                        service="worker",
                        result="connected",
                        count=stats["requeued"],
                    )
                else:
                    await record_worker_heartbeat(session_factory, info=heartbeat_info)
                    try:
                        await asyncio.wait_for(stop.wait(), timeout=2.0)
                    except TimeoutError:
                        continue
                    break
            job_id = await bridge.dequeue_job(timeout=idle_timeout)
            now_monotonic = time.monotonic()
            await manager.sync_paused_controls()
            if now_monotonic - last_heartbeat >= heartbeat_interval:
                await record_worker_heartbeat(
                    session_factory,
                    info={
                        **heartbeat_info,
                        "queue_length": await bridge.queue_length(),
                        "processing_length": await bridge.processing_length(),
                    },
                )
                last_heartbeat = now_monotonic
            if reconcile_interval > 0 and now_monotonic - last_reconcile >= reconcile_interval:
                stats = await _reconcile(session_factory, bridge, manager)
                last_reconcile = now_monotonic
                if any(stats[key] for key in ("recovered", "requeued", "enqueued", "acked")):
                    log_event(
                        logger,
                        "worker_queue_reconciled",
                        service="worker",
                        result="ok",
                        recovered=stats["recovered"],
                        requeued=stats["requeued"],
                        enqueued=stats["enqueued"],
                        acked=stats["acked"],
                    )
            if job_id:
                processed += 1
                empty_polls = 0
                info = await _job_snapshot(session_factory, job_id)
                now_utc = utcnow().replace(tzinfo=None)
                if info is not None and _should_trigger(info, own_worker_id=manager.worker_id, now=now_utc):
                    manager.trigger(job_id)
                    log_event(
                        logger,
                        "worker_job_triggered",
                        service="worker",
                        crawl_job_id=job_id,
                        result="triggered",
                    )
                    if job_id not in ack_tasks or ack_tasks[job_id].done():
                        ack_tasks[job_id] = asyncio.create_task(
                            _ack_when_finished(job_id, session_factory, bridge, stop),
                            name=f"ack-{job_id}",
                        )
                elif info is not None and info["status"] == JobStatus.RUNNING.value:
                    # A live lease is owned by another worker: never steal it and
                    # never ack it away; recovery handles it after lease expiry.
                    log_event(
                        logger,
                        "worker_job_skipped",
                        level=logging.WARNING,
                        service="worker",
                        crawl_job_id=job_id,
                        result="owned_by_other_worker",
                    )
                else:
                    # Stale/terminal/paused item: acknowledge without starting a
                    # duplicate crawl (paused jobs are resumed via the API queue).
                    await bridge.ack_job(job_id)
                    log_event(
                        logger,
                        "worker_job_skipped",
                        service="worker",
                        crawl_job_id=job_id,
                        result=(info["status"] if info is not None else "missing"),
                    )
            else:
                empty_polls += 1
                if max_empty_polls is not None and empty_polls >= max_empty_polls:
                    break
        return processed
    finally:
        for task in ack_tasks.values():
            task.cancel()
        if ack_tasks:
            await asyncio.gather(*ack_tasks.values(), return_exceptions=True)
        if manager is not None:
            await manager.shutdown(release_jobs=True)
            if bridge.connected:
                with suppress(Exception):
                    stats = await recover_worker_queue_state(session_factory, bridge)
                    if stats["requeued"]:
                        log_event(
                            logger,
                            "worker_shutdown_requeued",
                            service="worker",
                            result="requeued",
                            count=stats["requeued"],
                        )
        await bridge.close()
        await engine.dispose()


async def _main() -> None:
    settings = get_settings()
    configure_logging(settings)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with suppress(NotImplementedError, RuntimeError):
            loop.add_signal_handler(sig, stop.set)
    try:
        await run_worker(stop_event=stop)
    except RuntimeError as exc:
        logger.error("%s", exc)
        raise SystemExit(1) from exc


if __name__ == "__main__":  # pragma: no cover - process entry point
    asyncio.run(_main())
