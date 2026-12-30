"""R-01: Redis queue reliability, idempotent enqueue, DB reconciliation and outage handling."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import func, select

from app.db import create_engine, create_session_factory, init_database
from app.models import CrawlJob, CrawlReservation, CrawlTask, Workspace, utcnow
from app.services.queue_recovery import reconcile_queued_jobs, recover_worker_queue_state
from tests.conftest import create_workspace, make_settings, running_client
from tests.test_crawler import FakeCrawlerFetcher, wait_for_job
from tests.test_workspace_isolation import page_html

URL = "https://queue.test/page"


class FakeQueueBridge:
    """In-memory Redis-like bridge covering the queue/cache protocol."""

    def __init__(self) -> None:
        self.connected = True
        self.fail_enqueue = False
        self.last_error: str | None = None
        self.queue: list[str] = []
        self.processing: list[str] = []
        self.enqueued_calls: list[str] = []
        self.ack_calls: list[str] = []

    async def connect(self) -> bool:
        self.connected = True
        return True

    async def close(self) -> None:
        self.connected = False

    async def enqueue_job(self, job_id: str) -> bool:
        self.enqueued_calls.append(job_id)
        if self.fail_enqueue:
            self.last_error = (
                "redis enqueue failed api_key=FAKE_API_TOKEN_123 "
                "redis://atlas:SUPER_SECRET_TEST_PASSWORD@127.0.0.1:6379/0"
            )
            return False
        if job_id not in self.queue and job_id not in self.processing:
            self.queue.append(job_id)
        self.last_error = None
        return True

    async def _contains(self, items: list[str], job_id: str) -> bool:
        return job_id in items

    async def queue_items(self) -> list[str]:
        return list(self.queue)

    async def processing_items(self) -> list[str]:
        return list(self.processing)

    async def ack_job(self, job_id: str) -> bool:
        self.ack_calls.append(job_id)
        if job_id in self.processing:
            self.processing.remove(job_id)
        return True

    async def requeue_inflight(self, preserve: set[str] | None = None) -> int:
        keep = set(preserve or set())
        moved = 0
        for item in list(self.processing):
            if item in keep:
                continue
            self.processing.remove(item)
            if item not in self.queue:
                self.queue.append(item)
            moved += 1
        return moved

    async def dequeue_job(self, timeout: int = 2) -> str | None:
        if not self.queue:
            return None
        item = self.queue.pop(0)
        if item not in self.processing:
            self.processing.append(item)
        return item

    async def queue_length(self) -> int:
        return len(self.queue)

    async def processing_length(self) -> int:
        return len(self.processing)


async def _seed_job(
    session_factory: Any,
    workspace_id: str,
    *,
    url: str,
    status: str = "queued",
    worker_id: str | None = None,
    lease_until: Any = None,
    task_status: str = "queued",
) -> tuple[str, str]:
    async with session_factory() as session:
        job = CrawlJob(
            workspace_id=workspace_id,
            root_url=url,
            status=status,
            worker_id=worker_id,
            lease_until=lease_until,
            max_depth=0,
            max_pages=1,
            max_pages_per_domain=1,
            follow_external=False,
            request_delay_ms=0,
        )
        session.add(job)
        await session.flush()
        task = CrawlTask(
            job_id=job.id,
            url=url,
            normalized_url=url,
            url_hash=f"hash-{job.id}",
            domain="queue.test",
            status=task_status,
        )
        session.add(task)
        await session.commit()
        return job.id, task.id


async def test_recovery_preserves_live_jobs_and_reconciles_queued_db_jobs(
    tmp_path: Path,
) -> None:
    settings = make_settings(
        tmp_path,
        scheduler_enabled=False,
        queue_reconcile_interval_s=0,
    )
    engine = create_engine(settings.database_url)
    await init_database(engine)
    session_factory = create_session_factory(engine)
    bridge = FakeQueueBridge()
    try:
        async with session_factory() as session:
            workspace = Workspace(title="Queue recovery")
            session.add(workspace)
            await session.commit()
            ws_id = workspace.id
        now = utcnow().replace(microsecond=0)
        live_id, live_task = await _seed_job(
            session_factory,
            ws_id,
            url="https://queue.test/live",
            status="running",
            worker_id="worker-live",
            lease_until=now + timedelta(seconds=60),
            task_status="running",
        )
        expired_id, expired_task = await _seed_job(
            session_factory,
            ws_id,
            url="https://queue.test/expired",
            status="running",
            worker_id="worker-dead",
            lease_until=now - timedelta(seconds=60),
            task_status="running",
        )
        paused_id, _ = await _seed_job(
            session_factory,
            ws_id,
            url="https://queue.test/paused",
            status="paused",
        )
        terminal_id, _ = await _seed_job(
            session_factory,
            ws_id,
            url="https://queue.test/done",
            status="completed",
            task_status="fetched",
        )
        missing_id, _ = await _seed_job(
            session_factory,
            ws_id,
            url="https://queue.test/missing",
            status="queued",
        )
        already_id, _ = await _seed_job(
            session_factory,
            ws_id,
            url="https://queue.test/already",
            status="queued",
        )
        bridge.processing = [live_id, expired_id, paused_id, terminal_id]
        bridge.queue = [already_id]

        stats = await recover_worker_queue_state(session_factory, bridge)
        assert stats["recovered"] == 1
        assert stats["requeued"] == 1
        assert stats["acked"] == 2
        assert stats["enqueued"] == 1
        assert set(bridge.queue) == {already_id, missing_id, expired_id}
        assert len(bridge.queue) == 3  # no duplicates
        # Live job stays in-flight; paused/terminal items were acked away.
        assert bridge.processing == [live_id]
        assert set(bridge.ack_calls) >= {paused_id, terminal_id}

        async with session_factory() as session:
            live = await session.get(CrawlJob, live_id)
            assert live is not None and live.status == "running"
            assert live.worker_id == "worker-live"
            assert live.lease_until == now + timedelta(seconds=60)
            live_task_row = await session.get(CrawlTask, live_task)
            assert live_task_row is not None and live_task_row.status == "running"
            expired = await session.get(CrawlJob, expired_id)
            assert expired is not None and expired.status == "queued"
            assert expired.worker_id is None and expired.lease_until is None
            expired_task_row = await session.get(CrawlTask, expired_task)
            assert expired_task_row is not None and expired_task_row.status == "queued"
            for job_id in (expired_id, missing_id, already_id):
                job = await session.get(CrawlJob, job_id)
                assert job is not None
                assert job.enqueued_at is not None and job.queue_error is None
            paused = await session.get(CrawlJob, paused_id)
            assert paused is not None and paused.status == "paused"

        # Second tick is a no-op (idempotent, no duplicate queue entries).
        stats_again = await recover_worker_queue_state(session_factory, bridge)
        assert stats_again["recovered"] == 0
        assert stats_again["requeued"] == 0
        assert stats_again["acked"] == 0
        assert stats_again["enqueued"] == 0
        assert sorted(bridge.queue) == sorted([already_id, missing_id, expired_id])

        # Redis loss (flush/restart without persistence): queued DB jobs are found
        # and re-enqueued; the live running job is not duplicated into the queue.
        bridge.queue.clear()
        bridge.processing.clear()
        stats_refill = await recover_worker_queue_state(session_factory, bridge)
        assert stats_refill["enqueued"] == 3
        assert set(bridge.queue) == {expired_id, missing_id, already_id}
        assert len(bridge.queue) == 3
        assert await reconcile_queued_jobs(session_factory, bridge) == []

        # Enqueue failure is recorded in the DB (sanitized), then cleared on success.
        failing_id, _ = await _seed_job(
            session_factory,
            ws_id,
            url="https://queue.test/failing",
            status="queued",
        )
        bridge.fail_enqueue = True
        assert await reconcile_queued_jobs(session_factory, bridge) == []
        async with session_factory() as session:
            failing = await session.get(CrawlJob, failing_id)
            assert failing is not None
            assert failing.enqueued_at is None
            assert failing.queue_error
            assert "[redacted]" in failing.queue_error
            assert "FAKE_API_TOKEN_123" not in failing.queue_error
            assert "SUPER_SECRET_TEST_PASSWORD" not in failing.queue_error
        bridge.fail_enqueue = False
        assert await reconcile_queued_jobs(session_factory, bridge) == [failing_id]
        async with session_factory() as session:
            failing = await session.get(CrawlJob, failing_id)
            assert failing is not None
            assert failing.queue_error is None and failing.enqueued_at is not None
        assert failing_id in bridge.queue

        # preserve_ids prevents moving a job that a live worker is just handling.
        preserved_id, _ = await _seed_job(
            session_factory,
            ws_id,
            url="https://queue.test/preserved",
            status="queued",
        )
        if preserved_id in bridge.queue:
            bridge.queue.remove(preserved_id)
        bridge.processing.append(preserved_id)
        stats_preserve = await recover_worker_queue_state(
            session_factory, bridge, preserve_ids={preserved_id}
        )
        assert stats_preserve["requeued"] == 0
        assert preserved_id in bridge.processing
        assert preserved_id not in bridge.queue
        stats_release = await recover_worker_queue_state(session_factory, bridge)
        assert stats_release["requeued"] == 1
        assert preserved_id not in bridge.processing
        assert bridge.queue.count(preserved_id) == 1
    finally:
        await bridge.close()
        await engine.dispose()


async def test_api_dispatch_enqueue_failure_records_db_state_and_inline_fallback(
    tmp_path: Path,
) -> None:
    directory = tmp_path / "queue-api"
    directory.mkdir()
    bridge = FakeQueueBridge()
    bridge.fail_enqueue = True
    started = asyncio.Event()
    release = asyncio.Event()

    async def on_fetch(url: str, _fetcher: Any) -> None:
        if url == URL:
            started.set()
            await asyncio.wait_for(release.wait(), timeout=5)

    fetcher = FakeCrawlerFetcher(
        pages={URL: {"html": page_html("Queue API", "Queue desc", "Queue content " * 20)}},
        on_fetch=on_fetch,
    )
    settings = make_settings(
        directory,
        crawler_mode="redis",
        redis_enabled=True,
        scheduler_enabled=False,
        queue_reconcile_interval_s=0,
        crawler_request_delay_ms=0,
    )
    async with running_client(settings, fetcher=fetcher, redis_bridge=bridge) as (client, app):
        ws = await create_workspace(client, "Queue API")
        ws_id = ws["id"]
        started_resp = await client.post(
            f"/api/workspaces/{ws_id}/crawl",
            json={
                "url": URL,
                "max_depth": 0,
                "max_pages": 1,
                "max_pages_per_domain": 1,
                "follow_external": False,
                "request_delay_ms": 250,
            },
        )
        assert started_resp.status_code == 201, started_resp.text
        payload = started_resp.json()
        job_id = payload["id"]
        assert payload["queue"] == "inline"
        await asyncio.wait_for(started.wait(), timeout=5)
        queued_view = (await client.get(f"/api/crawl/jobs/{job_id}")).json()
        assert queued_view["queue_error"]
        assert "[redacted]" in queued_view["queue_error"]
        assert "FAKE_API_TOKEN_123" not in queued_view["queue_error"]
        assert "SUPER_SECRET_TEST_PASSWORD" not in queued_view["queue_error"]
        assert queued_view["enqueued_at"] is None
        async with app.state.session_factory() as session:
            reservation = await session.get(CrawlReservation, ws_id)
            assert reservation is not None and reservation.job_id == job_id
            row = await session.get(CrawlJob, job_id)
            assert row is not None and row.status in {"queued", "running"}

        release.set()
        completed = await wait_for_job(client, job_id, lambda item: item["status"] == "completed")
        assert completed["pages_fetched"] == 1
        assert "FAKE_API_TOKEN_123" not in str(completed)
        async with app.state.session_factory() as session:
            assert await session.get(CrawlReservation, ws_id) is None
            assert (
                await session.scalar(
                    select(func.count())
                    .select_from(CrawlReservation)
                    .where(CrawlReservation.workspace_id == ws_id)
                )
                == 0
            )

        # Redis recovers: next crawl is enqueued once, duplicate dispatch is idempotent.
        bridge.fail_enqueue = False
        second = await client.post(
            f"/api/workspaces/{ws_id}/crawl",
            json={
                "url": URL,
                "max_depth": 0,
                "max_pages": 1,
                "max_pages_per_domain": 1,
                "follow_external": False,
                "request_delay_ms": 250,
            },
        )
        assert second.status_code == 201, second.text
        second_job = second.json()
        assert second_job["queue"] == "redis"
        assert second_job["enqueued_at"] is not None
        assert second_job["queue_error"] is None
        assert bridge.queue.count(second_job["id"]) == 1
        # Repeated enqueue/dispatch must not add duplicates.
        assert await bridge.enqueue_job(second_job["id"]) is True
        assert await app.state.crawl_manager.dispatch(second_job["id"]) == "redis"
        assert bridge.queue.count(second_job["id"]) == 1
        async with app.state.session_factory() as session:
            reservation = await session.get(CrawlReservation, ws_id)
            assert reservation is not None and reservation.job_id == second_job["id"]
        # Simulate standalone worker delivery.
        dequeued = await bridge.dequeue_job(timeout=1)
        assert dequeued == second_job["id"]
        app.state.crawl_manager.trigger(second_job["id"])
        done = await wait_for_job(client, second_job["id"], lambda item: item["status"] == "completed")
        assert done["pages_fetched"] == 1
        assert await bridge.ack_job(second_job["id"]) is True
        async with app.state.session_factory() as session:
            assert await session.get(CrawlReservation, ws_id) is None
