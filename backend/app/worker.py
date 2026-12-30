"""Standalone crawler worker for Redis queue mode (`python -m app.worker`).

In Docker Compose the API enqueues crawl job ids into Redis and this process
consumes them. The worker runs independently of user HTTP requests. Local
development keeps `CRAWLER_MODE=inline`, where the API process runs the same
CrawlManager as an in-process background task and Redis is optional.
"""

from __future__ import annotations

import asyncio
import logging
import signal
from contextlib import suppress

from .config import Settings, get_settings
from .db import create_engine, create_session_factory, init_database
from .services.crawler import CrawlManager, recover_interrupted_jobs
from .services.redis_bridge import RedisBridge

logger = logging.getLogger("atlas.worker")


async def run_worker(
    settings: Settings | None = None,
    *,
    stop_event: asyncio.Event | None = None,
    max_empty_polls: int | None = None,
) -> int:
    """Consume crawl job ids from Redis until stopped. Returns jobs triggered."""
    app_settings = settings or get_settings()
    engine = create_engine(app_settings.database_url)
    session_factory = create_session_factory(engine)
    bridge = RedisBridge(app_settings)
    stop = stop_event or asyncio.Event()
    processed = 0
    manager: CrawlManager | None = None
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
        manager = CrawlManager(app_settings, session_factory, redis_bridge=bridge)
        logger.info("Crawler worker started; waiting for jobs in Redis queue")
        empty_polls = 0
        while not stop.is_set():
            job_id = await bridge.dequeue_job(timeout=2)
            if job_id:
                logger.info("Worker received crawl job %s", job_id)
                manager.trigger(job_id)
                processed += 1
                empty_polls = 0
            else:
                empty_polls += 1
                if max_empty_polls is not None and empty_polls >= max_empty_polls:
                    break
        return processed
    finally:
        if manager is not None:
            await manager.shutdown()
        await bridge.close()
        await engine.dispose()


async def _main() -> None:
    logging.basicConfig(
        level=getattr(logging, get_settings().log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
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
