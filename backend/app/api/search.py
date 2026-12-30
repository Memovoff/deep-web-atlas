"""Top-bar atlas search and optional external web search suggestions."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException

from ..models import Workspace
from ..services.search import (
    SearchNotConfigured,
    SearchProviderError,
    search_nodes,
    web_search,
)
from .deps import RedisDep, SessionDep, SettingsDep
from .graph import VALID_NODE_TYPES, _parse_types

router = APIRouter(prefix="/api", tags=["search"])


@router.get("/search")
async def search_atlas(
    session: SessionDep,
    q: str = "",
    mode: str = "global",
    workspace_id: str | None = None,
    types: str | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    if mode not in {"global", "local"}:
        raise HTTPException(status_code=422, detail="Режим должен быть global или local")
    workspace: Workspace | None = None
    if mode == "local":
        if not workspace_id:
            raise HTTPException(status_code=422, detail="Для локального поиска нужен workspace_id")
        workspace = await session.get(Workspace, workspace_id)
        if workspace is None:
            raise HTTPException(status_code=404, detail="Исследование не найдено")
    node_types = _parse_types(types, VALID_NODE_TYPES, "types")
    query = q.strip()
    if not query:
        return {
            "query": "",
            "mode": mode,
            "workspace_id": workspace_id if mode == "local" else None,
            "results": [],
            "count": 0,
            "notice": "Введите запрос для поиска по сохранённому графу.",
        }
    limit_value = max(1, min(limit, 50))
    results = await search_nodes(
        session,
        query,
        mode=mode,
        workspace_id=workspace_id if mode == "local" else None,
        node_types=sorted(node_types) if node_types else None,
        limit=limit_value,
    )
    return {
        "query": query,
        "mode": mode,
        "workspace_id": workspace_id if mode == "local" else None,
        "results": results,
        "count": len(results),
        "notice": (
            "Поиск по локальному исследованию."
            if mode == "local"
            else "Поиск по глобальному атласу (реальные сохранённые данные, без демо-набора)."
        ),
    }


@router.get("/search/web")
async def search_web_suggestions(
    settings: SettingsDep, redis: RedisDep, q: str = "", limit: int = 8
) -> dict[str, Any]:
    query = q.strip()
    if not query:
        raise HTTPException(status_code=422, detail="Введите поисковый запрос")
    capped_limit = max(1, min(limit, settings.search_max_results_cap))
    cache_key = (
        f"atlas:cache:websearch:{settings.search_provider.strip().lower()}:{capped_limit}:{query.casefold()}"
    )
    cached = await redis.cache_get_json(cache_key) if redis is not None and redis.connected else None
    cached_hit = isinstance(cached, dict) and isinstance(cached.get("results"), list)
    if cached_hit:
        results = cached["results"]
    else:
        try:
            results = await web_search(settings, query, limit=capped_limit)
        except SearchNotConfigured as exc:
            return {
                "configured": False,
                "provider": settings.search_provider or None,
                "results": [],
                "notice": str(exc),
            }
        except SearchProviderError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        if redis is not None and redis.connected:
            await redis.cache_set_json(cache_key, {"results": results}, settings.search_cache_ttl_s)
    return {
        "configured": True,
        "provider": settings.search_provider.strip().lower(),
        "results": results,
        "cached": cached_hit,
        "notice": (
            "Результаты веб-поиска — внешние подсказки. Они не добавлены в граф "
            "и не считаются проверенными источниками."
        ),
    }
