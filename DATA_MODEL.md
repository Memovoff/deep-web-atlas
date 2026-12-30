# Модель данных DEEP WEB ATLAS

Версия схемы: **0.1.1** (миграции Alembic `0001_initial_schema` → `0002_workspace_isolated_pages`).
СУБД: PostgreSQL (основной режим) / SQLite (локальный режим и тесты). Схема — SQLAlchemy 2
(`backend/app/models.py`). Все идентификаторы — UUID-строки (36 символов), кроме автоинкрементного
`crawl_events.id`. Даты — naive UTC в БД, в API — ISO-8601 с суффиксом `Z`.

## 1. Общая картина

```text
Workspace 1──* WorkspaceNode *──1 Node
    │                              ├──* Page (workspace-scoped, PK: workspace_id + node_id)
    │                              ├──* Source (workspace-scoped)
    │                              └──* Edge (from/to, workspace-scoped)
    ├──* Edge (workspace-scoped)
    ├──* Source (workspace-scoped)
    ├──* CrawlJob 1──* CrawlTask
    │                  └──* CrawlEvent (через job)
    ├──* Note (опц. node_id)
    └──* Collection 1──* CollectionItem *──1 Node

LegacyPage, LegacyNodeSnapshot — архив записей 0.1.0 без доказанного workspace (в API не отдаются)
```

- **`Node` — только глобальная сущность/идентичность.** Канонический ключ (`canonical_key`) уникален:
  один URL/домен/сущность переиспользуется разными исследованиями. `title` для `PAGE` — нейтральный URL
  (для смысловых узлов — каноническое имя сущности), `description` и `source_id` у новых и мигрированных
  узлов пусты, `meta` содержит только статические признаки (например, `{"demo": true}`). Обход, ручные
  описания и AI больше не изменяют глобальные поля `Node`.
- **`WorkspaceNode` — членство и контекст узла в конкретном исследовании.** Хранит роль, теги,
  `meta`, а также `title`, `description`, `source_id`, `confidence`, `verification_status`, `updated_at`.
  Это позволяет одному и тому же глобальному узлу выглядеть и иметь метаданные по-разному в разных
  исследованиях без дублирования `Node`.
- **`Page` — извлечённое содержимое страницы, изолированное по workspace.** Составной первичный ключ
  `(workspace_id, node_id)`. Один `Node` может иметь независимые строки `Page` в разных исследованиях;
  повторный обход меняет только строку своего исследования.
- **`Source` и `Edge` принадлежат рабочей области** (`workspace_id`). Один и тот же факт в разных
  исследованиях имеет отдельные источники, доказательства и статусы проверки.
- **Удаление рабочей области** каскадно удаляет её `workspace_nodes`, `pages`, `edges`, `sources`,
  `crawl_jobs` (и их задачи/события), `notes`, `collections` (и элементы). Общие `nodes` не удаляются;
  автоматической очистки сиротских узлов нет (осознанно: узлы общие). Удаление одной работы не повреждает
  данные другой.
- **Legacy-таблицы** (`legacy_pages`, `legacy_node_snapshots`) сохраняют старые записи, происхождение
  которых невозможно доказать. Они не участвуют в API графа/поиска/AI/экспорта.

## 2. Перечисления (`app/enums.py`)

| Перечисление | Значения | Примечание |
| --- | --- | --- |
| `NodeType` | `PAGE`, `DOMAIN`, `WEBSITE`, `TOPIC`, `PROJECT`, `ORGANIZATION`, `COMMUNITY`, `PERSON`, `CLUSTER` | `CLUSTER` существует только в агрегированном ответе `/api/graph?group=true`, в БД не сохраняется |
| `EdgeType` | `LINKS_TO`, `SAME_DOMAIN`, `MENTIONS`, `ABOUT`, `AUTHORED_BY`, `REFERENCES`, `RELATED_TO`, `HYPOTHESIS` | `LINKS_TO`/`SAME_DOMAIN` создаёт только краулер |
| `VerificationStatus` | `confirmed`, `unverified`, `hypothesis`, `rejected` | хранится в `edges.status` и в контексте `workspace_nodes.verification_status` |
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

Всего в метаданных SQLAlchemy **15 таблиц**: 13 рабочих/служебных (включая `provider_configs`) и 2
legacy-архива.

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

### 3.2 `nodes` — глобальная идентичность
| Поле | Тип | Примечание |
| --- | --- | --- |
| `id` | String(36) PK | |
| `type` | String(24) NOT NULL, индекс | `NodeType` |
| `canonical_key` | String(2200) UNIQUE NOT NULL | PAGE — нормализованный URL; DOMAIN — `domain:<site>`; смысловые — `<type>:<title.casefold()>` |
| `url` | String(2048) | |
| `domain` | String(255), индекс | site-домен (eTLD+1-подобный, см. `services/urls.py`) |
| `title` | String(500) | для `PAGE` — нейтральный URL; для смысловых — каноническое имя |
| `description` | Text | в 0.1.1 не заполняется локальными данными; старые значения перенесены/архивированы миграцией |
| `source_id` | String(36) | в 0.1.1 не используется для локального контекста; очищен миграцией |
| `confidence` | Float | глобальное значение по умолчанию; для `PAGE` — 0.6 |
| `verification_status` | String(24) | глобальное значение по умолчанию; для `PAGE` — `unverified` |
| `is_demo` | Boolean, индекс | |
| `meta` | JSON | только статические/демо-признаки (`{"demo": true}`); локальные метаданные — в `WorkspaceNode`/`Page` |
| `discovered_at` / `updated_at` | DateTime | `updated_at` индексирован; обход не перезаписывает его у существующего глобального узла |

Индексы: `ix_nodes_type`, `ix_nodes_domain`, `ix_nodes_is_demo`, `ix_nodes_updated_at`; в PostgreSQL
дополнительно GIN `ix_nodes_fts` (задел под полнотекстовый поиск).

### 3.3 `workspace_nodes` — членство и контекст в исследовании
Составной PK `(workspace_id, node_id)`; FK на `workspaces.id` и `nodes.id` с `ON DELETE CASCADE`;
индекс `ix_workspace_nodes_node_id`.

| Поле | Примечание |
| --- | --- |
| `role` | `seed` / `discovered` / `manual` / `saved` |
| `title`, `description` | локальные заголовок/описание (для PAGE с `Page` заголовок/описание берутся из `Page`) |
| `source_id` | логическая ссылка на `sources.id` (источник этой рабочей области; без FK, чтобы не создавать цикл) |
| `confidence`, `verification_status` | локальные значения; для `PAGE` обновляются обходом только своего исследования |
| `tags`, `meta` | локальные теги и метаданные (например, `crawled`, `first_seen_from`, `demo`, `kind`) |
| `added_at`, `updated_at` | время добавления и последнего локального обновления контекста |

### 3.4 `pages` — содержимое страницы в разрезе исследования
Составной PK `(workspace_id, node_id)`: одна актуальная запись страницы на пару «исследование + узел».
FK `workspace_id → workspaces.id ON DELETE CASCADE`, `node_id → nodes.id ON DELETE CASCADE`.
Индексы: `ix_pages_node_id`, `ix_pages_workspace_content_hash (workspace_id, content_hash)`,
`ix_pages_workspace_fetched_at (workspace_id, fetched_at)`.

Поля: `source_id` (логическая ссылка на источник обхода этой рабочей области), `requested_url`,
`final_url`, `canonical_url`, `http_status`, `content_type`, `title`, `description`, `language`,
`text_excerpt` (выдержка текста; до 4000 символов отдаётся в API), `content_hash` (SHA-256
нормализованного текста), `word_count`, `outlinks_count`, `fetched_at`, `etag`, `last_modified`, `meta`.
`meta` хранит локальные `duplicate_of`, `site_name`, `author`, `demo`/`disclaimer`. Полный HTML не
хранится.

- Повторный обход в workspace A обновляет только `(A, node_id)`; строка `(B, node_id)` не меняется.
- Дедупликация по `content_hash` (при ≥ 30 словах) ищет совпадения **только в том же `workspace_id`**.
- Удаление исследования удаляет его `pages`; строка другого исследования и общий `Node` сохраняются.
- Для отсутствующей локальной `Page` API использует нейтральный fallback (заголовок из `WorkspaceNode`
  или URL глобального `Node`, описание `null`), не подставляя содержимое другого исследования.

### 3.5 `sources`
`id` PK; `workspace_id`, `node_id` (FK с `ON DELETE CASCADE`); уникальность `(workspace_id, node_id, kind)`.
Поля: `kind` (`crawl` / `manual_url` / `search` / `ai` / `demo`), `url`, `title`, `status`
(`retrieved`, `manual`), `http_status`, `content_type`, `retrieved_at`, `meta`.
Для страниц обхода источник обновляется при повторной загрузке только в своей рабочей области (тот же
`workspace_id`, `node_id`, `kind=crawl`). Локальное досье отдаёт источники только выбранного
`workspace_id`; глобальное досье не показывает источники исследований.

### 3.6 `edges`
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
| `meta` | JSON | `anchor`, `is_external`, `manual`, `created_by`, `demo`, `ai`-поля, `requires_verification`, `verification_history`, … |

Ограничения и индексы: `UNIQUE (workspace_id, from_node_id, to_node_id, type, evidence_url)`
(`uq_edges_identity`); индексы по `from_node_id`, `to_node_id`, `type`, `workspace_id`.
Семантика статусов прежняя: `LINKS_TO`/`SAME_DOMAIN` — `confirmed`; ручные — `unverified`, `HYPOTHESIS`
— `hypothesis`; AI-связи — `HYPOTHESIS`/`ai_analysis`/уверенность 0.05–0.45/`requires_verification=true`.

### 3.7 Задания обхода: `crawl_jobs`, `crawl_tasks`, `crawl_events`
Без изменений по полям относительно 0.1.0:
- **`crawl_jobs`**: `workspace_id` (FK CASCADE, индекс), `root_url`, `status`, лимиты, счётчики, `error`,
  `config`, даты; не более одного активного/приостановленного задания на рабочую область (проверка в API).
- **`crawl_tasks`**: `job_id` (FK CASCADE), URL/normalized/url_hash/domain/depth/parent_url/status/error,
  даты; уникальность `(job_id, url_hash)`, индексы `(job_id, status)`, `(job_id, domain)`.
- **`crawl_events`**: `id` autoincrement, `job_id` (FK CASCADE), `level`, `event_type`, `message`,
  `data`, `created_at`; индекс `(job_id, id)`.

### 3.8 Заметки и коллекции
- **`notes`**: `id`, `workspace_id` (FK CASCADE), `node_id` (FK CASCADE, nullable), `body` (≤ 8000),
  даты; индекс `(workspace_id, node_id)`. Заголовок узла в API заметок берётся из контекста этой
  рабочей области, а не из глобального `Node`.
- **`collections`**: `id`, `workspace_id` (FK CASCADE), `name`, `description`, `is_default`, даты;
  при создании исследования создаётся «Избранное».
- **`collection_items`**: PK `(collection_id, node_id)`; FK CASCADE; `note`, `added_at`. Названия и
  статусы узлов в ответе коллекции берутся из контекста её рабочей области.

### 3.9 Legacy-архив (не отдаётся API)
- **`legacy_pages`**: PK `node_id`; копия полей старой `pages` (`source_id`, URL, `http_status`,
  `content_type`, `title`, `description`, `language`, `text_excerpt`, `content_hash`, `word_count`,
  `outlinks_count`, `fetched_at`, `etag`, `last_modified`, `meta`) + `legacy_reason`, `archived_at`.
- **`legacy_node_snapshots`**: PK `node_id`; старые `title`, `description`, `source_id`, `meta` +
  `legacy_reason`, `archived_at`.
- Причины: `no_source`, `source_unresolved`, `source_conflict`, `node_missing`,
  `ambiguous_membership`, `ambiguous_page_owner`, `page_owner_conflict`, `membership_missing`,
  `no_membership`, `duplicate_workspace_node`, `forced_owner_missing`.

### 3.10 `provider_configs`
Служебная таблица настроек провайдеров (без изменений).

## 4. Правила разрешения данных (изоляция)

1. **Локальный режим** (`workspace_id` задан в графе/досье/поиске/экспорте/AI):
   - заголовок узла: `Page.title` → `WorkspaceNode.title` → нейтральный `Node.title`;
   - описание: `Page.description` (если не NULL) → `WorkspaceNode.description` → `null`;
   - `source_id`: `Page.source_id` → `WorkspaceNode.source_id`;
   - `meta`: `WorkspaceNode.meta` + `Page.meta` и производные поля страницы (`crawled`, `last_fetched_at`,
     `http_status`, `language`, `canonical_url`);
   - `confidence`/`verification_status`: из `WorkspaceNode`, иначе для страницы `1.0/confirmed`, иначе
     глобальные значения; `updated_at`: `Page.fetched_at` → `WorkspaceNode.updated_at` → `Node.updated_at`.
   - `Page` и `Source` запрашиваются строго с `workspace_id`; чужой `workspace_id` в запросе не даёт
     доступа к странице/источникам/связям/заметкам другого исследования.
2. **Глобальный режим** (без `workspace_id`):
   - отдаются только глобальные поля `Node` (нейтральный `title`, `description` из глобальной схемы,
     `meta` без локальных данных); `page = null`, локальные `sources` не показываются;
   - глобальный поиск ранжирует только глобальную идентичность (`title`/URL/domain/canonical_key), без
     локальных описаний, заголовков страниц и текстов; демо-набор исключён;
   - глобальный граф по-прежнему объединяет рёбра всех реальных (не-демо) исследований с провенансом в
     `evidence[]`, но узлы не получают локальных заголовков/описаний/страниц.
3. **Поиск:** локальный — по контексту выбранного исследования, включая `Page.text_excerpt`; глобальный
   — только глобальная идентичность.
4. **Экспорт:** JSON и Markdown содержат только данные выбранного исследования; в узел JSON добавлено
   вложенное поле `page` (если в этом исследовании есть страница); названия в заметках/коллекциях/рёбрах
   берутся из локального контекста.
5. **AI:** `_load_node_context` читает `WorkspaceNode` + `Page` только текущего `workspace_id`; кандидаты
   для связей — только узлы этой рабочей области с их локальными описаниями; текст демо берётся из
   `Page.text_excerpt`, а не из глобального `Node.meta`.
6. **Краулер:** результат пишется в `Page(workspace_id, node_id)`, `WorkspaceNode` и `Source` workspace
   задания; глобальный `Node` создаётся нейтральным и не мутируется повторным обходом. Дедупликация
   `content_hash` ограничена `workspace_id`. Ошибки/пустые страницы не перезаписывают чужие и прежние
   локальные данные.

## 5. Инварианты и правила целостности

1. `edges.workspace_id` заполнен для связей API/обхода; концы принадлежат рабочей области (для ручных
   связей проверяется членство, 422).
2. `LINKS_TO` и `SAME_DOMAIN` не создаются через `POST /api/workspaces/{id}/edges` (422).
3. Глобальный `Node` не перезаписывается ручным добавлением/обходом другого исследования; локальные
   title/description/meta/source_id живут в `WorkspaceNode`/`Page`.
4. `Page` уникальна по `(workspace_id, node_id)`; дедупликация текста — в пределах workspace.
5. Демо-объекты (`is_demo=true`, `meta.demo=true`) не изменяются и не показываются в глобальном графе;
   демо-рабочая область не принимает мутации (409), кроме удаления.
6. Внешние ключи включены (`PRAGMA foreign_keys=ON` в SQLite; FK в PostgreSQL); каскады описаны выше.
7. Время: `utcnow()` — naive UTC; сериализация — `iso_utc` (`YYYY-MM-DDTHH:MM:SSZ`).

## 6. Миграция 0.1.0 → 0.1.1 (`0002_workspace_isolated_pages`)

- Историческая `0001_initial_schema.py` не изменялась.
- **Атрибуция страницы:** проверяются `pages.source_id` и `nodes.source_id`. Каждая непустая ссылка
  должна указывать на существующий `Source` с существующим workspace и совпадающим `node_id`. Если все
  валидные ссылки указывают ровно один workspace — строка переносится в `pages(workspace_id, node_id)`;
  отсутствие ссылок, битая/чужая ссылка или конфликт workspace — строка сохраняется в `legacy_pages`
  (без копирования во все исследования).
- **Контекст узла:** старые `Node.title/description/source_id/meta` переносятся в `WorkspaceNode`
  только при однозначном владельце (валидный `Source` или единственное членство; для `PAGE` — согласие с
  владельцем страницы). Иначе снимок сохраняется в `legacy_node_snapshots`, а глобальный `Node`
  очищается до нейтральной идентичности.
- **Прочее:** создаются индексы/внешние ключи, `workspace_nodes` получает новые колонки и `updated_at`
  (NOT NULL); существующие исследования, связи, источники, заметки, коллекции, задания не удаляются.
- **Откат `downgrade`:** восстанавливает схему и строки `pages` 0.1.0 (по одной на `node_id`). Если в
  новой схеме у узла было несколько страниц, основная выбирается по свежести, а остальные сохраняются в
  `meta["_atlas_downgrade_0002"]`; повторный `upgrade` восстанавливает их. Это техническая страховка
  отката, а не продуктовая история снимков.
- Проверено тестами на SQLite со старой схемой `0001`: `upgrade → check → downgrade → upgrade`,
  сохранение связей/источников/заметок/коллекций, каскад удаления workspace, composite PK/FK/индексы.
  На PostgreSQL миграция написана переносимо (Alembic operations + отражённые типизированные таблицы,
  без диалектных SQL-запросов), но в среде без PostgreSQL не запускалась.

## 7. Примеры (сокращённо)

```json
// Узел локального исследования (ответ /api/graph?mode=local)
{
  "id": "…", "type": "PAGE", "canonical_key": "https://example.com/",
  "title": "Example Domain", "url": "https://example.com/", "domain": "example.com",
  "description": "Описание из обхода этого исследования",
  "source_id": "…", "confidence": 1.0, "verification_status": "confirmed",
  "is_demo": false, "degree": 1,
  "meta": {"crawled": true, "last_fetched_at": "2026-12-30T12:00:00Z", "http_status": 200},
  "role": "seed", "tags": []
}

// Тот же узел в глобальном атласе (без workspace-контекста)
{
  "id": "…", "type": "PAGE", "canonical_key": "https://example.com/",
  "title": "https://example.com/", "description": null, "source_id": null,
  "meta": {}, "confidence": 0.6, "verification_status": "unverified"
}

// Досье локального исследования (/api/nodes/{id}?workspace_id=…)
{
  "node": { "…": "локальный контекст" },
  "page": {
    "requested_url": "https://example.com/", "final_url": "https://example.com/",
    "title": "Example Domain", "description": "…", "language": "en",
    "text_excerpt": "…", "word_count": 120, "fetched_at": "2026-12-30T12:00:00Z",
    "meta": {"site_name": "Example"}
  },
  "sources": [{ "workspace_id": "…", "kind": "crawl", "url": "https://example.com/" }]
}
```
