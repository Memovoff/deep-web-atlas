"""Explicit CrawlJob state machine for reliability hardening (0.2.1)."""

from __future__ import annotations

from ..enums import JobStatus
from ..models import CrawlJob, utcnow

TERMINAL_JOB_STATUSES = frozenset(
    {
        JobStatus.COMPLETED.value,
        JobStatus.FAILED.value,
        JobStatus.CANCELLED.value,
    }
)
ACTIVE_JOB_STATUSES = frozenset(
    {
        JobStatus.QUEUED.value,
        JobStatus.RUNNING.value,
        JobStatus.PAUSED.value,
    }
)

ALLOWED_JOB_TRANSITIONS: dict[str, frozenset[str]] = {
    JobStatus.QUEUED.value: frozenset(
        {
            JobStatus.RUNNING.value,
            JobStatus.PAUSED.value,
            JobStatus.FAILED.value,
            JobStatus.CANCELLED.value,
        }
    ),
    JobStatus.RUNNING.value: frozenset(
        {
            JobStatus.QUEUED.value,
            JobStatus.PAUSED.value,
            JobStatus.COMPLETED.value,
            JobStatus.FAILED.value,
            JobStatus.CANCELLED.value,
        }
    ),
    JobStatus.PAUSED.value: frozenset(
        {
            JobStatus.RUNNING.value,
            JobStatus.COMPLETED.value,
            JobStatus.FAILED.value,
            JobStatus.CANCELLED.value,
        }
    ),
    JobStatus.COMPLETED.value: frozenset(),
    JobStatus.FAILED.value: frozenset(),
    JobStatus.CANCELLED.value: frozenset(),
}


class JobStateError(ValueError):
    """Raised when a CrawlJob transition is not permitted."""


def can_transition(current: str, target: str) -> bool:
    if current == target:
        return current in ALLOWED_JOB_TRANSITIONS or current in TERMINAL_JOB_STATUSES
    return target in ALLOWED_JOB_TRANSITIONS.get(current, frozenset())


def assert_transition(current: str, target: str) -> None:
    if current == target:
        return
    if not can_transition(current, target):
        raise JobStateError(f"invalid job transition: {current} -> {target}")


def apply_job_status(
    job: CrawlJob,
    target: str,
    *,
    now: object | None = None,
    error: str | None = None,
    clear_lease: bool = False,
) -> None:
    """Apply a validated status transition and keep lease fields coherent."""
    current = job.status
    assert_transition(current, target)
    moment = now or utcnow()
    job.status = target
    job.updated_at = moment  # type: ignore[assignment]
    if error is not None:
        job.error = error
    if target == JobStatus.RUNNING.value:
        job.started_at = job.started_at or moment  # type: ignore[assignment]
    if target == JobStatus.COMPLETED.value:
        job.finished_at = moment  # type: ignore[assignment]
    if target in TERMINAL_JOB_STATUSES:
        job.worker_id = None
        job.lease_until = None
    elif clear_lease:
        job.worker_id = None
        job.lease_until = None
