"""Worker/scheduler authorization revalidation tests (0.3.0)."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import func, select

from app.models import (
    CrawlJob,
    CrawlReservation,
    CrawlSchedule,
    CrawlTask,
    Workspace,
    WorkspaceMember,
    utcnow,
)
from app.services.scheduler import run_due_schedules
from tests.conftest import (
    create_workspace,
    make_settings,
    register_user,
    running_unsigned_client,
)
from tests.test_crawler import FakeCrawlerFetcher, wait_for_job
from tests.test_queue_reliability import FakeQueueBridge
from tests.test_workspace_isolation import page_html

URL = "https://authz-bg.test/page"
OWNER = {
    "email": "bg-owner@example.test",
    "display_name": "BG Owner",
    "password": "OwnerPassw0rd!1",
}
MEMBER = {
    "email": "bg-member@example.test",
    "display_name": "BG Member",
    "password": "MemberPassw0rd!1",
}


async def _new_client(app: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def test_redis_worker_and_scheduler_stop_after_initiator_loses_write_access(
    tmp_path: Path,
) -> None:
    directory = tmp_path / "bg-authz"
    directory.mkdir()
    bridge = FakeQueueBridge()
    fetcher = FakeCrawlerFetcher(pages={URL: {"html": page_html("BG", "BG desc", "BG content " * 20)}})
    settings = make_settings(
        directory,
        crawler_mode="redis",
        redis_enabled=True,
        scheduler_enabled=False,
        queue_reconcile_interval_s=0,
    )
    async with running_unsigned_client(settings, fetcher=fetcher, redis_bridge=bridge) as (
        owner,
        app,
    ):
        await register_user(owner, **OWNER)
        ws = await create_workspace(owner, "BG authz")
        ws_id = ws["id"]
        async with await _new_client(app) as member:
            member_data = await register_user(member, **MEMBER)
            member_id = member_data["user"]["id"]
            added = await owner.post(
                f"/api/workspaces/{ws_id}/members", json={"email": MEMBER["email"], "role": "member"}
            )
            assert added.status_code == 201

            # Member can create a crawl (queued to Redis bridge) and a schedule.
            started = await member.post(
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
            assert started.status_code == 201, started.text
            job_id = started.json()["id"]
            assert started.json()["queue"] == "redis"
            assert job_id in bridge.queue

            schedule_response = await member.put(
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
            assert schedule_response.status_code == 200, schedule_response.text
            schedule_id = schedule_response.json()["id"]
            async with app.state.session_factory() as session:
                schedule = await session.get(CrawlSchedule, schedule_id)
                assert schedule is not None
                assert schedule.created_by_user_id == member_id
                job = await session.get(CrawlJob, job_id)
                assert job is not None and job.created_by_user_id == member_id

            # Demote initiator to viewer: queued job and due schedule must be revoked.
            demoted = await owner.patch(
                f"/api/workspaces/{ws_id}/members/{member_id}", json={"role": "viewer"}
            )
            assert demoted.status_code == 200

            app.state.crawl_manager.trigger(job_id)
            job_view = await wait_for_job(
                owner, job_id, lambda item: item["status"] in {"failed", "cancelled", "completed"}
            )
            assert job_view["status"] == "failed"
            assert "Доступ" in (job_view["error"] or "")
            event_types = [event["event_type"] for event in job_view["events"]]
            assert "job_authorization_revoked" in event_types
            assert job_view["pages_fetched"] == 0
            async with app.state.session_factory() as session:
                assert await session.get(CrawlReservation, ws_id) is None
                tasks = (await session.scalars(select(CrawlTask).where(CrawlTask.job_id == job_id))).all()
                assert all(task.status == "skipped" for task in tasks)
                assert all(task.error == "authorization_revoked" for task in tasks)

            moment = utcnow().replace(microsecond=0) + timedelta(minutes=2)
            async with app.state.session_factory() as session:
                schedule = await session.get(CrawlSchedule, schedule_id)
                assert schedule is not None
                schedule.next_run_at = moment - timedelta(minutes=1)
                await session.commit()
            started_ids = await run_due_schedules(
                app.state.session_factory,
                settings,
                app.state.crawl_manager,
                now=moment,
            )
            assert started_ids == []
            async with app.state.session_factory() as session:
                schedule = await session.get(CrawlSchedule, schedule_id)
                assert schedule is not None
                assert schedule.enabled is False
                assert schedule.status == "disabled"
                assert "прав" in (schedule.last_error or "")
                job_count = await session.scalar(
                    select(func.count()).select_from(CrawlJob).where(CrawlJob.workspace_id == ws_id)
                )
                assert job_count == 1


async def test_workspace_without_active_writer_blocks_legacy_job(tmp_path: Path) -> None:
    directory = tmp_path / "legacy-bg"
    directory.mkdir()
    settings = make_settings(directory, scheduler_enabled=False, queue_reconcile_interval_s=0)
    async with running_unsigned_client(settings) as (client, app):
        await register_user(client, **OWNER)
        async with await _new_client(app) as second:
            viewer_data = await register_user(second, **MEMBER)
            ws = await create_workspace(client, "Legacy writer check")
            # Directly create an orphan preview-style workspace with only a viewer
            # membership and a legacy job without an initiator.
            async with app.state.session_factory() as session:
                workspace = Workspace(title="Viewer-only legacy")
                session.add(workspace)
                await session.flush()
                session.add(
                    WorkspaceMember(
                        workspace_id=workspace.id,
                        user_id=viewer_data["user"]["id"],
                        role="viewer",
                        created_at=utcnow(),
                        updated_at=utcnow(),
                    )
                )
                job = CrawlJob(
                    workspace_id=workspace.id,
                    root_url=URL,
                    status="queued",
                    max_depth=0,
                    max_pages=1,
                    max_pages_per_domain=1,
                    follow_external=False,
                    request_delay_ms=0,
                    created_by_user_id=None,
                )
                session.add(job)
                await session.flush()
                session.add(
                    CrawlTask(
                        job_id=job.id,
                        url=URL,
                        normalized_url=URL,
                        url_hash=f"hash-{job.id}",
                        domain="authz-bg.test",
                        status="queued",
                    )
                )
                await session.commit()
                job_id = job.id
                # Also a legacy job in a workspace with an active owner is allowed.
                active_job = CrawlJob(
                    workspace_id=ws["id"],
                    root_url=URL,
                    status="queued",
                    max_depth=0,
                    max_pages=1,
                    max_pages_per_domain=1,
                    follow_external=False,
                    request_delay_ms=0,
                    created_by_user_id=None,
                )
                session.add(active_job)
                await session.flush()
                session.add(
                    CrawlTask(
                        job_id=active_job.id,
                        url=URL,
                        normalized_url=URL,
                        url_hash=f"hash-{active_job.id}",
                        domain="authz-bg.test",
                        status="queued",
                    )
                )
                await session.commit()
                allowed_job_id = active_job.id

            fetcher = FakeCrawlerFetcher(pages={URL: {"html": page_html("Allowed", "desc", "content " * 20)}})
            app.state.crawl_manager.fetcher = fetcher
            app.state.crawl_manager.robots = type(app.state.crawl_manager.robots)(fetcher, settings)
            app.state.crawl_manager.trigger(job_id)
            for _ in range(200):
                async with app.state.session_factory() as session:
                    row = await session.get(CrawlJob, job_id)
                    assert row is not None
                    if row.status in {"failed", "cancelled", "completed"}:
                        break
                await asyncio.sleep(0.02)
            async with app.state.session_factory() as session:
                row = await session.get(CrawlJob, job_id)
                assert row is not None and row.status == "failed"
                assert "Доступ" in (row.error or "")

            app.state.crawl_manager.trigger(allowed_job_id)
            allowed_view = await wait_for_job(
                client,
                allowed_job_id,
                lambda item: item["status"] in {"failed", "cancelled", "completed"},
            )
            assert allowed_view["status"] == "completed"
