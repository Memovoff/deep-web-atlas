"""Optional AI endpoints. Base functionality never depends on them."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException

from ..schemas import AIAnalyzeRequest, AIRelationsRequest
from ..services.ai import AIError
from ..services.authz import require_workspace_read, require_workspace_write
from .deps import AIDep, CurrentUserDep, SessionDep

router = APIRouter(prefix="/api/ai", tags=["ai"])

DEMO_AI_BLOCK = (
    "Демо-исследование доступно только для просмотра. "
    "Создайте новое исследование, чтобы применять AI-гипотезы."
)


@router.get("/status")
async def ai_status(ai: AIDep, user: CurrentUserDep) -> dict[str, Any]:
    del user
    return ai.status()


@router.post("/analyze")
async def ai_analyze(
    body: AIAnalyzeRequest, session: SessionDep, ai: AIDep, user: CurrentUserDep
) -> dict[str, Any]:
    if body.save_note:
        await require_workspace_write(session, body.workspace_id, user, demo_detail=DEMO_AI_BLOCK)
    else:
        await require_workspace_read(session, body.workspace_id, user)
    try:
        return await ai.analyze_node(
            session,
            body.workspace_id,
            body.node_id,
            actor_user_id=user.id,
            save_note=body.save_note,
        )
    except AIError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc


@router.post("/relations")
async def ai_relations(
    body: AIRelationsRequest, session: SessionDep, ai: AIDep, user: CurrentUserDep
) -> dict[str, Any]:
    if body.apply:
        await require_workspace_write(session, body.workspace_id, user, demo_detail=DEMO_AI_BLOCK)
    else:
        await require_workspace_read(session, body.workspace_id, user)
    try:
        return await ai.suggest_relations(
            session,
            body.workspace_id,
            body.node_id,
            actor_user_id=user.id,
            apply=body.apply,
        )
    except AIError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
