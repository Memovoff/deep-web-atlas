"""Cross-user isolation across every API and ID-addressed route (0.3.0)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx

from app.models import Collection, CollectionItem, Edge, Source, utcnow
from tests.conftest import (
    create_workspace,
    make_settings,
    register_user,
    running_client,
    running_unsigned_client,
)
from tests.test_workspace_isolation import page_html

URL = "https://isolation.test/secret-page"
BOB_URL = "https://isolation.test/shared-page"
BOB = {
    "email": "bob@example.test",
    "display_name": "Bob",
    "password": "BobPassw0rd!123",
}


async def _new_client(app: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def _crawl(alice: httpx.AsyncClient, workspace_id: str, url: str = URL) -> dict[str, Any]:
    started = await alice.post(
        f"/api/workspaces/{workspace_id}/crawl",
        json={
            "url": url,
            "max_depth": 0,
            "max_pages": 1,
            "max_pages_per_domain": 1,
            "follow_external": False,
            "request_delay_ms": 250,
        },
    )
    assert started.status_code == 201, started.text
    job_id = started.json()["id"]
    for _ in range(200):
        job = (await alice.get(f"/api/crawl/jobs/{job_id}")).json()
        if job["status"] in {"completed", "failed"}:
            assert job["status"] == "completed", job
            return job
        await __import__("asyncio").sleep(0.02)
    raise AssertionError("crawl did not finish")


async def test_cross_user_routes_never_leak_or_mutate_foreign_resources(tmp_path: Path) -> None:
    from tests.test_crawler import FakeCrawlerFetcher

    directory = tmp_path / "multi-user"
    directory.mkdir()
    pages = {
        URL: {"html": page_html("ALICE_SECRET_TITLE", "ALICE_SECRET_DESC", "ALICE_SECRET_CONTENT " * 10)}
    }
    settings = make_settings(directory, scheduler_enabled=False, queue_reconcile_interval_s=0)
    async with running_unsigned_client(settings, fetcher=FakeCrawlerFetcher(pages=pages)) as (
        alice,
        app,
    ):
        alice_data = await register_user(
            alice,
            email="alice@example.test",
            display_name="Alice",
            password="AlicePassw0rd!123",
        )
        ws_a = await create_workspace(alice, "Alice private")
        a_id = ws_a["id"]
        job = await _crawl(alice, a_id)
        graph_a = (await alice.get("/api/graph", params={"mode": "local", "workspace_id": a_id})).json()
        page_node = next(
            node for node in graph_a["nodes"] if node["type"] == "PAGE" and node["canonical_key"] == URL
        )
        node_id = page_node["id"]
        topic = (
            await alice.post(
                f"/api/workspaces/{a_id}/nodes",
                json={"type": "TOPIC", "title": "ALICE_SECRET_TOPIC"},
            )
        ).json()["node"]
        edge = await alice.post(
            f"/api/workspaces/{a_id}/edges",
            json={
                "from_node_id": node_id,
                "to_node_id": topic["id"],
                "type": "MENTIONS",
                "evidence_url": "https://isolation.test/evidence",
                "evidence_snippet": "ALICE_SECRET_EVIDENCE",
            },
        )
        assert edge.status_code == 201, edge.text
        edge_id = edge.json()["edge"]["id"]
        note = await alice.post(
            f"/api/workspaces/{a_id}/notes",
            json={"node_id": node_id, "body": "ALICE_SECRET_NOTE"},
        )
        assert note.status_code == 201
        note_id = note.json()["id"]
        collection = (await alice.get(f"/api/workspaces/{a_id}/collections")).json()[0]
        collection_id = collection["id"]
        snapshot = (await alice.get(f"/api/nodes/{node_id}/history", params={"workspace_id": a_id})).json()
        snapshot_id = snapshot["snapshots"][0]["id"]
        schedule = await alice.put(
            f"/api/workspaces/{a_id}/schedule",
            json={
                "enabled": True,
                "root_url": URL,
                "interval_minutes": 60,
                "timezone": "UTC",
                "max_depth": 0,
                "max_pages": 1,
                "max_pages_per_domain": 1,
                "follow_external": False,
                "request_delay_ms": 250,
            },
        )
        assert schedule.status_code == 200, schedule.text

        # Legacy NULL-workspace artifacts exist in the DB but must stay unreachable.
        async with app.state.session_factory() as session:
            legacy_collection = Collection(
                workspace_id=None,
                name="LEGACY_SECRET_COLLECTION",
                description="legacy",
                is_default=False,
                created_at=utcnow(),
                updated_at=utcnow(),
            )
            legacy_source = Source(
                workspace_id=None,
                node_id=node_id,
                kind="crawl",
                url="https://isolation.test/legacy-source-secret",
                title="LEGACY_SECRET_SOURCE",
                status="retrieved",
                retrieved_at=utcnow(),
            )
            legacy_edge = Edge(
                workspace_id=None,
                from_node_id=node_id,
                to_node_id=topic["id"],
                type="RELATED_TO",
                evidence_url="https://isolation.test/legacy-edge-secret",
                evidence_snippet="LEGACY_SECRET_EDGE",
                detection_method="manual",
                confidence=0.4,
                verification_status="unverified",
                meta={},
                discovered_at=utcnow(),
            )
            session.add_all([legacy_collection, legacy_source, legacy_edge])
            await session.commit()
            legacy_collection_id = legacy_collection.id
            legacy_edge_id = legacy_edge.id

        # Alice also cannot reach NULL-workspace legacy rows.
        assert (await alice.delete(f"/api/collections/{legacy_collection_id}")).status_code == 404
        assert (
            await alice.post(f"/api/collections/{legacy_collection_id}/items", json={"node_id": node_id})
        ).status_code == 404
        assert (
            await alice.get(f"/api/edges/{legacy_edge_id}", params={"workspace_id": a_id})
        ).status_code == 404
        alice_detail = (await alice.get(f"/api/nodes/{node_id}", params={"workspace_id": a_id})).json()
        assert "LEGACY_SECRET" not in json.dumps(alice_detail, ensure_ascii=False)
        alice_global_detail = (await alice.get(f"/api/nodes/{node_id}")).json()
        assert alice_global_detail["sources"] == []
        assert "LEGACY_SECRET" not in json.dumps(alice_global_detail, ensure_ascii=False)
        alice_global_graph = (await alice.get("/api/graph", params={"mode": "global"})).json()
        assert "LEGACY_SECRET" not in json.dumps(alice_global_graph, ensure_ascii=False)

        async with await _new_client(app) as bob:
            bob_data = await register_user(bob, **BOB)
            assert bob_data["user"]["email"] == BOB["email"]
            assert (await bob.get("/api/workspaces")).json() == []
            assert (await bob.get("/api/graph", params={"mode": "global"})).json()["nodes"] == []
            assert (await bob.get("/api/search", params={"q": "ALICE_SECRET", "mode": "global"})).json()[
                "count"
            ] == 0
            assert (await bob.get(f"/api/nodes/{node_id}")).status_code == 404
            assert (await bob.get(f"/api/nodes/{node_id}?workspace_id={a_id}")).status_code == 404
            # Bob creates his own workspace and same shared URL page.
            ws_b = await create_workspace(bob, "Bob private")
            b_id = ws_b["id"]
            bob_node = await bob.post(
                f"/api/workspaces/{b_id}/nodes",
                json={"type": "PAGE", "url": URL, "title": "BOB_LOCAL_TITLE"},
            )
            assert bob_node.status_code == 201, bob_node.text
            assert bob_node.json()["node"]["id"] == node_id
            # Bob cannot attach a guessed node id that only exists in Alice's workspace.
            guessed_attach = await bob.post(f"/api/workspaces/{b_id}/nodes/{topic['id']}/attach")
            assert guessed_attach.status_code == 404
            assert (
                await bob.get(f"/api/nodes/{topic['id']}", params={"workspace_id": b_id})
            ).status_code == 404

            protected_reads = [
                f"/api/workspaces/{a_id}",
                f"/api/workspaces/{a_id}/export",
                f"/api/workspaces/{a_id}/notes",
                f"/api/workspaces/{a_id}/collections",
                f"/api/workspaces/{a_id}/schedule",
                f"/api/workspaces/{a_id}/jobs",
                f"/api/workspaces/{a_id}/review-queue",
                f"/api/workspaces/{a_id}/members",
                f"/api/workspaces/{a_id}/compare?base_job_id={job['id']}&head_job_id={job['id']}",
                f"/api/graph?mode=local&workspace_id={a_id}",
                f"/api/search?mode=local&workspace_id={a_id}&q=ALICE",
                f"/api/nodes/{node_id}?workspace_id={a_id}",
                f"/api/nodes/{node_id}/history?workspace_id={a_id}",
                f"/api/snapshots/{snapshot_id}?workspace_id={a_id}",
                f"/api/edges/{edge_id}?workspace_id={a_id}",
                f"/api/edges/{edge_id}/review-history?workspace_id={a_id}",
                f"/api/edges/{legacy_edge_id}?workspace_id={a_id}",
                f"/api/crawl/jobs/{job['id']}",
            ]
            for path in protected_reads:
                response = await bob.get(path)
                assert response.status_code == 404, (path, response.status_code, response.text)
                assert "ALICE_SECRET" not in response.text

            protected_writes: list[tuple[str, str, dict[str, Any]]] = [
                ("POST", f"/api/workspaces/{a_id}/crawl", {"json": {"url": URL}}),
                ("POST", f"/api/workspaces/{a_id}/notes", {"json": {"body": "INTRUSION"}}),
                ("PATCH", f"/api/workspaces/{a_id}", {"json": {"title": "PWNED"}}),
                ("DELETE", f"/api/workspaces/{a_id}", {}),
                (
                    "POST",
                    f"/api/workspaces/{a_id}/nodes",
                    {"json": {"type": "TOPIC", "title": "INTRUSION"}},
                ),
                (
                    "POST",
                    f"/api/workspaces/{a_id}/nodes/{node_id}/attach",
                    {},
                ),
                (
                    "POST",
                    f"/api/workspaces/{a_id}/edges",
                    {
                        "json": {
                            "from_node_id": node_id,
                            "to_node_id": topic["id"],
                            "type": "MENTIONS",
                            "evidence_url": "https://isolation.test/intrusion",
                        }
                    },
                ),
                (
                    "POST",
                    f"/api/workspaces/{a_id}/edges/review-batch",
                    {"json": {"edge_ids": [edge_id], "action": "confirm"}},
                ),
                (
                    "PATCH",
                    f"/api/edges/{edge_id}?workspace_id={a_id}",
                    {"json": {"verification_status": "confirmed"}},
                ),
                ("PATCH", f"/api/notes/{note_id}", {"json": {"body": "INTRUSION"}}),
                ("DELETE", f"/api/notes/{note_id}", {}),
                ("DELETE", f"/api/collections/{collection_id}", {}),
                (
                    "POST",
                    f"/api/collections/{collection_id}/items",
                    {"json": {"node_id": node_id}},
                ),
                (
                    "DELETE",
                    f"/api/collections/{collection_id}/items/{node_id}",
                    {},
                ),
                ("POST", f"/api/crawl/jobs/{job['id']}/pause", {}),
                ("POST", f"/api/crawl/jobs/{job['id']}/resume", {}),
                ("POST", f"/api/crawl/jobs/{job['id']}/cancel", {}),
                ("POST", f"/api/crawl/jobs/{job['id']}/rerun", {"json": {}}),
                ("DELETE", f"/api/workspaces/{a_id}/schedule", {}),
                ("POST", f"/api/workspaces/{a_id}/schedule/run-now", {}),
                (
                    "PUT",
                    f"/api/workspaces/{a_id}/schedule",
                    {"json": {"root_url": URL, "interval_minutes": 60, "timezone": "UTC"}},
                ),
                (
                    "POST",
                    f"/api/workspaces/{a_id}/members",
                    {"json": {"email": BOB["email"], "role": "owner"}},
                ),
                (
                    "PATCH",
                    f"/api/workspaces/{a_id}/members/{alice_data['user']['id']}",
                    {"json": {"role": "viewer"}},
                ),
                ("DELETE", f"/api/workspaces/{a_id}/members/{alice_data['user']['id']}", {}),
                (
                    "POST",
                    "/api/ai/analyze",
                    {"json": {"workspace_id": a_id, "node_id": node_id, "save_note": True}},
                ),
                (
                    "POST",
                    "/api/ai/relations",
                    {"json": {"workspace_id": a_id, "node_id": node_id, "apply": True}},
                ),
            ]
            for method, path, kwargs in protected_writes:
                response = await bob.request(method, path, **kwargs)
                assert response.status_code == 404, (method, path, response.status_code, response.text)

            # Alice's data is unchanged after all attempted writes.
            assert (await alice.get(f"/api/workspaces/{a_id}")).json()["title"] == "Alice private"
            assert (await alice.get(f"/api/workspaces/{a_id}/notes")).json()[0]["body"] == "ALICE_SECRET_NOTE"
            assert (await alice.get(f"/api/nodes/{node_id}", params={"workspace_id": a_id})).json()["node"][
                "title"
            ] == "ALICE_SECRET_TITLE"
            # Same global Node shared, but local context is strictly per workspace.
            bob_detail = await bob.get(f"/api/nodes/{node_id}", params={"workspace_id": b_id})
            assert bob_detail.status_code == 200
            bob_dump = bob_detail.text
            assert "BOB_LOCAL_TITLE" in bob_dump
            assert "ALICE_SECRET" not in bob_dump
            # Bob's global graph contains the shared node identity but no Alice edges/notes.
            bob_global = (await bob.get("/api/graph", params={"mode": "global"})).json()
            bob_global_dump = json.dumps(bob_global, ensure_ascii=False)
            assert any(node["id"] == node_id for node in bob_global["nodes"])
            assert edge_id not in bob_global_dump
            assert "ALICE_SECRET" not in bob_global_dump
            bob_node_global = (await bob.get(f"/api/nodes/{node_id}")).json()
            assert bob_node_global["sources"] == []
            assert [m["workspace_id"] for m in bob_node_global["memberships"]] == [b_id]
            assert "ALICE_SECRET" not in json.dumps(bob_node_global, ensure_ascii=False)

            # Adding Bob as viewer grants read-only access to that workspace.
            added = await alice.post(
                f"/api/workspaces/{a_id}/members", json={"email": BOB["email"], "role": "viewer"}
            )
            assert added.status_code == 201
            assert (await bob.get(f"/api/workspaces/{a_id}")).status_code == 200
            assert (await bob.get(f"/api/edges/{edge_id}", params={"workspace_id": a_id})).status_code == 200
            assert (
                await bob.post(f"/api/workspaces/{a_id}/notes", json={"body": "read only"})
            ).status_code == 403
            # Removing the membership revokes access immediately.
            assert (
                await alice.delete(f"/api/workspaces/{a_id}/members/{bob_data['user']['id']}")
            ).status_code == 204
            assert (await bob.get(f"/api/workspaces/{a_id}")).status_code == 404
            assert (await bob.get(f"/api/edges/{edge_id}", params={"workspace_id": a_id})).status_code == 404


async def test_export_ignores_collection_items_from_other_workspaces(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    async with running_client(settings) as (client, app):
        ws_a = await create_workspace(client, "Export A")
        ws_b = await create_workspace(client, "Export B")
        a_id, b_id = ws_a["id"], ws_b["id"]
        node_b = (
            await client.post(
                f"/api/workspaces/{b_id}/nodes",
                json={
                    "type": "TOPIC",
                    "title": "B_ONLY_TOPIC",
                    "description": "B_UNIQUE_DESCRIPTION",
                },
            )
        ).json()["node"]
        collections = (await client.get(f"/api/workspaces/{a_id}/collections")).json()
        collection_id = next(item["id"] for item in collections if item["is_default"])
        async with app.state.session_factory() as session:
            session.add(
                CollectionItem(
                    collection_id=collection_id,
                    node_id=node_b["id"],
                    note="B_CROSS_SCOPE_ITEM",
                    added_at=utcnow(),
                )
            )
            await session.commit()

        listed = (await client.get(f"/api/workspaces/{a_id}/collections")).json()
        assert all(not collection["items"] for collection in listed)
        export = await client.get(f"/api/workspaces/{a_id}/export", params={"format": "json"})
        assert export.status_code == 200
        dump = json.dumps(export.json(), ensure_ascii=False)
        assert "B_ONLY_TOPIC" not in dump
        assert "B_UNIQUE_DESCRIPTION" not in dump
        assert "B_CROSS_SCOPE_ITEM" not in dump
        export_b = await client.get(f"/api/workspaces/{b_id}/export", params={"format": "json"})
        assert "B_ONLY_TOPIC" in export_b.text
