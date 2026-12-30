"""Durable crawl schedule management and manual schedule run."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import Settings
from ..models import CrawlJob, CrawlSchedule, utcnow
from ..schemas import ScheduleUpsert
from ..services.authz import (
    lock_workspace_for_authorization,
    require_workspace_read,
    require_workspace_write,
)
from ..services.crawler import serialize_job
from ..services.graph import iso_utc
from ..services.reservations import (
    CrawlAuthorizationError,
    CrawlConflictError,
    create_reserved_crawl_job,
)
from ..services.scheduler import (
    ScheduleValidationError,
    next_run_at,
    validate_timezone,
)
from ..services.urls import InvalidURL
from .deps import CurrentUserDep, ManagerDep, SessionDep, SettingsDep

router = APIRouter(prefix="/api", tags=["schedules"])


def schedule_public(schedule: CrawlSchedule) -> dict[str, Any]:
    return {
        "id": schedule.id,
        "workspace_id": schedule.workspace_id,
        "enabled": schedule.enabled,
        "status": schedule.status,
        "root_url": schedule.root_url,
        "interval_minutes": schedule.interval_minutes,
        "timezone": schedule.timezone,
        "max_depth": schedule.max_depth,
        "max_pages": schedule.max_pages,
        "max_pages_per_domain": schedule.max_pages_per_domain,
        "follow_external": schedule.follow_external,
        "request_delay_ms": schedule.request_delay_ms,
        "next_run_at": iso_utc(schedule.next_run_at),
        "last_run_at": iso_utc(schedule.last_run_at),
        "last_job_id": schedule.last_job_id,
        "last_error": schedule.last_error,
        "created_at": iso_utc(schedule.created_at),
        "updated_at": iso_utc(schedule.updated_at),
    }


async def _get_schedule(session: AsyncSession, workspace_id: str) -> CrawlSchedule | None:
    return await session.scalar(
        select(CrawlSchedule)
        .where(CrawlSchedule.workspace_id == workspace_id)
        .limit(1)
        .execution_options(populate_existing=True)
    )


def _validate_schedule_limits(body: ScheduleUpsert, settings: Settings) -> None:
    if body.interval_minutes < settings.scheduler_min_interval_minutes:
        raise HTTPException(
            status_code=422,
            detail=f"Интервал не может быть меньше {settings.scheduler_min_interval_minutes} минут",
        )
    if body.interval_minutes > settings.scheduler_max_interval_minutes:
        raise HTTPException(
            status_code=422,
            detail=f"Интервал не может быть больше {settings.scheduler_max_interval_minutes} минут",
        )
    if body.max_depth > settings.crawl_max_depth_cap:
        raise HTTPException(
            status_code=422,
            detail=f"Глубина обхода не может превышать {settings.crawl_max_depth_cap}",
        )
    if body.max_pages > settings.crawl_max_pages_cap:
        raise HTTPException(
            status_code=422,
            detail=f"Лимит страниц не может превышать {settings.crawl_max_pages_cap}",
        )
    if body.max_pages_per_domain > settings.crawl_max_pages_per_domain_cap:
        raise HTTPException(
            status_code=422,
            detail=(f"Лимит страниц на домен не может превышать {settings.crawl_max_pages_per_domain_cap}"),
        )
    delay_ms = body.request_delay_ms
    if delay_ms is not None:
        if delay_ms < 250:
            raise HTTPException(
                status_code=422, detail="Задержка между запросами должна быть не меньше 250 мс"
            )
        if delay_ms > 10_000:
            raise HTTPException(
                status_code=422, detail="Задержка между запросами должна быть не больше 10 000 мс"
            )


@router.get("/workspaces/{workspace_id}/schedule")
async def get_schedule(workspace_id: str, session: SessionDep, user: CurrentUserDep) -> dict[str, Any] | None:
    await require_workspace_read(session, workspace_id, user)
    schedule = await _get_schedule(session, workspace_id)
    return schedule_public(schedule) if schedule is not None else None


@router.put("/workspaces/{workspace_id}/schedule")
async def upsert_schedule(
    workspace_id: str,
    body: ScheduleUpsert,
    session: SessionDep,
    settings: SettingsDep,
    manager: ManagerDep,
    user: CurrentUserDep,
) -> dict[str, Any]:
    workspace, _role = await require_workspace_write(session, workspace_id, user)
    _validate_schedule_limits(body, settings)
    try:
        timezone = validate_timezone(body.timezone)
    except ScheduleValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    existing = await _get_schedule(session, workspace_id)
    root_url_raw = (
        body.root_url or (existing.root_url if existing else None) or workspace.seed_url or ""
    ).strip()
    if not root_url_raw:
        raise HTTPException(status_code=422, detail="Укажите стартовый URL для расписания")
    try:
        normalized = await manager.validate_target(root_url_raw)
    except InvalidURL as exc:
        raise HTTPException(status_code=422, detail=exc.message) from exc
    except Exception as exc:
        from ..services.network import FetchError

        if isinstance(exc, FetchError):
            raise HTTPException(
                status_code=422, detail=f"URL отклонён проверкой безопасности: {exc}"
            ) from exc
        raise

    # Validation is network-bound and runs outside the lock. Re-enter under
    # the shared workspace lock, re-check write access, and re-read the
    # schedule before mutating it so scheduler/API writes keep one lock order.
    await lock_workspace_for_authorization(session, workspace_id, fresh_transaction=True)
    workspace, _role = await require_workspace_write(session, workspace_id, user)
    existing = await _get_schedule(session, workspace_id)
    now = utcnow()
    delay_ms = (
        body.request_delay_ms
        if body.request_delay_ms is not None
        else (existing.request_delay_ms if existing is not None else settings.crawler_request_delay_ms)
    )
    max_pages_per_domain = min(body.max_pages_per_domain, body.max_pages)
    if existing is None:
        schedule = CrawlSchedule(
            workspace_id=workspace.id,
            enabled=body.enabled,
            status="active" if body.enabled else "disabled",
            root_url=normalized,
            interval_minutes=body.interval_minutes,
            timezone=timezone,
            max_depth=body.max_depth,
            max_pages=body.max_pages,
            max_pages_per_domain=max_pages_per_domain,
            follow_external=body.follow_external,
            request_delay_ms=delay_ms,
            next_run_at=next_run_at(now, body.interval_minutes),
            created_by_user_id=user.id,
            created_at=now,
            updated_at=now,
        )
        session.add(schedule)
    else:
        schedule = existing
        schedule.created_by_user_id = user.id
        interval_changed = schedule.interval_minutes != body.interval_minutes
        was_enabled = schedule.enabled
        schedule.root_url = normalized
        schedule.interval_minutes = body.interval_minutes
        schedule.timezone = timezone
        schedule.max_depth = body.max_depth
        schedule.max_pages = body.max_pages
        schedule.max_pages_per_domain = max_pages_per_domain
        schedule.follow_external = body.follow_external
        schedule.request_delay_ms = delay_ms
        schedule.enabled = body.enabled
        schedule.status = "active" if body.enabled else "disabled"
        schedule.last_error = None
        schedule.updated_at = now
        if (body.enabled and not was_enabled) or interval_changed or not body.enabled:
            schedule.next_run_at = next_run_at(now, body.interval_minutes)
    workspace.updated_at = now
    await session.commit()
    await session.refresh(schedule)
    return schedule_public(schedule)


@router.delete("/workspaces/{workspace_id}/schedule", status_code=status.HTTP_204_NO_CONTENT)
async def delete_schedule(workspace_id: str, session: SessionDep, user: CurrentUserDep) -> Response:
    await lock_workspace_for_authorization(session, workspace_id, fresh_transaction=True)
    await require_workspace_write(session, workspace_id, user)
    schedule = await _get_schedule(session, workspace_id)
    if schedule is None:
        raise HTTPException(status_code=404, detail="Расписание не найдено")
    await session.delete(schedule)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/workspaces/{workspace_id}/schedule/run-now")
async def run_schedule_now(
    workspace_id: str,
    session: SessionDep,
    settings: SettingsDep,
    manager: ManagerDep,
    user: CurrentUserDep,
) -> dict[str, Any]:
    workspace, _role = await require_workspace_write(session, workspace_id, user)
    schedule = await _get_schedule(session, workspace_id)
    if schedule is None:
        raise HTTPException(status_code=422, detail="Сначала сохраните расписание")
    try:
        normalized = await manager.validate_target(schedule.root_url)
    except InvalidURL as exc:
        raise HTTPException(status_code=422, detail=exc.message) from exc
    except Exception as exc:
        from ..services.network import FetchError

        if isinstance(exc, FetchError):
            raise HTTPException(
                status_code=422, detail=f"URL отклонён проверкой безопасности: {exc}"
            ) from exc
        raise
    now = utcnow()
    schedule_id = schedule.id
    max_depth = schedule.max_depth
    max_pages = schedule.max_pages
    max_pages_per_domain = min(schedule.max_pages_per_domain, schedule.max_pages)
    follow_external = schedule.follow_external
    request_delay_ms = schedule.request_delay_ms

    async def _mark_manual_run(tx_session: AsyncSession, new_job: CrawlJob, _task: Any) -> None:
        latest_schedule = await tx_session.get(CrawlSchedule, schedule_id, populate_existing=True)
        if latest_schedule is None:
            raise HTTPException(status_code=422, detail="Сначала сохраните расписание")
        latest_schedule.last_run_at = now
        latest_schedule.last_job_id = new_job.id
        latest_schedule.last_error = None
        latest_schedule.updated_at = now

    try:
        job, _task = await create_reserved_crawl_job(
            session,
            settings,
            workspace.id,
            url=normalized,
            max_depth=max_depth,
            max_pages=max_pages,
            max_pages_per_domain=max_pages_per_domain,
            follow_external=follow_external,
            request_delay_ms=request_delay_ms,
            config={"trigger": "schedule_manual", "schedule_id": schedule_id},
            created_by_user_id=user.id,
            mutate=_mark_manual_run,
        )
    except CrawlAuthorizationError as exc:
        raise HTTPException(status_code=403, detail=exc.message) from exc
    except CrawlConflictError as exc:
        raise HTTPException(status_code=409, detail=exc.message) from exc
    queue = await manager.dispatch(job.id)
    job = await session.get(CrawlJob, job.id, populate_existing=True)
    payload = serialize_job(job) if job is not None else {}
    payload["queue"] = queue
    return payload
