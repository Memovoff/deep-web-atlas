"""Synthetic demo dataset, explicitly isolated from real coverage.

Every URL uses the reserved `.example` TLD, every node/edge/source is flagged
`is_demo` / `meta.demo`, and the workspace is titled as a demo. Real global
atlas queries exclude demo nodes.
"""

from __future__ import annotations

from typing import Any
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..enums import EdgeType, NodeType, SourceKind, VerificationStatus
from ..models import (
    Collection,
    CollectionItem,
    Edge,
    Node,
    Note,
    Page,
    Source,
    Workspace,
    WorkspaceNode,
    utcnow,
)

DEMO_WORKSPACE_ID = "demo-atlas-workspace"
DEMO_DISCLAIMER = (
    "Синтетические демонстрационные данные. Домены используют зарезервированную "
    "зону .example и не описывают реальные сайты, людей или организации."
)
_DEMO_NAMESPACE = "https://deep-web-atlas.example/demo/"


def _demo_id(kind: str, key: str) -> str:
    return str(uuid5(NAMESPACE_URL, f"{_DEMO_NAMESPACE}{kind}:{key}"))


_NODES: list[dict[str, Any]] = [
    # Domains
    {
        "key": "domain:searx",
        "type": "DOMAIN",
        "title": "demo-searx.example",
        "url": "https://demo-searx.example/",
        "description": "Демо-домен: карта гражданских расследований и публикаций.",
        "role": "discovered",
    },
    {
        "key": "domain:archive",
        "type": "DOMAIN",
        "title": "demo-archive.example",
        "url": "https://demo-archive.example/",
        "description": "Демо-домен: методический архив.",
        "role": "discovered",
    },
    {
        "key": "domain:eco",
        "type": "DOMAIN",
        "title": "demo-eco.example",
        "url": "https://demo-eco.example/",
        "description": "Демо-домен: реестр экологических проектов и открытые данные.",
        "role": "discovered",
    },
    # Website
    {
        "key": "website:archive",
        "type": "WEBSITE",
        "title": "Открытый архив методик",
        "url": "https://demo-archive.example/",
        "domain": "demo-archive.example",
        "description": "Демо-сайт с описанием методик проверки источников и исследований.",
        "role": "saved",
    },
    # Pages
    {
        "key": "page:civil-investigations",
        "type": "PAGE",
        "title": "Карта гражданских расследований",
        "url": "https://demo-searx.example/maps/civil-investigations",
        "domain": "demo-searx.example",
        "description": "Обзорная страница карты: как локальные сообщества ведут расследования и публикуют данные.",
        "role": "seed",
        "excerpt": (
            "Карта гражданских расследований собирает примеры общественных инициатив. "
            "Методика проверки источников описана в открытом архиве методик. "
            "Сеть наблюдений за воздухом упоминается как пример проекта с открытыми данными."
        ),
    },
    {
        "key": "page:source-verification",
        "type": "PAGE",
        "title": "Методика проверки источников",
        "url": "https://demo-archive.example/methods/source-verification",
        "domain": "demo-archive.example",
        "description": "Пошаговая методика: фиксация первоисточника, перекрёстная проверка и маркировка гипотез.",
        "role": "discovered",
        "excerpt": (
            "Методика проверки источников предлагает отделять подтверждённые ссылки от "
            "предположений. Каждая связь должна сопровождаться фрагментом первоисточника. "
            "Материал подготовлен Лабораторией открытых данных."
        ),
    },
    {
        "key": "page:air-sensors",
        "type": "PAGE",
        "title": "Публикация: сеть наблюдений за воздухом",
        "url": "https://demo-searx.example/posts/air-sensors",
        "domain": "demo-searx.example",
        "description": "Демо-публикация о проекте «Воздух города» и открытых данных о качестве воздуха.",
        "role": "discovered",
        "excerpt": (
            "Проект «Воздух города» объединяет сообщество наблюдателей и открытые данные "
            "о качестве воздуха. Автор публикации — Анна Северова."
        ),
    },
    {
        "key": "page:air-quality",
        "type": "PAGE",
        "title": "Открытые данные о качестве воздуха",
        "url": "https://demo-eco.example/data/air-quality",
        "domain": "demo-eco.example",
        "description": "Демо-набор данных с показателями городских датчиков и описанием методики измерений.",
        "role": "discovered",
        "excerpt": (
            "Набор открытых данных о качестве воздуха содержит часовые показания датчиков. "
            "Данные используются проектом «Воздух города» и сообществом наблюдателей."
        ),
    },
    {
        "key": "page:eco-registry",
        "type": "PAGE",
        "title": "Реестр экологических проектов",
        "url": "https://demo-eco.example/projects/registry",
        "domain": "demo-eco.example",
        "description": "Демо-реестр инициатив с указанием организаций и тем.",
        "role": "discovered",
        "excerpt": (
            "В реестре экологических проектов представлены инициативы по мониторингу воздуха. "
            "Организатор — Фонд «Гражданский мониторинг»."
        ),
    },
    {
        "key": "page:community-guide",
        "type": "PAGE",
        "title": "Гид по локальным сообществам",
        "url": "https://demo-community.example/guide",
        "domain": "demo-community.example",
        "description": "Демо-руководство: как организуются сообщества наблюдателей и кружки исследователей данных.",
        "role": "discovered",
        "excerpt": (
            "Гид описывает локальные сообщества: сообщество наблюдателей и кружок "
            "исследователей данных. Илья Ковалёв выступает как исследователь-методист."
        ),
    },
    # Topics
    {
        "key": "topic:civic-investigations",
        "type": "TOPIC",
        "title": "Гражданские расследования",
        "description": "Тема: общественные расследования на основе открытых источников.",
        "role": "manual",
    },
    {
        "key": "topic:eco-monitoring",
        "type": "TOPIC",
        "title": "Экологический мониторинг",
        "description": "Тема: наблюдение за состоянием окружающей среды.",
        "role": "manual",
    },
    {
        "key": "topic:open-data",
        "type": "TOPIC",
        "title": "Открытые данные",
        "description": "Тема: открытые наборы данных и методы их проверки.",
        "role": "manual",
    },
    # Projects
    {
        "key": "project:air-city",
        "type": "PROJECT",
        "title": "Воздух города",
        "url": "https://demo-eco.example/projects/air-city",
        "domain": "demo-eco.example",
        "description": "Демо-проект сети городских датчиков качества воздуха.",
        "role": "manual",
    },
    {
        "key": "project:methods-archive",
        "type": "PROJECT",
        "title": "Архив методик",
        "url": "https://demo-archive.example/methods",
        "domain": "demo-archive.example",
        "description": "Демо-проект: открытая библиотека методик проверки источников.",
        "role": "manual",
    },
    # Organizations
    {
        "key": "org:open-data-lab",
        "type": "ORGANIZATION",
        "title": "Лаборатория открытых данных",
        "url": "https://demo-lab.example/",
        "domain": "demo-lab.example",
        "description": "Демо-организация: методическая поддержка исследователей.",
        "role": "manual",
    },
    {
        "key": "org:civic-monitoring",
        "type": "ORGANIZATION",
        "title": "Фонд «Гражданский мониторинг»",
        "description": "Демо-организация: поддержка экологических и гражданских инициатив.",
        "role": "manual",
    },
    # Communities
    {
        "key": "community:observers",
        "type": "COMMUNITY",
        "title": "Сообщество наблюдателей",
        "description": "Демо-сообщество участников наблюдений за воздухом.",
        "role": "manual",
    },
    {
        "key": "community:data-circle",
        "type": "COMMUNITY",
        "title": "Кружок исследователей данных",
        "description": "Демо-сообщество: разбор наборов данных и методик.",
        "role": "manual",
    },
    # People (synthetic)
    {
        "key": "person:anna-severova",
        "type": "PERSON",
        "title": "Анна Северова",
        "description": "Синтетический демо-персонаж: автор публикации о сети наблюдений.",
        "role": "manual",
    },
    {
        "key": "person:ilya-kovalev",
        "type": "PERSON",
        "title": "Илья Ковалёв",
        "description": "Синтетический демо-персонаж: исследователь-методист.",
        "role": "manual",
    },
]

_EDGES: list[dict[str, Any]] = [
    # Real-link-shaped edges (confirmed, html_anchor) — synthetic sources.
    {
        "from": "page:civil-investigations",
        "to": "page:source-verification",
        "type": "LINKS_TO",
        "evidence": "https://demo-searx.example/maps/civil-investigations",
        "snippet": "«Методика проверки источников описана в открытом архиве методик.»",
        "method": "html_anchor",
        "status": "confirmed",
        "confidence": 1.0,
    },
    {
        "from": "page:civil-investigations",
        "to": "page:air-sensors",
        "type": "LINKS_TO",
        "evidence": "https://demo-searx.example/maps/civil-investigations",
        "snippet": "«Сеть наблюдений за воздухом упоминается как пример проекта…»",
        "method": "html_anchor",
        "status": "confirmed",
        "confidence": 1.0,
    },
    {
        "from": "page:air-sensors",
        "to": "page:air-quality",
        "type": "LINKS_TO",
        "evidence": "https://demo-searx.example/posts/air-sensors",
        "snippet": "«Открытые данные о качестве воздуха лежат в основе публикации.»",
        "method": "html_anchor",
        "status": "confirmed",
        "confidence": 1.0,
    },
    {
        "from": "page:air-quality",
        "to": "page:air-sensors",
        "type": "LINKS_TO",
        "evidence": "https://demo-eco.example/data/air-quality",
        "snippet": "«Данные используются проектом „Воздух города“.»",
        "method": "html_anchor",
        "status": "confirmed",
        "confidence": 1.0,
    },
    {
        "from": "page:eco-registry",
        "to": "page:air-quality",
        "type": "LINKS_TO",
        "evidence": "https://demo-eco.example/projects/registry",
        "snippet": "«Набор данных о качестве воздуха включён в реестр.»",
        "method": "html_anchor",
        "status": "confirmed",
        "confidence": 1.0,
    },
    {
        "from": "page:community-guide",
        "to": "page:air-sensors",
        "type": "LINKS_TO",
        "evidence": "https://demo-community.example/guide",
        "snippet": "«Сообщество наблюдателей участвует в проекте сети датчиков.»",
        "method": "html_anchor",
        "status": "confirmed",
        "confidence": 1.0,
    },
    # Structural SAME_DOMAIN
    {
        "from": "page:civil-investigations",
        "to": "domain:searx",
        "type": "SAME_DOMAIN",
        "evidence": "https://demo-searx.example/maps/civil-investigations",
        "snippet": "Домен страницы: demo-searx.example",
        "method": "structural",
        "status": "confirmed",
        "confidence": 1.0,
    },
    {
        "from": "page:air-sensors",
        "to": "domain:searx",
        "type": "SAME_DOMAIN",
        "evidence": "https://demo-searx.example/posts/air-sensors",
        "snippet": "Домен страницы: demo-searx.example",
        "method": "structural",
        "status": "confirmed",
        "confidence": 1.0,
    },
    {
        "from": "page:source-verification",
        "to": "domain:archive",
        "type": "SAME_DOMAIN",
        "evidence": "https://demo-archive.example/methods/source-verification",
        "snippet": "Домен страницы: demo-archive.example",
        "method": "structural",
        "status": "confirmed",
        "confidence": 1.0,
    },
    {
        "from": "website:archive",
        "to": "domain:archive",
        "type": "SAME_DOMAIN",
        "evidence": "https://demo-archive.example/",
        "snippet": "Домен сайта: demo-archive.example",
        "method": "structural",
        "status": "confirmed",
        "confidence": 1.0,
    },
    {
        "from": "page:air-quality",
        "to": "domain:eco",
        "type": "SAME_DOMAIN",
        "evidence": "https://demo-eco.example/data/air-quality",
        "snippet": "Домен страницы: demo-eco.example",
        "method": "structural",
        "status": "confirmed",
        "confidence": 1.0,
    },
    {
        "from": "page:eco-registry",
        "to": "domain:eco",
        "type": "SAME_DOMAIN",
        "evidence": "https://demo-eco.example/projects/registry",
        "snippet": "Домен страницы: demo-eco.example",
        "method": "structural",
        "status": "confirmed",
        "confidence": 1.0,
    },
    # ABOUT
    {
        "from": "page:civil-investigations",
        "to": "topic:civic-investigations",
        "type": "ABOUT",
        "evidence": "https://demo-searx.example/maps/civil-investigations",
        "snippet": "«Карта гражданских расследований собирает примеры общественных инициатив.»",
        "method": "manual",
        "status": "confirmed",
        "confidence": 0.9,
    },
    {
        "from": "page:air-sensors",
        "to": "topic:eco-monitoring",
        "type": "ABOUT",
        "evidence": "https://demo-searx.example/posts/air-sensors",
        "snippet": "«Проект объединяет данные о качестве воздуха.»",
        "method": "manual",
        "status": "confirmed",
        "confidence": 0.9,
    },
    {
        "from": "page:air-quality",
        "to": "topic:open-data",
        "type": "ABOUT",
        "evidence": "https://demo-eco.example/data/air-quality",
        "snippet": "«Набор открытых данных о качестве воздуха…»",
        "method": "manual",
        "status": "confirmed",
        "confidence": 0.95,
    },
    {
        "from": "page:source-verification",
        "to": "topic:civic-investigations",
        "type": "ABOUT",
        "evidence": "https://demo-archive.example/methods/source-verification",
        "snippet": "«Методика проверки источников для гражданских исследований.»",
        "method": "manual",
        "status": "confirmed",
        "confidence": 0.9,
    },
    {
        "from": "website:archive",
        "to": "topic:open-data",
        "type": "ABOUT",
        "evidence": "https://demo-archive.example/",
        "snippet": "«Открытый архив методик и данных.»",
        "method": "manual",
        "status": "confirmed",
        "confidence": 0.85,
    },
    {
        "from": "project:methods-archive",
        "to": "topic:civic-investigations",
        "type": "ABOUT",
        "evidence": "https://demo-archive.example/methods",
        "snippet": "Проект посвящён методикам гражданских расследований.",
        "method": "manual",
        "status": "confirmed",
        "confidence": 0.85,
    },
    {
        "from": "project:air-city",
        "to": "topic:eco-monitoring",
        "type": "ABOUT",
        "evidence": "https://demo-eco.example/projects/air-city",
        "snippet": "Проект посвящён экологическому мониторингу воздуха.",
        "method": "manual",
        "status": "confirmed",
        "confidence": 0.9,
    },
    # MENTIONS
    {
        "from": "page:air-sensors",
        "to": "project:air-city",
        "type": "MENTIONS",
        "evidence": "https://demo-searx.example/posts/air-sensors",
        "snippet": "«Проект „Воздух города“ объединяет сообщество наблюдателей…»",
        "method": "manual",
        "status": "confirmed",
        "confidence": 0.9,
    },
    {
        "from": "page:source-verification",
        "to": "org:open-data-lab",
        "type": "MENTIONS",
        "evidence": "https://demo-archive.example/methods/source-verification",
        "snippet": "«Материал подготовлен Лабораторией открытых данных.»",
        "method": "manual",
        "status": "confirmed",
        "confidence": 0.9,
    },
    {
        "from": "page:eco-registry",
        "to": "org:civic-monitoring",
        "type": "MENTIONS",
        "evidence": "https://demo-eco.example/projects/registry",
        "snippet": "«Организатор — Фонд „Гражданский мониторинг“.»",
        "method": "manual",
        "status": "confirmed",
        "confidence": 0.9,
    },
    {
        "from": "page:community-guide",
        "to": "community:observers",
        "type": "MENTIONS",
        "evidence": "https://demo-community.example/guide",
        "snippet": "«Гид описывает локальные сообщества: сообщество наблюдателей…»",
        "method": "manual",
        "status": "confirmed",
        "confidence": 0.9,
    },
    {
        "from": "page:community-guide",
        "to": "community:data-circle",
        "type": "MENTIONS",
        "evidence": "https://demo-community.example/guide",
        "snippet": "«…и кружок исследователей данных.»",
        "method": "manual",
        "status": "confirmed",
        "confidence": 0.9,
    },
    # AUTHORED_BY
    {
        "from": "page:air-sensors",
        "to": "person:anna-severova",
        "type": "AUTHORED_BY",
        "evidence": "https://demo-searx.example/posts/air-sensors",
        "snippet": "«Автор публикации — Анна Северова.»",
        "method": "manual",
        "status": "confirmed",
        "confidence": 0.85,
    },
    {
        "from": "page:source-verification",
        "to": "person:ilya-kovalev",
        "type": "AUTHORED_BY",
        "evidence": "https://demo-archive.example/methods/source-verification",
        "snippet": "Методист: Илья Ковалёв (синтетический пример).",
        "method": "manual",
        "status": "unverified",
        "confidence": 0.6,
    },
    # REFERENCES
    {
        "from": "page:civil-investigations",
        "to": "website:archive",
        "type": "REFERENCES",
        "evidence": "https://demo-searx.example/maps/civil-investigations",
        "snippet": "«Методика проверки источников описана в открытом архиве методик.»",
        "method": "manual",
        "status": "confirmed",
        "confidence": 0.85,
    },
    {
        "from": "project:air-city",
        "to": "page:air-quality",
        "type": "REFERENCES",
        "evidence": "https://demo-eco.example/projects/air-city",
        "snippet": "Проект ссылается на открытый набор данных о качестве воздуха.",
        "method": "manual",
        "status": "confirmed",
        "confidence": 0.8,
    },
    # RELATED_TO
    {
        "from": "project:air-city",
        "to": "org:civic-monitoring",
        "type": "RELATED_TO",
        "evidence": "https://demo-eco.example/projects/registry",
        "snippet": "Фонд поддерживает экологические инициативы (демо-связь).",
        "method": "manual",
        "status": "unverified",
        "confidence": 0.6,
    },
    {
        "from": "community:observers",
        "to": "project:air-city",
        "type": "RELATED_TO",
        "evidence": "https://demo-community.example/guide",
        "snippet": "Сообщество наблюдателей участвует в проекте сети датчиков.",
        "method": "manual",
        "status": "confirmed",
        "confidence": 0.75,
    },
    {
        "from": "person:ilya-kovalev",
        "to": "community:data-circle",
        "type": "RELATED_TO",
        "evidence": "https://demo-community.example/guide",
        "snippet": "Илья Ковалёв ведёт кружок исследователей данных (демо).",
        "method": "manual",
        "status": "unverified",
        "confidence": 0.55,
    },
    {
        "from": "website:archive",
        "to": "org:open-data-lab",
        "type": "RELATED_TO",
        "evidence": "https://demo-archive.example/",
        "snippet": "Архив методик поддерживается Лабораторией открытых данных.",
        "method": "manual",
        "status": "confirmed",
        "confidence": 0.7,
    },
    # HYPOTHESIS (explicitly speculative)
    {
        "from": "person:anna-severova",
        "to": "org:open-data-lab",
        "type": "HYPOTHESIS",
        "evidence": "https://demo-searx.example/hypotheses/author-affiliation",
        "snippet": "Гипотеза для проверки: автор публикации может быть связана с лабораторией.",
        "method": "manual",
        "status": "hypothesis",
        "confidence": 0.3,
    },
    {
        "from": "org:civic-monitoring",
        "to": "org:open-data-lab",
        "type": "HYPOTHESIS",
        "evidence": "https://demo-searx.example/hypotheses/lab-fund",
        "snippet": "Гипотеза для проверки: возможное совместное финансирование методик.",
        "method": "manual",
        "status": "hypothesis",
        "confidence": 0.25,
    },
    {
        "from": "page:community-guide",
        "to": "org:civic-monitoring",
        "type": "HYPOTHESIS",
        "evidence": "https://demo-community.example/guide",
        "snippet": "Гипотеза: гид может распространяться при поддержке фонда (не подтверждено).",
        "method": "manual",
        "status": "hypothesis",
        "confidence": 0.2,
    },
]


async def seed_demo(session: AsyncSession, *, reset: bool = False) -> tuple[Workspace, bool]:
    existing = await session.get(Workspace, DEMO_WORKSPACE_ID)
    if existing is not None and not reset:
        return existing, False

    if existing is not None:
        await session.delete(existing)
        await session.flush()
        await session.execute(delete(Node).where(Node.is_demo.is_(True)))
        await session.flush()

    now = utcnow()
    workspace = Workspace(
        id=DEMO_WORKSPACE_ID,
        title="Демо: карта гражданских исследований",
        query="демонстрационный набор",
        description=("Демонстрационный граф для знакомства с интерфейсом. " + DEMO_DISCLAIMER),
        seed_url="https://demo-searx.example/maps/civil-investigations",
        status="demo",
        is_demo=True,
        tags=["демо", "синтетические данные"],
        created_at=now,
        updated_at=now,
    )
    session.add(workspace)
    await session.flush()

    demo_nodes: dict[str, Node] = {}
    for spec in _NODES:
        key = spec["key"]
        node_id = _demo_id("node", key)
        node = await session.get(Node, node_id)
        if node is None:
            node = Node(
                id=node_id,
                type=spec["type"],
                canonical_key=f"demo:{key}",
                title=spec["title"],
                confidence=1.0,
                verification_status=VerificationStatus.UNVERIFIED.value,
                is_demo=True,
                meta={"demo": True},
            )
            session.add(node)
        local_source_id: str | None = None
        if spec["type"] == NodeType.PAGE.value:
            source_id = _demo_id("source", key)
            local_source_id = source_id
            source = await session.get(Source, source_id)
            if source is None:
                source = Source(id=source_id)
                session.add(source)
            source.workspace_id = workspace.id
            source.node_id = node_id
            source.kind = SourceKind.DEMO.value
            source.url = spec["url"]
            source.title = spec["title"]
            source.status = "synthetic"
            source.http_status = None
            source.content_type = "text/html"
            source.retrieved_at = now
            source.meta = {"demo": True, "disclaimer": DEMO_DISCLAIMER}
            await session.flush()

        local_confidence = 1.0 if spec["role"] in {"seed", "discovered"} else 0.8
        local_status = (
            VerificationStatus.CONFIRMED.value
            if spec["type"] in {"DOMAIN", "PAGE", "WEBSITE"}
            else VerificationStatus.UNVERIFIED.value
        )
        node.type = spec["type"]
        node.canonical_key = f"demo:{key}"
        node.url = spec.get("url")
        node.domain = spec.get("domain")
        # Global node is identity only; all synthetic presentation lives in the
        # demo workspace overlay/page below.
        if spec["type"] == NodeType.PAGE.value:
            node.title = spec["url"]
            node.confidence = 0.6
            node.verification_status = VerificationStatus.UNVERIFIED.value
        else:
            node.title = spec["title"]
            node.confidence = local_confidence
            node.verification_status = local_status
        node.description = None
        node.source_id = None
        node.is_demo = True
        node.meta = {"demo": True}
        node.discovered_at = node.discovered_at or now
        node.updated_at = now
        demo_nodes[key] = node
        await session.flush()

        link = await session.get(WorkspaceNode, (workspace.id, node.id))
        if link is None:
            link = WorkspaceNode(workspace_id=workspace.id, node_id=node.id)
            session.add(link)
        link.role = spec["role"]
        link.title = spec["title"]
        link.description = spec.get("description")
        link.source_id = local_source_id
        link.confidence = local_confidence
        link.verification_status = local_status
        link.tags = ["демо"]
        link.meta = {"demo": True}
        link.added_at = now
        link.updated_at = now
        await session.flush()

        if spec["type"] == NodeType.PAGE.value:
            text = spec.get("excerpt", spec["description"])
            page = await session.scalar(
                select(Page).where(Page.workspace_id == workspace.id, Page.node_id == node.id)
            )
            if page is None:
                page = Page(
                    workspace_id=workspace.id,
                    node_id=node.id,
                    requested_url=spec["url"],
                    final_url=spec["url"],
                )
                session.add(page)
            page.source_id = local_source_id
            page.requested_url = spec["url"]
            page.final_url = spec["url"]
            page.canonical_url = spec["url"]
            page.http_status = None
            page.content_type = "text/html"
            page.title = spec["title"]
            page.description = spec["description"]
            page.language = "ru"
            page.text_excerpt = text
            page.content_hash = None
            page.word_count = len(text.split()) if text else 0
            page.outlinks_count = 0
            page.fetched_at = now
            page.meta = {"demo": True, "disclaimer": DEMO_DISCLAIMER}
            page.availability_status = "available"
            page.freshness_status = "current"
            page.availability_checked_at = now
            page.last_success_at = now
            await session.flush()

    for spec in _EDGES:
        src = demo_nodes[spec["from"]]
        dst = demo_nodes[spec["to"]]
        edge_id = _demo_id("edge", f"{spec['from']}->{spec['to']}:{spec['type']}")
        edge = await session.get(Edge, edge_id)
        if edge is None:
            edge = Edge(id=edge_id)
            session.add(edge)
        edge.workspace_id = workspace.id
        edge.from_node_id = src.id
        edge.to_node_id = dst.id
        edge.type = EdgeType(spec["type"]).value
        edge.evidence_url = spec["evidence"]
        edge.evidence_snippet = spec["snippet"]
        edge.detection_method = spec["method"]
        edge.confidence = spec["confidence"]
        edge.verification_status = VerificationStatus(spec["status"]).value
        edge.discovered_at = now
        edge.meta = {"demo": True, "disclaimer": DEMO_DISCLAIMER}
        await session.flush()

    collection = Collection(
        id=_demo_id("collection", "favorites"),
        workspace_id=workspace.id,
        name="Избранное (демо)",
        description="Пример коллекции: методика и публикация о мониторинге воздуха.",
        is_default=True,
        created_at=now,
        updated_at=now,
    )
    session.add(collection)
    await session.flush()
    for key, note in (
        ("page:source-verification", "Ключевая методическая страница демо-набора."),
        ("page:air-sensors", "Пример публикации, связывающей проект и сообщество."),
    ):
        session.add(
            CollectionItem(
                collection_id=collection.id,
                node_id=demo_nodes[key].id,
                note=note,
                added_at=now,
            )
        )
    session.add(
        Note(
            id=_demo_id("note", "welcome"),
            workspace_id=workspace.id,
            node_id=demo_nodes["page:civil-investigations"].id,
            body=(
                "Это демонстрационная заметка. Набор синтетический: он показывает, как "
                "выглядят узлы, подтверждённые связи, семантические утверждения и гипотезы. "
                "Для реальных данных создайте отдельное исследование и запустите обход."
            ),
            created_at=now,
            updated_at=now,
        )
    )
    workspace.updated_at = now
    await session.commit()
    return workspace, True
