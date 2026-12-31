# Модель данных DEEP WEB ATLAS

Версия схемы: **0.3.0** (патч 0.3.1 схему не меняет; миграции Alembic `0001_initial_schema` →
`0002_workspace_isolated_pages` → `0003_reliability_history_review` → `0004_reliability_hardening` →
`0005_security_multiuser_isolation`; исторические `0001`–`0004` не изменяются).
СУБД: PostgreSQL (основной режим) / SQLite (локальный режим и тесты). Схема — SQLAlchemy 2
(`backend/app/models.py`). Все идентификаторы — UUID-строки (36 символов), кроме автоинкрементного
`crawl_events.id`. Даты — naive UTC в БД, в API — ISO-8601 с суффиксом `Z`.

## 1. Общая картина

```text
User 1──* UserSession (token_hash SHA-256, expires_at, revoked_at)
User 1──* WorkspaceMember *──1 Workspace (role: owner/admin/member/viewer)
InstanceState (singleton) — однократное принятие бесхозных workspace первым пользователем

Workspace 1──* WorkspaceNode *──1 Node
    │                              ├──* Page (workspace-scoped, PK: workspace_id + node_id)
    │                              ├──* Source (workspace-scoped)
    │                              └──* Edge (from/to, workspace-scoped)
    ├──* Edge (workspace-scoped)
    ├──* Source (workspace-scoped)
    ├──* CrawlJob 1──* CrawlTask 1──* PageSnapshot 1──* PageSnapshotLink
    │      │            └──* CrawlEvent (через job)        │ (workspace/job-bound, immutable)
    │      ├── CrawlSchedule (0..1 на workspace; next_run_at UTC)   target_node_id SET NULL → Node
    │      └── CrawlReservation (0..1 на workspace; 0..1 на job) — активный обход (0.2.1)
    ├──* Edge 1──* EdgeReviewEvent (аудит проверок, batch_id)
    ├──* Note (опц. node_id)
    ├──* Collection 1──* CollectionItem *──1 Node
    └── WorkerHeartbeat (отдельная таблица процессов-воркеров, без FK)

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
- **`Page` — актуальное извлечённое содержимое страницы, изолированное по workspace.** Составной первичный
  ключ `(workspace_id, node_id)`. Один `Node` может иметь независимые строки `Page` в разных исследованиях;
  повторный обход меняет только строку своего исследования. В 0.2.0 добавлены `availability_status`,
  `freshness_status`, `availability_checked_at`, `last_success_at`, `last_error_code`; история наблюдений
  вынесена в неизменяемые `PageSnapshot` (снимок не перезаписывает `Page` и наоборот).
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

Всего в метаданных SQLAlchemy **25 таблиц**: 23 рабочих/служебных (включая `provider_configs`, 5 новых
таблиц 0.2.0, `crawl_reservations` 0.2.1, 4 таблицы 0.3.0) и 2 legacy-архива.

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
хранится. В 0.2.0 добавлены `availability_status` (`available`/`not_modified`/`not_found`/`gone`/`blocked`/
`temporary_error`/`not_checked`), `freshness_status` (`current`/`stale`/`removed`), `availability_checked_at`,
`last_success_at`, `last_error_code` и индекс `ix_pages_workspace_availability (workspace_id,
availability_status)`. Это отдельные от `verification_status` поля: неудачная проверка не доказывает
удаление страницы или её доказательств; 304 не меняет контент/хеш/etag/`fetched_at`.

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
(`uq_edges_identity`); индексы по `from_node_id`, `to_node_id`, `type`, `workspace_id` (этого достаточно
для workspace-scoped поиска `(id, workspace_id)`: `id` — PK).
Семантика статусов прежняя: `LINKS_TO`/`SAME_DOMAIN` — `confirmed`; ручные — `unverified`, `HYPOTHESIS`
— `hypothesis`; AI-связи — `HYPOTHESIS`/`ai_analysis`/уверенность 0.05–0.45/`requires_verification=true`.
С 0.2.2 API деталей/истории/изменения связи (`GET/PATCH /api/edges/{id}`, `GET /api/edges/{id}/review-history`)
требует `workspace_id` и ищет по `(id, workspace_id)`; `workspace_id = NULL` — legacy-строка без исследования,
которая не отдаётся edge-маршрутами и исключена из глобального/локальных графов. `EdgeReviewEvent` хранит
`workspace_id` (NOT NULL), и выборки истории фильтруются одновременно по `edge_id` и `workspace_id`.

### 3.7 Задания обхода: `crawl_jobs`, `crawl_tasks`, `crawl_events`
- **`crawl_jobs`**: `workspace_id` (FK CASCADE, индекс), `root_url`, `status`, лимиты, счётчики (`pages_fetched`,
  `pages_failed`, `pages_skipped`, а с 0.2.0 также `pages_not_modified`, `pages_changed`, `pages_removed`),
  `error`, `config` (у повторов `trigger=rerun`, `rerun_of`; у расписаний `trigger=schedule|schedule_manual`,
  `schedule_id`), даты; с 0.2.1 — `enqueued_at`/`queue_error` (результат постановки в Redis-очередь; ошибка
  санитизируется), `worker_id`/`lease_until` (владелец и срок lease; индексы `ix_crawl_jobs_status_lease`
  `(status, lease_until)` и `ix_crawl_jobs_worker_id`); с 0.3.0 — `created_by_user_id` (nullable FK →
  `users.id` SET NULL, индекс `ix_crawl_jobs_created_by_user_id`) для повторной проверки прав инициатора
  worker'ом. Не более одного активного/приостановленного задания
  на рабочую область обеспечивается атомарной `crawl_reservations` (API, rerun, run-now, планировщик).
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

### 3.10.1 `users`, `sessions`, `workspace_members`, `instance_state` (0.3.0)

- **`users`**: `id` String(36) PK, `email` String(320) UNIQUE (`uq_users_email`, хранится в lower-case),
  `display_name` String(120), `password_hash` String(255) (Argon2id-строка, не пароль), `is_active` Boolean,
  `created_at`/`updated_at`, `last_login_at`, `password_changed_at`. Пароль никогда не сериализуется в API.
- **`sessions`**: `id` String(36) PK, `user_id` FK → `users.id` CASCADE (индекс `ix_sessions_user_id`),
  `token_hash` String(64) UNIQUE (`uq_sessions_token_hash`) — SHA-256 сырого cookie-токена, не сам токен;
  `created_at`, `last_seen_at`, `expires_at` (индекс `ix_sessions_expires_at`), `revoked_at` (NULL — активна).
  Сырой токен живёт только в HttpOnly-cookie; CSRF-токен выводится из него domain-separated SHA-256 и в БД не
  хранится.
- **`workspace_members`**: составной PK `(workspace_id, user_id)`, FK CASCADE на `workspaces.id`/`users.id`,
  `role` String(24) (`owner`/`admin`/`member`/`viewer`), `created_at`/`updated_at`, индекс
  `ix_workspace_members_user_id`. В workspace всегда должен оставаться минимум один `owner` (проверяется
  сервисом). Явная запись отсутствует только у демо-workspace для не-владельца — неявный `viewer`.
- **`instance_state`**: singleton `id` Integer PK (строка `id=1`), `legacy_claimed_by_user_id` nullable FK →
  `users.id` SET NULL, `legacy_claimed_at`, `updated_at`. Атомарный однократный захват первым
  зарегистрированным пользователем всех workspace без записей `workspace_members` (включая demo) для
  сохранения данных 0.2.x; `workspace_id = NULL` legacy-строки не затрагиваются.

`crawl_schedules.created_by_user_id` (nullable FK → `users.id` SET NULL, индекс
`ix_crawl_schedules_created_by_user_id`) хранит инициатора расписания для revalidation планировщиком.

### 3.11 `page_snapshots` (0.2.0) — неизменяемая история наблюдений
Снимок принадлежит рабочей области, узлу, заданию обхода и задаче: FK `workspace_id`, `node_id`,
`crawl_job_id`, `crawl_task_id` — все `ON DELETE CASCADE`. Уникальность `(crawl_job_id, crawl_task_id)`
(`uq_page_snapshots_job_task`) — одна задача создаёт не более одного снимка; индексы
`ix_page_snapshots_workspace_node_fetched (workspace_id, node_id, fetched_at)`,
`ix_page_snapshots_workspace_job (workspace_id, crawl_job_id)`, `ix_page_snapshots_job (crawl_job_id)`.
Поля: `id`, `source_id` (логическая ссылка), `outcome` (`fetched`/`not_modified`/`error`/`skipped`),
`availability_status`, `freshness_status`, `error_code`, `requested_url`, `final_url`, `canonical_url`,
`fetched_at`, `http_status`, `content_type`, `title`, `description`, `language`, `text_excerpt`, `content_hash`,
`word_count`, `etag`, `last_modified`, `meta` (например, `content_changed`, `not_modified`,
`inherited_links_from`, `task_outcome`, `message`), `created_at`. Записи только создаются; история не
перезаписывается последующими обходами. 304-снимок копирует контент и ссылки предыдущего успешного снимка.
Снимок ошибки/пропуска создаётся только если `Node` для URL уже существует.

### 3.12 `page_snapshot_links` (0.2.0)
Ссылки конкретного снимка: `id`, `snapshot_id` (FK `page_snapshots.id` CASCADE), `normalized_url`,
`target_node_id` (FK `nodes.id` **ON DELETE SET NULL** — снимок и ссылка остаются, если узел удалён),
`anchor`, `is_external`, `meta` (у 304-копий — `inherited_from_snapshot_id` и `not_modified_check=true`).
Уникальность `(snapshot_id, normalized_url)`; индексы `ix_page_snapshot_links_snapshot_id`,
`ix_page_snapshot_links_target_node_id`.

### 3.13 `crawl_schedules` (0.2.0)
Одно расписание на рабочую область (`UNIQUE workspace_id`, `uq_crawl_schedules_workspace`; FK CASCADE).
Поля: `enabled`, `status` (`active`/`disabled`), `root_url`, `interval_minutes` (15–43200), `timezone`
(IANA-имя, валидируется `zoneinfo`), лимиты (`max_depth`, `max_pages`, `max_pages_per_domain`,
`follow_external`, `request_delay_ms`), `next_run_at` (naive UTC, индекс `ix_crawl_schedules_next_run_at`),
`last_run_at`, `last_job_id`, `last_error`, даты. Планировщик захватывает due-строку условным `UPDATE` и
создаёт новый `CrawlJob`; расписание переживает рестарт.

### 3.14 `edge_review_events` (0.2.0) — аудит проверок связей
`id`, `edge_id` (FK `edges.id` CASCADE), `workspace_id` (FK `workspaces.id` CASCADE), `from_status`,
`to_status` (nullable для comment-only/создания), `comment` (≤ 1000), `action_type`
(`status_change`/`batch_status_change`/`batch_comment`/`created_ai_hypothesis`), `batch_id` (nullable, общий для
пакета), `created_at`. Индексы `ix_edge_review_events_workspace_id`, `ix_edge_review_events_edge_created
(edge_id, created_at)`, `ix_edge_review_events_batch_id`. События только добавляются; `meta.verification_history`
в `edges` остаётся совместимым снимком последних записей, но не является источником истины. При миграции
`0003` существующая история `meta.verification_history` переносится в события.

### 3.15 `worker_heartbeats` (0.2.0)
`name` (PK, String(64)), `last_seen_at`, `info` (JSON: pid/режим и т. п.). Воркер обновляет строку не реже
`WORKER_HEARTBEAT_INTERVAL_S`; `/api/health` и `/api/system` считают heartbeat свежим в пределах
`WORKER_HEARTBEAT_TIMEOUT_S`. Таблица не привязана к workspace.

### 3.16 `crawl_reservations` (0.2.1) — атомарная резервация активного обхода
`workspace_id` (PK, String(36), FK `workspaces.id` CASCADE), `job_id` (nullable, String(36), FK `crawl_jobs.id`
CASCADE, UNIQUE), `created_at`. Одна строка на workspace гарантирует не более одного активного резервирования
между API (`/crawl`, rerun, `schedule/run-now`) и планировщиком; `job_id` проставляется в той же транзакции,
что и создание `CrawlJob`. Уникальность `job_id` не даёт одной задаче занимать два workspace. Резервация
удаляется в транзакции терминального перехода задания (`completed`/`failed`/`cancelled`), каскадом при
удалении job/workspace, а также при очистке устаревших строк (`job_id IS NULL` или терминальный job).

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
   для связей — только узлы этой рабочей области; текст демо берётся из `Page.text_excerpt`, а не из
   глобального `Node.meta`. Происхождение цитаты проверяется по фактическому полю: `Page.text_excerpt` и
   сырое `Page.description` подтверждаются `Page.final_url`; `WorkspaceNode.description` допустимо только
   без текущей `Page` и при явной ссылке `WorkspaceNode.source_id` на `Source` того же workspace и `node_id`.
   Наличие `Page`/`Source` или fallback описания через `node_public()` не доказывает происхождение ручного
   описания; недоказуемая цитата отклоняется. Провенанс хранится в `Edge.meta` (`evidence_source_*`,
   `evidence_url_source`).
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
8. Снимки (`page_snapshots`) и их ссылки неизменяемы; ссылки снимка не удаляются при удалении целевого узла
   (`target_node_id → NULL`). Ошибки не удаляют `Page`, `Node`, `Edge` и снимки.
9. Удаление страницы подтверждается только явным 404/410; `pages_removed` инкрементируется только тогда.
10. Пакетная проверка связей атомарна: все `edge_ids` принадлежат workspace, события и статусы пишутся в
    одной транзакции; демо-набор не мутируется (409).
11. `crawl_schedules.workspace_id` уникален; `next_run_at` — naive UTC; на один due-тик создаётся не более
    одного задания на расписание (условный захват строки).
12. `edge_review_events.action_type` фиксирует `created_ai_hypothesis` при создании AI-гипотезы; исходный
    `detection_method`/происхождение не перезаписываются проверками.
13. **Сессии и пароли (0.3.0):** хранятся только Argon2id-хеши паролей и SHA-256-хеши сессионных токенов;
    удаление пользователя каскадно удаляет его сессии и членство, `created_by_user_id` заданий/расписаний
    становится NULL. Просроченные/отозванные сессии не проходят аутентификацию.
14. **Членство и роли (0.3.0):** доступ к workspace/его данным есть только у записи `workspace_members`
    (роль по матрице `authz.py`, demo — неявный read-only viewer). Удаление последнего `owner`/понижение его
    роли запрещено (409); `workspace_id = NULL` legacy-коллекции/связи/источники и сиротские узлы не отдаются
    API. Первый пользователь однократно получает бесхозные workspace через `instance_state`.
15. **Инициаторы фоновых задач (0.3.0):** `CrawlJob.created_by_user_id`/`CrawlSchedule.created_by_user_id`
    указывают пользователя для revalidation перед claim/тиком; непривязанные legacy-задачи допустимы только
    в workspace без участников или с активным writer.

## 6. Миграции 0.1.x → 0.3.0

### 6.1 0.1.0 → 0.1.1 (`0002_workspace_isolated_pages`)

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
  без диалектных SQL-запросов); в CI проверяется на `postgres:17` (локально без Docker — только SQLite).

### 6.2 0.1.1 → 0.2.0 (`0003_reliability_history_review`)

- Создаёт 5 таблиц (`page_snapshots`, `page_snapshot_links`, `crawl_schedules`, `edge_review_events`,
  `worker_heartbeats`) с индексами/уникальностями/FK (CASCADE; `page_snapshot_links.target_node_id` SET NULL).
- Добавляет колонки `pages.availability_status/freshness_status/availability_checked_at/last_success_at/
  last_error_code`, `crawl_jobs.pages_not_modified/pages_changed/pages_removed` (со значениями по умолчанию
  для существующих строк), индекс `ix_pages_workspace_availability`.
- Бэкфилл: существующие `edges.meta.verification_history` (from/to/at/note) переносятся в `edge_review_events`
  с `action_type=status_change`; при пустой/некорректной истории события не создаются.
- `downgrade 0002` удаляет новые таблицы/колонки/индекс; данные снимков при откате теряются (это
  ожидаемо — история 0.2.0), пользовательские рабочие области/страницы/связи остаются.
- Проверено тестом `tests/test_migration_0003.py` на SQLite (схема `0002` с данными → `upgrade head` →
  `alembic check` → каскад/FK/бэкфилл → `downgrade 0002` → повторный `upgrade head`) и в CI на PostgreSQL 17.
  `0001_initial_schema.py` и `0002_workspace_isolated_pages.py` не переписывались.

### 6.3 0.2.0 → 0.2.1 (`0004_reliability_hardening`)

- Добавляет `crawl_jobs.enqueued_at`/`queue_error`/`worker_id`/`lease_until`, индексы
  `ix_crawl_jobs_status_lease (status, lease_until)` и `ix_crawl_jobs_worker_id`, а также таблицу
  `crawl_reservations` (PK `workspace_id`, UNIQUE `job_id`, оба FK CASCADE).
- Существующие исследования, страницы, снимки, история проверок, расписания и задания сохраняются без
  бэкфилла; новые поля остаются NULL (legacy `running`-строки без lease не считаются просроченными и не
  перехватываются автоматически, пока их не освободит/не завершит владелец).
- `downgrade 0003` удаляет только таблицу резерваций и новые поля/индексы 0.2.1; снимки/расписания/история
  0.2.0 не затрагиваются.
- Проверено тестом `tests/test_migration_0004.py` на SQLite (`0003` с данными → `upgrade head` →
  `alembic check` → FK/уникальность/каскад → `downgrade 0003` → повторный `upgrade head`) и в CI на PostgreSQL 17
  (включая downgrade 0004/0003).

### 6.4 0.2.1 → 0.2.2 (без миграции)

- Схема не меняется: `0004_reliability_hardening` остаётся head. R-06 использует существующие
  `edges.workspace_id` (индекс `ix_edges_workspace_id`), PK `edges.id` и `edge_review_events.workspace_id`
  (индекс `ix_edge_review_events_workspace_id` + `(edge_id, created_at)`); существующие review events не
  переписываются и не удаляются.
- Меняется только контракт API (обязательный `workspace_id` у edge detail/history/PATCH), поэтому
  downgrade/upgrade не требуется.

### 6.5 0.2.2 → 0.3.0 (`0005_security_multiuser_isolation`)

- Создаёт `users`, `sessions` (с индексами/уникальностью), `workspace_members`, `instance_state` (с начальной
  singleton-строкой `id=1`) и добавляет nullable `created_by_user_id` с FK SET NULL/индексами в `crawl_jobs` и
  `crawl_schedules` (SQLite — через batch recreate, PostgreSQL — обычный ALTER).
- Все существующие строки 0.2.x сохраняются; старые задания/расписания получают NULL-инициатора, старые
  коллекции/связи/источники с `workspace_id = NULL` остаются NULL и недоступны API. Пользователи/членство не
  создаются миграцией: первый зарегистрированный пользователь однократно принимает workspace без участников
  (включая demo) через `instance_state`, чтобы сохранить локальные данные.
- `downgrade 0004` удаляет только auth-таблицы и колонки инициаторов, сохраняя все остальные таблицы/строки;
  повторный `upgrade head` создаёт схему заново. Проверено `tests/test_migration_0005.py` (SQLite:
  `0004` с данными → `head` → `check` → приложение/первый-пользователь → `downgrade 0004` → `upgrade head`) и
  в CI на PostgreSQL 17.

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
