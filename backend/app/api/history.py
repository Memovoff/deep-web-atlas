"""Page snapshot history and crawl comparison endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import func, select

from ..enums import JobStatus
from ..models import CrawlJob, Node, PageSnapshot, PageSnapshotLink, WorkspaceNode, utcnow
from ..services.authz import require_workspace_read
from ..services.crawler import serialize_job
from ..services.graph import iso_utc, load_node_contexts, node_public
from .deps import CurrentUserDep, SessionDep, SettingsDep

router = APIRouter(prefix="/api", tags=["history"])

ACTIVE_STATUSES = {
    JobStatus.QUEUED.value,
    JobStatus.RUNNING.value,
    JobStatus.PAUSED.value,
}


def _snapshot_lite(snapshot: PageSnapshot, links_count: int | None = None) -> dict[str, Any]:
    return {
        "id": snapshot.id,
        "workspace_id": snapshot.workspace_id,
        "node_id": snapshot.node_id,
        "crawl_job_id": snapshot.crawl_job_id,
        "crawl_task_id": snapshot.crawl_task_id,
        "source_id": snapshot.source_id,
        "outcome": snapshot.outcome,
        "availability_status": snapshot.availability_status,
        "freshness_status": snapshot.freshness_status,
        "error_code": snapshot.error_code,
        "requested_url": snapshot.requested_url,
        "final_url": snapshot.final_url,
        "canonical_url": snapshot.canonical_url,
        "fetched_at": iso_utc(snapshot.fetched_at),
        "http_status": snapshot.http_status,
        "content_type": snapshot.content_type,
        "title": snapshot.title,
        "description": snapshot.description,
        "language": snapshot.language,
        "content_hash": snapshot.content_hash,
        "word_count": snapshot.word_count,
        "etag": snapshot.etag,
        "last_modified": snapshot.last_modified,
        "meta": snapshot.meta or {},
        "created_at": iso_utc(snapshot.created_at),
        "links_count": links_count,
    }


@router.get("/nodes/{node_id}/history")
async def node_history(
    node_id: str,
    session: SessionDep,
    user: CurrentUserDep,
    workspace_id: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
) -> dict[str, Any]:
    if not workspace_id:
        raise HTTPException(status_code=422, detail="Для истории страницы нужен workspace_id")
    workspace, _role = await require_workspace_read(
        session, workspace_id, user, not_found_detail="Узел не найден"
    )
    # Workspace membership check: a node that exists in another workspace (or
    # does not exist at all) gets the same uniform 404 without disclosure.
    member = await session.scalar(
        select(WorkspaceNode.node_id).where(
            WorkspaceNode.workspace_id == workspace.id,
            WorkspaceNode.node_id == node_id,
        )
    )
    if member is None:
        raise HTTPException(status_code=404, detail="Узел не найден")
    node = await session.get(Node, node_id)
    if node is None:
        raise HTTPException(status_code=404, detail="Узел не найден")
    snapshots = (
        await session.scalars(
            select(PageSnapshot)
            .where(
                PageSnapshot.workspace_id == workspace.id,
                PageSnapshot.node_id == node.id,
            )
            .order_by(PageSnapshot.fetched_at.desc(), PageSnapshot.created_at.desc(), PageSnapshot.id.desc())
            .limit(limit)
        )
    ).all()
    snapshot_ids = [item.id for item in snapshots]
    counts: dict[str, int] = {}
    if snapshot_ids:
        rows = (
            await session.execute(
                select(PageSnapshotLink.snapshot_id, func.count())
                .where(PageSnapshotLink.snapshot_id.in_(snapshot_ids))
                .group_by(PageSnapshotLink.snapshot_id)
            )
        ).all()
        counts = {snapshot_id: int(count) for snapshot_id, count in rows}
    contexts = await load_node_contexts(session, workspace.id, [node.id])
    ws_node, page = contexts.get(node.id, (None, None))
    return {
        "workspace_id": workspace.id,
        "node": node_public(node, ws_node=ws_node, page=page, local=True),
        "count": len(snapshots),
        "snapshots": [_snapshot_lite(item, counts.get(item.id, 0)) for item in snapshots],
    }


@router.get("/snapshots/{snapshot_id}")
async def snapshot_detail(
    snapshot_id: str,
    session: SessionDep,
    user: CurrentUserDep,
    workspace_id: str | None = None,
) -> dict[str, Any]:
    if not workspace_id:
        raise HTTPException(status_code=422, detail="Для снимка нужен workspace_id")
    await require_workspace_read(session, workspace_id, user, not_found_detail="Снимок не найден")
    snapshot = await session.scalar(
        select(PageSnapshot).where(
            PageSnapshot.id == snapshot_id,
            PageSnapshot.workspace_id == workspace_id,
        )
    )
    if snapshot is None:
        raise HTTPException(status_code=404, detail="Снимок не найден")
    links = (
        await session.scalars(
            select(PageSnapshotLink)
            .where(PageSnapshotLink.snapshot_id == snapshot.id)
            .order_by(PageSnapshotLink.normalized_url.asc())
        )
    ).all()
    target_ids = {link.target_node_id for link in links if link.target_node_id}
    target_titles: dict[str, str] = {}
    if target_ids:
        nodes = (await session.scalars(select(Node).where(Node.id.in_(target_ids)))).all()
        contexts = await load_node_contexts(session, snapshot.workspace_id, list(target_ids))
        for node in nodes:
            target_ws, target_page = contexts.get(node.id, (None, None))
            target_titles[node.id] = node_public(node, ws_node=target_ws, page=target_page, local=True)[
                "title"
            ]
    result = _snapshot_lite(snapshot, len(links))
    result["text_excerpt"] = (snapshot.text_excerpt or "")[:4000]
    result["links"] = [
        {
            "id": link.id,
            "normalized_url": link.normalized_url,
            "target_node_id": link.target_node_id,
            "target_title": target_titles.get(link.target_node_id or ""),
            "anchor": link.anchor,
            "is_external": link.is_external,
            "meta": link.meta or {},
        }
        for link in links
    ]
    return result


def _page_view(snapshot: PageSnapshot, node: Node | None) -> dict[str, Any]:
    return {
        "node_id": snapshot.node_id,
        "node_url": node.url if node is not None else snapshot.final_url,
        "node_title": node.title if node is not None else snapshot.title,
        "snapshot_id": snapshot.id,
        "crawl_job_id": snapshot.crawl_job_id,
        "title": snapshot.title,
        "description": snapshot.description,
        "url": snapshot.final_url,
        "requested_url": snapshot.requested_url,
        "canonical_url": snapshot.canonical_url,
        "http_status": snapshot.http_status,
        "content_type": snapshot.content_type,
        "language": snapshot.language,
        "content_hash": snapshot.content_hash,
        "word_count": snapshot.word_count,
        "fetched_at": iso_utc(snapshot.fetched_at),
        "etag": snapshot.etag,
        "last_modified": snapshot.last_modified,
        "outcome": snapshot.outcome,
        "availability_status": snapshot.availability_status,
        "freshness_status": snapshot.freshness_status,
        "error_code": snapshot.error_code,
    }


def _job_summary(job: CrawlJob, snapshot_count: int) -> dict[str, Any]:
    data = serialize_job(job)
    data["snapshot_count"] = snapshot_count
    data["partial"] = bool(
        job.pages_skipped > 0
        or job.pages_failed > 0
        or job.status != JobStatus.COMPLETED.value
        or (job.pages_fetched >= job.max_pages and job.max_pages > 0)
    )
    return data


def _stable_meta(meta: dict[str, Any] | None) -> dict[str, Any]:
    volatile = {
        "links_count",
        "content_changed",
        "previous_snapshot_id",
        "not_modified",
        "last_content_fetched_at",
        "inherited_links_from",
        "message",
        "task_outcome",
    }
    return {key: value for key, value in (meta or {}).items() if key not in volatile}


@router.get("/workspaces/{workspace_id}/compare")
async def compare_crawls(
    workspace_id: str,
    base_job_id: str,
    head_job_id: str,
    session: SessionDep,
    settings: SettingsDep,
    user: CurrentUserDep,
) -> dict[str, Any]:
    workspace, _role = await require_workspace_read(session, workspace_id, user)
    if base_job_id == head_job_id:
        raise HTTPException(status_code=422, detail="Выберите два разных обхода для сравнения")
    jobs = (
        await session.scalars(
            select(CrawlJob).where(
                CrawlJob.id.in_([base_job_id, head_job_id]),
                CrawlJob.workspace_id == workspace.id,
            )
        )
    ).all()
    jobs_by_id = {job.id: job for job in jobs}
    if base_job_id not in jobs_by_id or head_job_id not in jobs_by_id:
        raise HTTPException(status_code=404, detail="Обход не найден в этом исследовании")
    base_job = jobs_by_id[base_job_id]
    head_job = jobs_by_id[head_job_id]
    if base_job.status in ACTIVE_STATUSES or head_job.status in ACTIVE_STATUSES:
        raise HTTPException(status_code=409, detail="Дождитесь завершения обхода перед сравнением")

    snapshots = (
        await session.scalars(
            select(PageSnapshot)
            .where(
                PageSnapshot.workspace_id == workspace.id,
                PageSnapshot.crawl_job_id.in_([base_job_id, head_job_id]),
            )
            .order_by(PageSnapshot.fetched_at.asc(), PageSnapshot.created_at.asc(), PageSnapshot.id.asc())
        )
    ).all()
    snapshot_ids = [item.id for item in snapshots]
    links_by_snapshot: dict[str, list[PageSnapshotLink]] = {}
    if snapshot_ids:
        link_rows = (
            await session.scalars(
                select(PageSnapshotLink)
                .where(PageSnapshotLink.snapshot_id.in_(snapshot_ids))
                .order_by(PageSnapshotLink.normalized_url.asc())
            )
        ).all()
        for link in link_rows:
            links_by_snapshot.setdefault(link.snapshot_id, []).append(link)

    def build_side(job_id: str) -> dict[str, Any]:
        side_snapshots = [item for item in snapshots if item.crawl_job_id == job_id]
        latest_any: dict[str, PageSnapshot] = {}
        latest_success: dict[str, PageSnapshot] = {}
        for snapshot in side_snapshots:
            latest_any[snapshot.node_id] = snapshot
            if snapshot.outcome in {"fetched", "not_modified"} and snapshot.content_hash is not None:
                latest_success[snapshot.node_id] = snapshot
        return {"latest_any": latest_any, "latest_success": latest_success, "count": len(side_snapshots)}

    base_side = build_side(base_job_id)
    head_side = build_side(head_job_id)

    node_ids = set(base_side["latest_any"]) | set(head_side["latest_any"])
    nodes: dict[str, Node] = {}
    if node_ids:
        rows = (await session.scalars(select(Node).where(Node.id.in_(node_ids)))).all()
        nodes = {node.id: node for node in rows}

    def view(snapshot: PageSnapshot) -> dict[str, Any]:
        return _page_view(snapshot, nodes.get(snapshot.node_id))

    added: list[dict[str, Any]] = []
    changed: list[dict[str, Any]] = []
    removed: list[dict[str, Any]] = []
    unchanged: list[dict[str, Any]] = []
    not_checked: list[dict[str, Any]] = []

    for node_id in sorted(node_ids):
        base_snap = base_side["latest_success"].get(node_id)
        head_snap = head_side["latest_success"].get(node_id)
        head_latest = head_side["latest_any"].get(node_id)
        base_latest = base_side["latest_any"].get(node_id)
        if base_snap is not None and head_snap is not None:
            old_view = view(base_snap)
            new_view = view(head_snap)
            changed_fields: list[str] = []
            for field in (
                "content_hash",
                "title",
                "description",
                "canonical_url",
                "http_status",
                "language",
                "etag",
                "last_modified",
            ):
                if old_view.get(field) != new_view.get(field):
                    changed_fields.append(field)
            if _stable_meta(base_snap.meta) != _stable_meta(head_snap.meta):
                changed_fields.append("meta")
            if changed_fields:
                changed.append(
                    {
                        "node_id": node_id,
                        "url": new_view["url"],
                        "node": new_view,
                        "content_changed": "content_hash" in changed_fields,
                        "changed_fields": changed_fields,
                        "old": old_view,
                        "new": new_view,
                        "reason": "page_changed_between_crawls",
                    }
                )
            else:
                unchanged.append(
                    {
                        "node_id": node_id,
                        "url": new_view["url"],
                        "title": new_view["title"],
                        "content_hash": new_view["content_hash"],
                        "base_snapshot_id": base_snap.id,
                        "head_snapshot_id": head_snap.id,
                        "fetched_at": new_view["fetched_at"],
                    }
                )
        elif head_snap is not None and base_snap is None:
            new_view = view(head_snap)
            base_any = base_latest
            added.append(
                {
                    "node_id": node_id,
                    "url": new_view["url"],
                    "title": new_view["title"],
                    "node": new_view,
                    "reason": (
                        "observed_after_unavailable_in_base"
                        if base_any is not None
                        and base_any.availability_status not in {"available", "not_modified"}
                        else "not_successfully_observed_in_base"
                    ),
                }
            )
        elif base_snap is not None and head_snap is None:
            old_view = view(base_snap)
            if (
                head_latest is not None
                and head_latest.outcome == "error"
                and (
                    head_latest.http_status in {404, 410}
                    or head_latest.availability_status in {"not_found", "gone"}
                )
            ):
                removed.append(
                    {
                        "node_id": node_id,
                        "url": old_view["url"],
                        "title": old_view["title"],
                        "node": old_view,
                        "base": old_view,
                        "head_http_status": head_latest.http_status,
                        "availability_status": head_latest.availability_status,
                        "snapshot_id": head_latest.id,
                        "confirmed": True,
                        "reason": ("http_404" if head_latest.http_status == 404 else "http_410"),
                    }
                )
            elif head_latest is not None:
                not_checked.append(
                    {
                        "node_id": node_id,
                        "url": old_view["url"],
                        "title": old_view["title"],
                        "base": old_view,
                        "head": view(head_latest),
                        "status": "unavailable",
                        "reason": "check_failed_not_removed",
                        "detail": head_latest.error_code or head_latest.availability_status,
                    }
                )
            else:
                not_checked.append(
                    {
                        "node_id": node_id,
                        "url": old_view["url"],
                        "title": old_view["title"],
                        "base": old_view,
                        "head": None,
                        "status": "not_observed",
                        "reason": "not_checked_in_head_crawl",
                        "detail": "Страница не проверялась в этом запуске (лимиты/глубина/частичный обход).",
                    }
                )

    links_added: list[dict[str, Any]] = []
    links_removed: list[dict[str, Any]] = []
    sources_not_compared: list[dict[str, Any]] = []
    common_nodes = sorted(set(base_side["latest_success"]) & set(head_side["latest_success"]))
    all_source_nodes = sorted(set(base_side["latest_success"]) | set(head_side["latest_success"]))
    for node_id in all_source_nodes:
        base_snap = base_side["latest_success"].get(node_id)
        head_snap = head_side["latest_success"].get(node_id)
        if base_snap is None or head_snap is None:
            sources_not_compared.append(
                {
                    "node_id": node_id,
                    "title": (view(head_snap) if head_snap else view(base_snap))["title"],
                    "url": (view(head_snap) if head_snap else view(base_snap))["url"],
                    "base_status": base_snap.outcome if base_snap else "not_observed",
                    "head_status": head_snap.outcome if head_snap else "not_observed",
                    "reason": "source_not_successfully_checked_in_both_crawls",
                }
            )
    for node_id in common_nodes:
        base_snap = base_side["latest_success"][node_id]
        head_snap = head_side["latest_success"][node_id]
        base_links = {link.normalized_url: link for link in links_by_snapshot.get(base_snap.id, [])}
        head_links = {link.normalized_url: link for link in links_by_snapshot.get(head_snap.id, [])}
        source_view = view(head_snap)
        for url in sorted(set(head_links) - set(base_links)):
            link = head_links[url]
            links_added.append(
                {
                    "source_node_id": node_id,
                    "source_title": source_view["title"],
                    "source_url": source_view["url"],
                    "target_url": link.normalized_url,
                    "target_node_id": link.target_node_id,
                    "anchor": link.anchor,
                    "is_external": link.is_external,
                    "snapshot_id": head_snap.id,
                }
            )
        for url in sorted(set(base_links) - set(head_links)):
            link = base_links[url]
            links_removed.append(
                {
                    "source_node_id": node_id,
                    "source_title": source_view["title"],
                    "source_url": source_view["url"],
                    "target_url": link.normalized_url,
                    "target_node_id": link.target_node_id,
                    "anchor": link.anchor,
                    "is_external": link.is_external,
                    "snapshot_id": base_snap.id,
                    "reason": "link_absent_in_head_successful_page",
                }
            )

    def summarize_partial(job: CrawlJob) -> bool:
        return bool(
            job.pages_skipped > 0
            or job.pages_failed > 0
            or job.status != JobStatus.COMPLETED.value
            or (job.max_pages > 0 and job.pages_fetched >= job.max_pages)
        )

    base_partial = summarize_partial(base_job)
    head_partial = summarize_partial(head_job)
    coverage_notes: list[str] = []
    if base_partial:
        coverage_notes.append(
            "Базовый обход частичный: отсутствующие в нём страницы не считаются удалёнными."
        )
    if head_partial:
        coverage_notes.append(
            "Текущий обход частичный: страницы без успешной проверки не считаются удалёнными, "
            "а их ссылки не считаются исчезнувшими."
        )
    return {
        "workspace_id": workspace.id,
        "base_job": _job_summary(base_job, base_side["count"]),
        "head_job": _job_summary(head_job, head_side["count"]),
        "summary": {
            "added": len(added),
            "changed": len(changed),
            "removed": len(removed),
            "unchanged": len(unchanged),
            "not_checked": len(not_checked),
            "links_added": len(links_added),
            "links_removed": len(links_removed),
            "links_sources_not_compared": len(sources_not_compared),
        },
        "pages": {
            "added": added,
            "changed": changed,
            "removed": removed,
            "unchanged": unchanged,
            "not_checked": not_checked,
        },
        "links": {
            "added": links_added,
            "removed": links_removed,
            "sources_not_compared": sources_not_compared,
        },
        "coverage": {
            "base_partial": base_partial,
            "head_partial": head_partial,
            "notes": coverage_notes,
        },
        "meta": {
            "generated_at": iso_utc(utcnow()),
            "content_hash_based": True,
            "removal_policy": "only_direct_http_404_or_410",
            "limits": {"graph_max_nodes": settings.graph_max_nodes},
        },
    }
