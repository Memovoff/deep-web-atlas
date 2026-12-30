"""Crawl job endpoints: start, inspect, pause, resume, cancel."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, status
from sqlalchemy import delete, func, select, update

from ..enums import JobStatus, TaskStatus
from ..models import CrawlEvent, CrawlJob, CrawlReservation, CrawlTask, User, Workspace, utcnow
from ..schemas import CrawlCreate, CrawlRerunRequest
from ..services.authz import (
    lock_workspace_for_authorization,
    require_workspace_read,
    require_workspace_write,
)
from ..services.job_state import ACTIVE_JOB_STATUSES, apply_job_status
from ..services.reservations import (
    CrawlAuthorizationError,
    CrawlConflictError,
    create_reserved_crawl_job,
)
from .deps import CurrentUserDep, ManagerDep, SessionDep, SettingsDep

router = APIRouter(prefix="/api", tags=["crawl"])

ACTIVE_STATUSES = set(ACTIVE_JOB_STATUSES)
JOB_NOT_FOUND = "Задача обхода не найдена"


async def _get_job_or_404(session: SessionDep, job_id: str) -> CrawlJob:
    # populate_existing: dispatch writes enqueued_at/queue_error in its own
    # session, so the request session must refresh any cached identity.
    job = await session.get(CrawlJob, job_id, populate_existing=True)
    if job is None:
        raise HTTPException(status_code=404, detail=JOB_NOT_FOUND)
    return job


async def _get_accessible_job(
    session: SessionDep, job_id: str, user: User, *, write: bool = False
) -> tuple[CrawlJob, Workspace]:
    job = await _get_job_or_404(session, job_id)
    if write:
        workspace, _role = await require_workspace_write(
            session, job.workspace_id, user, not_found_detail=JOB_NOT_FOUND
        )
    else:
        workspace, _role = await require_workspace_read(
            session, job.workspace_id, user, not_found_detail=JOB_NOT_FOUND
        )
    return job, workspace


async def _lock_accessible_job_for_write(session: SessionDep, job_id: str, user: User) -> CrawlJob:
    """Lock the owning workspace, then reload and re-authorize the job.

    State-changing job endpoints must not act on a job or role loaded before
    the shared workspace lock. The preliminary read is only used to find the
    workspace to lock; the fresh job is verified to still belong to it.
    """
    workspace_id = await session.scalar(select(CrawlJob.workspace_id).where(CrawlJob.id == job_id))
    if workspace_id is None:
        raise HTTPException(status_code=404, detail=JOB_NOT_FOUND)
    await lock_workspace_for_authorization(session, workspace_id, fresh_transaction=True)
    job = await session.get(CrawlJob, job_id, populate_existing=True)
    if job is None or job.workspace_id != workspace_id:
        raise HTTPException(status_code=404, detail=JOB_NOT_FOUND)
    await require_workspace_write(session, workspace_id, user, not_found_detail=JOB_NOT_FOUND)
    return job


@router.post("/workspaces/{workspace_id}/crawl", status_code=status.HTTP_201_CREATED)
async def start_crawl(
    workspace_id: str,
    body: CrawlCreate,
    session: SessionDep,
    settings: SettingsDep,
    manager: ManagerDep,
    user: CurrentUserDep,
) -> dict[str, Any]:
    workspace, _role = await require_workspace_write(session, workspace_id, user)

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
    if delay_ms is None:
        delay_ms = settings.crawler_request_delay_ms
    if delay_ms < 250:
        raise HTTPException(status_code=422, detail="Задержка между запросами должна быть не меньше 250 мс")
    if delay_ms > 10_000:
        raise HTTPException(
            status_code=422, detail="Задержка между запросами должна быть не больше 10 000 мс"
        )

    active_job = await session.scalar(
        select(CrawlJob.id)
        .where(CrawlJob.workspace_id == workspace.id, CrawlJob.status.in_(ACTIVE_STATUSES))
        .limit(1)
    )
    if active_job:
        raise HTTPException(
            status_code=409,
            detail=(
                "В этом исследовании уже есть активный или приостановленный обход. "
                "Завершите или отмените его перед запуском нового."
            ),
        )

    try:
        normalized = await manager.validate_target(body.url)
    except Exception as exc:  # InvalidURL or FetchError
        from ..services.network import FetchError
        from ..services.urls import InvalidURL

        if isinstance(exc, (InvalidURL, FetchError)):
            raise HTTPException(
                status_code=422, detail=f"URL отклонён проверкой безопасности: {exc}"
            ) from exc
        raise

    from ..services.crawler import serialize_job

    try:
        job, _task = await create_reserved_crawl_job(
            session,
            settings,
            workspace.id,
            url=normalized,
            max_depth=body.max_depth,
            max_pages=body.max_pages,
            max_pages_per_domain=min(body.max_pages_per_domain, body.max_pages),
            follow_external=body.follow_external,
            request_delay_ms=delay_ms,
            created_by_user_id=user.id,
        )
    except CrawlAuthorizationError as exc:
        raise HTTPException(status_code=403, detail=exc.message) from exc
    except CrawlConflictError as exc:
        raise HTTPException(status_code=409, detail=exc.message) from exc
    except InvalidURL as exc:
        raise HTTPException(status_code=422, detail=exc.message) from exc

    job_id = job.id
    queue = await manager.dispatch(job_id)
    job = await _get_job_or_404(session, job_id)
    payload = serialize_job(job)
    payload["queue"] = queue
    return payload


def _validate_rerun_limits(
    settings: SettingsDep,
    max_depth: int,
    max_pages: int,
    max_pages_per_domain: int,
    delay_ms: int,
) -> None:
    if max_depth > settings.crawl_max_depth_cap:
        raise HTTPException(
            status_code=422,
            detail=f"Глубина обхода не может превышать {settings.crawl_max_depth_cap}",
        )
    if max_pages > settings.crawl_max_pages_cap:
        raise HTTPException(
            status_code=422,
            detail=f"Лимит страниц не может превышать {settings.crawl_max_pages_cap}",
        )
    if max_pages_per_domain > settings.crawl_max_pages_per_domain_cap:
        raise HTTPException(
            status_code=422,
            detail=(f"Лимит страниц на домен не может превышать {settings.crawl_max_pages_per_domain_cap}"),
        )
    if delay_ms < 250:
        raise HTTPException(status_code=422, detail="Задержка между запросами должна быть не меньше 250 мс")
    if delay_ms > 10_000:
        raise HTTPException(
            status_code=422, detail="Задержка между запросами должна быть не больше 10 000 мс"
        )


@router.post("/crawl/jobs/{job_id}/rerun", status_code=status.HTTP_201_CREATED)
async def rerun_job(
    job_id: str,
    session: SessionDep,
    settings: SettingsDep,
    manager: ManagerDep,
    user: CurrentUserDep,
    body: CrawlRerunRequest | None = None,
) -> dict[str, Any]:
    source_job, workspace = await _get_accessible_job(session, job_id, user, write=True)
    source_job_id = source_job.id
    request = body or CrawlRerunRequest()
    max_depth = request.max_depth if request.max_depth is not None else source_job.max_depth
    max_pages = request.max_pages if request.max_pages is not None else source_job.max_pages
    max_pages_per_domain = (
        request.max_pages_per_domain
        if request.max_pages_per_domain is not None
        else source_job.max_pages_per_domain
    )
    follow_external = (
        request.follow_external if request.follow_external is not None else source_job.follow_external
    )
    delay_ms = (
        request.request_delay_ms if request.request_delay_ms is not None else source_job.request_delay_ms
    )
    _validate_rerun_limits(settings, max_depth, max_pages, max_pages_per_domain, delay_ms)

    active_job = await session.scalar(
        select(CrawlJob.id)
        .where(CrawlJob.workspace_id == workspace.id, CrawlJob.status.in_(ACTIVE_STATUSES))
        .limit(1)
    )
    if active_job:
        raise HTTPException(
            status_code=409,
            detail=(
                "В этом исследовании уже есть активный или приостановленный обход. "
                "Завершите или отмените его перед запуском нового."
            ),
        )

    if request.urls:
        raw_urls = list(request.urls)
    elif request.url:
        raw_urls = [request.url]
    else:
        raw_urls = [source_job.root_url]
    if len(raw_urls) > 50:
        raise HTTPException(status_code=422, detail="За один запуск можно повторить не более 50 URL")
    if len(raw_urls) > max_pages:
        raise HTTPException(status_code=422, detail="Количество URL не может превышать лимит страниц обхода")
    from ..services.network import FetchError
    from ..services.urls import InvalidURL

    normalized_urls: list[str] = []
    for raw_url in raw_urls:
        try:
            normalized = await manager.validate_target(raw_url)
        except (InvalidURL, FetchError) as exc:
            raise HTTPException(
                status_code=422, detail=f"URL отклонён проверкой безопасности: {exc}"
            ) from exc
        if normalized not in normalized_urls:
            normalized_urls.append(normalized)
    if not normalized_urls:
        raise HTTPException(status_code=422, detail="Не передан ни один URL для повторного обхода")
    if len(normalized_urls) > max_pages:
        raise HTTPException(status_code=422, detail="Количество URL не может превышать лимит страниц обхода")

    from ..services.crawler import serialize_job

    try:
        new_job, _first_task = await create_reserved_crawl_job(
            session,
            settings,
            workspace.id,
            url=normalized_urls[0],
            max_depth=max_depth,
            max_pages=max_pages,
            max_pages_per_domain=min(max_pages_per_domain, max_pages),
            follow_external=follow_external,
            request_delay_ms=delay_ms,
            extra_urls=normalized_urls[1:],
            config={"trigger": "rerun", "rerun_of": source_job_id},
            created_by_user_id=user.id,
            extra_event=(
                "rerun_created",
                f"Повторный запуск обхода {source_job_id}",
                {"source_job_id": source_job_id, "urls": normalized_urls},
            ),
        )
    except CrawlAuthorizationError as exc:
        raise HTTPException(status_code=403, detail=exc.message) from exc
    except CrawlConflictError as exc:
        raise HTTPException(status_code=409, detail=exc.message) from exc
    except InvalidURL as exc:
        raise HTTPException(status_code=422, detail=exc.message) from exc
    new_job_id = new_job.id
    queue = await manager.dispatch(new_job_id)
    saved = await _get_job_or_404(session, new_job_id)
    payload = serialize_job(saved)
    payload["queue"] = queue
    payload["rerun_of"] = source_job_id
    return payload


@router.get("/workspaces/{workspace_id}/jobs")
async def list_jobs(
    workspace_id: str, session: SessionDep, user: CurrentUserDep, limit: int = 20
) -> list[dict[str, Any]]:
    await require_workspace_read(session, workspace_id, user)
    limit = max(1, min(limit, 100))
    jobs = (
        await session.scalars(
            select(CrawlJob)
            .where(CrawlJob.workspace_id == workspace_id)
            .order_by(CrawlJob.created_at.desc())
            .limit(limit)
        )
    ).all()
    from ..services.crawler import serialize_job

    return [serialize_job(job) for job in jobs]


@router.get("/crawl/jobs/{job_id}")
async def get_job(job_id: str, session: SessionDep, user: CurrentUserDep) -> dict[str, Any]:
    job, _workspace = await _get_accessible_job(session, job_id, user, write=False)
    stats = {status_value: 0 for status_value in (t.value for t in TaskStatus)}
    rows = (
        await session.execute(
            select(CrawlTask.status, func.count())
            .where(CrawlTask.job_id == job_id)
            .group_by(CrawlTask.status)
        )
    ).all()
    for task_status, count in rows:
        stats[task_status] = int(count)
    stats["total"] = sum(stats.values())
    events = (
        await session.scalars(
            select(CrawlEvent).where(CrawlEvent.job_id == job_id).order_by(CrawlEvent.id.desc()).limit(200)
        )
    ).all()
    from ..services.crawler import serialize_event, serialize_job

    payload = serialize_job(job)
    payload["stats"] = stats
    payload["events"] = [serialize_event(event) for event in reversed(events)]
    return payload


@router.post("/crawl/jobs/{job_id}/pause")
async def pause_job(
    job_id: str, session: SessionDep, manager: ManagerDep, user: CurrentUserDep
) -> dict[str, Any]:
    job = await _lock_accessible_job_for_write(session, job_id, user)
    if job.status == JobStatus.PAUSED.value:
        from ..services.crawler import serialize_job

        return serialize_job(job)
    if job.status not in {JobStatus.QUEUED.value, JobStatus.RUNNING.value}:
        raise HTTPException(status_code=409, detail="Приостановить можно только активный обход")
    # Keep the current worker owner/lease while paused: an in-flight fetch may
    # still finish and persist its result through the paused-aware guard.
    apply_job_status(job, JobStatus.PAUSED.value)
    from ..services.crawler import add_event, serialize_job

    add_event(session, job.id, "job_paused", "Обход приостановлен пользователем.")
    await session.commit()
    paused = manager.pause(job_id)
    await session.refresh(job)
    payload = serialize_job(job)
    payload["paused_inline_worker"] = paused
    return payload


@router.post("/crawl/jobs/{job_id}/resume")
async def resume_job(
    job_id: str, session: SessionDep, manager: ManagerDep, user: CurrentUserDep
) -> dict[str, Any]:
    job = await _lock_accessible_job_for_write(session, job_id, user)
    if job.status != JobStatus.PAUSED.value:
        raise HTTPException(status_code=409, detail="Продолжить можно только приостановленный обход")
    # Resume clears ownership/lease so either the same inline control or any
    # queue worker can atomically claim the job.
    apply_job_status(job, JobStatus.RUNNING.value, clear_lease=True)
    job.started_at = job.started_at or utcnow()
    from ..services.crawler import add_event, serialize_job

    add_event(session, job.id, "job_resumed", "Обход продолжен пользователем.")
    await session.commit()
    queue = await manager.resume_dispatch(job_id)
    await session.refresh(job)
    payload = serialize_job(job)
    payload["queue"] = queue
    return payload


@router.post("/crawl/jobs/{job_id}/cancel")
async def cancel_job(
    job_id: str, session: SessionDep, manager: ManagerDep, user: CurrentUserDep
) -> dict[str, Any]:
    job = await _lock_accessible_job_for_write(session, job_id, user)
    if job.status not in ACTIVE_STATUSES:
        raise HTTPException(status_code=409, detail="Обход уже завершён")
    now = utcnow()
    apply_job_status(job, JobStatus.CANCELLED.value, now=now)
    await session.execute(
        update(CrawlTask)
        .where(
            CrawlTask.job_id == job.id,
            CrawlTask.status.in_([TaskStatus.QUEUED.value, TaskStatus.RUNNING.value]),
        )
        .values(status=TaskStatus.SKIPPED.value, error="cancelled_by_user", processed_at=now)
    )
    await session.execute(delete(CrawlReservation).where(CrawlReservation.job_id == job.id))
    from ..services.crawler import add_event, serialize_job

    add_event(session, job.id, "job_cancelled", "Обход отменён пользователем.")
    await session.commit()
    manager.cancel(job_id)
    await session.refresh(job)
    return serialize_job(job)
