"""Controlled asynchronous crawler with pause/resume/cancel and provenance.

Design notes:
- one active worker task per job, at most `crawler_global_concurrency` jobs fetch
  simultaneously;
- network work happens outside DB sessions; each page is persisted in a single
  transaction and re-checks job state so a cancelled job never gets overwritten;
- robots.txt is checked before every page, request pacing is per host;
- the queue is persisted in `crawl_tasks`, so an interrupted job can be resumed
  after a server restart (jobs are moved to `paused` on startup).
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import asdict, dataclass
from typing import Any, Literal

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ..config import Settings
from ..enums import (
    EdgeType,
    JobStatus,
    NodeType,
    SourceKind,
    TaskStatus,
    VerificationStatus,
    WorkspaceNodeRole,
)
from ..models import (
    CrawlEvent,
    CrawlJob,
    CrawlTask,
    Node,
    Page,
    Workspace,
    utcnow,
)
from .graph import (
    ensure_edge,
    ensure_node,
    ensure_source,
    ensure_workspace_node,
    link_page_to_domain,
    safe_site,
)
from .network import FetchError, FetchResult, SafeFetcher
from .parser import ParsedPage, parse_html
from .robots import RobotsCache
from .urls import InvalidURL, hostname_of, normalize_url, url_hash

logger = logging.getLogger("atlas.crawler")

_PAUSED = object()


@dataclass(frozen=True)
class TaskSnapshot:
    job_id: str
    workspace_id: str
    task_id: str
    url: str
    depth: int
    max_depth: int
    max_pages: int
    max_pages_per_domain: int
    follow_external: bool
    request_delay_ms: int


@dataclass
class FetchOutcome:
    kind: Literal["fetched", "skipped", "error"]
    reason: str = ""
    message: str = ""
    parsed: ParsedPage | None = None
    fetched: FetchResult | None = None


@dataclass
class _JobControl:
    job_id: str
    resume_event: asyncio.Event
    cancelled: bool = False
    task: asyncio.Task[None] | None = None


def add_event(
    session: AsyncSession,
    job_id: str,
    event_type: str,
    message: str,
    *,
    level: str = "info",
    data: dict[str, Any] | None = None,
) -> CrawlEvent:
    event = CrawlEvent(
        job_id=job_id,
        level=level,
        event_type=event_type,
        message=message[:1000],
        data=data or {},
    )
    session.add(event)
    return event


def serialize_job(job: CrawlJob) -> dict[str, Any]:
    return {
        "id": job.id,
        "workspace_id": job.workspace_id,
        "root_url": job.root_url,
        "status": job.status,
        "max_depth": job.max_depth,
        "max_pages": job.max_pages,
        "max_pages_per_domain": job.max_pages_per_domain,
        "follow_external": job.follow_external,
        "request_delay_ms": job.request_delay_ms,
        "pages_fetched": job.pages_fetched,
        "pages_failed": job.pages_failed,
        "pages_skipped": job.pages_skipped,
        "nodes_discovered": job.nodes_discovered,
        "error": job.error,
        "config": job.config or {},
        "created_at": _iso(job.created_at),
        "started_at": _iso(job.started_at),
        "finished_at": _iso(job.finished_at),
        "updated_at": _iso(job.updated_at),
    }


def serialize_event(event: CrawlEvent) -> dict[str, Any]:
    return {
        "id": event.id,
        "job_id": event.job_id,
        "level": event.level,
        "event_type": event.event_type,
        "message": event.message,
        "data": event.data or {},
        "created_at": _iso(event.created_at),
    }


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    return value.replace(microsecond=0).isoformat() + "Z"


async def recover_interrupted_jobs(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    statuses: tuple[str, ...] = ("queued", "running"),
    message: str = "Сервер был перезапущен: обход приостановлен, его можно продолжить вручную.",
) -> int:
    """On startup: jobs interrupted without a live worker become paused for manual resume.

    In Redis queue mode the worker calls this with `statuses=("running",)` so queued
    jobs still present in the Redis list are not touched and start normally.
    """
    async with session_factory() as session:
        jobs = (await session.scalars(select(CrawlJob).where(CrawlJob.status.in_(list(statuses))))).all()
        for job in jobs:
            job.status = JobStatus.PAUSED.value
            job.updated_at = utcnow()
            await session.execute(
                update(CrawlTask)
                .where(CrawlTask.job_id == job.id, CrawlTask.status == TaskStatus.RUNNING.value)
                .values(status=TaskStatus.QUEUED.value)
            )
            add_event(
                session,
                job.id,
                "server_restart",
                message,
                level="warning",
            )
        await session.commit()
        return len(jobs)


class CrawlManager:
    def __init__(
        self,
        settings: Settings,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        fetcher: SafeFetcher | None = None,
        redis_bridge: Any | None = None,
    ) -> None:
        self.settings = settings
        self.session_factory = session_factory
        self.fetcher = fetcher or SafeFetcher(settings)
        self.robots = RobotsCache(self.fetcher, settings)
        self.redis_bridge = redis_bridge
        self._controls: dict[str, _JobControl] = {}
        self._semaphore = asyncio.Semaphore(max(1, settings.crawler_global_concurrency))
        self._host_locks: dict[str, asyncio.Lock] = {}
        self._last_request: dict[str, float] = {}

    # ------------------------------------------------------------------ control
    def _uses_redis_queue(self) -> bool:
        return bool(
            self.redis_bridge is not None
            and getattr(self.redis_bridge, "connected", False)
            and self.settings.crawler_mode == "redis"
        )

    async def dispatch(self, job_id: str) -> str:
        """Queue a new job: Redis for the standalone worker, else inline background task."""
        if self._uses_redis_queue():
            try:
                if await self.redis_bridge.enqueue_job(job_id):
                    return "redis"
            except Exception:
                logger.exception("Redis enqueue failed; falling back to inline worker")
        self.start(job_id)
        return "inline"

    async def resume_dispatch(self, job_id: str) -> str:
        """Resume a paused job in this process or hand it to the Redis worker."""
        control = self._controls.get(job_id)
        if control is not None and not control.cancelled:
            control.resume_event.set()
            return "inline"
        return await self.dispatch(job_id)

    def trigger(self, job_id: str) -> None:
        """Called by the queue worker: wake a paused control or start a fresh run."""
        control = self._controls.get(job_id)
        if control is not None:
            if not control.cancelled:
                control.resume_event.set()
            return
        self.start(job_id)

    def start(self, job_id: str) -> None:
        if job_id in self._controls:
            return
        control = _JobControl(job_id=job_id, resume_event=asyncio.Event())
        control.resume_event.set()
        control.task = asyncio.create_task(self._run_job(job_id, control), name=f"crawl-{job_id}")
        self._controls[job_id] = control

    def pause(self, job_id: str) -> bool:
        control = self._controls.get(job_id)
        if control is None:
            return False
        control.resume_event.clear()
        return True

    def running_count(self) -> int:
        """Workers that are not paused/cancelled (used by the queue worker loop)."""
        return sum(
            1
            for control in self._controls.values()
            if not control.cancelled
            and control.resume_event.is_set()
            and control.task is not None
            and not control.task.done()
        )

    def cancel(self, job_id: str) -> bool:
        control = self._controls.get(job_id)
        if control is None:
            return False
        control.cancelled = True
        control.resume_event.set()
        return True

    def active_job_ids(self) -> set[str]:
        return set(self._controls)

    async def shutdown(self) -> None:
        controls = list(self._controls.values())
        tasks: list[asyncio.Task[None]] = []
        for control in controls:
            control.cancelled = True
            control.resume_event.set()
            if control.task is not None:
                tasks.append(control.task)
        if tasks:
            done, pending = await asyncio.wait(tasks, timeout=3.0)
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
        await self.fetcher.aclose()

    @property
    def host_locks(self) -> dict[str, asyncio.Lock]:
        return self._host_locks

    # --------------------------------------------------------------- validation
    async def validate_target(self, url: str) -> str:
        """Normalize and verify that the host resolves only to public IPs."""
        normalized = normalize_url(url)
        from urllib.parse import urlsplit

        parts = urlsplit(normalized)
        host = (parts.hostname or "").lower()
        port = parts.port or (443 if parts.scheme == "https" else 80)
        await self.fetcher.resolve_public(host, port)
        return normalized

    # ---------------------------------------------------------------- job runner
    async def _run_job(self, job_id: str, control: _JobControl) -> None:
        try:
            if control.cancelled:
                return
            await self._prepare_worker(job_id)
            while True:
                if control.cancelled:
                    return
                if not control.resume_event.is_set():
                    await control.resume_event.wait()
                    continue
                snapshot = await self._claim_next(job_id)
                if snapshot is _PAUSED:
                    control.resume_event.clear()
                    continue
                if snapshot is None:
                    return
                if control.cancelled:
                    return
                # The concurrency slot is held only for the network fetch, never
                # while a job is paused waiting for the user.
                async with self._semaphore:
                    if control.cancelled:
                        return
                    outcome = await self._fetch_page(snapshot, control)  # type: ignore[arg-type]
                if control.cancelled:
                    return
                await self._apply_outcome(job_id, snapshot.task_id, outcome)  # type: ignore[union-attr]
        except asyncio.CancelledError:
            raise
        except Exception:  # pragma: no cover - defensive path
            logger.exception("Crawl job %s crashed", job_id)
            await self._mark_failed(job_id)
        finally:
            current = self._controls.get(job_id)
            if current is control:
                self._controls.pop(job_id, None)

    async def _prepare_worker(self, job_id: str) -> None:
        async with self.session_factory() as session:
            job = await session.get(CrawlJob, job_id)
            if job is None or job.status in {
                JobStatus.CANCELLED.value,
                JobStatus.COMPLETED.value,
                JobStatus.FAILED.value,
            }:
                return
            await session.execute(
                update(CrawlTask)
                .where(CrawlTask.job_id == job_id, CrawlTask.status == TaskStatus.RUNNING.value)
                .values(status=TaskStatus.QUEUED.value)
            )
            if job.status == JobStatus.QUEUED.value:
                job.status = JobStatus.RUNNING.value
                job.started_at = job.started_at or utcnow()
                job.updated_at = utcnow()
                add_event(session, job.id, "job_started", f"Обход запущен: {job.root_url}")
            await session.commit()

    async def _claim_next(self, job_id: str) -> TaskSnapshot | object | None:
        async with self.session_factory() as session:
            job = await session.get(CrawlJob, job_id)
            if job is None or job.status in {
                JobStatus.CANCELLED.value,
                JobStatus.COMPLETED.value,
                JobStatus.FAILED.value,
            }:
                return None
            if job.status == JobStatus.PAUSED.value:
                return _PAUSED
            if job.status == JobStatus.QUEUED.value:
                job.status = JobStatus.RUNNING.value
                job.started_at = job.started_at or utcnow()
                job.updated_at = utcnow()
            processed = job.pages_fetched + job.pages_failed + job.pages_skipped
            if processed >= job.max_pages:
                await self._complete_job(session, job)
                await session.commit()
                return None
            task = await session.scalar(
                select(CrawlTask)
                .where(CrawlTask.job_id == job_id, CrawlTask.status == TaskStatus.QUEUED.value)
                .order_by(CrawlTask.depth.asc(), CrawlTask.discovered_at.asc(), CrawlTask.id.asc())
                .limit(1)
            )
            if task is None:
                await self._complete_job(session, job)
                await session.commit()
                return None
            task.status = TaskStatus.RUNNING.value
            await session.commit()
            return TaskSnapshot(
                job_id=job.id,
                workspace_id=job.workspace_id,
                task_id=task.id,
                url=task.url,
                depth=task.depth,
                max_depth=job.max_depth,
                max_pages=job.max_pages,
                max_pages_per_domain=job.max_pages_per_domain,
                follow_external=job.follow_external,
                request_delay_ms=job.request_delay_ms,
            )

    async def _complete_job(self, session: AsyncSession, job: CrawlJob) -> None:
        job.status = JobStatus.COMPLETED.value
        job.finished_at = utcnow()
        job.updated_at = utcnow()
        processed = job.pages_fetched + job.pages_failed + job.pages_skipped
        reason = "budget_exhausted" if processed >= job.max_pages else "queue_empty"
        # Only queued tasks are unprocessed at completion: the task that triggered
        # completion has already been updated in this session (autoflush is off, so
        # touching RUNNING rows here would wrongly mark the just-fetched page skipped).
        remaining = (
            await session.scalars(
                select(CrawlTask).where(
                    CrawlTask.job_id == job.id,
                    CrawlTask.status == TaskStatus.QUEUED.value,
                )
            )
        ).all()
        for task in remaining:
            task.status = TaskStatus.SKIPPED.value
            task.error = reason
            task.processed_at = utcnow()
        add_event(
            session,
            job.id,
            "job_completed",
            (
                "Обход завершён: "
                f"загружено страниц — {job.pages_fetched}, "
                f"ошибок — {job.pages_failed}, пропущено — {job.pages_skipped}."
            ),
            data={"reason": reason, "tasks_not_processed": len(remaining)},
        )

    async def _mark_failed(self, job_id: str) -> None:
        try:
            async with self.session_factory() as session:
                job = await session.get(CrawlJob, job_id)
                if job is None or job.status in {JobStatus.CANCELLED.value, JobStatus.COMPLETED.value}:
                    return
                job.status = JobStatus.FAILED.value
                job.error = "Внутренняя ошибка обхода"
                job.finished_at = utcnow()
                job.updated_at = utcnow()
                await session.execute(
                    update(CrawlTask)
                    .where(
                        CrawlTask.job_id == job_id,
                        CrawlTask.status.in_([TaskStatus.QUEUED.value, TaskStatus.RUNNING.value]),
                    )
                    .values(status=TaskStatus.SKIPPED.value, error="job_failed", processed_at=utcnow())
                )
                add_event(
                    session, job_id, "job_failed", "Обход остановлен из-за внутренней ошибки.", level="error"
                )
                await session.commit()
        except Exception:  # pragma: no cover
            logger.exception("Could not mark crawl job %s as failed", job_id)

    # -------------------------------------------------------------- network step
    async def _throttle(self, host: str, delay_s: float) -> None:
        lock = self._host_locks.setdefault(host, asyncio.Lock())
        async with lock:
            if delay_s > 0:
                last = self._last_request.get(host)
                loop = asyncio.get_running_loop()
                if last is not None:
                    wait = delay_s - (loop.time() - last)
                    if wait > 0:
                        await asyncio.sleep(wait)
            self._last_request[host] = asyncio.get_running_loop().time()

    async def _fetch_page(self, snapshot: TaskSnapshot, control: _JobControl) -> FetchOutcome:
        # 1. robots.txt
        try:
            decision = await self.robots.check(snapshot.url)
        except Exception as exc:  # fail closed
            logger.warning("robots check failed for %s: %s", snapshot.url, exc)
            return FetchOutcome(
                "skipped", "robots_error", "Не удалось проверить robots.txt — страница пропущена"
            )
        if not decision.allowed:
            reason = decision.reason or "robots_disallowed"
            if reason.startswith("robots_unreachable:"):
                code = reason.split(":", 1)[1]
                return FetchOutcome(
                    "skipped",
                    "robots_unreachable",
                    f"Не удалось получить robots.txt ({code}) — страница пропущена "
                    "(fail-closed), повторите обход позже",
                )
            if reason.startswith("robots_http_5") or reason == "robots_http_429":
                status_code = reason.rsplit("_", 1)[-1]
                return FetchOutcome(
                    "skipped",
                    "robots_unreachable",
                    f"robots.txt временно недоступен (HTTP {status_code}) — страница пропущена "
                    "(fail-closed), повторите обход позже",
                )
            if reason in {"robots_http_401", "robots_http_403"}:
                status_code = reason.rsplit("_", 1)[-1]
                return FetchOutcome(
                    "skipped",
                    "robots_disallowed",
                    f"Доступ к robots.txt закрыт (HTTP {status_code}) — страница пропущена (fail-closed)",
                )
            if reason == "robots_parsed":
                return FetchOutcome(
                    "skipped",
                    "robots_disallowed",
                    "Страница запрещена правилами robots.txt",
                )
            return FetchOutcome(
                "skipped",
                "robots_disallowed",
                f"Доступ к странице закрыт политикой robots.txt ({reason})",
            )
        if decision.crawl_delay_s is not None and decision.crawl_delay_s > 15:
            return FetchOutcome(
                "skipped",
                "robots_crawl_delay_too_long",
                "robots.txt требует слишком большую задержку (больше 15 с) — страница пропущена",
            )

        delay_s = max(snapshot.request_delay_ms / 1000.0, decision.crawl_delay_s or 0.0)
        try:
            host = hostname_of(snapshot.url)
        except InvalidURL as exc:
            return FetchOutcome("error", "invalid_url", exc.message)
        await self._throttle(host, delay_s)
        if control.cancelled:
            return FetchOutcome("skipped", "cancelled", "Обход отменён")

        # 2. fetch
        try:
            fetched = await self.fetcher.fetch(snapshot.url)
        except FetchError as exc:
            kind = "skipped" if exc.code == "robots_disallowed" else "error"
            return FetchOutcome(kind, exc.code, exc.message)
        if fetched.status_code < 200 or fetched.status_code >= 300:
            return FetchOutcome(
                "error",
                f"http_{fetched.status_code}",
                f"Сервер вернул HTTP {fetched.status_code}",
            )

        # 3. parse (untrusted HTML as data only)
        try:
            parsed = parse_html(
                fetched.text,
                fetched.url,
                max_links=self.settings.crawler_max_links_per_page,
            )
        except Exception:
            logger.exception("HTML parse failed for %s", fetched.url)
            return FetchOutcome("error", "parse_error", "Не удалось разобрать HTML страницы")
        return FetchOutcome("fetched", parsed=parsed, fetched=fetched)

    # ------------------------------------------------------------- persistence
    async def _apply_outcome(self, job_id: str, task_id: str, outcome: FetchOutcome) -> None:
        try:
            async with self.session_factory() as session:
                await self._apply_outcome_in_session(session, job_id, task_id, outcome)
                await session.commit()
        except Exception:
            logger.exception("Failed to persist crawl outcome for job=%s task=%s", job_id, task_id)
            async with self.session_factory() as session:
                job = await session.get(CrawlJob, job_id)
                task = await session.get(CrawlTask, task_id)
                if (
                    job is not None
                    and task is not None
                    and job.status
                    in {
                        JobStatus.RUNNING.value,
                        JobStatus.QUEUED.value,
                    }
                ):
                    task.status = TaskStatus.ERROR.value
                    task.error = "persist_error"
                    task.processed_at = utcnow()
                    job.pages_failed += 1
                    job.updated_at = utcnow()
                    add_event(
                        session,
                        job_id,
                        "persist_error",
                        "Не удалось сохранить результат обработки страницы.",
                        level="error",
                        data={"task_id": task_id},
                    )
                    await session.commit()

    async def _apply_outcome_in_session(
        self,
        session: AsyncSession,
        job_id: str,
        task_id: str,
        outcome: FetchOutcome,
    ) -> None:
        job = await session.get(CrawlJob, job_id)
        task = await session.get(CrawlTask, task_id)
        if job is None or task is None:
            return
        if job.status not in {JobStatus.RUNNING.value, JobStatus.QUEUED.value, JobStatus.PAUSED.value}:
            return
        now = utcnow()

        if outcome.kind in {"skipped", "error"}:
            task.status = TaskStatus.SKIPPED.value if outcome.kind == "skipped" else TaskStatus.ERROR.value
            task.error = (
                f"{outcome.reason}: {outcome.message}"[:500] if outcome.reason else outcome.message[:500]
            )
            task.processed_at = now
            if outcome.kind == "skipped":
                job.pages_skipped += 1
            else:
                job.pages_failed += 1
            event_type = "page_skipped" if outcome.kind == "skipped" else "page_error"
            level = "warning" if outcome.kind == "skipped" else "error"
            add_event(
                session,
                job_id,
                event_type,
                f"{outcome.message}: {task.url}",
                level=level,
                data={"task_id": task.id, "url": task.url, "reason": outcome.reason, "code": outcome.reason},
            )
            job.updated_at = now
            await self._maybe_complete(session, job)
            return

        if outcome.fetched is None or outcome.parsed is None:
            raise RuntimeError("fetched outcome is missing fetch/parse payload")
        fetched = outcome.fetched
        parsed = outcome.parsed
        workspace_id = job.workspace_id
        final_url = fetched.url
        site = safe_site(final_url)
        if not site:
            task.status = TaskStatus.ERROR.value
            task.error = "invalid_final_url"
            task.processed_at = now
            job.pages_failed += 1
            job.updated_at = now
            await self._maybe_complete(session, job)
            return

        added_nodes = 0
        content_hash = parsed.content_hash
        duplicate_of_node_id: str | None = None
        duplicate_of_key: str | None = None
        if parsed.word_count >= 30 and content_hash:
            # Content deduplication is scoped to the job's workspace: identical
            # text in another research must never influence this graph.
            duplicate_row = (
                await session.execute(
                    select(Page.node_id, Node.canonical_key)
                    .join(Node, Node.id == Page.node_id)
                    .where(
                        Page.workspace_id == workspace_id,
                        Page.content_hash == content_hash,
                        Node.canonical_key != final_url,
                    )
                    .limit(1)
                )
            ).first()
            if duplicate_row is not None:
                duplicate_of_node_id = duplicate_row[0]
                duplicate_of_key = duplicate_row[1]

        # Global PAGE node: identity only. Crawl fields are persisted below in
        # the workspace-scoped Page/WorkspaceNode rows and never mutate Node.
        page_node, node_created = await ensure_node(
            session,
            type=NodeType.PAGE,
            canonical_key=final_url,
            title=parsed.title or final_url,
            url=final_url,
            domain=site,
            description=parsed.description or None,
            confidence=1.0,
            verification_status=VerificationStatus.CONFIRMED,
            is_demo=False,
            meta={"crawled": True},
        )
        if node_created:
            added_nodes += 1

        source = await ensure_source(
            session,
            workspace_id=workspace_id,
            node_id=page_node.id,
            kind=SourceKind.CRAWL,
            url=final_url,
            title=parsed.title or final_url,
            status="retrieved",
            http_status=fetched.status_code,
            content_type=fetched.content_type,
            meta={"requested_url": task.url, "final_url": final_url},
        )

        headers_lower = {str(k).lower(): str(v) for k, v in fetched.headers.items()}
        page_meta: dict[str, Any] = {}
        if duplicate_of_node_id:
            page_meta["duplicate_of"] = duplicate_of_node_id
        if parsed.meta.get("site_name"):
            page_meta["site_name"] = parsed.meta["site_name"]
        if parsed.meta.get("author"):
            page_meta["author"] = parsed.meta["author"]

        page_values: dict[str, Any] = {
            "source_id": source.id,
            "requested_url": task.url,
            "final_url": final_url,
            "canonical_url": parsed.canonical_url,
            "http_status": fetched.status_code,
            "content_type": fetched.content_type,
            "title": parsed.title or None,
            "description": parsed.description or None,
            "language": parsed.language,
            "text_excerpt": parsed.excerpt,
            "content_hash": content_hash,
            "word_count": parsed.word_count,
            "outlinks_count": len(parsed.links),
            "fetched_at": now,
            "etag": headers_lower.get("etag"),
            "last_modified": headers_lower.get("last-modified"),
            "meta": page_meta,
        }
        await _upsert_workspace_page(
            session, workspace_id=workspace_id, node_id=page_node.id, values=page_values
        )

        role = WorkspaceNodeRole.SEED if task.depth == 0 else WorkspaceNodeRole.DISCOVERED
        ws_node, _ = await ensure_workspace_node(
            session,
            workspace_id,
            page_node.id,
            role=role,
            title=parsed.title or final_url,
            description=parsed.description or None,
            source_id=source.id,
            confidence=1.0,
            verification_status=VerificationStatus.CONFIRMED,
            meta={"crawled": True},
            update_context=True,
            replace_context=True,
            updated_at=now,
        )
        if task.depth == 0 and ws_node.role != WorkspaceNodeRole.SEED.value:
            ws_node.role = WorkspaceNodeRole.SEED.value

        task.status = TaskStatus.FETCHED.value
        task.error = None
        task.processed_at = now

        domain_node, domain_created = await link_page_to_domain(
            session,
            workspace_id,
            page_node,
            site,
            evidence_url=final_url,
        )
        if domain_created:
            added_nodes += 1
        del domain_node

        queued_added = 0
        duplicate_skipped_links = 0
        if not duplicate_of_node_id:
            queued_added, added_nodes, duplicate_skipped_links = await self._store_links(
                session,
                job,
                task,
                page_node,
                parsed,
                final_url,
                added_nodes,
            )

        job.pages_fetched += 1
        job.nodes_discovered += added_nodes
        job.updated_at = now

        message = f"Загружена страница «{parsed.title or final_url}»"
        if duplicate_of_node_id:
            message += " (дубликат содержимого — связи не расширялись)"
        add_event(
            session,
            job_id,
            "page_fetched",
            message,
            data={
                "task_id": task.id,
                "url": task.url,
                "final_url": final_url,
                "http_status": fetched.status_code,
                "title": parsed.title,
                "links_found": len(parsed.links),
                "links_queued": queued_added,
                "duplicate_of": duplicate_of_key,
                "word_count": parsed.word_count,
            },
        )
        await self._maybe_complete(session, job)

    async def _store_links(
        self,
        session: AsyncSession,
        job: CrawlJob,
        task: CrawlTask,
        page_node: Node,
        parsed: ParsedPage,
        final_url: str,
        added_nodes: int,
    ) -> tuple[int, int, int]:
        workspace_id = job.workspace_id
        queued_added = 0
        duplicate_skipped_links = 0

        existing_hashes: set[str] = set(
            (await session.scalars(select(CrawlTask.url_hash).where(CrawlTask.job_id == job.id))).all()
        )
        domain_counts: dict[str, int] = {
            domain: int(count)
            for domain, count in (
                await session.execute(
                    select(CrawlTask.domain, func.count())
                    .where(CrawlTask.job_id == job.id)
                    .group_by(CrawlTask.domain)
                )
            ).all()
        }
        queued_count = int(
            await session.scalar(
                select(func.count())
                .select_from(CrawlTask)
                .where(CrawlTask.job_id == job.id, CrawlTask.status == TaskStatus.QUEUED.value)
            )
            or 0
        )
        queued_limit = max(job.max_pages * 2, 10)
        can_expand = task.depth < job.max_depth

        for link in parsed.links:
            target_site = safe_site(link.url)
            if not target_site:
                continue
            if link.is_external and not job.follow_external:
                continue

            target_node, created = await ensure_node(
                session,
                type=NodeType.PAGE,
                canonical_key=link.url,
                title=link.anchor or link.url,
                url=link.url,
                domain=target_site,
                description=None,
                confidence=0.6,
                verification_status=VerificationStatus.UNVERIFIED,
                is_demo=False,
                meta={"crawled": False, "first_seen_from": final_url},
            )
            if created:
                added_nodes += 1
            # Placeholder anchor/title belongs to this workspace only; if the
            # target already has a crawled page or membership here, keep it.
            await ensure_workspace_node(
                session,
                workspace_id,
                target_node.id,
                title=link.anchor or link.url,
                confidence=0.6,
                verification_status=VerificationStatus.UNVERIFIED,
                meta={"crawled": False, "first_seen_from": final_url},
            )

            await ensure_edge(
                session,
                workspace_id=workspace_id,
                from_node_id=page_node.id,
                to_node_id=target_node.id,
                type=EdgeType.LINKS_TO,
                evidence_url=final_url,
                evidence_snippet=link.anchor or link.url,
                detection_method="html_anchor",
                confidence=1.0,
                verification_status=VerificationStatus.CONFIRMED,
                meta={"anchor": link.anchor, "is_external": link.is_external},
            )
            _, target_domain_created = await link_page_to_domain(
                session,
                workspace_id,
                target_node,
                target_site,
                evidence_url=link.url,
            )
            if target_domain_created:
                added_nodes += 1

            if not can_expand:
                continue
            link_hash = url_hash(link.url)
            if link_hash in existing_hashes:
                continue
            if queued_count >= queued_limit:
                continue
            if domain_counts.get(target_site, 0) >= job.max_pages_per_domain:
                continue
            existing_hashes.add(link_hash)
            domain_counts[target_site] = domain_counts.get(target_site, 0) + 1
            queued_count += 1
            queued_added += 1
            session.add(
                CrawlTask(
                    job_id=job.id,
                    url=link.url,
                    normalized_url=link.url,
                    url_hash=link_hash,
                    domain=target_site,
                    depth=task.depth + 1,
                    parent_url=final_url,
                    status=TaskStatus.QUEUED.value,
                )
            )
        if queued_added:
            await session.flush()
        return queued_added, added_nodes, duplicate_skipped_links

    async def _maybe_complete(self, session: AsyncSession, job: CrawlJob) -> None:
        processed = job.pages_fetched + job.pages_failed + job.pages_skipped
        if processed >= job.max_pages:
            await self._complete_job(session, job)
            return
        queued_left = await session.scalar(
            select(func.count())
            .select_from(CrawlTask)
            .where(CrawlTask.job_id == job.id, CrawlTask.status.in_([TaskStatus.QUEUED.value]))
        )
        if not queued_left:
            await self._complete_job(session, job)


async def _upsert_workspace_page(
    session: AsyncSession,
    *,
    workspace_id: str,
    node_id: str,
    values: dict[str, Any],
) -> Page:
    """Create or update one workspace's page row; never touches other scopes."""
    page = await session.scalar(
        select(Page).where(Page.workspace_id == workspace_id, Page.node_id == node_id)
    )
    if page is not None:
        for key, value in values.items():
            setattr(page, key, value)
        return page
    page = Page(workspace_id=workspace_id, node_id=node_id, **values)
    try:
        async with session.begin_nested():
            session.add(page)
            await session.flush()
    except IntegrityError:
        # Concurrent persistence for the same (workspace, node): update the
        # winner's row inside this transaction instead of failing the task.
        existing = await session.scalar(
            select(Page).where(Page.workspace_id == workspace_id, Page.node_id == node_id)
        )
        if existing is None:
            raise
        for key, value in values.items():
            setattr(existing, key, value)
        return existing
    return page


async def create_crawl_job(
    session: AsyncSession,
    settings: Settings,
    workspace: Workspace,
    *,
    url: str,
    max_depth: int,
    max_pages: int,
    max_pages_per_domain: int,
    follow_external: bool,
    request_delay_ms: int,
) -> tuple[CrawlJob, CrawlTask]:
    normalized = normalize_url(url)
    site = safe_site(normalized)
    if not site:
        raise InvalidURL("invalid_url", "Не удалось определить домен URL")
    now = utcnow()
    job = CrawlJob(
        workspace_id=workspace.id,
        root_url=normalized,
        status=JobStatus.QUEUED.value,
        max_depth=max_depth,
        max_pages=max_pages,
        max_pages_per_domain=min(max_pages_per_domain, max_pages),
        follow_external=follow_external,
        request_delay_ms=request_delay_ms,
        config={
            "user_agent": settings.crawler_user_agent,
            "max_redirects": settings.crawler_max_redirects,
            "max_response_bytes": settings.crawler_max_response_bytes,
            "robots_respected": True,
        },
        created_at=now,
        updated_at=now,
    )
    session.add(job)
    await session.flush()
    task = CrawlTask(
        job_id=job.id,
        url=normalized,
        normalized_url=normalized,
        url_hash=url_hash(normalized),
        domain=site,
        depth=0,
        parent_url=None,
        status=TaskStatus.QUEUED.value,
    )
    session.add(task)
    add_event(
        session, job.id, "job_created", f"Задача обхода создана: {normalized}", data={"url": normalized}
    )
    await session.flush()
    return job, task


def snapshot_to_dict(snapshot: TaskSnapshot) -> dict[str, Any]:
    return asdict(snapshot)
