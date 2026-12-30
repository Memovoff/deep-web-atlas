"""Central server-side workspace authorization policy (0.3.0).

Every API/DTO route resolves a workspace from an authenticated user's explicit
membership (or implicit read-only viewer access to the synthetic demo), then
checks a named permission from the role matrix below. Non-members receive the
same 404 as a missing resource to avoid cross-tenant existence disclosure.
"""

from __future__ import annotations

from typing import Literal

from fastapi import HTTPException
from sqlalchemy import and_, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ..enums import WorkspaceRole
from ..models import (
    CrawlJob,
    CrawlSchedule,
    User,
    Workspace,
    WorkspaceMember,
)

Permission = Literal["read", "write", "manage_workspace", "manage_members", "delete"]

MUTATION_BLOCKED_DEMO = (
    "Демо-исследование доступно только для просмотра. Создайте новое исследование, чтобы добавлять данные."
)

WRITE_ROLES = frozenset({WorkspaceRole.MEMBER.value, WorkspaceRole.ADMIN.value, WorkspaceRole.OWNER.value})


async def lock_workspace_for_authorization(
    session: AsyncSession,
    workspace_id: str,
    *,
    fresh_transaction: bool = False,
) -> None:
    """Serialize authorization-sensitive workspace mutations across DBs.

    PostgreSQL takes a row lock on the workspace row; SQLite ignores
    SELECT ... FOR UPDATE, so we acquire its write lock with a real UPDATE.
    Callers acquire this lock before child rows (members: workspace_members;
    scheduler: crawl_schedules/reservations/crawl_jobs; crawler: crawl_jobs/
    tasks/snapshots/pages; AI: notes/edges) and hold it until commit, keeping a
    single workspace -> children lock order and preventing authorization races
    and deadlocks.

    With ``fresh_transaction`` the caller's preliminary read transaction is
    closed first, so SQLite starts a write transaction instead of trying to
    upgrade an old WAL snapshot. Membership handlers, demo seed/reset, crawler
    prepare/claim/outcome persistence, scheduler claim/update, AI write paths
    and the API write handlers for notes, collections, crawl state, schedules,
    graph mutations and review batches use this helper with a fresh transaction
    before re-reading authorization state. Callers must reload mutable ORM
    resources after acquiring the lock (with ``populate_existing=True`` when the
    instance may already be in the session identity map).
    """
    if fresh_transaction and session.in_transaction():
        await session.commit()
    dialect = session.get_bind().dialect.name
    if dialect == "sqlite":
        await session.execute(
            update(Workspace)
            .where(Workspace.id == workspace_id)
            .values(updated_at=Workspace.updated_at)
            .execution_options(synchronize_session=False)
        )
    else:
        await session.execute(select(Workspace.id).where(Workspace.id == workspace_id).with_for_update())


ROLE_PERMISSIONS: dict[str, frozenset[str]] = {
    WorkspaceRole.VIEWER.value: frozenset({"read"}),
    WorkspaceRole.MEMBER.value: frozenset({"read", "write"}),
    WorkspaceRole.ADMIN.value: frozenset({"read", "write", "manage_workspace", "manage_members"}),
    WorkspaceRole.OWNER.value: frozenset({"read", "write", "manage_workspace", "manage_members", "delete"}),
}


def parse_role(value: str | None) -> WorkspaceRole | None:
    if not value:
        return None
    try:
        return WorkspaceRole(value)
    except ValueError:
        return None


def role_has_permission(role: WorkspaceRole | str | None, permission: Permission) -> bool:
    if role is None:
        return False
    value = role.value if isinstance(role, WorkspaceRole) else str(role)
    return permission in ROLE_PERMISSIONS.get(value, frozenset())


def ensure_permission(role: WorkspaceRole, permission: Permission) -> None:
    if not role_has_permission(role, permission):
        raise HTTPException(status_code=403, detail="Недостаточно прав для этого действия")


async def explicit_workspace_role(
    session: AsyncSession, workspace_id: str, user_id: str
) -> WorkspaceRole | None:
    role = await session.scalar(
        select(WorkspaceMember.role).where(
            WorkspaceMember.workspace_id == workspace_id,
            WorkspaceMember.user_id == user_id,
        )
    )
    return parse_role(role)


async def effective_workspace_role(
    session: AsyncSession, workspace: Workspace, user: User
) -> WorkspaceRole | None:
    # Re-read the actor, including is_active: request auth may have loaded the
    # User before the workspace lock was acquired (expire_on_commit=False keeps
    # that instance in the identity map). populate_existing makes the check see
    # the committed state under the current lock transaction.
    fresh_user = await session.get(User, user.id, populate_existing=True)
    if fresh_user is None or not fresh_user.is_active:
        return None
    role = await explicit_workspace_role(session, workspace.id, fresh_user.id)
    if role is not None:
        return role
    if workspace.is_demo:
        return WorkspaceRole.VIEWER
    return None


async def resolve_workspace_access(
    session: AsyncSession,
    workspace_id: str,
    user: User,
    *,
    not_found_detail: str = "Исследование не найдено",
) -> tuple[Workspace, WorkspaceRole]:
    workspace = await session.get(Workspace, workspace_id, populate_existing=True)
    if workspace is None:
        raise HTTPException(status_code=404, detail=not_found_detail)
    role = await effective_workspace_role(session, workspace, user)
    if role is None:
        # Do not distinguish an unknown workspace from somebody else's workspace.
        raise HTTPException(status_code=404, detail=not_found_detail)
    return workspace, role


async def require_workspace_read(
    session: AsyncSession,
    workspace_id: str,
    user: User,
    *,
    not_found_detail: str = "Исследование не найдено",
) -> tuple[Workspace, WorkspaceRole]:
    return await resolve_workspace_access(session, workspace_id, user, not_found_detail=not_found_detail)


async def require_workspace_write(
    session: AsyncSession,
    workspace_id: str,
    user: User,
    *,
    demo_blocked: bool = True,
    demo_detail: str = MUTATION_BLOCKED_DEMO,
    not_found_detail: str = "Исследование не найдено",
) -> tuple[Workspace, WorkspaceRole]:
    workspace, role = await resolve_workspace_access(
        session, workspace_id, user, not_found_detail=not_found_detail
    )
    if demo_blocked and workspace.is_demo:
        raise HTTPException(status_code=409, detail=demo_detail)
    ensure_permission(role, "write")
    return workspace, role


async def require_workspace_admin(
    session: AsyncSession,
    workspace_id: str,
    user: User,
    *,
    permission: Permission = "manage_workspace",
    demo_blocked: bool = True,
    demo_detail: str = MUTATION_BLOCKED_DEMO,
    not_found_detail: str = "Исследование не найдено",
) -> tuple[Workspace, WorkspaceRole]:
    workspace, role = await resolve_workspace_access(
        session, workspace_id, user, not_found_detail=not_found_detail
    )
    if demo_blocked and workspace.is_demo:
        raise HTTPException(status_code=409, detail=demo_detail)
    ensure_permission(role, permission)
    return workspace, role


async def require_workspace_owner(
    session: AsyncSession,
    workspace_id: str,
    user: User,
    *,
    not_found_detail: str = "Исследование не найдено",
) -> tuple[Workspace, WorkspaceRole]:
    workspace, role = await resolve_workspace_access(
        session, workspace_id, user, not_found_detail=not_found_detail
    )
    ensure_permission(role, "delete")
    return workspace, role


async def require_resource_workspace(
    session: AsyncSession,
    workspace_id: str | None,
    user: User,
    *,
    not_found_detail: str,
    permission: Permission = "read",
    demo_blocked: bool = False,
    demo_detail: str = MUTATION_BLOCKED_DEMO,
) -> tuple[Workspace, WorkspaceRole]:
    if not workspace_id:
        raise HTTPException(status_code=404, detail=not_found_detail)
    workspace = await session.get(Workspace, workspace_id, populate_existing=True)
    if workspace is None:
        raise HTTPException(status_code=404, detail=not_found_detail)
    role = await effective_workspace_role(session, workspace, user)
    if role is None:
        raise HTTPException(status_code=404, detail=not_found_detail)
    if demo_blocked and workspace.is_demo:
        raise HTTPException(status_code=409, detail=demo_detail)
    ensure_permission(role, permission)
    return workspace, role


async def accessible_workspaces(
    session: AsyncSession,
    user: User,
    *,
    include_demo: bool = True,
) -> list[tuple[Workspace, WorkspaceRole]]:
    stmt = (
        select(Workspace, WorkspaceMember.role)
        .outerjoin(
            WorkspaceMember,
            and_(
                WorkspaceMember.workspace_id == Workspace.id,
                WorkspaceMember.user_id == user.id,
            ),
        )
        .where(or_(WorkspaceMember.user_id == user.id, Workspace.is_demo.is_(True)))
        .order_by(Workspace.updated_at.desc(), Workspace.title.asc())
    )
    rows = (await session.execute(stmt)).all()
    result: list[tuple[Workspace, WorkspaceRole]] = []
    for workspace, raw_role in rows:
        if not include_demo and workspace.is_demo:
            continue
        role = parse_role(raw_role)
        if role is None:
            if workspace.is_demo:
                role = WorkspaceRole.VIEWER
            else:
                continue
        result.append((workspace, role))
    return result


async def accessible_workspace_ids(
    session: AsyncSession,
    user: User,
    *,
    include_demo: bool = False,
    require_write: bool = False,
) -> list[str]:
    if not user.is_active:
        return []
    membership_condition = and_(
        WorkspaceMember.workspace_id == Workspace.id,
        WorkspaceMember.user_id == user.id,
    )
    stmt = select(Workspace.id).outerjoin(WorkspaceMember, membership_condition)
    if include_demo:
        stmt = stmt.where(or_(WorkspaceMember.user_id == user.id, Workspace.is_demo.is_(True)))
    else:
        stmt = stmt.where(WorkspaceMember.user_id == user.id, Workspace.is_demo.is_(False))
    if require_write:
        stmt = stmt.where(WorkspaceMember.role.in_(list(WRITE_ROLES)))
    return list(dict.fromkeys((await session.scalars(stmt)).all()))


async def workspace_has_active_writer(session: AsyncSession, workspace_id: str) -> bool:
    row = await session.scalar(
        select(WorkspaceMember.user_id)
        .join(User, User.id == WorkspaceMember.user_id)
        .where(
            WorkspaceMember.workspace_id == workspace_id,
            WorkspaceMember.role.in_(list(WRITE_ROLES)),
            User.is_active.is_(True),
        )
        .limit(1)
    )
    return row is not None


async def authorize_workspace_actor(
    session: AsyncSession,
    workspace_id: str,
    actor_user_id: str,
) -> tuple[bool, str]:
    """Check that an actor is active and still has write access to the workspace."""
    workspace = await session.get(Workspace, workspace_id, populate_existing=True)
    if workspace is None:
        return False, "workspace_missing"
    if workspace.is_demo:
        return False, "demo_read_only"
    user = await session.get(User, actor_user_id, populate_existing=True)
    if user is None or not user.is_active:
        return False, "initiator_inactive"
    role = await explicit_workspace_role(session, workspace_id, actor_user_id)
    if role is None or not role_has_permission(role, "write"):
        return False, "initiator_no_write_access"
    return True, ""


async def authorize_job_execution(session: AsyncSession, job: CrawlJob) -> tuple[bool, str]:
    """Revalidate a job's initiating user/workspace before worker execution."""
    if job.created_by_user_id:
        return await authorize_workspace_actor(session, job.workspace_id, job.created_by_user_id)
    workspace = await session.get(Workspace, job.workspace_id)
    if workspace is None:
        return False, "workspace_missing"
    if workspace.is_demo:
        return False, "demo_read_only"
    # Legacy/system jobs without a recorded initiator: preserve pre-0.3 runs if
    # the workspace has no members yet (unclaimed legacy data), otherwise require
    # at least one active writer. Every 0.3 API workspace always has an owner.
    has_member = await session.scalar(
        select(WorkspaceMember.user_id).where(WorkspaceMember.workspace_id == job.workspace_id).limit(1)
    )
    if has_member is None:
        return True, "legacy_unclaimed"
    if await workspace_has_active_writer(session, job.workspace_id):
        return True, "legacy_workspace_writer"
    return False, "workspace_no_active_writer"


async def authorize_schedule_execution(
    session: AsyncSession, schedule: CrawlSchedule, workspace: Workspace
) -> tuple[bool, str]:
    """Revalidate a schedule's initiating user/workspace before dispatch."""
    if workspace.is_demo:
        return False, "demo_read_only"
    if schedule.created_by_user_id:
        return await authorize_workspace_actor(session, workspace.id, schedule.created_by_user_id)
    has_member = await session.scalar(
        select(WorkspaceMember.user_id).where(WorkspaceMember.workspace_id == workspace.id).limit(1)
    )
    if has_member is None:
        return True, "legacy_unclaimed"
    if await workspace_has_active_writer(session, workspace.id):
        return True, "legacy_workspace_writer"
    return False, "workspace_no_active_writer"
