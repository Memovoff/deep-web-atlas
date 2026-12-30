"""Health and capability endpoints (no secrets are exposed)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from sqlalchemy import text

from ..services.demo import DEMO_DISCLAIMER, DEMO_WORKSPACE_ID
from ..services.export import COVERAGE_STATEMENT
from .deps import AIDep, RedisDep, SessionDep, SettingsDep

router = APIRouter(prefix="/api", tags=["system"])


@router.get("/health")
async def health(session: SessionDep, settings: SettingsDep, ai: AIDep) -> dict[str, Any]:
    await session.execute(text("SELECT 1"))
    return {
        "status": "ok",
        "name": settings.app_name,
        "version": settings.app_version,
        "database": "sqlite" if settings.is_sqlite else "postgresql",
        "ai_configured": settings.ai_configured,
        "search_configured": settings.search_configured,
    }


@router.get("/system")
async def system_info(settings: SettingsDep, ai: AIDep, redis: RedisDep) -> dict[str, Any]:
    ai_info = ai.status()
    redis_connected = bool(redis is not None and redis.connected)
    queue_length = await redis.queue_length() if redis_connected and redis is not None else 0
    return {
        "app_name": settings.app_name,
        "version": settings.app_version,
        "environment": settings.app_env,
        "database": "sqlite" if settings.is_sqlite else "postgresql",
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
