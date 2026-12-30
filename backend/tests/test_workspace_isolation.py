from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import func, select

from app.models import CrawlJob, CrawlTask, Edge, Node, Page, Source, Workspace, WorkspaceNode
from app.services.crawler import CrawlManager, FetchOutcome
from app.services.parser import ParsedPage
from tests.conftest import create_workspace, make_settings, running_client
from tests.test_crawler import FakeCrawlerFetcher, wait_for_job

URL = "https://same.test/article"


def page_html(title: str, description: str, content: str) -> str:
    repeated = (content + " ") * 4
    return (
        "<!doctype html><html lang='ru'><head>"
        f"<title>{title}</title><meta name='description' content='{description}'>"
        "</head><body><main>"
        f"<h1>{title}</h1><p>{repeated}</p>"
        "</main></body></html>"
    )


async def crawl_page(
    client: httpx.AsyncClient,
    workspace_id: str,
    url: str = URL,
    *,
    max_pages: int = 1,
    max_depth: int = 0,
) -> dict[str, Any]:
    started = await client.post(
        f"/api/workspaces/{workspace_id}/crawl",
        json={
            "url": url,
            "max_depth": max_depth,
            "max_pages": max_pages,
            "max_pages_per_domain": max_pages,
            "follow_external": False,
            "request_delay_ms": 250,
        },
    )
    assert started.status_code == 201, started.text
    return await wait_for_job(
        client, started.json()["id"], lambda item: item["status"] in {"completed", "failed"}
    )


def find_page_node(graph: dict[str, Any], url: str = URL) -> dict[str, Any]:
    matches = [node for node in graph["nodes"] if node["type"] == "PAGE" and node["canonical_key"] == url]
    assert len(matches) == 1, matches
    return matches[0]


def ai_response() -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "summary": "Краткий итог по текущему исследованию.",
                                "key_points": ["Пункт"],
                                "topics": ["Тема"],
                                "hypotheses": [],
                            },
                            ensure_ascii=False,
                        )
                    }
                }
            ]
        },
    )


async def test_same_url_is_isolated_between_workspaces_end_to_end(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-isolation")
    directory = tmp_path / "isolation"
    directory.mkdir()
    pages = {URL: {"html": page_html("TITLE_A", "DESC_A", "CONTENT_A")}}
    fetcher = FakeCrawlerFetcher(pages=pages)
    ai_prompts: list[str] = []

    def ai_handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        ai_prompts.append(payload["messages"][1]["content"])
        return ai_response()

    settings = make_settings(
        directory,
        ai_model="test-model",
        ai_base_url="https://ai.test/v1",
    )
    async with running_client(settings, fetcher=fetcher, ai_transport=httpx.MockTransport(ai_handler)) as (
        client,
        app,
    ):
        ws_a = await create_workspace(client, "Исследование A")
        ws_b = await create_workspace(client, "Исследование B")
        ws_c = await create_workspace(client, "Пустое исследование C")
        a_id, b_id, c_id = ws_a["id"], ws_b["id"], ws_c["id"]

        # 1. Workspace A crawls CONTENT_A.
        job_a = await crawl_page(client, a_id)
        assert job_a["status"] == "completed" and job_a["pages_fetched"] == 1

        graph_a = (await client.get("/api/graph", params={"mode": "local", "workspace_id": a_id})).json()
        node_a = find_page_node(graph_a)
        node_id = node_a["id"]
        assert node_a["title"] == "TITLE_A"
        assert "DESC_A" in (node_a["description"] or "")
        assert node_a["meta"].get("crawled") is True
        assert node_a["source_id"]

        detail_a = (await client.get(f"/api/nodes/{node_id}", params={"workspace_id": a_id})).json()
        assert detail_a["page"]["title"] == "TITLE_A"
        assert "CONTENT_A" in detail_a["page"]["text_excerpt"]
        assert "CONTENT_B" not in json.dumps(detail_a, ensure_ascii=False)
        assert [s["workspace_id"] for s in detail_a["sources"]] == [a_id]

        # 2. Workspace B crawls the same URL with different content/state.
        pages[URL] = {"html": page_html("TITLE_B", "DESC_B", "CONTENT_B")}
        job_b = await crawl_page(client, b_id)
        assert job_b["status"] == "completed" and job_b["pages_fetched"] == 1

        graph_a_after_b = (
            await client.get("/api/graph", params={"mode": "local", "workspace_id": a_id})
        ).json()
        graph_b = (await client.get("/api/graph", params={"mode": "local", "workspace_id": b_id})).json()
        node_b = find_page_node(graph_b)
        assert node_b["id"] == node_id  # one global Node, reused across researches
        assert node_a["id"] == node_id
        assert find_page_node(graph_a_after_b)["id"] == node_id
        assert find_page_node(graph_a_after_b)["title"] == "TITLE_A"
        assert node_b["title"] == "TITLE_B"

        async with app.state.session_factory() as session:
            node_count = await session.scalar(
                select(func.count()).select_from(Node).where(Node.canonical_key == URL)
            )
            assert node_count == 1
            global_node = await session.scalar(select(Node).where(Node.id == node_id))
            assert global_node is not None
            assert global_node.title == URL
            assert global_node.description is None
            assert global_node.source_id is None
            assert global_node.meta == {}
            row_count = await session.scalar(
                select(func.count()).select_from(Page).where(Page.node_id == node_id)
            )
            assert row_count == 2

        # 3. Dossiers show only their own workspace state.
        detail_a2 = (await client.get(f"/api/nodes/{node_id}", params={"workspace_id": a_id})).json()
        detail_b = (await client.get(f"/api/nodes/{node_id}", params={"workspace_id": b_id})).json()
        assert detail_a2["page"]["title"] == "TITLE_A"
        assert detail_a2["page"]["description"] == "DESC_A"
        assert "CONTENT_A" in detail_a2["page"]["text_excerpt"]
        assert "CONTENT_B" not in json.dumps(detail_a2, ensure_ascii=False)
        assert detail_a2["node"]["title"] == "TITLE_A"
        assert [s["workspace_id"] for s in detail_a2["sources"]] == [a_id]
        assert [m["workspace_id"] for m in detail_a2["memberships"]] == [a_id]
        assert detail_a2["memberships"][0]["title"] == "Исследование A"
        assert b_id not in json.dumps(detail_a2["memberships"], ensure_ascii=False)
        assert "Исследование B" not in json.dumps(detail_a2["memberships"], ensure_ascii=False)

        assert detail_b["page"]["title"] == "TITLE_B"
        assert detail_b["page"]["description"] == "DESC_B"
        assert "CONTENT_B" in detail_b["page"]["text_excerpt"]
        assert "CONTENT_A" not in json.dumps(detail_b, ensure_ascii=False)
        assert detail_b["node"]["title"] == "TITLE_B"
        assert [s["workspace_id"] for s in detail_b["sources"]] == [b_id]

        # Notes and collections resolve the node title from their own workspace.
        for ws_id, body in ((a_id, "NOTE_A"), (b_id, "NOTE_B")):
            created_note = await client.post(
                f"/api/workspaces/{ws_id}/notes", json={"node_id": node_id, "body": body}
            )
            assert created_note.status_code == 201, created_note.text
        notes_a = (await client.get(f"/api/workspaces/{a_id}/notes")).json()
        notes_b = (await client.get(f"/api/workspaces/{b_id}/notes")).json()
        assert notes_a[0]["node_title"] == "TITLE_A"
        assert notes_b[0]["node_title"] == "TITLE_B"
        collections_b = (await client.get(f"/api/workspaces/{b_id}/collections")).json()
        added_item = await client.post(
            f"/api/collections/{collections_b[0]['id']}/items",
            json={"node_id": node_id, "note": "B item"},
        )
        assert added_item.status_code == 201, added_item.text
        assert added_item.json()["collection"]["items"][0]["title"] == "TITLE_B"
        assert "TITLE_A" not in json.dumps(added_item.json(), ensure_ascii=False)

        # 4. Substituting another workspace_id must not reveal A/B page content.
        detail_c = (await client.get(f"/api/nodes/{node_id}", params={"workspace_id": c_id})).json()
        assert detail_c["page"] is None
        assert detail_c["role"] is None
        assert detail_c["sources"] == []
        assert detail_c["edges"] == []
        assert detail_c["memberships"] == []
        assert detail_c["node"]["title"] == URL
        assert "CONTENT_A" not in json.dumps(detail_c, ensure_ascii=False)
        assert "CONTENT_B" not in json.dumps(detail_c, ensure_ascii=False)
        assert "Исследование A" not in json.dumps(detail_c, ensure_ascii=False)

        # 5. Global graph/dossier never pick arbitrary local titles/content.
        global_graph = (await client.get("/api/graph", params={"mode": "global"})).json()
        global_node = next(node for node in global_graph["nodes"] if node["id"] == node_id)
        assert global_node["title"] == URL
        assert global_node["description"] is None
        assert "CONTENT_A" not in json.dumps(global_node, ensure_ascii=False)
        assert "CONTENT_B" not in json.dumps(global_node, ensure_ascii=False)
        global_detail = (await client.get(f"/api/nodes/{node_id}")).json()
        assert global_detail["page"] is None
        assert global_detail["sources"] == []
        assert global_detail["node"]["title"] == URL
        global_membership_ids = {m["workspace_id"] for m in global_detail["memberships"]}
        assert {a_id, b_id} <= global_membership_ids
        assert "CONTENT_A" not in json.dumps(global_detail, ensure_ascii=False)
        assert "CONTENT_B" not in json.dumps(global_detail, ensure_ascii=False)

        # 6. Local search is scoped; global search uses identity fields only.
        async def local_search(q: str, mode: str, ws: str | None = None) -> dict[str, Any]:
            params: dict[str, str] = {"q": q, "mode": mode}
            if ws:
                params["workspace_id"] = ws
            response = await client.get("/api/search", params=params)
            assert response.status_code == 200
            return response.json()

        assert (await local_search("CONTENT_A", "local", a_id))["count"] >= 1
        assert (await local_search("CONTENT_A", "local", b_id))["count"] == 0
        assert (await local_search("CONTENT_B", "local", b_id))["count"] >= 1
        assert (await local_search("CONTENT_B", "local", a_id))["count"] == 0
        assert (await local_search("TITLE_A", "local", b_id))["count"] == 0
        assert (await local_search("TITLE_B", "local", a_id))["count"] == 0
        assert (await local_search("CONTENT_A", "global"))["count"] == 0
        assert (await local_search("CONTENT_B", "global"))["count"] == 0
        assert (await local_search("same.test", "global"))["count"] >= 1

        # 7. Export contains only the chosen workspace's data.
        export_a = (await client.get(f"/api/workspaces/{a_id}/export", params={"format": "json"})).json()
        export_b = (await client.get(f"/api/workspaces/{b_id}/export", params={"format": "json"})).json()
        export_a_text = json.dumps(export_a, ensure_ascii=False)
        export_b_text = json.dumps(export_b, ensure_ascii=False)
        assert "CONTENT_A" in export_a_text and "TITLE_A" in export_a_text
        assert "CONTENT_B" not in export_a_text and "TITLE_B" not in export_a_text
        assert "CONTENT_B" in export_b_text and "TITLE_B" in export_b_text
        assert "CONTENT_A" not in export_b_text and "TITLE_A" not in export_b_text
        md_a = await client.get(f"/api/workspaces/{a_id}/export", params={"format": "markdown"})
        md_b = await client.get(f"/api/workspaces/{b_id}/export", params={"format": "markdown"})
        assert "CONTENT_A" in md_a.text and "CONTENT_B" not in md_a.text
        assert "CONTENT_B" in md_b.text and "CONTENT_A" not in md_b.text

        # 8. AI analysis receives only current-workspace context.
        analyze_a = await client.post(
            "/api/ai/analyze",
            json={"workspace_id": a_id, "node_id": node_id, "save_note": False},
        )
        analyze_b = await client.post(
            "/api/ai/analyze",
            json={"workspace_id": b_id, "node_id": node_id, "save_note": False},
        )
        assert analyze_a.status_code == 200, analyze_a.text
        assert analyze_b.status_code == 200, analyze_b.text
        assert len(ai_prompts) == 2
        assert "CONTENT_A" in ai_prompts[0] and "TITLE_A" in ai_prompts[0]
        assert "CONTENT_B" not in ai_prompts[0] and "TITLE_B" not in ai_prompts[0]
        assert "CONTENT_B" in ai_prompts[1] and "TITLE_B" in ai_prompts[1]
        assert "CONTENT_A" not in ai_prompts[1] and "TITLE_A" not in ai_prompts[1]
        # Foreign workspace id cannot run AI on someone else's node.
        blocked = await client.post(
            "/api/ai/analyze",
            json={"workspace_id": c_id, "node_id": node_id, "save_note": False},
        )
        assert blocked.status_code == 404
        assert len(ai_prompts) == 2

        # 9. Repeated crawl in A changes A only; B remains byte-for-byte in state.
        pages[URL] = {"html": page_html("TITLE_A2", "DESC_A2", "CONTENT_A2")}
        job_a2 = await crawl_page(client, a_id)
        assert job_a2["status"] == "completed"
        detail_a3 = (await client.get(f"/api/nodes/{node_id}", params={"workspace_id": a_id})).json()
        detail_b2 = (await client.get(f"/api/nodes/{node_id}", params={"workspace_id": b_id})).json()
        assert detail_a3["page"]["title"] == "TITLE_A2"
        assert "CONTENT_A2" in detail_a3["page"]["text_excerpt"]
        assert "CONTENT_B" not in json.dumps(detail_a3, ensure_ascii=False)
        assert detail_b2["page"] == detail_b["page"]
        assert detail_b2["node"]["title"] == "TITLE_B"
        assert "CONTENT_B" in detail_b2["page"]["text_excerpt"]
        assert "CONTENT_A" not in json.dumps(detail_b2, ensure_ascii=False)
        assert "CONTENT_A2" not in json.dumps(detail_b2, ensure_ascii=False)

        # 10. Deleting A keeps B, its page/source, and the shared global Node.
        deleted = await client.delete(f"/api/workspaces/{a_id}")
        assert deleted.status_code == 204
        assert (await client.get(f"/api/workspaces/{a_id}/export")).status_code == 404
        graph_b_after = (
            await client.get("/api/graph", params={"mode": "local", "workspace_id": b_id})
        ).json()
        assert any(node["id"] == node_id and node["title"] == "TITLE_B" for node in graph_b_after["nodes"])
        detail_b3 = (await client.get(f"/api/nodes/{node_id}", params={"workspace_id": b_id})).json()
        assert detail_b3["page"]["title"] == "TITLE_B"
        assert "CONTENT_B" in detail_b3["page"]["text_excerpt"]
        async with app.state.session_factory() as session:
            assert await session.get(Workspace, a_id) is None
            assert await session.get(Workspace, b_id) is not None
            assert await session.get(Node, node_id) is not None
            remaining_pages = (await session.scalars(select(Page).where(Page.node_id == node_id))).all()
            assert len(remaining_pages) == 1
            assert remaining_pages[0].workspace_id == b_id
            assert remaining_pages[0].title == "TITLE_B"
            assert (
                await session.scalar(
                    select(func.count()).select_from(Source).where(Source.workspace_id == a_id)
                )
                == 0
            )
            assert (
                await session.scalar(select(func.count()).select_from(Edge).where(Edge.workspace_id == a_id))
                == 0
            )
            assert (
                await session.scalar(
                    select(func.count()).select_from(WorkspaceNode).where(WorkspaceNode.workspace_id == a_id)
                )
                == 0
            )


async def test_empty_content_and_failed_crawl_keep_workspaces_independent(
    tmp_path: Path,
) -> None:
    directory = tmp_path / "empty-failed"
    directory.mkdir()
    empty_html = "<!doctype html><html><head><title>EMPTY_TITLE</title></head><body></body></html>"
    pages = {URL: {"html": page_html("TITLE_A", "DESC_A", "CONTENT_A")}}
    fetcher = FakeCrawlerFetcher(pages=pages)
    async with running_client(make_settings(directory), fetcher=fetcher) as (client, app):
        ws_a = await create_workspace(client, "A")
        ws_b = await create_workspace(client, "B")
        a_id, b_id = ws_a["id"], ws_b["id"]

        await crawl_page(client, a_id)
        graph_a = (await client.get("/api/graph", params={"mode": "local", "workspace_id": a_id})).json()
        node_id = find_page_node(graph_a)["id"]

        # Empty content in B creates its own page row without touching A.
        pages[URL] = {"html": empty_html}
        await crawl_page(client, b_id)
        detail_a = (await client.get(f"/api/nodes/{node_id}", params={"workspace_id": a_id})).json()
        detail_b = (await client.get(f"/api/nodes/{node_id}", params={"workspace_id": b_id})).json()
        assert detail_b["page"]["title"] == "EMPTY_TITLE"
        assert detail_b["page"]["text_excerpt"] == ""
        assert "CONTENT_A" not in json.dumps(detail_b, ensure_ascii=False)
        assert detail_a["page"]["title"] == "TITLE_A"
        assert "CONTENT_A" in detail_a["page"]["text_excerpt"]

        # Failed crawl in B leaves both previous page states untouched.
        pages[URL] = {"html": "server error", "status": 500}
        failed = await crawl_page(client, b_id)
        assert failed["status"] == "completed"
        assert failed["pages_failed"] == 1
        detail_a2 = (await client.get(f"/api/nodes/{node_id}", params={"workspace_id": a_id})).json()
        detail_b2 = (await client.get(f"/api/nodes/{node_id}", params={"workspace_id": b_id})).json()
        assert detail_a2["page"] == detail_a["page"]
        # A failed check must not overwrite stored content; only availability/freshness change.
        for field in ("title", "description", "text_excerpt", "fetched_at", "word_count", "http_status"):
            assert detail_b2["page"][field] == detail_b["page"][field]
        assert detail_b2["page"]["availability_status"] == "temporary_error"
        assert detail_b2["page"]["freshness_status"] == "stale"
        assert detail_b2["page"]["last_error_code"] == "http_500"

        # Failed crawl in a fresh workspace creates no page and no leak.
        ws_c = await create_workspace(client, "C")
        c_id = ws_c["id"]
        pages[URL] = {"html": "still broken", "status": 500}
        await crawl_page(client, c_id)
        async with app.state.session_factory() as session:
            assert (
                await session.scalar(select(func.count()).select_from(Page).where(Page.workspace_id == c_id))
                == 0
            )
            assert (
                await session.scalar(select(func.count()).select_from(Node).where(Node.canonical_key == URL))
                == 1
            )
        detail_c = (await client.get(f"/api/nodes/{node_id}", params={"workspace_id": c_id})).json()
        assert detail_c["page"] is None
        assert "CONTENT_A" not in json.dumps(detail_c, ensure_ascii=False)


async def test_redirect_final_url_and_content_dedup_are_workspace_scoped(tmp_path: Path) -> None:
    directory = tmp_path / "redirect-dedup"
    directory.mkdir()
    redirect_url = "https://same.test/start"
    final_url = "https://same.test/final"
    # A crawls /start which redirects to /final.
    pages = {
        redirect_url: {
            "html": page_html("TITLE_A", "DESC_A", "CONTENT_A"),
            "final_url": final_url,
        },
    }
    fetcher = FakeCrawlerFetcher(pages=pages)
    async with running_client(make_settings(directory), fetcher=fetcher) as (client, app):
        ws_a = await create_workspace(client, "A redirect")
        ws_b = await create_workspace(client, "B redirect")
        a_id, b_id = ws_a["id"], ws_b["id"]

        await crawl_page(client, a_id, redirect_url)
        graph_a = (await client.get("/api/graph", params={"mode": "local", "workspace_id": a_id})).json()
        node_a = find_page_node(graph_a, final_url)
        node_id = node_a["id"]
        detail_a = (await client.get(f"/api/nodes/{node_id}", params={"workspace_id": a_id})).json()
        assert detail_a["page"]["requested_url"] == redirect_url
        assert detail_a["page"]["final_url"] == final_url

        # B crawls the final URL directly with different content -> same Node.
        pages[final_url] = {"html": page_html("TITLE_B", "DESC_B", "CONTENT_B")}
        await crawl_page(client, b_id, final_url)
        graph_b = (await client.get("/api/graph", params={"mode": "local", "workspace_id": b_id})).json()
        assert find_page_node(graph_b, final_url)["id"] == node_id
        detail_b = (await client.get(f"/api/nodes/{node_id}", params={"workspace_id": b_id})).json()
        assert detail_b["page"]["requested_url"] == final_url
        assert detail_b["page"]["final_url"] == final_url
        assert detail_b["page"]["title"] == "TITLE_B"
        assert "CONTENT_B" in detail_b["page"]["text_excerpt"]
        assert "CONTENT_A" not in json.dumps(detail_b, ensure_ascii=False)
        assert (
            node_id
            == find_page_node(
                (await client.get("/api/graph", params={"mode": "local", "workspace_id": a_id})).json(),
                final_url,
            )["id"]
        )

        # Content-hash dedup must not cross workspace boundaries.
        dup_html = page_html("DUPA", "D", "SHARED_TEXT " + "x " * 30)
        dup_pages = {
            "https://dedup.test/one": {"html": dup_html},
            "https://dedup.test/two": {"html": dup_html},
        }
        ws_c = await create_workspace(client, "C dedup")
        ws_d = await create_workspace(client, "D dedup")
        c_id, d_id = ws_c["id"], ws_d["id"]
        fetcher.pages = dup_pages
        await crawl_page(client, c_id, "https://dedup.test/one")
        await crawl_page(client, c_id, "https://dedup.test/two")
        graph_c = (await client.get("/api/graph", params={"mode": "local", "workspace_id": c_id})).json()
        node_c1 = find_page_node(graph_c, "https://dedup.test/one")
        node_c2 = find_page_node(graph_c, "https://dedup.test/two")
        c2_detail = (await client.get(f"/api/nodes/{node_c2['id']}", params={"workspace_id": c_id})).json()
        assert c2_detail["page"]["meta"].get("duplicate_of") == node_c1["id"]

        # First page in workspace D with same hash is NOT a duplicate of C.
        await crawl_page(client, d_id, "https://dedup.test/two")
        graph_d = (await client.get("/api/graph", params={"mode": "local", "workspace_id": d_id})).json()
        node_d2 = find_page_node(graph_d, "https://dedup.test/two")
        assert node_d2["id"] == node_c2["id"]  # global node reused
        d2_detail = (await client.get(f"/api/nodes/{node_d2['id']}", params={"workspace_id": d_id})).json()
        assert "duplicate_of" not in d2_detail["node"]["meta"]
        assert "duplicate_of" not in (d2_detail["page"]["meta"] or {})
        async with app.state.session_factory() as session:
            c_pages = (await session.scalars(select(Page).where(Page.workspace_id == c_id))).all()
            d_pages = (await session.scalars(select(Page).where(Page.workspace_id == d_id))).all()
            assert len(c_pages) == 2 and len(d_pages) == 1


async def test_manual_semantic_node_context_and_ai_candidates_are_workspace_scoped(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-relations")
    directory = tmp_path / "semantic-ai"
    directory.mkdir()
    prompts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        prompts.append(payload["messages"][1]["content"])
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": json.dumps({"suggestions": []}, ensure_ascii=False)}}]},
        )

    settings = make_settings(directory, ai_model="test-model", ai_base_url="https://ai.test/v1")
    async with running_client(settings, ai_transport=httpx.MockTransport(handler)) as (client, app):
        ws_a = await create_workspace(client, "A")
        ws_b = await create_workspace(client, "B")
        a_id, b_id = ws_a["id"], ws_b["id"]

        for ws_id, marker in ((a_id, "ONLY_A_TOPIC"), (b_id, "ONLY_B_TOPIC")):
            resp = await client.post(
                f"/api/workspaces/{ws_id}/nodes",
                json={
                    "type": "TOPIC",
                    "title": "Общая тема",
                    "description": f"{marker} описание темы.",
                },
            )
            assert resp.status_code == 201, resp.text
        # Second node in each workspace is a focus entity for relation candidates.
        focus_ids: dict[str, str] = {}
        for ws_id, marker in ((a_id, "FOCUS_A"), (b_id, "FOCUS_B")):
            resp = await client.post(
                f"/api/workspaces/{ws_id}/nodes",
                json={
                    "type": "PAGE",
                    "title": f"{marker} страница",
                    "url": "https://focus.test/page",
                    "description": f"{marker} описание страницы.",
                },
            )
            focus_ids[ws_id] = resp.json()["node"]["id"]

        graph_a = (await client.get("/api/graph", params={"mode": "local", "workspace_id": a_id})).json()
        graph_b = (await client.get("/api/graph", params={"mode": "local", "workspace_id": b_id})).json()
        topic_a = next(n for n in graph_a["nodes"] if n["title"] == "Общая тема")
        topic_b = next(n for n in graph_b["nodes"] if n["title"] == "Общая тема")
        assert topic_a["id"] == topic_b["id"]  # global entity reused
        assert "ONLY_A_TOPIC" in (topic_a["description"] or "")
        assert "ONLY_B_TOPIC" in (topic_b["description"] or "")
        assert "ONLY_B_TOPIC" not in json.dumps(topic_a, ensure_ascii=False)
        assert "ONLY_A_TOPIC" not in json.dumps(topic_b, ensure_ascii=False)
        async with app.state.session_factory() as session:
            global_topic = await session.get(Node, topic_a["id"])
            assert global_topic is not None
            assert global_topic.description is None
            assert global_topic.source_id is None

        preview_a = await client.post(
            "/api/ai/relations",
            json={"workspace_id": a_id, "node_id": focus_ids[a_id], "apply": False},
        )
        preview_b = await client.post(
            "/api/ai/relations",
            json={"workspace_id": b_id, "node_id": focus_ids[b_id], "apply": False},
        )
        assert preview_a.status_code == 200 and preview_b.status_code == 200
        assert len(prompts) == 2
        assert "ONLY_A_TOPIC" in prompts[0] and "ONLY_B_TOPIC" not in prompts[0]
        assert "FOCUS_A" in prompts[0] and "FOCUS_B" not in prompts[0]
        assert "ONLY_B_TOPIC" in prompts[1] and "ONLY_A_TOPIC" not in prompts[1]
        assert "FOCUS_B" in prompts[1] and "FOCUS_A" not in prompts[1]


async def test_parallel_persistence_for_two_workspaces_does_not_mix_pages(
    tmp_path: Path,
) -> None:
    directory = tmp_path / "parallel"
    directory.mkdir()
    settings = make_settings(directory)
    fetcher = FakeCrawlerFetcher()
    async with running_client(settings, fetcher=fetcher) as (client, app):
        ws_a = await create_workspace(client, "Parallel A")
        ws_b = await create_workspace(client, "Parallel B")
        a_id, b_id = ws_a["id"], ws_b["id"]
        session_factory = app.state.session_factory
        manager = CrawlManager(settings, session_factory, fetcher=fetcher)

        jobs: list[tuple[str, str]] = []
        async with session_factory() as session:
            for ws_id in (a_id, b_id):
                job = CrawlJob(
                    workspace_id=ws_id,
                    root_url=URL,
                    status="running",
                    max_depth=0,
                    max_pages=1,
                    max_pages_per_domain=1,
                    follow_external=False,
                    request_delay_ms=250,
                )
                session.add(job)
                await session.flush()
                task = CrawlTask(
                    job_id=job.id,
                    url=URL,
                    normalized_url=URL,
                    url_hash=f"hash-{ws_id}",
                    domain="same.test",
                    depth=0,
                    status="running",
                )
                session.add(task)
                await session.flush()
                jobs.append((job.id, task.id))
            await session.commit()

        async def persist(job_id: str, task_id: str, marker: str) -> None:
            parsed = ParsedPage(
                title=f"TITLE_{marker}",
                description=f"DESC_{marker}",
                text=f"CONTENT_{marker} " * 40,
                language="ru",
                canonical_url=URL,
                links=[],
                meta={},
            )
            from app.services.network import FetchResult

            fetched = FetchResult(
                url=URL,
                status_code=200,
                headers={"content-type": "text/html"},
                content=b"<html></html>",
                text="<html></html>",
                content_type="text/html",
            )
            outcome = FetchOutcome("fetched", parsed=parsed, fetched=fetched)
            async with session_factory() as session:
                await manager._apply_outcome_in_session(session, job_id, task_id, outcome)
                await session.commit()

        await asyncio.gather(
            persist(jobs[0][0], jobs[0][1], "A"),
            persist(jobs[1][0], jobs[1][1], "B"),
        )
        # Complete jobs so statuses are realistic.
        async with session_factory() as session:
            for job_id, _ in jobs:
                job = await session.get(CrawlJob, job_id)
                assert job is not None
                job.status = "completed"
            await session.commit()

        graph_a = (await client.get("/api/graph", params={"mode": "local", "workspace_id": a_id})).json()
        graph_b = (await client.get("/api/graph", params={"mode": "local", "workspace_id": b_id})).json()
        node_a = find_page_node(graph_a)
        node_b = find_page_node(graph_b)
        assert node_a["id"] == node_b["id"]
        assert node_a["title"] == "TITLE_A" and node_b["title"] == "TITLE_B"

        detail_a = (await client.get(f"/api/nodes/{node_a['id']}", params={"workspace_id": a_id})).json()
        detail_b = (await client.get(f"/api/nodes/{node_b['id']}", params={"workspace_id": b_id})).json()
        assert "CONTENT_A" in detail_a["page"]["text_excerpt"]
        assert "CONTENT_B" not in json.dumps(detail_a, ensure_ascii=False)
        assert "CONTENT_B" in detail_b["page"]["text_excerpt"]
        assert "CONTENT_A" not in json.dumps(detail_b, ensure_ascii=False)
        async with session_factory() as session:
            assert (
                await session.scalar(select(func.count()).select_from(Node).where(Node.canonical_key == URL))
                == 1
            )
            assert (
                await session.scalar(
                    select(func.count()).select_from(Page).where(Page.node_id == node_a["id"])
                )
                == 2
            )
            assert session_factory is not None
