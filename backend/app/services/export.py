"""Workspace export as portable JSON or Markdown research report."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..enums import EdgeType
from ..models import (
    Collection,
    CollectionItem,
    CrawlJob,
    Edge,
    Node,
    Note,
    Page,
    Source,
    Workspace,
    WorkspaceNode,
    utcnow,
)
from .graph import edge_style, iso_utc, node_public, page_public

COVERAGE_STATEMENT = (
    "Экспорт содержит только данные, сохранённые в этом исследовании. "
    "Он не является полным покрытием интернета и отражает состояние на момент выгрузки."
)

_TYPE_TITLES_RU = {
    "DOMAIN": "Домены",
    "WEBSITE": "Сайты",
    "PAGE": "Страницы",
    "PROJECT": "Проекты",
    "ORGANIZATION": "Организации",
    "COMMUNITY": "Сообщества",
    "TOPIC": "Темы",
    "PERSON": "Персоны",
}


async def build_export(session: AsyncSession, workspace_id: str) -> dict[str, Any]:
    workspace = await session.get(Workspace, workspace_id)
    if workspace is None:
        raise LookupError("workspace_not_found")

    node_rows = (
        await session.execute(
            select(Node, WorkspaceNode)
            .join(WorkspaceNode, WorkspaceNode.node_id == Node.id)
            .where(WorkspaceNode.workspace_id == workspace_id)
        )
    ).all()
    page_rows = (await session.scalars(select(Page).where(Page.workspace_id == workspace_id))).all()
    pages_map = {page.node_id: page for page in page_rows}
    nodes: list[dict[str, Any]] = []
    node_titles: dict[str, str] = {}
    for node, membership in node_rows:
        page = pages_map.get(node.id)
        payload = node_public(node, ws_node=membership, page=page, local=True)
        payload["role"] = membership.role
        payload["tags"] = membership.tags or []
        if page is not None:
            payload["page"] = page_public(page)
        nodes.append(payload)
        node_titles[node.id] = payload["title"]
    nodes.sort(key=lambda item: (str(item["type"]), str(item["title"]).casefold(), item["id"]))

    edge_rows = (
        await session.scalars(
            select(Edge)
            .where(Edge.workspace_id == workspace_id)
            .order_by(Edge.type.asc(), Edge.discovered_at.asc())
        )
    ).all()
    edges = []
    for edge in edge_rows:
        edges.append(
            {
                "id": edge.id,
                "from_node_id": edge.from_node_id,
                "from_title": node_titles.get(edge.from_node_id, edge.from_node_id),
                "to_node_id": edge.to_node_id,
                "to_title": node_titles.get(edge.to_node_id, edge.to_node_id),
                "type": edge.type,
                "style": edge_style(edge.type),
                "is_real_link": edge.type == EdgeType.LINKS_TO.value,
                "evidence_url": edge.evidence_url,
                "evidence_snippet": edge.evidence_snippet,
                "detection_method": edge.detection_method,
                "discovered_at": iso_utc(edge.discovered_at),
                "confidence": edge.confidence,
                "verification_status": edge.verification_status,
                "is_demo": bool((edge.meta or {}).get("demo")),
                "meta": edge.meta or {},
            }
        )

    note_rows = (
        await session.scalars(
            select(Note).where(Note.workspace_id == workspace_id).order_by(Note.updated_at.desc())
        )
    ).all()
    notes = [
        {
            "id": note.id,
            "node_id": note.node_id,
            "node_title": node_titles.get(note.node_id) if note.node_id else None,
            "body": note.body,
            "created_at": iso_utc(note.created_at),
            "updated_at": iso_utc(note.updated_at),
        }
        for note in note_rows
    ]

    collection_rows = (
        await session.scalars(
            select(Collection).where(Collection.workspace_id == workspace_id).order_by(Collection.name.asc())
        )
    ).all()
    collections: list[dict[str, Any]] = []
    for collection in collection_rows:
        item_rows = (
            await session.execute(
                select(CollectionItem, Node)
                .join(Node, Node.id == CollectionItem.node_id)
                .join(
                    WorkspaceNode,
                    and_(
                        WorkspaceNode.node_id == CollectionItem.node_id,
                        WorkspaceNode.workspace_id == workspace_id,
                    ),
                )
                .where(CollectionItem.collection_id == collection.id)
                .order_by(CollectionItem.added_at.asc())
            )
        ).all()
        collections.append(
            {
                "id": collection.id,
                "name": collection.name,
                "description": collection.description,
                "is_default": collection.is_default,
                "items": [
                    {
                        "node_id": item.node_id,
                        "node_title": node_titles.get(node.id, node.url or node.id),
                        "node_url": node.url,
                        "note": item.note,
                        "added_at": iso_utc(item.added_at),
                    }
                    for item, node in item_rows
                ],
            }
        )

    source_rows = (
        await session.scalars(
            select(Source).where(Source.workspace_id == workspace_id).order_by(Source.retrieved_at.desc())
        )
    ).all()
    sources = [
        {
            "id": source.id,
            "node_id": source.node_id,
            "kind": source.kind,
            "url": source.url,
            "title": source.title,
            "status": source.status,
            "http_status": source.http_status,
            "content_type": source.content_type,
            "retrieved_at": iso_utc(source.retrieved_at),
        }
        for source in source_rows
    ]

    jobs = (
        await session.scalars(
            select(CrawlJob)
            .where(CrawlJob.workspace_id == workspace_id)
            .order_by(CrawlJob.created_at.desc())
            .limit(10)
        )
    ).all()
    job_summaries = [
        {
            "id": job.id,
            "root_url": job.root_url,
            "status": job.status,
            "pages_fetched": job.pages_fetched,
            "pages_failed": job.pages_failed,
            "pages_skipped": job.pages_skipped,
            "max_depth": job.max_depth,
            "max_pages": job.max_pages,
            "max_pages_per_domain": job.max_pages_per_domain,
            "created_at": iso_utc(job.created_at),
            "finished_at": iso_utc(job.finished_at),
        }
        for job in jobs
    ]

    return {
        "format": "deep-web-atlas-export/1",
        "exported_at": iso_utc(utcnow()),
        "workspace": {
            "id": workspace.id,
            "title": workspace.title,
            "query": workspace.query,
            "description": workspace.description,
            "seed_url": workspace.seed_url,
            "tags": workspace.tags or [],
            "is_demo": workspace.is_demo,
            "created_at": iso_utc(workspace.created_at),
            "updated_at": iso_utc(workspace.updated_at),
        },
        "coverage": {
            "statement": COVERAGE_STATEMENT,
            "is_demo": workspace.is_demo,
            "counts": {
                "nodes": len(nodes),
                "edges": len(edges),
                "sources": len(sources),
                "notes": len(notes),
                "collections": len(collections),
                "crawl_jobs": len(job_summaries),
            },
        },
        "nodes": nodes,
        "edges": edges,
        "notes": notes,
        "collections": collections,
        "sources": sources,
        "crawl_jobs": job_summaries,
    }


def _md_escape(value: Any) -> str:
    return str(value or "").replace("|", "\\|").replace("\n", " ")


def export_to_markdown(payload: dict[str, Any]) -> str:
    workspace = payload["workspace"]
    counts = payload["coverage"]["counts"]
    lines: list[str] = [f"# {workspace['title']}", ""]
    lines.append(f"- **ID исследования:** `{workspace['id']}`")
    if workspace.get("query"):
        lines.append(f"- **Запрос:** {workspace['query']}")
    if workspace.get("seed_url"):
        lines.append(f"- **Стартовый URL:** {workspace['seed_url']}")
    lines.append(f"- **Выгружено (UTC):** {payload['exported_at']}")
    lines.append(
        f"- **Объём:** узлов — {counts['nodes']}, связей — {counts['edges']}, "
        f"источников — {counts['sources']}, заметок — {counts['notes']}"
    )
    lines.append("")
    if workspace.get("is_demo"):
        lines.append(
            "> **ДЕМО-ДАННЫЕ.** Это синтетический демонстрационный набор на доменах `.example`; "
            "он не описывает реальные сайты, людей или организации."
        )
        lines.append("")
    lines.append(f"> **Границы покрытия.** {payload['coverage']['statement']}")
    lines.append("")
    if workspace.get("description"):
        lines += ["## Описание", "", workspace["description"], ""]

    lines += ["## Узлы", ""]
    by_type: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for node in payload["nodes"]:
        by_type[node["type"]].append(node)
    for node_type in _TYPE_TITLES_RU:
        group = by_type.get(node_type)
        if not group:
            continue
        lines.append(f"### {_TYPE_TITLES_RU[node_type]} ({len(group)})")
        lines.append("")
        for node in group:
            title = node["title"]
            if node.get("url"):
                lines.append(
                    f"- **{title}** — <{node['url']}> · `{node['verification_status']}` · роль: {node.get('role', '—')}"
                )
            else:
                lines.append(
                    f"- **{title}** · `{node['verification_status']}` · роль: {node.get('role', '—')}"
                )
            if node.get("description"):
                lines.append(f"  - {node['description']}")
            page = node.get("page")
            if page and page.get("text_excerpt"):
                excerpt = " ".join(str(page["text_excerpt"]).split())[:400]
                lines.append(f"  - Фрагмент страницы: {excerpt}")
        lines.append("")

    lines += ["## Связи и доказательства", ""]
    if payload["edges"]:
        lines.append("| Откуда | Тип | Куда | Проверка | Уверенность | Источник (URL) | Фрагмент | Метод |")
        lines.append("| --- | --- | --- | --- | --- | --- | --- | --- |")
        for edge in payload["edges"]:
            lines.append(
                "| {src} | {type} | {dst} | {status} | {conf:.2f} | {url} | {snippet} | {method} |".format(
                    src=_md_escape(edge["from_title"]),
                    type=_md_escape(edge["type"]),
                    dst=_md_escape(edge["to_title"]),
                    status=_md_escape(edge["verification_status"]),
                    conf=float(edge["confidence"]),
                    url=_md_escape(edge["evidence_url"]),
                    snippet=_md_escape(edge["evidence_snippet"] or "—"),
                    method=_md_escape(edge["detection_method"]),
                )
            )
    else:
        lines.append("Связи отсутствуют.")
    lines.append("")

    lines += ["## Заметки", ""]
    if payload["notes"]:
        for note in payload["notes"]:
            target = f" (узел: {note['node_title']})" if note.get("node_title") else ""
            lines.append(f"### Заметка от {note['updated_at']}{target}")
            lines.append("")
            lines.append(note["body"])
            lines.append("")
    else:
        lines += ["Заметок нет.", ""]

    lines += ["## Коллекции", ""]
    if payload["collections"]:
        for collection in payload["collections"]:
            lines.append(f"### {collection['name']}")
            if collection.get("description"):
                lines.append(collection["description"])
                lines.append("")
            if collection["items"]:
                for item in collection["items"]:
                    url = f" — <{item['node_url']}>" if item.get("node_url") else ""
                    lines.append(
                        f"- {item['node_title']}{url}" + (f": {item['note']}" if item.get("note") else "")
                    )
            else:
                lines.append("_(пусто)_")
            lines.append("")
    else:
        lines += ["Коллекций нет.", ""]

    lines += ["## Источники", ""]
    if payload["sources"]:
        for source in payload["sources"]:
            status = f"HTTP {source['http_status']}" if source.get("http_status") else source["status"]
            lines.append(
                f"- [{source['title'] or source['url']}]({source['url']}) — {source['kind']}, {status}, "
                f"получено {source['retrieved_at']}"
            )
    else:
        lines.append("Источники не сохранены.")
    lines.append("")

    if payload["crawl_jobs"]:
        lines += ["## Обходы", ""]
        for job in payload["crawl_jobs"]:
            lines.append(
                f"- `{job['id']}` {job['root_url']} — {job['status']}, страниц: {job['pages_fetched']}, "
                f"ошибок: {job['pages_failed']}, пропущено: {job['pages_skipped']} "
                f"(лимиты: глубина {job['max_depth']}, страниц {job['max_pages']})"
            )
        lines.append("")

    lines += [
        "---",
        "",
        "Сформировано DEEP WEB ATLAS (MVP). Проверяйте первоисточники перед использованием выводов.",
        "",
    ]
    return "\n".join(lines)
