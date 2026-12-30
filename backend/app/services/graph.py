"""Graph persistence primitives with provenance-preserving edge upserts."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ..enums import (
    EdgeType,
    NodeType,
    SourceKind,
    VerificationStatus,
    WorkspaceNodeRole,
)
from ..models import Edge, Node, Page, Source, WorkspaceNode, utcnow
from .metrics import metrics
from .urls import InvalidURL, normalize_url, site_domain

EDGE_STYLE_BY_TYPE: dict[str, str] = {
    EdgeType.LINKS_TO.value: "link",
    EdgeType.SAME_DOMAIN.value: "structural",
    EdgeType.MENTIONS.value: "semantic",
    EdgeType.ABOUT.value: "semantic",
    EdgeType.AUTHORED_BY.value: "semantic",
    EdgeType.REFERENCES.value: "semantic",
    EdgeType.RELATED_TO.value: "semantic",
    EdgeType.HYPOTHESIS.value: "hypothesis",
}

REAL_LINK_TYPES = {EdgeType.LINKS_TO.value}
SEMANTIC_TYPES = {
    EdgeType.MENTIONS.value,
    EdgeType.ABOUT.value,
    EdgeType.AUTHORED_BY.value,
    EdgeType.REFERENCES.value,
    EdgeType.RELATED_TO.value,
    EdgeType.HYPOTHESIS.value,
}


def edge_style(edge_type: str) -> str:
    return EDGE_STYLE_BY_TYPE.get(edge_type, "semantic")


def iso_utc(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.replace(microsecond=0).isoformat() + "Z"


def _local_node_meta(ws_node: WorkspaceNode | None, page: Page | None) -> dict[str, Any]:
    meta = dict(ws_node.meta or {}) if ws_node is not None else {}
    if page is not None:
        meta.update(page.meta or {})
        meta["crawled"] = True
        meta["last_fetched_at"] = iso_utc(page.fetched_at)
        if page.http_status is not None:
            meta["http_status"] = page.http_status
        if page.language:
            meta["language"] = page.language
        if page.canonical_url:
            meta["canonical_url"] = page.canonical_url
        meta["availability_status"] = page.availability_status
        meta["freshness_status"] = page.freshness_status
    return meta


def node_public(
    node: Node,
    *,
    ws_node: WorkspaceNode | None = None,
    page: Page | None = None,
    local: bool = False,
    degree: int | None = None,
) -> dict[str, Any]:
    """Serialize a global node using only the selected workspace context.

    In local mode the display fields come from WorkspaceNode/Page rows of that
    workspace (or neutral identity fields when none exist). Global mode never
    overlays workspace-local data: it exposes only the global identity fields.
    """
    if local:
        title: str | None = None
        if page is not None and page.title:
            title = page.title
        elif ws_node is not None and ws_node.title:
            title = ws_node.title
        elif page is not None:
            title = page.requested_url or page.final_url
        if not title:
            title = node.title
        if page is not None and page.description is not None:
            description: str | None = page.description
        elif ws_node is not None and ws_node.description is not None:
            description = ws_node.description
        else:
            description = None
        source_id = (page.source_id if page is not None and page.source_id else None) or (
            ws_node.source_id if ws_node is not None else None
        )
        confidence = (
            ws_node.confidence
            if ws_node is not None and ws_node.confidence is not None
            else (1.0 if page is not None else node.confidence)
        )
        if ws_node is not None and ws_node.verification_status:
            verification_status = ws_node.verification_status
        else:
            verification_status = "confirmed" if page is not None else node.verification_status
        meta = _local_node_meta(ws_node, page)
        availability_status = page.availability_status if page is not None else None
        freshness_status = page.freshness_status if page is not None else None
        updated_at = (
            page.fetched_at
            if page is not None and page.fetched_at is not None
            else (ws_node.updated_at if ws_node is not None and ws_node.updated_at else node.updated_at)
        )
    else:
        title = node.title
        description = node.description
        source_id = None
        confidence = node.confidence
        verification_status = node.verification_status
        meta = dict(node.meta or {})
        updated_at = node.updated_at
        availability_status = None
        freshness_status = None
    return {
        "id": node.id,
        "type": node.type,
        "canonical_key": node.canonical_key,
        "title": title,
        "url": node.url,
        "domain": node.domain,
        "description": description,
        "source_id": source_id,
        "confidence": confidence,
        "verification_status": verification_status,
        "is_demo": node.is_demo,
        "meta": meta,
        "availability_status": availability_status,
        "freshness_status": freshness_status,
        "discovered_at": iso_utc(node.discovered_at),
        "updated_at": iso_utc(updated_at),
        "degree": degree,
    }


def page_public(page: Page) -> dict[str, Any]:
    return {
        "requested_url": page.requested_url,
        "final_url": page.final_url,
        "canonical_url": page.canonical_url,
        "http_status": page.http_status,
        "content_type": page.content_type,
        "title": page.title,
        "description": page.description,
        "language": page.language,
        "text_excerpt": (page.text_excerpt or "")[:4000],
        "word_count": page.word_count,
        "outlinks_count": page.outlinks_count,
        "fetched_at": iso_utc(page.fetched_at),
        "meta": page.meta or {},
        "availability_status": page.availability_status,
        "freshness_status": page.freshness_status,
        "availability_checked_at": iso_utc(page.availability_checked_at),
        "last_success_at": iso_utc(page.last_success_at),
        "last_error_code": page.last_error_code,
    }


async def get_node_context(
    session: AsyncSession, workspace_id: str, node_id: str
) -> tuple[WorkspaceNode | None, Page | None]:
    ws_node = await session.scalar(
        select(WorkspaceNode).where(
            WorkspaceNode.workspace_id == workspace_id,
            WorkspaceNode.node_id == node_id,
        )
    )
    page = await session.scalar(
        select(Page).where(Page.workspace_id == workspace_id, Page.node_id == node_id)
    )
    return ws_node, page


async def load_node_contexts(
    session: AsyncSession, workspace_id: str, node_ids: list[str]
) -> dict[str, tuple[WorkspaceNode | None, Page | None]]:
    """Batch-load memberships and pages for one workspace only."""
    if not node_ids:
        return {}
    unique_ids = list(dict.fromkeys(node_ids))
    ws_rows = (
        await session.scalars(
            select(WorkspaceNode).where(
                WorkspaceNode.workspace_id == workspace_id,
                WorkspaceNode.node_id.in_(unique_ids),
            )
        )
    ).all()
    page_rows = (
        await session.scalars(
            select(Page).where(
                Page.workspace_id == workspace_id,
                Page.node_id.in_(unique_ids),
            )
        )
    ).all()
    ws_map = {row.node_id: row for row in ws_rows}
    page_map = {row.node_id: row for row in page_rows}
    return {node_id: (ws_map.get(node_id), page_map.get(node_id)) for node_id in unique_ids}


def edge_public(edge: Edge) -> dict[str, Any]:
    return {
        "id": edge.id,
        "source": edge.from_node_id,
        "target": edge.to_node_id,
        "from_node_id": edge.from_node_id,
        "to_node_id": edge.to_node_id,
        "type": edge.type,
        "style": edge_style(edge.type),
        "is_real_link": edge.type in REAL_LINK_TYPES,
        "evidence_url": edge.evidence_url,
        "evidence_snippet": edge.evidence_snippet,
        "detection_method": edge.detection_method,
        "discovered_at": iso_utc(edge.discovered_at),
        "confidence": edge.confidence,
        "verification_status": edge.verification_status,
        "workspace_id": edge.workspace_id,
        "is_demo": bool((edge.meta or {}).get("demo")),
        "meta": edge.meta or {},
    }


async def ensure_node(
    session: AsyncSession,
    *,
    type: NodeType | str,
    canonical_key: str,
    title: str,
    url: str | None = None,
    domain: str | None = None,
    description: str | None = None,
    source_id: str | None = None,
    confidence: float = 1.0,
    verification_status: VerificationStatus | str = VerificationStatus.CONFIRMED,
    is_demo: bool = False,
    meta: dict[str, Any] | None = None,
) -> tuple[Node, bool]:
    """Fetch a node by canonical key or insert a neutral global identity.

    Workspace-specific presentation fields belong to WorkspaceNode/Page and are
    deliberately ignored for newly created global nodes. Existing nodes are
    never mutated here, so one research cannot overwrite another's context.
    """
    existing = await session.scalar(select(Node).where(Node.canonical_key == canonical_key))
    if existing is not None:
        return existing, False

    node_type = NodeType(type).value
    status = VerificationStatus(verification_status).value
    if node_type == NodeType.PAGE.value:
        # A PAGE's global label is its URL; title/description/status are local.
        node_title = (url or canonical_key)[:500]
        node_status = VerificationStatus.UNVERIFIED.value
        node_confidence = 0.6
    else:
        node_title = (title or canonical_key)[:500]
        node_status = status
        node_confidence = confidence
    node = Node(
        type=node_type,
        canonical_key=canonical_key,
        url=url,
        domain=domain,
        title=node_title,
        description=None,
        source_id=None,
        confidence=node_confidence,
        verification_status=node_status,
        is_demo=is_demo,
        meta={"demo": True} if is_demo else {},
    )
    try:
        async with session.begin_nested():
            session.add(node)
            await session.flush()
    except IntegrityError:
        existing = await session.scalar(select(Node).where(Node.canonical_key == canonical_key))
        if existing is None:
            raise
        return existing, False
    metrics.inc("nodes_created_total")
    return node, True


async def ensure_workspace_node(
    session: AsyncSession,
    workspace_id: str,
    node_id: str,
    *,
    role: WorkspaceNodeRole | str = WorkspaceNodeRole.DISCOVERED,
    tags: list[str] | None = None,
    meta: dict[str, Any] | None = None,
    title: str | None = None,
    description: str | None = None,
    source_id: str | None = None,
    confidence: float | None = None,
    verification_status: VerificationStatus | str | None = None,
    update_context: bool = False,
    replace_context: bool = False,
    updated_at: datetime | None = None,
) -> tuple[WorkspaceNode, bool]:
    existing = await session.scalar(
        select(WorkspaceNode).where(
            WorkspaceNode.workspace_id == workspace_id,
            WorkspaceNode.node_id == node_id,
        )
    )
    if existing is not None:
        if update_context:
            if replace_context:
                existing.title = title[:500] if title else None
                existing.description = description
                existing.source_id = source_id
                existing.confidence = confidence
                existing.verification_status = (
                    VerificationStatus(verification_status).value if verification_status else None
                )
            else:
                if title is not None:
                    existing.title = title[:500]
                if description is not None:
                    existing.description = description
                if source_id is not None:
                    existing.source_id = source_id
                if confidence is not None:
                    existing.confidence = confidence
                if verification_status is not None:
                    existing.verification_status = VerificationStatus(verification_status).value
            if meta is not None:
                merged = dict(existing.meta or {})
                merged.update(meta)
                existing.meta = merged
            existing.updated_at = updated_at or utcnow()
        return existing, False
    role_value = WorkspaceNodeRole(role).value
    status_value = VerificationStatus(verification_status).value if verification_status else None
    now = updated_at or utcnow()
    link = WorkspaceNode(
        workspace_id=workspace_id,
        node_id=node_id,
        role=role_value,
        title=title[:500] if title else None,
        description=description,
        source_id=source_id,
        confidence=confidence,
        verification_status=status_value,
        tags=tags or [],
        meta=meta or {},
        added_at=now,
        updated_at=now,
    )
    try:
        async with session.begin_nested():
            session.add(link)
            await session.flush()
    except IntegrityError:
        existing = await session.scalar(
            select(WorkspaceNode).where(
                WorkspaceNode.workspace_id == workspace_id,
                WorkspaceNode.node_id == node_id,
            )
        )
        if existing is None:
            raise
        return existing, False
    return link, True


async def ensure_source(
    session: AsyncSession,
    *,
    workspace_id: str | None,
    node_id: str | None,
    kind: SourceKind | str,
    url: str,
    title: str | None = None,
    status: str = "retrieved",
    http_status: int | None = None,
    content_type: str | None = None,
    meta: dict[str, Any] | None = None,
) -> Source:
    kind_value = SourceKind(kind).value
    stmt = select(Source).where(
        Source.workspace_id == workspace_id,
        Source.node_id == node_id,
        Source.kind == kind_value,
    )
    existing = await session.scalar(stmt)
    if existing is not None:
        existing.url = url[:2048]
        existing.title = (title or existing.title or url)[:500]
        existing.status = status
        existing.http_status = http_status
        existing.content_type = content_type
        existing.retrieved_at = utcnow()
        if meta is not None:
            merged = dict(existing.meta or {})
            merged.update(meta)
            existing.meta = merged
        return existing
    source = Source(
        workspace_id=workspace_id,
        node_id=node_id,
        kind=kind_value,
        url=url[:2048],
        title=(title or url)[:500],
        status=status,
        http_status=http_status,
        content_type=content_type,
        meta=meta or {},
    )
    session.add(source)
    await session.flush()
    return source


async def ensure_edge(
    session: AsyncSession,
    *,
    workspace_id: str | None,
    from_node_id: str,
    to_node_id: str,
    type: EdgeType | str,
    evidence_url: str,
    evidence_snippet: str | None = None,
    detection_method: str,
    confidence: float = 1.0,
    verification_status: VerificationStatus | str = VerificationStatus.CONFIRMED,
    meta: dict[str, Any] | None = None,
) -> tuple[Edge, bool]:
    """Create an edge or return the existing one with the same evidence identity."""
    edge_type = EdgeType(type).value
    existing = await session.scalar(
        select(Edge).where(
            Edge.workspace_id == workspace_id,
            Edge.from_node_id == from_node_id,
            Edge.to_node_id == to_node_id,
            Edge.type == edge_type,
            Edge.evidence_url == evidence_url[:2200],
        )
    )
    if existing is not None:
        if evidence_snippet and not existing.evidence_snippet:
            existing.evidence_snippet = evidence_snippet
        return existing, False
    edge = Edge(
        workspace_id=workspace_id,
        from_node_id=from_node_id,
        to_node_id=to_node_id,
        type=edge_type,
        evidence_url=evidence_url[:2200],
        evidence_snippet=evidence_snippet[:1000] if evidence_snippet else None,
        detection_method=detection_method,
        confidence=max(0.0, min(1.0, confidence)),
        verification_status=VerificationStatus(verification_status).value,
        meta=meta or {},
    )
    try:
        async with session.begin_nested():
            session.add(edge)
            await session.flush()
    except IntegrityError:
        existing = await session.scalar(
            select(Edge).where(
                Edge.workspace_id == workspace_id,
                Edge.from_node_id == from_node_id,
                Edge.to_node_id == to_node_id,
                Edge.type == edge_type,
                Edge.evidence_url == evidence_url[:2200],
            )
        )
        if existing is None:
            raise
        return existing, False
    metrics.inc("edges_created_total")
    return edge, True


async def ensure_domain_node(
    session: AsyncSession,
    workspace_id: str,
    site: str,
    *,
    is_demo: bool = False,
) -> tuple[Node, bool]:
    site_value = site.strip().lower()
    url: str | None = None
    if "." in site_value:
        url = f"https://{site_value}/"
        try:
            normalize_url(url)
        except InvalidURL:
            url = None
    node, created = await ensure_node(
        session,
        type=NodeType.DOMAIN,
        canonical_key=f"domain:{site_value}",
        title=site_value,
        url=url,
        domain=site_value,
        description=f"Домен {site_value}",
        confidence=1.0,
        verification_status=VerificationStatus.CONFIRMED,
        is_demo=is_demo,
        meta={"kind": "domain_node"},
    )
    ws_node, ws_created = await ensure_workspace_node(session, workspace_id, node.id)
    if ws_created:
        ws_node.title = site_value[:500]
        ws_node.description = f"Домен {site_value}"
        ws_node.confidence = 1.0
        ws_node.verification_status = VerificationStatus.CONFIRMED.value
        ws_node.meta = {**(ws_node.meta or {}), "kind": "domain_node"}
        ws_node.updated_at = utcnow()
    else:
        if ws_node.title is None:
            ws_node.title = site_value[:500]
        if ws_node.description is None:
            ws_node.description = f"Домен {site_value}"
        if ws_node.confidence is None:
            ws_node.confidence = 1.0
        if ws_node.verification_status is None:
            ws_node.verification_status = VerificationStatus.CONFIRMED.value
    return node, created


async def link_page_to_domain(
    session: AsyncSession,
    workspace_id: str,
    page_node: Node,
    site: str,
    *,
    evidence_url: str,
    is_demo: bool = False,
) -> tuple[Node, bool]:
    domain_node, created = await ensure_domain_node(session, workspace_id, site, is_demo=is_demo)
    await ensure_edge(
        session,
        workspace_id=workspace_id,
        from_node_id=page_node.id,
        to_node_id=domain_node.id,
        type=EdgeType.SAME_DOMAIN,
        evidence_url=evidence_url,
        evidence_snippet=f"Домен страницы: {site}",
        detection_method="structural",
        confidence=1.0,
        verification_status=VerificationStatus.CONFIRMED,
    )
    return domain_node, created


async def workspace_stats(session: AsyncSession, workspace_id: str) -> dict[str, int]:
    nodes_count = await session.scalar(
        select(func.count()).select_from(WorkspaceNode).where(WorkspaceNode.workspace_id == workspace_id)
    )
    edges_count = await session.scalar(
        select(func.count()).select_from(Edge).where(Edge.workspace_id == workspace_id)
    )
    sources_count = await session.scalar(
        select(func.count()).select_from(Source).where(Source.workspace_id == workspace_id)
    )
    from ..models import Collection, CrawlJob, Note

    jobs_count = await session.scalar(
        select(func.count()).select_from(CrawlJob).where(CrawlJob.workspace_id == workspace_id)
    )
    notes_count = await session.scalar(
        select(func.count()).select_from(Note).where(Note.workspace_id == workspace_id)
    )
    collections_count = await session.scalar(
        select(func.count()).select_from(Collection).where(Collection.workspace_id == workspace_id)
    )
    return {
        "nodes": int(nodes_count or 0),
        "edges": int(edges_count or 0),
        "sources": int(sources_count or 0),
        "jobs": int(jobs_count or 0),
        "notes": int(notes_count or 0),
        "collections": int(collections_count or 0),
    }


def safe_site(host_or_url: str) -> str | None:
    try:
        return site_domain(host_or_url) or None
    except InvalidURL:
        return None
