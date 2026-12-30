"""R-04: atomic workspace crawl reservation shared by API and scheduler."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import func, select

from app.models import CrawlEvent, CrawlJob, CrawlReservation, CrawlSchedule, CrawlTask, Workspace, utcnow
from app.services.scheduler import run_due_schedules
from tests.conftest import create_workspace, make_settings, running_client
from tests.test_crawler import FakeCrawlerFetcher, wait_for_job
from tests.test_workspace_isolation import page_html

URL = "https://reserve.test/"


def _crawl_body(url: str = URL) -> dict[str, Any]:
    return {
        "url": url,
        "max_depth": 0,
        "max_pages": 1,
        "max_pages_per_domain": 1,
        "follow_external": False,
        "request_delay_ms": 250,
    }


async def test_atomic_reservation_blocks_concurrent_starts_and_releases(tmp_path: Path) -> None:
    directory = tmp_path / "reserve-race"
    directory.mkdir()
    gate = asyncio.Event()

    async def on_fetch(url: str, _fetcher: Any) -> None:
        if url == URL:
            await asyncio.wait_for(gate.wait(), timeout=10)

    fetcher = FakeCrawlerFetcher(
        pages={URL: {"html": page_html("Reserve", "Reserve desc", "Reserve content " * 20)}},
        on_fetch=on_fetch,
    )
    settings = make_settings(
        directory,
        scheduler_enabled=False,
        queue_reconcile_interval_s=0,
    )
    async with running_client(settings, fetcher=fetcher) as (client, app):
        ws = await create_workspace(client, "Reserve race")
        ws_id = ws["id"]

        # Rejected validation never creates a job or reservation.
        invalid = await client.post(
            f"/api/workspaces/{ws_id}/crawl",
            json=_crawl_body("http://127.0.0.1/secret"),
        )
        assert invalid.status_code == 422
        async with app.state.session_factory() as session:
            assert await session.scalar(select(func.count()).select_from(CrawlJob)) == 0
            assert await session.scalar(select(func.count()).select_from(CrawlReservation)) == 0

        responses = await asyncio.gather(
            *(client.post(f"/api/workspaces/{ws_id}/crawl", json=_crawl_body()) for _ in range(8))
        )
        statuses = [response.status_code for response in responses]
        assert statuses.count(201) == 1, statuses
        assert statuses.count(409) == 7, statuses
        winner = next(response for response in responses if response.status_code == 201).json()
        for response in responses:
            if response.status_code == 409:
                assert "активный" in response.json()["detail"]
        async with app.state.session_factory() as session:
            jobs = (await session.scalars(select(CrawlJob).where(CrawlJob.workspace_id == ws_id))).all()
            assert len(jobs) == 1 and jobs[0].id == winner["id"]
            reservations = (await session.scalars(select(CrawlReservation))).all()
            assert len(reservations) == 1
            assert reservations[0].workspace_id == ws_id
            assert reservations[0].job_id == winner["id"]

        # While the job is active, a rerun or manual schedule run is rejected too.
        schedule = await client.put(
            f"/api/workspaces/{ws_id}/schedule",
            json={
                "enabled": True,
                "root_url": URL,
                "interval_minutes": 60,
                "timezone": "UTC",
                "max_depth": 0,
                "max_pages": 1,
                "max_pages_per_domain": 1,
                "follow_external": False,
                "request_delay_ms": 250,
            },
        )
        assert schedule.status_code == 200, schedule.text
        blocked_rerun = await client.post(f"/api/crawl/jobs/{winner['id']}/rerun")
        assert blocked_rerun.status_code == 409
        blocked_run_now = await client.post(f"/api/workspaces/{ws_id}/schedule/run-now")
        assert blocked_run_now.status_code == 409

        gate.set()
        completed = await wait_for_job(client, winner["id"], lambda item: item["status"] == "completed")
        assert completed["pages_fetched"] == 1
        async with app.state.session_factory() as session:
            assert await session.scalar(select(func.count()).select_from(CrawlReservation)) == 0

        again = await client.post(f"/api/workspaces/{ws_id}/crawl", json=_crawl_body())
        assert again.status_code == 201, again.text
        finished = await wait_for_job(client, again.json()["id"], lambda item: item["status"] == "completed")
        assert finished["pages_fetched"] == 1
        async with app.state.session_factory() as session:
            assert await session.scalar(select(func.count()).select_from(CrawlReservation)) == 0


async def test_scheduler_and_manual_starts_share_atomic_reservation(tmp_path: Path) -> None:
    directory = tmp_path / "reserve-sched-race"
    directory.mkdir()
    gate = asyncio.Event()

    async def on_fetch(url: str, _fetcher: Any) -> None:
        if url == URL:
            await asyncio.wait_for(gate.wait(), timeout=10)

    fetcher = FakeCrawlerFetcher(
        pages={URL: {"html": page_html("Sched race", "Sched desc", "Sched content " * 20)}},
        on_fetch=on_fetch,
    )
    settings = make_settings(
        directory,
        scheduler_enabled=False,
        queue_reconcile_interval_s=0,
    )
    async with running_client(settings, fetcher=fetcher) as (client, app):
        session_factory = app.state.session_factory
        manager = app.state.crawl_manager
        for round_index in range(2):
            gate = asyncio.Event()
            ws = await create_workspace(client, f"Sched race {round_index}")
            ws_id = ws["id"]
            schedule_resp = await client.put(
                f"/api/workspaces/{ws_id}/schedule",
                json={
                    "enabled": True,
                    "root_url": URL,
                    "interval_minutes": 15,
                    "timezone": "UTC",
                    "max_depth": 0,
                    "max_pages": 1,
                    "max_pages_per_domain": 1,
                    "follow_external": False,
                    "request_delay_ms": 250,
                },
            )
            assert schedule_resp.status_code == 200, schedule_resp.text
            async with session_factory() as session:
                row = await session.get(CrawlSchedule, schedule_resp.json()["id"])
                assert row is not None
                row.next_run_at = utcnow().replace(tzinfo=None, microsecond=0) - timedelta(minutes=1)
                await session.commit()

            async def api_start(workspace_id: str = ws_id) -> Any:
                return await client.post(f"/api/workspaces/{workspace_id}/crawl", json=_crawl_body())

            async def api_run_now(workspace_id: str = ws_id) -> Any:
                return await client.post(f"/api/workspaces/{workspace_id}/schedule/run-now")

            api_crawl, api_now, sched_a, sched_b = await asyncio.gather(
                api_start(),
                api_run_now(),
                run_due_schedules(session_factory, settings, manager),
                run_due_schedules(session_factory, settings, manager),
            )
            assert api_crawl.status_code in {201, 409}, api_crawl.text
            assert api_now.status_code in {200, 409}, api_now.text
            created_ids: list[str] = []
            if api_crawl.status_code == 201:
                created_ids.append(api_crawl.json()["id"])
            if api_now.status_code == 200:
                created_ids.append(api_now.json()["id"])
            created_ids.extend(sched_a)
            created_ids.extend(sched_b)
            assert len(set(created_ids)) == 1, (
                round_index,
                api_crawl.status_code,
                api_now.status_code,
                sched_a,
                sched_b,
            )
            job_id = created_ids[0]
            async with session_factory() as session:
                jobs = (await session.scalars(select(CrawlJob).where(CrawlJob.workspace_id == ws_id))).all()
                assert [job.id for job in jobs] == [job_id]
                reservations = (
                    await session.scalars(
                        select(CrawlReservation).where(CrawlReservation.workspace_id == ws_id)
                    )
                ).all()
                assert len(reservations) == 1 and reservations[0].job_id == job_id
            gate.set()
            await wait_for_job(client, job_id, lambda item: item["status"] == "completed")
            async with session_factory() as session:
                assert await session.get(CrawlReservation, ws_id) is None
                # If the manual start won, the schedule is still due: disable it so
                # the next round's scheduler ticks only see the next workspace.
                row = await session.get(CrawlSchedule, schedule_resp.json()["id"])
                if row is not None:
                    row.enabled = False
                await session.commit()


async def test_stale_reservation_self_heals_and_restart_requeues_jobs(tmp_path: Path) -> None:
    directory = tmp_path / "reserve-restart"
    directory.mkdir()
    pages = {URL: {"html": page_html("Restart", "Restart desc", "Restart content " * 20)}}
    fetcher = FakeCrawlerFetcher(pages=pages)
    settings = make_settings(
        directory,
        scheduler_enabled=False,
        queue_reconcile_interval_s=0,
    )
    async with running_client(settings, fetcher=fetcher) as (client, app):
        ws = await create_workspace(client, "Reservation restart")
        ws_id = ws["id"]
        ws2 = await create_workspace(client, "Reservation restart two")
        ws2_id = ws2["id"]
        now = utcnow()
        # Stale reservation with no job must not block a new start.
        async with app.state.session_factory() as session:
            session.add(CrawlReservation(workspace_id=ws_id, job_id=None, created_at=now))
            await session.commit()
        first = await client.post(f"/api/workspaces/{ws_id}/crawl", json=_crawl_body())
        assert first.status_code == 201, first.text
        await wait_for_job(client, first.json()["id"], lambda item: item["status"] == "completed")

        # Stale reservation pointing at a terminal job is also cleaned atomically.
        async with app.state.session_factory() as session:
            terminal = CrawlJob(
                workspace_id=ws_id,
                root_url=URL,
                status="completed",
                max_depth=0,
                max_pages=1,
                max_pages_per_domain=1,
                follow_external=False,
                request_delay_ms=250,
                finished_at=now,
            )
            session.add(terminal)
            await session.flush()
            session.add(CrawlReservation(workspace_id=ws_id, job_id=terminal.id, created_at=now))
            await session.commit()
        second = await client.post(f"/api/workspaces/{ws_id}/crawl", json=_crawl_body())
        assert second.status_code == 201, second.text
        await wait_for_job(client, second.json()["id"], lambda item: item["status"] == "completed")
        async with app.state.session_factory() as session:
            assert await session.get(CrawlReservation, ws_id) is None

        # Seed two unfinished jobs with reservations: one queued and one orphaned
        # running job (simulating a crash mid-crawl). The next process start must
        # requeue and run both without leaving stuck reservations.
        queued_id = await _seed_job_with_reservation(
            app.state.session_factory, ws_id, URL, status="queued", task_status="queued"
        )
        running_id = await _seed_job_with_reservation(
            app.state.session_factory,
            ws2_id,
            URL,
            status="running",
            task_status="running",
            worker_id="dead-worker",
        )

    async with running_client(settings, fetcher=fetcher) as (client, app):
        queued_job = await wait_for_job(client, queued_id, lambda item: item["status"] == "completed")
        assert queued_job["pages_fetched"] == 1
        running_job = await wait_for_job(client, running_id, lambda item: item["status"] == "completed")
        assert running_job["pages_fetched"] == 1
        event_types = [event["event_type"] for event in running_job["events"]]
        assert "server_restart" in event_types
        assert "job_completed" in event_types
        async with app.state.session_factory() as session:
            assert await session.scalar(select(func.count()).select_from(CrawlReservation)) == 0
            for job_id in (queued_id, running_id):
                assert await session.get(CrawlJob, job_id) is not None


async def _seed_job_with_reservation(
    session_factory: Any,
    workspace_id: str,
    url: str,
    *,
    status: str,
    task_status: str,
    worker_id: str | None = None,
) -> str:

    now = utcnow()
    async with session_factory() as session:
        workspace = await session.get(Workspace, workspace_id)
        assert workspace is not None
        workspace.seed_url = url
        job = CrawlJob(
            workspace_id=workspace_id,
            root_url=url,
            status=status,
            worker_id=worker_id,
            lease_until=now + timedelta(seconds=60) if worker_id else None,
            max_depth=0,
            max_pages=1,
            max_pages_per_domain=1,
            follow_external=False,
            request_delay_ms=250,
            started_at=now if status == "running" else None,
        )
        session.add(job)
        await session.flush()
        task = CrawlTask(
            job_id=job.id,
            url=url,
            normalized_url=url,
            url_hash=f"hash-{job.id}",
            domain="reserve.test",
            status=task_status,
        )
        session.add(task)
        session.add(CrawlReservation(workspace_id=workspace_id, job_id=job.id, created_at=now))
        session.add(
            CrawlEvent(
                job_id=job.id,
                level="info",
                event_type="seeded",
                message="seeded",
                data={},
                created_at=now,
            )
        )
        await session.commit()
        return job.id
