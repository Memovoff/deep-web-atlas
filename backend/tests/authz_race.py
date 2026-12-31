"""Deterministic synchronization helpers for authorization race tests."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

LockFn = Callable[..., Awaitable[None]]


def pause_after_lock(real_lock: LockFn, entered: asyncio.Event, release: asyncio.Event) -> LockFn:
    """Acquire the real lock, signal, then hold it until the test releases it."""

    async def lock(session: Any, workspace_id: str, *, fresh_transaction: bool = False) -> None:
        await real_lock(session, workspace_id, fresh_transaction=fresh_transaction)
        entered.set()
        await asyncio.wait_for(release.wait(), timeout=10)

    return lock


def signal_before_lock(real_lock: LockFn, attempted: asyncio.Event) -> LockFn:
    """Signal that a background operation is attempting the workspace lock."""

    async def lock(session: Any, workspace_id: str, *, fresh_transaction: bool = False) -> None:
        attempted.set()
        await real_lock(session, workspace_id, fresh_transaction=fresh_transaction)

    return lock


async def assert_blocks_on_workspace_lock(task: asyncio.Task[Any], attempted: asyncio.Event) -> None:
    """Fail unless ``task`` waits on the workspace lock instead of completing.

    The caller owns task cleanup (release gates and cancel/gather pending tasks)
    so a pre-fix implementation fails promptly instead of hanging while the
    helper awaits a blocked database write.
    """
    waiter = asyncio.create_task(attempted.wait())
    try:
        done, _ = await asyncio.wait(
            {task, waiter},
            timeout=5,
            return_when=asyncio.FIRST_COMPLETED,
        )
        if task in done:
            raise AssertionError("background operation completed instead of waiting on the workspace lock")
        if waiter not in done or not attempted.is_set():
            raise AssertionError("background operation did not attempt the workspace authorization lock")
    finally:
        if not waiter.done():
            waiter.cancel()
        await asyncio.gather(waiter, return_exceptions=True)


async def finish_tasks(tasks: list[asyncio.Task[Any] | None], *, timeout: float = 10) -> None:
    """Let released tasks finish, then cancel anything still pending."""
    unique = [task for task in tasks if task is not None]
    pending = {task for task in unique if not task.done()}
    if pending:
        _done, pending = await asyncio.wait(pending, timeout=timeout)
    for task in pending:
        task.cancel()
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)
    done = [task for task in unique if task.done() and task not in pending]
    if done:
        await asyncio.gather(*done, return_exceptions=True)
