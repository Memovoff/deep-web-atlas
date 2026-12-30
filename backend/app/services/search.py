"""Atlas-local node search and optional external web search providers."""

from __future__ import annotations

from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import Settings
from ..models import Node, WorkspaceNode
from .graph import iso_utc, node_public
from .urls import InvalidURL, normalize_url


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
    node_types: list[str] | None = None,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """Unicode-aware search inside the atlas graph (never touches the web)."""
    tokens = [token.casefold() for token in query.split() if token.strip()]
    if not tokens:
        return []

    stmt = select(Node)
    if mode == "local":
        if not workspace_id:
            return []
        stmt = stmt.join(WorkspaceNode, WorkspaceNode.node_id == Node.id).where(
            WorkspaceNode.workspace_id == workspace_id
        )
    else:
        stmt = stmt.where(Node.is_demo.is_(False))
    if node_types:
        stmt = stmt.where(Node.type.in_(node_types))
    stmt = stmt.order_by(Node.updated_at.desc()).limit(3000)
    candidates = (await session.scalars(stmt)).all()

    scored: list[tuple[float, Node]] = []
    for node in candidates:
        haystack_title = (node.title or "").casefold()
        haystack_all = " ".join(
            part
            for part in (
                node.title,
                node.description,
                node.url,
                node.domain,
                node.canonical_key,
            )
            if part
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
            if node.url and token in node.url.casefold():
                score += 1.5
            if node.description and token in node.description.casefold():
                score += 1
        score += min(float(node.confidence or 0), 1.0)
        scored.append((score, node))
    scored.sort(key=lambda item: (-item[0], item[1].title.casefold()))

    results: list[dict[str, Any]] = []
    for score, node in scored[: max(1, min(limit, 50))]:
        payload = node_public(node)
        payload["score"] = round(score, 2)
        payload["snippet"] = _snippet(node, tokens)
        payload["updated_at"] = iso_utc(node.updated_at)
        results.append(payload)
    return results


def _snippet(node: Node, tokens: list[str], max_len: int = 180) -> str:
    for field in (node.description, node.url, node.title):
        if not field:
            continue
        lowered = field.casefold()
        positions = [lowered.find(token) for token in tokens if token in lowered]
        if positions:
            start = max(0, min(positions) - 50)
            fragment = field[start : start + max_len]
            return ("…" if start > 0 else "") + fragment + ("…" if start + max_len < len(field) else "")
    text = node.description or node.url or node.title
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
