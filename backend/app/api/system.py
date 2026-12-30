"""Health, observability and capability endpoints (no secrets are exposed)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from sqlalchemy import func, select, text

from ..enums import JobStatus
from ..models import CrawlJob, CrawlSchedule, utcnow
from ..services.authz import accessible_workspace_ids
from ..services.demo import DEMO_DISCLAIMER, DEMO_WORKSPACE_ID
from ..services.export import COVERAGE_STATEMENT
from ..services.graph import iso_utc
from ..services.heartbeat import (
    get_worker_heartbeat,
    heartbeat_is_fresh,
    worker_heartbeat_age_seconds,
)
from ..services.metrics import metrics as global_metrics
from .deps import AIDep, CurrentUserDep, RedisDep, SessionDep, SettingsDep

router = APIRouter(prefix="/api", tags=["system"])

ACTIVE_JOB_STATUSES = (
    JobStatus.QUEUED.value,
    JobStatus.RUNNING.value,
    JobStatus.PAUSED.value,
)


async def _health_components(
    session: SessionDep,
    settings: SettingsDep,
    redis: RedisDep,
    *,
    workspace_ids: list[str] | None = None,
) -> tuple[str, dict[str, Any], dict[str, Any]]:
    now = utcnow()
    database_status = "healthy"
    database_error: str | None = None
    try:
        await session.execute(text("SELECT 1"))
    except Exception as exc:  # pragma: no cover - defensive DB failure path
        database_status = "unavailable"
        database_error = type(exc).__name__

    if not settings.redis_enabled:
        redis_status = "disabled"
        redis_connected = False
        redis_error: str | None = None
    elif redis is None:
        redis_status = "unavailable"
        redis_connected = False
        redis_error = "not_configured"
    else:
        if settings.crawler_mode == "redis" and redis.connected:
            redis_connected = await redis.ping()
        else:
            redis_connected = bool(redis.connected)
        redis_status = "healthy" if redis_connected else "unavailable"
        redis_error = None if redis_connected else "unreachable"
    queue_length = 0
    processing_length = 0
    if redis is not None and redis.connected:
        queue_length = await redis.queue_length()
        processing_length = await redis.processing_length()

    job_stmt = select(func.count()).select_from(CrawlJob).where(CrawlJob.status.in_(ACTIVE_JOB_STATUSES))
    schedule_stmt = (
        select(func.count())
        .select_from(CrawlSchedule)
        .where(CrawlSchedule.enabled.is_(True), CrawlSchedule.next_run_at <= now)
    )
    if workspace_ids is not None:
        job_stmt = job_stmt.where(CrawlJob.workspace_id.in_(workspace_ids))
        schedule_stmt = schedule_stmt.where(CrawlSchedule.workspace_id.in_(workspace_ids))
    active_jobs = int(await session.scalar(job_stmt) or 0)
    due_schedules = int(await session.scalar(schedule_stmt) or 0)

    heartbeat_row = await get_worker_heartbeat(session)
    heartbeat_age = worker_heartbeat_age_seconds(heartbeat_row, now=now)
    heartbeat_fresh = heartbeat_is_fresh(heartbeat_row, settings, now=now)
    if settings.crawler_mode == "inline":
        worker_status = "healthy"
        worker_detail = "Встроенный обработчик работает в процессе API"
    elif not redis_connected:
        worker_status = "unavailable"
        worker_detail = "Очередь Redis недоступна — отдельный воркер не может получать задания"
    elif heartbeat_fresh:
        worker_status = "healthy"
        worker_detail = "Воркер регулярно отправляет heartbeat"
    elif heartbeat_row is not None:
        worker_status = "degraded"
        worker_detail = "Heartbeat воркера устарел"
    else:
        worker_status = "unavailable"
        worker_detail = "Воркер ещё не регистрировался (heartbeat отсутствует)"

    scheduler_status = "healthy" if settings.scheduler_enabled else "disabled"
    components = {
        "backend": {"status": "healthy"},
        "database": {
            "status": database_status,
            "engine": "sqlite" if settings.is_sqlite else "postgresql",
            **({"error": database_error} if database_error else {}),
        },
        "redis": {
            "status": redis_status,
            "enabled": settings.redis_enabled,
            "connected": redis_connected,
            "queue_length": queue_length,
            "processing_length": processing_length,
            "error": redis_error,
            "optional_in_local_mode": settings.crawler_mode == "inline",
        },
        "worker": {
            "status": worker_status,
            "mode": settings.crawler_mode,
            "detail": worker_detail,
            "last_heartbeat_at": iso_utc(heartbeat_row.last_seen_at) if heartbeat_row else None,
            "heartbeat_age_s": round(heartbeat_age, 1) if heartbeat_age is not None else None,
        },
        "scheduler": {
            "status": scheduler_status,
            "enabled": settings.scheduler_enabled,
            "due": due_schedules,
        },
    }
    if database_status == "unavailable":
        overall = "unavailable"
    elif settings.crawler_mode == "redis" and (redis_status != "healthy" or worker_status != "healthy"):
        overall = "degraded"
    elif settings.crawler_mode == "inline" and worker_status != "healthy":
        overall = "degraded"
    else:
        overall = "healthy"
    return overall, components, {"active_jobs": active_jobs, "due_schedules": due_schedules}


@router.get("/health")
async def health(session: SessionDep, settings: SettingsDep, ai: AIDep, redis: RedisDep) -> Any:
    overall, components, counts = await _health_components(session, settings, redis)
    payload = {
        "status": overall,
        "ok": overall == "healthy",
        "name": settings.app_name,
        "version": settings.app_version,
        "database": "sqlite" if settings.is_sqlite else "postgresql",
        "ai_configured": settings.ai_configured,
        "search_configured": settings.search_configured,
        "components": components,
        "active_jobs": counts["active_jobs"],
        "timestamp": iso_utc(utcnow()),
    }
    if overall == "unavailable":
        return JSONResponse(status_code=503, content=payload)
    return payload


@router.get("/metrics")
async def metrics_endpoint(user: CurrentUserDep) -> dict[str, Any]:
    del user
    return {
        "generated_at": iso_utc(utcnow()),
        "metrics": global_metrics.snapshot(),
        "notes": "In-process counters for the current API/worker process; durable job state is in the database.",
    }


@router.get("/system")
async def system_info(
    session: SessionDep,
    settings: SettingsDep,
    ai: AIDep,
    redis: RedisDep,
    user: CurrentUserDep,
) -> dict[str, Any]:
    ai_info = ai.status()
    workspace_ids = await accessible_workspace_ids(session, user, include_demo=True)
    overall, components, counts = await _health_components(
        session, settings, redis, workspace_ids=workspace_ids
    )
    redis_connected = bool(components["redis"]["connected"])
    queue_length = int(components["redis"]["queue_length"])
    return {
        "app_name": settings.app_name,
        "version": settings.app_version,
        "environment": settings.app_env,
        "database": "sqlite" if settings.is_sqlite else "postgresql",
        "health": {
            "status": overall,
            "components": components,
            "active_jobs": counts["active_jobs"],
            "due_schedules": counts["due_schedules"],
        },
        "worker": components["worker"],
        "scheduler": components["scheduler"],
        "metrics": global_metrics.snapshot(),
        "ai": ai_info,
        "search": {
            "configured": settings.search_configured,
            "provider": settings.search_provider.strip().lower() or None,
            "api_key_env": settings.search_api_key_env,
            "notice": (
                "Веб-поиск настроен: результаты используются только как подсказки для стартовых URL."
                if settings.search_configured
                else "Веб-поиск не настроен. Это необязательная функция; обход работает по указанному URL."
            ),
        },
        "limits": {
            "max_depth": settings.crawl_max_depth_cap,
            "max_pages": settings.crawl_max_pages_cap,
            "max_pages_per_domain": settings.crawl_max_pages_per_domain_cap,
            "default_depth": settings.crawl_default_max_depth,
            "default_pages": settings.crawl_default_max_pages,
            "default_pages_per_domain": settings.crawl_default_max_pages_per_domain,
            "default_request_delay_ms": settings.crawler_request_delay_ms,
            "min_request_delay_ms": 250,
            "max_request_delay_ms": 10_000,
            "max_redirects": settings.crawler_max_redirects,
            "max_response_bytes": settings.crawler_max_response_bytes,
            "max_links_per_page": settings.crawler_max_links_per_page,
            "graph_max_nodes": settings.graph_max_nodes,
            "graph_max_edges": settings.graph_max_edges,
            "scheduler_min_interval_minutes": settings.scheduler_min_interval_minutes,
            "scheduler_max_interval_minutes": settings.scheduler_max_interval_minutes,
            "snapshot_text_max_chars": settings.snapshot_text_max_chars,
        },
        "crawler": {
            "user_agent": settings.crawler_user_agent,
            "robots_txt": "enforced",
            "mode": settings.crawler_mode,
            "queue": ("redis" if redis_connected and settings.crawler_mode == "redis" else "in-process"),
            "redis": {
                "enabled": settings.redis_enabled,
                "connected": redis_connected,
                "queue_length": queue_length,
                "processing_length": int(components["redis"]["processing_length"]),
                "role": "crawl queue + short-lived cache (optional in local mode)",
            },
            "cache_ttl_s": settings.search_cache_ttl_s,
            "global_concurrency": settings.crawler_global_concurrency,
            "blocked_targets": [
                "localhost",
                "private IPv4/IPv6",
                "link-local IPv4/IPv6",
                "cloud metadata endpoints",
                "non-http(s) schemes",
            ],
        },
        "coverage_statement": COVERAGE_STATEMENT,
        "demo_workspace_id": DEMO_WORKSPACE_ID,
        "demo_disclaimer": DEMO_DISCLAIMER,
    }
