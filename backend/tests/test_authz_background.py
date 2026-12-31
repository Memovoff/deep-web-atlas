"""Worker/scheduler authorization revalidation tests (0.3.0)."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import func, select

from app.api import workspaces as workspaces_api
from app.models import (
    CrawlEvent,
    CrawlJob,
    CrawlReservation,
    CrawlSchedule,
    CrawlTask,
    Edge,
    Node,
    Page,
    PageSnapshot,
    Workspace,
    WorkspaceMember,
    utcnow,
)
from app.services import authz as authz_service
from app.services import crawler as crawler_service
from app.services import scheduler as scheduler_service
from app.services.scheduler import run_due_schedules
from tests.authz_race import (
    assert_blocks_on_workspace_lock,
    finish_tasks,
    pause_after_lock,
    signal_before_lock,
)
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


async def test_crawler_revocation_during_blocked_fetch_discards_result(tmp_path: Path) -> None:
    """A mid-fetch demotion must prevent the fetched outcome from being persisted."""
    directory = tmp_path / "inflight-revocation"
    directory.mkdir()
    url = "https://authz-bg.test/in-flight"
    fetch_started = asyncio.Event()
    release_fetch = asyncio.Event()

    async def on_fetch(target: str, _fetcher: Any) -> None:
        if target == url:
            fetch_started.set()
            await asyncio.wait_for(release_fetch.wait(), timeout=10)

    fetcher = FakeCrawlerFetcher(
        pages={url: {"html": page_html("In-flight", "In-flight desc", "In-flight content " * 20)}},
        on_fetch=on_fetch,
    )
    settings = make_settings(directory, scheduler_enabled=False, queue_reconcile_interval_s=0)
    async with running_unsigned_client(settings, fetcher=fetcher) as (owner, app):
        await register_user(owner, **OWNER)
        ws = await create_workspace(owner, "In-flight revocation")
        ws_id = ws["id"]
        async with await _new_client(app) as member:
            member_data = await register_user(member, **MEMBER)
            member_id = member_data["user"]["id"]
            added = await owner.post(
                f"/api/workspaces/{ws_id}/members",
                json={"email": MEMBER["email"], "role": "member"},
            )
            assert added.status_code == 201
            started = await member.post(
                f"/api/workspaces/{ws_id}/crawl",
                json={
                    "url": url,
                    "max_depth": 0,
                    "max_pages": 1,
                    "max_pages_per_domain": 1,
                    "follow_external": False,
                    "request_delay_ms": 250,
                },
            )
            assert started.status_code == 201, started.text
            job_id = started.json()["id"]
            await asyncio.wait_for(fetch_started.wait(), timeout=5)
            control = app.state.crawl_manager._controls.get(job_id)
            assert control is not None and control.task is not None
            worker_task = control.task
            assert url in fetcher.calls
            # The fetch is blocked in flight; revoke write access before releasing it.
            demoted = await owner.patch(
                f"/api/workspaces/{ws_id}/members/{member_id}", json={"role": "viewer"}
            )
            assert demoted.status_code == 200
            release_fetch.set()
            await asyncio.wait_for(worker_task, timeout=5)

            async with app.state.session_factory() as session:
                job = await session.get(CrawlJob, job_id)
                assert job is not None
                assert job.status == "failed"
                assert job.error is not None and "Доступ" in job.error
                assert job.finished_at is not None
                assert job.worker_id is None and job.lease_until is None
                assert (job.pages_fetched, job.pages_failed, job.pages_skipped) == (0, 0, 0)
                assert await session.get(CrawlReservation, ws_id) is None
                tasks = (await session.scalars(select(CrawlTask).where(CrawlTask.job_id == job_id))).all()
                assert len(tasks) == 1
                assert tasks[0].status == "skipped"
                assert tasks[0].error == "authorization_revoked"
                assert tasks[0].processed_at is not None
                events = (await session.scalars(select(CrawlEvent).where(CrawlEvent.job_id == job_id))).all()
                revoked = [e for e in events if e.event_type == "job_authorization_revoked"]
                assert len(revoked) == 1
                assert revoked[0].data.get("reason") == "initiator_no_write_access"
                assert (
                    await session.scalar(
                        select(func.count()).select_from(Page).where(Page.workspace_id == ws_id)
                    )
                    == 0
                )
                assert (
                    await session.scalar(
                        select(func.count())
                        .select_from(PageSnapshot)
                        .where(PageSnapshot.workspace_id == ws_id)
                    )
                    == 0
                )
                assert (
                    await session.scalar(
                        select(func.count()).select_from(Edge).where(Edge.workspace_id == ws_id)
                    )
                    == 0
                )
                assert (
                    await session.scalar(
                        select(func.count()).select_from(Node).where(Node.canonical_key == url)
                    )
                    == 0
                )


async def test_crawler_prepare_claim_serializes_with_membership_lock(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Worker prepare/claim must wait on the workspace lock before authorizing."""
    directory = tmp_path / "crawler-claim-lock-race"
    directory.mkdir()
    url = "https://authz-bg.test/claim-race"
    bridge = FakeQueueBridge()
    fetcher = FakeCrawlerFetcher(pages={url: {"html": page_html("Claim", "desc", "content " * 20)}})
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
        ws = await create_workspace(owner, "Crawler claim lock race")
        ws_id = ws["id"]
        async with await _new_client(app) as member:
            member_data = await register_user(member, **MEMBER)
            member_id = member_data["user"]["id"]
            added = await owner.post(
                f"/api/workspaces/{ws_id}/members",
                json={"email": MEMBER["email"], "role": "member"},
            )
            assert added.status_code == 201
            started = await member.post(
                f"/api/workspaces/{ws_id}/crawl",
                json={
                    "url": url,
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

            revocation_entered = asyncio.Event()
            release_revocation = asyncio.Event()
            real_workspace_lock = workspaces_api.lock_workspace_for_authorization
            monkeypatch.setattr(
                workspaces_api,
                "lock_workspace_for_authorization",
                pause_after_lock(real_workspace_lock, revocation_entered, release_revocation),
            )
            revocation_task = asyncio.create_task(
                owner.patch(
                    f"/api/workspaces/{ws_id}/members/{member_id}",
                    json={"role": "viewer"},
                )
            )
            worker_task: asyncio.Task[Any] | None = None
            try:
                await asyncio.wait_for(revocation_entered.wait(), timeout=5)
                crawler_attempted = asyncio.Event()
                real_crawler_lock = getattr(
                    crawler_service,
                    "lock_workspace_for_authorization",
                    authz_service.lock_workspace_for_authorization,
                )
                monkeypatch.setattr(
                    crawler_service,
                    "lock_workspace_for_authorization",
                    signal_before_lock(real_crawler_lock, crawler_attempted),
                    raising=False,
                )
                app.state.crawl_manager.trigger(job_id)
                control = app.state.crawl_manager._controls.get(job_id)
                assert control is not None and control.task is not None
                worker_task = control.task
                await assert_blocks_on_workspace_lock(worker_task, crawler_attempted)
                assert url not in fetcher.calls
                release_revocation.set()
                revoked = await asyncio.wait_for(revocation_task, timeout=5)
                assert revoked.status_code == 200
                await asyncio.wait_for(worker_task, timeout=5)
            finally:
                release_revocation.set()
                await finish_tasks([revocation_task, worker_task])

            assert url not in fetcher.calls
            async with app.state.session_factory() as session:
                job = await session.get(CrawlJob, job_id)
                assert job is not None
                assert job.status == "failed"
                assert job.error is not None and "Доступ" in job.error
                assert (job.pages_fetched, job.pages_failed, job.pages_skipped) == (0, 0, 0)
                assert await session.get(CrawlReservation, ws_id) is None
                tasks = (await session.scalars(select(CrawlTask).where(CrawlTask.job_id == job_id))).all()
                assert len(tasks) == 1
                assert tasks[0].status == "skipped"
                assert tasks[0].error == "authorization_revoked"
                events = (await session.scalars(select(CrawlEvent).where(CrawlEvent.job_id == job_id))).all()
                assert [event.event_type for event in events].count("job_authorization_revoked") == 1
                assert (
                    await session.scalar(
                        select(func.count()).select_from(Page).where(Page.workspace_id == ws_id)
                    )
                    == 0
                )


async def test_crawler_final_persistence_serializes_with_membership_lock(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """After fetch, persistence must block on the workspace lock held by revocation."""
    directory = tmp_path / "crawler-lock-race"
    directory.mkdir()
    url = "https://authz-bg.test/lock-race"
    fetch_started = asyncio.Event()
    release_fetch = asyncio.Event()

    async def on_fetch(target: str, _fetcher: Any) -> None:
        if target == url:
            fetch_started.set()
            await asyncio.wait_for(release_fetch.wait(), timeout=10)

    fetcher = FakeCrawlerFetcher(
        pages={url: {"html": page_html("Lock race", "desc", "content " * 20)}},
        on_fetch=on_fetch,
    )
    settings = make_settings(directory, scheduler_enabled=False, queue_reconcile_interval_s=0)
    async with running_unsigned_client(settings, fetcher=fetcher) as (owner, app):
        await register_user(owner, **OWNER)
        ws = await create_workspace(owner, "Crawler lock race")
        ws_id = ws["id"]
        async with await _new_client(app) as member:
            member_data = await register_user(member, **MEMBER)
            member_id = member_data["user"]["id"]
            added = await owner.post(
                f"/api/workspaces/{ws_id}/members",
                json={"email": MEMBER["email"], "role": "member"},
            )
            assert added.status_code == 201
            started = await member.post(
                f"/api/workspaces/{ws_id}/crawl",
                json={
                    "url": url,
                    "max_depth": 0,
                    "max_pages": 1,
                    "max_pages_per_domain": 1,
                    "follow_external": False,
                    "request_delay_ms": 250,
                },
            )
            assert started.status_code == 201, started.text
            job_id = started.json()["id"]
            await asyncio.wait_for(fetch_started.wait(), timeout=5)
            control = app.state.crawl_manager._controls.get(job_id)
            assert control is not None and control.task is not None
            worker_task = control.task

            revocation_entered = asyncio.Event()
            release_revocation = asyncio.Event()
            real_workspace_lock = workspaces_api.lock_workspace_for_authorization
            monkeypatch.setattr(
                workspaces_api,
                "lock_workspace_for_authorization",
                pause_after_lock(real_workspace_lock, revocation_entered, release_revocation),
            )
            revocation_task = asyncio.create_task(
                owner.patch(
                    f"/api/workspaces/{ws_id}/members/{member_id}",
                    json={"role": "viewer"},
                )
            )
            try:
                await asyncio.wait_for(revocation_entered.wait(), timeout=5)
                crawler_attempted = asyncio.Event()
                real_crawler_lock = getattr(
                    crawler_service,
                    "lock_workspace_for_authorization",
                    authz_service.lock_workspace_for_authorization,
                )
                monkeypatch.setattr(
                    crawler_service,
                    "lock_workspace_for_authorization",
                    signal_before_lock(real_crawler_lock, crawler_attempted),
                    raising=False,
                )
                release_fetch.set()
                await assert_blocks_on_workspace_lock(worker_task, crawler_attempted)
                release_revocation.set()
                revoked = await asyncio.wait_for(revocation_task, timeout=5)
                assert revoked.status_code == 200
                await asyncio.wait_for(worker_task, timeout=5)
            finally:
                release_fetch.set()
                release_revocation.set()
                await finish_tasks([revocation_task, worker_task])

            async with app.state.session_factory() as session:
                job = await session.get(CrawlJob, job_id)
                assert job is not None
                assert job.status == "failed"
                assert job.error is not None and "Доступ" in job.error
                assert (job.pages_fetched, job.pages_failed, job.pages_skipped) == (0, 0, 0)
                assert await session.get(CrawlReservation, ws_id) is None
                tasks = (await session.scalars(select(CrawlTask).where(CrawlTask.job_id == job_id))).all()
                assert len(tasks) == 1
                assert tasks[0].status == "skipped"
                assert tasks[0].error == "authorization_revoked"
                events = (await session.scalars(select(CrawlEvent).where(CrawlEvent.job_id == job_id))).all()
                assert [event.event_type for event in events].count("job_authorization_revoked") == 1
                assert (
                    await session.scalar(
                        select(func.count()).select_from(Page).where(Page.workspace_id == ws_id)
                    )
                    == 0
                )
                assert (
                    await session.scalar(
                        select(func.count())
                        .select_from(PageSnapshot)
                        .where(PageSnapshot.workspace_id == ws_id)
                    )
                    == 0
                )
                assert (
                    await session.scalar(
                        select(func.count()).select_from(Edge).where(Edge.workspace_id == ws_id)
                    )
                    == 0
                )
                assert (
                    await session.scalar(
                        select(func.count()).select_from(Node).where(Node.canonical_key == url)
                    )
                    == 0
                )


async def test_scheduler_claim_serializes_with_membership_lock(tmp_path: Path, monkeypatch: Any) -> None:
    """Scheduler claim must wait for a concurrent membership transaction."""
    directory = tmp_path / "scheduler-lock-race"
    directory.mkdir()
    url = "https://scheduler-lock.test/"
    fetcher = FakeCrawlerFetcher(pages={url: {"html": page_html("Schedule", "desc", "content " * 20)}})
    settings = make_settings(directory, scheduler_enabled=False, queue_reconcile_interval_s=0)
    async with running_unsigned_client(settings, fetcher=fetcher) as (owner, app):
        await register_user(owner, **OWNER)
        ws = await create_workspace(owner, "Scheduler lock race")
        ws_id = ws["id"]
        async with await _new_client(app) as member:
            member_data = await register_user(member, **MEMBER)
            member_id = member_data["user"]["id"]
            added = await owner.post(
                f"/api/workspaces/{ws_id}/members",
                json={"email": MEMBER["email"], "role": "member"},
            )
            assert added.status_code == 201
            saved = await member.put(
                f"/api/workspaces/{ws_id}/schedule",
                json={
                    "enabled": True,
                    "root_url": url,
                    "interval_minutes": 60,
                    "timezone": "UTC",
                    "max_depth": 0,
                    "max_pages": 1,
                    "max_pages_per_domain": 1,
                    "follow_external": False,
                    "request_delay_ms": 250,
                },
            )
            assert saved.status_code == 200, saved.text
            schedule_id = saved.json()["id"]
            moment = utcnow().replace(microsecond=0) + timedelta(minutes=2)
            async with app.state.session_factory() as session:
                schedule = await session.get(CrawlSchedule, schedule_id)
                assert schedule is not None
                schedule.next_run_at = moment - timedelta(minutes=1)
                await session.commit()

            revocation_entered = asyncio.Event()
            release_revocation = asyncio.Event()
            real_workspace_lock = workspaces_api.lock_workspace_for_authorization
            monkeypatch.setattr(
                workspaces_api,
                "lock_workspace_for_authorization",
                pause_after_lock(real_workspace_lock, revocation_entered, release_revocation),
            )
            revocation_task = asyncio.create_task(
                owner.patch(
                    f"/api/workspaces/{ws_id}/members/{member_id}",
                    json={"role": "viewer"},
                )
            )
            scheduler_task: asyncio.Task[Any] | None = None
            try:
                await asyncio.wait_for(revocation_entered.wait(), timeout=5)
                scheduler_attempted = asyncio.Event()
                real_scheduler_lock = getattr(
                    scheduler_service,
                    "lock_workspace_for_authorization",
                    authz_service.lock_workspace_for_authorization,
                )
                monkeypatch.setattr(
                    scheduler_service,
                    "lock_workspace_for_authorization",
                    signal_before_lock(real_scheduler_lock, scheduler_attempted),
                    raising=False,
                )

                async def _no_stale_cleanup(_factory: Any) -> int:
                    return 0

                # Unrelated reservation cleanup is a separate transaction and
                # would itself contend for SQlite's write lock before the claim.
                monkeypatch.setattr(scheduler_service, "cleanup_stale_reservations", _no_stale_cleanup)
                scheduler_task = asyncio.create_task(
                    run_due_schedules(
                        app.state.session_factory,
                        settings,
                        app.state.crawl_manager,
                        now=moment,
                    )
                )
                await assert_blocks_on_workspace_lock(scheduler_task, scheduler_attempted)
                release_revocation.set()
                revoked = await asyncio.wait_for(revocation_task, timeout=5)
                assert revoked.status_code == 200
                started_ids = await asyncio.wait_for(scheduler_task, timeout=5)
                assert started_ids == []
            finally:
                release_revocation.set()
                await finish_tasks([revocation_task, scheduler_task])

            async with app.state.session_factory() as session:
                schedule = await session.get(CrawlSchedule, schedule_id)
                assert schedule is not None
                assert schedule.enabled is False
                assert schedule.status == "disabled"
                assert "прав" in (schedule.last_error or "")
                assert (
                    await session.scalar(
                        select(func.count()).select_from(CrawlJob).where(CrawlJob.workspace_id == ws_id)
                    )
                    == 0
                )
                assert await session.get(CrawlReservation, ws_id) is None


async def test_crawl_creation_rechecks_write_access_after_target_validation(tmp_path: Path) -> None:
    """Demotion during DNS/SSRF validation must reject job creation under the lock."""
    directory = tmp_path / "crawl-validation-race"
    directory.mkdir()
    url = "https://crawl-validation-race.test/"
    fetcher = FakeCrawlerFetcher(pages={url: {"html": page_html("Race", "desc", "content " * 20)}})
    settings = make_settings(directory, scheduler_enabled=False, queue_reconcile_interval_s=0)
    async with running_unsigned_client(settings, fetcher=fetcher) as (owner, app):
        await register_user(owner, **OWNER)
        ws = await create_workspace(owner, "Crawl validation race")
        ws_id = ws["id"]
        async with await _new_client(app) as member:
            member_data = await register_user(member, **MEMBER)
            member_id = member_data["user"]["id"]
            added = await owner.post(
                f"/api/workspaces/{ws_id}/members",
                json={"email": MEMBER["email"], "role": "member"},
            )
            assert added.status_code == 201
            validation_started = asyncio.Event()
            release_validation = asyncio.Event()
            original_resolve = fetcher.resolve_public

            async def resolve_public(host: str, port: int) -> list[str]:
                if host == "crawl-validation-race.test":
                    validation_started.set()
                    await asyncio.wait_for(release_validation.wait(), timeout=10)
                return await original_resolve(host, port)

            fetcher.resolve_public = resolve_public  # type: ignore[method-assign]
            request_task = asyncio.create_task(
                member.post(
                    f"/api/workspaces/{ws_id}/crawl",
                    json={
                        "url": url,
                        "max_depth": 0,
                        "max_pages": 1,
                        "max_pages_per_domain": 1,
                        "follow_external": False,
                        "request_delay_ms": 250,
                    },
                )
            )
            try:
                await asyncio.wait_for(validation_started.wait(), timeout=5)
                demoted = await owner.patch(
                    f"/api/workspaces/{ws_id}/members/{member_id}",
                    json={"role": "viewer"},
                )
                assert demoted.status_code == 200
                release_validation.set()
                response = await asyncio.wait_for(request_task, timeout=5)
            finally:
                release_validation.set()
                await finish_tasks([request_task])

            assert response.status_code == 403, response.text
            assert "Доступ" in response.json()["detail"]
            async with app.state.session_factory() as session:
                assert (
                    await session.scalar(
                        select(func.count()).select_from(CrawlJob).where(CrawlJob.workspace_id == ws_id)
                    )
                    == 0
                )
                assert await session.get(CrawlReservation, ws_id) is None


async def test_scheduler_rechecks_revocation_after_target_validation(tmp_path: Path) -> None:
    """A demotion while the target is being validated must disable the schedule."""
    directory = tmp_path / "scheduler-revocation"
    directory.mkdir()
    url = "https://schedule-authz.test/"
    fetcher = FakeCrawlerFetcher(pages={url: {"html": page_html("Schedule", "desc", "content " * 20)}})
    settings = make_settings(directory, scheduler_enabled=False, queue_reconcile_interval_s=0)
    async with running_unsigned_client(settings, fetcher=fetcher) as (owner, app):
        await register_user(owner, **OWNER)
        ws = await create_workspace(owner, "Scheduler revocation")
        ws_id = ws["id"]
        async with await _new_client(app) as member:
            member_data = await register_user(member, **MEMBER)
            member_id = member_data["user"]["id"]
            added = await owner.post(
                f"/api/workspaces/{ws_id}/members",
                json={"email": MEMBER["email"], "role": "member"},
            )
            assert added.status_code == 201
            saved = await member.put(
                f"/api/workspaces/{ws_id}/schedule",
                json={
                    "enabled": True,
                    "root_url": url,
                    "interval_minutes": 60,
                    "timezone": "UTC",
                    "max_depth": 0,
                    "max_pages": 1,
                    "max_pages_per_domain": 1,
                    "follow_external": False,
                    "request_delay_ms": 250,
                },
            )
            assert saved.status_code == 200, saved.text
            schedule_id = saved.json()["id"]
            moment = utcnow().replace(microsecond=0) + timedelta(minutes=2)
            async with app.state.session_factory() as session:
                schedule = await session.get(CrawlSchedule, schedule_id)
                assert schedule is not None
                schedule.next_run_at = moment - timedelta(minutes=1)
                await session.commit()

            started_validation = asyncio.Event()
            release_validation = asyncio.Event()
            original_resolve = fetcher.resolve_public

            async def resolve_public(host: str, port: int) -> list[str]:
                if host == "schedule-authz.test":
                    started_validation.set()
                    await asyncio.wait_for(release_validation.wait(), timeout=10)
                return await original_resolve(host, port)

            fetcher.resolve_public = resolve_public  # type: ignore[method-assign]

            tick = asyncio.create_task(
                run_due_schedules(
                    app.state.session_factory,
                    settings,
                    app.state.crawl_manager,
                    now=moment,
                )
            )
            await asyncio.wait_for(started_validation.wait(), timeout=5)
            demoted = await owner.patch(
                f"/api/workspaces/{ws_id}/members/{member_id}", json={"role": "viewer"}
            )
            assert demoted.status_code == 200
            release_validation.set()
            started_ids = await asyncio.wait_for(tick, timeout=5)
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
                assert job_count == 0
                assert await session.get(CrawlReservation, ws_id) is None
