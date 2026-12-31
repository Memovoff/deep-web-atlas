"""FastAPI dependencies including authentication and CSRF enforcement."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import Settings
from ..models import User
from ..services.ai import AIService
from ..services.auth import AuthContext, authenticate_token, csrf_matches
from ..services.crawler import CrawlManager
from ..services.passwords import PasswordService
from ..services.rate_limit import RateLimiter
from ..services.redis_bridge import RedisBridge

UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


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


def get_password_service(request: Request) -> PasswordService:
    return request.app.state.password_service


def get_rate_limiter(request: Request) -> RateLimiter:
    return request.app.state.rate_limiter


SessionDep = Annotated[AsyncSession, Depends(get_session)]


async def get_auth_context(request: Request, session: SessionDep) -> AuthContext:
    settings = get_settings(request)
    raw_token = request.cookies.get(settings.session_cookie_name)
    auth = await authenticate_token(session, raw_token)
    if auth is None:
        raise HTTPException(status_code=401, detail="Требуется вход")
    if request.method.upper() in UNSAFE_METHODS:
        provided = request.headers.get("X-CSRF-Token")
        if not csrf_matches(auth.csrf_token, provided):
            raise HTTPException(status_code=403, detail="CSRF-токен отсутствует или неверен")
    return auth


AuthDep = Annotated[AuthContext, Depends(get_auth_context)]


async def get_current_user(auth: AuthDep) -> User:
    return auth.user


SettingsDep = Annotated[Settings, Depends(get_settings)]
ManagerDep = Annotated[CrawlManager, Depends(get_manager)]
AIDep = Annotated[AIService, Depends(get_ai)]
RedisDep = Annotated[RedisBridge | None, Depends(get_redis)]
PasswordServiceDep = Annotated[PasswordService, Depends(get_password_service)]
RateLimiterDep = Annotated[RateLimiter, Depends(get_rate_limiter)]
CurrentUserDep = Annotated[User, Depends(get_current_user)]
