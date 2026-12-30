"""Optional AI endpoints. Base functionality never depends on them."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException

from ..models import Workspace
from ..schemas import AIAnalyzeRequest, AIRelationsRequest
from ..services.ai import AIError
from .deps import AIDep, SessionDep

router = APIRouter(prefix="/api/ai", tags=["ai"])

DEMO_AI_BLOCK = (
    "Демо-исследование доступно только для просмотра. "
    "Создайте новое исследование, чтобы применять AI-гипотезы."
)


@router.get("/status")
async def ai_status(ai: AIDep) -> dict[str, Any]:
    return ai.status()


@router.post("/analyze")
async def ai_analyze(body: AIAnalyzeRequest, session: SessionDep, ai: AIDep) -> dict[str, Any]:
    if body.save_note:
        workspace = await session.get(Workspace, body.workspace_id)
        if workspace is None:
            raise HTTPException(status_code=404, detail="Исследование не найдено")
        if workspace.is_demo:
            raise HTTPException(status_code=409, detail=DEMO_AI_BLOCK)
    try:
        return await ai.analyze_node(
            session,
            body.workspace_id,
            body.node_id,
            save_note=body.save_note,
        )
    except AIError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc


@router.post("/relations")
async def ai_relations(body: AIRelationsRequest, session: SessionDep, ai: AIDep) -> dict[str, Any]:
    if body.apply:
        workspace = await session.get(Workspace, body.workspace_id)
        if workspace is None:
            raise HTTPException(status_code=404, detail="Исследование не найдено")
        if workspace.is_demo:
            raise HTTPException(status_code=409, detail=DEMO_AI_BLOCK)
    try:
        return await ai.suggest_relations(
            session,
            body.workspace_id,
            body.node_id,
            apply=body.apply,
        )
    except AIError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
