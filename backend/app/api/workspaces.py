"""Workspaces, demo seed, notes, collections, manual graph edits and export."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Response, status
from fastapi.responses import JSONResponse
from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..enums import EdgeType, NodeType, SourceKind, VerificationStatus, WorkspaceRole
from ..models import (
    Collection,
    CollectionItem,
    CrawlJob,
    Node,
    Note,
    User,
    Workspace,
    WorkspaceMember,
    WorkspaceNode,
    utcnow,
)
from ..schemas import (
    CollectionCreate,
    CollectionItemAdd,
    ManualEdgeCreate,
    ManualNodeCreate,
    NoteCreate,
    NoteUpdate,
    WorkspaceCreate,
    WorkspaceMemberAdd,
    WorkspaceMemberUpdate,
    WorkspaceUpdate,
)
from ..services import export as export_service
from ..services.authz import (
    MUTATION_BLOCKED_DEMO,
    accessible_workspace_ids,
    accessible_workspaces,
    explicit_workspace_role,
    lock_workspace_for_authorization,
    require_workspace_admin,
    require_workspace_owner,
    require_workspace_read,
    require_workspace_write,
)
from ..services.demo import DEMO_WORKSPACE_ID, seed_demo
from ..services.graph import (
    edge_public,
    ensure_edge,
    ensure_node,
    ensure_source,
    ensure_workspace_node,
    get_node_context,
    iso_utc,
    load_node_contexts,
    node_public,
    safe_site,
    workspace_stats,
)
from ..services.urls import InvalidURL, hostname_of, normalize_url, site_domain
from .deps import CurrentUserDep, SessionDep

router = APIRouter(prefix="/api", tags=["workspaces"])


async def workspace_payload(
    session: AsyncSession, workspace: Workspace, role: WorkspaceRole | str | None = None
) -> dict[str, Any]:
    stats = await workspace_stats(session, workspace.id)
    last_job = await session.scalar(
        select(CrawlJob)
        .where(CrawlJob.workspace_id == workspace.id)
        .order_by(CrawlJob.created_at.desc())
        .limit(1)
    )
    return {
        "id": workspace.id,
        "title": workspace.title,
        "query": workspace.query,
        "description": workspace.description,
        "seed_url": workspace.seed_url,
        "status": workspace.status,
        "is_demo": workspace.is_demo,
        "role": role.value if isinstance(role, WorkspaceRole) else role,
        "tags": workspace.tags or [],
        "created_at": iso_utc(workspace.created_at),
        "updated_at": iso_utc(workspace.updated_at),
        "stats": stats,
        "last_job": (
            {
                "id": last_job.id,
                "status": last_job.status,
                "pages_fetched": last_job.pages_fetched,
                "pages_failed": last_job.pages_failed,
                "pages_skipped": last_job.pages_skipped,
                "max_pages": last_job.max_pages,
                "updated_at": iso_utc(last_job.updated_at),
            }
            if last_job
            else None
        ),
    }


@router.get("/workspaces")
async def list_workspaces(session: SessionDep, user: CurrentUserDep) -> list[dict[str, Any]]:
    pairs = await accessible_workspaces(session, user, include_demo=True)
    return [await workspace_payload(session, workspace, role) for workspace, role in pairs]


@router.post("/workspaces", status_code=status.HTTP_201_CREATED)
async def create_workspace(
    body: WorkspaceCreate, session: SessionDep, user: CurrentUserDep
) -> dict[str, Any]:
    now = utcnow()
    workspace = Workspace(
        title=body.title,
        query=(body.query or "").strip() or None,
        description=(body.description or "").strip() or None,
        tags=body.tags,
        status="active",
        is_demo=False,
        created_at=now,
        updated_at=now,
    )
    session.add(workspace)
    await session.flush()
    session.add(
        WorkspaceMember(
            workspace_id=workspace.id,
            user_id=user.id,
            role=WorkspaceRole.OWNER.value,
            created_at=now,
            updated_at=now,
        )
    )
    session.add(
        Collection(
            workspace_id=workspace.id,
            name="Избранное",
            description="Сохранённые узлы исследования",
            is_default=True,
            created_at=now,
            updated_at=now,
        )
    )
    await session.commit()
    await session.refresh(workspace)
    return await workspace_payload(session, workspace, WorkspaceRole.OWNER)


@router.get("/workspaces/{workspace_id}")
async def get_workspace(workspace_id: str, session: SessionDep, user: CurrentUserDep) -> dict[str, Any]:
    workspace, role = await require_workspace_read(session, workspace_id, user)
    return await workspace_payload(session, workspace, role)


@router.patch("/workspaces/{workspace_id}")
async def update_workspace(
    workspace_id: str, body: WorkspaceUpdate, session: SessionDep, user: CurrentUserDep
) -> dict[str, Any]:
    await lock_workspace_for_authorization(session, workspace_id, fresh_transaction=True)
    workspace, role = await require_workspace_admin(session, workspace_id, user)
    fields = body.model_fields_set
    if "title" in fields and body.title is not None:
        workspace.title = body.title
    if "query" in fields:
        workspace.query = (body.query or "").strip() or None
    if "description" in fields:
        workspace.description = (body.description or "").strip() or None
    if "tags" in fields and body.tags is not None:
        workspace.tags = body.tags
    workspace.updated_at = utcnow()
    await session.commit()
    await session.refresh(workspace)
    return await workspace_payload(session, workspace, role)


@router.delete("/workspaces/{workspace_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_workspace(workspace_id: str, session: SessionDep, user: CurrentUserDep) -> Response:
    await lock_workspace_for_authorization(session, workspace_id, fresh_transaction=True)
    workspace, _role = await require_workspace_owner(session, workspace_id, user)
    await session.delete(workspace)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/demo/seed")
async def seed_demo_endpoint(
    session: SessionDep, user: CurrentUserDep, reset: bool = False
) -> dict[str, Any]:
    await lock_workspace_for_authorization(session, DEMO_WORKSPACE_ID, fresh_transaction=True)
    fresh_user = await session.get(User, user.id, populate_existing=True)
    if fresh_user is None or not fresh_user.is_active:
        raise HTTPException(status_code=401, detail="Требуется вход")
    existing = await session.get(Workspace, DEMO_WORKSPACE_ID)
    existing_role: WorkspaceRole | None = None
    if existing is not None:
        existing_role = await explicit_workspace_role(session, existing.id, user.id)
        if reset:
            if existing_role != WorkspaceRole.OWNER:
                raise HTTPException(status_code=403, detail="Недостаточно прав для сброса демо-исследования")
        elif existing_role is None:
            any_member = await session.scalar(
                select(WorkspaceMember.user_id).where(WorkspaceMember.workspace_id == existing.id).limit(1)
            )
            if any_member is None:
                # Unclaimed auto-seeded demo: the caller who seeds it becomes owner.
                now = utcnow()
                session.add(
                    WorkspaceMember(
                        workspace_id=existing.id,
                        user_id=user.id,
                        role=WorkspaceRole.OWNER.value,
                        created_at=now,
                        updated_at=now,
                    )
                )
                await session.commit()
                existing_role = WorkspaceRole.OWNER

    workspace, created = await seed_demo(session, reset=reset)
    if created or reset:
        # A fresh/reset demo has no memberships; the owner who created/reset it
        # becomes its explicit owner. Other users keep implicit viewer access.
        role_to_set = WorkspaceRole.OWNER
        member = await session.scalar(
            select(WorkspaceMember)
            .where(
                WorkspaceMember.workspace_id == workspace.id,
                WorkspaceMember.user_id == user.id,
            )
            .execution_options(populate_existing=True)
        )
        if member is None:
            now = utcnow()
            member = WorkspaceMember(
                workspace_id=workspace.id,
                user_id=user.id,
                role=role_to_set.value,
                created_at=now,
                updated_at=now,
            )
            session.add(member)
            await session.commit()
        effective_role = WorkspaceRole(member.role)
    else:
        effective_role = existing_role if existing_role is not None else WorkspaceRole.VIEWER
    return {
        "created": created,
        "reset": reset,
        "workspace": await workspace_payload(session, workspace, effective_role),
    }


# --------------------------------------------------------------------- notes
def _note_payload(note: Note, node_title: str | None = None, node_url: str | None = None) -> dict[str, Any]:
    return {
        "id": note.id,
        "workspace_id": note.workspace_id,
        "node_id": note.node_id,
        "node_title": node_title,
        "node_url": node_url,
        "body": note.body,
        "created_at": iso_utc(note.created_at),
        "updated_at": iso_utc(note.updated_at),
    }


async def _note_node_fields(
    session: AsyncSession, workspace_id: str, node_id: str | None
) -> tuple[str | None, str | None]:
    if not node_id:
        return None, None
    node = await session.get(Node, node_id)
    if node is None:
        return None, None
    ws_node, page = await get_node_context(session, workspace_id, node_id)
    payload = node_public(node, ws_node=ws_node, page=page, local=True)
    return payload["title"], payload["url"]


@router.get("/workspaces/{workspace_id}/notes")
async def list_notes(
    workspace_id: str,
    session: SessionDep,
    user: CurrentUserDep,
    node_id: str | None = None,
) -> list[dict[str, Any]]:
    await require_workspace_read(session, workspace_id, user)
    stmt = select(Note).where(Note.workspace_id == workspace_id)
    if node_id:
        stmt = stmt.where(Note.node_id == node_id)
    notes = (await session.scalars(stmt.order_by(Note.updated_at.desc(), Note.id.asc()))).all()
    node_ids = [note.node_id for note in notes if note.node_id]
    contexts = await load_node_contexts(session, workspace_id, node_ids)
    nodes: dict[str, Node] = {}
    if node_ids:
        rows = (await session.scalars(select(Node).where(Node.id.in_(node_ids)))).all()
        nodes = {node.id: node for node in rows}
    payloads: list[dict[str, Any]] = []
    for note in notes:
        title: str | None = None
        url: str | None = None
        if note.node_id and note.node_id in nodes:
            node = nodes[note.node_id]
            ws_node, page = contexts.get(note.node_id, (None, None))
            public = node_public(node, ws_node=ws_node, page=page, local=True)
            title = public["title"]
            url = public["url"]
        payloads.append(_note_payload(note, title, url))
    return payloads


@router.post("/workspaces/{workspace_id}/notes", status_code=status.HTTP_201_CREATED)
async def create_note(
    workspace_id: str, body: NoteCreate, session: SessionDep, user: CurrentUserDep
) -> dict[str, Any]:
    await lock_workspace_for_authorization(session, workspace_id, fresh_transaction=True)
    workspace, _role = await require_workspace_write(session, workspace_id, user)
    node: Node | None = None
    if body.node_id:
        membership = await session.get(WorkspaceNode, (workspace_id, body.node_id))
        if membership is None:
            raise HTTPException(status_code=404, detail="Узел не найден в этом исследовании")
        node = await session.get(Node, body.node_id)
        if node is None:
            raise HTTPException(status_code=404, detail="Узел не найден")
    now = utcnow()
    note = Note(
        workspace_id=workspace_id,
        node_id=body.node_id,
        body=body.body,
        created_at=now,
        updated_at=now,
    )
    session.add(note)
    workspace.updated_at = now
    await session.commit()
    await session.refresh(note)
    title: str | None = None
    url: str | None = None
    if node is not None:
        ws_node, page = await get_node_context(session, workspace_id, node.id)
        public = node_public(node, ws_node=ws_node, page=page, local=True)
        title, url = public["title"], public["url"]
    return _note_payload(note, title, url)


async def _get_accessible_note_for_write(session: AsyncSession, note_id: str, user: User) -> Note:
    # The pre-lock lookup only identifies the workspace to lock. Reload the
    # note and re-check membership/activity/write access under the workspace
    # lock before returning it to a mutating handler.
    workspace_id = await session.scalar(select(Note.workspace_id).where(Note.id == note_id))
    if workspace_id is None:
        raise HTTPException(status_code=404, detail="Заметка не найдена")
    await lock_workspace_for_authorization(session, workspace_id, fresh_transaction=True)
    note = await session.get(Note, note_id, populate_existing=True)
    if note is None or note.workspace_id != workspace_id:
        raise HTTPException(status_code=404, detail="Заметка не найдена")
    await require_workspace_write(
        session,
        workspace_id,
        user,
        demo_detail=MUTATION_BLOCKED_DEMO,
        not_found_detail="Заметка не найдена",
    )
    return note


@router.patch("/notes/{note_id}")
async def update_note(
    note_id: str, body: NoteUpdate, session: SessionDep, user: CurrentUserDep
) -> dict[str, Any]:
    note = await _get_accessible_note_for_write(session, note_id, user)
    note.body = body.body
    note.updated_at = utcnow()
    await session.commit()
    await session.refresh(note)
    title, url = await _note_node_fields(session, note.workspace_id, note.node_id)
    return _note_payload(note, title, url)


@router.delete("/notes/{note_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_note(note_id: str, session: SessionDep, user: CurrentUserDep) -> Response:
    note = await _get_accessible_note_for_write(session, note_id, user)
    await session.delete(note)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ------------------------------------------------------------------ collections
async def _collection_payload(session: AsyncSession, collection: Collection) -> dict[str, Any]:
    rows = (
        await session.execute(
            select(CollectionItem, Node)
            .join(Node, Node.id == CollectionItem.node_id)
            .join(
                WorkspaceNode,
                and_(
                    WorkspaceNode.node_id == CollectionItem.node_id,
                    WorkspaceNode.workspace_id == collection.workspace_id,
                ),
            )
            .where(CollectionItem.collection_id == collection.id)
            .order_by(CollectionItem.added_at.desc())
        )
    ).all()
    workspace_id = collection.workspace_id
    contexts = (
        await load_node_contexts(session, workspace_id, [node.id for _, node in rows]) if workspace_id else {}
    )
    items: list[dict[str, Any]] = []
    for item, node in rows:
        ws_node, page = contexts.get(node.id, (None, None))
        public = node_public(
            node,
            ws_node=ws_node,
            page=page,
            local=bool(workspace_id),
        )
        items.append(
            {
                "node_id": item.node_id,
                "title": public["title"],
                "type": public["type"],
                "url": public["url"],
                "is_demo": public["is_demo"],
                "verification_status": public["verification_status"],
                "note": item.note,
                "added_at": iso_utc(item.added_at),
            }
        )
    return {
        "id": collection.id,
        "workspace_id": collection.workspace_id,
        "name": collection.name,
        "description": collection.description,
        "is_default": collection.is_default,
        "created_at": iso_utc(collection.created_at),
        "updated_at": iso_utc(collection.updated_at),
        "items": items,
    }


@router.get("/workspaces/{workspace_id}/collections")
async def list_collections(
    workspace_id: str, session: SessionDep, user: CurrentUserDep
) -> list[dict[str, Any]]:
    await require_workspace_read(session, workspace_id, user)
    collections = (
        await session.scalars(
            select(Collection)
            .where(Collection.workspace_id == workspace_id)
            .order_by(Collection.is_default.desc(), Collection.name.asc())
        )
    ).all()
    return [await _collection_payload(session, collection) for collection in collections]


@router.post("/workspaces/{workspace_id}/collections", status_code=status.HTTP_201_CREATED)
async def create_collection(
    workspace_id: str, body: CollectionCreate, session: SessionDep, user: CurrentUserDep
) -> dict[str, Any]:
    await lock_workspace_for_authorization(session, workspace_id, fresh_transaction=True)
    workspace, _role = await require_workspace_write(session, workspace_id, user)
    now = utcnow()
    collection = Collection(
        workspace_id=workspace_id,
        name=body.name,
        description=(body.description or "").strip() or None,
        is_default=False,
        created_at=now,
        updated_at=now,
    )
    session.add(collection)
    workspace.updated_at = now
    await session.commit()
    await session.refresh(collection)
    return await _collection_payload(session, collection)


async def _get_accessible_collection_for_write(
    session: AsyncSession, collection_id: str, user: User
) -> tuple[Collection, Workspace]:
    # Pre-lock scope lookup only; legacy collections with NULL workspace_id
    # have no owning research and remain uniformly 404.
    workspace_id = await session.scalar(select(Collection.workspace_id).where(Collection.id == collection_id))
    if workspace_id is None:
        raise HTTPException(status_code=404, detail="Коллекция не найдена")
    await lock_workspace_for_authorization(session, workspace_id, fresh_transaction=True)
    collection = await session.get(Collection, collection_id, populate_existing=True)
    if collection is None or collection.workspace_id != workspace_id:
        raise HTTPException(status_code=404, detail="Коллекция не найдена")
    workspace, _role = await require_workspace_write(
        session,
        workspace_id,
        user,
        not_found_detail="Коллекция не найдена",
    )
    return collection, workspace


@router.delete("/collections/{collection_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_collection(collection_id: str, session: SessionDep, user: CurrentUserDep) -> Response:
    collection, _workspace = await _get_accessible_collection_for_write(session, collection_id, user)
    await session.delete(collection)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/collections/{collection_id}/items", status_code=status.HTTP_201_CREATED)
async def add_collection_item(
    collection_id: str, body: CollectionItemAdd, session: SessionDep, user: CurrentUserDep
) -> dict[str, Any]:
    collection, workspace = await _get_accessible_collection_for_write(session, collection_id, user)
    membership = await session.get(WorkspaceNode, (workspace.id, body.node_id))
    if membership is None:
        raise HTTPException(status_code=422, detail="Узел не принадлежит этому исследованию")
    item = await session.get(CollectionItem, (collection.id, body.node_id))
    now = utcnow()
    if item is None:
        item = CollectionItem(
            collection_id=collection.id,
            node_id=body.node_id,
            note=(body.note or "").strip() or None,
            added_at=now,
        )
        session.add(item)
    elif body.note is not None:
        item.note = body.note.strip() or None
    collection.updated_at = now
    await session.commit()
    return {
        "collection_id": collection.id,
        "node_id": body.node_id,
        "note": item.note,
        "collection": await _collection_payload(session, collection),
    }


@router.delete("/collections/{collection_id}/items/{node_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_collection_item(
    collection_id: str, node_id: str, session: SessionDep, user: CurrentUserDep
) -> Response:
    await _get_accessible_collection_for_write(session, collection_id, user)
    item = await session.get(CollectionItem, (collection_id, node_id))
    if item is None:
        raise HTTPException(status_code=404, detail="Узел не найден в коллекции")
    await session.delete(item)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ------------------------------------------------------------- manual graph
@router.post("/workspaces/{workspace_id}/nodes", status_code=status.HTTP_201_CREATED)
async def create_manual_node(
    workspace_id: str, body: ManualNodeCreate, session: SessionDep, user: CurrentUserDep
) -> dict[str, Any]:
    await lock_workspace_for_authorization(session, workspace_id, fresh_transaction=True)
    workspace, _role = await require_workspace_write(session, workspace_id, user)
    if body.type == NodeType.CLUSTER:
        raise HTTPException(
            status_code=422, detail="Тип CLUSTER существует только в агрегированном представлении"
        )
    node_type = body.type
    raw_url = (body.url or "").strip() or None
    normalized_url: str | None = None
    domain: str | None = None
    if node_type == NodeType.PAGE:
        if not raw_url:
            raise HTTPException(status_code=422, detail="Для типа PAGE необходим URL")
        try:
            normalized_url = normalize_url(raw_url)
            domain = safe_site(normalized_url)
        except InvalidURL as exc:
            raise HTTPException(status_code=422, detail=exc.message) from exc
        if not domain:
            raise HTTPException(status_code=422, detail="Не удалось определить домен URL")
        canonical_key = normalized_url
    elif node_type == NodeType.DOMAIN:
        try:
            if raw_url:
                normalized_url = normalize_url(raw_url)
                host = hostname_of(normalized_url)
            else:
                host = body.title.strip().lower()
            if not host or " " in host:
                raise InvalidURL("invalid_url", "Укажите домен, например example.com")
            domain = site_domain(host)
        except InvalidURL as exc:
            raise HTTPException(status_code=422, detail=exc.message) from exc
        canonical_key = f"domain:{domain}"
        if not normalized_url:
            try:
                normalized_url = normalize_url(f"https://{domain}/")
            except InvalidURL:
                normalized_url = None
    else:
        if raw_url:
            try:
                normalized_url = normalize_url(raw_url)
            except InvalidURL as exc:
                raise HTTPException(status_code=422, detail=exc.message) from exc
            domain = safe_site(normalized_url)
        canonical_key = f"{node_type.value.lower()}:{body.title.strip().casefold()}"

    input_description = (body.description or "").strip() or None
    node, created = await ensure_node(
        session,
        type=node_type,
        canonical_key=canonical_key,
        title=body.title,
        url=normalized_url,
        domain=domain,
        description=input_description,
        confidence=0.7,
        verification_status=VerificationStatus.UNVERIFIED,
        is_demo=False,
        meta={"manual": True, **({"crawled": False} if node_type == NodeType.PAGE else {})},
    )
    if not created and node.is_demo:
        raise HTTPException(status_code=409, detail="Нельзя изменять демо-узел")
    if node_type == NodeType.DOMAIN and not node.url and normalized_url:
        node.url = normalized_url
    role = "discovered" if node_type == NodeType.PAGE else "manual"
    membership = await session.scalar(
        select(WorkspaceNode).where(
            WorkspaceNode.workspace_id == workspace.id,
            WorkspaceNode.node_id == node.id,
        )
    )
    if membership is None:
        membership, _ = await ensure_workspace_node(
            session,
            workspace.id,
            node.id,
            role=role,
            title=body.title,
            description=input_description,
            confidence=0.7,
            verification_status=VerificationStatus.UNVERIFIED,
            meta={"manual": True, **({"crawled": False} if node_type == NodeType.PAGE else {})},
        )
    else:
        # Existing membership keeps its established title/description: re-adding
        # the same entity in this workspace only fills a missing description.
        if input_description and not membership.description:
            membership.description = input_description
            membership.updated_at = utcnow()
        if membership.confidence is None:
            membership.confidence = 0.7
        if membership.verification_status is None:
            membership.verification_status = VerificationStatus.UNVERIFIED.value
    if normalized_url:
        source = await ensure_source(
            session,
            workspace_id=workspace.id,
            node_id=node.id,
            kind=SourceKind.MANUAL_URL,
            url=normalized_url,
            title=membership.title or body.title,
            status="manual",
            http_status=None,
            content_type=None,
            meta={"manual": True},
        )
        if membership.source_id is None:
            membership.source_id = source.id
    workspace.updated_at = utcnow()
    await session.commit()
    await session.refresh(node)
    _, page = await get_node_context(session, workspace.id, node.id)
    return {
        "node": node_public(node, ws_node=membership, page=page, local=True),
        "created": created,
        "role": membership.role,
    }


@router.post("/workspaces/{workspace_id}/nodes/{node_id}/attach")
async def attach_node(
    workspace_id: str, node_id: str, session: SessionDep, user: CurrentUserDep
) -> dict[str, Any]:
    await lock_workspace_for_authorization(session, workspace_id, fresh_transaction=True)
    workspace, _role = await require_workspace_write(session, workspace_id, user)
    node = await session.get(Node, node_id)
    if node is None:
        raise HTTPException(status_code=404, detail="Узел не найден")
    accessible_ids = await accessible_workspace_ids(session, user, include_demo=True)
    visible_node = (
        await session.scalar(
            select(WorkspaceNode.node_id)
            .where(
                WorkspaceNode.node_id == node.id,
                WorkspaceNode.workspace_id.in_(accessible_ids),
            )
            .limit(1)
        )
        if accessible_ids
        else None
    )
    if visible_node is None:
        raise HTTPException(status_code=404, detail="Узел не найден")
    membership, created = await ensure_workspace_node(
        session,
        workspace.id,
        node.id,
        role="saved",
        confidence=node.confidence,
        verification_status=node.verification_status,
    )
    workspace.updated_at = utcnow()
    await session.commit()
    return {
        "workspace_id": workspace.id,
        "node_id": node.id,
        "attached": created,
        "role": membership.role,
    }


@router.post("/workspaces/{workspace_id}/edges", status_code=status.HTTP_201_CREATED)
async def create_manual_edge(
    workspace_id: str, body: ManualEdgeCreate, session: SessionDep, user: CurrentUserDep
) -> dict[str, Any]:
    await lock_workspace_for_authorization(session, workspace_id, fresh_transaction=True)
    workspace, _role = await require_workspace_write(session, workspace_id, user)
    if body.type in {EdgeType.LINKS_TO, EdgeType.SAME_DOMAIN}:
        raise HTTPException(
            status_code=422,
            detail="Связи LINKS_TO и SAME_DOMAIN добавляются только обходом по первоисточнику",
        )
    if body.from_node_id == body.to_node_id:
        raise HTTPException(status_code=422, detail="Связь узла с самим собой недопустима")
    for node_id in (body.from_node_id, body.to_node_id):
        if await session.get(WorkspaceNode, (workspace.id, node_id)) is None:
            raise HTTPException(status_code=422, detail="Оба узла должны принадлежать исследованию")
    try:
        evidence_url = normalize_url(body.evidence_url)
    except InvalidURL as exc:
        raise HTTPException(status_code=422, detail=exc.message) from exc
    is_hypothesis = body.type == EdgeType.HYPOTHESIS
    default_confidence = 0.3 if is_hypothesis else 0.5
    edge, created = await ensure_edge(
        session,
        workspace_id=workspace.id,
        from_node_id=body.from_node_id,
        to_node_id=body.to_node_id,
        type=body.type,
        evidence_url=evidence_url,
        evidence_snippet=(body.evidence_snippet or "").strip() or None,
        detection_method="manual",
        confidence=body.confidence if body.confidence is not None else default_confidence,
        verification_status=(
            VerificationStatus.HYPOTHESIS if is_hypothesis else VerificationStatus.UNVERIFIED
        ),
        meta={"created_by": "user", "manual": True},
    )
    workspace.updated_at = utcnow()
    await session.commit()
    await session.refresh(edge)
    return {"edge": edge_public(edge), "created": created}


# --------------------------------------------------------------------- export
@router.get("/workspaces/{workspace_id}/export")
async def export_workspace(
    workspace_id: str, session: SessionDep, user: CurrentUserDep, format: str = "json"
) -> Response:
    await require_workspace_read(session, workspace_id, user)
    if format not in {"json", "markdown"}:
        raise HTTPException(status_code=422, detail="Доступны форматы json и markdown")
    payload = await export_service.build_export(session, workspace_id)
    short = workspace_id[:8]
    if format == "markdown":
        markdown = export_service.export_to_markdown(payload)
        return Response(
            content=markdown,
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="atlas-{short}.md"'},
        )
    return JSONResponse(
        content=payload,
        headers={"Content-Disposition": f'attachment; filename="atlas-{short}.json"'},
    )


# ------------------------------------------------------------------- members
def _member_payload(member: WorkspaceMember, user: User) -> dict[str, Any]:
    return {
        "user_id": member.user_id,
        "email": user.email,
        "display_name": user.display_name,
        "role": member.role,
        "created_at": iso_utc(member.created_at),
        "updated_at": iso_utc(member.updated_at),
    }


async def _owner_count(session: AsyncSession, workspace_id: str) -> int:
    return int(
        await session.scalar(
            select(func.count())
            .select_from(WorkspaceMember)
            .where(
                WorkspaceMember.workspace_id == workspace_id,
                WorkspaceMember.role == WorkspaceRole.OWNER.value,
            )
        )
        or 0
    )


@router.get("/workspaces/{workspace_id}/members")
async def list_members(workspace_id: str, session: SessionDep, user: CurrentUserDep) -> list[dict[str, Any]]:
    await require_workspace_read(session, workspace_id, user)
    rows = (
        await session.execute(
            select(WorkspaceMember, User)
            .join(User, User.id == WorkspaceMember.user_id)
            .where(WorkspaceMember.workspace_id == workspace_id)
            .order_by(WorkspaceMember.created_at.asc(), WorkspaceMember.user_id.asc())
        )
    ).all()
    return [_member_payload(member, member_user) for member, member_user in rows]


@router.post("/workspaces/{workspace_id}/members", status_code=status.HTTP_201_CREATED)
async def add_member(
    workspace_id: str,
    body: WorkspaceMemberAdd,
    session: SessionDep,
    user: CurrentUserDep,
) -> dict[str, Any]:
    # Serialize membership changes on the workspace row before re-resolving the
    # actor's role, checking duplicates, or mutating ownership (P0/P1 race).
    await lock_workspace_for_authorization(session, workspace_id, fresh_transaction=True)
    workspace, actor_role = await require_workspace_admin(
        session, workspace_id, user, permission="manage_members"
    )
    if workspace.is_demo:
        raise HTTPException(status_code=409, detail=MUTATION_BLOCKED_DEMO)
    if (
        body.role in {WorkspaceRole.OWNER.value, WorkspaceRole.ADMIN.value}
        and actor_role != WorkspaceRole.OWNER
    ):
        raise HTTPException(
            status_code=403,
            detail="Только владелец может назначать роли владельца и администратора",
        )
    target = await session.scalar(select(User).where(User.email == body.email, User.is_active.is_(True)))
    if target is None:
        raise HTTPException(status_code=404, detail="Пользователь не найден")
    existing = await session.get(WorkspaceMember, (workspace.id, target.id))
    if existing is not None:
        raise HTTPException(status_code=409, detail="Пользователь уже участвует в исследовании")
    now = utcnow()
    member = WorkspaceMember(
        workspace_id=workspace.id,
        user_id=target.id,
        role=body.role,
        created_at=now,
        updated_at=now,
    )
    session.add(member)
    await session.commit()
    return _member_payload(member, target)


@router.patch("/workspaces/{workspace_id}/members/{member_user_id}")
async def update_member(
    workspace_id: str,
    member_user_id: str,
    body: WorkspaceMemberUpdate,
    session: SessionDep,
    user: CurrentUserDep,
) -> dict[str, Any]:
    await lock_workspace_for_authorization(session, workspace_id, fresh_transaction=True)
    workspace, actor_role = await require_workspace_admin(
        session, workspace_id, user, permission="manage_members"
    )
    member = await session.get(WorkspaceMember, (workspace.id, member_user_id))
    if member is None:
        raise HTTPException(status_code=404, detail="Участник не найден")
    if actor_role != WorkspaceRole.OWNER:
        if member.role in {WorkspaceRole.OWNER.value, WorkspaceRole.ADMIN.value} or body.role in {
            WorkspaceRole.OWNER.value,
            WorkspaceRole.ADMIN.value,
        }:
            raise HTTPException(
                status_code=403,
                detail="Только владелец может изменять роли владельца и администратора",
            )
    if (
        member.role == WorkspaceRole.OWNER.value
        and body.role != WorkspaceRole.OWNER.value
        and await _owner_count(session, workspace.id) <= 1
    ):
        raise HTTPException(
            status_code=409,
            detail="В исследовании должен остаться хотя бы один владелец",
        )
    member.role = body.role
    member.updated_at = utcnow()
    await session.commit()
    target = await session.get(User, member_user_id)
    if target is None:  # pragma: no cover - FK integrity makes this unreachable
        raise HTTPException(status_code=404, detail="Участник не найден")
    return _member_payload(member, target)


@router.delete("/workspaces/{workspace_id}/members/{member_user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_member(
    workspace_id: str,
    member_user_id: str,
    session: SessionDep,
    user: CurrentUserDep,
) -> Response:
    await lock_workspace_for_authorization(session, workspace_id, fresh_transaction=True)
    workspace, actor_role = await require_workspace_admin(
        session, workspace_id, user, permission="manage_members"
    )
    member = await session.get(WorkspaceMember, (workspace.id, member_user_id))
    if member is None:
        raise HTTPException(status_code=404, detail="Участник не найден")
    if actor_role != WorkspaceRole.OWNER and member.role in {
        WorkspaceRole.OWNER.value,
        WorkspaceRole.ADMIN.value,
    }:
        raise HTTPException(
            status_code=403,
            detail="Только владелец может удалять владельцев и администраторов",
        )
    if member.role == WorkspaceRole.OWNER.value and await _owner_count(session, workspace.id) <= 1:
        raise HTTPException(
            status_code=409,
            detail="В исследовании должен остаться хотя бы один владелец",
        )
    await session.delete(member)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
