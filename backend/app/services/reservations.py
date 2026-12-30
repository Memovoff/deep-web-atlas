"""Atomic crawl reservation and reserved CrawlJob creation (0.2.1).

The `crawl_reservations` row (PK = workspace_id) is a database-enforced
workspace lock: only one active crawl job may exist per workspace regardless of
whether it is started through the API, rerun, manual schedule run or the
scheduler loop. The reservation is created and linked to the CrawlJob in the
same transaction; terminal job transitions delete it in the same transaction.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any

from sqlalchemy import delete, or_, select
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ..config import Settings
from ..enums import TaskStatus
from ..models import CrawlJob, CrawlReservation, CrawlTask, Workspace, utcnow
from .authz import authorize_workspace_actor, lock_workspace_for_authorization
from .crawler import add_event, create_crawl_job
from .graph import safe_site
from .job_state import ACTIVE_JOB_STATUSES, TERMINAL_JOB_STATUSES
from .urls import url_hash

CRAWL_ACTIVE_MESSAGE = (
    "В этом исследовании уже есть активный или приостановленный обход. "
    "Завершите или отмените его перед запуском нового."
)


class CrawlConflictError(Exception):
    def __init__(self, message: str = CRAWL_ACTIVE_MESSAGE) -> None:
        super().__init__(message)
        self.message = message


class CrawlAuthorizationError(Exception):
    """Raised when the initiating actor no longer has workspace write access."""

    def __init__(self, message: str = "Доступ к исследованию отозван: создание обхода остановлено.") -> None:
        super().__init__(message)
        self.message = message


class _ReservationTaken(Exception):
    pass


def _is_lock_error(exc: OperationalError) -> bool:
    text = str(exc).lower()
    return "locked" in text or "busy" in text


async def reserve_crawl_slot(
    session: AsyncSession,
    workspace_id: str,
    *,
    now: datetime | None = None,
) -> CrawlReservation:
    """Insert the workspace reservation in the caller's open transaction.

    Raises CrawlConflictError if a reservation or any legacy active CrawlJob
    already exists for the workspace. The caller must roll back its whole
    transaction on conflict (e.g. a scheduler claim).
    """
    moment = now or utcnow()
    reservation = CrawlReservation(workspace_id=workspace_id, created_at=moment)
    try:
        async with session.begin_nested():
            session.add(reservation)
            await session.flush()
    except IntegrityError as exc:
        raise CrawlConflictError() from exc
    active_legacy = await session.scalar(
        select(CrawlJob.id)
        .where(
            CrawlJob.workspace_id == workspace_id,
            CrawlJob.status.in_(ACTIVE_JOB_STATUSES),
        )
        .limit(1)
    )
    if active_legacy:
        raise CrawlConflictError()
    return reservation


async def cleanup_stale_reservations(
    session_factory: async_sessionmaker[AsyncSession],
) -> int:
    """Delete reservation rows whose job is missing or terminal."""
    async with session_factory() as session:
        result = await session.execute(
            delete(CrawlReservation)
            .where(
                or_(
                    CrawlReservation.job_id.is_(None),
                    CrawlReservation.job_id.in_(
                        select(CrawlJob.id).where(CrawlJob.status.in_(list(TERMINAL_JOB_STATUSES)))
                    ),
                )
            )
            .execution_options(synchronize_session=False)
        )
        await session.commit()
        return int(result.rowcount or 0)


async def create_reserved_crawl_job(
    session: AsyncSession,
    settings: Settings,
    workspace_id: str,
    *,
    url: str,
    max_depth: int,
    max_pages: int,
    max_pages_per_domain: int,
    follow_external: bool,
    request_delay_ms: int,
    extra_urls: list[str] | None = None,
    config: dict[str, Any] | None = None,
    seed_url: str | None = None,
    extra_event: tuple[str, str, dict[str, Any]] | None = None,
    created_by_user_id: str | None = None,
    mutate: Callable[[AsyncSession, CrawlJob, CrawlTask], Awaitable[None]] | None = None,
    max_attempts: int = 8,
) -> tuple[CrawlJob, CrawlTask]:
    """Atomically reserve the workspace and create a queued CrawlJob.

    The reservation row, CrawlJob, root CrawlTask (and optional extra tasks /
    callback mutations) commit together. If a concurrent request owns the
    reservation, CrawlConflictError is raised without leaving partial rows.
    """
    extra = list(extra_urls or [])
    for attempt in range(max_attempts):
        if session.in_transaction():
            await session.rollback()
        try:
            async with session.begin():
                # Follow the shared workspace -> reservation/job lock order so
                # crawler/scheduler authorization locks cannot deadlock with
                # manual crawl creation or workspace deletion.
                await lock_workspace_for_authorization(session, workspace_id)
                workspace = await session.get(Workspace, workspace_id)
                if workspace is None:
                    raise LookupError("workspace_not_found")
                if created_by_user_id is not None:
                    allowed, _reason = await authorize_workspace_actor(
                        session, workspace_id, created_by_user_id
                    )
                    if not allowed:
                        raise CrawlAuthorizationError()
                now = utcnow()
                reservation = CrawlReservation(workspace_id=workspace_id, created_at=now)
                session.add(reservation)
                try:
                    await session.flush()
                except IntegrityError as exc:
                    raise _ReservationTaken() from exc
                active_legacy = await session.scalar(
                    select(CrawlJob.id)
                    .where(
                        CrawlJob.workspace_id == workspace_id,
                        CrawlJob.status.in_(ACTIVE_JOB_STATUSES),
                    )
                    .limit(1)
                )
                if active_legacy:
                    raise CrawlConflictError()
                job, task = await create_crawl_job(
                    session,
                    settings,
                    workspace,
                    url=url,
                    max_depth=max_depth,
                    max_pages=max_pages,
                    max_pages_per_domain=max_pages_per_domain,
                    follow_external=follow_external,
                    request_delay_ms=request_delay_ms,
                    created_by_user_id=created_by_user_id,
                )
                for extra_url in extra:
                    site = safe_site(extra_url)
                    if not site:
                        continue
                    session.add(
                        CrawlTask(
                            job_id=job.id,
                            url=extra_url,
                            normalized_url=extra_url,
                            url_hash=url_hash(extra_url),
                            domain=site,
                            depth=0,
                            parent_url=None,
                            status=TaskStatus.QUEUED.value,
                        )
                    )
                if config:
                    job.config = {**(job.config or {}), **config}
                if extra_event is not None:
                    event_type, message, data = extra_event
                    add_event(session, job.id, event_type, message, data=data)
                reservation.job_id = job.id
                workspace.seed_url = seed_url or url
                workspace.updated_at = now
                if mutate is not None:
                    await mutate(session, job, task)
                await session.flush()
                return job, task
        except _ReservationTaken:
            await _resolve_reservation_conflict(session, workspace_id)
            continue
        except CrawlConflictError:
            raise
        except OperationalError as exc:
            if _is_lock_error(exc) and attempt < max_attempts - 1:
                await asyncio.sleep(min(0.25, 0.03 * (attempt + 1)))
                continue
            raise
        except IntegrityError:
            if attempt < 2:
                continue
            raise
    raise CrawlConflictError()


async def _resolve_reservation_conflict(session: AsyncSession, workspace_id: str) -> None:
    """Raise on live reservation or delete a stale reservation row."""
    if session.in_transaction():
        await session.rollback()
    async with session.begin():
        existing = await session.get(CrawlReservation, workspace_id)
        if existing is None:
            return
        existing_job = await session.get(CrawlJob, existing.job_id) if existing.job_id is not None else None
        if existing_job is not None and existing_job.status in ACTIVE_JOB_STATUSES:
            raise CrawlConflictError()
        await session.delete(existing)
        await session.flush()
    # Next attempt retries the reservation insert with a fresh transaction.
