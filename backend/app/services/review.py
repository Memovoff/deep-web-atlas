"""Structured evidence-review audit events and atomic status updates."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from ..models import Edge, EdgeReviewEvent, utcnow
from .graph import iso_utc


def review_event_public(event: EdgeReviewEvent) -> dict[str, Any]:
    return {
        "id": event.id,
        "edge_id": event.edge_id,
        "workspace_id": event.workspace_id,
        "from_status": event.from_status,
        "to_status": event.to_status,
        "comment": event.comment,
        "action_type": event.action_type,
        "batch_id": event.batch_id,
        "created_at": iso_utc(event.created_at),
    }


def record_review_event(
    session: AsyncSession,
    *,
    edge: Edge,
    from_status: str | None,
    to_status: str | None,
    comment: str | None = None,
    action_type: str = "status_change",
    batch_id: str | None = None,
    created_at: datetime | None = None,
) -> EdgeReviewEvent:
    if not edge.workspace_id:
        raise ValueError("edge has no workspace")
    event = EdgeReviewEvent(
        edge_id=edge.id,
        workspace_id=edge.workspace_id,
        from_status=from_status,
        to_status=to_status,
        comment=(comment or "").strip() or None,
        action_type=action_type,
        batch_id=batch_id,
        created_at=created_at or utcnow(),
    )
    session.add(event)
    return event


def apply_edge_review(
    session: AsyncSession,
    edge: Edge,
    *,
    new_status: str | None,
    comment: str | None = None,
    action_type: str = "status_change",
    batch_id: str | None = None,
) -> EdgeReviewEvent:
    """Apply a review decision atomically to an Edge and append audit trail.

    Caller is responsible for checking workspace membership and demo protection
    before invoking this helper.
    """
    previous = edge.verification_status
    target = new_status if new_status is not None else previous
    if new_status is not None and new_status != previous:
        edge.verification_status = new_status
    meta = dict(edge.meta or {})
    history = list(meta.get("verification_history") or [])
    history.append(
        {
            "from": previous,
            "to": target,
            "at": iso_utc(utcnow()),
            "note": (comment or "").strip() or None,
        }
    )
    meta["verification_history"] = history[-20:]
    edge.meta = meta
    return record_review_event(
        session,
        edge=edge,
        from_status=previous,
        to_status=target,
        comment=comment,
        action_type=action_type,
        batch_id=batch_id,
    )
