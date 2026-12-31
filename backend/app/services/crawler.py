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
import inspect
import logging
import time
from contextlib import suppress
from dataclasses import asdict, dataclass
from typing import Any, Literal

from sqlalchemy import delete, func, or_, select, update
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
from ..logging_setup import log_event, redact_text
from ..models import (
    CrawlEvent,
    CrawlJob,
    CrawlReservation,
    CrawlTask,
    Node,
    Page,
    PageSnapshot,
    PageSnapshotLink,
    Workspace,
    WorkspaceNode,
    utcnow,
)
from .authz import authorize_job_execution, lock_workspace_for_authorization
from .graph import (
    ensure_edge,
    ensure_node,
    ensure_source,
    ensure_workspace_node,
    link_page_to_domain,
    safe_site,
)
from .job_state import (
    TERMINAL_JOB_STATUSES,
    apply_job_status,
)
from .leases import (
    claim_job_lease,
    guard_owned_lease,
    make_worker_id,
    release_owned_jobs,
    renew_worker_leases,
)
from .metrics import metrics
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
    if_none_match: str | None = None
    if_modified_since: str | None = None


@dataclass
class FetchOutcome:
    kind: Literal["fetched", "not_modified", "skipped", "error"]
    reason: str = ""
    message: str = ""
    parsed: ParsedPage | None = None
    fetched: FetchResult | None = None
    duration_ms: float = 0.0


@dataclass
class _JobControl:
    job_id: str
    resume_event: asyncio.Event
    cancelled: bool = False
    task: asyncio.Task[None] | None = None
    lease_lost: bool = False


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
        "pages_not_modified": job.pages_not_modified,
        "pages_changed": job.pages_changed,
        "pages_removed": job.pages_removed,
        "nodes_discovered": job.nodes_discovered,
        "error": job.error,
        "config": job.config or {},
        "rerun_of": (job.config or {}).get("rerun_of"),
        "enqueued_at": _iso(job.enqueued_at),
        "queue_error": job.queue_error,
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
    message: str = "Lease воркера истёк: обход возвращён в очередь для повторного выполнения.",
) -> int:
    """Legacy compatibility wrapper: recover only running jobs with expired leases.

    Live workers keep their ownership; queued jobs are handled by queue
    reconciliation instead of being paused on every startup.
    """
    from .leases import recover_expired_jobs

    del statuses  # only expired running leases are recoverable
    return len(await recover_expired_jobs(session_factory, message=message))


class CrawlManager:
    def __init__(
        self,
        settings: Settings,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        fetcher: SafeFetcher | None = None,
        redis_bridge: Any | None = None,
        worker_id: str | None = None,
    ) -> None:
        self.settings = settings
        self.session_factory = session_factory
        self.fetcher = fetcher or SafeFetcher(settings)
        self.robots = RobotsCache(self.fetcher, settings)
        self.redis_bridge = redis_bridge
        self.worker_id = (worker_id or make_worker_id("crawler"))[:64]
        self.lease_ttl_s = max(0.2, float(settings.worker_lease_ttl_s))
        self._controls: dict[str, _JobControl] = {}
        self._semaphore = asyncio.Semaphore(max(1, settings.crawler_global_concurrency))
        self._host_locks: dict[str, asyncio.Lock] = {}
        self._last_request: dict[str, float] = {}
        self._lease_task: asyncio.Task[None] | None = None
        self._lease_stop: asyncio.Event | None = None

    # ------------------------------------------------------------------ control
    def _uses_redis_queue(self) -> bool:
        return bool(
            self.redis_bridge is not None
            and getattr(self.redis_bridge, "connected", False)
            and self.settings.crawler_mode == "redis"
        )

    async def _reconnect_redis_if_needed(self) -> None:
        if (
            self.redis_bridge is None
            or self.settings.crawler_mode != "redis"
            or getattr(self.redis_bridge, "connected", False)
        ):
            return
        connect = getattr(self.redis_bridge, "connect", None)
        if connect is None:
            return
        try:
            await connect()
        except Exception:
            return

    async def _record_dispatch_state(self, job_id: str, *, enqueued: bool, error: str | None = None) -> None:
        if self.session_factory is None:
            return
        try:
            async with self.session_factory() as session:
                now = utcnow()
                values: dict[str, Any] = {"updated_at": now}
                if enqueued:
                    values["enqueued_at"] = now
                    values["queue_error"] = None
                else:
                    values["queue_error"] = (redact_text(error or "redis_enqueue_failed"))[:500]
                await session.execute(update(CrawlJob).where(CrawlJob.id == job_id).values(**values))
                await session.commit()
        except Exception:
            logger.warning("Could not record queue dispatch state for job %s", job_id)

    async def dispatch(self, job_id: str) -> str:
        """Queue a new job: Redis for the standalone worker, else inline background task."""
        await self._reconnect_redis_if_needed()
        if self._uses_redis_queue():
            error: str | None = None
            try:
                if await self.redis_bridge.enqueue_job(job_id):
                    await self._record_dispatch_state(job_id, enqueued=True)
                    return "redis"
                error = getattr(self.redis_bridge, "last_error", None) or "redis_enqueue_failed"
            except Exception as exc:
                error = redact_text(exc)
                logger.warning(
                    "Redis enqueue failed for job %s: %s; falling back to inline worker",
                    job_id,
                    error,
                )
            await self._record_dispatch_state(job_id, enqueued=False, error=error)
        self.start(job_id)
        return "inline"

    async def resume_dispatch(self, job_id: str) -> str:
        """Resume a paused job in this process or hand it to the Redis worker."""
        control = self._controls.get(job_id)
        if control is not None and not control.cancelled:
            control.resume_event.set()
            return "inline"
        await self._reconnect_redis_if_needed()
        if self._uses_redis_queue():
            error: str | None = None
            try:
                if await self.redis_bridge.enqueue_job(job_id):
                    await self._record_dispatch_state(job_id, enqueued=True)
                    return "redis"
                error = getattr(self.redis_bridge, "last_error", None) or "redis_enqueue_failed"
            except Exception as exc:
                error = redact_text(exc)
                logger.warning(
                    "Redis resume enqueue failed for job %s: %s; falling back to inline worker",
                    job_id,
                    error,
                )
            await self._record_dispatch_state(job_id, enqueued=False, error=error)
        self.start(job_id)
        return "inline"

    def trigger(self, job_id: str) -> None:
        """Called by the queue worker: wake a paused control or start a fresh run."""
        control = self._controls.get(job_id)
        if control is not None:
            if not control.cancelled:
                control.resume_event.set()
                return
            # A cancelled/stale control may still be unwinding its in-flight
            # fetch; replace the mapping so the redelivered job starts fresh.
            self._controls.pop(job_id, None)
        self.start(job_id)

    def _ensure_lease_task(self) -> None:
        if self._lease_task is not None and not self._lease_task.done():
            return
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return
        self._lease_stop = asyncio.Event()
        self._lease_task = asyncio.create_task(self._lease_renewal_loop(), name=f"lease-{self.worker_id}")

    def _lease_renew_interval(self) -> float:
        return max(
            0.1,
            min(float(self.settings.worker_heartbeat_interval_s), self.lease_ttl_s / 3.0),
        )

    async def _lease_renewal_loop(self) -> None:
        stop = self._lease_stop
        if stop is None:
            return
        while not stop.is_set():
            try:
                await asyncio.wait_for(stop.wait(), timeout=self._lease_renew_interval())
                break
            except TimeoutError:
                pass
            if stop.is_set():
                break
            try:
                await self.renew_leases()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.warning("Lease renewal failed for worker %s", self.worker_id)

    async def renew_leases(self) -> tuple[list[str], list[str]]:
        """Renew leases for owned running and paused jobs; mark lost controls."""
        if self.session_factory is None:
            return [], []
        active = {
            job_id
            for job_id, control in self._controls.items()
            if not control.cancelled and control.task is not None and not control.task.done()
        }
        renewed, lost = await renew_worker_leases(
            self.session_factory,
            self.worker_id,
            ttl_s=self.lease_ttl_s,
            active_job_ids=active,
        )
        for job_id in lost:
            control = self._controls.get(job_id)
            if control is not None and not control.cancelled:
                control.lease_lost = True
                control.cancelled = True
                control.resume_event.set()
                log_event(
                    logger,
                    "worker_lease_lost",
                    level=logging.WARNING,
                    service="crawler",
                    crawl_job_id=job_id,
                    result="lost",
                    error_code="lease_not_owned",
                )
        return renewed, lost

    def start(self, job_id: str) -> None:
        if job_id in self._controls:
            return
        self._ensure_lease_task()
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

    def running_job_ids(self) -> set[str]:
        """Controls actively allowed to run (excludes paused and cancelled)."""
        return {
            job_id
            for job_id, control in self._controls.items()
            if not control.cancelled
            and control.resume_event.is_set()
            and control.task is not None
            and not control.task.done()
        }

    async def sync_paused_controls(self) -> None:
        """Wake locally paused controls whose DB job was resumed/cancelled."""
        if self.session_factory is None:
            return
        paused_ids = [
            job_id
            for job_id, control in self._controls.items()
            if not control.cancelled
            and not control.resume_event.is_set()
            and control.task is not None
            and not control.task.done()
        ]
        if not paused_ids:
            return
        moment = utcnow().replace(microsecond=0)
        async with self.session_factory() as session:
            rows = (
                await session.execute(
                    select(
                        CrawlJob.id,
                        CrawlJob.status,
                        CrawlJob.worker_id,
                        CrawlJob.lease_until,
                    ).where(CrawlJob.id.in_(paused_ids))
                )
            ).all()
        for row in rows:
            control = self._controls.get(row.id)
            if control is None or control.cancelled or control.resume_event.is_set():
                continue
            if row.status in TERMINAL_JOB_STATUSES:
                control.cancelled = True
                control.resume_event.set()
                continue
            if row.status not in {JobStatus.QUEUED.value, JobStatus.RUNNING.value}:
                continue
            claimable = (
                row.worker_id is None
                or row.worker_id == self.worker_id
                or row.lease_until is None
                or row.lease_until < moment
            )
            if claimable:
                control.resume_event.set()

    async def shutdown(self, *, release_jobs: bool = False) -> None:
        if self._lease_stop is not None:
            self._lease_stop.set()
        if self._lease_task is not None:
            self._lease_task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await self._lease_task
            self._lease_task = None
        controls = list(self._controls.values())
        tasks: list[asyncio.Task[None]] = []
        for control in controls:
            control.cancelled = True
            control.resume_event.set()
            if control.task is not None:
                tasks.append(control.task)
        if tasks:
            _done, pending = await asyncio.wait(tasks, timeout=3.0)
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
        self._controls.clear()
        if release_jobs and self.session_factory is not None:
            try:
                await release_owned_jobs(self.session_factory, self.worker_id)
            except Exception:
                logger.warning("Could not release jobs owned by worker %s", self.worker_id)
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
            prepared = await self._prepare_worker(job_id)
            if prepared == "paused":
                control.resume_event.clear()
            elif prepared != "claimed":
                return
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
                applied = await self._apply_outcome(job_id, snapshot.task_id, outcome)  # type: ignore[union-attr]
                if not applied:
                    # Ownership may have been cleared by resume (or reassigned).
                    # Loop back: _claim_next either re-claims a still-available
                    # job (resetting the uncommitted RUNNING task) or exits if
                    # another worker owns it / it is paused or terminal.
                    continue
        except asyncio.CancelledError:
            raise
        except Exception:  # pragma: no cover - defensive path
            logger.exception("Crawl job %s crashed", job_id)
            await self._mark_failed(job_id)
        finally:
            current = self._controls.get(job_id)
            if current is control:
                self._controls.pop(job_id, None)

    async def _prepare_worker(self, job_id: str) -> str:
        """Claim job ownership with a lease. Returns claimed/paused/terminal/busy."""
        async with self.session_factory() as session:
            workspace_id = await session.scalar(select(CrawlJob.workspace_id).where(CrawlJob.id == job_id))
            if workspace_id is None:
                await session.rollback()
                return "terminal"
            # Shared workspace -> job/child lock order: a concurrent membership
            # revocation is serialized with the authorization check and claim.
            await lock_workspace_for_authorization(session, workspace_id, fresh_transaction=True)
            snapshot = await session.get(CrawlJob, job_id)
            if snapshot is None or snapshot.status in TERMINAL_JOB_STATUSES:
                return "terminal"
            if snapshot.status == JobStatus.PAUSED.value:
                return "paused"
            was_queued = snapshot.status == JobStatus.QUEUED.value
            previous_owner = snapshot.worker_id
            claimed = await claim_job_lease(session, job_id, self.worker_id, ttl_s=self.lease_ttl_s)
            if claimed is None:
                await session.rollback()
                latest = await session.get(CrawlJob, job_id)
                if latest is None or latest.status in TERMINAL_JOB_STATUSES:
                    return "terminal"
                if latest.status == JobStatus.PAUSED.value:
                    return "paused"
                return "busy"
            allowed, reason = await authorize_job_execution(session, claimed)
            if not allowed:
                await self._deny_unauthorized_job(session, claimed, reason)
                return "unauthorized"
            # A new owner (or restart after crash) requeues a task that was RUNNING
            # when the previous lease was lost; committed outcomes are untouched.
            await session.execute(
                update(CrawlTask)
                .where(CrawlTask.job_id == job_id, CrawlTask.status == TaskStatus.RUNNING.value)
                .values(status=TaskStatus.QUEUED.value, error=None, processed_at=None)
            )
            if was_queued:
                add_event(session, job_id, "job_started", f"Обход запущен: {claimed.root_url}")
            elif previous_owner and previous_owner != self.worker_id:
                add_event(
                    session,
                    job_id,
                    "job_lease_recovered",
                    "Обход перехвачен новым воркером после истечения lease предыдущего.",
                    level="warning",
                )
            await session.commit()
            return "claimed"

    async def _deny_unauthorized_job(self, session: AsyncSession, job: CrawlJob, reason: str) -> None:
        """Stop a job whose initiating user lost write access to the workspace."""
        now = utcnow()
        apply_job_status(
            job,
            JobStatus.FAILED.value,
            now=now,
            error="Доступ к исследованию отозван: выполнение обхода остановлено.",
        )
        job.finished_at = now
        await session.execute(
            update(CrawlTask)
            .where(
                CrawlTask.job_id == job.id,
                CrawlTask.status.in_([TaskStatus.QUEUED.value, TaskStatus.RUNNING.value]),
            )
            .values(
                status=TaskStatus.SKIPPED.value,
                error="authorization_revoked",
                processed_at=now,
            )
        )
        await session.execute(delete(CrawlReservation).where(CrawlReservation.job_id == job.id))
        add_event(
            session,
            job.id,
            "job_authorization_revoked",
            "Обход остановлен: у инициатора больше нет прав на изменение исследования.",
            level="warning",
            data={"reason": reason},
        )
        metrics.inc("crawls_finished_total")
        await session.commit()
        log_event(
            logger,
            "crawl_job_authorization_revoked",
            level=logging.WARNING,
            service="crawler",
            crawl_job_id=job.id,
            workspace_id=job.workspace_id,
            result="denied",
            reason=reason,
        )

    async def _claim_next(self, job_id: str) -> TaskSnapshot | object | None:
        async with self.session_factory() as session:
            workspace_id = await session.scalar(select(CrawlJob.workspace_id).where(CrawlJob.id == job_id))
            if workspace_id is None:
                await session.rollback()
                return None
            # Acquire the workspace authorization lock before the job lease
            # update so revocation and task claiming cannot interleave.
            await lock_workspace_for_authorization(session, workspace_id, fresh_transaction=True)
            # The conditional UPDATE renews our lease or (for resume/recovery)
            # claims an unowned/expired job, while failing atomically if another
            # worker owns a live lease.
            job = await claim_job_lease(session, job_id, self.worker_id, ttl_s=self.lease_ttl_s)
            if job is None:
                await session.rollback()
                latest = await session.get(CrawlJob, job_id)
                if latest is not None and latest.status == JobStatus.PAUSED.value:
                    return _PAUSED
                return None
            allowed, reason = await authorize_job_execution(session, job)
            if not allowed:
                await self._deny_unauthorized_job(session, job, reason)
                return None
            # We now own the job again/continuously: any task left RUNNING from
            # a rejected stale outcome or pre-lease crash must be retried.
            await session.execute(
                update(CrawlTask)
                .where(
                    CrawlTask.job_id == job_id,
                    CrawlTask.status == TaskStatus.RUNNING.value,
                )
                .values(status=TaskStatus.QUEUED.value, error=None, processed_at=None)
            )
            processed = job.pages_fetched + job.pages_failed + job.pages_skipped
            if processed >= job.max_pages:
                await self._complete_job(session, job)
                await session.commit()
                return None
            task: CrawlTask | None = None
            for _ in range(3):
                candidate = await session.scalar(
                    select(CrawlTask)
                    .where(CrawlTask.job_id == job_id, CrawlTask.status == TaskStatus.QUEUED.value)
                    .order_by(CrawlTask.depth.asc(), CrawlTask.discovered_at.asc(), CrawlTask.id.asc())
                    .limit(1)
                )
                if candidate is None:
                    task = None
                    break
                result = await session.execute(
                    update(CrawlTask)
                    .where(
                        CrawlTask.id == candidate.id,
                        CrawlTask.status == TaskStatus.QUEUED.value,
                    )
                    .values(status=TaskStatus.RUNNING.value)
                    .execution_options(synchronize_session=False)
                )
                if int(result.rowcount or 0) == 1:
                    task = await session.get(CrawlTask, candidate.id)
                    break
            if task is None:
                await self._complete_job(session, job)
                await session.commit()
                return None
            # Conditional validators come only from the same workspace/page.
            page_hint = await session.scalar(
                select(Page)
                .join(Node, Node.id == Page.node_id)
                .where(
                    Page.workspace_id == job.workspace_id,
                    or_(
                        Node.canonical_key == task.normalized_url,
                        Page.requested_url == task.url,
                        Page.final_url == task.normalized_url,
                    ),
                )
                .order_by(Page.fetched_at.desc())
                .limit(1)
            )
            etag = page_hint.etag if page_hint is not None else None
            last_modified = page_hint.last_modified if page_hint is not None else None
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
                if_none_match=etag,
                if_modified_since=last_modified,
            )

    async def _complete_job(self, session: AsyncSession, job: CrawlJob) -> None:
        if job.status == JobStatus.COMPLETED.value:
            await session.execute(delete(CrawlReservation).where(CrawlReservation.job_id == job.id))
            return
        finished = utcnow()
        apply_job_status(job, JobStatus.COMPLETED.value, now=finished)
        metrics.inc("crawls_finished_total")
        if job.started_at is not None:
            metrics.inc(
                "crawl_duration_ms_total",
                max(0.0, (finished - job.started_at).total_seconds() * 1000.0),
            )
        log_event(
            logger,
            "crawl_job_completed",
            service="crawler",
            crawl_job_id=job.id,
            workspace_id=job.workspace_id,
            result="completed",
            pages_fetched=job.pages_fetched,
            pages_failed=job.pages_failed,
            pages_skipped=job.pages_skipped,
            pages_changed=job.pages_changed,
            pages_not_modified=job.pages_not_modified,
        )
        await session.execute(delete(CrawlReservation).where(CrawlReservation.job_id == job.id))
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
                job = await guard_owned_lease(
                    session,
                    job_id,
                    self.worker_id,
                    ttl_s=self.lease_ttl_s,
                    allow_paused=True,
                )
                if job is None:
                    await session.rollback()
                    return
                now = utcnow()
                apply_job_status(
                    job,
                    JobStatus.FAILED.value,
                    now=now,
                    error="Внутренняя ошибка обхода",
                )
                await session.execute(
                    update(CrawlTask)
                    .where(
                        CrawlTask.job_id == job_id,
                        CrawlTask.status.in_([TaskStatus.QUEUED.value, TaskStatus.RUNNING.value]),
                    )
                    .values(status=TaskStatus.SKIPPED.value, error="job_failed", processed_at=now)
                )
                await session.execute(delete(CrawlReservation).where(CrawlReservation.job_id == job.id))
                add_event(
                    session, job_id, "job_failed", "Обход остановлен из-за внутренней ошибки.", level="error"
                )
                metrics.inc("crawls_finished_total")
                if job.started_at is not None:
                    metrics.inc(
                        "crawl_duration_ms_total",
                        max(0.0, (job.finished_at - job.started_at).total_seconds() * 1000.0),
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
        started = time.monotonic()
        outcome = await self._fetch_page_impl(snapshot, control)
        outcome.duration_ms = round((time.monotonic() - started) * 1000.0, 2)
        return outcome

    async def _fetch_page_impl(self, snapshot: TaskSnapshot, control: _JobControl) -> FetchOutcome:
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

        # 2. fetch (conditional GET is used only if the fetcher supports it)
        fetch_kwargs: dict[str, Any] = {}
        if snapshot.if_none_match or snapshot.if_modified_since:
            try:
                params = inspect.signature(self.fetcher.fetch).parameters
                accepts = (
                    "if_none_match" in params
                    or "if_modified_since" in params
                    or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
                )
            except (TypeError, ValueError):
                accepts = False
            if accepts:
                if snapshot.if_none_match:
                    fetch_kwargs["if_none_match"] = snapshot.if_none_match
                if snapshot.if_modified_since:
                    fetch_kwargs["if_modified_since"] = snapshot.if_modified_since
        if fetch_kwargs:
            metrics.inc("conditional_requests_total")
        try:
            fetched = await self.fetcher.fetch(snapshot.url, **fetch_kwargs)
        except FetchError as exc:
            kind = "skipped" if exc.code == "robots_disallowed" else "error"
            return FetchOutcome(kind, exc.code, exc.message)
        if fetched.status_code == 304:
            return FetchOutcome("not_modified", fetched=fetched)
        if fetched.status_code < 200 or fetched.status_code >= 300:
            return FetchOutcome(
                "error",
                f"http_{fetched.status_code}",
                f"Сервер вернул HTTP {fetched.status_code}",
                fetched=fetched,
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
    @staticmethod
    def _failure_availability(outcome: FetchOutcome) -> tuple[str, str, bool]:
        code = outcome.reason or ""
        status = outcome.fetched.status_code if outcome.fetched is not None else None
        if status == 404 or code == "http_404":
            return "not_found", "removed", True
        if status == 410 or code == "http_410":
            return "gone", "removed", True
        if code == "cancelled":
            return "not_checked", "stale", False
        if (
            code in {"robots_disallowed", "robots_error", "robots_crawl_delay_too_long"}
            or (status in {401, 403, 451})
            or code
            in {
                "robots_disallowed",
                "http_401",
                "http_403",
                "http_451",
                "blocked_host",
                "blocked_address",
                "blocked_redirect",
                "unsupported_content_type",
                "bad_redirect",
                "too_many_redirects",
            }
        ):
            return "blocked", "stale", False
        return "temporary_error", "stale", False

    @staticmethod
    def _http_status_from_outcome(outcome: FetchOutcome) -> int | None:
        if outcome.fetched is not None:
            return outcome.fetched.status_code
        if outcome.reason.startswith("http_"):
            tail = outcome.reason.split("_", 1)[1]
            if tail.isdigit():
                return int(tail)
        return None

    def _record_outcome_metrics(self, outcome: FetchOutcome) -> None:
        metrics.inc("page_tasks_total")
        status = self._http_status_from_outcome(outcome)
        if status is not None:
            if 400 <= status < 500:
                metrics.inc("http_4xx_total")
            elif status >= 500:
                metrics.inc("http_5xx_total")
        if outcome.kind == "fetched":
            metrics.inc("pages_fetched_total")
        elif outcome.kind == "not_modified":
            metrics.inc("pages_fetched_total")
            metrics.inc("not_modified_total")
        elif outcome.kind == "skipped":
            metrics.inc("pages_skipped_total")
        else:
            metrics.inc("pages_failed_total")
        if outcome.reason == "timeout":
            metrics.inc("timeouts_total")
        if outcome.reason.startswith("robots_"):
            metrics.inc("robots_failures_total")
        if outcome.duration_ms:
            metrics.inc("page_fetch_duration_ms_total", outcome.duration_ms)

    def _emit_page_log(
        self,
        job: CrawlJob,
        task: CrawlTask,
        outcome: FetchOutcome,
        *,
        result: str,
        error_code: str | None = None,
    ) -> None:
        log_event(
            logger,
            "page_processed",
            service="crawler",
            crawl_job_id=job.id,
            workspace_id=job.workspace_id,
            task_id=task.id,
            duration_ms=round(outcome.duration_ms, 2) if outcome.duration_ms else None,
            result=result,
            error_code=error_code,
            http_status=self._http_status_from_outcome(outcome),
        )

    async def _resolve_existing_page(
        self,
        session: AsyncSession,
        workspace_id: str,
        requested_url: str,
        final_url: str | None = None,
    ) -> tuple[Node | None, Page | None]:
        candidates: list[str] = []
        for raw in (final_url, requested_url):
            if not raw:
                continue
            try:
                normalized = normalize_url(raw)
            except InvalidURL:
                continue
            if normalized not in candidates:
                candidates.append(normalized)
        for url in candidates:
            node = await session.scalar(select(Node).where(Node.canonical_key == url).limit(1))
            if node is None:
                continue
            page = await session.scalar(
                select(Page).where(Page.workspace_id == workspace_id, Page.node_id == node.id)
            )
            if page is not None:
                return node, page
        page = await session.scalar(
            select(Page)
            .where(
                Page.workspace_id == workspace_id,
                or_(
                    Page.requested_url == requested_url,
                    Page.final_url == requested_url,
                ),
            )
            .order_by(Page.fetched_at.desc())
            .limit(1)
        )
        if page is not None:
            node = await session.get(Node, page.node_id)
            return node, page
        for url in candidates:
            node = await session.scalar(select(Node).where(Node.canonical_key == url).limit(1))
            if node is not None:
                return node, None
        return None, None

    async def _create_snapshot(
        self,
        session: AsyncSession,
        *,
        workspace_id: str,
        crawl_job_id: str,
        crawl_task_id: str,
        node_id: str,
        values: dict[str, Any],
    ) -> PageSnapshot:
        existing = await session.scalar(
            select(PageSnapshot).where(
                PageSnapshot.crawl_job_id == crawl_job_id,
                PageSnapshot.crawl_task_id == crawl_task_id,
            )
        )
        if existing is not None:
            return existing
        snapshot = PageSnapshot(
            workspace_id=workspace_id,
            crawl_job_id=crawl_job_id,
            crawl_task_id=crawl_task_id,
            node_id=node_id,
            **values,
        )
        try:
            async with session.begin_nested():
                session.add(snapshot)
                await session.flush()
        except IntegrityError:
            existing = await session.scalar(
                select(PageSnapshot).where(
                    PageSnapshot.crawl_job_id == crawl_job_id,
                    PageSnapshot.crawl_task_id == crawl_task_id,
                )
            )
            if existing is None:
                raise
            return existing
        metrics.inc("snapshots_created_total")
        return snapshot

    async def _add_snapshot_links(
        self,
        session: AsyncSession,
        snapshot_id: str,
        links: list[dict[str, Any]],
    ) -> None:
        if not links:
            return
        existing_urls = set(
            (
                await session.scalars(
                    select(PageSnapshotLink.normalized_url).where(PageSnapshotLink.snapshot_id == snapshot_id)
                )
            ).all()
        )
        for item in links:
            url = str(item.get("normalized_url") or "")[:2048]
            if not url or url in existing_urls:
                continue
            target_node_id = item.get("target_node_id")
            if not target_node_id:
                target_node_id = await session.scalar(
                    select(Node.id).where(Node.canonical_key == url).limit(1)
                )
            session.add(
                PageSnapshotLink(
                    snapshot_id=snapshot_id,
                    normalized_url=url,
                    target_node_id=target_node_id,
                    anchor=(str(item.get("anchor") or ""))[:1000] or None,
                    is_external=bool(item.get("is_external")),
                    meta=item.get("meta") or {},
                )
            )
            existing_urls.add(url)
        await session.flush()

    async def _copy_previous_snapshot_links(
        self,
        session: AsyncSession,
        previous: PageSnapshot | None,
        snapshot_id: str,
    ) -> None:
        if previous is None:
            return
        rows = (
            await session.scalars(select(PageSnapshotLink).where(PageSnapshotLink.snapshot_id == previous.id))
        ).all()
        copied = [
            {
                "normalized_url": row.normalized_url,
                "target_node_id": row.target_node_id,
                "anchor": row.anchor,
                "is_external": row.is_external,
                "meta": {
                    **(row.meta or {}),
                    "inherited_from_snapshot_id": previous.id,
                    "not_modified_check": True,
                },
            }
            for row in rows
        ]
        await self._add_snapshot_links(session, snapshot_id, copied)

    async def _record_failure_state(
        self,
        session: AsyncSession,
        *,
        job: CrawlJob,
        task: CrawlTask,
        outcome: FetchOutcome,
        now: Any,
    ) -> tuple[str, str]:
        availability, freshness, removed = self._failure_availability(outcome)
        fetched = outcome.fetched
        final_url = fetched.url if fetched is not None else None
        node, page = await self._resolve_existing_page(session, job.workspace_id, task.url, final_url)
        if page is not None:
            page.availability_status = availability
            page.freshness_status = freshness
            page.availability_checked_at = now
            page.last_error_code = outcome.reason or None
            if removed:
                job.pages_removed += 1
            ws_node = await session.scalar(
                select(WorkspaceNode).where(
                    WorkspaceNode.workspace_id == job.workspace_id,
                    WorkspaceNode.node_id == page.node_id,
                )
            )
            if ws_node is not None:
                ws_node.updated_at = now
                meta = dict(ws_node.meta or {})
                meta["availability_status"] = availability
                meta["freshness_status"] = freshness
                ws_node.meta = meta
        if node is not None:
            values: dict[str, Any] = {
                "source_id": None,
                "outcome": "error" if outcome.kind == "error" else "skipped",
                "availability_status": availability,
                "freshness_status": freshness,
                "error_code": outcome.reason or None,
                "requested_url": task.url[:2048],
                "final_url": (final_url or task.url)[:2048],
                "canonical_url": None,
                "fetched_at": now,
                "http_status": self._http_status_from_outcome(outcome),
                "content_type": fetched.content_type if fetched is not None else None,
                "title": None,
                "description": None,
                "language": None,
                "text_excerpt": None,
                "content_hash": None,
                "word_count": 0,
                "etag": None,
                "last_modified": None,
                "meta": {
                    "message": (outcome.message or "")[:300],
                    "task_outcome": outcome.kind,
                },
                "created_at": now,
            }
            await self._create_snapshot(
                session,
                workspace_id=job.workspace_id,
                crawl_job_id=job.id,
                crawl_task_id=task.id,
                node_id=node.id,
                values=values,
            )
        return availability, freshness

    async def _apply_outcome(self, job_id: str, task_id: str, outcome: FetchOutcome) -> bool:
        """Persist a fetched outcome under the workspace authorization lock.

        The workspace row lock is acquired before the lease guard and held until
        commit, so a concurrent membership revocation either commits completely
        before this transaction (the outcome is denied) or waits until after it
        (the outcome was authorized before the revocation).
        """
        try:
            async with self.session_factory() as session:
                workspace_id = await session.scalar(
                    select(CrawlJob.workspace_id).where(CrawlJob.id == job_id)
                )
                if workspace_id is None:
                    await session.rollback()
                    return False
                await lock_workspace_for_authorization(session, workspace_id, fresh_transaction=True)
                job = await guard_owned_lease(
                    session,
                    job_id,
                    self.worker_id,
                    ttl_s=self.lease_ttl_s,
                    allow_paused=True,
                )
                if job is None:
                    await session.rollback()
                    return False
                allowed, reason = await authorize_job_execution(session, job)
                if not allowed:
                    await self._deny_unauthorized_job(session, job, reason)
                    return False
                await self._apply_outcome_in_session(session, job_id, task_id, outcome, job=job)
                await session.commit()
                return True
        except Exception as exc:
            log_event(
                logger,
                "crawl_persist_failed",
                level=logging.ERROR,
                service="crawler",
                crawl_job_id=job_id,
                task_id=task_id,
                result="error",
                error_code=type(exc).__name__,
            )
            async with self.session_factory() as session:
                workspace_id = await session.scalar(
                    select(CrawlJob.workspace_id).where(CrawlJob.id == job_id)
                )
                if workspace_id is None:
                    await session.rollback()
                    return False
                await lock_workspace_for_authorization(session, workspace_id, fresh_transaction=True)
                job = await guard_owned_lease(
                    session,
                    job_id,
                    self.worker_id,
                    ttl_s=self.lease_ttl_s,
                    allow_paused=True,
                )
                if job is None:
                    await session.rollback()
                    return False
                allowed, reason = await authorize_job_execution(session, job)
                if not allowed:
                    await self._deny_unauthorized_job(session, job, reason)
                    return False
                task = await session.get(CrawlTask, task_id)
                if task is not None and job.status in {
                    JobStatus.RUNNING.value,
                    JobStatus.PAUSED.value,
                }:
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
                    metrics.inc("persist_errors_total")
                    await session.commit()
                    return True
                await session.rollback()
            return False

    async def _apply_outcome_in_session(
        self,
        session: AsyncSession,
        job_id: str,
        task_id: str,
        outcome: FetchOutcome,
        *,
        job: CrawlJob | None = None,
    ) -> None:
        if job is None:
            job = await session.get(CrawlJob, job_id)
        task = await session.get(CrawlTask, task_id)
        if job is None or task is None:
            return
        if job.status not in {JobStatus.RUNNING.value, JobStatus.QUEUED.value, JobStatus.PAUSED.value}:
            return
        now = utcnow()
        self._record_outcome_metrics(outcome)

        if outcome.kind == "not_modified":
            fetched = outcome.fetched
            if fetched is None:
                raise RuntimeError("not_modified outcome is missing fetch payload")
            workspace_id = job.workspace_id
            node, page = await self._resolve_existing_page(session, workspace_id, task.url, fetched.url)
            if page is None:
                # 304 without a cached page cannot be treated as a valid check.
                task.status = TaskStatus.ERROR.value
                task.error = "not_modified_without_cache"
                task.processed_at = now
                job.pages_failed += 1
                job.updated_at = now
                add_event(
                    session,
                    job_id,
                    "page_error",
                    f"Сервер вернул HTTP 304 без сохранённой страницы: {task.url}",
                    level="error",
                    data={
                        "task_id": task.id,
                        "url": task.url,
                        "reason": "not_modified_without_cache",
                        "code": "not_modified_without_cache",
                    },
                )
                if node is not None:
                    await self._create_snapshot(
                        session,
                        workspace_id=workspace_id,
                        crawl_job_id=job.id,
                        crawl_task_id=task.id,
                        node_id=node.id,
                        values={
                            "source_id": None,
                            "outcome": "error",
                            "availability_status": "temporary_error",
                            "freshness_status": "stale",
                            "error_code": "not_modified_without_cache",
                            "requested_url": task.url[:2048],
                            "final_url": fetched.url[:2048],
                            "canonical_url": None,
                            "fetched_at": now,
                            "http_status": 304,
                            "content_type": fetched.content_type or None,
                            "title": None,
                            "description": None,
                            "language": None,
                            "text_excerpt": None,
                            "content_hash": None,
                            "word_count": 0,
                            "etag": None,
                            "last_modified": None,
                            "meta": {"message": "304 without cached page"},
                            "created_at": now,
                        },
                    )
                self._emit_page_log(
                    job, task, outcome, result="error", error_code="not_modified_without_cache"
                )
                await self._maybe_complete(session, job)
                return
            page.availability_status = "not_modified"
            page.freshness_status = "current"
            page.availability_checked_at = now
            page.last_success_at = now
            page.last_error_code = None
            ws_node = await session.scalar(
                select(WorkspaceNode).where(
                    WorkspaceNode.workspace_id == workspace_id,
                    WorkspaceNode.node_id == page.node_id,
                )
            )
            if ws_node is not None:
                ws_node.updated_at = now
                meta = dict(ws_node.meta or {})
                meta["last_checked_at"] = now.replace(microsecond=0).isoformat() + "Z"
                meta["availability_status"] = "not_modified"
                meta["freshness_status"] = "current"
                ws_node.meta = meta
            previous_snapshot = await session.scalar(
                select(PageSnapshot)
                .where(
                    PageSnapshot.workspace_id == workspace_id,
                    PageSnapshot.node_id == page.node_id,
                    PageSnapshot.outcome.in_(["fetched", "not_modified"]),
                )
                .order_by(PageSnapshot.fetched_at.desc(), PageSnapshot.created_at.desc())
                .limit(1)
            )
            snapshot = await self._create_snapshot(
                session,
                workspace_id=workspace_id,
                crawl_job_id=job.id,
                crawl_task_id=task.id,
                node_id=page.node_id,
                values={
                    "source_id": page.source_id,
                    "outcome": "not_modified",
                    "availability_status": "not_modified",
                    "freshness_status": "current",
                    "error_code": None,
                    "requested_url": task.url[:2048],
                    "final_url": (fetched.url or page.final_url)[:2048],
                    "canonical_url": page.canonical_url,
                    "fetched_at": now,
                    "http_status": 304,
                    "content_type": fetched.content_type or page.content_type,
                    "title": page.title,
                    "description": page.description,
                    "language": page.language,
                    "text_excerpt": (
                        (page.text_excerpt or "")[: self.settings.snapshot_text_max_chars]
                        if page.text_excerpt is not None
                        else None
                    ),
                    "content_hash": page.content_hash,
                    "word_count": page.word_count,
                    "etag": page.etag,
                    "last_modified": page.last_modified,
                    "meta": {
                        "not_modified": True,
                        "last_content_fetched_at": _iso(page.fetched_at),
                        "inherited_links_from": previous_snapshot.id if previous_snapshot else None,
                    },
                    "created_at": now,
                },
            )
            await self._copy_previous_snapshot_links(session, previous_snapshot, snapshot.id)
            task.status = TaskStatus.FETCHED.value
            task.error = None
            task.processed_at = now
            job.pages_fetched += 1
            job.pages_not_modified += 1
            job.updated_at = now
            add_event(
                session,
                job_id,
                "page_not_modified",
                f"Страница не изменилась (HTTP 304): {task.url}",
                data={
                    "task_id": task.id,
                    "url": task.url,
                    "final_url": fetched.url,
                    "http_status": 304,
                    "not_modified": True,
                    "snapshot_id": snapshot.id,
                },
            )
            self._emit_page_log(job, task, outcome, result="not_modified")
            await self._maybe_complete(session, job)
            return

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
            availability, freshness = await self._record_failure_state(
                session, job=job, task=task, outcome=outcome, now=now
            )
            event_type = "page_skipped" if outcome.kind == "skipped" else "page_error"
            level = "warning" if outcome.kind == "skipped" else "error"
            add_event(
                session,
                job_id,
                event_type,
                f"{outcome.message}: {task.url}",
                level=level,
                data={
                    "task_id": task.id,
                    "url": task.url,
                    "reason": outcome.reason,
                    "code": outcome.reason,
                    "availability_status": availability,
                    "freshness_status": freshness,
                },
            )
            job.updated_at = now
            self._emit_page_log(job, task, outcome, result=outcome.kind, error_code=outcome.reason)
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

        previous_snapshot = await session.scalar(
            select(PageSnapshot)
            .where(
                PageSnapshot.workspace_id == workspace_id,
                PageSnapshot.node_id == page_node.id,
                PageSnapshot.outcome.in_(["fetched", "not_modified"]),
                PageSnapshot.content_hash.is_not(None),
            )
            .order_by(PageSnapshot.fetched_at.desc(), PageSnapshot.created_at.desc())
            .limit(1)
        )
        content_changed = bool(
            previous_snapshot is not None
            and previous_snapshot.content_hash is not None
            and previous_snapshot.content_hash != content_hash
        )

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
            "availability_status": "available",
            "freshness_status": "current",
            "availability_checked_at": now,
            "last_success_at": now,
            "last_error_code": None,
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

        snapshot = await self._create_snapshot(
            session,
            workspace_id=workspace_id,
            crawl_job_id=job.id,
            crawl_task_id=task.id,
            node_id=page_node.id,
            values={
                "source_id": source.id,
                "outcome": "fetched",
                "availability_status": "available",
                "freshness_status": "current",
                "error_code": None,
                "requested_url": task.url[:2048],
                "final_url": final_url[:2048],
                "canonical_url": parsed.canonical_url,
                "fetched_at": now,
                "http_status": fetched.status_code,
                "content_type": fetched.content_type,
                "title": parsed.title or None,
                "description": parsed.description or None,
                "language": parsed.language,
                "text_excerpt": (parsed.excerpt or "")[: self.settings.snapshot_text_max_chars],
                "content_hash": content_hash,
                "word_count": parsed.word_count,
                "etag": headers_lower.get("etag"),
                "last_modified": headers_lower.get("last-modified"),
                "meta": {
                    **page_meta,
                    "links_count": len(parsed.links),
                    "duplicate_of": duplicate_of_node_id,
                    "content_changed": content_changed,
                    "previous_snapshot_id": previous_snapshot.id if previous_snapshot else None,
                },
                "created_at": now,
            },
        )
        await self._add_snapshot_links(
            session,
            snapshot.id,
            [
                {
                    "normalized_url": link.url[:2048],
                    "anchor": link.anchor,
                    "is_external": link.is_external,
                    "meta": {},
                }
                for link in parsed.links
            ],
        )

        job.pages_fetched += 1
        if content_changed:
            job.pages_changed += 1
        job.nodes_discovered += added_nodes
        job.updated_at = now
        metrics.inc("nodes_discovered_total", added_nodes)
        metrics.inc("snapshot_links_observed_total", len(parsed.links))
        if content_changed:
            metrics.inc("pages_changed_total")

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
                "snapshot_id": snapshot.id,
                "content_changed": content_changed,
                "availability_status": "available",
            },
        )
        self._emit_page_log(job, task, outcome, result="fetched")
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
    created_by_user_id: str | None = None,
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
        created_by_user_id=created_by_user_id,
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
