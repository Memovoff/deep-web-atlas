"""FastAPI dependencies."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import Settings
from ..services.ai import AIService
from ..services.crawler import CrawlManager
from ..services.redis_bridge import RedisBridge


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    async with request.app.state.session_factory() as session:
        yield session


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_manager(request: Request) -> CrawlManager:
    return request.app.state.crawl_manager


def get_ai(request: Request) -> AIService:
    return request.app.state.ai


def get_redis(request: Request) -> RedisBridge | None:
    return getattr(request.app.state, "redis", None)


SessionDep = Annotated[AsyncSession, Depends(get_session)]
SettingsDep = Annotated[Settings, Depends(get_settings)]
ManagerDep = Annotated[CrawlManager, Depends(get_manager)]
AIDep = Annotated[AIService, Depends(get_ai)]
RedisDep = Annotated[RedisBridge | None, Depends(get_redis)]
