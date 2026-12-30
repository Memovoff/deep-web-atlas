"""Deterministic races for synchronous workspace write API endpoints."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
from sqlalchemy import func, select

from app.api import crawl as crawl_api
from app.api import schedules as schedules_api
from app.api import workspaces as workspaces_api
from app.models import (
    Collection,
    CollectionItem,
    CrawlEvent,
    CrawlJob,
    CrawlReservation,
    CrawlSchedule,
    CrawlTask,
    Note,
    WorkspaceMember,
)
from app.services import authz as authz_service
from tests.authz_race import (
    assert_blocks_on_workspace_lock,
    finish_tasks,
    pause_after_lock,
    signal_before_lock,
)
from tests.conftest import create_workspace, register_user

OPERATIONS = (
    "note_update",
    "note_delete",
    "collection_delete",
    "collection_item_add",
    "collection_item_remove",
    "crawl_pause",
    "crawl_resume",
    "crawl_cancel",
    "schedule_delete",
)

EXPECTED_SUCCESS_STATUS = {
    "note_update": 200,
    "note_delete": 204,
    "collection_delete": 204,
    "collection_item_add": 201,
    "collection_item_remove": 204,
    "crawl_pause": 200,
    "crawl_resume": 200,
    "crawl_cancel": 200,
    "schedule_delete": 204,
}


def target_module(operation: str) -> Any:
    if operation in {
        "note_update",
        "note_delete",
        "collection_delete",
        "collection_item_add",
        "collection_item_remove",
    }:
        return workspaces_api
    if operation.startswith("crawl_"):
        return crawl_api
    if operation == "schedule_delete":
        return schedules_api
    raise AssertionError(f"unknown operation: {operation}")


async def create_member_workspace(
    owner: httpx.AsyncClient,
    member: httpx.AsyncClient,
    *,
    owner_email: str,
    member_email: str,
    title: str,
) -> tuple[str, str]:
    await register_user(
        owner,
        email=owner_email,
        display_name="API Race Owner",
        password="OwnerPassw0rd!1",
    )
    ws = await create_workspace(owner, title)
    member_data = await register_user(
        member,
        email=member_email,
        display_name="API Race Member",
        password="MemberPassw0rd!1",
    )
    added = await owner.post(
        f"/api/workspaces/{ws['id']}/members",
        json={"email": member_email, "role": "member"},
    )
    assert added.status_code == 201, added.text
    return ws["id"], member_data["user"]["id"]


async def add_member_to_workspace(owner: httpx.AsyncClient, workspace_id: str, member_email: str) -> None:
    added = await owner.post(
        f"/api/workspaces/{workspace_id}/members",
        json={"email": member_email, "role": "member"},
    )
    assert added.status_code == 201, added.text


async def restore_member_role(owner: httpx.AsyncClient, workspace_id: str, member_id: str) -> None:
    restored = await owner.patch(
        f"/api/workspaces/{workspace_id}/members/{member_id}",
        json={"role": "member"},
    )
    assert restored.status_code == 200, restored.text


async def setup_operation(
    app: Any, member: httpx.AsyncClient, workspace_id: str, operation: str
) -> dict[str, Any]:
    if operation in {"note_update", "note_delete"}:
        original = "Исходный текст заметки для проверки прав."
        created = await member.post(f"/api/workspaces/{workspace_id}/notes", json={"body": original})
        assert created.status_code == 201, created.text
        return {
            "note_id": created.json()["id"],
            "original_body": original,
            "new_body": "Обновлённый текст заметки после проверки прав.",
        }
    if operation in {
        "collection_delete",
        "collection_item_add",
        "collection_item_remove",
    }:
        created = await member.post(
            f"/api/workspaces/{workspace_id}/collections",
            json={"name": "Коллекция для проверки прав", "description": "Описание"},
        )
        assert created.status_code == 201, created.text
        state: dict[str, Any] = {"collection_id": created.json()["id"]}
        if operation == "collection_delete":
            return state
        node_response = await member.post(
            f"/api/workspaces/{workspace_id}/nodes",
            json={
                "type": "TOPIC",
                "title": "Узел коллекции",
                "description": "Узел для проверки доступа к коллекции.",
            },
        )
        assert node_response.status_code == 201, node_response.text
        state["node_id"] = node_response.json()["node"]["id"]
        if operation == "collection_item_remove":
            added = await member.post(
                f"/api/collections/{state['collection_id']}/items",
                json={"node_id": state["node_id"], "note": "Исходный элемент"},
            )
            assert added.status_code == 201, added.text
            state["item_note"] = "Исходный элемент"
        else:
            state["item_note"] = "Добавленный элемент"
        return state
    if operation in {"crawl_pause", "crawl_resume", "crawl_cancel"}:
        url = f"https://api-write-race-{workspace_id[:8]}.test/{operation.replace('_', '-')}"
        created = await member.post(
            f"/api/workspaces/{workspace_id}/crawl",
            json={
                "url": url,
                "max_depth": 0,
                "max_pages": 1,
                "max_pages_per_domain": 1,
                "follow_external": False,
                "request_delay_ms": 250,
            },
        )
        assert created.status_code == 201, created.text
        job_id = created.json()["id"]
        if operation == "crawl_resume":
            paused = await member.post(f"/api/crawl/jobs/{job_id}/pause")
            assert paused.status_code == 200, paused.text
        return {"job_id": job_id}
    if operation == "schedule_delete":
        created = await member.put(
            f"/api/workspaces/{workspace_id}/schedule",
            json={
                "enabled": True,
                "root_url": f"https://api-write-schedule-{workspace_id[:8]}.test/",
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
        return {"schedule_id": created.json()["id"]}
    raise AssertionError(f"unknown operation: {operation}")


async def send_operation(
    member: httpx.AsyncClient,
    workspace_id: str,
    operation: str,
    state: dict[str, Any],
) -> httpx.Response:
    if operation == "note_update":
        return await member.patch(f"/api/notes/{state['note_id']}", json={"body": state["new_body"]})
    if operation == "note_delete":
        return await member.delete(f"/api/notes/{state['note_id']}")
    if operation == "collection_delete":
        return await member.delete(f"/api/collections/{state['collection_id']}")
    if operation == "collection_item_add":
        return await member.post(
            f"/api/collections/{state['collection_id']}/items",
            json={"node_id": state["node_id"], "note": state["item_note"]},
        )
    if operation == "collection_item_remove":
        return await member.delete(f"/api/collections/{state['collection_id']}/items/{state['node_id']}")
    if operation == "crawl_pause":
        return await member.post(f"/api/crawl/jobs/{state['job_id']}/pause")
    if operation == "crawl_resume":
        return await member.post(f"/api/crawl/jobs/{state['job_id']}/resume")
    if operation == "crawl_cancel":
        return await member.post(f"/api/crawl/jobs/{state['job_id']}/cancel")
    if operation == "schedule_delete":
        return await member.delete(f"/api/workspaces/{workspace_id}/schedule")
    raise AssertionError(f"unknown operation: {operation}")


async def assert_operation_state(
    app: Any,
    workspace_id: str,
    operation: str,
    state: dict[str, Any],
    *,
    applied: bool,
) -> None:
    async with app.state.session_factory() as session:
        if operation in {"note_update", "note_delete"}:
            note = await session.get(Note, state["note_id"])
            if operation == "note_delete":
                if applied:
                    assert note is None
                else:
                    assert note is not None and note.body == state["original_body"]
            else:
                assert note is not None
                expected = state["new_body"] if applied else state["original_body"]
                assert note.body == expected
        elif operation == "collection_delete":
            collection = await session.get(Collection, state["collection_id"])
            if applied:
                assert collection is None
            else:
                assert collection is not None
        elif operation in {"collection_item_add", "collection_item_remove"}:
            item = await session.get(CollectionItem, (state["collection_id"], state["node_id"]))
            if operation == "collection_item_add":
                if applied:
                    assert item is not None and item.note == state["item_note"]
                else:
                    assert item is None
            else:
                if applied:
                    assert item is None
                else:
                    assert item is not None and item.note == state["item_note"]
        elif operation in {"crawl_pause", "crawl_resume", "crawl_cancel"}:
            job = await session.get(CrawlJob, state["job_id"])
            assert job is not None
            reservation = await session.get(CrawlReservation, workspace_id)
            tasks = (await session.scalars(select(CrawlTask).where(CrawlTask.job_id == job.id))).all()
            assert tasks
            if operation == "crawl_pause":
                paused_events = int(
                    await session.scalar(
                        select(func.count())
                        .select_from(CrawlEvent)
                        .where(
                            CrawlEvent.job_id == job.id,
                            CrawlEvent.event_type == "job_paused",
                        )
                    )
                    or 0
                )
                if applied:
                    assert job.status == "paused"
                    assert paused_events == 1
                else:
                    assert job.status == "queued"
                    assert paused_events == 0
                assert reservation is not None
                assert all(task.status == "queued" for task in tasks)
            elif operation == "crawl_resume":
                resumed_events = int(
                    await session.scalar(
                        select(func.count())
                        .select_from(CrawlEvent)
                        .where(
                            CrawlEvent.job_id == job.id,
                            CrawlEvent.event_type == "job_resumed",
                        )
                    )
                    or 0
                )
                if applied:
                    assert job.status == "running"
                    assert resumed_events == 1
                else:
                    assert job.status == "paused"
                    assert resumed_events == 0
            else:
                cancelled_events = int(
                    await session.scalar(
                        select(func.count())
                        .select_from(CrawlEvent)
                        .where(
                            CrawlEvent.job_id == job.id,
                            CrawlEvent.event_type == "job_cancelled",
                        )
                    )
                    or 0
                )
                if applied:
                    assert job.status == "cancelled"
                    assert reservation is None
                    assert cancelled_events == 1
                    assert all(
                        task.status == "skipped" and task.error == "cancelled_by_user" for task in tasks
                    )
                else:
                    assert job.status == "queued"
                    assert reservation is not None
                    assert cancelled_events == 0
                    assert all(task.status == "queued" for task in tasks)
        elif operation == "schedule_delete":
            schedule = await session.get(CrawlSchedule, state["schedule_id"])
            if applied:
                assert schedule is None
            else:
                assert schedule is not None
        else:
            raise AssertionError(f"unknown operation: {operation}")


async def _assert_member_viewer(app: Any, workspace_id: str, member_id: str) -> None:
    async with app.state.session_factory() as session:
        membership = await session.get(
            WorkspaceMember,
            (workspace_id, member_id),
            populate_existing=True,
        )
        assert membership is not None
        assert membership.role == "viewer"


async def _demote_member(
    app: Any,
    workspace_id: str,
    member_id: str,
    *,
    locked: asyncio.Event | None = None,
    release: asyncio.Event | None = None,
    attempted: asyncio.Event | None = None,
) -> None:
    async with app.state.session_factory() as session:
        if attempted is not None:
            attempted.set()
        await authz_service.lock_workspace_for_authorization(session, workspace_id)
        membership = await session.get(
            WorkspaceMember,
            (workspace_id, member_id),
            populate_existing=True,
        )
        assert membership is not None
        membership.role = "viewer"
        await session.flush()
        if locked is not None:
            locked.set()
        if release is not None:
            await asyncio.wait_for(release.wait(), timeout=10)
        await session.commit()


async def run_revocation_first(
    app: Any,
    member: httpx.AsyncClient,
    *,
    workspace_id: str,
    member_id: str,
    operation: str,
    state: dict[str, Any],
    monkeypatch: Any,
) -> httpx.Response:
    """Hold the workspace lock with a demotion, then verify the write is denied."""
    locked = asyncio.Event()
    release_revocation = asyncio.Event()

    async def revoke() -> None:
        await _demote_member(
            app,
            workspace_id,
            member_id,
            locked=locked,
            release=release_revocation,
        )

    revocation_task = asyncio.create_task(revoke())
    module = target_module(operation)
    real_lock = module.lock_workspace_for_authorization
    operation_task: asyncio.Task[httpx.Response] | None = None
    try:
        await asyncio.wait_for(locked.wait(), timeout=5)
        attempted = asyncio.Event()
        with monkeypatch.context() as patch:
            patch.setattr(
                module,
                "lock_workspace_for_authorization",
                signal_before_lock(real_lock, attempted),
            )
            operation_task = asyncio.create_task(send_operation(member, workspace_id, operation, state))
            try:
                await assert_blocks_on_workspace_lock(operation_task, attempted)
                release_revocation.set()
                await asyncio.wait_for(revocation_task, timeout=5)
                response = await asyncio.wait_for(operation_task, timeout=5)
            finally:
                release_revocation.set()
                await finish_tasks([revocation_task, operation_task])
    finally:
        release_revocation.set()
        await finish_tasks([revocation_task, operation_task])

    assert response.status_code == 403, response.text
    assert "Недостаточно прав" in response.text
    await _assert_member_viewer(app, workspace_id, member_id)
    await assert_operation_state(app, workspace_id, operation, state, applied=False)
    return response


async def run_mutation_first(
    app: Any,
    member: httpx.AsyncClient,
    *,
    workspace_id: str,
    member_id: str,
    operation: str,
    state: dict[str, Any],
    monkeypatch: Any,
) -> httpx.Response:
    """Hold the lock with the write, prove demotion waits, then verify success."""
    entered = asyncio.Event()
    release_operation = asyncio.Event()
    revocation_attempted = asyncio.Event()
    module = target_module(operation)
    real_lock = module.lock_workspace_for_authorization
    operation_task: asyncio.Task[httpx.Response] | None = None
    revocation_task: asyncio.Task[None] | None = None
    try:
        with monkeypatch.context() as patch:
            patch.setattr(
                module,
                "lock_workspace_for_authorization",
                pause_after_lock(real_lock, entered, release_operation),
            )
            operation_task = asyncio.create_task(send_operation(member, workspace_id, operation, state))
            try:
                await asyncio.wait_for(entered.wait(), timeout=5)
                revocation_task = asyncio.create_task(
                    _demote_member(
                        app,
                        workspace_id,
                        member_id,
                        attempted=revocation_attempted,
                    )
                )
                await assert_blocks_on_workspace_lock(revocation_task, revocation_attempted)
                release_operation.set()
                response = await asyncio.wait_for(operation_task, timeout=5)
                await asyncio.wait_for(revocation_task, timeout=5)
            finally:
                release_operation.set()
                await finish_tasks([revocation_task, operation_task])
    finally:
        release_operation.set()
        await finish_tasks([revocation_task, operation_task])

    assert response.status_code == EXPECTED_SUCCESS_STATUS[operation], response.text
    await assert_operation_state(app, workspace_id, operation, state, applied=True)
    await _assert_member_viewer(app, workspace_id, member_id)
    return response
