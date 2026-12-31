"""Optional, provider-agnostic AI assistance with strict output validation.

The AI layer is deliberately narrow:
- it only sees text already stored in the workspace;
- it cannot create real links, URLs, nodes or sources;
- every persisted relation becomes a HYPOTHESIS edge with detection_method
  `ai_analysis`, capped confidence and explicit "requires verification" meta;
- suggestions whose candidate or verbatim quote cannot be validated against the
  supplied text are rejected rather than trusted.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import Settings
from ..enums import EdgeType, VerificationStatus
from ..models import Node, Note, Page, Source, Workspace, WorkspaceNode, utcnow
from .authz import authorize_workspace_actor, lock_workspace_for_authorization
from .graph import ensure_edge, node_public

MAX_AI_RESPONSE_BYTES = 512_000
FOCUS_PAGE_TEXT_LIMIT = 6000
CANDIDATE_PAGE_TEXT_LIMIT = 2000
ALLOWED_RELATION_TYPES = {
    EdgeType.MENTIONS.value,
    EdgeType.ABOUT.value,
    EdgeType.REFERENCES.value,
    EdgeType.RELATED_TO.value,
    EdgeType.HYPOTHESIS.value,
}
_URL_RE = re.compile(r"https?://[^\s<>\"')\]]+", re.I)
_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.I | re.S)


class AIError(Exception):
    def __init__(self, code: str, message: str, *, status_code: int = 502) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


class AINotConfigured(AIError):
    def __init__(self) -> None:
        super().__init__(
            "ai_not_configured",
            "AI-анализ не настроен. Задайте AI_MODEL и переменную с ключом (например, OPENAI_API_KEY) в .env.",
            status_code=503,
        )


class NodeAnalysis(BaseModel):
    model_config = ConfigDict(extra="ignore")
    summary: str = Field(min_length=3, max_length=1800)
    key_points: list[str] = Field(default_factory=list, max_length=8)
    topics: list[str] = Field(default_factory=list, max_length=10)
    hypotheses: list[str] = Field(default_factory=list, max_length=6)


class RawRelationSuggestion(BaseModel):
    model_config = ConfigDict(extra="ignore")
    candidate_index: int
    relation_type: str
    rationale: str = Field(min_length=3, max_length=600)
    evidence_quote: str = Field(min_length=3, max_length=500)
    confidence: float = 0.3


@dataclass(frozen=True)
class _EvidenceSource:
    node_id: str
    role: str
    kind: str
    field: str
    url: str
    url_source: str
    text_norm: str


@dataclass(frozen=True)
class _NodeEvidenceSources:
    page_text: _EvidenceSource | None = None
    page_description: _EvidenceSource | None = None
    linked_description: _EvidenceSource | None = None


def _collapse_text(value: str) -> str:
    return " ".join(value.split()).casefold()


def _page_evidence_url(page: Page | None) -> tuple[str | None, str | None]:
    """Return the actual stored URL of a current Page row and its origin field."""
    if page is None:
        return None, None
    final_url = (page.final_url or "").strip()
    if final_url:
        return final_url, "page.final_url"
    requested_url = (page.requested_url or "").strip()
    if requested_url:
        return requested_url, "page.requested_url"
    return None, None


async def _load_linked_source_urls(
    session: AsyncSession,
    workspace_id: str,
    memberships: dict[str, WorkspaceNode],
) -> dict[str, tuple[str, str]]:
    """Resolve only explicit WorkspaceNode.source_id links in this workspace.

    A Source row merely existing for a node is not enough: the membership must
    explicitly reference it, and the referenced Source must belong to the same
    workspace and node with a non-empty URL.
    """
    source_ids = {membership.source_id for membership in memberships.values() if membership.source_id}
    if not source_ids:
        return {}
    rows = (
        await session.scalars(
            select(Source).where(
                Source.workspace_id == workspace_id,
                Source.id.in_(sorted(source_ids)),
            )
        )
    ).all()
    by_id = {source.id: source for source in rows}
    resolved: dict[str, tuple[str, str]] = {}
    for node_id, membership in memberships.items():
        if not membership.source_id:
            continue
        source = by_id.get(membership.source_id)
        if source is None or source.node_id != node_id:
            continue
        url = (source.url or "").strip()
        if url:
            resolved[node_id] = (url, "source.url")
    return resolved


def _build_node_evidence_sources(
    *,
    node_id: str,
    role: str,
    membership: WorkspaceNode,
    page: Page | None,
    page_text_limit: int,
    linked_source_url: tuple[str, str] | None,
) -> _NodeEvidenceSources:
    page_url = _page_evidence_url(page)
    page_text: _EvidenceSource | None = None
    page_description: _EvidenceSource | None = None
    linked_description: _EvidenceSource | None = None
    if page is not None and page_url[0]:
        excerpt_norm = _collapse_text((page.text_excerpt or "")[:page_text_limit])
        if excerpt_norm:
            page_text = _EvidenceSource(
                node_id=node_id,
                role=role,
                kind="page_text",
                field="page.text_excerpt",
                url=page_url[0],
                url_source=page_url[1] or "page.final_url",
                text_norm=excerpt_norm,
            )
        # Only the raw Page.description field is page-origin metadata. A
        # WorkspaceNode.description fallback is never treated as page text.
        page_description_norm = _collapse_text(page.description or "")
        if page_description_norm:
            page_description = _EvidenceSource(
                node_id=node_id,
                role=role,
                kind="description",
                field="page.description",
                url=page_url[0],
                url_source=page_url[1] or "page.final_url",
                text_norm=page_description_norm,
            )
    # A WorkspaceNode.description may be cited only when the node has no
    # current Page row and the membership explicitly links a valid workspace
    # Source via source_id. When a Page exists, its description/text fields
    # are the only confirmed page-origin evidence; a node description fallback
    # there could be manual and must not borrow the Page/Source URL.
    if linked_source_url is not None and page is None:
        linked_norm = _collapse_text(membership.description or "")
        if linked_norm:
            linked_description = _EvidenceSource(
                node_id=node_id,
                role=role,
                kind="description",
                field="workspace_node.description",
                url=linked_source_url[0],
                url_source=linked_source_url[1],
                text_norm=linked_norm,
            )
    return _NodeEvidenceSources(
        page_text=page_text,
        page_description=page_description,
        linked_description=linked_description,
    )


def _trim_list(items: list[str], *, limit: int, max_len: int) -> list[str]:
    cleaned: list[str] = []
    for item in items:
        text = " ".join(str(item).split()).strip()
        if text and text not in cleaned:
            cleaned.append(text[:max_len])
        if len(cleaned) >= limit:
            break
    return cleaned


def _remove_unknown_urls(text: str, allowed_source: str) -> str:
    allowed_norm = allowed_source.replace(" ", "")

    def replace(match: re.Match[str]) -> str:
        url = match.group(0).rstrip(".,;:")
        if url.replace(" ", "") in allowed_norm or url in allowed_source:
            return match.group(0)
        return "[ссылка удалена: отсутствует в исходных данных]"

    return _URL_RE.sub(replace, text)


class AIService:
    def __init__(self, settings: Settings, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.settings = settings
        self._transport = transport

    # ------------------------------------------------------------------ helpers
    def status(self) -> dict[str, Any]:
        configured = self.settings.ai_configured
        return {
            "configured": configured,
            "provider": self.settings.ai_provider,
            "model": self.settings.ai_model if configured else "",
            "api_key_env": self.settings.ai_api_key_env,
            "notice": (
                "AI-анализ включён. Результаты являются черновиками и требуют проверки."
                if configured
                else "AI-анализ необязателен и сейчас выключен: базовые функции работают без ключа."
            ),
        }

    def _ensure_configured(self) -> None:
        if not self.settings.ai_configured or not self.settings.ai_base_url.strip():
            raise AINotConfigured()

    async def _lock_and_authorize_write(
        self,
        session: AsyncSession,
        workspace_id: str,
        actor_user_id: str,
    ) -> None:
        # Long provider calls happen outside the write transaction. End the
        # stale read transaction, take the same workspace lock used by
        # membership changes, and recheck rights before any AI output is
        # stored. The lock stays held until the caller's commit.
        await session.rollback()
        await lock_workspace_for_authorization(session, workspace_id, fresh_transaction=True)
        allowed, _reason = await authorize_workspace_actor(session, workspace_id, actor_user_id)
        if not allowed:
            await session.rollback()
            raise AIError(
                "authorization_revoked",
                "Доступ к исследованию отозван: сохранение результата остановлено.",
                status_code=403,
            )

    async def _complete_json(self, system_prompt: str, user_prompt: str) -> dict[str, Any]:
        self._ensure_configured()
        base_url = self.settings.ai_base_url.strip().rstrip("/")
        endpoint = base_url if base_url.endswith("/chat/completions") else f"{base_url}/chat/completions"
        payload = {
            "model": self.settings.ai_model,
            "temperature": 0.2,
            "max_tokens": self.settings.ai_max_output_tokens,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        headers = {
            "Authorization": f"Bearer {self.settings.ai_api_key}",
            "Content-Type": "application/json",
        }
        try:
            async with httpx.AsyncClient(
                timeout=self.settings.ai_timeout_s,
                trust_env=False,
                transport=self._transport,
            ) as client:
                response = await client.post(endpoint, json=payload, headers=headers)
        except httpx.TimeoutException as exc:
            raise AIError("ai_timeout", "AI-провайдер не ответил вовремя") from exc
        except httpx.HTTPError as exc:
            raise AIError("ai_network_error", "Не удалось связаться с AI-провайдером") from exc

        if len(response.content) > MAX_AI_RESPONSE_BYTES:
            raise AIError("ai_response_too_large", "Ответ AI-провайдера слишком большой")
        if response.status_code >= 400:
            raise AIError(
                "ai_provider_error",
                f"AI-провайдер вернул HTTP {response.status_code}. Проверьте модель, ключ и base URL.",
            )
        try:
            data = response.json()
            content = data["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise AIError("ai_invalid_response", "AI-провайдер вернул ответ неожиданного формата") from exc
        if isinstance(content, list):
            content = "".join(str(part.get("text", "")) for part in content if isinstance(part, dict))
        if not isinstance(content, str) or not content.strip():
            raise AIError("ai_empty_response", "AI-провайдер вернул пустой ответ")
        content = _FENCE_RE.sub("", content.strip()).strip()
        if len(content) > 100_000:
            raise AIError("ai_response_too_large", "Ответ AI-провайдера слишком большой")
        try:
            parsed = json.loads(content)
        except json.JSONDecodeError:
            start, end = content.find("{"), content.rfind("}")
            if start == -1 or end <= start:
                raise AIError("ai_invalid_json", "AI-провайдер вернул не-JSON ответ") from None
            try:
                parsed = json.loads(content[start : end + 1])
            except json.JSONDecodeError as exc:
                raise AIError("ai_invalid_json", "AI-провайдер вернул не-JSON ответ") from exc
        if not isinstance(parsed, dict):
            raise AIError("ai_invalid_json", "Ожидался JSON-объект от AI-провайдера")
        return parsed

    async def _load_node_context(
        self, session: AsyncSession, workspace_id: str, node_id: str
    ) -> tuple[Workspace, Node, WorkspaceNode, Page | None, dict[str, Any], str]:
        workspace = await session.get(Workspace, workspace_id)
        if workspace is None:
            raise AIError("workspace_not_found", "Исследование не найдено", status_code=404)
        membership = await session.scalar(
            select(WorkspaceNode).where(
                WorkspaceNode.workspace_id == workspace_id,
                WorkspaceNode.node_id == node_id,
            )
        )
        if membership is None:
            raise AIError("node_not_in_workspace", "Узел не принадлежит этому исследованию", status_code=404)
        node = await session.get(Node, node_id)
        if node is None:
            raise AIError("node_not_found", "Узел не найден", status_code=404)
        page = await session.scalar(
            select(Page).where(Page.workspace_id == workspace_id, Page.node_id == node_id)
        )
        page_text = ""
        if page is not None and page.text_excerpt:
            page_text = page.text_excerpt[:FOCUS_PAGE_TEXT_LIMIT]
        # Only this workspace's overlay/page is used; no global mutable Node
        # fields or another workspace's page can enter the model context.
        view = node_public(node, ws_node=membership, page=page, local=True)
        return workspace, node, membership, page, view, page_text

    # ------------------------------------------------------------- node summary
    async def analyze_node(
        self,
        session: AsyncSession,
        workspace_id: str,
        node_id: str,
        *,
        actor_user_id: str,
        save_note: bool = False,
    ) -> dict[str, Any]:
        self._ensure_configured()
        workspace, node, _membership, _page, node_view, page_text = await self._load_node_context(
            session, workspace_id, node_id
        )
        focus_id = node.id
        node_title = str(node_view["title"])
        node_url = node_view.get("url")
        node_description = node_view.get("description")
        source_text = "\n".join(part for part in (node_title, node_url, node_description, page_text) if part)
        system_prompt = (
            "Ты — аккуратный исследовательский ассистент. Верни строго JSON-объект без markdown "
            'со схемой: {"summary": string, "key_points": string[], "topics": string[], '
            '"hypotheses": string[]}. Опирайся ТОЛЬКО на переданный текст. Не придумывай URL, '
            "источники, имена и факты. Если данных мало — прямо скажи об этом. "
            "Предположения помещай только в hypotheses. Пиши по-русски."
        )
        user_prompt = (
            f"Исследование: {workspace.title}\n"
            f"Узел: {node_title} ({node.type})\n"
            f"URL: {node_url or 'нет'}\n"
            f"Описание: {node_description or 'нет'}\n"
            f"Текст страницы (фрагмент):\n{page_text or '(текст отсутствует)'}\n"
        )
        raw = await self._complete_json(system_prompt, user_prompt)
        try:
            analysis = NodeAnalysis.model_validate(raw)
        except ValidationError as exc:
            raise AIError("ai_schema_error", "AI вернул ответ, не соответствующий схеме") from exc

        summary = _remove_unknown_urls(" ".join(analysis.summary.split()), source_text)[:1800]
        key_points = [
            _remove_unknown_urls(point, source_text)
            for point in _trim_list(analysis.key_points, limit=8, max_len=400)
        ]
        topics = _trim_list(analysis.topics, limit=10, max_len=100)
        hypotheses = [
            _remove_unknown_urls(item, source_text)
            for item in _trim_list(analysis.hypotheses, limit=6, max_len=400)
        ]

        note_id: str | None = None
        if save_note:
            await self._lock_and_authorize_write(session, workspace_id, actor_user_id)
            lines = [f"AI-черновик (требует проверки, модель {self.settings.ai_model}):", summary]
            if key_points:
                lines.append("Тезисы:")
                lines.extend(f"— {point}" for point in key_points)
            if hypotheses:
                lines.append("Гипотезы для проверки:")
                lines.extend(f"— {item}" for item in hypotheses)
            note = Note(
                workspace_id=workspace_id,
                node_id=focus_id,
                body="\n".join(lines)[:8000],
                created_at=utcnow(),
                updated_at=utcnow(),
            )
            session.add(note)
            await session.commit()
            note_id = note.id

        return {
            "node_id": focus_id,
            "model": self.settings.ai_model,
            "summary": summary,
            "key_points": key_points,
            "topics": topics,
            "hypotheses": hypotheses,
            "saved_note_id": note_id,
            "disclaimer": "Черновик сгенерирован AI и требует проверки человеком. Не является источником.",
        }

    # -------------------------------------------------------- relation proposals
    async def suggest_relations(
        self,
        session: AsyncSession,
        workspace_id: str,
        node_id: str,
        *,
        actor_user_id: str,
        apply: bool = False,
        max_candidates: int = 20,
    ) -> dict[str, Any]:
        self._ensure_configured()
        workspace, focus, focus_membership, focus_page, focus_view, page_text = await self._load_node_context(
            session, workspace_id, node_id
        )
        focus_id = focus.id
        rows = (
            await session.execute(
                select(Node, WorkspaceNode, Page)
                .join(WorkspaceNode, WorkspaceNode.node_id == Node.id)
                .outerjoin(
                    Page,
                    and_(Page.workspace_id == workspace_id, Page.node_id == Node.id),
                )
                .where(WorkspaceNode.workspace_id == workspace_id, Node.id != focus.id)
                .order_by(Node.type.asc(), WorkspaceNode.updated_at.desc(), Node.id.asc())
                .limit(max_candidates)
            )
        ).all()
        candidates = [row[0] for row in rows]
        candidate_views = [
            node_public(node, ws_node=membership, page=page, local=True) for node, membership, page in rows
        ]
        if not candidates:
            return {
                "node_id": focus.id,
                "model": self.settings.ai_model,
                "applied": False,
                "suggestions": [],
                "rejected_count": 0,
                "notice": "В исследовании недостаточно других узлов для сопоставления.",
                "disclaimer": "Предложения AI являются гипотезами и требуют проверки.",
            }

        memberships: dict[str, WorkspaceNode] = {focus.id: focus_membership}
        for _node, membership, _page in rows:
            memberships[membership.node_id] = membership
        linked_source_urls = await _load_linked_source_urls(session, workspace_id, memberships)
        focus_sources = _build_node_evidence_sources(
            node_id=focus.id,
            role="focus",
            membership=focus_membership,
            page=focus_page,
            page_text_limit=FOCUS_PAGE_TEXT_LIMIT,
            linked_source_url=linked_source_urls.get(focus.id),
        )
        candidate_sources: list[_NodeEvidenceSources] = []
        candidate_page_texts: list[str] = []
        for node, membership, page in rows:
            candidate_sources.append(
                _build_node_evidence_sources(
                    node_id=node.id,
                    role="candidate",
                    membership=membership,
                    page=page,
                    page_text_limit=CANDIDATE_PAGE_TEXT_LIMIT,
                    linked_source_url=linked_source_urls.get(node.id),
                )
            )
            candidate_page_texts.append(
                (page.text_excerpt or "")[:CANDIDATE_PAGE_TEXT_LIMIT] if page is not None else ""
            )

        focus_title = str(focus_view["title"])
        focus_url = focus_view.get("url")
        focus_description = str(focus_view.get("description") or "")
        candidate_lines: list[str] = []
        for index, candidate_view in enumerate(candidate_views, start=1):
            line = (
                f"[{index}] ({candidate_view['type']}) {candidate_view['title']} | "
                f"URL: {candidate_view.get('url') or 'нет'} | "
                f"Описание: {(candidate_view.get('description') or 'нет')[:400]}"
            )
            page_excerpt = candidate_page_texts[index - 1]
            if page_excerpt.strip():
                line += f"\n    Текст страницы (фрагмент): {page_excerpt}"
            candidate_lines.append(line)
        system_prompt = (
            "Ты помогаешь исследователю заметить возможные смысловые связи между узлами. "
            "Верни строго JSON-объект вида "
            '{"suggestions": [{"candidate_index": integer, "relation_type": '
            '"MENTIONS"|"ABOUT"|"REFERENCES"|"RELATED_TO"|"HYPOTHESIS", '
            '"rationale": string, "evidence_quote": string, "confidence": number}]}. '
            "Правила: используй ТОЛЬКО кандидатов из списка (candidate_index — их номер); "
            "relation_type LINKS_TO запрещён; evidence_quote должен быть ДОСЛОВНОЙ подстрокой "
            "текста страницы выбранного узла, текста страницы кандидата, описания страницы "
            "(Page.description) или описания узла, явно привязанного к источнику "
            "(WorkspaceNode.source_id); не цитируй ручное описание без подтверждённого источника "
            "и не приписывай цитату кандидата выбранному узлу; не придумывай URL, источники и "
            "факты; сомнительные связи помечай HYPOTHESIS; верни не более 5 предложений. "
            "Пиши rationale по-русски."
        )
        user_prompt = (
            f"Текст выбранной страницы (фрагмент, для дословных цитат):\n{page_text or '(нет текста)'}\n\n"
            f"Описание выбранного узла:\n{focus_description or '(нет описания)'}\n\n"
            f"Выбранный узел: {focus_title} ({focus.type}), URL: {focus_url or 'нет'}\n\n"
            "Кандидаты:\n" + "\n".join(candidate_lines)
        )
        raw = await self._complete_json(system_prompt, user_prompt)
        raw_suggestions = raw.get("suggestions")
        if not isinstance(raw_suggestions, list):
            raise AIError("ai_schema_error", "AI вернул ответ без списка suggestions")

        rejected = 0
        accepted: list[dict[str, Any]] = []
        seen_pairs: set[tuple[int, str]] = set()

        for item in raw_suggestions[:12]:
            try:
                suggestion = RawRelationSuggestion.model_validate(item)
            except ValidationError:
                rejected += 1
                continue
            idx = suggestion.candidate_index
            if idx < 1 or idx > len(candidates):
                rejected += 1
                continue
            relation_type = suggestion.relation_type.strip().upper()
            if relation_type not in ALLOWED_RELATION_TYPES:
                rejected += 1
                continue
            candidate = candidates[idx - 1]
            candidate_view = candidate_views[idx - 1]
            if candidate.id == focus.id:
                rejected += 1
                continue
            if (idx, relation_type) in seen_pairs or len(accepted) >= 5:
                rejected += 1
                continue
            quote = " ".join(suggestion.evidence_quote.split()).strip()
            quote_norm = _collapse_text(quote)
            if len(quote_norm) < 8:
                rejected += 1
                continue
            # Match only against texts whose provenance is actually known:
            # verified Page.text_excerpt, raw Page.description, or a
            # WorkspaceNode.description explicitly linked via
            # WorkspaceNode.source_id to a same-workspace Source. A manual
            # node description never borrows Page.final_url.
            candidate_evidence = candidate_sources[idx - 1]
            ordered_sources = (
                focus_sources.page_text,
                candidate_evidence.page_text,
                focus_sources.page_description,
                candidate_evidence.page_description,
                focus_sources.linked_description,
                candidate_evidence.linked_description,
            )
            matched = next(
                (
                    source
                    for source in ordered_sources
                    if source is not None and quote_norm in source.text_norm
                ),
                None,
            )
            if matched is None:
                rejected += 1
                continue
            candidate_url = candidate_view.get("url")
            confidence = max(0.05, min(round(float(suggestion.confidence), 2), 0.45))
            rationale = " ".join(suggestion.rationale.split())
            seen_pairs.add((idx, relation_type))
            accepted.append(
                {
                    "candidate_id": candidate.id,
                    "candidate_title": candidate_view["title"],
                    "candidate_type": candidate_view["type"],
                    "candidate_url": candidate_url,
                    "relation_type": relation_type,
                    "proposed_edge_type": EdgeType.HYPOTHESIS.value,
                    "rationale": rationale[:600],
                    "evidence_quote": quote[:500],
                    "evidence_url": matched.url,
                    "evidence_url_source": matched.url_source,
                    "evidence_source_node_id": matched.node_id,
                    "evidence_source_role": matched.role,
                    "evidence_source_kind": matched.kind,
                    "evidence_source_field": matched.field,
                    "confidence": confidence,
                    "verification_status": VerificationStatus.HYPOTHESIS.value,
                }
            )

        applied_count = 0
        created_count = 0
        if apply and accepted:
            await self._lock_and_authorize_write(session, workspace_id, actor_user_id)
            unique_accepted: list[dict[str, Any]] = []
            seen_targets: set[str] = set()
            for item in accepted:
                if item["candidate_id"] in seen_targets:
                    continue
                seen_targets.add(item["candidate_id"])
                unique_accepted.append(item)
            accepted = unique_accepted
            for item in accepted:
                edge, edge_created = await ensure_edge(
                    session,
                    workspace_id=workspace_id,
                    from_node_id=focus_id,
                    to_node_id=item["candidate_id"],
                    type=EdgeType.HYPOTHESIS,
                    evidence_url=item["evidence_url"],
                    evidence_snippet=item["evidence_quote"],
                    detection_method="ai_analysis",
                    confidence=item["confidence"],
                    verification_status=VerificationStatus.HYPOTHESIS,
                    meta={
                        "ai": True,
                        "model": self.settings.ai_model,
                        "suggested_type": item["relation_type"],
                        "rationale": item["rationale"],
                        "requires_verification": True,
                        "evidence_source_node_id": item["evidence_source_node_id"],
                        "evidence_source_role": item["evidence_source_role"],
                        "evidence_source_kind": item["evidence_source_kind"],
                        "evidence_source_field": item["evidence_source_field"],
                        "evidence_url_source": item["evidence_url_source"],
                    },
                )
                if edge_created:
                    from .review import record_review_event

                    record_review_event(
                        session,
                        edge=edge,
                        from_status=None,
                        to_status=VerificationStatus.HYPOTHESIS.value,
                        comment=f"AI hypothesis initial origin ({self.settings.ai_model}); requires verification",
                        action_type="created_ai_hypothesis",
                    )
                item["edge_id"] = edge.id
                item["edge_created"] = edge_created
                applied_count += 1
                created_count += 1 if edge_created else 0
            await session.commit()

        return {
            "node_id": focus_id,
            "model": self.settings.ai_model,
            "applied": bool(apply),
            "applied_count": applied_count,
            "created_count": created_count,
            "suggestions": accepted,
            "rejected_count": rejected,
            "notice": (
                "Все предложения сохранены как гипотезы (HYPOTHESIS) и требуют проверки."
                if apply
                else "Предложения не сохранены. Их можно применить только как гипотезы."
            ),
            "disclaimer": "Предложения AI являются гипотезами и требуют проверки человеком.",
        }
