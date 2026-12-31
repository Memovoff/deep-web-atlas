"""FastAPI application entrypoint for DEEP WEB ATLAS."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress  # noqa: F401
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy import func, select

from .api import ai as ai_router
from .api import auth as auth_router
from .api import crawl as crawl_router
from .api import graph as graph_router
from .api import history as history_router
from .api import review as review_router
from .api import schedules as schedules_router
from .api import search as search_router
from .api import system as system_router
from .api import workspaces as workspaces_router
from .config import Settings, get_settings
from .db import create_engine, create_session_factory, init_database
from .logging_setup import configure_logging
from .models import Workspace
from .services.ai import AIService
from .services.crawler import CrawlManager
from .services.demo import seed_demo
from .services.metrics import metrics
from .services.network import SafeFetcher
from .services.passwords import PasswordService
from .services.queue_recovery import (
    maintenance_loop,
    recover_inline_jobs_on_startup,
    recover_worker_queue_state,
)
from .services.rate_limit import RateLimiter
from .services.redis_bridge import RedisBridge
from .services.scheduler import scheduler_loop

logger = logging.getLogger("atlas")

PROJECT_ROOT = Path(__file__).resolve().parents[2]
FRONTEND_DIST = PROJECT_ROOT / "frontend" / "dist"

# The SPA is same-origin and self-contained (fonts and assets are bundled). Inline styles
# are allowed because React sets style attributes for meters/progress bars/swatches.
CONTENT_SECURITY_POLICY = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; font-src 'self' data:; connect-src 'self'; object-src 'none'; "
    "base-uri 'self'; frame-ancestors 'none'; form-action 'self'"
)

_VALIDATION_MESSAGES = {
    "missing": "Обязательное поле",
    "string_too_short": "Слишком короткое значение",
    "string_too_long": "Слишком длинное значение",
    "too_long": "Слишком много элементов",
    "too_short": "Слишком мало элементов",
    "greater_than_equal": "Значение меньше допустимого",
    "less_than_equal": "Значение больше допустимого",
    "greater_than": "Значение должно быть больше",
    "less_than": "Значение должно быть меньше",
    "int_parsing": "Ожидается целое число",
    "int_type": "Ожидается целое число",
    "float_parsing": "Ожидается число",
    "bool_parsing": "Ожидается логическое значение",
    "enum": "Недопустимое значение",
    "literal_error": "Недопустимое значение",
    "string_type": "Ожидается строка",
    "json_invalid": "Некорректный JSON",
}


def create_app(
    settings: Settings | None = None,
    *,
    fetcher: SafeFetcher | None = None,
    ai_transport: httpx.AsyncBaseTransport | None = None,
    frontend_dist: Path | None = None,
    redis_bridge: RedisBridge | None = None,
) -> FastAPI:
    app_settings = settings or get_settings()
    configure_logging(app_settings)
    metrics.reset()
    engine = create_engine(app_settings.database_url)
    session_factory = create_session_factory(engine)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if app_settings.auto_create_tables:
            await init_database(engine)
        async with session_factory() as session:
            if app_settings.demo_auto_seed:
                count = await session.scalar(select(func.count()).select_from(Workspace))
                if not count:
                    await seed_demo(session)
        bridge = redis_bridge if redis_bridge is not None else RedisBridge(app_settings)
        await bridge.connect()
        app.state.redis = bridge
        manager = CrawlManager(app_settings, session_factory, fetcher=fetcher, redis_bridge=bridge)
        app.state.crawl_manager = manager
        redis_queue_mode = app_settings.crawler_mode == "redis" and bridge.connected
        if redis_queue_mode:
            # Requeue crashed in-flight jobs, preserve live worker leases, drop
            # stale entries and re-enqueue DB queued jobs missing from Redis.
            await recover_worker_queue_state(session_factory, bridge)
            logger.info("Crawler queue: Redis; background jobs run in the standalone worker process")
        else:
            # Inline single-process mode: no other live worker exists at startup.
            startup_jobs = await recover_inline_jobs_on_startup(session_factory)
            for job_id in startup_jobs:
                await manager.dispatch(job_id)
        maintenance_stop = asyncio.Event()
        maintenance_task: asyncio.Task[None] | None = None
        if app_settings.queue_reconcile_interval_s > 0:
            maintenance_task = asyncio.create_task(
                maintenance_loop(
                    session_factory,
                    bridge,
                    manager,
                    maintenance_stop,
                    interval_s=app_settings.queue_reconcile_interval_s,
                    redis_queue_mode=redis_queue_mode,
                ),
                name="atlas-maintenance",
            )
            app.state.maintenance_task = maintenance_task
        scheduler_stop = asyncio.Event()
        scheduler_task: asyncio.Task[None] | None = None
        if app_settings.scheduler_enabled:
            scheduler_task = asyncio.create_task(
                scheduler_loop(app_settings, session_factory, manager, scheduler_stop),
                name="atlas-scheduler",
            )
            app.state.scheduler_task = scheduler_task
        logger.info(
            "DEEP WEB ATLAS %s started (db=%s, crawler=%s, redis=%s, scheduler=%s)",
            app_settings.app_version,
            "sqlite" if app_settings.is_sqlite else "postgresql",
            app_settings.crawler_mode,
            "connected" if bridge.connected else "off",
            "on" if scheduler_task else "off",
        )
        try:
            yield
        finally:
            maintenance_stop.set()
            if maintenance_task is not None:
                try:
                    await asyncio.wait_for(maintenance_task, timeout=2.0)
                except (TimeoutError, asyncio.CancelledError):
                    maintenance_task.cancel()
                    with suppress(asyncio.CancelledError, Exception):
                        await maintenance_task
            scheduler_stop.set()
            if scheduler_task is not None:
                try:
                    await asyncio.wait_for(scheduler_task, timeout=3.0)
                except (TimeoutError, asyncio.CancelledError):
                    scheduler_task.cancel()
                    with suppress(asyncio.CancelledError, Exception):
                        await scheduler_task
            # Graceful shutdown releases this process's running jobs to queued so
            # the next start / other worker can resume them without manual action.
            await manager.shutdown(release_jobs=True)
            await bridge.close()
            await engine.dispose()

    app = FastAPI(
        title=app_settings.app_name,
        version=app_settings.app_version,
        description=(
            "Local-first research platform: controlled public-web crawling, evidence-backed "
            "graph storage and an interactive map."
        ),
        lifespan=lifespan,
    )
    app.state.settings = app_settings
    app.state.engine = engine
    app.state.session_factory = session_factory
    app.state.crawl_manager = None
    app.state.redis = None
    app.state.ai = AIService(app_settings, transport=ai_transport)
    app.state.password_service = PasswordService(app_settings)
    app.state.rate_limiter = RateLimiter()

    app.add_middleware(
        CORSMiddleware,
        allow_origins=app_settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Accept", "Content-Type", "X-CSRF-Token"],
    )

    @app.middleware("http")
    async def security_headers(request: Request, call_next: Any) -> Any:
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("Permissions-Policy", "geolocation=(), microphone=(), camera=()")
        response.headers.setdefault("X-Permitted-Cross-Domain-Policies", "none")
        path = request.url.path
        if path.startswith("/api"):
            response.headers.setdefault("Cache-Control", "no-store")
            response.headers.setdefault("Pragma", "no-cache")
        # Swagger/ReDoc load their own assets from a CDN; the product UI does not need them.
        if not (path.startswith("/docs") or path.startswith("/redoc") or path == "/openapi.json"):
            response.headers.setdefault("Content-Security-Policy", CONTENT_SECURITY_POLICY)
        return response

    app.include_router(system_router.router)
    app.include_router(auth_router.router)
    app.include_router(workspaces_router.router)
    app.include_router(crawl_router.router)
    app.include_router(graph_router.router)
    app.include_router(history_router.router)
    app.include_router(review_router.router)
    app.include_router(schedules_router.router)
    app.include_router(search_router.router)
    app.include_router(ai_router.router)

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(_request: Request, exc: RequestValidationError) -> JSONResponse:
        errors: list[dict[str, str]] = []
        for error in exc.errors():
            location = [str(part) for part in error.get("loc", ()) if part not in {"body", "query", "path"}]
            field = ".".join(location) or "запрос"
            raw_type = str(error.get("type", ""))
            message = _VALIDATION_MESSAGES.get(raw_type)
            if message is None:
                if raw_type.startswith("value_error"):
                    raw_msg = str(error.get("msg", ""))
                    message = (
                        raw_msg.split("Value error, ", 1)[-1]
                        if "Value error, " in raw_msg
                        else "Некорректное значение"
                    )
                else:
                    message = "Некорректное значение"
            errors.append({"field": field, "message": message})
        first = errors[0] if errors else {"field": "запрос", "message": "Некорректные параметры"}
        detail = f"Некорректные параметры запроса: {first['field']} — {first['message']}"
        return JSONResponse(status_code=422, content={"detail": detail, "errors": errors})

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled error on %s %s", request.method, request.url.path)
        return JSONResponse(status_code=500, content={"detail": "Внутренняя ошибка сервера"})

    dist_dir = frontend_dist or FRONTEND_DIST

    @app.get("/{full_path:path}", include_in_schema=False)
    async def serve_frontend(full_path: str) -> Any:
        if full_path.startswith("api/") or full_path == "api":
            return JSONResponse(status_code=404, content={"detail": "Маршрут API не найден"})
        index_file = dist_dir / "index.html"
        if not index_file.is_file():
            if full_path in {"", "index.html"}:
                return JSONResponse(
                    {
                        "name": app_settings.app_name,
                        "version": app_settings.app_version,
                        "message": "API работает. Соберите фронтенд (npm run build) или запустите Vite dev-сервер.",
                        "docs": "/docs",
                    }
                )
            return JSONResponse(
                status_code=404,
                content={"detail": "Интерфейс не собран. Запустите npm run build во frontend."},
            )
        if full_path:
            candidate = (dist_dir / full_path).resolve()
            try:
                candidate.relative_to(dist_dir.resolve())
            except ValueError:
                return JSONResponse(status_code=404, content={"detail": "Файл не найден"})
            if candidate.is_file():
                return FileResponse(candidate)
            if full_path.startswith("assets/"):
                return JSONResponse(status_code=404, content={"detail": "Файл не найден"})
        return FileResponse(index_file)

    return app


app = create_app()
