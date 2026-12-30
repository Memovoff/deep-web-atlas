"""Evidence verification queue, batch review and audit trail endpoints."""

from __future__ import annotations

from datetime import UTC, datetime, time
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import func, or_, select

from ..enums import EdgeType, VerificationStatus
from ..models import Edge, EdgeReviewEvent, Node, PageSnapshot, utcnow
from ..schemas import EdgeBatchReviewRequest
from ..services.authz import (
    lock_workspace_for_authorization,
    require_workspace_read,
    require_workspace_write,
)
from ..services.graph import edge_public, iso_utc, load_node_contexts, node_public
from ..services.review import apply_edge_review, review_event_public
from .deps import CurrentUserDep, SessionDep
from .graph import VALID_EDGE_TYPES

router = APIRouter(prefix="/api", tags=["review"])

VALID_REVIEW_STATUSES = {item.value for item in VerificationStatus}


def _parse_date_boundary(raw: str | None, *, end: bool) -> datetime | None:
    if not raw:
        return None
    value = raw.strip()
    try:
        if len(value) == 10:
            parsed_date = datetime.strptime(value, "%Y-%m-%d").date()
            return datetime.combine(
                parsed_date,
                time(23, 59, 59, 999999) if end else time(0, 0, 0),
            )
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone(UTC).replace(tzinfo=None)
        return parsed
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Некорректная дата в фильтре") from exc


def _parse_statuses(raw: str | None) -> set[str]:
    if raw is None or not raw.strip():
        return {VerificationStatus.UNVERIFIED.value, VerificationStatus.HYPOTHESIS.value}
    if raw.strip().lower() == "all":
        return set(VALID_REVIEW_STATUSES)
    values = {part.strip().lower() for part in raw.split(",") if part.strip()}
    unknown = values - VALID_REVIEW_STATUSES
    if unknown:
        raise HTTPException(
            status_code=422,
            detail=f"Неизвестные статусы: {', '.join(sorted(unknown))}",
        )
    return values


def _evidence_quality(edge: Edge) -> str:
    snippet = (edge.evidence_snippet or "").strip()
    if edge.detection_method == "ai_analysis" or edge.type == EdgeType.HYPOTHESIS.value:
        return "hypothesis"
    if snippet and edge.evidence_url:
        return "complete"
    return "weak"


@router.get("/workspaces/{workspace_id}/review-queue")
async def review_queue(
    workspace_id: str,
    session: SessionDep,
    user: CurrentUserDep,
    status: str | None = None,
    type: str | None = None,
    method: str | None = None,
    min_confidence: float = Query(default=0.0, ge=0.0, le=1.0),
    max_confidence: float = Query(default=1.0, ge=0.0, le=1.0),
    date_from: str | None = None,
    date_to: str | None = None,
    has_evidence: bool | None = None,
    stale_only: bool = False,
    limit: int = Query(default=100, ge=1, le=500),
) -> dict[str, Any]:
    workspace, _role = await require_workspace_read(session, workspace_id, user)
    statuses = _parse_statuses(status)
    edge_type = type.strip().upper() if type else None
    if edge_type and edge_type not in VALID_EDGE_TYPES:
        raise HTTPException(status_code=422, detail="Неизвестный тип связи")
    method_filter = method.strip().lower() if method else None
    from_dt = _parse_date_boundary(date_from, end=False)
    to_dt = _parse_date_boundary(date_to, end=True)
    if min_confidence > max_confidence:
        raise HTTPException(status_code=422, detail="min_confidence больше max_confidence")

    stmt = select(Edge).where(Edge.workspace_id == workspace_id)
    if statuses != VALID_REVIEW_STATUSES:
        stmt = stmt.where(Edge.verification_status.in_(sorted(statuses)))
    if edge_type:
        stmt = stmt.where(Edge.type == edge_type)
    if method_filter:
        stmt = stmt.where(func.lower(Edge.detection_method) == method_filter)
    stmt = stmt.where(Edge.confidence >= min_confidence, Edge.confidence <= max_confidence)
    if from_dt is not None:
        stmt = stmt.where(Edge.discovered_at >= from_dt)
    if to_dt is not None:
        stmt = stmt.where(Edge.discovered_at <= to_dt)
    if has_evidence is True:
        stmt = stmt.where(
            Edge.evidence_url != "",
            Edge.evidence_snippet.is_not(None),
            func.length(func.trim(Edge.evidence_snippet)) > 0,
        )
    elif has_evidence is False:
        stmt = stmt.where(
            or_(
                Edge.evidence_snippet.is_(None),
                func.length(func.trim(Edge.evidence_snippet)) == 0,
            )
        )
    stmt = stmt.order_by(Edge.discovered_at.desc(), Edge.id.asc()).limit(2000)
    edges = list((await session.scalars(stmt)).all())

    node_ids = {node_id for edge in edges for node_id in (edge.from_node_id, edge.to_node_id)}
    nodes: dict[str, Node] = {}
    contexts: dict[str, Any] = {}
    if node_ids:
        rows = (await session.scalars(select(Node).where(Node.id.in_(node_ids)))).all()
        nodes = {node.id: node for node in rows}
        contexts = await load_node_contexts(session, workspace_id, list(node_ids))

    evidence_urls = {edge.evidence_url for edge in edges if edge.evidence_url}
    latest_by_url: dict[str, PageSnapshot] = {}
    if evidence_urls:
        snapshots = (
            await session.scalars(
                select(PageSnapshot)
                .where(
                    PageSnapshot.workspace_id == workspace_id,
                    or_(
                        PageSnapshot.requested_url.in_(evidence_urls),
                        PageSnapshot.final_url.in_(evidence_urls),
                    ),
                )
                .order_by(PageSnapshot.fetched_at.desc(), PageSnapshot.created_at.desc())
            )
        ).all()
        for snap in snapshots:
            for candidate_url in (snap.requested_url, snap.final_url):
                if candidate_url in evidence_urls and candidate_url not in latest_by_url:
                    latest_by_url[candidate_url] = snap

    edge_ids = [edge.id for edge in edges]
    last_events: dict[str, EdgeReviewEvent] = {}
    if edge_ids:
        events = (
            await session.scalars(
                select(EdgeReviewEvent)
                .where(
                    EdgeReviewEvent.edge_id.in_(edge_ids),
                    EdgeReviewEvent.workspace_id == workspace_id,
                )
                .order_by(EdgeReviewEvent.created_at.desc(), EdgeReviewEvent.id.desc())
            )
        ).all()
        for event in events:
            last_events.setdefault(event.edge_id, event)

    def node_card(node_id: str) -> dict[str, Any] | None:
        node = nodes.get(node_id)
        if node is None:
            return None
        ws_node, page = contexts.get(node_id, (None, None))
        public = node_public(node, ws_node=ws_node, page=page, local=True)
        return {
            "id": node.id,
            "title": public["title"],
            "type": public["type"],
            "url": public["url"],
        }

    items: list[dict[str, Any]] = []
    for edge in edges:
        latest = latest_by_url.get(edge.evidence_url)
        stale = False
        stale_reason: str | None = None
        if latest is not None and latest.fetched_at > edge.discovered_at:
            meta = latest.meta or {}
            if meta.get("content_changed") is True:
                stale = True
                stale_reason = "source_content_changed"
            elif latest.availability_status in {"not_found", "gone"}:
                stale = True
                stale_reason = "source_unavailable"
        if stale_only and not stale:
            continue
        last_event = last_events.get(edge.id)
        items.append(
            {
                "edge": edge_public(edge),
                "edge_id": edge.id,
                "from_node": node_card(edge.from_node_id),
                "to_node": node_card(edge.to_node_id),
                "from_title": (node_card(edge.from_node_id) or {}).get("title"),
                "to_title": (node_card(edge.to_node_id) or {}).get("title"),
                "stale_observation": stale,
                "stale_reason": stale_reason,
                "observation": (
                    {
                        "snapshot_id": latest.id,
                        "fetched_at": iso_utc(latest.fetched_at),
                        "outcome": latest.outcome,
                        "availability_status": latest.availability_status,
                        "freshness_status": latest.freshness_status,
                        "content_changed": bool((latest.meta or {}).get("content_changed")),
                    }
                    if latest is not None
                    else None
                ),
                "evidence_quality": _evidence_quality(edge),
                "has_evidence": bool((edge.evidence_snippet or "").strip() and edge.evidence_url),
                "last_review_event": review_event_public(last_event) if last_event else None,
            }
        )
    # Stable ordering: stale observations first, then the SQL order
    # (discovered_at descending, id ascending).
    items.sort(key=lambda item: 0 if item["stale_observation"] else 1)
    items = items[:limit]
    return {
        "workspace_id": workspace.id,
        "count": len(items),
        "items": items,
        "generated_at": iso_utc(utcnow()),
        "filters": {
            "status": sorted(statuses),
            "type": edge_type,
            "method": method_filter,
            "min_confidence": min_confidence,
            "max_confidence": max_confidence,
            "date_from": date_from,
            "date_to": date_to,
            "has_evidence": has_evidence,
            "stale_only": stale_only,
        },
    }


@router.post("/workspaces/{workspace_id}/edges/review-batch")
async def review_edges_batch(
    workspace_id: str,
    body: EdgeBatchReviewRequest,
    session: SessionDep,
    user: CurrentUserDep,
) -> dict[str, Any]:
    await lock_workspace_for_authorization(session, workspace_id, fresh_transaction=True)
    workspace, _role = await require_workspace_write(session, workspace_id, user)

    mapped_action: str | None = None
    if body.action in {"confirm", "reject"}:
        mapped_action = (
            VerificationStatus.CONFIRMED.value
            if body.action == "confirm"
            else VerificationStatus.REJECTED.value
        )
        if body.status is not None and body.status != mapped_action:
            raise HTTPException(status_code=422, detail="action и status противоречат друг другу")
        target_status: str | None = mapped_action
    elif body.action == "comment":
        if body.status is not None:
            raise HTTPException(status_code=422, detail="action=comment не меняет статус связи")
        target_status = None
    else:
        target_status = body.status

    comment = (body.comment or "").strip() or None
    if target_status is None and not comment:
        raise HTTPException(status_code=422, detail="Укажите статус или комментарий")

    ordered_ids = list(dict.fromkeys(body.edge_ids))
    edges = list(
        (
            await session.scalars(
                select(Edge).where(
                    Edge.id.in_(ordered_ids),
                    Edge.workspace_id == workspace.id,
                )
            )
        ).all()
    )
    by_id = {edge.id: edge for edge in edges}
    missing = [edge_id for edge_id in ordered_ids if edge_id not in by_id]
    if missing:
        # Do not disclose whether missing ids belong to another workspace.
        raise HTTPException(
            status_code=404,
            detail="Некоторые связи не найдены в этом исследовании; пакетная операция отменена",
        )

    batch_id = str(uuid4())
    events: list[EdgeReviewEvent] = []
    updated_edges: list[Edge] = []
    action_type = "batch_status_change" if target_status is not None else "batch_comment"
    for edge_id in ordered_ids:
        edge = by_id[edge_id]
        event = apply_edge_review(
            session,
            edge,
            new_status=target_status,
            comment=comment,
            action_type=action_type,
            batch_id=batch_id,
        )
        events.append(event)
        updated_edges.append(edge)
    workspace.updated_at = utcnow()
    try:
        await session.commit()
    except Exception:
        await session.rollback()
        raise
    for edge in updated_edges:
        await session.refresh(edge)
    return {
        "batch_id": batch_id,
        "workspace_id": workspace.id,
        "count": len(updated_edges),
        "status": target_status,
        "comment": comment,
        "edges": [edge_public(edge) for edge in updated_edges],
        "events": [review_event_public(event) for event in events],
    }
