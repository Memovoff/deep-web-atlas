from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import func, select

from app.api import workspaces as workspaces_api
from app.models import Edge, Node, Note, Page, Source, WorkspaceNode
from app.services import ai as ai_service
from app.services import authz as authz_service
from app.services.demo import DEMO_WORKSPACE_ID
from tests.authz_race import (
    assert_blocks_on_workspace_lock,
    finish_tasks,
    pause_after_lock,
    signal_before_lock,
)
from tests.conftest import (
    create_workspace,
    make_settings,
    register_user,
    running_client,
    running_unsigned_client,
)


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


async def _insert_page(
    app: Any,
    workspace_id: str,
    node_id: str,
    *,
    requested_url: str,
    final_url: str,
    text_excerpt: str,
    description: str | None = None,
) -> None:
    async with app.state.session_factory() as session:
        session.add(
            Page(
                workspace_id=workspace_id,
                node_id=node_id,
                requested_url=requested_url,
                final_url=final_url,
                description=description,
                text_excerpt=text_excerpt,
            )
        )
        await session.commit()


def _candidate_index(prompt: str, title: str) -> int:
    for line in prompt.splitlines():
        if line.startswith("[") and "]" in line and title in line:
            return int(line[1 : line.index("]")])
    raise AssertionError(f"candidate {title!r} not found in prompt")


async def test_ai_relations_quotes_hypotheses_and_apply(tmp_path: Path, monkeypatch: Any) -> None:
    directory = tmp_path / "ai-relations"
    directory.mkdir()
    calls: list[dict[str, Any]] = []
    prompts: list[str] = []
    payload_suggestions: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        calls.append(payload)
        user_text = payload["messages"][1]["content"]
        prompts.append(user_text)
        # Candidate indices are deterministic by Node.type order.
        first_line = next(line for line in user_text.splitlines() if line.startswith("[1]"))
        assert "Фонд открытых данных" in first_line
        second_line = next(line for line in user_text.splitlines() if line.startswith("[2]"))
        assert "Кандидат-страница" in second_line
        return _chat({"suggestions": payload_suggestions})

    settings = _ai_settings(directory, monkeypatch)
    async with running_client(settings, ai_transport=httpx.MockTransport(handler)) as (client, app):
        ws = await create_workspace(client, "AI-гипотезы")
        ws_id = ws["id"]
        focus = (
            await client.post(
                f"/api/workspaces/{ws_id}/nodes",
                json={
                    "type": "PAGE",
                    "title": "Данные о качестве воздуха",
                    "url": "https://focus.example/start",
                    "description": (
                        "Описание фокуса: открытые данные о качестве воздуха помогают сообществу "
                        "проверять гипотезы."
                    ),
                },
            )
        ).json()["node"]
        await _insert_page(
            app,
            ws_id,
            focus["id"],
            requested_url="https://focus.example/start",
            final_url="https://focus.example/final",
            text_excerpt=(
                "Текст страницы фокуса: открытые данные о качестве воздуха помогают сообществу "
                "проверять гипотезы и сравнивать наблюдения станций."
            ),
        )

        org = (
            await client.post(
                f"/api/workspaces/{ws_id}/nodes",
                json={
                    "type": "ORGANIZATION",
                    "title": "Фонд открытых данных",
                    "description": "Фонд поддерживает гражданские проекты и открытые исследования.",
                },
            )
        ).json()["node"]
        candidate_page = (
            await client.post(
                f"/api/workspaces/{ws_id}/nodes",
                json={
                    "type": "PAGE",
                    "title": "Кандидат-страница",
                    "url": "https://candidate.example/start",
                    "description": "Описание кандидата: воспроизводимые отчёты сообщества.",
                },
            )
        ).json()["node"]
        await _insert_page(
            app,
            ws_id,
            candidate_page["id"],
            requested_url="https://candidate.example/start",
            final_url="https://candidate.example/final",
            description="Описание кандидата: воспроизводимые отчёты сообщества.",
            text_excerpt=(
                "Текст кандидата: сообщество публикует методику измерений и помогает проверять "
                "гипотезы о качестве воздуха."
            ),
        )
        person = (
            await client.post(
                f"/api/workspaces/{ws_id}/nodes",
                json={
                    "type": "PERSON",
                    "title": "Исследователь без источника",
                    "description": "Описание персоны: исследователь без ссылки.",
                },
            )
        ).json()["node"]
        topic = (
            await client.post(
                f"/api/workspaces/{ws_id}/nodes",
                json={
                    "type": "TOPIC",
                    "title": "Экологический мониторинг",
                    "url": "https://manual.example/topic",
                    "description": "Ручное описание: открытые данные станций помогают мониторингу.",
                },
            )
        ).json()["node"]
        website = (
            await client.post(
                f"/api/workspaces/{ws_id}/nodes",
                json={"type": "WEBSITE", "title": "Сайт без локального контекста"},
            )
        ).json()["node"]

        # Give the ORGANIZATION a URL identity but no Page/Source row: its
        # description quote still has no verifiable source.
        async with app.state.session_factory() as session:
            ghost = await session.get(Node, org["id"])
            assert ghost is not None
            ghost.url = "https://ghost.example/no-source"
            await session.commit()

        payload_suggestions.extend(
            [
                {
                    "candidate_index": 2,
                    "relation_type": "MENTIONS",
                    "rationale": "Выдуманная цитата должна быть отклонена.",
                    "evidence_quote": "цитата которой нет в тексте",
                    "confidence": 0.4,
                },
                {
                    "candidate_index": 1,
                    "relation_type": "ABOUT",
                    "rationale": "Описание без проверяемого источника.",
                    "evidence_quote": "Фонд поддерживает гражданские проекты",
                    "confidence": 0.2,
                },
                {
                    "candidate_index": 3,
                    "relation_type": "HYPOTHESIS",
                    "rationale": "У кандидата нет URL источника.",
                    "evidence_quote": "исследователь без ссылки",
                    "confidence": 0.2,
                },
                {
                    "candidate_index": 2,
                    "relation_type": "about",
                    "rationale": "Страница кандидата раскрывает методику мониторинга.",
                    "evidence_quote": "методику измерений",
                    "confidence": 0.9,
                },
                {
                    "candidate_index": 2,
                    "relation_type": "REFERENCES",
                    "rationale": "Описание кандидата опирается на отчёты сообщества.",
                    "evidence_quote": "воспроизводимые отчёты сообщества",
                    "confidence": 0.35,
                },
                {
                    "candidate_index": 4,
                    "relation_type": "HYPOTHESIS",
                    "rationale": "Возможна связь с ручным описанием темы.",
                    "evidence_quote": "открытые данные станций помогают мониторингу",
                    "confidence": 0.2,
                },
                {
                    "candidate_index": 5,
                    "relation_type": "MENTIONS",
                    "rationale": "Цитата взята из текста страницы выбранного узла.",
                    "evidence_quote": "сравнивать наблюдения станций",
                    "confidence": 0.4,
                },
                {
                    "candidate_index": 2,
                    "relation_type": "RELATED_TO",
                    "rationale": "Общая фраза есть и в выбранном узле, и у кандидата.",
                    "evidence_quote": "проверять гипотезы",
                    "confidence": 0.3,
                },
                {
                    "candidate_index": 2,
                    "relation_type": "LINKS_TO",
                    "rationale": "Нельзя выдумывать реальные ссылки.",
                    "evidence_quote": "методику измерений",
                    "confidence": 0.9,
                },
                {
                    "candidate_index": 2,
                    "relation_type": "SAME_DOMAIN",
                    "rationale": "Структурные типы запрещены для AI.",
                    "evidence_quote": "методику измерений",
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
                    "evidence_quote": "методику измерений",
                    "confidence": 0.4,
                },
            ]
        )

        # 1. Dry-run: validated suggestions carry attribution but nothing is persisted.
        preview = await client.post(
            "/api/ai/relations",
            json={"workspace_id": ws_id, "node_id": focus["id"], "apply": False},
        )
        assert preview.status_code == 200, preview.text
        preview_data = preview.json()
        assert preview_data["applied"] is False
        assert preview_data["rejected_count"] == 7
        suggestions = preview_data["suggestions"]
        assert len(suggestions) == 5

        candidate_text = suggestions[0]
        assert candidate_text["candidate_id"] == candidate_page["id"]
        assert candidate_text["candidate_title"] == "Кандидат-страница"
        assert candidate_text["candidate_url"] == "https://candidate.example/start"
        assert candidate_text["relation_type"] == "ABOUT"
        assert candidate_text["proposed_edge_type"] == "HYPOTHESIS"
        assert candidate_text["verification_status"] == "hypothesis"
        assert candidate_text["confidence"] == 0.45  # provider confidence is clamped
        assert candidate_text["evidence_quote"] == "методику измерений"
        assert candidate_text["evidence_url"] == "https://candidate.example/final"
        assert candidate_text["evidence_url_source"] == "page.final_url"
        assert candidate_text["evidence_source_node_id"] == candidate_page["id"]
        assert candidate_text["evidence_source_role"] == "candidate"
        assert candidate_text["evidence_source_kind"] == "page_text"
        assert candidate_text["evidence_source_field"] == "page.text_excerpt"

        candidate_description = suggestions[1]
        assert candidate_description["candidate_id"] == candidate_page["id"]
        assert candidate_description["relation_type"] == "REFERENCES"
        assert candidate_description["confidence"] == 0.35
        assert candidate_description["evidence_url"] == "https://candidate.example/final"
        assert candidate_description["evidence_url_source"] == "page.final_url"
        assert candidate_description["evidence_source_node_id"] == candidate_page["id"]
        assert candidate_description["evidence_source_role"] == "candidate"
        assert candidate_description["evidence_source_kind"] == "description"
        assert candidate_description["evidence_source_field"] == "page.description"

        manual_description = suggestions[2]
        assert manual_description["candidate_id"] == topic["id"]
        assert manual_description["relation_type"] == "HYPOTHESIS"
        assert manual_description["confidence"] == 0.2
        assert manual_description["evidence_url"] == "https://manual.example/topic"
        assert manual_description["evidence_url_source"] == "source.url"
        assert manual_description["evidence_source_node_id"] == topic["id"]
        assert manual_description["evidence_source_role"] == "candidate"
        assert manual_description["evidence_source_kind"] == "description"
        assert manual_description["evidence_source_field"] == "workspace_node.description"

        focus_page_text = suggestions[3]
        assert focus_page_text["relation_type"] == "MENTIONS"
        assert focus_page_text["evidence_quote"] == "сравнивать наблюдения станций"
        assert focus_page_text["evidence_url"] == "https://focus.example/final"
        assert focus_page_text["evidence_url_source"] == "page.final_url"
        assert focus_page_text["evidence_source_node_id"] == focus["id"]
        assert focus_page_text["evidence_source_role"] == "focus"
        assert focus_page_text["evidence_source_kind"] == "page_text"
        assert focus_page_text["evidence_source_field"] == "page.text_excerpt"

        both_sources = suggestions[4]
        assert both_sources["relation_type"] == "RELATED_TO"
        assert both_sources["evidence_quote"] == "проверять гипотезы"
        # Focus page text wins deterministically when both sources contain the quote.
        assert both_sources["evidence_url"] == "https://focus.example/final"
        assert both_sources["evidence_url_source"] == "page.final_url"
        assert both_sources["evidence_source_node_id"] == focus["id"]
        assert both_sources["evidence_source_role"] == "focus"
        assert both_sources["evidence_source_kind"] == "page_text"
        assert both_sources["evidence_source_field"] == "page.text_excerpt"
        assert "Текст страницы (фрагмент):" in prompts[0]
        assert "методику измерений" in prompts[0]
        assert "гипотезами" in preview_data["disclaimer"].lower()

        graph_before = (
            await client.get("/api/graph", params={"mode": "local", "workspace_id": ws_id})
        ).json()
        assert graph_before["edges"] == []

        # 2. Apply: one HYPOTHESIS edge per target with the actual quote source URL.
        applied = await client.post(
            "/api/ai/relations",
            json={"workspace_id": ws_id, "node_id": focus["id"], "apply": True},
        )
        assert applied.status_code == 200, applied.text
        applied_data = applied.json()
        assert applied_data["applied"] is True
        assert applied_data["applied_count"] == 3
        assert applied_data["created_count"] == 3
        assert len(applied_data["suggestions"]) == 3
        graph = (await client.get("/api/graph", params={"mode": "local", "workspace_id": ws_id})).json()
        assert len(graph["nodes"]) == 6  # AI did not create nodes
        edge_list = graph["edges"]
        assert len(edge_list) == 3
        by_target = {edge["to_node_id"]: edge for edge in edge_list}

        page_edge = by_target[candidate_page["id"]]
        assert page_edge["type"] == "HYPOTHESIS"
        assert page_edge["style"] == "hypothesis" and page_edge["is_real_link"] is False
        assert page_edge["verification_status"] == "hypothesis"
        assert page_edge["detection_method"] == "ai_analysis"
        assert page_edge["confidence"] == 0.45
        assert page_edge["evidence_url"] == "https://candidate.example/final"
        assert page_edge["evidence_snippet"] == "методику измерений"
        assert page_edge["meta"]["ai"] is True
        assert page_edge["meta"]["requires_verification"] is True
        assert page_edge["meta"]["suggested_type"] == "ABOUT"
        assert page_edge["meta"]["evidence_source_node_id"] == candidate_page["id"]
        assert page_edge["meta"]["evidence_source_role"] == "candidate"
        assert page_edge["meta"]["evidence_source_kind"] == "page_text"
        assert page_edge["meta"]["evidence_source_field"] == "page.text_excerpt"
        assert page_edge["meta"]["evidence_url_source"] == "page.final_url"
        ai_history = (
            await client.get(
                f"/api/edges/{page_edge['id']}/review-history",
                params={"workspace_id": ws_id},
            )
        ).json()["events"]
        assert len(ai_history) == 1
        assert ai_history[0]["action_type"] == "created_ai_hypothesis"
        assert ai_history[0]["from_status"] is None
        assert ai_history[0]["to_status"] == "hypothesis"
        assert "методику" in page_edge["meta"]["rationale"]

        topic_edge = by_target[topic["id"]]
        assert topic_edge["evidence_url"] == "https://manual.example/topic"
        assert topic_edge["meta"]["evidence_source_node_id"] == topic["id"]
        assert topic_edge["meta"]["evidence_source_kind"] == "description"
        assert topic_edge["meta"]["evidence_source_field"] == "workspace_node.description"
        assert topic_edge["meta"]["evidence_url_source"] == "source.url"
        assert topic_edge["confidence"] == 0.2

        focus_edge = by_target[website["id"]]
        assert focus_edge["evidence_url"] == "https://focus.example/final"
        assert focus_edge["meta"]["evidence_source_node_id"] == focus["id"]
        assert focus_edge["meta"]["evidence_source_role"] == "focus"
        assert focus_edge["meta"]["evidence_source_kind"] == "page_text"
        assert focus_edge["meta"]["evidence_source_field"] == "page.text_excerpt"
        assert focus_edge["meta"]["evidence_url_source"] == "page.final_url"
        assert focus_edge["evidence_snippet"] == "сравнивать наблюдения станций"
        # Unverifiable description-only quotes and forbidden link types never became edges.
        assert org["id"] not in by_target and person["id"] not in by_target
        assert all(edge["type"] == "HYPOTHESIS" for edge in edge_list)

        # 3. Applying again does not duplicate hypotheses (provenance dedup).
        again = await client.post(
            "/api/ai/relations",
            json={"workspace_id": ws_id, "node_id": focus["id"], "apply": True},
        )
        assert again.status_code == 200
        assert again.json()["created_count"] == 0
        assert again.json()["applied_count"] == 3
        graph_again = (await client.get("/api/graph", params={"mode": "local", "workspace_id": ws_id})).json()
        assert len(graph_again["edges"]) == 3
        assert len(calls) == 3


async def test_ai_relation_provenance_rejects_unconfirmed_manual_descriptions(
    tmp_path: Path, monkeypatch: Any
) -> None:
    directory = tmp_path / "ai-provenance-reject"
    directory.mkdir()
    specs: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        prompt = payload["messages"][1]["content"]
        suggestions = []
        for spec in specs:
            item = {key: value for key, value in spec.items() if key != "title"}
            item["candidate_index"] = _candidate_index(prompt, spec["title"])
            suggestions.append(item)
        return _chat({"suggestions": suggestions})

    settings = _ai_settings(directory, monkeypatch)
    async with running_client(settings, ai_transport=httpx.MockTransport(handler)) as (client, app):
        ws = await create_workspace(client, "AI provenance reject")
        ws_id = ws["id"]
        focus = (
            await client.post(
                f"/api/workspaces/{ws_id}/nodes",
                json={
                    "type": "PAGE",
                    "title": "Фокус с ручным описанием",
                    "url": "https://focus-manual.test/start",
                    "description": "РУЧНОЕ_ФОКУС: секретная фраза фокуса для проверки.",
                },
            )
        ).json()["node"]
        await _insert_page(
            app,
            ws_id,
            focus["id"],
            requested_url="https://focus-manual.test/start",
            final_url="https://focus-manual.test/final",
            description=None,
            text_excerpt="Текст страницы фокуса: только подтверждённые данные страницы.",
        )
        candidate_manual = (
            await client.post(
                f"/api/workspaces/{ws_id}/nodes",
                json={
                    "type": "PAGE",
                    "title": "Кандидат с ручным описанием",
                    "url": "https://candidate-manual.test/start",
                    "description": "РУЧНОЕ_КАНДИДАТ: секретная фраза кандидата для проверки.",
                },
            )
        ).json()["node"]
        await _insert_page(
            app,
            ws_id,
            candidate_manual["id"],
            requested_url="https://candidate-manual.test/start",
            final_url="https://candidate-manual.test/final",
            description=None,
            text_excerpt="Текст страницы кандидата: только подтверждённые данные страницы.",
        )
        unlinked_topic = (
            await client.post(
                f"/api/workspaces/{ws_id}/nodes",
                json={
                    "type": "TOPIC",
                    "title": "Тема без явной связи источника",
                    "url": "https://unlinked-source.test/node",
                    "description": "БЕЗ_ССЫЛКИ: описание без явной связи с источником.",
                },
            )
        ).json()["node"]
        no_source_person = (
            await client.post(
                f"/api/workspaces/{ws_id}/nodes",
                json={
                    "type": "PERSON",
                    "title": "Персона без источника",
                    "description": "БЕЗ_ИСТОЧНИКА: описание без подтверждённого источника.",
                },
            )
        ).json()["node"]
        async with app.state.session_factory() as session:
            # Source exists in the workspace, but the membership does not link it.
            membership = await session.get(
                WorkspaceNode, {"workspace_id": ws_id, "node_id": unlinked_topic["id"]}
            )
            assert membership is not None
            membership.source_id = None
            await session.commit()
            sources = (
                await session.scalars(
                    select(Source).where(Source.workspace_id == ws_id, Source.node_id == unlinked_topic["id"])
                )
            ).all()
            assert len(sources) == 1 and sources[0].url == "https://unlinked-source.test/node"

        specs.extend(
            [
                {
                    "title": "Кандидат с ручным описанием",
                    "relation_type": "ABOUT",
                    "rationale": "Ручное описание фокуса не должно становиться доказательством.",
                    "evidence_quote": "секретная фраза фокуса",
                    "confidence": 0.3,
                },
                {
                    "title": "Кандидат с ручным описанием",
                    "relation_type": "HYPOTHESIS",
                    "rationale": "Ручное описание кандидата не должно приписываться Page.",
                    "evidence_quote": "секретная фраза кандидата",
                    "confidence": 0.3,
                },
                {
                    "title": "Тема без явной связи источника",
                    "relation_type": "MENTIONS",
                    "rationale": "Наличие Source без явной ссылки недостаточно.",
                    "evidence_quote": "описание без явной связи",
                    "confidence": 0.3,
                },
                {
                    "title": "Персона без источника",
                    "relation_type": "RELATED_TO",
                    "rationale": "У описания нет подтверждённого источника.",
                    "evidence_quote": "описание без подтверждённого источника",
                    "confidence": 0.3,
                },
                {
                    "title": "Кандидат с ручным описанием",
                    "relation_type": "REFERENCES",
                    "rationale": "Выдуманная цитата должна быть отклонена.",
                    "evidence_quote": "выдуманная фраза которой нет в источниках",
                    "confidence": 0.3,
                },
            ]
        )

        preview = await client.post(
            "/api/ai/relations",
            json={"workspace_id": ws_id, "node_id": focus["id"], "apply": False},
        )
        assert preview.status_code == 200, preview.text
        preview_data = preview.json()
        assert preview_data["suggestions"] == []
        assert preview_data["rejected_count"] == 5

        applied = await client.post(
            "/api/ai/relations",
            json={"workspace_id": ws_id, "node_id": focus["id"], "apply": True},
        )
        assert applied.status_code == 200, applied.text
        applied_data = applied.json()
        assert applied_data["suggestions"] == []
        assert applied_data["created_count"] == 0
        graph = (await client.get("/api/graph", params={"mode": "local", "workspace_id": ws_id})).json()
        assert graph["edges"] == []
        assert candidate_manual["id"] != focus["id"]
        assert no_source_person["id"] != focus["id"]


async def test_ai_relation_provenance_accepts_page_description_and_explicit_source(
    tmp_path: Path, monkeypatch: Any
) -> None:
    directory = tmp_path / "ai-provenance-confirmed"
    directory.mkdir()
    specs: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        prompt = payload["messages"][1]["content"]
        suggestions = []
        for spec in specs:
            item = {key: value for key, value in spec.items() if key != "title"}
            item["candidate_index"] = _candidate_index(prompt, spec["title"])
            suggestions.append(item)
        return _chat({"suggestions": suggestions})

    settings = _ai_settings(directory, monkeypatch)
    async with running_client(settings, ai_transport=httpx.MockTransport(handler)) as (client, app):
        ws = await create_workspace(client, "AI provenance confirmed")
        ws_id = ws["id"]
        focus = (
            await client.post(
                f"/api/workspaces/{ws_id}/nodes",
                json={
                    "type": "PAGE",
                    "title": "Фокус подтверждённого сравнения",
                    "url": "https://prov-focus.test/start",
                    "description": "Фокус без целевых цитат.",
                },
            )
        ).json()["node"]
        await _insert_page(
            app,
            ws_id,
            focus["id"],
            requested_url="https://prov-focus.test/start",
            final_url="https://prov-focus.test/final",
            description="Описание страницы фокуса без целевых цитат.",
            text_excerpt="Текст страницы фокуса без целевых цитат.",
        )
        candidate_page = (
            await client.post(
                f"/api/workspaces/{ws_id}/nodes",
                json={
                    "type": "PAGE",
                    "title": "Кандидат с подтверждённой страницей",
                    "url": "https://prov-candidate.test/start",
                    "description": "Ручное описание кандидата без цитаты.",
                },
            )
        ).json()["node"]
        await _insert_page(
            app,
            ws_id,
            candidate_page["id"],
            requested_url="https://prov-candidate.test/start",
            final_url="https://prov-candidate.test/final",
            description="Подтверждённое описание страницы кандидата: цитата описания страницы.",
            text_excerpt="Текст страницы кандидата: цитата текста страницы.",
        )
        linked_topic = (
            await client.post(
                f"/api/workspaces/{ws_id}/nodes",
                json={
                    "type": "TOPIC",
                    "title": "Тема с явным источником",
                    "url": "https://prov-linked.test/source",
                    "description": "Подтверждённый источник: цитата связанного источника.",
                },
            )
        ).json()["node"]
        async with app.state.session_factory() as session:
            membership = await session.get(
                WorkspaceNode, {"workspace_id": ws_id, "node_id": linked_topic["id"]}
            )
            assert membership is not None and membership.source_id
            source = await session.get(Source, membership.source_id)
            assert (
                source is not None and source.workspace_id == ws_id and source.node_id == linked_topic["id"]
            )
            assert source.url == "https://prov-linked.test/source"

        specs.extend(
            [
                {
                    "title": "Кандидат с подтверждённой страницей",
                    "relation_type": "ABOUT",
                    "rationale": "Цитата из подтверждённого описания страницы.",
                    "evidence_quote": "цитата описания страницы",
                    "confidence": 0.9,
                },
                {
                    "title": "Кандидат с подтверждённой страницей",
                    "relation_type": "MENTIONS",
                    "rationale": "Цитата из текста страницы.",
                    "evidence_quote": "цитата текста страницы",
                    "confidence": 0.3,
                },
                {
                    "title": "Тема с явным источником",
                    "relation_type": "HYPOTHESIS",
                    "rationale": "Описание явно связано с Source.",
                    "evidence_quote": "цитата связанного источника",
                    "confidence": 0.2,
                },
                {
                    "title": "Кандидат с подтверждённой страницей",
                    "relation_type": "REFERENCES",
                    "rationale": "Ручное описание не должно подменять Page.description.",
                    "evidence_quote": "Ручное описание кандидата",
                    "confidence": 0.2,
                },
                {
                    "title": "Кандидат с подтверждённой страницей",
                    "relation_type": "RELATED_TO",
                    "rationale": "Такой цитаты нет в разрешённых источниках.",
                    "evidence_quote": "цитата которой нет в разрешённых источниках",
                    "confidence": 0.2,
                },
            ]
        )

        preview = await client.post(
            "/api/ai/relations",
            json={"workspace_id": ws_id, "node_id": focus["id"], "apply": False},
        )
        assert preview.status_code == 200, preview.text
        preview_data = preview.json()
        assert preview_data["rejected_count"] == 2
        suggestions = preview_data["suggestions"]
        assert len(suggestions) == 3

        page_description = suggestions[0]
        assert page_description["candidate_id"] == candidate_page["id"]
        assert page_description["candidate_url"] == "https://prov-candidate.test/start"
        assert page_description["evidence_url"] == "https://prov-candidate.test/final"
        assert page_description["evidence_url_source"] == "page.final_url"
        assert page_description["evidence_source_node_id"] == candidate_page["id"]
        assert page_description["evidence_source_role"] == "candidate"
        assert page_description["evidence_source_kind"] == "description"
        assert page_description["evidence_source_field"] == "page.description"
        assert page_description["confidence"] == 0.45

        page_text = suggestions[1]
        assert page_text["candidate_id"] == candidate_page["id"]
        assert page_text["relation_type"] == "MENTIONS"
        assert page_text["evidence_url"] == "https://prov-candidate.test/final"
        assert page_text["evidence_source_kind"] == "page_text"
        assert page_text["evidence_source_field"] == "page.text_excerpt"

        linked_source = suggestions[2]
        assert linked_source["candidate_id"] == linked_topic["id"]
        assert linked_source["relation_type"] == "HYPOTHESIS"
        assert linked_source["evidence_url"] == "https://prov-linked.test/source"
        assert linked_source["evidence_url_source"] == "source.url"
        assert linked_source["evidence_source_node_id"] == linked_topic["id"]
        assert linked_source["evidence_source_role"] == "candidate"
        assert linked_source["evidence_source_kind"] == "description"
        assert linked_source["evidence_source_field"] == "workspace_node.description"
        assert linked_source["confidence"] == 0.2

        applied = await client.post(
            "/api/ai/relations",
            json={"workspace_id": ws_id, "node_id": focus["id"], "apply": True},
        )
        assert applied.status_code == 200, applied.text
        applied_data = applied.json()
        assert applied_data["applied_count"] == 2
        assert applied_data["created_count"] == 2
        graph = (await client.get("/api/graph", params={"mode": "local", "workspace_id": ws_id})).json()
        assert len(graph["edges"]) == 2
        by_target = {edge["to_node_id"]: edge for edge in graph["edges"]}
        page_edge = by_target[candidate_page["id"]]
        assert page_edge["type"] == "HYPOTHESIS"
        assert page_edge["detection_method"] == "ai_analysis"
        assert page_edge["verification_status"] == "hypothesis"
        assert page_edge["confidence"] <= 0.45
        assert page_edge["evidence_url"] == "https://prov-candidate.test/final"
        assert page_edge["evidence_snippet"] == "цитата описания страницы"
        assert page_edge["meta"]["requires_verification"] is True
        assert page_edge["meta"]["evidence_source_kind"] == "description"
        assert page_edge["meta"]["evidence_source_field"] == "page.description"
        assert page_edge["meta"]["evidence_url_source"] == "page.final_url"
        source_edge = by_target[linked_topic["id"]]
        assert source_edge["evidence_url"] == "https://prov-linked.test/source"
        assert source_edge["meta"]["evidence_source_kind"] == "description"
        assert source_edge["meta"]["evidence_source_field"] == "workspace_node.description"
        assert source_edge["meta"]["evidence_url_source"] == "source.url"
        assert source_edge["meta"]["evidence_source_node_id"] == linked_topic["id"]

        again = await client.post(
            "/api/ai/relations",
            json={"workspace_id": ws_id, "node_id": focus["id"], "apply": True},
        )
        assert again.status_code == 200
        assert again.json()["created_count"] == 0
        assert again.json()["applied_count"] == 2


async def test_ai_relation_provenance_does_not_leak_across_workspaces(
    tmp_path: Path, monkeypatch: Any
) -> None:
    directory = tmp_path / "ai-provenance-isolation"
    directory.mkdir()
    specs: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        prompt = payload["messages"][1]["content"]
        suggestions = []
        for spec in specs:
            item = {key: value for key, value in spec.items() if key != "title"}
            item["candidate_index"] = _candidate_index(prompt, spec["title"])
            suggestions.append(item)
        return _chat({"suggestions": suggestions})

    settings = _ai_settings(directory, monkeypatch)
    async with running_client(settings, ai_transport=httpx.MockTransport(handler)) as (client, app):
        ws_a = await create_workspace(client, "AI isolation A")
        ws_b = await create_workspace(client, "AI isolation B")
        a_id, b_id = ws_a["id"], ws_b["id"]
        focus_a = (
            await client.post(
                f"/api/workspaces/{a_id}/nodes",
                json={
                    "type": "PAGE",
                    "title": "Фокус A",
                    "url": "https://iso-focus-a.test/start",
                    "description": "Фокус A без секретных цитат.",
                },
            )
        ).json()["node"]
        await _insert_page(
            app,
            a_id,
            focus_a["id"],
            requested_url="https://iso-focus-a.test/start",
            final_url="https://iso-focus-a.test/final",
            description="Описание фокуса A без секретов.",
            text_excerpt="Текст фокуса A без секретов.",
        )
        shared_a = (
            await client.post(
                f"/api/workspaces/{a_id}/nodes",
                json={
                    "type": "PAGE",
                    "title": "Общий кандидат",
                    "url": "https://iso-shared.test/page",
                    "description": "Описание A без секретной цитаты.",
                },
            )
        ).json()["node"]
        isolated_topic = (
            await client.post(
                f"/api/workspaces/{a_id}/nodes",
                json={
                    "type": "TOPIC",
                    "title": "Тема с чужим источником",
                    "description": "Описание A: cross workspace source quote.",
                },
            )
        ).json()["node"]
        shared_b = (
            await client.post(
                f"/api/workspaces/{b_id}/nodes",
                json={
                    "type": "PAGE",
                    "title": "Общий кандидат",
                    "url": "https://iso-shared.test/page",
                    "description": "Описание B: workspace B description quote.",
                },
            )
        ).json()["node"]
        assert shared_b["id"] == shared_a["id"]  # same global entity in two workspaces
        await _insert_page(
            app,
            b_id,
            shared_b["id"],
            requested_url="https://iso-shared.test/page",
            final_url="https://iso-shared.test/final-b",
            description="Страница B: workspace B page description quote.",
            text_excerpt="Текст B: workspace B page text quote.",
        )
        await client.post(
            f"/api/workspaces/{b_id}/nodes",
            json={
                "type": "TOPIC",
                "title": "Источник B",
                "url": "https://iso-source-b.test/source",
                "description": "Описание источника B.",
            },
        )
        async with app.state.session_factory() as session:
            source_b = await session.scalar(
                select(Source).where(
                    Source.workspace_id == b_id, Source.url == "https://iso-source-b.test/source"
                )
            )
            assert source_b is not None
            membership_a = await session.get(
                WorkspaceNode, {"workspace_id": a_id, "node_id": isolated_topic["id"]}
            )
            assert membership_a is not None
            membership_a.source_id = source_b.id
            await session.commit()

        specs.extend(
            [
                {
                    "title": "Общий кандидат",
                    "relation_type": "ABOUT",
                    "rationale": "Page.description из другого workspace не должен использоваться.",
                    "evidence_quote": "workspace B page description quote",
                    "confidence": 0.3,
                },
                {
                    "title": "Общий кандидат",
                    "relation_type": "MENTIONS",
                    "rationale": "Page.text_excerpt из другого workspace не должен использоваться.",
                    "evidence_quote": "workspace B page text quote",
                    "confidence": 0.3,
                },
                {
                    "title": "Общий кандидат",
                    "relation_type": "RELATED_TO",
                    "rationale": "WorkspaceNode.description из другого workspace не должен использоваться.",
                    "evidence_quote": "workspace B description quote",
                    "confidence": 0.3,
                },
                {
                    "title": "Тема с чужим источником",
                    "relation_type": "HYPOTHESIS",
                    "rationale": "Source из другого workspace не должен подтверждать цитату.",
                    "evidence_quote": "cross workspace source quote",
                    "confidence": 0.3,
                },
            ]
        )

        preview = await client.post(
            "/api/ai/relations",
            json={"workspace_id": a_id, "node_id": focus_a["id"], "apply": False},
        )
        assert preview.status_code == 200, preview.text
        preview_data = preview.json()
        assert preview_data["suggestions"] == []
        assert preview_data["rejected_count"] == 4

        applied = await client.post(
            "/api/ai/relations",
            json={"workspace_id": a_id, "node_id": focus_a["id"], "apply": True},
        )
        assert applied.status_code == 200, applied.text
        assert applied.json()["created_count"] == 0
        graph = (await client.get("/api/graph", params={"mode": "local", "workspace_id": a_id})).json()
        assert graph["edges"] == []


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


async def test_ai_persist_rechecks_write_access_after_provider_call(tmp_path: Path, monkeypatch: Any) -> None:
    directory = tmp_path / "ai-revoke"
    directory.mkdir()
    analyze_started = asyncio.Event()
    analyze_release = asyncio.Event()
    relations_started = asyncio.Event()
    relations_release = asyncio.Event()
    calls = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            analyze_started.set()
            await asyncio.wait_for(analyze_release.wait(), timeout=10)
            return _chat(
                {
                    "summary": "Проверяемый вывод AI о странице.",
                    "key_points": [],
                    "topics": [],
                    "hypotheses": [],
                }
            )
        relations_started.set()
        await asyncio.wait_for(relations_release.wait(), timeout=10)
        return _chat(
            {
                "suggestions": [
                    {
                        "candidate_index": 1,
                        "relation_type": "ABOUT",
                        "rationale": "Кандидат связан с фокусом по описанию.",
                        "evidence_quote": "Кандидат: отчёт о качестве воздуха.",
                        "confidence": 0.25,
                    }
                ]
            }
        )

    settings = _ai_settings(
        directory,
        monkeypatch,
        scheduler_enabled=False,
        queue_reconcile_interval_s=0,
    )
    async with running_unsigned_client(settings, ai_transport=httpx.MockTransport(handler)) as (owner, app):
        await register_user(
            owner,
            email="ai-owner@example.test",
            display_name="AI Owner",
            password="OwnerPassw0rd!1",
        )
        ws = await create_workspace(owner, "AI revocation")
        ws_id = ws["id"]
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as member:
            member_data = await register_user(
                member,
                email="ai-member@example.test",
                display_name="AI Member",
                password="MemberPassw0rd!1",
            )
            member_id = member_data["user"]["id"]
            added = await owner.post(
                f"/api/workspaces/{ws_id}/members",
                json={"email": "ai-member@example.test", "role": "member"},
            )
            assert added.status_code == 201
            focus = (
                await owner.post(
                    f"/api/workspaces/{ws_id}/nodes",
                    json={
                        "type": "TOPIC",
                        "title": "Фокус",
                        "url": "https://ai-revoke.test/focus",
                        "description": "Фокус: проверяемая страница о качестве воздуха.",
                    },
                )
            ).json()["node"]
            candidate = (
                await owner.post(
                    f"/api/workspaces/{ws_id}/nodes",
                    json={
                        "type": "TOPIC",
                        "title": "Кандидат",
                        "url": "https://ai-revoke.test/candidate",
                        "description": "Кандидат: отчёт о качестве воздуха.",
                    },
                )
            ).json()["node"]

            analyze_task = asyncio.create_task(
                member.post(
                    "/api/ai/analyze",
                    json={"workspace_id": ws_id, "node_id": focus["id"], "save_note": True},
                )
            )
            await asyncio.wait_for(analyze_started.wait(), timeout=5)
            demoted = await owner.patch(
                f"/api/workspaces/{ws_id}/members/{member_id}", json={"role": "viewer"}
            )
            assert demoted.status_code == 200
            analyze_release.set()
            analyze_response = await asyncio.wait_for(analyze_task, timeout=5)
            assert analyze_response.status_code == 403, analyze_response.text
            assert "Доступ" in analyze_response.json()["detail"]
            async with app.state.session_factory() as session:
                assert (
                    await session.scalar(
                        select(func.count()).select_from(Note).where(Note.workspace_id == ws_id)
                    )
                    == 0
                )

            restored = await owner.patch(
                f"/api/workspaces/{ws_id}/members/{member_id}", json={"role": "member"}
            )
            assert restored.status_code == 200
            relations_task = asyncio.create_task(
                member.post(
                    "/api/ai/relations",
                    json={"workspace_id": ws_id, "node_id": focus["id"], "apply": True},
                )
            )
            await asyncio.wait_for(relations_started.wait(), timeout=5)
            demoted_again = await owner.patch(
                f"/api/workspaces/{ws_id}/members/{member_id}", json={"role": "viewer"}
            )
            assert demoted_again.status_code == 200
            relations_release.set()
            relations_response = await asyncio.wait_for(relations_task, timeout=5)
            assert relations_response.status_code == 403, relations_response.text
            assert "Доступ" in relations_response.json()["detail"]
            async with app.state.session_factory() as session:
                assert (
                    await session.scalar(
                        select(func.count()).select_from(Edge).where(Edge.workspace_id == ws_id)
                    )
                    == 0
                )
            assert calls == 2
            assert candidate["id"] != focus["id"]


@pytest.mark.parametrize("action", ["analyze", "relations"])
async def test_ai_write_serializes_with_membership_lock(
    tmp_path: Path, monkeypatch: Any, action: str
) -> None:
    directory = tmp_path / f"ai-lock-{action}"
    directory.mkdir()
    provider_returned = asyncio.Event()

    async def handler(request: httpx.Request) -> httpx.Response:
        provider_returned.set()
        if action == "analyze":
            return _chat(
                {
                    "summary": "Проверяемый вывод AI о странице.",
                    "key_points": [],
                    "topics": [],
                    "hypotheses": [],
                }
            )
        return _chat(
            {
                "suggestions": [
                    {
                        "candidate_index": 1,
                        "relation_type": "ABOUT",
                        "rationale": "Кандидат связан с фокусом по описанию.",
                        "evidence_quote": "Кандидат: отчёт о качестве воздуха.",
                        "confidence": 0.25,
                    }
                ]
            }
        )

    settings = _ai_settings(
        directory,
        monkeypatch,
        scheduler_enabled=False,
        queue_reconcile_interval_s=0,
    )
    async with running_unsigned_client(settings, ai_transport=httpx.MockTransport(handler)) as (owner, app):
        await register_user(
            owner,
            email="ai-race-owner@example.test",
            display_name="AI Race Owner",
            password="OwnerPassw0rd!1",
        )
        ws = await create_workspace(owner, "AI lock race")
        ws_id = ws["id"]
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as member:
            member_data = await register_user(
                member,
                email="ai-race-member@example.test",
                display_name="AI Race Member",
                password="MemberPassw0rd!1",
            )
            member_id = member_data["user"]["id"]
            added = await owner.post(
                f"/api/workspaces/{ws_id}/members",
                json={"email": "ai-race-member@example.test", "role": "member"},
            )
            assert added.status_code == 201
            focus = (
                await owner.post(
                    f"/api/workspaces/{ws_id}/nodes",
                    json={
                        "type": "TOPIC",
                        "title": "Фокус",
                        "url": "https://ai-lock.test/focus",
                        "description": "Фокус: проверяемая страница о качестве воздуха.",
                    },
                )
            ).json()["node"]
            await owner.post(
                f"/api/workspaces/{ws_id}/nodes",
                json={
                    "type": "TOPIC",
                    "title": "Кандидат",
                    "url": "https://ai-lock.test/candidate",
                    "description": "Кандидат: отчёт о качестве воздуха.",
                },
            )

            revocation_entered = asyncio.Event()
            release_revocation = asyncio.Event()
            real_workspace_lock = workspaces_api.lock_workspace_for_authorization
            monkeypatch.setattr(
                workspaces_api,
                "lock_workspace_for_authorization",
                pause_after_lock(real_workspace_lock, revocation_entered, release_revocation),
            )
            revocation_task = asyncio.create_task(
                owner.patch(
                    f"/api/workspaces/{ws_id}/members/{member_id}",
                    json={"role": "viewer"},
                )
            )
            ai_task: asyncio.Task[Any] | None = None
            try:
                await asyncio.wait_for(revocation_entered.wait(), timeout=5)
                ai_attempted = asyncio.Event()
                real_ai_lock = getattr(
                    ai_service,
                    "lock_workspace_for_authorization",
                    authz_service.lock_workspace_for_authorization,
                )
                monkeypatch.setattr(
                    ai_service,
                    "lock_workspace_for_authorization",
                    signal_before_lock(real_ai_lock, ai_attempted),
                    raising=False,
                )
                if action == "analyze":
                    ai_task = asyncio.create_task(
                        member.post(
                            "/api/ai/analyze",
                            json={
                                "workspace_id": ws_id,
                                "node_id": focus["id"],
                                "save_note": True,
                            },
                        )
                    )
                else:
                    ai_task = asyncio.create_task(
                        member.post(
                            "/api/ai/relations",
                            json={
                                "workspace_id": ws_id,
                                "node_id": focus["id"],
                                "apply": True,
                            },
                        )
                    )
                await assert_blocks_on_workspace_lock(ai_task, ai_attempted)
                assert provider_returned.is_set()
                async with app.state.session_factory() as session:
                    assert (
                        await session.scalar(
                            select(func.count()).select_from(Note).where(Note.workspace_id == ws_id)
                        )
                        == 0
                    )
                    assert (
                        await session.scalar(
                            select(func.count()).select_from(Edge).where(Edge.workspace_id == ws_id)
                        )
                        == 0
                    )
                release_revocation.set()
                revoked = await asyncio.wait_for(revocation_task, timeout=5)
                assert revoked.status_code == 200
                response = await asyncio.wait_for(ai_task, timeout=5)
                assert response.status_code == 403, response.text
                assert "Доступ" in response.json()["detail"]
            finally:
                release_revocation.set()
                await finish_tasks([revocation_task, ai_task])

            async with app.state.session_factory() as session:
                assert (
                    await session.scalar(
                        select(func.count()).select_from(Note).where(Note.workspace_id == ws_id)
                    )
                    == 0
                )
                assert (
                    await session.scalar(
                        select(func.count()).select_from(Edge).where(Edge.workspace_id == ws_id)
                    )
                    == 0
                )
