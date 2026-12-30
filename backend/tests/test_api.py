from __future__ import annotations

from pathlib import Path

import httpx

from app.services.demo import DEMO_WORKSPACE_ID
from tests.conftest import create_workspace, make_settings, running_client

ALL_NODE_TYPES = {"DOMAIN", "WEBSITE", "PAGE", "PROJECT", "ORGANIZATION", "COMMUNITY", "TOPIC", "PERSON"}
ALL_EDGE_TYPES = {
    "LINKS_TO",
    "SAME_DOMAIN",
    "MENTIONS",
    "ABOUT",
    "AUTHORED_BY",
    "REFERENCES",
    "RELATED_TO",
    "HYPOTHESIS",
}


async def test_health_and_system_info(client: httpx.AsyncClient) -> None:
    health = await client.get("/api/health")
    assert health.status_code == 200
    data = health.json()
    assert data["status"] == "healthy"
    assert data["ok"] is True
    assert data["database"] == "sqlite"
    assert data["ai_configured"] is False
    assert data["components"]["database"]["status"] == "healthy"
    assert data["components"]["worker"]["status"] == "healthy"
    assert data["components"]["redis"]["status"] == "disabled"
    system = await client.get("/api/system")
    assert system.status_code == 200
    info = system.json()
    assert info["health"]["status"] == "healthy"
    assert "metrics" in info
    assert info["metrics"]["counters"] is not None
    metrics_response = await client.get("/api/metrics")
    assert metrics_response.status_code == 200
    assert info["limits"]["max_depth"] == 3
    assert info["ai"]["configured"] is False
    assert info["search"]["configured"] is False
    assert "coverage_statement" in info
    assert info["search"]["api_key_env"] == "SEARCH_API_KEY"
    assert info["ai"]["api_key_env"] == "OPENAI_API_KEY"
    assert "sk-" not in str(info)  # no secret values are ever returned
    assert info["crawler"]["mode"] == "inline"
    assert info["crawler"]["robots_txt"] == "enforced"
    assert info["crawler"]["redis"]["connected"] is False
    # Unknown API routes return JSON 404, not the SPA fallback.
    missing = await client.get("/api/does-not-exist")
    assert missing.status_code == 404


async def test_demo_autoseed_is_marked_and_read_only(tmp_path: Path) -> None:
    demo_dir = tmp_path / "demo"
    demo_dir.mkdir()
    settings = make_settings(demo_dir, demo_auto_seed=True)
    async with running_client(settings) as (client, _app):
        workspaces = (await client.get("/api/workspaces")).json()
        assert len(workspaces) == 1
        demo = workspaces[0]
        assert demo["id"] == DEMO_WORKSPACE_ID
        assert demo["is_demo"] is True
        assert "демо" in demo["title"].lower() or "демо" in demo["description"].lower()
        assert demo["stats"]["nodes"] == 21
        assert demo["stats"]["edges"] >= 30
        assert demo["stats"]["collections"] == 1
        assert demo["stats"]["notes"] == 1

        graph_resp = await client.get("/api/graph", params={"mode": "local", "workspace_id": demo["id"]})
        assert graph_resp.status_code == 200
        graph = graph_resp.json()
        nodes = graph["nodes"]
        edges = graph["edges"]
        assert len(nodes) == 21
        assert {node["type"] for node in nodes} == ALL_NODE_TYPES
        assert {edge["type"] for edge in edges} == ALL_EDGE_TYPES
        assert all(node["is_demo"] is True for node in nodes)
        assert all(edge["is_demo"] is True for edge in edges)
        assert graph["meta"]["is_demo"] is True
        assert "Синтетические" in graph["meta"]["coverage_statement"]
        assert all(
            node["url"] is None or ".example" in node["url"] or "demo" in node["url"] for node in nodes
        )
        for edge in edges:
            assert edge["evidence_url"]
            assert edge["detection_method"]
            assert edge["verification_status"] in {"confirmed", "unverified", "hypothesis", "rejected"}
            assert 0.0 <= edge["confidence"] <= 1.0
            assert edge["discovered_at"]
            assert edge["style"] in {"link", "structural", "semantic", "hypothesis"}
            node_ids = {node["id"] for node in nodes}
            assert edge["from_node_id"] in node_ids and edge["to_node_id"] in node_ids
            if edge["type"] == "LINKS_TO":
                assert edge["is_real_link"] is True and edge["style"] == "link"
            elif edge["type"] == "HYPOTHESIS":
                assert edge["is_real_link"] is False and edge["style"] == "hypothesis"
                assert edge["verification_status"] == "hypothesis"
            elif edge["type"] == "SAME_DOMAIN":
                assert edge["style"] == "structural" and edge["is_real_link"] is False
            else:
                assert edge["style"] == "semantic" and edge["is_real_link"] is False

        # Global mode must not mix demo data into real coverage.
        global_graph = (await client.get("/api/graph", params={"mode": "global"})).json()
        assert global_graph["nodes"] == []
        assert global_graph["edges"] == []
        assert global_graph["meta"]["is_demo"] is False

        # Search scoping: local demo sees demo data, global sees none of it.
        local_search = (
            await client.get(
                "/api/search", params={"q": "воздух", "mode": "local", "workspace_id": demo["id"]}
            )
        ).json()
        assert local_search["count"] >= 2
        global_search = (await client.get("/api/search", params={"q": "воздух", "mode": "global"})).json()
        assert global_search["count"] == 0

        # Demo is read-only for graph/research mutations and crawling.
        crawl = await client.post(f"/api/workspaces/{demo['id']}/crawl", json={"url": "https://example.com/"})
        assert crawl.status_code == 409
        note = await client.post(f"/api/workspaces/{demo['id']}/notes", json={"body": "нельзя"})
        assert note.status_code == 409
        node = await client.post(
            f"/api/workspaces/{demo['id']}/nodes", json={"type": "TOPIC", "title": "Нельзя"}
        )
        assert node.status_code == 409
        first_edge = edges[0]
        edge_patch = await client.patch(
            f"/api/edges/{first_edge['id']}",
            params={"workspace_id": demo["id"]},
            json={"verification_status": "rejected"},
        )
        assert edge_patch.status_code == 409
        collection = (await client.get(f"/api/workspaces/{demo['id']}/collections")).json()[0]
        add_item = await client.post(
            f"/api/collections/{collection['id']}/items", json={"node_id": nodes[0]["id"]}
        )
        assert add_item.status_code == 409
        # The demo workspace can still be deleted by the user.
        delete = await client.delete(f"/api/workspaces/{demo['id']}")
        assert delete.status_code == 204
        assert (await client.get("/api/workspaces")).json() == []

        # Reseeding through the endpoint restores it clearly marked.
        reseed = await client.post("/api/demo/seed")
        assert reseed.status_code == 200
        assert reseed.json()["created"] is True
        assert reseed.json()["workspace"]["is_demo"] is True
        again = await client.post("/api/demo/seed")
        assert again.json()["created"] is False


async def test_demo_graph_filters_and_domain_grouping(tmp_path: Path) -> None:
    demo_dir = tmp_path / "demo-filters"
    demo_dir.mkdir()
    async with running_client(make_settings(demo_dir, demo_auto_seed=True)) as (client, _app):
        pages = (
            await client.get(
                "/api/graph",
                params={"mode": "local", "workspace_id": DEMO_WORKSPACE_ID, "node_types": "PAGE"},
            )
        ).json()
        assert pages["nodes"] and all(node["type"] == "PAGE" for node in pages["nodes"])
        assert all(edge["type"] == "LINKS_TO" for edge in pages["edges"])
        assert all(edge["is_real_link"] for edge in pages["edges"])

        only_hypotheses = (
            await client.get(
                "/api/graph",
                params={"mode": "local", "workspace_id": DEMO_WORKSPACE_ID, "edge_types": "hypothesis"},
            )
        ).json()
        assert only_hypotheses["edges"] and all(
            edge["type"] == "HYPOTHESIS" for edge in only_hypotheses["edges"]
        )

        query = (
            await client.get(
                "/api/graph",
                params={"mode": "local", "workspace_id": DEMO_WORKSPACE_ID, "q": "ВОЗДУХ"},
            )
        ).json()
        assert query["nodes"]
        assert any("оздух" in (node["title"] + (node["description"] or "")) for node in query["nodes"])

        grouped = (
            await client.get(
                "/api/graph",
                params={"mode": "local", "workspace_id": DEMO_WORKSPACE_ID, "group": "true"},
            )
        ).json()
        node_ids = {node["id"] for node in grouped["nodes"]}
        cluster_nodes = [node for node in grouped["nodes"] if node["type"] == "CLUSTER"]
        assert len(cluster_nodes) == 4
        assert any(node["id"] == "cluster:demo-searx.example" for node in cluster_nodes)
        searx = next(node for node in cluster_nodes if node["id"] == "cluster:demo-searx.example")
        assert searx["meta"]["members_total"] == 3
        assert searx["meta"]["type_counts"] == {"PAGE": 2, "DOMAIN": 1}
        assert all(
            node["id"] in node_ids
            for edge in grouped["edges"]
            for node in ({"id": edge["from_node_id"]}, {"id": edge["to_node_id"]})
        )
        assert all(edge["from_node_id"] != edge["to_node_id"] for edge in grouped["edges"])
        assert grouped["meta"]["grouped_by_domain"] is True
        assert (
            len(grouped["nodes"]) == 21 - 10 + 4
        )  # 10 page/site/domain nodes collapse into 4 domain clusters

        bad_type = await client.get(
            "/api/graph", params={"mode": "local", "workspace_id": DEMO_WORKSPACE_ID, "node_types": "ALIEN"}
        )
        assert bad_type.status_code == 422
        missing_ws = await client.get("/api/graph", params={"mode": "local"})
        assert missing_ws.status_code == 422


async def test_workspace_research_flow(client: httpx.AsyncClient) -> None:
    ws = await create_workspace(client, "Качество воздуха")
    ws_id = ws["id"]
    assert ws["stats"]["nodes"] == 0
    assert ws["stats"]["collections"] == 1

    patched = await client.patch(
        f"/api/workspaces/{ws_id}", json={"description": "Проверка гипотез", "tags": ["экология"]}
    )
    assert patched.status_code == 200
    assert patched.json()["description"] == "Проверка гипотез"
    assert patched.json()["tags"] == ["экология"]

    # Manual nodes: semantic topic + page with normalized tracking-free URL.
    topic_resp = await client.post(
        f"/api/workspaces/{ws_id}/nodes",
        json={"type": "TOPIC", "title": "Экологический мониторинг", "description": "Наблюдение за воздухом"},
    )
    assert topic_resp.status_code == 201
    topic = topic_resp.json()["node"]
    assert topic["type"] == "TOPIC" and topic["is_demo"] is False

    page_resp = await client.post(
        f"/api/workspaces/{ws_id}/nodes",
        json={
            "type": "PAGE",
            "title": "Качество воздуха: открытые данные",
            "url": "https://example.com/air?utm_source=test&id=7#top",
            "description": "Страница о качестве воздуха и открытых данных.",
        },
    )
    assert page_resp.status_code == 201
    page_node = page_resp.json()["node"]
    assert page_node["url"] == "https://example.com/air?id=7"
    assert page_node["type"] == "PAGE"
    assert page_node["verification_status"] == "unverified"
    duplicate_page = await client.post(
        f"/api/workspaces/{ws_id}/nodes",
        json={"type": "PAGE", "title": "Другое имя", "url": "https://example.com/air?id=7"},
    )
    assert duplicate_page.json()["created"] is False
    assert duplicate_page.json()["node"]["id"] == page_node["id"]
    bad_page = await client.post(f"/api/workspaces/{ws_id}/nodes", json={"type": "PAGE", "title": "Без URL"})
    assert bad_page.status_code == 422
    cluster_attempt = await client.post(
        f"/api/workspaces/{ws_id}/nodes", json={"type": "CLUSTER", "title": "Нельзя"}
    )
    assert cluster_attempt.status_code == 422

    # Notes attached to workspace and node.
    ws_note = await client.post(f"/api/workspaces/{ws_id}/notes", json={"body": "Общая заметка"})
    assert ws_note.status_code == 201
    node_note = await client.post(
        f"/api/workspaces/{ws_id}/notes", json={"node_id": page_node["id"], "body": "Заметка об узле"}
    )
    assert node_note.status_code == 201
    node_note_id = node_note.json()["id"]
    assert node_note.json()["node_title"] == "Качество воздуха: открытые данные"
    filtered = (
        await client.get(f"/api/workspaces/{ws_id}/notes", params={"node_id": page_node["id"]})
    ).json()
    assert len(filtered) == 1 and filtered[0]["body"] == "Заметка об узле"
    edited = await client.patch(f"/api/notes/{node_note_id}", json={"body": "Обновлённая заметка"})
    assert edited.status_code == 200 and edited.json()["body"] == "Обновлённая заметка"
    all_notes = (await client.get(f"/api/workspaces/{ws_id}/notes")).json()
    assert len(all_notes) == 2

    # Collections: default from workspace creation, add/remove items, custom collection.
    collections = (await client.get(f"/api/workspaces/{ws_id}/collections")).json()
    assert len(collections) == 1 and collections[0]["is_default"] is True
    default_collection_id = collections[0]["id"]
    added = await client.post(
        f"/api/collections/{default_collection_id}/items",
        json={"node_id": page_node["id"], "note": "Главный источник"},
    )
    assert added.status_code == 201
    assert added.json()["collection"]["items"][0]["node_id"] == page_node["id"]
    custom = await client.post(
        f"/api/workspaces/{ws_id}/collections", json={"name": "Гипотезы", "description": "Проверить позже"}
    )
    assert custom.status_code == 201
    removed = await client.delete(f"/api/collections/{default_collection_id}/items/{page_node['id']}")
    assert removed.status_code == 204
    after_remove = (await client.get(f"/api/workspaces/{ws_id}/collections")).json()
    default_after = next(item for item in after_remove if item["id"] == default_collection_id)
    assert default_after["items"] == []
    deleted_collection = await client.delete(f"/api/collections/{custom.json()['id']}")
    assert deleted_collection.status_code == 204

    # Manual edges: hypothesis is marked as hypothesis; LINKS_TO cannot be faked manually.
    hyp_resp = await client.post(
        f"/api/workspaces/{ws_id}/edges",
        json={
            "from_node_id": page_node["id"],
            "to_node_id": topic["id"],
            "type": "HYPOTHESIS",
            "evidence_url": "https://example.com/air?id=7",
            "evidence_snippet": "Предположение: страница относится к теме мониторинга",
        },
    )
    assert hyp_resp.status_code == 201
    hypothesis = hyp_resp.json()["edge"]
    assert hypothesis["type"] == "HYPOTHESIS"
    assert hypothesis["verification_status"] == "hypothesis"
    assert hypothesis["style"] == "hypothesis" and hypothesis["is_real_link"] is False
    assert hypothesis["detection_method"] == "manual"
    assert hypothesis["confidence"] == 0.3
    assert hyp_resp.json()["created"] is True
    repeated = await client.post(
        f"/api/workspaces/{ws_id}/edges",
        json={
            "from_node_id": page_node["id"],
            "to_node_id": topic["id"],
            "type": "HYPOTHESIS",
            "evidence_url": "https://example.com/air?id=7",
            "evidence_snippet": "дубль",
        },
    )
    assert repeated.json()["created"] is False
    semantic_resp = await client.post(
        f"/api/workspaces/{ws_id}/edges",
        json={
            "from_node_id": page_node["id"],
            "to_node_id": topic["id"],
            "type": "ABOUT",
            "evidence_url": "https://example.com/air?id=7",
            "evidence_snippet": "Страница посвящена мониторингу воздуха.",
            "confidence": 0.8,
        },
    )
    assert semantic_resp.status_code == 201
    semantic_edge = semantic_resp.json()["edge"]
    assert semantic_edge["type"] == "ABOUT" and semantic_edge["style"] == "semantic"
    assert semantic_edge["verification_status"] == "unverified" and semantic_edge["confidence"] == 0.8

    forbidden = await client.post(
        f"/api/workspaces/{ws_id}/edges",
        json={
            "from_node_id": page_node["id"],
            "to_node_id": topic["id"],
            "type": "LINKS_TO",
            "evidence_url": "https://example.com/air?id=7",
        },
    )
    assert forbidden.status_code == 422
    self_edge = await client.post(
        f"/api/workspaces/{ws_id}/edges",
        json={
            "from_node_id": topic["id"],
            "to_node_id": topic["id"],
            "type": "RELATED_TO",
            "evidence_url": "https://example.com/air?id=7",
        },
    )
    assert self_edge.status_code == 422

    # Graph local view + search.
    graph = (await client.get("/api/graph", params={"mode": "local", "workspace_id": ws_id})).json()
    assert len(graph["nodes"]) == 2 and len(graph["edges"]) == 2
    assert graph["meta"]["is_demo"] is False
    assert "не является полным покрытием" in graph["meta"]["coverage_statement"]
    graph_search = await client.get(
        "/api/graph", params={"mode": "local", "workspace_id": ws_id, "q": "воздух"}
    )
    assert {node["id"] for node in graph_search.json()["nodes"]} == {page_node["id"], topic["id"]}

    edges_hyp = (
        await client.get(
            "/api/graph", params={"mode": "local", "workspace_id": ws_id, "edge_types": "HYPOTHESIS"}
        )
    ).json()
    assert len(edges_hyp["edges"]) == 1 and edges_hyp["edges"][0]["id"] == hypothesis["id"]

    # Node detail with provenance, notes, memberships.
    detail_resp = await client.get(f"/api/nodes/{page_node['id']}", params={"workspace_id": ws_id})
    assert detail_resp.status_code == 200
    detail = detail_resp.json()
    assert detail["node"]["id"] == page_node["id"]
    assert detail["role"] == "discovered"
    assert len(detail["notes"]) == 1 and detail["notes"][0]["body"] == "Обновлённая заметка"
    assert len(detail["sources"]) == 1 and detail["sources"][0]["kind"] == "manual_url"
    assert len(detail["edges"]) == 2
    assert all(edge["evidence_url"].startswith("https://example.com/air") for edge in detail["edges"])
    assert {edge["other_node"]["id"] for edge in detail["edges"]} == {topic["id"]}
    assert detail["memberships"][0]["workspace_id"] == ws_id

    edge_detail = (await client.get(f"/api/edges/{hypothesis['id']}", params={"workspace_id": ws_id})).json()
    assert edge_detail["from"]["id"] == page_node["id"] and edge_detail["to"]["id"] == topic["id"]
    assert len(edge_detail["evidence"]) == 1

    # Edge verification workflow with audit trail and rejected edge filtering.
    patched_edge = await client.patch(
        f"/api/edges/{hypothesis['id']}",
        params={"workspace_id": ws_id},
        json={"verification_status": "rejected", "note": "Не подтвердилось"},
    )
    assert patched_edge.status_code == 200
    assert patched_edge.json()["verification_status"] == "rejected"
    assert patched_edge.json()["meta"]["verification_history"][0]["note"] == "Не подтвердилось"
    without_rejected = (
        await client.get("/api/graph", params={"mode": "local", "workspace_id": ws_id})
    ).json()
    assert len(without_rejected["edges"]) == 1
    with_rejected = (
        await client.get(
            "/api/graph",
            params={"mode": "local", "workspace_id": ws_id, "include_rejected": "true"},
        )
    ).json()
    assert len(with_rejected["edges"]) == 2
    assert (
        await client.patch(
            "/api/edges/missing",
            params={"workspace_id": ws_id},
            json={"verification_status": "confirmed"},
        )
    ).status_code == 404

    # Attach an existing global node to another workspace (from global atlas/search).
    ws2 = await create_workspace(client, "Второе исследование")
    attach = await client.post(f"/api/workspaces/{ws2['id']}/nodes/{page_node['id']}/attach")
    assert attach.status_code == 200
    assert attach.json()["attached"] is True
    attached_graph = (
        await client.get("/api/graph", params={"mode": "local", "workspace_id": ws2["id"]})
    ).json()
    assert len(attached_graph["nodes"]) == 1 and attached_graph["edges"] == []
    # Global search only exposes global identity fields, never a workspace's
    # local title/description. A second workspace attaching the same node does
    # not receive the first workspace's local title/description either.
    global_search = (await client.get("/api/search", params={"q": "ВОЗДУХ", "mode": "global"})).json()
    assert global_search["count"] == 0
    global_identity = (await client.get("/api/search", params={"q": "example.com", "mode": "global"})).json()
    assert global_identity["count"] >= 1
    assert all(result["is_demo"] is False for result in global_identity["results"])
    local_ws2_search = (
        await client.get("/api/search", params={"q": "воздух", "mode": "local", "workspace_id": ws2["id"]})
    ).json()
    assert local_ws2_search["count"] == 0
    local_ws2_identity = (
        await client.get(
            "/api/search", params={"q": "example.com", "mode": "local", "workspace_id": ws2["id"]}
        )
    ).json()
    assert local_ws2_identity["count"] == 1

    # Export JSON and Markdown.
    export_resp = await client.get(f"/api/workspaces/{ws_id}/export", params={"format": "json"})
    assert export_resp.status_code == 200
    assert "attachment" in export_resp.headers["content-disposition"]
    exported = export_resp.json()
    assert exported["format"] == "deep-web-atlas-export/1"
    assert exported["workspace"]["id"] == ws_id
    assert len(exported["nodes"]) == 2 and len(exported["edges"]) == 2
    assert exported["coverage"]["is_demo"] is False
    assert "не является полным покрытием" in exported["coverage"]["statement"]
    assert any(edge["evidence_url"] for edge in exported["edges"])
    markdown_resp = await client.get(f"/api/workspaces/{ws_id}/export", params={"format": "markdown"})
    assert markdown_resp.status_code == 200
    markdown = markdown_resp.text
    assert "# Качество воздуха" in markdown
    assert "Границы покрытия" in markdown
    assert "https://example.com/air?id=7" in markdown
    assert "Обновлённая заметка" in markdown
    assert "ДЕМО-ДАННЫЕ" not in markdown
    bad_format = await client.get(f"/api/workspaces/{ws_id}/export", params={"format": "pdf"})
    assert bad_format.status_code == 422

    # Cleanup.
    assert (await client.delete(f"/api/notes/{node_note_id}")).status_code == 204
    assert (await client.delete(f"/api/workspaces/{ws_id}")).status_code == 204
    assert (await client.get(f"/api/workspaces/{ws_id}")).status_code == 404
    assert (await client.get(f"/api/workspaces/{ws_id}/export")).status_code == 404


async def test_demo_export_marked_as_demo(tmp_path: Path) -> None:
    demo_dir = tmp_path / "demo-export"
    demo_dir.mkdir()
    async with running_client(make_settings(demo_dir, demo_auto_seed=True)) as (client, _app):
        md = await client.get(f"/api/workspaces/{DEMO_WORKSPACE_ID}/export", params={"format": "markdown"})
        assert md.status_code == 200
        assert "ДЕМО-ДАННЫЕ" in md.text
        assert ".example" in md.text
        exported = await client.get(f"/api/workspaces/{DEMO_WORKSPACE_ID}/export", params={"format": "json"})
        data = exported.json()
        assert data["coverage"]["is_demo"] is True
        assert all(node["is_demo"] is True for node in data["nodes"])
        assert all(edge["is_demo"] is True for edge in data["edges"])


async def test_crawl_request_validation_blocks_unsafe_and_out_of_range(client: httpx.AsyncClient) -> None:
    ws = await create_workspace(client, "Проверка валидации")
    ws_id = ws["id"]
    for url in (
        "http://127.0.0.1/",
        "http://localhost/",
        "http://[::1]/",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.5/",
        "file:///etc/passwd",
        "http://user:pass@example.com/",
    ):
        response = await client.post(f"/api/workspaces/{ws_id}/crawl", json={"url": url})
        assert response.status_code == 422, (url, response.text)
        assert "проверкой безопасности" in response.json()["detail"]

    too_deep = await client.post(
        f"/api/workspaces/{ws_id}/crawl", json={"url": "https://example.com/", "max_depth": 4}
    )
    assert too_deep.status_code == 422 and "Глубина" in too_deep.json()["detail"]
    too_many = await client.post(
        f"/api/workspaces/{ws_id}/crawl", json={"url": "https://example.com/", "max_pages": 51}
    )
    assert too_many.status_code == 422 and "Лимит страниц" in too_many.json()["detail"]
    delay = await client.post(
        f"/api/workspaces/{ws_id}/crawl",
        json={"url": "https://example.com/", "request_delay_ms": 50},
    )
    assert delay.status_code == 422 and "Задержка" in delay.json()["detail"]
    invalid_json = await client.post(
        f"/api/workspaces/{ws_id}/crawl", json={"url": "https://example.com/", "max_depth": -1}
    )
    assert invalid_json.status_code == 422
    assert invalid_json.json()["detail"].startswith("Некорректные параметры запроса")
    # No jobs were created by rejected requests.
    jobs = (await client.get(f"/api/workspaces/{ws_id}/jobs")).json()
    assert jobs == []


async def test_web_search_and_ai_unconfigured_do_not_break_base(client: httpx.AsyncClient) -> None:
    ws = await create_workspace(client, "Без ключей")
    web = await client.get("/api/search/web", params={"q": "test"})
    assert web.status_code == 200
    assert web.json()["configured"] is False and web.json()["results"] == []
    assert "SEARCH_PROVIDER" in web.json()["notice"]
    status = (await client.get("/api/ai/status")).json()
    assert status["configured"] is False
    page = await client.post(
        f"/api/workspaces/{ws['id']}/nodes",
        json={"type": "PAGE", "title": "Страница", "url": "https://example.com/page"},
    )
    node_id = page.json()["node"]["id"]
    analyze = await client.post("/api/ai/analyze", json={"workspace_id": ws["id"], "node_id": node_id})
    assert analyze.status_code == 503
    assert "не настроен" in analyze.json()["detail"]
    relations = await client.post("/api/ai/relations", json={"workspace_id": ws["id"], "node_id": node_id})
    assert relations.status_code == 503
