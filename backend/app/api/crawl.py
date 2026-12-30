"""Crawl job endpoints: start, inspect, pause, resume, cancel."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, status
from sqlalchemy import func, select, update

from ..enums import JobStatus, TaskStatus
from ..models import CrawlEvent, CrawlJob, CrawlTask, utcnow
from ..schemas import CrawlCreate, CrawlRerunRequest
from .deps import ManagerDep, SessionDep, SettingsDep
from .workspaces import MUTATION_BLOCKED_DEMO, get_workspace_or_404

router = APIRouter(prefix="/api", tags=["crawl"])

ACTIVE_STATUSES = {
    JobStatus.QUEUED.value,
    JobStatus.RUNNING.value,
    JobStatus.PAUSED.value,
}


async def _get_job_or_404(session: SessionDep, job_id: str) -> CrawlJob:
    job = await session.get(CrawlJob, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Задача обхода не найдена")
    return job


@router.post("/workspaces/{workspace_id}/crawl", status_code=status.HTTP_201_CREATED)
async def start_crawl(
    workspace_id: str,
    body: CrawlCreate,
    session: SessionDep,
    settings: SettingsDep,
    manager: ManagerDep,
) -> dict[str, Any]:
    workspace = await get_workspace_or_404(session, workspace_id)
    if workspace.is_demo:
        raise HTTPException(status_code=409, detail=MUTATION_BLOCKED_DEMO)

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

    from ..services.crawler import create_crawl_job

    try:
        job, _task = await create_crawl_job(
            session,
            settings,
            workspace,
            url=normalized,
            max_depth=body.max_depth,
            max_pages=body.max_pages,
            max_pages_per_domain=min(body.max_pages_per_domain, body.max_pages),
            follow_external=body.follow_external,
            request_delay_ms=delay_ms,
        )
    except Exception as exc:
        from ..services.urls import InvalidURL

        if isinstance(exc, InvalidURL):
            raise HTTPException(status_code=422, detail=exc.message) from exc
        raise

    workspace.seed_url = normalized
    workspace.updated_at = utcnow()
    job_id = job.id
    await session.commit()

    from ..services.crawler import serialize_job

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
    body: CrawlRerunRequest | None = None,
) -> dict[str, Any]:
    source_job = await _get_job_or_404(session, job_id)
    workspace = await get_workspace_or_404(session, source_job.workspace_id)
    if workspace.is_demo:
        raise HTTPException(status_code=409, detail=MUTATION_BLOCKED_DEMO)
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

    from ..services.crawler import add_event, create_crawl_job, serialize_job
    from ..services.graph import safe_site
    from ..services.urls import url_hash

    now = utcnow()
    try:
        new_job, _first_task = await create_crawl_job(
            session,
            settings,
            workspace,
            url=normalized_urls[0],
            max_depth=max_depth,
            max_pages=max_pages,
            max_pages_per_domain=min(max_pages_per_domain, max_pages),
            follow_external=follow_external,
            request_delay_ms=delay_ms,
        )
    except InvalidURL as exc:
        raise HTTPException(status_code=422, detail=exc.message) from exc
    for extra_url in normalized_urls[1:]:
        site = safe_site(extra_url)
        if not site:
            continue
        session.add(
            CrawlTask(
                job_id=new_job.id,
                url=extra_url,
                normalized_url=extra_url,
                url_hash=url_hash(extra_url),
                domain=site,
                depth=0,
                parent_url=None,
                status=TaskStatus.QUEUED.value,
            )
        )
    new_job.config = {
        **(new_job.config or {}),
        "trigger": "rerun",
        "rerun_of": source_job.id,
    }
    add_event(
        session,
        new_job.id,
        "rerun_created",
        f"Повторный запуск обхода {source_job.id}",
        data={"source_job_id": source_job.id, "urls": normalized_urls},
    )
    workspace.seed_url = normalized_urls[0]
    workspace.updated_at = now
    new_job_id = new_job.id
    await session.commit()
    queue = await manager.dispatch(new_job_id)
    saved = await _get_job_or_404(session, new_job_id)
    payload = serialize_job(saved)
    payload["queue"] = queue
    payload["rerun_of"] = source_job.id
    return payload


@router.get("/workspaces/{workspace_id}/jobs")
async def list_jobs(workspace_id: str, session: SessionDep, limit: int = 20) -> list[dict[str, Any]]:
    await get_workspace_or_404(session, workspace_id)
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
async def get_job(job_id: str, session: SessionDep) -> dict[str, Any]:
    job = await _get_job_or_404(session, job_id)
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
async def pause_job(job_id: str, session: SessionDep, manager: ManagerDep) -> dict[str, Any]:
    job = await _get_job_or_404(session, job_id)
    if job.status == JobStatus.PAUSED.value:
        from ..services.crawler import serialize_job

        return serialize_job(job)
    if job.status not in {JobStatus.QUEUED.value, JobStatus.RUNNING.value}:
        raise HTTPException(status_code=409, detail="Приостановить можно только активный обход")
    job.status = JobStatus.PAUSED.value
    job.updated_at = utcnow()
    from ..services.crawler import add_event, serialize_job

    add_event(session, job.id, "job_paused", "Обход приостановлен пользователем.")
    await session.commit()
    paused = manager.pause(job_id)
    await session.refresh(job)
    payload = serialize_job(job)
    payload["paused_inline_worker"] = paused
    return payload


@router.post("/crawl/jobs/{job_id}/resume")
async def resume_job(job_id: str, session: SessionDep, manager: ManagerDep) -> dict[str, Any]:
    job = await _get_job_or_404(session, job_id)
    if job.status != JobStatus.PAUSED.value:
        raise HTTPException(status_code=409, detail="Продолжить можно только приостановленный обход")
    job.status = JobStatus.RUNNING.value
    job.started_at = job.started_at or utcnow()
    job.updated_at = utcnow()
    from ..services.crawler import add_event, serialize_job

    add_event(session, job.id, "job_resumed", "Обход продолжен пользователем.")
    await session.commit()
    queue = await manager.resume_dispatch(job_id)
    await session.refresh(job)
    payload = serialize_job(job)
    payload["queue"] = queue
    return payload


@router.post("/crawl/jobs/{job_id}/cancel")
async def cancel_job(job_id: str, session: SessionDep, manager: ManagerDep) -> dict[str, Any]:
    job = await _get_job_or_404(session, job_id)
    if job.status not in ACTIVE_STATUSES:
        raise HTTPException(status_code=409, detail="Обход уже завершён")
    now = utcnow()
    job.status = JobStatus.CANCELLED.value
    job.finished_at = now
    job.updated_at = now
    await session.execute(
        update(CrawlTask)
        .where(
            CrawlTask.job_id == job.id,
            CrawlTask.status.in_([TaskStatus.QUEUED.value, TaskStatus.RUNNING.value]),
        )
        .values(status=TaskStatus.SKIPPED.value, error="cancelled_by_user", processed_at=now)
    )
    from ..services.crawler import add_event, serialize_job

    add_event(session, job.id, "job_cancelled", "Обход отменён пользователем.")
    await session.commit()
    manager.cancel(job_id)
    await session.refresh(job)
    return serialize_job(job)
