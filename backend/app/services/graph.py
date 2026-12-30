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
from ..models import Edge, Node, Source, WorkspaceNode, utcnow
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


def node_public(node: Node, *, degree: int | None = None) -> dict[str, Any]:
    return {
        "id": node.id,
        "type": node.type,
        "canonical_key": node.canonical_key,
        "title": node.title,
        "url": node.url,
        "domain": node.domain,
        "description": node.description,
        "source_id": node.source_id,
        "confidence": node.confidence,
        "verification_status": node.verification_status,
        "is_demo": node.is_demo,
        "meta": node.meta or {},
        "discovered_at": iso_utc(node.discovered_at),
        "updated_at": iso_utc(node.updated_at),
        "degree": degree,
    }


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
    """Fetch a node by canonical key or insert it. Returns (node, created)."""
    existing = await session.scalar(select(Node).where(Node.canonical_key == canonical_key))
    if existing is not None:
        return existing, False

    node_type = NodeType(type).value
    status = VerificationStatus(verification_status).value
    node = Node(
        type=node_type,
        canonical_key=canonical_key,
        url=url,
        domain=domain,
        title=(title or canonical_key)[:500],
        description=description,
        source_id=source_id,
        confidence=confidence,
        verification_status=status,
        is_demo=is_demo,
        meta=meta or {},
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
    return node, True


async def ensure_workspace_node(
    session: AsyncSession,
    workspace_id: str,
    node_id: str,
    *,
    role: WorkspaceNodeRole | str = WorkspaceNodeRole.DISCOVERED,
    tags: list[str] | None = None,
    meta: dict[str, Any] | None = None,
) -> tuple[WorkspaceNode, bool]:
    existing = await session.scalar(
        select(WorkspaceNode).where(
            WorkspaceNode.workspace_id == workspace_id,
            WorkspaceNode.node_id == node_id,
        )
    )
    if existing is not None:
        return existing, False
    link = WorkspaceNode(
        workspace_id=workspace_id,
        node_id=node_id,
        role=WorkspaceNodeRole(role).value,
        tags=tags or [],
        meta=meta or {},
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
        verification_status=VerificationStatus.CONFIRMED,
        is_demo=is_demo,
        meta={"kind": "domain_node"},
    )
    await ensure_workspace_node(session, workspace_id, node.id)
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
