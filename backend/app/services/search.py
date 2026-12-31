"""Atlas-local node search and optional external web search providers."""

from __future__ import annotations

from typing import Any

import httpx
from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import Settings
from ..models import Node, Page, WorkspaceNode
from .graph import node_public
from .urls import InvalidURL, normalize_url


def _global_nodes_for_workspaces(workspace_ids: list[str]):  # type: ignore[no-untyped-def]
    return select(WorkspaceNode.node_id).where(WorkspaceNode.workspace_id.in_(workspace_ids))


class SearchNotConfigured(Exception):
    pass


class SearchProviderError(Exception):
    pass


async def search_nodes(
    session: AsyncSession,
    query: str,
    *,
    mode: str,
    workspace_id: str | None = None,
    workspace_ids: list[str] | None = None,
    node_types: list[str] | None = None,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """Unicode-aware search inside the atlas graph (never touches the web).

    Local search ranks only the selected workspace's context (WorkspaceNode +
    its Page). Global search uses global identity fields only and never picks
    titles/descriptions from an arbitrary local research.
    """
    tokens = [token.casefold() for token in query.split() if token.strip()]
    if not tokens:
        return []

    entries: list[tuple[dict[str, Any], str]] = []
    if mode == "local":
        if not workspace_id:
            return []
        stmt = (
            select(Node, WorkspaceNode, Page)
            .join(WorkspaceNode, WorkspaceNode.node_id == Node.id)
            .outerjoin(
                Page,
                and_(Page.workspace_id == workspace_id, Page.node_id == Node.id),
            )
            .where(WorkspaceNode.workspace_id == workspace_id)
        )
        if node_types:
            stmt = stmt.where(Node.type.in_(node_types))
        stmt = stmt.order_by(WorkspaceNode.updated_at.desc(), Node.updated_at.desc(), Node.id.asc()).limit(
            3000
        )
        rows = (await session.execute(stmt)).all()
        for node, membership, page in rows:
            payload = node_public(node, ws_node=membership, page=page, local=True)
            page_text = (page.text_excerpt or "") if page is not None else ""
            entries.append((payload, page_text))
    else:
        if workspace_ids is not None and not workspace_ids:
            return []
        stmt = select(Node).where(Node.is_demo.is_(False))
        if workspace_ids is not None:
            stmt = stmt.where(Node.id.in_(_global_nodes_for_workspaces(workspace_ids)))
        if node_types:
            stmt = stmt.where(Node.type.in_(node_types))
        stmt = stmt.order_by(Node.updated_at.desc(), Node.id.asc()).limit(3000)
        candidates = (await session.scalars(stmt)).all()
        for node in candidates:
            entries.append((node_public(node), ""))

    scored: list[tuple[float, dict[str, Any], str]] = []
    for payload, page_text in entries:
        title = str(payload.get("title") or "")
        description = str(payload.get("description") or "")
        url = str(payload.get("url") or "")
        domain = str(payload.get("domain") or "")
        canonical_key = str(payload.get("canonical_key") or "")
        haystack_title = title.casefold()
        haystack_all = " ".join(
            part for part in (title, description, url, domain, canonical_key, page_text) if part
        ).casefold()
        if not all(token in haystack_all for token in tokens):
            continue
        score = 0.0
        for token in tokens:
            if haystack_title == token:
                score += 10
            elif haystack_title.startswith(token):
                score += 6
            elif token in haystack_title:
                score += 4
            if url and token in url.casefold():
                score += 1.5
            if description and token in description.casefold():
                score += 1
            if page_text and token in page_text.casefold():
                score += 0.5
        score += min(float(payload.get("confidence") or 0), 1.0)
        scored.append((score, payload, page_text))
    scored.sort(key=lambda item: (-item[0], str(item[1].get("title") or "").casefold()))

    results: list[dict[str, Any]] = []
    for score, payload, page_text in scored[: max(1, min(limit, 50))]:
        result = dict(payload)
        result["score"] = round(score, 2)
        result["snippet"] = _snippet(result, page_text, tokens)
        results.append(result)
    return results


def _snippet(payload: dict[str, Any], page_text: str, tokens: list[str], max_len: int = 180) -> str:
    for field in (
        payload.get("description"),
        page_text,
        payload.get("url"),
        payload.get("title"),
    ):
        if not field or not isinstance(field, str):
            continue
        lowered = field.casefold()
        positions = [lowered.find(token) for token in tokens if token in lowered]
        if positions:
            start = max(0, min(positions) - 50)
            fragment = field[start : start + max_len]
            return ("…" if start > 0 else "") + fragment + ("…" if start + max_len < len(field) else "")
    text = str(payload.get("description") or page_text or payload.get("url") or payload.get("title") or "")
    return text[:max_len] + ("…" if len(text) > max_len else "")


async def web_search(
    settings: Settings,
    query: str,
    *,
    limit: int = 8,
    client: httpx.AsyncClient | None = None,
) -> list[dict[str, Any]]:
    """Query the configured optional provider. Results are suggestions, not nodes."""
    provider = settings.search_provider.strip().lower()
    api_key = settings.search_api_key
    if provider not in {"brave", "tavily"} or not api_key:
        raise SearchNotConfigured("Веб-поиск не настроен. Укажите SEARCH_PROVIDER и SEARCH_API_KEY в .env.")
    capped = max(1, min(limit, settings.search_max_results_cap))
    owns_client = client is None
    http_client = client or httpx.AsyncClient(timeout=15.0, trust_env=False)
    try:
        if provider == "brave":
            response = await http_client.get(
                "https://api.search.brave.com/res/v1/web/search",
                params={"q": query, "count": capped},
                headers={
                    "X-Subscription-Token": api_key,
                    "Accept": "application/json",
                },
            )
            if response.status_code >= 400:
                raise SearchProviderError(f"Brave Search вернул HTTP {response.status_code}")
            data = response.json()
            raw = ((data or {}).get("web") or {}).get("results") or []
            items = [
                {
                    "title": str(item.get("title") or ""),
                    "url": str(item.get("url") or ""),
                    "description": str(item.get("description") or ""),
                }
                for item in raw
                if isinstance(item, dict)
            ]
        else:
            response = await http_client.post(
                "https://api.tavily.com/search",
                json={"api_key": api_key, "query": query, "max_results": capped},
            )
            if response.status_code >= 400:
                raise SearchProviderError(f"Tavily вернул HTTP {response.status_code}")
            data = response.json()
            raw = (data or {}).get("results") or []
            items = [
                {
                    "title": str(item.get("title") or ""),
                    "url": str(item.get("url") or ""),
                    "description": str(item.get("content") or ""),
                }
                for item in raw
                if isinstance(item, dict)
            ]
    except httpx.HTTPError as exc:
        raise SearchProviderError("Поисковый провайдер недоступен") from exc
    except ValueError as exc:
        raise SearchProviderError("Поисковый провайдер вернул некорректный ответ") from exc
    finally:
        if owns_client:
            await http_client.aclose()

    results: list[dict[str, Any]] = []
    for item in items[:capped]:
        try:
            url = normalize_url(item["url"])
        except (InvalidURL, KeyError):
            continue
        results.append(
            {
                "title": item["title"][:300] or url,
                "url": url,
                "description": item["description"][:500],
                "provider": provider,
            }
        )
    return results
