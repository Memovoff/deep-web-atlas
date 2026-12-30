"""Accounts, password sessions, CSRF derivation and legacy workspace adoption."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import Settings
from ..enums import WorkspaceRole
from ..models import (
    InstanceState,
    User,
    UserSession,
    Workspace,
    WorkspaceMember,
    utcnow,
)
from .authz import lock_workspace_for_authorization
from .passwords import PasswordService

_EMAIL_RE = re.compile(
    r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@"
    r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+$"
)
EMAIL_MAX_LENGTH = 320


class EmailAlreadyRegistered(Exception):
    pass


class InvalidCredentials(Exception):
    pass


def normalize_email(value: str) -> str:
    email = str(value or "").strip().lower()
    if len(email) > EMAIL_MAX_LENGTH or not _EMAIL_RE.fullmatch(email):
        raise ValueError("Некорректный email")
    return email


def hash_session_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def csrf_token_for_session(raw_token: str) -> str:
    """Derive a CSRF token from the high-entropy HttpOnly session token.

    The browser never exposes the session cookie to JavaScript; the derived
    value can be returned by /api/auth/me and required in X-CSRF-Token without
    storing another secret at rest.
    """
    return hashlib.sha256(("atlas-csrf-v1:" + raw_token).encode("utf-8")).hexdigest()


def csrf_matches(expected: str, provided: str | None) -> bool:
    if not provided:
        return False
    return hmac.compare_digest(expected, provided.strip())


def generate_session_token() -> str:
    return secrets.token_urlsafe(48)


@dataclass(slots=True)
class AuthContext:
    user: User
    session: UserSession
    raw_token: str
    csrf_token: str


async def authenticate_token(session: AsyncSession, raw_token: str | None) -> AuthContext | None:
    token = (raw_token or "").strip()
    if not token:
        return None
    now = utcnow()
    row = (
        await session.execute(
            select(UserSession, User)
            .join(User, User.id == UserSession.user_id)
            .where(
                UserSession.token_hash == hash_session_token(token),
                UserSession.revoked_at.is_(None),
                UserSession.expires_at > now,
                User.is_active.is_(True),
            )
        )
    ).first()
    if row is None:
        return None
    user_session, user = row
    return AuthContext(
        user=user,
        session=user_session,
        raw_token=token,
        csrf_token=csrf_token_for_session(token),
    )


async def create_session(
    session: AsyncSession,
    user: User,
    settings: Settings,
    *,
    now: datetime | None = None,
) -> tuple[UserSession, str, str]:
    moment = now or utcnow()
    raw_token = generate_session_token()
    expires_at = moment + timedelta(seconds=settings.session_ttl_seconds)
    row = UserSession(
        user_id=user.id,
        token_hash=hash_session_token(raw_token),
        created_at=moment,
        last_seen_at=moment,
        expires_at=expires_at,
    )
    session.add(row)
    await session.flush()
    return row, raw_token, csrf_token_for_session(raw_token)


def revoke_session(user_session: UserSession, *, now: datetime | None = None) -> None:
    if user_session.revoked_at is None:
        user_session.revoked_at = now or utcnow()


async def revoke_all_user_sessions(
    session: AsyncSession,
    user_id: str,
    *,
    now: datetime | None = None,
    except_session_id: str | None = None,
) -> int:
    moment = now or utcnow()
    stmt = (
        update(UserSession)
        .where(UserSession.user_id == user_id, UserSession.revoked_at.is_(None))
        .values(revoked_at=moment)
        .execution_options(synchronize_session=False)
    )
    if except_session_id is not None:
        stmt = stmt.where(UserSession.id != except_session_id)
    result = await session.execute(stmt)
    return int(result.rowcount or 0)


async def ensure_instance_state(session: AsyncSession) -> InstanceState:
    state = await session.get(InstanceState, 1)
    if state is not None:
        return state
    state = InstanceState(id=1, updated_at=utcnow())
    try:
        async with session.begin_nested():
            session.add(state)
            await session.flush()
    except IntegrityError:
        state = await session.get(InstanceState, 1)
        if state is None:  # pragma: no cover - defensive race fallback
            raise
    return state


async def claim_legacy_workspaces(session: AsyncSession, user: User) -> int:
    """One-time safe adoption of pre-0.3 workspaces by the first account.

    The singleton state row makes the claim atomic across workers/databases.
    Only workspaces with no workspace_members rows are adopted; legacy rows
    with NULL workspace_id remain untouched and unreachable from APIs.
    """
    now = utcnow()
    await ensure_instance_state(session)
    result = await session.execute(
        update(InstanceState)
        .where(InstanceState.id == 1, InstanceState.legacy_claimed_by_user_id.is_(None))
        .values(
            legacy_claimed_by_user_id=user.id,
            legacy_claimed_at=now,
            updated_at=now,
        )
        .execution_options(synchronize_session=False)
    )
    if int(result.rowcount or 0) != 1:
        return 0
    has_member = (
        select(WorkspaceMember.workspace_id).where(WorkspaceMember.workspace_id == Workspace.id).exists()
    )
    unowned_ids = sorted((await session.scalars(select(Workspace.id).where(~has_member))).all())
    adopted = 0
    for workspace_id in unowned_ids:
        # Keep the shared workspace -> membership lock order and re-check
        # under the lock: a concurrent membership/demo operation may have
        # claimed the workspace while this registration waited.
        await lock_workspace_for_authorization(session, workspace_id)
        still_exists = await session.scalar(select(Workspace.id).where(Workspace.id == workspace_id))
        if still_exists is None:
            continue
        claimed = await session.scalar(
            select(WorkspaceMember.workspace_id).where(WorkspaceMember.workspace_id == workspace_id).limit(1)
        )
        if claimed is not None:
            continue
        session.add(
            WorkspaceMember(
                workspace_id=workspace_id,
                user_id=user.id,
                role=WorkspaceRole.OWNER.value,
                created_at=now,
                updated_at=now,
            )
        )
        adopted += 1
    if adopted:
        await session.flush()
    return adopted


async def register_user(
    session: AsyncSession,
    settings: Settings,
    passwords: PasswordService,
    *,
    email: str,
    display_name: str,
    password: str,
) -> tuple[User, UserSession, str, str]:
    existing = await session.scalar(select(User.id).where(User.email == email))
    if existing is not None:
        raise EmailAlreadyRegistered()
    password_hash = await asyncio.to_thread(passwords.hash, password)
    now = utcnow()
    user = User(
        email=email,
        display_name=display_name,
        password_hash=password_hash,
        is_active=True,
        created_at=now,
        updated_at=now,
    )
    session.add(user)
    try:
        async with session.begin_nested():
            await session.flush()
    except IntegrityError as exc:
        raise EmailAlreadyRegistered() from exc
    await claim_legacy_workspaces(session, user)
    user.last_login_at = now
    user_session, raw_token, csrf_token = await create_session(session, user, settings, now=now)
    return user, user_session, raw_token, csrf_token


async def authenticate_user(
    session: AsyncSession,
    passwords: PasswordService,
    *,
    email: str,
    password: str,
) -> tuple[User | None, bool]:
    """Verify credentials with uniform work for unknown emails.

    Returns (user_or_none, needs_rehash_on_success). Callers must use the same
    public error for every failure mode.
    """
    user = await session.scalar(select(User).where(User.email == email))
    if user is None:
        await asyncio.to_thread(passwords.verify_dummy, password)
        return None, False
    matches, needs_rehash = await asyncio.to_thread(passwords.verify, user.password_hash, password)
    if not matches or not user.is_active:
        return None, False
    return user, needs_rehash


async def verify_current_password(passwords: PasswordService, user: User, password: str) -> bool:
    matches, _needs = await asyncio.to_thread(passwords.verify, user.password_hash, password)
    return bool(matches)
