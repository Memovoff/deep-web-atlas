"""Durable per-workspace crawl schedules (local single-process scheduler).

The schedule row stores next_run_at in naive UTC. A due run is claimed with a
conditional UPDATE (workspace/next_run_at guard), then the CrawlJob is created in
the same transaction; only the process that won the claim dispatches it. Active
crawl jobs in the same workspace are left untouched (no overlapping crawl).
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ..config import Settings
from ..logging_setup import log_event, redact_text
from ..models import CrawlJob, CrawlSchedule, Workspace, utcnow
from .authz import authorize_schedule_execution, lock_workspace_for_authorization
from .crawler import CrawlManager, create_crawl_job
from .job_state import ACTIVE_JOB_STATUSES
from .metrics import metrics
from .reservations import (
    CrawlConflictError,
    cleanup_stale_reservations,
    reserve_crawl_slot,
)

logger = logging.getLogger("atlas.scheduler")

_SCHEDULE_AUTH_REVOKED_MESSAGE = (
    "Расписание отключено: у инициатора больше нет прав на изменение исследования."
)


class ScheduleValidationError(ValueError):
    pass


def validate_timezone(name: str) -> str:
    value = (name or "UTC").strip() or "UTC"
    try:
        ZoneInfo(value)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ScheduleValidationError("Неизвестная часовая зона") from exc
    return value


def next_run_at(now: datetime, interval_minutes: int) -> datetime:
    return now + timedelta(minutes=max(1, interval_minutes))


async def _lock_schedule_workspace(
    session: AsyncSession, schedule_id: str, workspace_id: str
) -> tuple[CrawlSchedule | None, Workspace | None]:
    """Acquire the workspace authorization lock before reading schedule state.

    All scheduler writes follow the shared workspace -> child-row lock order so
    membership revocation and scheduler state changes are strictly serialized.
    """
    await lock_workspace_for_authorization(session, workspace_id, fresh_transaction=True)
    schedule = await session.get(CrawlSchedule, schedule_id)
    workspace = await session.get(Workspace, workspace_id)
    return schedule, workspace


def _mark_schedule_revoked(schedule: CrawlSchedule, moment: datetime) -> None:
    schedule.enabled = False
    schedule.status = "disabled"
    schedule.last_error = _SCHEDULE_AUTH_REVOKED_MESSAGE
    schedule.updated_at = moment


async def run_due_schedules(
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    manager: CrawlManager,
    *,
    now: datetime | None = None,
) -> list[str]:
    """Claim and dispatch due schedules. Returns ids of newly created jobs."""
    moment = (now or utcnow()).replace(tzinfo=None, microsecond=0)
    await cleanup_stale_reservations(session_factory)
    async with session_factory() as session:
        due_ids = list(
            (
                await session.scalars(
                    select(CrawlSchedule.id)
                    .where(
                        CrawlSchedule.enabled.is_(True),
                        CrawlSchedule.next_run_at <= moment,
                    )
                    .order_by(CrawlSchedule.next_run_at.asc(), CrawlSchedule.id.asc())
                )
            ).all()
        )

    started: list[str] = []
    for schedule_id in due_ids:
        # Validate the target outside the claim transaction (DNS/SSRF checks).
        denied_reason: str | None = None
        workspace_id = ""
        async with session_factory() as lookup_session:
            schedule = await lookup_session.get(CrawlSchedule, schedule_id)
            workspace = (
                await lookup_session.get(Workspace, schedule.workspace_id) if schedule is not None else None
            )
            if schedule is None or workspace is None or workspace.is_demo:
                continue
            if not schedule.enabled or schedule.next_run_at > moment:
                continue
            root_url = schedule.root_url
            workspace_id = schedule.workspace_id
            interval_minutes = schedule.interval_minutes
            allowed, denied_reason_value = await authorize_schedule_execution(
                lookup_session, schedule, workspace
            )
            if not allowed:
                denied_reason = denied_reason_value
            else:
                active_job = await lookup_session.scalar(
                    select(CrawlJob.id)
                    .where(
                        CrawlJob.workspace_id == workspace_id,
                        CrawlJob.status.in_(ACTIVE_JOB_STATUSES),
                    )
                    .limit(1)
                )
                if active_job:
                    # Never overlap crawls in one workspace; leave the schedule due
                    # so it runs after the active job finishes.
                    continue
        if denied_reason is not None:
            async with session_factory() as session:
                schedule, workspace = await _lock_schedule_workspace(session, schedule_id, workspace_id)
                if schedule is None or workspace is None or workspace.is_demo or not schedule.enabled:
                    await session.rollback()
                    continue
                allowed_now, reason_now = await authorize_schedule_execution(session, schedule, workspace)
                if allowed_now:
                    await session.rollback()
                    continue
                _mark_schedule_revoked(schedule, moment)
                await session.commit()
                log_event(
                    logger,
                    "schedule_authorization_revoked",
                    level=logging.WARNING,
                    service="scheduler",
                    crawl_schedule_id=schedule_id,
                    workspace_id=workspace_id,
                    result="disabled",
                    reason=reason_now,
                )
            continue
        try:
            await manager.validate_target(root_url)
        except Exception as exc:  # invalid URL / private target / DNS error
            async with session_factory() as session:
                schedule, workspace = await _lock_schedule_workspace(session, schedule_id, workspace_id)
                if (
                    schedule is None
                    or workspace is None
                    or workspace.is_demo
                    or not schedule.enabled
                    or schedule.next_run_at > moment
                ):
                    await session.rollback()
                    continue
                allowed_now, reason_now = await authorize_schedule_execution(session, schedule, workspace)
                if not allowed_now:
                    _mark_schedule_revoked(schedule, moment)
                    await session.commit()
                    log_event(
                        logger,
                        "schedule_authorization_revoked",
                        level=logging.WARNING,
                        service="scheduler",
                        crawl_schedule_id=schedule_id,
                        workspace_id=workspace_id,
                        result="disabled",
                        reason=reason_now,
                    )
                    continue
                schedule.next_run_at = next_run_at(moment, interval_minutes)
                schedule.last_error = redact_text(f"Цель расписания отклонена проверкой: {exc}")[:1000]
                schedule.updated_at = moment
                await session.commit()
            log_event(
                logger,
                "schedule_target_rejected",
                service="scheduler",
                crawl_schedule_id=schedule_id,
                workspace_id=workspace_id,
                result="skipped",
                error_code="target_rejected",
            )
            continue

        next_moment = next_run_at(moment, interval_minutes)
        job_id: str | None = None
        async with session_factory() as session:
            # Shared lock order: workspace authorization row lock first, then
            # the schedule claim, reservation and CrawlJob in one transaction.
            schedule, workspace = await _lock_schedule_workspace(session, schedule_id, workspace_id)
            if schedule is None or workspace is None or workspace.is_demo:
                await session.rollback()
                continue
            if not schedule.enabled or schedule.next_run_at > moment:
                await session.rollback()
                continue
            allowed, denied_reason = await authorize_schedule_execution(session, schedule, workspace)
            if not allowed:
                _mark_schedule_revoked(schedule, moment)
                await session.commit()
                log_event(
                    logger,
                    "schedule_authorization_revoked",
                    level=logging.WARNING,
                    service="scheduler",
                    crawl_schedule_id=schedule_id,
                    workspace_id=workspace_id,
                    result="disabled",
                    reason=denied_reason,
                )
                continue
            claim = await session.execute(
                update(CrawlSchedule)
                .where(
                    CrawlSchedule.id == schedule_id,
                    CrawlSchedule.enabled.is_(True),
                    CrawlSchedule.next_run_at <= moment,
                )
                .values(
                    next_run_at=next_moment,
                    last_run_at=moment,
                    last_error=None,
                    updated_at=moment,
                )
                .execution_options(synchronize_session=False)
            )
            if int(claim.rowcount or 0) != 1:
                await session.rollback()
                continue
            try:
                # Shared reservation mechanism with the manual API: unique per
                # workspace and checked against any legacy active CrawlJob.
                reservation = await reserve_crawl_slot(session, workspace_id, now=moment)
                job, _task = await create_crawl_job(
                    session,
                    settings,
                    workspace,
                    url=root_url,
                    max_depth=schedule.max_depth,
                    max_pages=schedule.max_pages,
                    max_pages_per_domain=min(schedule.max_pages_per_domain, schedule.max_pages),
                    follow_external=schedule.follow_external,
                    request_delay_ms=schedule.request_delay_ms,
                    created_by_user_id=schedule.created_by_user_id,
                )
                reservation.job_id = job.id
            except CrawlConflictError:
                # Another manual/API crawl owns the workspace; undo the schedule
                # claim so this run stays due and is skipped while the job is active.
                await session.rollback()
                continue
            except Exception as exc:
                await session.rollback()
                async with session_factory() as error_session:
                    error_schedule, error_workspace = await _lock_schedule_workspace(
                        error_session, schedule_id, workspace_id
                    )
                    if error_schedule is None or error_workspace is None or error_workspace.is_demo:
                        await error_session.rollback()
                    else:
                        error_allowed, error_reason = await authorize_schedule_execution(
                            error_session, error_schedule, error_workspace
                        )
                        if not error_allowed:
                            _mark_schedule_revoked(error_schedule, moment)
                        else:
                            error_schedule.next_run_at = next_moment
                            error_schedule.last_error = redact_text(f"Не удалось создать обход: {exc}")[:1000]
                            error_schedule.updated_at = moment
                        await error_session.commit()
                        if not error_allowed:
                            log_event(
                                logger,
                                "schedule_authorization_revoked",
                                level=logging.WARNING,
                                service="scheduler",
                                crawl_schedule_id=schedule_id,
                                workspace_id=workspace_id,
                                result="disabled",
                                reason=error_reason,
                            )
                log_event(
                    logger,
                    "schedule_job_create_failed",
                    level=logging.ERROR,
                    service="scheduler",
                    crawl_schedule_id=schedule_id,
                    workspace_id=workspace_id,
                    result="error",
                    error_code="job_create_failed",
                )
                continue
            job_id = job.id
            await session.execute(
                update(CrawlSchedule)
                .where(CrawlSchedule.id == schedule_id)
                .values(last_job_id=job_id, updated_at=moment)
                .execution_options(synchronize_session=False)
            )
            workspace.seed_url = root_url
            workspace.updated_at = moment
            job.config = {**(job.config or {}), "trigger": "schedule", "schedule_id": schedule_id}
            await session.commit()

        if job_id is not None:
            queue = await manager.dispatch(job_id)
            metrics.inc("scheduled_jobs_created_total")
            started.append(job_id)
            log_event(
                logger,
                "schedule_job_dispatched",
                service="scheduler",
                crawl_schedule_id=schedule_id,
                workspace_id=workspace_id,
                crawl_job_id=job_id,
                result="queued",
                queue=queue,
            )
    return started


async def scheduler_loop(
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    manager: CrawlManager,
    stop_event: asyncio.Event,
) -> None:
    poll_s = max(1.0, float(settings.scheduler_poll_s))
    while not stop_event.is_set():
        try:
            await run_due_schedules(session_factory, settings, manager)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Scheduler tick failed")
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=poll_s)
        except TimeoutError:
            continue
