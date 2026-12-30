# Модель данных DEEP WEB ATLAS

СУБД: PostgreSQL (основной режим) / SQLite (локальный режим и тесты). Схема — SQLAlchemy 2 (`backend/app/models.py`),
миграции — Alembic (`backend/alembic/versions/0001_initial_schema.py`). Все идентификаторы — UUID-строки (36
символов), кроме автоинкрементного `crawl_events.id`. Даты — naive UTC в БД, в API — ISO-8601 со суффиксом `Z`.

## 1. Общая картина

```text
Workspace 1──* WorkspaceNode *──1 Node
    │                              ├──1 Page (для PAGE)
    │                              ├──* Source
    │                              └──* Edge (from/to)
    ├──* Edge (workspace-scoped)
    ├──* Source (workspace-scoped)
    ├──* CrawlJob 1──* CrawlTask
    │                  └──1 CrawlEvent (через job)
    ├──* Note (опц. node_id)
    └──* Collection 1──* CollectionItem *──1 Node
```

- **Узлы (`nodes`) — глобальные сущности атласа.** Канонический ключ (`canonical_key`) уникален: один и тот же
  URL/домен/сущность переиспользуются разными исследованиями.
- **Связи (`edges`) и источники (`sources`) принадлежат рабочей области** (`workspace_id`). Один и тот же
  факт в разных исследованиях имеет отдельные доказательства и статусы проверки.
- **Членство (`workspace_nodes`)** связывает узел с исследованием и хранит роль (`seed`, `discovered`, `manual`,
  `saved`).
- **Удаление рабочей области** каскадно удаляет её `workspace_nodes`, `edges`, `sources`, `crawl_jobs` (и их
  задачи/события), `notes`, `collections` (и элементы). Сами узлы и страницы остаются в атласе. Для удаления
  сиротских узлов пока нет автоматической очистки (осознанно: узлы общие).

## 2. Перечисления (`app/enums.py`)

| Перечисление | Значения | Примечание |
| --- | --- | --- |
| `NodeType` | `PAGE`, `DOMAIN`, `WEBSITE`, `TOPIC`, `PROJECT`, `ORGANIZATION`, `COMMUNITY`, `PERSON`, `CLUSTER` | `CLUSTER` существует только в агрегированном ответе `/api/graph?group=true`, в БД не сохраняется |
| `EdgeType` | `LINKS_TO`, `SAME_DOMAIN`, `MENTIONS`, `ABOUT`, `AUTHORED_BY`, `REFERENCES`, `RELATED_TO`, `HYPOTHESIS` | `LINKS_TO`/`SAME_DOMAIN` создаёт только краулер |
| `VerificationStatus` | `confirmed`, `unverified`, `hypothesis`, `rejected` | хранится в колонке `edges.status` |
| `JobStatus` | `queued`, `running`, `paused`, `completed`, `failed`, `cancelled` | |
| `TaskStatus` | `queued`, `running`, `fetched`, `skipped`, `error` | |
| `WorkspaceNodeRole` | `seed`, `discovered`, `manual`, `saved` | |
| `SourceKind` | `crawl`, `manual_url`, `search`, `ai`, `demo` | |
| `DetectionMethod` | `html_anchor`, `redirect`, `structural`, `manual`, `search_provider`, `ai_analysis` | в строчных полях также встречается `demo` |

Стиль связи (`style`) не хранится, а выводится из типа (`EDGE_STYLE_BY_TYPE`):

| Стиль | Типы | Визуал на карте и в легенде |
| --- | --- | --- |
| `link` | `LINKS_TO` | сплошная линия + стрелка, вердигри (реальная гиперссылка, `is_real_link=true`) |
| `structural` | `SAME_DOMAIN` | редкий пунктир (точки), серо-оливковый; без стрелки |
| `semantic` | `MENTIONS`, `ABOUT`, `AUTHORED_BY`, `REFERENCES`, `RELATED_TO` | длинный штрих со стрелкой, охра |
| `hypothesis` | `HYPOTHESIS` | короткий штрих со стрелкой, оксид |

## 3. Таблицы

### 3.1 `workspaces`
| Поле | Тип | Примечание |
| --- | --- | --- |
| `id` | String(36) PK | демо: `demo-atlas-workspace` |
| `title` | String(300) NOT NULL | |
| `query` | String(500) | исследовательский вопрос |
| `description` | Text | |
| `seed_url` | String(2048) | последний стартовый URL обхода |
| `status` | String(24) | `active` |
| `is_demo` | Boolean | только чтение, исключается из глобального графа/поиска |
| `tags` | JSON | список строк |
| `created_at` / `updated_at` | DateTime | |

### 3.2 `nodes`
| Поле | Тип | Примечание |
| --- | --- | --- |
| `id` | String(36) PK | |
| `type` | String(24) NOT NULL, индекс | `NodeType` |
| `canonical_key` | String(2200) UNIQUE NOT NULL | PAGE — нормализованный URL; DOMAIN — `domain:<site>`; смысловые — `<type>:<title.casefold()>` |
| `url` | String(2048) | |
| `domain` | String(255), индекс | site-домен (eTLD+1-подобный, см. `services/urls.py`) |
| `title` | String(500) | |
| `description` | Text | |
| `source_id` | String(36) | основной источник (без FK для гибкости) |
| `confidence` | Float | 0..1; краудер: PAGE 1.0 (загруженные) / 0.6 (найденные цели), смысловые вручную — 0.7 |
| `verification_status` | String(24) | `confirmed` для узлов обхода |
| `is_demo` | Boolean, индекс | |
| `meta` | JSON | `crawled`, `site_name`, `author`, `last_fetched_at`, `http_status`, `language`, `canonical_url`, `duplicate_of`, `manual`, `first_seen_from`, … |
| `discovered_at` / `updated_at` | DateTime | `updated_at` индексирован |

Индексы: `ix_nodes_type`, `ix_nodes_domain`, `ix_nodes_is_demo`, `ix_nodes_updated_at`; в PostgreSQL
дополнительно GIN `ix_nodes_fts` (задел под полнотекстовый поиск).

### 3.3 `workspace_nodes`
Составной PK `(workspace_id, node_id)`; FK на `workspaces.id` и `nodes.id` с `ON DELETE CASCADE`; поля `role`,
`tags` (JSON), `meta` (JSON), `added_at`. Индекс `ix_workspace_nodes_node_id`.
Роль выставляется при создании: корневая страница обхода — `seed`, обнаруженные — `discovered`, ручные
смысловые — `manual`, привязанные из глобального атласа — `saved`.

### 3.4 `edges`
| Поле | Тип | Примечание |
| --- | --- | --- |
| `id` | String(36) PK | |
| `from_node_id`, `to_node_id` | String(36) FK → `nodes.id` ON DELETE CASCADE | направленная связь |
| `type` | String(24) NOT NULL | `EdgeType` |
| `evidence_url` | String(2200) NOT NULL | первоисточник (для `LINKS_TO` — URL страницы-источника ссылки; для `SAME_DOMAIN` — URL страницы) |
| `evidence_snippet` | Text | цитата/якорь/фрагмент (≤ 1000 символов) |
| `detection_method` | String(32) NOT NULL | `html_anchor`, `structural`, `manual`, `ai_analysis`, … |
| `discovered_at` | DateTime | |
| `confidence` | Float | 0..1 |
| `status` (Python: `verification_status`) | String(24) NOT NULL | `confirmed` / `unverified` / `hypothesis` / `rejected` |
| `workspace_id` | String(36) FK → `workspaces.id` ON DELETE CASCADE | |
| `meta` | JSON | `anchor`, `is_external`, `manual`, `created_by`, `demo`, `ai_rationale`, `ai_evidence_quote`, `ai_suggested_type`, `requires_verification`, `verification_history`, … |

Ограничения и индексы: `UNIQUE (workspace_id, from_node_id, to_node_id, type, evidence_url)`
(`uq_edges_identity`) — одна и та же связь с тем же доказательством не дублируется; индексы по `from_node_id`,
`to_node_id`, `type`, `workspace_id`.

**Семантика статусов:**
- `LINKS_TO`: `confirmed` (ссылка найдена в HTML и подтверждена первоисточником автоматически).
- `SAME_DOMAIN`: `confirmed` (структурный факт принадлежности домену).
- Ручные смысловые связи: `unverified` по умолчанию; `HYPOTHESIS` — всегда `hypothesis`; пользователь может
  перевести в любой статус, каждый переход пишется в `meta.verification_history`
  (`{from, to, at, note}`; хранится последние 20 записей).
- AI-связи: `hypothesis`, `detection_method="ai_analysis"`, `confidence` 0.05–0.45,
  `meta.requires_verification=true`; дубликат (тот же `from/to/type/evidence_url`) переиспользуется.

### 3.5 `sources`
| Поле | Примечание |
| --- | --- |
| `id` PK | |
| `workspace_id`, `node_id` | FK с ON DELETE CASCADE; уникальность `(workspace_id, node_id, kind)` |
| `kind` | `crawl` / `manual_url` / `search` / `ai` / `demo` |
| `url`, `title`, `status` (`retrieved`, `manual`), `http_status`, `content_type`, `retrieved_at`, `meta` | |

Для страниц обхода источник обновляется при повторной загрузке (тот же `kind=crawl` и узел).

### 3.6 `pages`
1:1 с узлом типа `PAGE` (`node_id` PK, FK → `nodes.id` ON DELETE CASCADE). Хранит извлечённое содержимое:
`source_id`, `requested_url`, `final_url`, `canonical_url`, `http_status`, `content_type`, `title`,
`description`, `language`, `text_excerpt` (выдержка текста, до 4000 символов отдаётся в API), `content_hash`
(SHA-256 нормализованного текста для дедупликации), `word_count`, `outlinks_count`, `fetched_at`, `etag`,
`last_modified`, `meta`. Полный HTML не хранится — только извлечённые данные (снижение риска XSS и объёма).

### 3.7 Задания обхода: `crawl_jobs`, `crawl_tasks`, `crawl_events`

**`crawl_jobs`**: `id`, `workspace_id` (FK CASCADE, индекс), `root_url`, `status`, `max_depth`, `max_pages`,
`max_pages_per_domain`, `follow_external`, `request_delay_ms`, счётчики `pages_fetched`, `pages_failed`,
`pages_skipped`, `nodes_discovered`, `error` (текст внутренней ошибки задания), `config` (JSON), `created_at`,
`started_at`, `finished_at`, `updated_at`. В одной рабочей области допускается не более одного задания в
статусе `queued`/`running`/`paused` (проверка в API).

**`crawl_tasks`**: `id`, `job_id` (FK CASCADE), `url`, `normalized_url`, `url_hash` (SHA-256), `domain`, `depth`,
`parent_url`, `status`, `error`, `discovered_at`, `processed_at`. Уникальность `(job_id, url_hash)`
(`uq_crawl_tasks_job_url`) — одна страница не ставится в очередь дважды; индексы `(job_id, status)`,
`(job_id, domain)`.

**`crawl_events`**: `id` (autoincrement), `job_id` (FK CASCADE), `level` (`info`/`warning`/`error`),
`event_type` (`job_created`, `job_started`, `job_paused`, `job_resumed`, `page_fetched`, `page_skipped`,
`page_error`, `persist_error`, `job_completed`, `job_failed`, `job_cancelled`, …), `message`, `data` (JSON),
`created_at`. Индекс `(job_id, id)`. API отдаёт последние 200 событий в хронологическом порядке.

### 3.8 Заметки и коллекции

**`notes`**: `id`, `workspace_id` (FK CASCADE), `node_id` (FK CASCADE, nullable), `body` (до 8000 символов),
`created_at`, `updated_at`; индекс `(workspace_id, node_id)`. Заметка с `node_id` отображается и в журнале
исследования, и в досье узла. В демо-исследовании создание/изменение/удаление запрещено (409).

**`collections`**: `id`, `workspace_id` (FK CASCADE), `name`, `description`, `is_default`, даты. При создании
исследования создаётся коллекция «Избранное» (`is_default=true`).

**`collection_items`**: PK `(collection_id, node_id)`; FK CASCADE на коллекцию и узел; `note` (текст),
`added_at`. Добавлять можно только узлы, привязанные к рабочей области (`workspace_nodes`); для демо — запрещено.

## 4. Представление графа (`GET /api/graph`)

1. **Отбор узлов:** по режиму (global — узлы не-демо рабочих областей; local — узлы данной рабочей области),
   фильтру типов, текстовому фильтру `q` (все токены входят в title/description/url), сортировка и лимит
   (`limit` или `GRAPH_MAX_NODES=600`). `truncated_nodes` сигнализирует об усечении.
2. **Отбор связей:** связи только между выбранными узлами; в local — только данной рабочей области; в global —
   все не-демо рабочие области; фильтр `edge_types`; по умолчанию исключаются `rejected` (если
   `include_rejected=false`).
3. **Слияние (merge) на чтении:** связи с одинаковыми `(from, to, type)` объединяются в одну запись:
   `evidence_count`, `edge_ids`, `evidence[]` (до 20 подтверждений), лучшие `confidence`/`verification_status`
   по приоритету `confirmed > unverified > hypothesis > rejected`; `id` — идентификатор лучшего ребра.
   `edge.style` и `is_real_link` выводятся из типа.
4. **Группировка (`group=true`):** узлы `PAGE`, `WEBSITE`, `DOMAIN` с известным доменом заменяются узлом
   `CLUSTER` (`id=cluster:<domain>`, квадрат на карте). Мета кластера: `kind=domain_cluster`, `domain`,
   `members` (до 40: `{id,title,type,url,is_demo}`), `members_total`, `type_counts`, `internal_edges`
   (число не-`SAME_DOMAIN` связей, свёрнутых внутрь). Связи между кластерами/узлами сливаются по
   `(from, to, type)`; внутренние связи не показываются. Семантические узлы (TOPIC, PROJECT, …) остаются
   отдельными.
5. **Мета ответа:** `matched_nodes`, `shown_nodes`, `matched_edges`, `shown_edges`, `truncated_*`,
   `grouped_by_domain`, `limits`, `last_crawl_finished_at`, `coverage_statement` (для демо — `demo_disclaimer`),
   `is_demo`. Степень (`degree`) узлов пересчитывается по показанным связям.

`GET /api/nodes/{id}` (с необязательным `workspace_id`) возвращает узел, роль, рабочую область, страницу,
источники, заметки (если задана рабочая область), членства во всех исследованиях, коллекции (в этой рабочей
области) и инцидентные связи (до 300) с направлением и краткой карточкой второго конца. В глобальном режиме
возвращаются связи всех не-демо исследований.

`GET /api/edges/{id}` возвращает ребро, оба узла, рабочую область и все подтверждения (строки `edges` с теми
же `from/to/type/workspace`). `PATCH /api/edges/{id}` меняет только статус проверки (и пишет историю);
для демо — 409.

## 5. Инварианты и правила целостности

1. `edges.workspace_id` всегда заполнен для связей, созданных через API/обход; оба конца должны существовать.
   Членство концов в рабочей области проверяется для ручных связей (422, если узел не в исследовании).
2. `LINKS_TO` и `SAME_DOMAIN` не создаются через `POST /api/workspaces/{id}/edges` (422).
3. Ручной узел не перезаписывает заголовок/описание существующего узла с тем же `canonical_key`; он лишь
   привязывается к исследованию (при отсутствии описания — дополняет его).
4. Дедупликация страниц: нормализованный URL (`canonical_key`) переиспользует существующий узел `PAGE`.
   Если страница содержит ≥ 30 слов и её `content_hash` совпадает с уже загруженной страницей этой же
   рабочей области (с другим `canonical_key`), узел помечается `meta.duplicate_of` / `page.meta.duplicate_of`,
   а ссылки с такой страницы не расширяют очередь и не создают новых связей. Извлечённый `<link rel=canonical>`
   сохраняется в `pages.canonical_url`, но не подменяет URL загрузки. (См.
   `services/crawler.py::_apply_outcome_in_session`.)
5. Демо-объекты (`is_demo=true` у узлов/связей, `meta.demo=true` у связей) не изменяются и не показываются в
   глобальном графе; демо-рабочая область не принимает мутации (409), кроме удаления.
6. Все внешние ключи включены (`PRAGMA foreign_keys=ON` в SQLite; FK в PostgreSQL); каскады описаны выше.
7. Время: `utcnow()` — naive UTC; сериализация — `iso_utc` (`YYYY-MM-DDTHH:MM:SSZ`).

## 6. Миграции

- `0001_initial_schema.py` создаёт все 12 таблиц, индексы и уникальные ограничения; для PostgreSQL добавляет
  GIN-индекс `ix_nodes_fts`; для SQLite использует `batch_alter_table` при изменениях.
- `alembic/env.py` берёт URL из `ALEMBIC_DATABASE_URL` или `Settings().database_url`; приводит
  `postgresql://` к `postgresql+asyncpg://`.
- Проверено: `alembic upgrade head` → `alembic check` (нет новых операций) → `downgrade base` → `upgrade head`
  на временной SQLite-БД. На PostgreSQL миграция не запускалась (нет сервера в среде).

## 7. Примеры (сокращённо)

```json
// Узел в ответе /api/graph
{
  "id": "…", "type": "PAGE", "canonical_key": "https://example.com/",
  "title": "Example Domain", "url": "https://example.com/", "domain": "example.com",
  "description": null, "confidence": 1.0, "verification_status": "confirmed",
  "is_demo": false, "degree": 1, "meta": {"crawled": true},
  "role": "seed", "tags": []
}

// Связь (после слияния) в ответе /api/graph
{
  "id": "…", "from_node_id": "…", "to_node_id": "…", "type": "LINKS_TO",
  "style": "link", "is_real_link": true,
  "evidence_url": "https://example.com/",
  "evidence_snippet": "More information...",
  "detection_method": "html_anchor", "confidence": 1.0,
  "verification_status": "confirmed", "workspace_id": "…",
  "evidence_count": 1, "edge_ids": ["…"], "evidence": [{ "edge_id": "…", "…": "…" }]
}
```
