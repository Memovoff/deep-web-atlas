"""Additional scheduler audit: missed ticks, shutdown and enqueue failures."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import func, select

from app.models import CrawlJob, CrawlReservation, CrawlSchedule, utcnow
from app.services.scheduler import run_due_schedules, scheduler_loop
from tests.conftest import create_workspace, make_settings, running_client
from tests.test_crawler import FakeCrawlerFetcher, wait_for_job
from tests.test_queue_reliability import FakeQueueBridge
from tests.test_workspace_isolation import page_html

URL = "https://scheduler-hardening.test/"


def _schedule_body() -> dict[str, Any]:
    return {
        "enabled": True,
        "root_url": URL,
        "interval_minutes": 15,
        "timezone": "Europe/Moscow",
        "max_depth": 0,
        "max_pages": 1,
        "max_pages_per_domain": 1,
        "follow_external": False,
        "request_delay_ms": 250,
    }


async def test_missed_tick_runs_once_without_flood_and_loop_honors_shutdown(
    tmp_path: Path,
) -> None:
    directory = tmp_path / "missed-tick"
    directory.mkdir()
    fetcher = FakeCrawlerFetcher(
        pages={URL: {"html": page_html("Sched", "Sched desc", "Sched content " * 20)}}
    )
    settings = make_settings(
        directory,
        scheduler_enabled=False,
        scheduler_poll_s=0.05,
        queue_reconcile_interval_s=0,
    )
    async with running_client(settings, fetcher=fetcher) as (client, app):
        ws = await create_workspace(client, "Missed tick")
        ws_id = ws["id"]
        created = await client.put(f"/api/workspaces/{ws_id}/schedule", json=_schedule_body())
        assert created.status_code == 200, created.text
        schedule_id = created.json()["id"]
        moment = utcnow().replace(tzinfo=None, microsecond=0)
        async with app.state.session_factory() as session:
            row = await session.get(CrawlSchedule, schedule_id)
            assert row is not None
            # The process was off for days: the schedule is far overdue.
            row.next_run_at = moment - timedelta(days=3)
            await session.commit()

        started = await run_due_schedules(
            app.state.session_factory,
            settings,
            app.state.crawl_manager,
            now=moment,
        )
        assert len(started) == 1
        job_id = started[0]
        async with app.state.session_factory() as session:
            row = await session.get(CrawlSchedule, schedule_id)
            assert row is not None
            # No catch-up flood: one run, next is fitted from "now".
            assert row.next_run_at == moment + timedelta(minutes=15)
            assert row.last_run_at == moment
            assert row.last_job_id == job_id
            assert row.last_error is None
        completed = await wait_for_job(client, job_id, lambda item: item["status"] == "completed")
        assert completed["pages_fetched"] == 1
        async with app.state.session_factory() as session:
            assert await session.get(CrawlReservation, ws_id) is None
            assert (
                await session.scalar(
                    select(func.count()).select_from(CrawlJob).where(CrawlJob.workspace_id == ws_id)
                )
                == 1
            )

        # A second tick shortly after is not due and creates nothing.
        assert (
            await run_due_schedules(
                app.state.session_factory,
                settings,
                app.state.crawl_manager,
                now=moment + timedelta(seconds=10),
            )
            == []
        )
        async with app.state.session_factory() as session:
            row = await session.get(CrawlSchedule, schedule_id)
            assert row is not None
            row.next_run_at = moment - timedelta(minutes=5)
            await session.commit()

        # Scheduler loop stops promptly when the shutdown event is already set.
        stop = asyncio.Event()
        stop.set()
        await asyncio.wait_for(
            scheduler_loop(
                settings,
                app.state.session_factory,
                app.state.crawl_manager,
                stop,
            ),
            timeout=1.0,
        )
        async with app.state.session_factory() as session:
            count = await session.scalar(
                select(func.count()).select_from(CrawlJob).where(CrawlJob.workspace_id == ws_id)
            )
            assert count == 1
            row = await session.get(CrawlSchedule, schedule_id)
            assert row is not None
            row.next_run_at = moment + timedelta(days=1)
            await session.commit()

        # Also verify a running loop wakes up and exits on stop during polling.
        stop2 = asyncio.Event()
        loop_task = asyncio.create_task(
            scheduler_loop(
                settings,
                app.state.session_factory,
                app.state.crawl_manager,
                stop2,
            )
        )
        await asyncio.sleep(0.02)
        stop2.set()
        await asyncio.wait_for(loop_task, timeout=1.0)
        async with app.state.session_factory() as session:
            count = await session.scalar(
                select(func.count()).select_from(CrawlJob).where(CrawlJob.workspace_id == ws_id)
            )
            assert count == 1


async def test_scheduler_enqueue_failure_records_state_and_runs_inline(tmp_path: Path) -> None:
    directory = tmp_path / "sched-enqueue-fail"
    directory.mkdir()
    bridge = FakeQueueBridge()
    bridge.fail_enqueue = True
    fetcher = FakeCrawlerFetcher(
        pages={URL: {"html": page_html("Sched fail", "Sched fail", "Sched fail " * 20)}}
    )
    settings = make_settings(
        directory,
        crawler_mode="redis",
        redis_enabled=True,
        scheduler_enabled=False,
        queue_reconcile_interval_s=0,
    )
    async with running_client(settings, fetcher=fetcher, redis_bridge=bridge) as (client, app):
        ws = await create_workspace(client, "Scheduler enqueue failure")
        ws_id = ws["id"]
        created = await client.put(f"/api/workspaces/{ws_id}/schedule", json=_schedule_body())
        assert created.status_code == 200, created.text
        schedule_id = created.json()["id"]
        moment = utcnow().replace(tzinfo=None, microsecond=0)
        async with app.state.session_factory() as session:
            row = await session.get(CrawlSchedule, schedule_id)
            assert row is not None
            row.next_run_at = moment - timedelta(minutes=1)
            await session.commit()

        started = await run_due_schedules(
            app.state.session_factory,
            settings,
            app.state.crawl_manager,
            now=moment,
        )
        assert len(started) == 1
        job_id = started[0]
        job = await wait_for_job(client, job_id, lambda item: item["status"] == "completed")
        assert job["pages_fetched"] == 1
        assert job["queue_error"]
        assert "[redacted]" in job["queue_error"]
        assert "FAKE_API_TOKEN_123" not in job["queue_error"]
        assert "SUPER_SECRET_TEST_PASSWORD" not in job["queue_error"]
        assert job["enqueued_at"] is None
        async with app.state.session_factory() as session:
            row = await session.get(CrawlSchedule, schedule_id)
            assert row is not None
            assert row.last_job_id == job_id and row.last_error is None
            assert await session.get(CrawlReservation, ws_id) is None
            count = await session.scalar(
                select(func.count()).select_from(CrawlJob).where(CrawlJob.workspace_id == ws_id)
            )
            assert count == 1
