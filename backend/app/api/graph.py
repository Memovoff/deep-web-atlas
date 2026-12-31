"""Graph aggregation, node inspector data and edge verification."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..enums import EdgeType, NodeType, VerificationStatus
from ..models import (
    Collection,
    CollectionItem,
    CrawlJob,
    Edge,
    EdgeReviewEvent,
    Node,
    Note,
    Page,
    Source,
    User,
    Workspace,
    WorkspaceNode,
    utcnow,
)
from ..schemas import EdgeUpdate
from ..services.authz import (
    accessible_workspace_ids,
    lock_workspace_for_authorization,
    require_resource_workspace,
    require_workspace_read,
)
from ..services.demo import DEMO_DISCLAIMER, DEMO_WORKSPACE_ID
from ..services.export import COVERAGE_STATEMENT
from ..services.graph import (
    edge_public,
    edge_style,
    get_node_context,
    iso_utc,
    load_node_contexts,
    node_public,
    page_public,
    safe_site,
)
from .deps import CurrentUserDep, SessionDep, SettingsDep

router = APIRouter(prefix="/api", tags=["graph"])

VALID_NODE_TYPES = {item.value for item in NodeType if item != NodeType.CLUSTER}
VALID_EDGE_TYPES = {item.value for item in EdgeType}
STYLE_ORDER = {"link": 0, "structural": 1, "semantic": 2, "hypothesis": 3}
STATUS_PRIORITY = {"confirmed": 3, "unverified": 2, "hypothesis": 1, "rejected": 0}
MERGE_GROUPED_NODE_TYPES = {NodeType.PAGE.value, NodeType.WEBSITE.value, NodeType.DOMAIN.value}


def _parse_types(raw: str | None, valid: set[str], field: str) -> set[str]:
    if not raw:
        return set()
    values = {part.strip().upper() for part in raw.split(",") if part.strip()}
    unknown = values - valid
    if unknown:
        raise HTTPException(
            status_code=422, detail=f"Неизвестные значения {field}: {', '.join(sorted(unknown))}"
        )
    return values


def _matches_payload(payload: dict[str, Any], tokens: list[str]) -> bool:
    if not tokens:
        return True
    haystack = " ".join(
        str(part)
        for part in (
            payload.get("title"),
            payload.get("description"),
            payload.get("url"),
            payload.get("domain"),
            payload.get("canonical_key"),
        )
        if part
    ).casefold()
    return all(token in haystack for token in tokens)


def _merge_edges(raw_edges: list[Edge]) -> dict[tuple[str, str, str], dict[str, Any]]:
    merged: dict[tuple[str, str, str], dict[str, Any]] = {}
    for edge in raw_edges:
        key = (edge.from_node_id, edge.to_node_id, edge.type)
        evidence_item = {
            "edge_id": edge.id,
            "evidence_url": edge.evidence_url,
            "evidence_snippet": edge.evidence_snippet,
            "detection_method": edge.detection_method,
            "verification_status": edge.verification_status,
            "confidence": edge.confidence,
            "discovered_at": iso_utc(edge.discovered_at),
            "workspace_id": edge.workspace_id,
        }
        if key not in merged:
            payload = edge_public(edge)
            payload["evidence_count"] = 1
            payload["edge_ids"] = [edge.id]
            payload["evidence"] = [evidence_item]
            merged[key] = payload
            continue
        existing = merged[key]
        existing["evidence_count"] += 1
        if edge.id not in existing["edge_ids"]:
            existing["edge_ids"].append(edge.id)
        if len(existing["evidence"]) < 20:
            existing["evidence"].append(evidence_item)
        _upgrade_primary(existing, edge)
        if (
            STATUS_PRIORITY.get(edge.verification_status, 0)
            > STATUS_PRIORITY.get(existing["verification_status"], 0)
            and edge.confidence >= existing["confidence"] - 0.2
        ):
            existing["verification_status"] = edge.verification_status
    return merged


def _upgrade_primary(existing: dict[str, Any], edge: Edge) -> None:
    """Adopt provenance of a stronger duplicate while keeping merged counters."""
    if edge.confidence <= existing["confidence"] and STATUS_PRIORITY.get(
        edge.verification_status, 0
    ) <= STATUS_PRIORITY.get(existing["verification_status"], 0):
        return
    keep = {
        "evidence_count": existing["evidence_count"],
        "edge_ids": existing["edge_ids"],
        "evidence": existing["evidence"],
    }
    refreshed = edge_public(edge)
    existing.update(refreshed)
    existing.update(keep)
    existing["style"] = edge_style(edge.type)


async def _build_graph(
    session: AsyncSession,
    settings: SettingsDep,
    user: User,
    *,
    mode: str,
    workspace_id: str | None,
    node_types_param: str | None,
    edge_types_param: str | None,
    q: str,
    group: bool,
    include_rejected: bool,
    limit: int | None,
) -> dict[str, Any]:
    if mode not in {"global", "local"}:
        raise HTTPException(status_code=422, detail="Режим должен быть global или local")
    node_type_filter = _parse_types(node_types_param, VALID_NODE_TYPES, "node_types")
    edge_type_filter = _parse_types(edge_types_param, VALID_EDGE_TYPES, "edge_types")
    workspace: Workspace | None = None
    accessible_ids: list[str] | None = None
    # Each scoped item: (public payload, role, tags).
    scoped: list[tuple[dict[str, Any], str | None, list[str]]] = []
    if mode == "local":
        if not workspace_id:
            raise HTTPException(status_code=422, detail="Для локального режима нужен workspace_id")
        workspace, _role = await require_workspace_read(session, workspace_id, user)
        rows = (
            await session.execute(
                select(Node, WorkspaceNode)
                .join(WorkspaceNode, WorkspaceNode.node_id == Node.id)
                .where(WorkspaceNode.workspace_id == workspace.id)
            )
        ).all()
        page_rows = (await session.scalars(select(Page).where(Page.workspace_id == workspace.id))).all()
        pages_map = {page.node_id: page for page in page_rows}
        for node, membership in rows:
            payload = node_public(
                node,
                ws_node=membership,
                page=pages_map.get(node.id),
                local=True,
            )
            scoped.append((payload, membership.role, list(membership.tags or [])))
    else:
        accessible_ids = await accessible_workspace_ids(session, user, include_demo=False)
        if accessible_ids:
            nodes = (
                await session.scalars(
                    select(Node).where(
                        Node.is_demo.is_(False),
                        Node.id.in_(
                            select(WorkspaceNode.node_id).where(
                                WorkspaceNode.workspace_id.in_(accessible_ids)
                            )
                        ),
                    )
                )
            ).all()
            for node in nodes:
                scoped.append((node_public(node), None, []))

    tokens = [token.casefold() for token in q.split() if token.strip()]
    filtered: list[tuple[dict[str, Any], str | None, list[str]]] = []
    for payload, role, tags in scoped:
        if node_type_filter and payload["type"] not in node_type_filter:
            continue
        if not _matches_payload(payload, tokens):
            continue
        filtered.append((payload, role, tags))
    total_matched_nodes = len(filtered)
    limit_nodes = settings.graph_max_nodes if limit is None else limit
    limit_nodes = max(1, min(limit_nodes, 2000))
    truncated_nodes = total_matched_nodes > limit_nodes
    filtered = filtered[:limit_nodes]

    nodes_payload: list[dict[str, Any]] = []
    for base_payload, role, tags in filtered:
        payload = dict(base_payload)
        payload["label"] = payload["title"]
        payload["role"] = role
        payload["tags"] = tags
        payload["degree"] = 0
        nodes_payload.append(payload)
    selected_ids = [item["id"] for item in nodes_payload]

    if not selected_ids:
        return {
            "mode": mode,
            "workspace": (
                {
                    "id": workspace.id,
                    "title": workspace.title,
                    "is_demo": workspace.is_demo,
                    "tags": workspace.tags or [],
                }
                if workspace
                else None
            ),
            "nodes": [],
            "edges": [],
            "meta": {
                "generated_at": iso_utc(utcnow()),
                "matched_nodes": total_matched_nodes,
                "matched_edges": 0,
                "shown_nodes": 0,
                "shown_edges": 0,
                "truncated_nodes": truncated_nodes,
                "truncated_edges": False,
                "grouped_by_domain": group,
                "limits": {"nodes": limit_nodes, "edges": settings.graph_max_edges},
                "last_crawl_finished_at": None,
                "coverage_statement": (
                    DEMO_DISCLAIMER if workspace and workspace.is_demo else COVERAGE_STATEMENT
                ),
                "is_demo": bool(workspace.is_demo) if workspace else False,
            },
        }

    edge_stmt = select(Edge).where(
        Edge.from_node_id.in_(selected_ids),
        Edge.to_node_id.in_(selected_ids),
    )
    if mode == "local" and workspace is not None:
        edge_stmt = edge_stmt.where(Edge.workspace_id == workspace.id)
    elif accessible_ids:
        edge_stmt = edge_stmt.where(
            Edge.workspace_id.in_(accessible_ids),
            Edge.workspace_id != DEMO_WORKSPACE_ID,
        )
    else:
        edge_stmt = edge_stmt.where(Edge.id.is_(None))
    if edge_type_filter:
        edge_stmt = edge_stmt.where(Edge.type.in_(edge_type_filter))
    if not include_rejected:
        edge_stmt = edge_stmt.where(Edge.verification_status != VerificationStatus.REJECTED.value)
    raw_edges = (await session.scalars(edge_stmt)).all()
    matched_edges_count = len(raw_edges)
    merged = _merge_edges(list(raw_edges))
    merged_edges = sorted(
        merged.values(),
        key=lambda item: (
            STYLE_ORDER.get(item["style"], 9),
            -float(item["confidence"]),
            item["type"],
            item["evidence_url"],
        ),
    )

    final_nodes = nodes_payload
    final_edges = merged_edges

    if group:
        mapping: dict[str, str] = {}
        grouped_nodes: dict[str, dict[str, Any]] = {}
        for payload in nodes_payload:
            original_id = payload["id"]
            site = safe_site(payload.get("domain") or payload.get("url") or "")
            if payload["type"] in MERGE_GROUPED_NODE_TYPES and site:
                cluster_id = f"cluster:{site}"
                mapping[original_id] = cluster_id
                cluster = grouped_nodes.get(cluster_id)
                if cluster is None:
                    cluster = {
                        "id": cluster_id,
                        "type": NodeType.CLUSTER.value,
                        "canonical_key": f"cluster:{site}",
                        "label": site,
                        "title": site,
                        "url": None,
                        "domain": site,
                        "description": f"Группа домена {site}",
                        "source_id": None,
                        "confidence": 1.0,
                        "verification_status": VerificationStatus.CONFIRMED.value,
                        "is_demo": True,
                        "meta": {
                            "kind": "domain_cluster",
                            "domain": site,
                            "members": [],
                            "type_counts": {},
                            "internal_edges": 0,
                            "members_total": 0,
                        },
                        "discovered_at": payload["discovered_at"],
                        "updated_at": payload["updated_at"],
                        "degree": 0,
                        "role": None,
                        "tags": [],
                    }
                    grouped_nodes[cluster_id] = cluster
                cluster["is_demo"] = bool(cluster["is_demo"] and payload["is_demo"])
                meta = cluster["meta"]
                meta["members_total"] += 1
                meta["type_counts"][payload["type"]] = meta["type_counts"].get(payload["type"], 0) + 1
                if len(meta["members"]) < 40:
                    meta["members"].append(
                        {
                            "id": payload["id"],
                            "title": payload["title"],
                            "type": payload["type"],
                            "url": payload.get("url"),
                            "is_demo": payload["is_demo"],
                        }
                    )
                if payload["updated_at"] and (
                    not cluster["updated_at"] or payload["updated_at"] > cluster["updated_at"]
                ):
                    cluster["updated_at"] = payload["updated_at"]
            else:
                mapping[original_id] = original_id
                grouped_nodes[original_id] = dict(payload)

        grouped_edges: dict[tuple[str, str, str], dict[str, Any]] = {}
        for edge in merged_edges:
            new_from = mapping[edge["from_node_id"]]
            new_to = mapping[edge["to_node_id"]]
            if new_from == new_to and new_from.startswith("cluster:"):
                if edge["type"] != EdgeType.SAME_DOMAIN.value:
                    grouped_nodes[new_from]["meta"]["internal_edges"] += 1
                continue
            key = (new_from, new_to, edge["type"])
            if key not in grouped_edges:
                copied = dict(edge)
                copied["from_node_id"] = new_from
                copied["to_node_id"] = new_to
                copied["source"] = new_from
                copied["target"] = new_to
                grouped_edges[key] = copied
            else:
                existing = grouped_edges[key]
                existing["evidence_count"] += int(edge["evidence_count"])
                existing["edge_ids"] = list(dict.fromkeys(existing["edge_ids"] + edge["edge_ids"]))
                existing["evidence"] = (existing["evidence"] + edge["evidence"])[:20]
                if edge["confidence"] > existing["confidence"]:
                    preserve = {
                        "evidence_count": existing["evidence_count"],
                        "edge_ids": existing["edge_ids"],
                        "evidence": existing["evidence"],
                        "from_node_id": new_from,
                        "to_node_id": new_to,
                        "source": new_from,
                        "target": new_to,
                    }
                    existing.update(edge)
                    existing.update(preserve)
                if STATUS_PRIORITY.get(edge["verification_status"], 0) > STATUS_PRIORITY.get(
                    existing["verification_status"], 0
                ):
                    existing["verification_status"] = edge["verification_status"]
        final_nodes = list(grouped_nodes.values())
        final_edges = list(grouped_edges.values())

    final_edges.sort(
        key=lambda item: (
            STYLE_ORDER.get(item["style"], 9),
            -float(item["confidence"]),
            item["type"],
            item["evidence_url"],
        )
    )
    truncated_edges = len(final_edges) > settings.graph_max_edges
    final_edges = final_edges[: settings.graph_max_edges]

    degrees: dict[str, int] = defaultdict(int)
    for edge in final_edges:
        degrees[edge["from_node_id"]] += 1
        degrees[edge["to_node_id"]] += 1
    for node in final_nodes:
        node["degree"] = degrees.get(node["id"], 0)

    last_crawl: Any = None
    if workspace is not None:
        last_crawl = await session.scalar(
            select(func.max(CrawlJob.finished_at)).where(
                CrawlJob.workspace_id == workspace.id,
                CrawlJob.status == "completed",
            )
        )
    elif accessible_ids:
        last_crawl = await session.scalar(
            select(func.max(CrawlJob.finished_at)).where(
                CrawlJob.workspace_id.in_(accessible_ids),
                CrawlJob.status == "completed",
            )
        )
    else:
        last_crawl = None

    return {
        "mode": mode,
        "workspace": (
            {
                "id": workspace.id,
                "title": workspace.title,
                "is_demo": workspace.is_demo,
                "tags": workspace.tags or [],
            }
            if workspace
            else None
        ),
        "nodes": final_nodes,
        "edges": final_edges,
        "meta": {
            "generated_at": iso_utc(utcnow()),
            "matched_nodes": total_matched_nodes,
            "matched_edges": matched_edges_count,
            "shown_nodes": len(final_nodes),
            "shown_edges": len(final_edges),
            "truncated_nodes": truncated_nodes,
            "truncated_edges": truncated_edges,
            "grouped_by_domain": group,
            "limits": {"nodes": limit_nodes, "edges": settings.graph_max_edges},
            "last_crawl_finished_at": iso_utc(last_crawl),
            "coverage_statement": (
                DEMO_DISCLAIMER if workspace and workspace.is_demo else COVERAGE_STATEMENT
            ),
            "is_demo": bool(workspace.is_demo) if workspace else False,
        },
    }


@router.get("/graph")
async def get_graph(
    session: SessionDep,
    settings: SettingsDep,
    user: CurrentUserDep,
    mode: str = "global",
    workspace_id: str | None = None,
    node_types: str | None = None,
    edge_types: str | None = None,
    q: str = "",
    group: bool = False,
    include_rejected: bool = False,
    limit: int | None = Query(default=None, ge=1, le=2000),
) -> dict[str, Any]:
    return await _build_graph(
        session,
        settings,
        user,
        mode=mode,
        workspace_id=workspace_id,
        node_types_param=node_types,
        edge_types_param=edge_types,
        q=q,
        group=group,
        include_rejected=include_rejected,
        limit=limit,
    )


async def _node_summary(session: AsyncSession, node_id: str) -> dict[str, Any] | None:
    node = await session.get(Node, node_id)
    if node is None:
        return None
    return node_public(node)


@router.get("/nodes/{node_id}")
async def get_node_detail(
    node_id: str,
    session: SessionDep,
    user: CurrentUserDep,
    workspace_id: str | None = None,
) -> dict[str, Any]:
    node = await session.get(Node, node_id)
    if node is None:
        raise HTTPException(status_code=404, detail="Узел не найден")
    role: str | None = None
    workspace: Workspace | None = None
    notes: list[dict[str, Any]] = []
    collections: list[dict[str, Any]] = []
    membership: WorkspaceNode | None = None
    page: Page | None = None
    accessible_ids: list[str] = []
    if workspace_id:
        workspace, _ws_role = await require_workspace_read(
            session, workspace_id, user, not_found_detail="Узел не найден"
        )
        membership = await session.scalar(
            select(WorkspaceNode).where(
                WorkspaceNode.workspace_id == workspace_id,
                WorkspaceNode.node_id == node.id,
            )
        )
        if membership is None:
            accessible_ids = await accessible_workspace_ids(session, user, include_demo=True)
            visible_elsewhere = (
                await session.scalar(
                    select(WorkspaceNode.node_id)
                    .where(
                        WorkspaceNode.node_id == node.id,
                        WorkspaceNode.workspace_id.in_(accessible_ids),
                    )
                    .limit(1)
                )
                if accessible_ids
                else None
            )
            if visible_elsewhere is None:
                raise HTTPException(status_code=404, detail="Узел не найден")
        role = membership.role if membership else None
        page = await session.scalar(
            select(Page).where(Page.workspace_id == workspace_id, Page.node_id == node.id)
        )
        note_rows = (
            await session.scalars(
                select(Note)
                .where(Note.workspace_id == workspace_id, Note.node_id == node.id)
                .order_by(Note.updated_at.desc())
            )
        ).all()
        notes = [
            {
                "id": note.id,
                "body": note.body,
                "created_at": iso_utc(note.created_at),
                "updated_at": iso_utc(note.updated_at),
                "node_id": note.node_id,
            }
            for note in note_rows
        ]
        collection_rows = (
            await session.scalars(
                select(Collection)
                .join(CollectionItem, CollectionItem.collection_id == Collection.id)
                .where(
                    Collection.workspace_id == workspace_id,
                    CollectionItem.node_id == node.id,
                )
            )
        ).all()
        collections = [
            {"id": collection.id, "name": collection.name, "is_default": collection.is_default}
            for collection in collection_rows
        ]
    else:
        accessible_ids = await accessible_workspace_ids(session, user, include_demo=False)
        visible_anywhere = (
            await session.scalar(
                select(WorkspaceNode.node_id)
                .where(
                    WorkspaceNode.node_id == node.id,
                    WorkspaceNode.workspace_id.in_(accessible_ids),
                )
                .limit(1)
            )
            if accessible_ids
            else None
        )
        if visible_anywhere is None:
            raise HTTPException(status_code=404, detail="Узел не найден")

    page_payload = page_public(page) if page is not None else None
    public_node = node_public(
        node,
        ws_node=membership,
        page=page,
        local=bool(workspace_id),
    )

    if workspace_id:
        # Strictly the selected workspace: legacy sources without an owner are
        # not borrowed into a research.
        source_stmt = (
            select(Source)
            .where(Source.node_id == node.id, Source.workspace_id == workspace_id)
            .order_by(Source.retrieved_at.desc())
        )
        sources_rows = (await session.scalars(source_stmt)).all()
    else:
        # Global mode carries only global identity/provenance; workspace-local
        # sources (and NULL-workspace legacy rows) are never exposed there.
        sources_rows = []
    sources = [
        {
            "id": source.id,
            "workspace_id": source.workspace_id,
            "kind": source.kind,
            "url": source.url,
            "title": source.title,
            "status": source.status,
            "http_status": source.http_status,
            "content_type": source.content_type,
            "retrieved_at": iso_utc(source.retrieved_at),
            "meta": source.meta or {},
        }
        for source in sources_rows
    ]

    if workspace_id and workspace is not None:
        # Local dossier must not reveal names/ids of other researches. The
        # global atlas policy is the only place where cross-research membership
        # context is shown.
        memberships = (
            [
                {
                    "workspace_id": workspace.id,
                    "title": workspace.title,
                    "role": membership.role,
                    "is_demo": workspace.is_demo,
                }
            ]
            if membership is not None
            else []
        )
    else:
        membership_rows = (
            await session.execute(
                select(WorkspaceNode, Workspace)
                .join(Workspace, Workspace.id == WorkspaceNode.workspace_id)
                .where(
                    WorkspaceNode.node_id == node.id,
                    Workspace.id.in_(accessible_ids),
                )
                .order_by(Workspace.is_demo.asc(), Workspace.title.asc())
            )
        ).all()
        memberships = [
            {
                "workspace_id": ws.id,
                "title": ws.title,
                "role": member.role,
                "is_demo": ws.is_demo,
            }
            for member, ws in membership_rows
        ]

    edge_stmt = select(Edge).where(or_(Edge.from_node_id == node.id, Edge.to_node_id == node.id))
    if workspace_id:
        edge_stmt = edge_stmt.where(Edge.workspace_id == workspace_id)
    else:
        edge_stmt = edge_stmt.where(Edge.workspace_id.in_(accessible_ids))
    edges_raw = (await session.scalars(edge_stmt)).all()
    other_ids = {
        (edge.to_node_id if edge.from_node_id == node.id else edge.from_node_id) for edge in edges_raw
    }
    other_nodes: dict[str, Node] = {}
    other_contexts: dict[str, tuple[WorkspaceNode | None, Page | None]] = {}
    if other_ids:
        rows = (await session.scalars(select(Node).where(Node.id.in_(other_ids)))).all()
        other_nodes = {item.id: item for item in rows}
        if workspace_id:
            other_contexts = await load_node_contexts(session, workspace_id, list(other_ids))
    edge_list: list[dict[str, Any]] = []
    for edge in edges_raw:
        other_id = edge.to_node_id if edge.from_node_id == node.id else edge.from_node_id
        other = other_nodes.get(other_id)
        payload = edge_public(edge)
        payload["direction"] = "outgoing" if edge.from_node_id == node.id else "incoming"
        if other is not None:
            other_ws, other_page = other_contexts.get(other_id, (None, None))
            other_public = node_public(
                other,
                ws_node=other_ws,
                page=other_page,
                local=bool(workspace_id),
            )
            payload["other_node"] = {
                "id": other.id,
                "title": other_public["title"],
                "type": other.type,
                "url": other.url,
                "is_demo": other.is_demo,
                "verification_status": other_public["verification_status"],
            }
        else:
            payload["other_node"] = None
        edge_list.append(payload)
    edge_list.sort(
        key=lambda item: (
            STYLE_ORDER.get(item["style"], 9),
            (item["other_node"] or {}).get("title", "").casefold(),
        )
    )
    edge_list = edge_list[:300]

    return {
        "node": public_node,
        "role": role,
        "workspace": (
            {"id": workspace.id, "title": workspace.title, "is_demo": workspace.is_demo}
            if workspace
            else None
        ),
        "page": page_payload,
        "sources": sources,
        "notes": notes,
        "memberships": memberships,
        "collections": collections,
        "edges": edge_list,
    }


def _require_edge_workspace(workspace_id: str | None) -> str:
    """Edge detail/review endpoints are workspace-scoped.

    Missing context is rejected before any lookup so an unknown edge id is not
    distinguished from a real one by status code. Legacy rows with NULL
    workspace_id have no research context and are never exposed by these
    endpoints (the global graph also excludes them).
    """
    scope = (workspace_id or "").strip()
    if not scope:
        raise HTTPException(status_code=422, detail="Для связи нужен workspace_id")
    return scope


async def _load_scoped_edge(session: AsyncSession, edge_id: str, workspace_id: str) -> Edge:
    edge = await session.scalar(
        select(Edge).where(
            Edge.id == edge_id,
            Edge.workspace_id == workspace_id,
        )
    )
    if edge is None:
        raise HTTPException(status_code=404, detail="Связь не найдена")
    return edge


@router.get("/edges/{edge_id}")
async def get_edge_detail(
    edge_id: str,
    session: SessionDep,
    user: CurrentUserDep,
    workspace_id: str | None = None,
) -> dict[str, Any]:
    scope_id = _require_edge_workspace(workspace_id)
    workspace, _role = await require_resource_workspace(
        session,
        scope_id,
        user,
        not_found_detail="Связь не найдена",
        permission="read",
    )
    edge = await _load_scoped_edge(session, edge_id, scope_id)
    from_node = await session.get(Node, edge.from_node_id)
    to_node = await session.get(Node, edge.to_node_id)
    if from_node is None or to_node is None:
        raise HTTPException(status_code=404, detail="Один из узлов связи не найден")
    evidence_rows = (
        await session.scalars(
            select(Edge)
            .where(
                Edge.workspace_id == scope_id,
                Edge.from_node_id == edge.from_node_id,
                Edge.to_node_id == edge.to_node_id,
                Edge.type == edge.type,
            )
            .order_by(Edge.discovered_at.asc())
        )
    ).all()
    from_ws, from_page = await get_node_context(session, scope_id, from_node.id)
    to_ws, to_page = await get_node_context(session, scope_id, to_node.id)
    from_public = node_public(from_node, ws_node=from_ws, page=from_page, local=True)
    to_public = node_public(to_node, ws_node=to_ws, page=to_page, local=True)
    review_rows = (
        await session.scalars(
            select(EdgeReviewEvent)
            .where(
                EdgeReviewEvent.edge_id == edge.id,
                EdgeReviewEvent.workspace_id == scope_id,
            )
            .order_by(EdgeReviewEvent.created_at.asc(), EdgeReviewEvent.id.asc())
        )
    ).all()
    from ..services.review import review_event_public

    return {
        "edge": edge_public(edge),
        "from": from_public,
        "to": to_public,
        "workspace": {"id": workspace.id, "title": workspace.title, "is_demo": workspace.is_demo},
        "evidence": [
            {
                "edge_id": item.id,
                "evidence_url": item.evidence_url,
                "evidence_snippet": item.evidence_snippet,
                "detection_method": item.detection_method,
                "confidence": item.confidence,
                "verification_status": item.verification_status,
                "discovered_at": iso_utc(item.discovered_at),
            }
            for item in evidence_rows
        ],
        "review_events": [review_event_public(item) for item in review_rows],
    }


@router.patch("/edges/{edge_id}")
async def update_edge(
    edge_id: str,
    body: EdgeUpdate,
    session: SessionDep,
    user: CurrentUserDep,
    workspace_id: str | None = None,
) -> dict[str, Any]:
    scope_id = _require_edge_workspace(workspace_id)
    await lock_workspace_for_authorization(session, scope_id, fresh_transaction=True)
    workspace, _role = await require_resource_workspace(
        session,
        scope_id,
        user,
        not_found_detail="Связь не найдена",
        permission="write",
        demo_blocked=True,
        demo_detail="Демо-исследование доступно только для просмотра. Создайте новое исследование.",
    )
    edge = await _load_scoped_edge(session, edge_id, scope_id)
    from ..services.review import apply_edge_review

    apply_edge_review(
        session,
        edge,
        new_status=body.verification_status,
        comment=body.note,
        action_type="status_change",
    )
    workspace.updated_at = utcnow()
    await session.commit()
    await session.refresh(edge)
    return edge_public(edge)


@router.get("/edges/{edge_id}/review-history")
async def get_edge_review_history(
    edge_id: str,
    session: SessionDep,
    user: CurrentUserDep,
    workspace_id: str | None = None,
) -> dict[str, Any]:
    scope_id = _require_edge_workspace(workspace_id)
    await require_resource_workspace(
        session,
        scope_id,
        user,
        not_found_detail="Связь не найдена",
        permission="read",
    )
    edge = await _load_scoped_edge(session, edge_id, scope_id)
    rows = (
        await session.scalars(
            select(EdgeReviewEvent)
            .where(
                EdgeReviewEvent.edge_id == edge.id,
                EdgeReviewEvent.workspace_id == scope_id,
            )
            .order_by(EdgeReviewEvent.created_at.asc(), EdgeReviewEvent.id.asc())
        )
    ).all()
    from ..services.review import review_event_public

    return {
        "edge_id": edge.id,
        "workspace_id": scope_id,
        "events": [review_event_public(item) for item in rows],
    }
