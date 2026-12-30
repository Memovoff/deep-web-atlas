"""Workspace membership, role matrix and ownership protection tests (0.3.0)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import select

from app.models import WorkspaceMember
from tests.conftest import (
    create_workspace,
    make_settings,
    register_user,
    running_unsigned_client,
)

B_USER = {"email": "member@example.test", "display_name": "Member User", "password": "MemberPassw0rd!1"}
C_USER = {"email": "viewer@example.test", "display_name": "Viewer User", "password": "ViewerPassw0rd!1"}


async def _new_client(app: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def _patch_member(
    client: httpx.AsyncClient, workspace_id: str, user_id: str, role: str
) -> httpx.Response:
    return await client.patch(f"/api/workspaces/{workspace_id}/members/{user_id}", json={"role": role})


async def test_owner_membership_and_viewer_role_are_enforced(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    async with running_unsigned_client(settings) as (owner, app):
        owner_data = await register_user(
            owner,
            **{
                "email": "owner@example.test",
                "display_name": "Owner User",
                "password": "OwnerPassw0rd!1",
            },
        )
        owner_id = owner_data["user"]["id"]
        ws = await create_workspace(owner, "Role test")
        ws_id = ws["id"]
        assert ws["role"] == "owner"

        members = (await owner.get(f"/api/workspaces/{ws_id}/members")).json()
        assert len(members) == 1
        assert members[0] == {
            "user_id": owner_id,
            "email": "owner@example.test",
            "display_name": "Owner User",
            "role": "owner",
            "created_at": members[0]["created_at"],
            "updated_at": members[0]["updated_at"],
        }
        assert "password" not in str(members).lower()

        # Owner creates reference data.
        note = await owner.post(f"/api/workspaces/{ws_id}/notes", json={"body": "Owner note"})
        assert note.status_code == 201
        note_id = note.json()["id"]
        node_a = await owner.post(
            f"/api/workspaces/{ws_id}/nodes", json={"type": "TOPIC", "title": "Topic A"}
        )
        assert node_a.status_code == 201
        node_b = await owner.post(
            f"/api/workspaces/{ws_id}/nodes", json={"type": "TOPIC", "title": "Topic B"}
        )
        assert node_b.status_code == 201
        edge = await owner.post(
            f"/api/workspaces/{ws_id}/edges",
            json={
                "from_node_id": node_a.json()["node"]["id"],
                "to_node_id": node_b.json()["node"]["id"],
                "type": "RELATED_TO",
                "evidence_url": "https://roles.test/evidence",
                "evidence_snippet": "Evidence",
            },
        )
        assert edge.status_code == 201
        edge_id = edge.json()["edge"]["id"]
        collection = (await owner.get(f"/api/workspaces/{ws_id}/collections")).json()[0]
        collection_id = collection["id"]

        async with await _new_client(app) as viewer:
            viewer_data = await register_user(viewer, **B_USER)
            viewer_id = viewer_data["user"]["id"]

            added = await owner.post(
                f"/api/workspaces/{ws_id}/members", json={"email": B_USER["email"], "role": "viewer"}
            )
            assert added.status_code == 201
            assert added.json()["role"] == "viewer"
            duplicate = await owner.post(
                f"/api/workspaces/{ws_id}/members", json={"email": B_USER["email"], "role": "viewer"}
            )
            assert duplicate.status_code == 409
            unknown = await owner.post(
                f"/api/workspaces/{ws_id}/members",
                json={"email": "nobody@example.test", "role": "viewer"},
            )
            assert unknown.status_code == 404

            listing = (await viewer.get("/api/workspaces")).json()
            assert [item["id"] for item in listing] == [ws_id]
            assert listing[0]["role"] == "viewer"
            assert (await viewer.get(f"/api/workspaces/{ws_id}")).json()["role"] == "viewer"
            assert (await viewer.get(f"/api/workspaces/{ws_id}/notes")).status_code == 200
            assert (await viewer.get(f"/api/workspaces/{ws_id}/collections")).status_code == 200
            assert (await viewer.get(f"/api/workspaces/{ws_id}/export")).status_code == 200
            assert (await viewer.get(f"/api/workspaces/{ws_id}/members")).status_code == 200
            assert (
                await viewer.get("/api/graph", params={"mode": "local", "workspace_id": ws_id})
            ).status_code == 200

            # Viewer is read-only for every mutation surface.
            assert (
                await viewer.post(f"/api/workspaces/{ws_id}/notes", json={"body": "no"})
            ).status_code == 403
            assert (await viewer.patch(f"/api/notes/{note_id}", json={"body": "no"})).status_code == 403
            assert (await viewer.delete(f"/api/notes/{note_id}")).status_code == 403
            assert (
                await viewer.post(f"/api/workspaces/{ws_id}/nodes", json={"type": "TOPIC", "title": "No"})
            ).status_code == 403
            assert (
                await viewer.post(f"/api/workspaces/{ws_id}/collections", json={"name": "No"})
            ).status_code == 403
            assert (
                await viewer.post(
                    f"/api/collections/{collection_id}/items",
                    json={"node_id": node_a.json()["node"]["id"]},
                )
            ).status_code == 403
            assert (await viewer.delete(f"/api/collections/{collection_id}")).status_code == 403
            assert (
                await viewer.patch(
                    f"/api/edges/{edge_id}",
                    params={"workspace_id": ws_id},
                    json={"verification_status": "confirmed"},
                )
            ).status_code == 403
            assert (
                await viewer.post(
                    f"/api/workspaces/{ws_id}/edges/review-batch",
                    json={"edge_ids": [edge_id], "action": "confirm"},
                )
            ).status_code == 403
            assert (
                await viewer.put(
                    f"/api/workspaces/{ws_id}/schedule",
                    json={"root_url": "https://roles.test/", "interval_minutes": 60, "timezone": "UTC"},
                )
            ).status_code == 403
            assert (
                await viewer.post(f"/api/workspaces/{ws_id}/crawl", json={"url": "https://roles.test/"})
            ).status_code == 403
            assert (
                await viewer.patch(f"/api/workspaces/{ws_id}", json={"title": "Hijacked"})
            ).status_code == 403
            assert (await viewer.delete(f"/api/workspaces/{ws_id}")).status_code == 403
            assert (
                await viewer.post(
                    f"/api/workspaces/{ws_id}/members",
                    json={"email": "third@example.test", "role": "viewer"},
                )
            ).status_code == 403
            assert (
                await viewer.patch(f"/api/workspaces/{ws_id}/members/{viewer_id}", json={"role": "owner"})
            ).status_code == 403
            assert (
                await viewer.post(
                    "/api/ai/analyze",
                    json={
                        "workspace_id": ws_id,
                        "node_id": node_a.json()["node"]["id"],
                        "save_note": True,
                    },
                )
            ).status_code == 403

            # Promote to member: research data writes work, admin operations do not.
            promoted = await _patch_member(owner, ws_id, viewer_id, "member")
            assert promoted.status_code == 200 and promoted.json()["role"] == "member"
            assert (
                await viewer.post(f"/api/workspaces/{ws_id}/notes", json={"body": "Member note"})
            ).status_code == 201
            new_node = await viewer.post(
                f"/api/workspaces/{ws_id}/nodes", json={"type": "TOPIC", "title": "Member topic"}
            )
            assert new_node.status_code == 201
            assert (await viewer.patch(f"/api/workspaces/{ws_id}", json={"title": "No"})).status_code == 403
            assert (
                await viewer.post(
                    f"/api/workspaces/{ws_id}/members",
                    json={"email": "third@example.test", "role": "member"},
                )
            ).status_code == 403
            assert (await viewer.delete(f"/api/workspaces/{ws_id}")).status_code == 403

            # Promote to admin: metadata and member/viewer management only.
            admin = await _patch_member(owner, ws_id, viewer_id, "admin")
            assert admin.status_code == 200
            patched = await viewer.patch(f"/api/workspaces/{ws_id}", json={"description": "Admin updated"})
            assert patched.status_code == 200
            assert patched.json()["description"] == "Admin updated"
            assert (await viewer.delete(f"/api/workspaces/{ws_id}")).status_code == 403
            assert (
                await viewer.post(
                    f"/api/workspaces/{ws_id}/members",
                    json={"email": C_USER["email"], "role": "owner"},
                )
            ).status_code == 403
            assert (
                await viewer.post(
                    f"/api/workspaces/{ws_id}/members",
                    json={"email": C_USER["email"], "role": "admin"},
                )
            ).status_code == 403

            async with await _new_client(app) as third:
                await register_user(third, **C_USER)
                added_third = await viewer.post(
                    f"/api/workspaces/{ws_id}/members",
                    json={"email": C_USER["email"], "role": "viewer"},
                )
                assert added_third.status_code == 201
                # Admin cannot modify owner or another admin.
                assert (await _patch_member(viewer, ws_id, owner_id, "viewer")).status_code == 403
                assert (await viewer.delete(f"/api/workspaces/{ws_id}/members/{owner_id}")).status_code == 403
                assert (await _patch_member(viewer, ws_id, viewer_id, "owner")).status_code == 403
                assert (
                    await _patch_member(viewer, ws_id, added_third.json()["user_id"], "member")
                ).status_code == 200
                assert (
                    await viewer.delete(f"/api/workspaces/{ws_id}/members/{added_third.json()['user_id']}")
                ).status_code == 204

            # Last-owner protection and ownership transfer.
            assert (await _patch_member(owner, ws_id, owner_id, "admin")).status_code == 409
            assert (await owner.delete(f"/api/workspaces/{ws_id}/members/{owner_id}")).status_code == 409
            assert (await _patch_member(owner, ws_id, viewer_id, "owner")).status_code == 200
            # Co-owner can demote the original owner; the remaining owner stays.
            assert (await _patch_member(viewer, ws_id, owner_id, "admin")).status_code == 200
            assert (await _patch_member(owner, ws_id, viewer_id, "viewer")).status_code == 403
            assert (await viewer.delete(f"/api/workspaces/{ws_id}/members/{viewer_id}")).status_code == 409
            # Removing a non-owner revokes access immediately.
            assert (await viewer.delete(f"/api/workspaces/{ws_id}/members/{owner_id}")).status_code == 204
            assert (await owner.get(f"/api/workspaces/{ws_id}")).status_code == 404
            assert (await owner.get("/api/workspaces")).status_code == 200
            # Owner can delete the workspace; former member never sees it again.
            assert (await viewer.delete(f"/api/workspaces/{ws_id}")).status_code == 204
            assert (await viewer.get(f"/api/workspaces/{ws_id}")).status_code == 404


async def test_demo_is_shared_read_only_for_other_authenticated_users(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    async with running_unsigned_client(settings) as (owner, app):
        await register_user(
            owner,
            **{
                "email": "demo-owner@example.test",
                "display_name": "Demo Owner",
                "password": "OwnerPassw0rd!1",
            },
        )
        seeded = await owner.post("/api/demo/seed")
        assert seeded.status_code == 200
        demo = seeded.json()["workspace"]
        assert demo["role"] == "owner"
        demo_id = demo["id"]

        async with await _new_client(app) as other:
            await register_user(other, **B_USER)
            listing = (await other.get("/api/workspaces")).json()
            demo_entry = next(item for item in listing if item["id"] == demo_id)
            assert demo_entry["is_demo"] is True and demo_entry["role"] == "viewer"
            assert (await other.get(f"/api/workspaces/{demo_id}")).status_code == 200
            graph = await other.get("/api/graph", params={"mode": "local", "workspace_id": demo_id})
            assert graph.status_code == 200 and graph.json()["nodes"]
            # Demo remains read-only for everyone; other users cannot delete/reset it.
            assert (
                await other.post(f"/api/workspaces/{demo_id}/notes", json={"body": "No"})
            ).status_code == 409
            assert (
                await other.put(
                    f"/api/workspaces/{demo_id}/schedule",
                    json={
                        "root_url": "https://demo-searx.example/",
                        "interval_minutes": 60,
                        "timezone": "UTC",
                    },
                )
            ).status_code == 409
            assert (await other.patch(f"/api/workspaces/{demo_id}", json={"title": "No"})).status_code == 409
            assert (await other.delete(f"/api/workspaces/{demo_id}")).status_code == 403
            assert (await other.post("/api/demo/seed", params={"reset": "true"})).status_code == 403
            # Idempotent seed without reset keeps the existing workspace and does
            # not elevate the second user to owner.
            again = await other.post("/api/demo/seed")
            assert again.status_code == 200 and again.json()["created"] is False
            assert again.json()["workspace"]["role"] == "viewer"
            assert (await other.delete(f"/api/workspaces/{demo_id}")).status_code == 403
            assert (await other.get(f"/api/workspaces/{demo_id}/members")).json()[0][
                "email"
            ] == "demo-owner@example.test"
            # Owner reset keeps ownership and leaves other users as viewers.
            reset = await owner.post("/api/demo/seed", params={"reset": "true"})
            assert reset.status_code == 200, reset.text
            assert reset.json()["reset"] is True
            assert reset.json()["workspace"]["role"] == "owner"
            other_after_reset = next(
                item for item in (await other.get("/api/workspaces")).json() if item["id"] == demo_id
            )
            assert other_after_reset["role"] == "viewer"
            # Original owner can still manage/delete demo.
            assert (await owner.delete(f"/api/workspaces/{demo_id}")).status_code == 204


async def test_concurrent_owner_removals_leave_one_owner_on_sqlite(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    async with running_unsigned_client(settings) as (first, app):
        first_data = await register_user(
            first,
            email="race-owner1@example.test",
            display_name="Race Owner One",
            password="OwnerOnePassw0rd!1",
        )
        first_id = first_data["user"]["id"]
        ws = await create_workspace(first, "Owner race")
        ws_id = ws["id"]
        async with await _new_client(app) as second:
            second_data = await register_user(
                second,
                email="race-owner2@example.test",
                display_name="Race Owner Two",
                password="OwnerTwoPassw0rd!2",
            )
            second_id = second_data["user"]["id"]
            added = await first.post(
                f"/api/workspaces/{ws_id}/members",
                json={"email": "race-owner2@example.test", "role": "owner"},
            )
            assert added.status_code == 201
            first_response, second_response = await asyncio.gather(
                first.delete(f"/api/workspaces/{ws_id}/members/{first_id}"),
                second.delete(f"/api/workspaces/{ws_id}/members/{second_id}"),
            )
            statuses = {
                first_id: first_response.status_code,
                second_id: second_response.status_code,
            }
            assert sorted(statuses.values()) == [204, 409], statuses
            remaining_id = next(user_id for user_id, code in statuses.items() if code == 409)
            async with app.state.session_factory() as session:
                members = (
                    await session.scalars(
                        select(WorkspaceMember).where(WorkspaceMember.workspace_id == ws_id)
                    )
                ).all()
                assert len(members) == 1
                assert members[0].user_id == remaining_id
                assert members[0].role == "owner"
            remaining = first if remaining_id == first_id else second
            removed = second if remaining_id == first_id else first
            remaining_view = await remaining.get(f"/api/workspaces/{ws_id}")
            assert remaining_view.status_code == 200
            assert remaining_view.json()["role"] == "owner"
            assert (await removed.get(f"/api/workspaces/{ws_id}")).status_code == 404
