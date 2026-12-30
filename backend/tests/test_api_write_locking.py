"""Synchronous API write endpoints serialize with workspace membership revocation."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy import func, select

from app.api import schedules as schedules_api
from app.models import (
    CrawlJob,
    CrawlReservation,
    CrawlSchedule,
    User,
    Workspace,
    utcnow,
)
from app.services import authz as authz_service
from app.services import reservations as reservations_service
from app.services import scheduler as scheduler_service
from app.services.scheduler import run_due_schedules
from tests.api_write_race import (
    OPERATIONS,
    create_member_workspace,
    restore_member_role,
    run_mutation_first,
    run_revocation_first,
    setup_operation,
)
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
from tests.test_crawler import FakeCrawlerFetcher
from tests.test_queue_reliability import FakeQueueBridge


@pytest.mark.parametrize("operation", OPERATIONS)
async def test_api_write_serializes_with_membership_revocation_on_sqlite(
    tmp_path: Path, monkeypatch: Any, operation: str
) -> None:
    settings = make_settings(
        tmp_path,
        crawler_mode="redis",
        redis_enabled=True,
        scheduler_enabled=False,
        queue_reconcile_interval_s=0,
    )
    bridge = FakeQueueBridge()
    fetcher = FakeCrawlerFetcher()
    async with running_unsigned_client(settings, fetcher=fetcher, redis_bridge=bridge) as (owner, app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as member:
            workspace_id, member_id = await create_member_workspace(
                owner,
                member,
                owner_email="api-race-owner@example.test",
                member_email="api-race-member@example.test",
                title=f"SQLite API race {operation}",
            )
            state = await setup_operation(app, member, workspace_id, operation)
            await run_revocation_first(
                app,
                member,
                workspace_id=workspace_id,
                member_id=member_id,
                operation=operation,
                state=state,
                monkeypatch=monkeypatch,
            )
            await restore_member_role(owner, workspace_id, member_id)
            await run_mutation_first(
                app,
                member,
                workspace_id=workspace_id,
                member_id=member_id,
                operation=operation,
                state=state,
                monkeypatch=monkeypatch,
            )


async def test_api_write_lock_is_released_after_handler_exception(
    tmp_path: Path,
) -> None:
    settings = make_settings(tmp_path, scheduler_enabled=False, queue_reconcile_interval_s=0)
    async with running_unsigned_client(settings, fetcher=FakeCrawlerFetcher()) as (owner, app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as member:
            workspace_id, member_id = await create_member_workspace(
                owner,
                member,
                owner_email="exception-owner@example.test",
                member_email="exception-member@example.test",
                title="SQLite exception lock release",
            )
            created = await member.post(
                f"/api/workspaces/{workspace_id}/collections",
                json={"name": "Коллекция для ошибки", "description": "Описание"},
            )
            assert created.status_code == 201, created.text
            collection_id = created.json()["id"]
            missing = await member.delete(f"/api/collections/{collection_id}/items/missing-node")
            assert missing.status_code == 404, missing.text

            # The failed request exited its session/transaction; its workspace
            # lock must be released so a membership mutation can proceed.
            demoted = await asyncio.wait_for(
                owner.patch(
                    f"/api/workspaces/{workspace_id}/members/{member_id}",
                    json={"role": "viewer"},
                ),
                timeout=5,
            )
            assert demoted.status_code == 200, demoted.text
            denied = await member.post(
                f"/api/workspaces/{workspace_id}/notes",
                json={"body": "Запись после отзыва прав"},
            )
            assert denied.status_code == 403, denied.text


async def test_schedule_delete_serializes_with_scheduler_tick(tmp_path: Path, monkeypatch: Any) -> None:
    settings = make_settings(
        tmp_path,
        crawler_mode="redis",
        redis_enabled=True,
        scheduler_enabled=False,
        queue_reconcile_interval_s=0,
    )
    bridge = FakeQueueBridge()
    fetcher = FakeCrawlerFetcher()
    moment = utcnow().replace(microsecond=0) + timedelta(minutes=2)

    async def create_due_schedule(
        owner: httpx.AsyncClient,
        member: httpx.AsyncClient,
        workspace_id: str,
        url: str,
        due_at: Any,
    ) -> str:
        response = await member.put(
            f"/api/workspaces/{workspace_id}/schedule",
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
        assert response.status_code == 200, response.text
        schedule_id = response.json()["id"]
        async with app.state.session_factory() as session:
            schedule = await session.get(CrawlSchedule, schedule_id)
            assert schedule is not None
            schedule.next_run_at = due_at - timedelta(minutes=1)
            await session.commit()
        return schedule_id

    async def no_stale_cleanup(_factory: Any) -> int:
        return 0

    async with running_unsigned_client(settings, fetcher=fetcher, redis_bridge=bridge) as (owner, app):
        with monkeypatch.context() as patch:
            patch.setattr(
                scheduler_service,
                "cleanup_stale_reservations",
                no_stale_cleanup,
            )
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as member:
                await register_user(
                    owner,
                    email="schedule-race-owner@example.test",
                    display_name="Schedule Owner",
                    password="OwnerPassw0rd!1",
                )
                await register_user(
                    member,
                    email="schedule-race-member@example.test",
                    display_name="Schedule Member",
                    password="MemberPassw0rd!1",
                )
                # Delete holds the workspace lock first; scheduler must wait,
                # then observe the deleted schedule and create no job.
                first_ws = await create_workspace(owner, "Schedule delete first")
                first_ws_id = first_ws["id"]
                added = await owner.post(
                    f"/api/workspaces/{first_ws_id}/members",
                    json={
                        "email": "schedule-race-member@example.test",
                        "role": "member",
                    },
                )
                assert added.status_code == 201, added.text
                first_schedule_id = await create_due_schedule(
                    owner,
                    member,
                    first_ws_id,
                    "https://schedule-delete-first.test/",
                    moment,
                )
                delete_entered = asyncio.Event()
                release_delete = asyncio.Event()
                scheduler_attempted = asyncio.Event()
                real_schedules_lock = schedules_api.lock_workspace_for_authorization
                real_scheduler_lock = scheduler_service.lock_workspace_for_authorization
                with patch.context() as lock_patch:
                    lock_patch.setattr(
                        schedules_api,
                        "lock_workspace_for_authorization",
                        pause_after_lock(real_schedules_lock, delete_entered, release_delete),
                    )
                    delete_task = asyncio.create_task(
                        member.delete(f"/api/workspaces/{first_ws_id}/schedule")
                    )
                    scheduler_task: asyncio.Task[Any] | None = None
                    try:
                        await asyncio.wait_for(delete_entered.wait(), timeout=5)
                        lock_patch.setattr(
                            scheduler_service,
                            "lock_workspace_for_authorization",
                            signal_before_lock(real_scheduler_lock, scheduler_attempted),
                        )
                        scheduler_task = asyncio.create_task(
                            run_due_schedules(
                                app.state.session_factory,
                                settings,
                                app.state.crawl_manager,
                                now=moment,
                            )
                        )
                        await assert_blocks_on_workspace_lock(scheduler_task, scheduler_attempted)
                        release_delete.set()
                        deleted = await asyncio.wait_for(delete_task, timeout=5)
                        assert deleted.status_code == 204, deleted.text
                        started_ids = await asyncio.wait_for(scheduler_task, timeout=5)
                        assert started_ids == []
                    finally:
                        release_delete.set()
                        await finish_tasks([scheduler_task, delete_task])

                async with app.state.session_factory() as session:
                    assert await session.get(CrawlSchedule, first_schedule_id) is None
                    assert (
                        await session.scalar(
                            select(func.count())
                            .select_from(CrawlJob)
                            .where(CrawlJob.workspace_id == first_ws_id)
                        )
                        == 0
                    )
                    assert await session.get(CrawlReservation, first_ws_id) is None

                # Scheduler holds the workspace lock first; delete waits until
                # the claim/job transaction commits, then removes the schedule.
                second_ws = await create_workspace(owner, "Scheduler claim first")
                second_ws_id = second_ws["id"]
                added = await owner.post(
                    f"/api/workspaces/{second_ws_id}/members",
                    json={
                        "email": "schedule-race-member@example.test",
                        "role": "member",
                    },
                )
                assert added.status_code == 201, added.text
                second_schedule_id = await create_due_schedule(
                    owner,
                    member,
                    second_ws_id,
                    "https://scheduler-claim-first.test/",
                    moment,
                )
                scheduler_entered = asyncio.Event()
                release_scheduler = asyncio.Event()
                delete_attempted = asyncio.Event()
                with patch.context() as lock_patch:
                    lock_patch.setattr(
                        scheduler_service,
                        "lock_workspace_for_authorization",
                        pause_after_lock(real_scheduler_lock, scheduler_entered, release_scheduler),
                    )
                    scheduler_task = asyncio.create_task(
                        run_due_schedules(
                            app.state.session_factory,
                            settings,
                            app.state.crawl_manager,
                            now=moment,
                        )
                    )
                    delete_task: asyncio.Task[httpx.Response] | None = None
                    try:
                        await asyncio.wait_for(scheduler_entered.wait(), timeout=5)
                        lock_patch.setattr(
                            schedules_api,
                            "lock_workspace_for_authorization",
                            signal_before_lock(real_schedules_lock, delete_attempted),
                        )
                        delete_task = asyncio.create_task(
                            member.delete(f"/api/workspaces/{second_ws_id}/schedule")
                        )
                        await assert_blocks_on_workspace_lock(delete_task, delete_attempted)
                        release_scheduler.set()
                        started_ids = await asyncio.wait_for(scheduler_task, timeout=5)
                        assert len(started_ids) == 1
                        deleted = await asyncio.wait_for(delete_task, timeout=5)
                        assert deleted.status_code == 204, deleted.text
                    finally:
                        release_scheduler.set()
                        await finish_tasks([delete_task, scheduler_task])

                async with app.state.session_factory() as session:
                    assert await session.get(CrawlSchedule, second_schedule_id) is None
                    job = await session.get(CrawlJob, started_ids[0])
                    assert job is not None
                    assert job.workspace_id == second_ws_id
                    assert await session.get(CrawlReservation, second_ws_id) is not None


async def test_schedule_delete_rolls_back_concurrent_manual_run(tmp_path: Path, monkeypatch: Any) -> None:
    settings = make_settings(
        tmp_path,
        crawler_mode="redis",
        redis_enabled=True,
        scheduler_enabled=False,
        queue_reconcile_interval_s=0,
    )
    bridge = FakeQueueBridge()
    fetcher = FakeCrawlerFetcher()
    async with running_unsigned_client(settings, fetcher=fetcher, redis_bridge=bridge) as (owner, app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as member:
            workspace_id, _member_id = await create_member_workspace(
                owner,
                member,
                owner_email="run-now-owner@example.test",
                member_email="run-now-member@example.test",
                title="Schedule manual run race",
            )
            created = await member.put(
                f"/api/workspaces/{workspace_id}/schedule",
                json={
                    "enabled": True,
                    "root_url": "https://run-now-delete.test/",
                    "interval_minutes": 60,
                    "timezone": "UTC",
                    "max_depth": 0,
                    "max_pages": 1,
                    "max_pages_per_domain": 1,
                    "follow_external": False,
                    "request_delay_ms": 250,
                },
            )
            assert created.status_code == 200, created.text
            delete_entered = asyncio.Event()
            release_delete = asyncio.Event()
            run_attempted = asyncio.Event()
            real_schedules_lock = schedules_api.lock_workspace_for_authorization
            real_reservations_lock = reservations_service.lock_workspace_for_authorization
            with monkeypatch.context() as patch:
                patch.setattr(
                    schedules_api,
                    "lock_workspace_for_authorization",
                    pause_after_lock(real_schedules_lock, delete_entered, release_delete),
                )
                delete_task = asyncio.create_task(member.delete(f"/api/workspaces/{workspace_id}/schedule"))
                run_task: asyncio.Task[httpx.Response] | None = None
                try:
                    await asyncio.wait_for(delete_entered.wait(), timeout=5)
                    patch.setattr(
                        reservations_service,
                        "lock_workspace_for_authorization",
                        signal_before_lock(real_reservations_lock, run_attempted),
                    )
                    run_task = asyncio.create_task(
                        member.post(f"/api/workspaces/{workspace_id}/schedule/run-now")
                    )
                    await assert_blocks_on_workspace_lock(run_task, run_attempted)
                    release_delete.set()
                    deleted = await asyncio.wait_for(delete_task, timeout=5)
                    assert deleted.status_code == 204, deleted.text
                    rejected = await asyncio.wait_for(run_task, timeout=5)
                    assert rejected.status_code == 422, rejected.text
                finally:
                    release_delete.set()
                    await finish_tasks([run_task, delete_task])

            async with app.state.session_factory() as session:
                assert (
                    await session.scalar(
                        select(func.count())
                        .select_from(CrawlJob)
                        .where(CrawlJob.workspace_id == workspace_id)
                    )
                    == 0
                )
                assert await session.get(CrawlReservation, workspace_id) is None


async def test_authz_refreshes_stale_user_and_workspace_after_prior_reads(
    tmp_path: Path,
) -> None:
    settings = make_settings(tmp_path, scheduler_enabled=False, queue_reconcile_interval_s=0)
    async with running_unsigned_client(settings, fetcher=FakeCrawlerFetcher()) as (owner, app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as member:
            workspace_id, member_id = await create_member_workspace(
                owner,
                member,
                owner_email="stale-owner@example.test",
                member_email="stale-member@example.test",
                title="Stale ORM workspace",
            )
            async with app.state.session_factory() as stale:
                stale_user = await stale.get(User, member_id)
                stale_workspace = await stale.get(Workspace, workspace_id)
                assert stale_user is not None and stale_user.is_active
                assert stale_workspace is not None
                await stale.commit()

                async with app.state.session_factory() as external:
                    updated_workspace = await external.get(Workspace, workspace_id)
                    assert updated_workspace is not None
                    updated_workspace.title = "Обновлённое название"
                    await external.commit()

                await authz_service.lock_workspace_for_authorization(
                    stale, workspace_id, fresh_transaction=True
                )
                refreshed, role = await authz_service.require_workspace_read(stale, workspace_id, stale_user)
                assert role.value == "member"
                assert refreshed.title == "Обновлённое название"
                assert stale_workspace.title == "Обновлённое название"
                await stale.commit()

                async with app.state.session_factory() as external:
                    deactivated = await external.get(User, member_id)
                    assert deactivated is not None
                    deactivated.is_active = False
                    await external.commit()

                await authz_service.lock_workspace_for_authorization(
                    stale, workspace_id, fresh_transaction=True
                )
                assert await authz_service.effective_workspace_role(stale, refreshed, stale_user) is None
                with pytest.raises(HTTPException) as exc_info:
                    await authz_service.require_workspace_read(stale, workspace_id, stale_user)
                assert exc_info.value.status_code == 404
