from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx

from app.services.demo import DEMO_WORKSPACE_ID
from tests.conftest import create_workspace, make_settings, running_client


def _ai_settings(tmp_path: Path, monkeypatch: Any, **overrides: Any):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-secret-key")
    return make_settings(
        tmp_path,
        ai_model="test-model",
        ai_base_url="https://ai.test/v1",
        **overrides,
    )


def _chat(content: dict[str, Any] | str, status: int = 200) -> httpx.Response:
    if status != 200:
        return httpx.Response(status, json={"error": {"message": "upstream failed"}})
    text_value = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
    return httpx.Response(200, json={"choices": [{"message": {"content": text_value}}]})


async def test_ai_analyze_validates_output_strips_invented_urls_and_saves_note(
    tmp_path: Path, monkeypatch: Any
) -> None:
    directory = tmp_path / "ai-analyze"
    directory.mkdir()
    captured: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://ai.test/v1/chat/completions"
        assert request.headers["authorization"] == "Bearer sk-test-secret-key"
        payload = json.loads(request.content)
        captured.append(payload)
        return _chat(
            {
                "summary": (
                    "Страница описывает мониторинг воздуха: https://example.com/air. "
                    "Выдуманная ссылка https://fake.example/invented удалена."
                ),
                "key_points": [
                    "Открытые данные станций",
                    "Подробнее на https://evil.example/unknown",
                ],
                "topics": ["Экология", "Мониторинг воздуха", "  Экология  "],
                "hypotheses": ["Возможно, данные обновляются ежедневно."],
                "unexpected_extra_field": "ignored",
            }
        )

    settings = _ai_settings(directory, monkeypatch)
    async with running_client(settings, ai_transport=httpx.MockTransport(handler)) as (client, _app):
        status = (await client.get("/api/ai/status")).json()
        assert status["configured"] is True
        assert status["model"] == "test-model"
        assert status["api_key_env"] == "OPENAI_API_KEY"
        assert "sk-test-secret-key" not in json.dumps(status)

        ws = await create_workspace(client, "AI-анализ")
        page = (
            await client.post(
                f"/api/workspaces/{ws['id']}/nodes",
                json={
                    "type": "PAGE",
                    "title": "Качество воздуха: открытые данные",
                    "url": "https://example.com/air",
                    "description": "Мониторинг качества воздуха в городе. Открытые данные станций.",
                },
            )
        ).json()["node"]

        response = await client.post(
            "/api/ai/analyze",
            json={"workspace_id": ws["id"], "node_id": page["id"], "save_note": True},
        )
        assert response.status_code == 200, response.text
        data = response.json()
        assert data["node_id"] == page["id"]
        assert data["model"] == "test-model"
        assert "https://example.com/air" in data["summary"]
        assert "https://fake.example/invented" not in data["summary"]
        assert "[ссылка удалена: отсутствует в исходных данных]" in data["summary"]
        assert data["key_points"][0] == "Открытые данные станций"
        assert "https://evil.example/unknown" not in data["key_points"][1]
        assert data["topics"] == ["Экология", "Мониторинг воздуха"]
        assert data["hypotheses"] == ["Возможно, данные обновляются ежедневно."]
        assert data["saved_note_id"]
        assert "требует проверки" in data["disclaimer"].lower()

        assert len(captured) == 1
        assert captured[0]["model"] == "test-model"
        messages = captured[0]["messages"]
        assert messages[0]["role"] == "system" and messages[1]["role"] == "user"
        assert "https://example.com/air" in messages[1]["content"]
        assert "Мониторинг качества воздуха" in messages[1]["content"]

        # The draft is stored as a note with a clear disclaimer, not as a source.
        notes = (await client.get(f"/api/workspaces/{ws['id']}/notes")).json()
        assert len(notes) == 1
        note = notes[0]
        assert note["id"] == data["saved_note_id"]
        assert note["node_id"] == page["id"]
        assert "AI-черновик" in note["body"] and "требует проверки" in note["body"]
        assert "https://fake.example/invented" not in note["body"]
        assert "Гипотезы для проверки" in note["body"]

        # Analysis alone never creates graph edges or nodes.
        graph = (await client.get("/api/graph", params={"mode": "local", "workspace_id": ws["id"]})).json()
        assert len(graph["nodes"]) == 1
        assert graph["edges"] == []


async def test_ai_relations_quotes_hypotheses_and_apply(tmp_path: Path, monkeypatch: Any) -> None:
    directory = tmp_path / "ai-relations"
    directory.mkdir()
    calls: list[dict[str, Any]] = []
    payload_suggestions: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        calls.append(payload)
        user_text = payload["messages"][1]["content"]
        # Candidate indices are deterministic: ORGANIZATION sorts before TOPIC.
        if "#1" not in user_text:
            # First test call: derive expected indices from the prompt itself.
            first_line = next(line for line in user_text.splitlines() if line.startswith("[1]"))
            assert "Фонд открытых данных" in first_line
            second_line = next(line for line in user_text.splitlines() if line.startswith("[2]"))
            assert "Экологический мониторинг" in second_line
        return _chat({"suggestions": payload_suggestions})

    settings = _ai_settings(directory, monkeypatch)
    async with running_client(settings, ai_transport=httpx.MockTransport(handler)) as (client, _app):
        ws = await create_workspace(client, "AI-гипотезы")
        focus = (
            await client.post(
                f"/api/workspaces/{ws['id']}/nodes",
                json={
                    "type": "PAGE",
                    "title": "Данные о качестве воздуха",
                    "url": "https://example.com/air",
                    "description": "Открытые данные о качестве воздуха помогают сообществу проверять гипотезы.",
                },
            )
        ).json()["node"]
        org = (
            await client.post(
                f"/api/workspaces/{ws['id']}/nodes",
                json={
                    "type": "ORGANIZATION",
                    "title": "Фонд открытых данных",
                    "description": "Фонд поддерживает гражданские проекты и открытые исследования.",
                },
            )
        ).json()["node"]
        topic = (
            await client.post(
                f"/api/workspaces/{ws['id']}/nodes",
                json={
                    "type": "TOPIC",
                    "title": "Экологический мониторинг",
                    "description": "Сообщество исследователей публикует методику измерений качества воздуха.",
                },
            )
        ).json()["node"]

        payload_suggestions.extend(
            [
                {
                    "candidate_index": 2,
                    "relation_type": "about",
                    "rationale": "Страница раскрывает методику мониторинга.",
                    "evidence_quote": "методику измерений качества воздуха",
                    "confidence": 0.9,
                },
                {
                    "candidate_index": 1,
                    "relation_type": "HYPOTHESIS",
                    "rationale": "Возможна связь с фондом, требует проверки.",
                    "evidence_quote": "Фонд поддерживает гражданские проекты",
                    "confidence": 0.2,
                },
                {
                    "candidate_index": 2,
                    "relation_type": "RELATED_TO",
                    "rationale": "Цитаты нет в исходном тексте.",
                    "evidence_quote": "цитата которой нет в тексте",
                    "confidence": 0.4,
                },
                {
                    "candidate_index": 1,
                    "relation_type": "LINKS_TO",
                    "rationale": "Нельзя выдумывать реальные ссылки.",
                    "evidence_quote": "Фонд поддерживает гражданские проекты",
                    "confidence": 0.9,
                },
                {
                    "candidate_index": 99,
                    "relation_type": "HYPOTHESIS",
                    "rationale": "Несуществующий кандидат.",
                    "evidence_quote": "Открытые данные",
                    "confidence": 0.2,
                },
                {
                    "candidate_index": 2,
                    "relation_type": "ABOUT",
                    "rationale": "Дубликат пары кандидат-тип.",
                    "evidence_quote": "методику измерений качества воздуха",
                    "confidence": 0.4,
                },
            ]
        )

        # 1. Dry-run: validated suggestions are returned, nothing is persisted.
        preview = await client.post(
            "/api/ai/relations",
            json={"workspace_id": ws["id"], "node_id": focus["id"], "apply": False},
        )
        assert preview.status_code == 200, preview.text
        preview_data = preview.json()
        assert preview_data["applied"] is False
        assert preview_data["rejected_count"] == 4
        suggestions = preview_data["suggestions"]
        assert len(suggestions) == 2
        first = suggestions[0]
        assert first["candidate_id"] == topic["id"]
        assert first["candidate_title"] == "Экологический мониторинг"
        assert first["relation_type"] == "ABOUT"
        assert first["proposed_edge_type"] == "HYPOTHESIS"
        assert first["verification_status"] == "hypothesis"
        assert first["confidence"] == 0.45  # provider confidence is clamped
        assert first["evidence_url"] == "https://example.com/air"
        assert first["evidence_quote"] == "методику измерений качества воздуха"
        second = suggestions[1]
        assert second["candidate_id"] == org["id"]
        assert second["relation_type"] == "HYPOTHESIS"
        assert second["confidence"] == 0.2
        assert "гипотезами" in preview_data["disclaimer"].lower()

        graph_before = (
            await client.get("/api/graph", params={"mode": "local", "workspace_id": ws["id"]})
        ).json()
        assert graph_before["edges"] == []

        # 2. Apply: only HYPOTHESIS edges are created with strict provenance.
        applied = await client.post(
            "/api/ai/relations",
            json={"workspace_id": ws["id"], "node_id": focus["id"], "apply": True},
        )
        assert applied.status_code == 200, applied.text
        applied_data = applied.json()
        assert applied_data["applied"] is True
        assert applied_data["applied_count"] == 2
        assert applied_data["created_count"] == 2
        graph = (await client.get("/api/graph", params={"mode": "local", "workspace_id": ws["id"]})).json()
        assert len(graph["nodes"]) == 3  # AI did not create nodes
        edge_list = graph["edges"]
        assert len(edge_list) == 2
        by_target = {edge["to_node_id"]: edge for edge in edge_list}
        about_edge = by_target[topic["id"]]
        assert about_edge["type"] == "HYPOTHESIS"
        assert about_edge["style"] == "hypothesis" and about_edge["is_real_link"] is False
        assert about_edge["verification_status"] == "hypothesis"
        assert about_edge["detection_method"] == "ai_analysis"
        assert about_edge["confidence"] <= 0.45
        assert about_edge["evidence_url"] == "https://example.com/air"
        assert about_edge["evidence_snippet"] == "методику измерений качества воздуха"
        assert about_edge["meta"]["ai"] is True
        assert about_edge["meta"]["requires_verification"] is True
        assert about_edge["meta"]["suggested_type"] == "ABOUT"
        ai_history = (
            await client.get(
                f"/api/edges/{about_edge['id']}/review-history",
                params={"workspace_id": ws["id"]},
            )
        ).json()["events"]
        assert len(ai_history) == 1
        assert ai_history[0]["action_type"] == "created_ai_hypothesis"
        assert ai_history[0]["from_status"] is None
        assert ai_history[0]["to_status"] == "hypothesis"
        assert "методику" in about_edge["meta"]["rationale"]
        org_edge = by_target[org["id"]]
        assert org_edge["type"] == "HYPOTHESIS" and org_edge["confidence"] == 0.2
        assert org_edge["meta"]["suggested_type"] == "HYPOTHESIS"

        # 3. Applying again does not duplicate hypotheses (provenance dedup).
        again = await client.post(
            "/api/ai/relations",
            json={"workspace_id": ws["id"], "node_id": focus["id"], "apply": True},
        )
        assert again.status_code == 200
        assert again.json()["created_count"] == 0
        assert again.json()["applied_count"] == 2
        graph_again = (
            await client.get("/api/graph", params={"mode": "local", "workspace_id": ws["id"]})
        ).json()
        assert len(graph_again["edges"]) == 2
        assert len(calls) == 3


async def test_ai_provider_errors_are_safe(tmp_path: Path, monkeypatch: Any) -> None:
    directory = tmp_path / "ai-errors"
    directory.mkdir()
    responses = [
        _chat({}, status=500),
        _chat("это не JSON"),
        _chat({"summary": 123}),
        _chat({"suggestions": "not-a-list"}),
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        return responses.pop(0)

    settings = _ai_settings(directory, monkeypatch)
    async with running_client(settings, ai_transport=httpx.MockTransport(handler)) as (client, _app):
        ws = await create_workspace(client, "Ошибки AI")
        node = (
            await client.post(
                f"/api/workspaces/{ws['id']}/nodes",
                json={"type": "TOPIC", "title": "Тема", "description": "Описание темы для анализа."},
            )
        ).json()["node"]
        # Add a second node so relations tries to call the provider.
        await client.post(
            f"/api/workspaces/{ws['id']}/nodes",
            json={"type": "TOPIC", "title": "Вторая тема", "description": "Ещё одно описание."},
        )
        body = {"workspace_id": ws["id"], "node_id": node["id"]}

        first = await client.post("/api/ai/analyze", json=body)
        assert first.status_code == 502
        assert "HTTP 500" in first.json()["detail"]
        assert "sk-test-secret-key" not in first.text

        second = await client.post("/api/ai/analyze", json=body)
        assert second.status_code == 502
        assert "не-JSON" in second.json()["detail"]

        third = await client.post("/api/ai/analyze", json=body)
        assert third.status_code == 502
        assert "схеме" in third.json()["detail"]

        fourth = await client.post("/api/ai/relations", json=body)
        assert fourth.status_code == 502
        assert "suggestions" in fourth.json()["detail"]
        assert "sk-test-secret-key" not in fourth.text


async def test_ai_mutations_blocked_on_demo_and_missing_nodes(tmp_path: Path, monkeypatch: Any) -> None:
    directory = tmp_path / "ai-demo"
    directory.mkdir()
    called: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        called.append(str(request.url))
        return _chat({"summary": "не должен вызываться", "key_points": [], "topics": [], "hypotheses": []})

    settings = _ai_settings(directory, monkeypatch, demo_auto_seed=True)
    async with running_client(settings, ai_transport=httpx.MockTransport(handler)) as (client, _app):
        graph = (
            await client.get("/api/graph", params={"mode": "local", "workspace_id": DEMO_WORKSPACE_ID})
        ).json()
        demo_node = graph["nodes"][0]["id"]
        analyze = await client.post(
            "/api/ai/analyze",
            json={"workspace_id": DEMO_WORKSPACE_ID, "node_id": demo_node, "save_note": True},
        )
        assert analyze.status_code == 409
        relations = await client.post(
            "/api/ai/relations",
            json={"workspace_id": DEMO_WORKSPACE_ID, "node_id": demo_node, "apply": True},
        )
        assert relations.status_code == 409
        assert called == []

        # Non-demo workspace with unknown node → 404 before calling provider.
        ws = await create_workspace(client, "Поиск узла")
        missing = await client.post("/api/ai/analyze", json={"workspace_id": ws["id"], "node_id": "missing"})
        assert missing.status_code == 404
        assert called == []
