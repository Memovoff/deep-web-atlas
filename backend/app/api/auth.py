"""Registration, login/logout, sessions and password management (0.3.0)."""

from __future__ import annotations

import asyncio
import hashlib
import logging
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse
from sqlalchemy import select

from ..config import Settings
from ..logging_setup import log_event
from ..models import User, UserSession, utcnow
from ..schemas import ChangePasswordRequest, LoginRequest, RegisterRequest
from ..services.auth import (
    EmailAlreadyRegistered,
    authenticate_token,
    authenticate_user,
    create_session,
    csrf_matches,
    register_user,
    revoke_all_user_sessions,
    revoke_session,
    verify_current_password,
)
from ..services.graph import iso_utc
from ..services.rate_limit import RateLimiter
from .deps import (
    AuthDep,
    PasswordServiceDep,
    RateLimiterDep,
    SessionDep,
    SettingsDep,
)

router = APIRouter(prefix="/api/auth", tags=["auth"])
logger = logging.getLogger("atlas.auth")


def _client_ip(request: Request) -> str:
    return request.client.host if request.client is not None else "unknown"


def _user_public(user: User) -> dict[str, Any]:
    return {
        "id": user.id,
        "email": user.email,
        "display_name": user.display_name,
        "created_at": iso_utc(user.created_at),
        "last_login_at": iso_utc(user.last_login_at),
    }


def _set_session_cookie(response: Response, settings: Settings, raw_token: str) -> None:
    response.set_cookie(
        key=settings.session_cookie_name,
        value=raw_token,
        max_age=settings.session_ttl_seconds,
        path="/",
        httponly=True,
        secure=settings.session_cookie_is_secure,
        samesite="lax",
    )


def _clear_session_cookie(response: Response, settings: Settings) -> None:
    response.delete_cookie(
        key=settings.session_cookie_name,
        path="/",
        httponly=True,
        secure=settings.session_cookie_is_secure,
        samesite="lax",
    )


def _auth_payload(
    user: User,
    csrf_token: str,
    session: UserSession,
    settings: Settings,
) -> dict[str, Any]:
    return {
        "user": _user_public(user),
        "csrf_token": csrf_token,
        "session_expires_at": iso_utc(session.expires_at),
        "registration_enabled": bool(settings.allow_registration),
    }


def _enforce_rate_limit(
    limiter: RateLimiter,
    settings: Settings,
    request: Request,
    key: str,
    limit: int,
) -> None:
    if not settings.auth_rate_limit_enabled:
        return
    retry_after = limiter.check(
        key,
        limit=limit,
        window_s=float(settings.auth_rate_limit_window_s),
    )
    if retry_after is not None:
        log_event(
            logger,
            "auth_rate_limited",
            level=logging.WARNING,
            service="auth",
            result="rate_limited",
            ip=_client_ip(request),
            action=key.split(":", 1)[0],
        )
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Слишком много попыток. Попробуйте позже.",
            headers={"Retry-After": str(retry_after)},
        )


def _email_rate_key(email: str) -> str:
    digest = hashlib.sha256(email.encode("utf-8")).hexdigest()[:24]
    return f"login-email:{digest}"


@router.post("/register", status_code=status.HTTP_201_CREATED)
async def register(
    body: RegisterRequest,
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    passwords: PasswordServiceDep,
    limiter: RateLimiterDep,
) -> JSONResponse:
    if not settings.allow_registration:
        raise HTTPException(status_code=403, detail="Регистрация новых аккаунтов отключена")
    _enforce_rate_limit(
        limiter,
        settings,
        request,
        f"register:{_client_ip(request)}",
        settings.auth_register_max_attempts,
    )
    try:
        user, user_session, raw_token, csrf_token = await register_user(
            session,
            settings,
            passwords,
            email=body.email,
            display_name=body.display_name,
            password=body.password,
        )
        await session.commit()
    except EmailAlreadyRegistered as exc:
        await session.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Не удалось зарегистрировать аккаунт с этим email",
        ) from exc
    log_event(
        logger,
        "auth_registered",
        service="auth",
        user_id=user.id,
        result="ok",
        ip=_client_ip(request),
    )
    response = JSONResponse(
        _auth_payload(user, csrf_token, user_session, settings),
        status_code=status.HTTP_201_CREATED,
    )
    _set_session_cookie(response, settings, raw_token)
    return response


@router.post("/login")
async def login(
    body: LoginRequest,
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    passwords: PasswordServiceDep,
    limiter: RateLimiterDep,
) -> JSONResponse:
    ip = _client_ip(request)
    _enforce_rate_limit(
        limiter,
        settings,
        request,
        f"login:{ip}",
        settings.auth_login_max_attempts,
    )
    _enforce_rate_limit(
        limiter,
        settings,
        request,
        _email_rate_key(body.email),
        settings.auth_login_max_attempts,
    )
    user, needs_rehash = await authenticate_user(
        session,
        passwords,
        email=body.email,
        password=body.password,
    )
    if user is None:
        await session.rollback()
        log_event(
            logger,
            "auth_login",
            level=logging.WARNING,
            service="auth",
            result="denied",
            ip=ip,
        )
        raise HTTPException(status_code=401, detail="Неверный email или пароль")
    now = utcnow()
    if needs_rehash:
        user.password_hash = await asyncio.to_thread(passwords.hash, body.password)
    user.last_login_at = now
    user.updated_at = now
    user_session, raw_token, csrf_token = await create_session(session, user, settings, now=now)
    await session.commit()
    log_event(
        logger,
        "auth_login",
        service="auth",
        user_id=user.id,
        result="ok",
        ip=ip,
    )
    response = JSONResponse(_auth_payload(user, csrf_token, user_session, settings))
    _set_session_cookie(response, settings, raw_token)
    return response


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
) -> Response:
    raw_token = request.cookies.get(settings.session_cookie_name)
    auth = await authenticate_token(session, raw_token)
    if auth is not None:
        provided = request.headers.get("X-CSRF-Token")
        if not csrf_matches(auth.csrf_token, provided):
            raise HTTPException(status_code=403, detail="CSRF-токен отсутствует или неверен")
        revoke_session(auth.session)
        await session.commit()
        log_event(
            logger,
            "auth_logout",
            service="auth",
            user_id=auth.user.id,
            result="ok",
            ip=_client_ip(request),
        )
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    _clear_session_cookie(response, settings)
    return response


@router.post("/logout-all", status_code=status.HTTP_204_NO_CONTENT)
async def logout_all(
    auth: AuthDep,
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
) -> Response:
    revoked = await revoke_all_user_sessions(session, auth.user.id)
    await session.commit()
    log_event(
        logger,
        "auth_logout_all",
        service="auth",
        user_id=auth.user.id,
        result="ok",
        revoked=revoked,
        ip=_client_ip(request),
    )
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    _clear_session_cookie(response, settings)
    return response


@router.get("/me")
async def me(auth: AuthDep, session: SessionDep, settings: SettingsDep) -> dict[str, Any]:
    auth.session.last_seen_at = utcnow()
    await session.commit()
    return _auth_payload(auth.user, auth.csrf_token, auth.session, settings)


@router.post("/change-password")
async def change_password(
    body: ChangePasswordRequest,
    auth: AuthDep,
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    passwords: PasswordServiceDep,
    limiter: RateLimiterDep,
) -> JSONResponse:
    _enforce_rate_limit(
        limiter,
        settings,
        request,
        f"change-password:{auth.user.id}",
        settings.auth_password_max_attempts,
    )
    if not await verify_current_password(passwords, auth.user, body.current_password):
        log_event(
            logger,
            "auth_password_change",
            level=logging.WARNING,
            service="auth",
            user_id=auth.user.id,
            result="denied",
            ip=_client_ip(request),
        )
        raise HTTPException(status_code=400, detail="Неверный текущий пароль")
    if body.current_password == body.new_password:
        raise HTTPException(status_code=422, detail="Новый пароль должен отличаться от текущего")
    now = utcnow()
    auth.user.password_hash = await asyncio.to_thread(passwords.hash, body.new_password)
    auth.user.password_changed_at = now
    auth.user.updated_at = now
    await revoke_all_user_sessions(session, auth.user.id, now=now)
    new_session, raw_token, csrf_token = await create_session(session, auth.user, settings, now=now)
    await session.commit()
    limiter.reset(f"change-password:{auth.user.id}")
    log_event(
        logger,
        "auth_password_change",
        service="auth",
        user_id=auth.user.id,
        result="ok",
        ip=_client_ip(request),
    )
    response = JSONResponse(_auth_payload(auth.user, csrf_token, new_session, settings))
    _set_session_cookie(response, settings, raw_token)
    return response


@router.get("/sessions")
async def list_sessions(auth: AuthDep, session: SessionDep) -> list[dict[str, Any]]:
    now = utcnow()
    rows = (
        await session.scalars(
            select(UserSession)
            .where(
                UserSession.user_id == auth.user.id,
                UserSession.revoked_at.is_(None),
                UserSession.expires_at > now,
            )
            .order_by(UserSession.created_at.desc(), UserSession.id.asc())
        )
    ).all()
    return [
        {
            "id": row.id,
            "created_at": iso_utc(row.created_at),
            "last_seen_at": iso_utc(row.last_seen_at),
            "expires_at": iso_utc(row.expires_at),
            "current": row.id == auth.session.id,
        }
        for row in rows
    ]


@router.delete("/sessions/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_user_session(
    session_id: str,
    auth: AuthDep,
    session: SessionDep,
    settings: SettingsDep,
) -> Response:
    row = await session.scalar(
        select(UserSession).where(
            UserSession.id == session_id,
            UserSession.user_id == auth.user.id,
            UserSession.revoked_at.is_(None),
        )
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Сессия не найдена")
    now = utcnow()
    if row.expires_at <= now:
        raise HTTPException(status_code=404, detail="Сессия не найдена")
    revoke_session(row, now=now)
    await session.commit()
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    if row.id == auth.session.id:
        _clear_session_cookie(response, settings)
    return response
