"""Standalone crawler worker for Redis queue mode (`python -m app.worker`).

Reliability model:
- Redis queue is consumed atomically with BLMOVE into a processing list;
- a job stays in the processing list until its database job is terminal (or
  paused/cancelled/missing), then it is acknowledged;
- on worker startup leftover in-flight ids are returned to the queue, while DB
  `running` jobs are paused for explicit resume (no silent loss);
- temporary Redis outages keep the worker alive and trigger reconnects; jobs
  already in the processing list are retried/requeued on the next start;
- the worker writes a DB heartbeat used by /api/health.
"""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import time
from contextlib import suppress

from .config import Settings, get_settings
from .db import create_engine, create_session_factory, init_database
from .enums import JobStatus
from .logging_setup import configure_logging, log_event
from .models import CrawlJob
from .services.crawler import CrawlManager, recover_interrupted_jobs
from .services.heartbeat import record_worker_heartbeat
from .services.redis_bridge import RedisBridge

logger = logging.getLogger("atlas.worker")

ACK_TERMINAL_OR_PAUSED = {
    JobStatus.PAUSED.value,
    JobStatus.COMPLETED.value,
    JobStatus.FAILED.value,
    JobStatus.CANCELLED.value,
}


async def _job_status(session_factory, job_id: str) -> str | None:
    try:
        async with session_factory() as session:
            job = await session.get(CrawlJob, job_id)
            return job.status if job is not None else None
    except Exception:
        return None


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
                f"Проверьте REDIS_URL={app_settings.redis_url!r}."
            )
        # Jobs in `running` were interrupted mid-fetch by a previous crash/restart:
        # pause them for explicit resume. `queued` jobs remain in the Redis queue.
        await recover_interrupted_jobs(
            session_factory,
            statuses=("running",),
            message=(
                "Процесс обхода был перезапущен во время работы: "
                "обход приостановлен, его можно продолжить вручную."
            ),
        )
        requeued = await bridge.requeue_inflight()
        if requeued:
            log_event(
                logger,
                "worker_requeued_inflight",
                service="worker",
                result="requeued",
                count=requeued,
            )
        manager = CrawlManager(app_settings, session_factory, redis_bridge=bridge)
        heartbeat_info = {"pid": os.getpid(), "mode": "redis"}
        await record_worker_heartbeat(session_factory, info=heartbeat_info)
        log_event(logger, "worker_started", service="worker", result="started")
        last_heartbeat = time.monotonic()
        empty_polls = 0
        idle_timeout = 2
        while not stop.is_set():
            if not bridge.connected:
                # Transient Redis outage: try to reconnect, stay alive, keep DB state.
                if await bridge.connect():
                    requeued = await bridge.requeue_inflight()
                    log_event(
                        logger,
                        "worker_redis_reconnected",
                        service="worker",
                        result="connected",
                        count=requeued,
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
            if now_monotonic - last_heartbeat >= app_settings.worker_heartbeat_interval_s:
                await record_worker_heartbeat(
                    session_factory,
                    info={
                        **heartbeat_info,
                        "queue_length": await bridge.queue_length(),
                        "processing_length": await bridge.processing_length(),
                    },
                )
                last_heartbeat = now_monotonic
            if job_id:
                processed += 1
                empty_polls = 0
                status = await _job_status(session_factory, job_id)
                if status == JobStatus.QUEUED.value:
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
                else:
                    # Stale/terminal/paused item: acknowledge without starting a
                    # duplicate crawl (paused jobs are resumed via the API queue).
                    await bridge.ack_job(job_id)
                    log_event(
                        logger,
                        "worker_job_skipped",
                        service="worker",
                        crawl_job_id=job_id,
                        result=status or "missing",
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
            await manager.shutdown()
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
