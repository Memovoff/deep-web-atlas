"""Crawler worker heartbeats and queue/worker health helpers."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ..config import Settings
from ..models import WorkerHeartbeat, utcnow


async def record_worker_heartbeat(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    name: str = "crawler",
    info: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> None:
    """Upsert a worker heartbeat. Never raises into the worker loop."""
    moment = now or utcnow()
    try:
        async with session_factory() as session:
            row = await session.get(WorkerHeartbeat, name)
            if row is None:
                row = WorkerHeartbeat(name=name, last_seen_at=moment, info=info or {})
                session.add(row)
            else:
                row.last_seen_at = moment
                row.info = info or {}
            await session.commit()
    except Exception:
        # Heartbeat is diagnostic only; a DB hiccup must not kill the worker.
        return


async def get_worker_heartbeat(session: AsyncSession, *, name: str = "crawler") -> WorkerHeartbeat | None:
    return await session.scalar(select(WorkerHeartbeat).where(WorkerHeartbeat.name == name).limit(1))


def worker_heartbeat_age_seconds(
    heartbeat: WorkerHeartbeat | None, *, now: datetime | None = None
) -> float | None:
    if heartbeat is None:
        return None
    current = now or utcnow()
    return max(0.0, (current - heartbeat.last_seen_at).total_seconds())


def heartbeat_is_fresh(
    heartbeat: WorkerHeartbeat | None, settings: Settings, *, now: datetime | None = None
) -> bool:
    age = worker_heartbeat_age_seconds(heartbeat, now=now)
    return age is not None and age <= max(5.0, settings.worker_heartbeat_timeout_s)
