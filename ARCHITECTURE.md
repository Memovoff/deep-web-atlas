# Архитектура DEEP WEB ATLAS

Версия: `0.3.1` — Post-Merge Hardening (база 0.3.0 Security & Multi-user Isolation; ветка `main`; тег MVP `v0.1.0-mvp`). Стиль — **модульный монолит**: один backend-процесс
(API + сервисы) и один frontend (SPA), с возможностью вынести обработчик обхода в отдельный процесс через
Redis-очередь. Микросервисы не используются: для локального исследовательского инструмента их
эксплуатационная цена выше пользы.

## 1. Общая схема

```text
                    ┌──────────────────────────── Браузер ────────────────────────────┐
                    │  React + Vite SPA (TypeScript)                                  │
                    │  TopBar · LeftPanel (журнал/слои/заметки) · MapPlate (Sigma 4)  │
                    │  RightPanel (досье узла/связи/кластера) · BottomBar · Toasts    │
                    └───────────────┬─────────────────────────────────────────────────┘
                                    │ HTTP JSON /api/*  (в dev — Vite proxy, в prod — тот же origin)
                                    ▼
┌────────────────────────────── FastAPI (app.main:create_app) ─────────────────────────────┐
│ api/system  api/workspaces  api/crawl  api/graph  api/search  api/ai                     │
│ api/history (снимки, сравнение)  api/review (очередь, батч)  api/schedules              │
│ api/auth (register/login/logout/me/password/sessions; cookie-сессии, CSRF) (0.3.0)     │
│                                                                                          │
│ services: crawler ──► network (SafeFetcher) ──► robots ──► parser (selectolax/trafilatura)│
│           graph (ensure_*, провенанс)   search (граф + brave/tavily)   ai (OpenAI-compat) │
│           demo (синтетический набор)    export (JSON/MD)               redis_bridge      │
│           review (EdgeReviewEvent)      scheduler (due-тики)           heartbeat/metrics │
│           leases / reservations / queue_recovery / job_state (0.2.1)                     │
│           auth / passwords (Argon2id) / authz (RBAC) / rate_limit (0.3.0)                │
│           logging_setup (JSON-логи с redaction, включая csrf/session/password)           │
└───────────┬──────────────────────────────┬───────────────────────────────┬──────────────┘
            │ SQLAlchemy async             │ Redis (опционально)           │ HTTPX (сеть)
            ▼                              ▼                               ▼
   SQLite (локально) /            очередь atlas:crawl:queue,          публичные сайты
   PostgreSQL (Compose)           кэш веб-поиска (TTL 300 с)           (только публичные IP)
                                           │
                                  app.worker (Compose) ──► CrawlManager (тот же код)
```

- **Локальный режим (по умолчанию):** SQLite-файл `backend/data/atlas.db`, `CRAWLER_MODE=inline` — обход
  выполняется фоновой asyncio-задачей внутри процесса API; Redis не обязателен (при недоступности —
  предупреждение в лог и работа без кэша). Планировщик расписаний работает фоновой задачей в lifespan API
  (если `SCHEDULER_ENABLED=true`).
- **Режим Compose:** PostgreSQL (`postgres:17-alpine`), Redis (`redis:8-alpine`), контейнер `app`
  (API + статика SPA, миграции Alembic в entrypoint), контейнер `worker` (`python -m app.worker`).
  API ставит `job_id` в Redis-очередь (`atlas:crawl:queue`), воркер через `BLMOVE` переносит его в
  `atlas:crawl:processing`, забирает и запускает тот же `CrawlManager`, пишет heartbeat в БД и подтверждает
  `ack_job` после терминального/пропавшего/приостановленного задания; при рестарте `requeue_inflight`
  возвращает только незавершённые id, не принадлежащие живым воркерам (lease), а сверка БД↔Redis
  восстанавливает потерянные элементы очереди. Redis настроен на `volatile-lru` + AOF, queue-ключи
  `PERSIST`.

## 2. Backend

### 2.1 Точка сборки и жизненный цикл

`app/main.py::create_app(settings=None, *, fetcher=None, ai_transport=None, frontend_dist=None, redis_bridge=None)`

- Создаёт async engine и фабрику сессий (`app/db.py`).
- `lifespan`: настраивает структурированное логирование и сбрасывает in-process метрики; при
  `AUTO_CREATE_TABLES=true` создаёт схему (`init_database`), при `DEMO_AUTO_SEED=true` и пустой БД сеет
  демо-набор; подключает `RedisBridge`; создаёт `CrawlManager`; в Redis-режиме запускает
  `recover_worker_queue_state` (просроченные lease, сверка очереди), иначе `recover_inline_jobs_on_startup`
  (возврат прерванных заданий в очередь и запуск). Фоновый `maintenance_loop` с интервалом
  `QUEUE_RECONCILE_INTERVAL_S` повторяет восстановление/очистку устаревших резерваций. При
  `SCHEDULER_ENABLED=true` запускает фоновый цикл `run_due_schedules` с интервалом `SCHEDULER_POLL_S`
  (ошибки логируются, не роняют API). При завершении — останавливает maintenance и планировщик,
  `manager.shutdown(release_jobs=True)` возвращает задания процесса в очередь, закрытие Redis и engine.
- CORS для локального Vite (`CORS_ORIGINS`, по умолчанию `localhost:5173`, `127.0.0.1:5173`).
- Обработчики ошибок: `RequestValidationError` → 422 с русским `detail` и списком `errors`;
  необработанные исключения → 500 с общим сообщением и логом.
- Раздача SPA: `frontend/dist` (`index.html` + `assets/*`), fallback на `index.html` для клиентских
  маршрутов `/w/:id`; пути вне `dist` отклоняются. `/api/*` не перехватываются.
- Роутеры: `system` (`/api/health`, `/api/metrics`, `/api/system`), `workspaces` (+ notes, collections,
  manual nodes/edges, export, `/api/demo/seed`), `crawl` (+ rerun), `graph` (+ `review-history`), `search`,
  `ai`, `history` (снимки/сравнение), `review` (очередь/батч), `schedules` (расписание/run-now).

### 2.2 Конфигурация (`app/config.py`)

`Settings` (pydantic-settings, читает окружение и `.env` / `../.env`). Ключевые группы: приложение,
БД (`DATABASE_URL`, `AUTO_CREATE_TABLES`, `DEMO_AUTO_SEED`), краулер (UA, таймаут 15 с, лимит ответа 1,5 МБ,
robots ≤ 256 КБ, редиректы ≤ 5, ссылок на страницу ≤ 60, задержка 750 мс, TTL robots 1 ч, глобальная
параллельность 2), лимиты запуска (глубина ≤ 3, страниц ≤ 50, на домен ≤ 20), лимиты графа (узлов 600,
связей 1200), Redis (`CRAWLER_MODE`, `REDIS_URL`, TTL кэша поиска), опциональные поиск и AI. В 0.2.0
добавлены `SNAPSHOT_TEXT_MAX_CHARS` (4000), `SNAPSHOT_RETENTION_MAX_PER_PAGE` (0 — хранить всё; задел
политики), `SCHEDULER_ENABLED`/`SCHEDULER_POLL_S`, `SCHEDULER_MIN/MAX_INTERVAL_MINUTES` (15/43200),
`WORKER_HEARTBEAT_INTERVAL_S`/`WORKER_HEARTBEAT_TIMEOUT_S` (5/30 с). В 0.2.1 добавлены
`WORKER_LEASE_TTL_S` (30 с) и `QUEUE_RECONCILE_INTERVAL_S` (5 с).

Секреты не хранятся в `Settings`: ключ читается из переменной окружения с именем `AI_API_KEY_ENV` /
`SEARCH_API_KEY_ENV`; `ai_configured` = заданы модель и ключ; `search_configured` = провайдер `brave`/`tavily`
и ключ.

### 2.3 База данных (`app/db.py`)

- `create_engine`: для SQLite — `check_same_thread=False`, `timeout=30` (файл) и `StaticPool` для `:memory:`;
  на каждое соединение: `PRAGMA foreign_keys=ON`, `busy_timeout=30000`, `temp_store=MEMORY`;
  `journal_mode=WAL` — **один раз** в `init_database` (persistent-свойство файла).
  Postgres — `pool_pre_ping=True`.
- `init_database`: WAL (SQLite), `Base.metadata.create_all` (local/dev), для PostgreSQL — GIN-индекс
  полнотекстового поиска `ix_nodes_fts` (`to_tsvector('simple', title || description || url)`).
- Миграции — Alembic (`backend/alembic/env.py` читает `Settings.DATABASE_URL` или `ALEMBIC_DATABASE_URL`,
  async-движок, batch-режим для SQLite; для PostgreSQL создаёт `ix_nodes_fts`).

> Почему `temp_store=MEMORY`: при больших страницах SQLite использует временные файлы для statement
> journals/сортировок; в ограниченных Windows-средах с недоступным `%TEMP%` это давало
> `sqlite3.OperationalError: unable to open database file` при сохранении результатов обхода. Прагма
> устраняет зависимость от временного каталога ОС; WAL выставляется один раз, чтобы не конкурировать за
> блокировки при открытии новых соединений. Регрессия покрыта `tests/test_db.py`.

### 2.4 Модель данных и изоляция исследований (0.1.1)

Подробно — [DATA_MODEL.md](DATA_MODEL.md). Кратко: 15 таблиц; узлы глобальные (`nodes.canonical_key`
уникален), но `Node` хранит только идентичность: для `PAGE` его заголовок — нейтральный URL, описание
пустое, `source_id` не используется, `meta` содержит только статические/демо-признаки. Данные,
изменяемые в рамках исследования, живут в `WorkspaceNode` (контекст узла: `title`, `description`,
`source_id`, `confidence`, `verification_status`, `meta`, `updated_at`) и `Page`.

`Page` изменена вариантом B: добавлен `workspace_id`, первичный ключ — составной
`(workspace_id, node_id)`, оба поля — FK с `ON DELETE CASCADE`; добавлены индексы по `node_id`,
`(workspace_id, content_hash)` и `(workspace_id, fetched_at)`. Вариант B выбран вместо отдельной
`WorkspacePage`, потому что сохраняет имя и контракт модели/API, делает невозможным существование
«глобальной» строки страницы без владельца и упрощает запросы `(workspace_id, node_id)`; неатрибутированные
старые строки вынесены в `legacy_pages` (плюс `legacy_node_snapshots` для неоднозначных полей `Node`).
Подробности атрибуции и отката — в [DATA_MODEL.md](DATA_MODEL.md) и [CHANGELOG.md](CHANGELOG.md).

Правила разрешения: локальные API (граф, досье, поиск, экспорт, AI, заметки/коллекции) читают только
`WorkspaceNode`/`Page`/`Source`/`Edge` с `workspace_id` выбранного исследования; отсутствие локальных
данных даёт нейтральный fallback, а не данные другой работы. Глобальные API не накладывают локальный
контекст: глобальный граф и поиск используют только глобальную идентичность, глобальное досье не отдаёт
локальную страницу/источники. Удаление workspace каскадно удаляет его строки `pages`, `workspace_nodes`,
`sources`, `edges`, `notes`, `collections`, задания, но не общие `nodes`.

### 2.4.1 Надёжность, история и проверка (0.2.0)

**Снимки и условный GET.** Новая миграция `0003_reliability_history_review` (исторические `0001`/`0002`
не изменяются) добавляет `page_snapshots` (уникальность `(crawl_job_id, crawl_task_id)`, FK CASCADE на
workspace/node/job/task), `page_snapshot_links` (цель — FK `SET NULL`), `crawl_schedules`, `edge_review_events`,
`worker_heartbeats`, а также поля `pages.availability_status/freshness_status/availability_checked_at/
last_success_at/last_error_code` и счётчики `crawl_jobs.pages_not_modified/pages_changed/pages_removed`.
Снимок — неизменяемое наблюдение; `Page` остаётся актуальным состоянием. Перед запросом краулер берёт
`etag`/`last_modified` из `Page` только своей рабочей области и передаёт `If-None-Match`/`If-Modified-Since`
(без CR/LF, только до первого редиректа). Ответ 304 не парсится: `Page` не меняет контент/хеш/etag/fetched_at;
снимок копирует текст и ссылки предыдущего успешного снимка, ссылки получают `not_modified_check=true`,
событие — `page_not_modified`, job увеличивает `pages_fetched` и `pages_not_modified`. Успешный ответ
обновляет `available/current` (или `not_modified/current` для 304), считает `pages_changed` при изменении
хеша/метаданных и сохраняет снимок с ссылками. Ошибка/пропуск никогда не затирает сохранённый контент:
404/410 → `not_found`/`gone` + `removed` (+ `pages_removed`); 401/403/451/robots → `blocked/stale`;
429/5xx/timeout/сеть/парсинг → `temporary_error/stale`; отмена → `not_checked/stale`. Снимок ошибки
создаётся только если для запрошенного/итогового URL уже есть `Node` (иначе история не плодит узлы).

**Сравнение обходов** (`GET /api/workspaces/{id}/compare`) берёт последние снимки base/head. Изменения
считаются по `content_hash`, title/description/canonical/http_status/language/etag/last_modified и
стабильным метаданным. Удаление подтверждается только явным error-снимком head с HTTP 404/410
(`removed`, `confirmed=true`); неуспешная проверка или отсутствие наблюдения попадают в `not_checked`
(`unavailable`/`not_observed`) и не считаются удалением. Ссылки сравниваются только для источников,
успешно проверенных в обоих обходах; остальные — в `sources_not_compared`. Частичные обходы отмечаются в
`coverage` и `partial` у job. Сравнение не меняет данные и запрещено для активных job (409) и чужих
workspace/job (404).

**Проверка связей.** Очередь (`GET .../review-queue`) по умолчанию содержит `unverified,hypothesis`;
поддерживает `status=all|comma-list`, тип, метод, диапазон уверенности, даты, `has_evidence`, `stale_only`.
Наблюдение считается устаревшим, если последний снимок источника (по URL доказательства) получен позже
`edge.discovered_at` и имеет `meta.content_changed=true` либо `availability_status in {not_found,gone}`;
такие элементы идут первыми. `EdgeReviewEvent` — аудит каждого изменения/комментария (single PATCH и
batch), `meta.verification_history` поддерживается для совместимости. Пакетный эндпоинт
(`POST .../edges/review-batch`) валидирует все id до мутаций (все должны принадлежать workspace, иначе 404
без частичных изменений), применяет статус/комментарий и пишет события в одной транзакции; `action`
(`confirm|reject|comment`) и `status` не могут противоречить; comment-only сохраняет статус; демо → 409.
AI при создании гипотезы пишет событие `created_ai_hypothesis`; происхождение не перезаписывается.

**Расписания.** `CrawlSchedule` — одна строка на workspace (`root_url`, интервал, timezone, лимиты,
`next_run_at` naive UTC, `last_run_at/job_id/error`). `PUT .../schedule` валидирует цель через менеджер
(SSRF/URL), лимиты и timezone; `run_due_schedules` проверяет цель, пропускает workspace с активным job,
захватывает due-строку условным `UPDATE ... WHERE enabled AND next_run_at <= now` первым оператором
транзакции (гонка двух тиков в SQLite/PostgreSQL даёт ровно один job), затем в той же транзакции вызывает
`reserve_crawl_slot` + `create_crawl_job` и dispatches; `POST .../schedule/run-now` создаёт новый job вручную
через `create_reserved_crawl_job`. Расписание переживает рестарт (БД).

**Наблюдаемость и очередь.** `logging_setup` — JSON-строки, редактирование ключей, похожих на секреты, и
удаление `text/html/content/body/headers`. `MetricsRegistry` — in-process счётчики/средняя длительность
обхода (`/api/metrics`, `/api/system`). `/api/health` и `/api/system` отдают компоненты
`backend/database/redis/worker/scheduler` со статусами `healthy|degraded|unavailable|disabled`; 503 только
при недоступности БД. Воркер пишет `WorkerHeartbeat` в БД; в Redis-режиме worker `healthy` только при
свежем heartbeat, иначе `degraded/unavailable`. Redis-очередь: `BLMOVE queue→processing`, `ack_job`,
`requeue_inflight` (Lua + fallback без Lua), переподключение; ошибки Redis не ломают inline-режим, а в
`CRAWLER_MODE=redis` дают `degraded` в health.

### 2.4.2 Reliability Hardening (0.2.1)

**Очередь Redis.** `CrawlJob` в PostgreSQL/SQLite — источник истины, Redis — транспорт. `enqueue_job`
выполняет Lua-проверку queue+processing (дубликаты не создаются), `requeue_inflight(preserve=...)` не
трогает задания живых lease, queue/processing-ключи получают `PERSIST`, cache-запись всегда `SETEX` и
запрещена для ключей `atlas:crawl:*`; Compose использует `volatile-lru` и AOF. `enqueued_at`/`queue_error`
фиксируют результат постановки (ошибка санитизируется; при сбое Redis API переходит на inline-fallback).
`services/queue_recovery.py`: `recover_worker_queue_state` истекает только просроченные lease, убирает
terminal/paused из processing, возвращает in-flight в queue и вызывает `reconcile_queued_jobs`, который
идемпотентно ставит в Redis все `queued`-задания БД, отсутствующие в очереди. Воркер выполняет ту же
сверку при старте, реконнекте, периодически и при остановке.

**Lease-владение.** `crawl_jobs.worker_id`/`lease_until`; `services/leases.py` — атомарные условные
`UPDATE` (`claim_job_lease`, `guard_owned_lease`, `renew_worker_leases`) и восстановление только записей с
`lease_until < now` (NULL-lease legacy-строки не трогаются). `CrawlManager` продлевает lease фоновой
задачей; claim/guard — первый write в транзакции (row lock PostgreSQL / write lock SQLite), поэтому два
воркера/сессии не могут одновременно владеть заданием; `_apply_outcome`/`_mark_failed`/`_complete_job`
проверяют владение и lease. Задача захватывается условным `queued→running`; повторная обработка после
истечения lease идемпотентна по уникальности снимка `(job_id, task_id)`. Пауза сохраняет lease для
in-flight результата; resume очищает владение; cancel/терминальные статусы блокируют stale-записи;
graceful shutdown возвращает running→queued и сбрасывает running-задачи в queued. `services/job_state.py`
задаёт явную машину состояний и используется API/краулером.

**Атомарная резервация.** `crawl_reservations` (PK `workspace_id`, nullable unique `job_id`, FK CASCADE) —
единственный источник правды о занятости workspace. `services/reservations.py` содержит два уровня:
`create_reserved_crawl_job` в одной транзакции вставляет резервацию, проверяет legacy-активные задания и
создаёт `CrawlJob`+корневую задачу (+rerun URL/события/schedule-метаданные через `mutate`); его вызывают
`POST /crawl`, `rerun` и `schedule/run-now`. Планировщик `run_due_schedules` использует примитив
`reserve_crawl_slot` + `create_crawl_job` в уже захваченной транзакции due-строки расписания (а не
`create_reserved_crawl_job`), что даёт ту же атомарность с условным claim расписания. Уникальный
конфликт → `CrawlConflictError` → HTTP 409; SQLite lock/busy и уникальные гонки ретраятся; резервация
удаляется в той же транзакции при терминальном переходе или каскадом; устаревшие (job NULL/терминальный)
чистятся при старте/обслуживании и лениво при конфликте.

**Секреты и снимки.** `logging_setup` ставит `LogRecordFactory` и санитизирует обычные сообщения,
traceback'и, `caplog`, сторонние логгеры и структурированные поля (URL userinfo/DSN, IPv4/IPv6,
query-параметры, заголовки, Bearer/Basic, `key=value`, вложенные структуры, значения из настроек/окружения).
`GET /api/snapshots/{id}` требует `workspace_id` и ищет `(id, workspace_id)`; чужой/несуществующий id даёт
одинаковый 404; история узла проверяет членство `WorkspaceNode` в workspace.

### 2.4.3 Workspace scope связей (0.2.2)

**Контракт edge API.** `GET /api/edges/{edge_id}`, `GET /api/edges/{edge_id}/review-history` и
`PATCH /api/edges/{edge_id}` требуют query-параметр `workspace_id`: отсутствие/пустое значение отклоняется
`422` до любого запроса к БД (одинаково для существующего и неизвестного id). Связь ищется строго по паре
`(edge_id, workspace_id)`; чужой workspace, несуществующий UUID и legacy-связь с `workspace_id = NULL`
возвращают одинаковый `404` (`Связь не найдена`) без раскрытия существования. `GET` детали берёт локальный
контекст концов через `get_node_context(workspace_id, ...)`, evidence только этой рабочей области и
`EdgeReviewEvent` с `edge_id == edge.id AND workspace_id == workspace_id`; `review-history` фильтрует события
по тем же двум ключам (повреждённое событие с чужим workspace не отдаётся). `PATCH` проверяет demo-статус
workspace (`409`) и пишет событие с workspace связи; чужая связь не изменяется. Очередь проверки также
фильтрует `last_review_event` по workspace.

**Legacy/global.** Глобальный граф (`/api/graph?mode=global`) по-прежнему объединяет evidence не-демо связей
с заполненным `workspace_id`, отдаёт `workspace_id` в `evidence[]` и нейтральные глобальные заголовки узлов;
локальные заголовки/описания в него не попадают. Связи с `workspace_id = NULL` исключены из глобального
графа и из локальных edge-маршрутов (нет фиктивной принадлежности к workspace). «Глобального edge detail»
без workspace-контекста нет: в глобальном режиме frontend выбирает `workspace_id` из `GraphEdge` выбранной
связи, в локальном — из маршрута `/w/:workspaceId`; ключ досье включает этот контекст, при смене
исследования выбор/досье/история сбрасываются.

### 2.4.4 Security & Multi-user Isolation (0.3.0)

**Модель.** `User` → `WorkspaceMember(role)` → данные `Workspace` (`WorkspaceNode`, `Page`, `Source`, `Edge`,
`Note`, `Collection`, `CrawlJob`, `CrawlSchedule`, `PageSnapshot`, `EdgeReviewEvent`). Роли: `owner` (полный
контроль, удаление workspace, управление владельцами/админами), `admin` (запись, метаданные, управление
member/viewer), `member` (запись исследовательских данных), `viewer` (чтение/экспорт). Последний owner не может
быть понижен/удалён; demo имеет неявного viewer для всех аутентифицированных, сброс/удаление — только owner.

**API аутентификации (`app/api/auth.py`).** `POST /api/auth/register|login|logout|logout-all|change-password`,
`GET /api/auth/me|sessions`, `DELETE /api/auth/sessions/{id}`. Пароли — Argon2id через
`services/passwords.py` (плюс dummy-проверка для неизвестного email), сессии — случайный opaque-токен в
HttpOnly/SameSite=Lax cookie (`atlas_session`), в БД только SHA-256-хеш, срок/отзыв; смена пароля отзывает все
сессии и выдаёт новую. CSRF-токен = domain-separated SHA-256 raw session token, требуется в `X-CSRF-Token` для
всех небезопасных методов через `AuthDep`; CORS — allowlist + credentials без wildcard. `RateLimiter`
(in-memory) ограничивает register/login/change-password; ошибки 401/409/429 безопасны; все `/api/*` ответы
получают no-store. `services/auth.py` также реализует атомарное одноразовое принятие бесхозных workspace 0.2.x
первым зарегистрированным пользователем через `instance_state`.

**Авторизация (`services/authz.py`).** Единая матрица прав и резолверы `resolve_workspace_access`,
`require_workspace_read/write/admin/owner`, `require_resource_workspace`, `accessible_workspaces/ids`,
`authorize_job_execution`, `authorize_schedule_execution`. Все API-маршруты (кроме health/auth) объявляют
`CurrentUserDep`; workspace-scoped и id-only маршруты проверяют членство и право до доступа к данным: не-член →
uniform 404, нехватка прав → 403, demo-мутация → 409. Глобальные граф/поиск/досье строятся только по
доступным пользователю не-демо workspace; `attach` разрешён только для уже видимого узла; коллекции
фильтруют узлы по членству; legacy `workspace_id = NULL` не отдаются. `worker.py`/`CrawlManager`
(`_prepare_worker`, `_claim_next`, `_apply_outcome`) и `scheduler.py` повторно проверяют инициатора
(`created_by_user_id`) и активного writer; при отзыве job → `failed` + `job_authorization_revoked` + очистка
резервации, расписание → `disabled`. Redis несёт только job_id и не является источником прав.

**Сериализация прав и записи (0.3.0).** Общий `lock_workspace_for_authorization` берёт строку workspace
(PostgreSQL `SELECT ... FOR UPDATE`, SQLite write lock через `UPDATE workspaces`) и удерживается до commit;
порядок блокировок — workspace → дочерние строки. `fresh_transaction=True` закрывает предварительную
read-транзакцию (важно для SQLite WAL), после чего ресурс перезагружается с `populate_existing=True`, а
резолверы `authz` обновляют Workspace/User из БД. Все синхронные workspace-scoped write-маршруты
(workspace update/delete, demo seed/reset, notes create/update/delete, collections create/delete/items,
manual nodes/attach/edges, crawl start/rerun/pause/resume/cancel, schedules put/delete/run-now, review batch,
edge PATCH, members add/update/remove, AI save/apply) проходят этот протокол; id-only маршруты сначала
читают только `workspace_id`, затем берут lock, перезагружают ресурс и повторно авторизуют. Ошибка после
взятия lock закрывает сессию с rollback. Исключения — `login/logout/logout-all/change-password/sessions`
(уровень аккаунта/сессий) и `POST /workspaces` (новая работа без существующего членства); `register`
выполняет одноразовое принятие бесхозных workspace после `instance_state` claim под workspace lock каждого
workspace, read-only запросы не пишут, а `GET /auth/me` обновляет только `last_seen_at`. `run_schedule_now`
откатывает создание job, если расписание удалено под блокировкой.
Подробности и остаточные риски — в [SECURITY.md](SECURITY.md).

**Миграция `0005_security_multiuser_isolation`.** Создаёт `users`, `sessions`, `workspace_members`,
`instance_state`, добавляет nullable `created_by_user_id` (FK SET NULL) в `crawl_jobs`/`crawl_schedules`;
данные 0.2.x сохраняются, downgrade 0004 удаляет только auth-таблицы/колонки. Подробности —
[DATA_MODEL.md](DATA_MODEL.md), [SECURITY.md](SECURITY.md).

### 2.5 Сервис графа (`app/services/graph.py`)

- `ensure_node` / `ensure_edge` / `ensure_workspace_node` / `ensure_source` — идемпотентные upsert-примитивы
  с `SAVEPOINT` и обработкой `IntegrityError` (гонки при параллельных задачах). `ensure_node` для нового
  `PAGE` всегда создаёт нейтральный глобальный узел и никогда не перезаписывает существующий.
- `ensure_workspace_node` поддерживает контекст (`title`, `description`, `source_id`, `confidence`,
  `verification_status`, `meta`, `updated_at`) и `replace_context` для сохранения результата обхода только
  в строке своего workspace.
- `get_node_context` / `load_node_contexts` — загрузка `WorkspaceNode` + `Page` строго по `workspace_id`;
  `node_public(node, ws_node=…, page=…, local=True)` собирает локальное представление, а `node_public(node)`
  — нейтральное глобальное; `page_public` — единый формат страницы для API/экспорта.
- `edge_style(type)` → `link | structural | semantic | hypothesis`; `REAL_LINK_TYPES = {LINKS_TO}`.
- `node_public`, `edge_public` — единые представления для API (включая `is_real_link`, `is_demo`, `style`).
- `link_page_to_domain` создаёт узел `DOMAIN` и структурный контекст/связь `PAGE → DOMAIN` типа
  `SAME_DOMAIN`.
- `workspace_stats` — агрегаты для списка исследований.

### 2.6 Краулер (`app/services/crawler.py`)

`CrawlManager` — менеджер заданий (один на процесс): `start(job_id)`, `pause`, `cancel`, `trigger` (для
воркера), `shutdown`.

**Постановка (`POST /api/workspaces/{id}/crawl`):** проверка прав/демо, лимитов глубины/страниц/домена/задержки
(250–10 000 мс), отсутствия активного задания в этой рабочей области, `manager.validate_target(url)`
(нормализация + DNS-проверка публичности). Создаются `CrawlJob` и корневая `CrawlTask` (depth 0);
`workspace.seed_url` обновляется. `manager.dispatch(job_id)`:
- в Redis-режиме при доступном Redis — постановка `job_id` в `atlas:crawl:queue` (обработает `app.worker`);
  при недоступности Redis или в inline-режиме — `asyncio.create_task(self._run_job(...))` с логированием
  fallback.

**Цикл `_run_job`:**
1. `_prepare_worker`: вернуть `running`-задачи в `queued` (после рестарта), перевести job в `running`, событие
   `job_started`.
2. `_claim_next`: проверка статуса (pause/cancel), лимита `max_pages`, выбор следующей `queued`-задачи по
   `(depth, discovered_at, id)`, перевод в `running`; вместе с задачей читает `Page.etag/last_modified` только
   этого workspace для условного GET. Если задач нет — `_complete_job`.
3. `_fetch_page`: robots → задержка (`request_delay_ms` или `Crawl-delay`, если > 15 с — пропуск) → троттлинг
   по хосту → `SafeFetcher.fetch` с `If-None-Match`/`If-Modified-Since`, если валидаторы есть → 304 без
   парсинга либо проверка HTTP 2xx → `parse_html`. Ошибки классифицируются в `skipped` / `error` с кодом и
   сообщением; 304 → `FetchOutcome("not_modified")`.
4. `_apply_outcome`: одна транзакция на страницу — 304 обновляет только `availability_status=not_modified`,
   `freshness_status=current`, `availability_checked_at`, `last_success_at`, создаёт снимок-копию контента и
   ссылок прошлого успешного снимка (`not_modified`), пишет `page_not_modified` и `pages_not_modified++`.
   Для 2xx: дедупликация (нормализованный URL как `canonical_key`; для страниц ≥ 30 слов — сравнение
   `content_hash` **только со страницами этой же рабочей области**; дубликат не плодит связи и не расширяет
   очередь), ensure нейтрального глобального узла `PAGE`, upsert `Page(workspace_id, node_id)` и `Source`
   (`kind=crawl`) в workspace задания, обновление контекста `WorkspaceNode` только этой работы, членство
   `seed`/`discovered`, `SAME_DOMAIN`, `_store_links` (`LINKS_TO`/`SAME_DOMAIN`, постановка новых задач с
   учётом лимитов и уникальности `(job_id, url_hash)`), снимок `fetched` со ссылками (`PageSnapshotLink`),
   инкремент `pages_fetched`/`pages_changed`/счётчиков метрик, события `page_fetched`/`page_changed`,
   `_maybe_complete`. Ошибки/пропуски обновляют только availability/freshness/error у существующей `Page`
   (контент не затирается), создают error/skipped-снимок только при существующем `Node`; 404/410 —
   `not_found/gone`, `removed`, `pages_removed++`. Глобальные `Node.*` не изменяются повторным обходом.
5. `_complete_job`: статус `completed`, оставшиеся `queued`-задачи → `skipped` (`budget_exhausted` или
   `queue_empty`), событие `job_completed`. `running`-задачи не трогаются (страница уже обработана).
6. При исключении в `_apply_outcome` задача помечается `error` с кодом `persist_error`, инкрементируется
   `pages_failed`, пишется событие `persist_error`; задание продолжает работу.

**Пауза/продолжение/отмена:** `pause` (API меняет статус и событие, inline-контрол снимает `resume_event`);
`resume` (только из `paused`; в Redis-режиме повторно ставит job_id в очередь, если воркер не держит контроль);
`cancel` (статус `cancelled`, `queued`/`running`-задачи → `skipped` с `cancelled_by_user`, контрол отменяется).
При старте API/воркера `recover_interrupted_jobs` помечает зависшие `running`-задачи и (в inline-режиме)
задания как `paused`, чтобы пользователь мог явно продолжить.

**Восстановление после сбоя:** состояние задания и задач хранится в БД; в Redis-режиме воркер переносит
`job_id` из `atlas:crawl:queue` в `atlas:crawl:processing` (`BLMOVE`), ack'ает после терминального/пропавшего/
приостановленного задания; при старте/переподключении `requeue_inflight` возвращает незавершённые id в
очередь (Lua-скрипт, fallback без Lua), поэтому job_id идемпотентен (`trigger` перезапускает незавершённое
задание). Воркер пишет `WorkerHeartbeat` в БД с интервалом `WORKER_HEARTBEAT_INTERVAL_S`.

### 2.7 Сетевой слой (`app/services/network.py`)

`SafeFetcher` — единственный путь краулера во внешнюю сеть. См. [SECURITY.md](SECURITY.md):
- `resolve_public(host, port)` — резолвинг через `loop.getaddrinfo` с таймаутом 5 с; отклонение localhost и
  служебных суффиксов; для IP-литералов — проверка без DNS; fail-closed при любом непубличном адресе среди
  ответов (включая IPv4-mapped IPv6 и metadata-диапазоны).
- `fetch`: нормализация URL, ручной обход редиректов (до 5) с повторной проверкой каждого URL; подключение к
  IP-литералу с заголовком `Host` и TLS SNI исходного хоста; `trust_env=False`, отключён keep-alive;
  условные заголовки `If-None-Match`/`If-Modified-Since` очищаются от CR/LF и отправляются только на первый
  запрос (не переносятся на редирект); ответ 304 возвращается без тела и без парсинга;
  лимит размера тела; допустимые `Content-Type` только HTML/XHTML (для robots — text/plain и др.);
  ошибки классифицируются в `FetchError` с кодом.
- `RobotsCache` (`services/robots.py`): загрузка `/robots.txt` через `SafeFetcher` с TTL 1 ч, парсер правил
  (User-agent, Allow/Disallow, Crawl-delay, wildcards `*`/`$`), выбор группы по токену продукта
  `DeepWebAtlasBot`, fallback на `*`; правила без группы `*` не разрешают обход (RFC 9309); 401/403/429/5xx и
  сетевые ошибки → запрет (fail-closed), 404/410 → разрешено. Временные сбои (`timeout`, `network_error`,
  HTTP 429/5xx) кэшируются кратко — 15 с (`TRANSIENT_ROBOTS_TTL_S`), чтобы повторный обход после сбоя или
  rate-limit не блокировался на весь час; `Retry-After` (delta-seconds/HTTP-date) учитывается в пределах
  1–15 с. HTTP 429 сохраняется с reason `robots_http_429`; в событии обхода `robots_unreachable` и понятным
  сообщением (HTTP 429/5xx/timeout), без ложного `removed`/`pages_removed`. После истечения TTL `robots.txt`
  запрашивается повторно.

### 2.8 Парсер (`app/services/parser.py`)

`parse_html(html, url, max_links=60)` → `ParsedPage(title, description, language, canonical_url, excerpt,
word_count, links, meta)`. Извлечение: selectolax (Lexbor) для `<title>`, meta description, canonical,
`lang`, `hreflang`, `author`, `site_name`, якорей; Trafilatura — основной текст/описание; fallback — текст из
`<body>` без скриптов/стилей. Ссылки: только `http/https`, нормализуются, относительные разрешаются,
отбрасываются `javascript:`/`mailto:`/фрагменты, дедупликация по URL, ограничение `max_links`, флаг
`is_external` по сайту. HTML не исполняется и не передаётся в LLM как инструкции.

### 2.9 Поиск (`app/api/search.py`, `services/search.py`)

- `GET /api/search?q=&mode=global|local&workspace_id=&types=&limit=` — поиск по **сохранённому** графу:
  Unicode-токенизация (casefold), скоринг по вхождению в title/description/url, фильтр по типу. В local —
  только `WorkspaceNode`/`Page` выбранной рабочей области (включая `text_excerpt` её страницы); в global —
  без демо и только по глобальной идентичности (`Node.title`, URL/domain/canonical_key), без локальных
  описаний/заголовков/текстов. Возвращает `results`, `count`, `notice`.
- `GET /api/search/web?q=&limit=` — прокси к провайдеру (`brave` или `tavily`) как **подсказки** для стартовых
  URL. Результаты не добавляются в граф. При наличии Redis кэшируются по ключу
  `atlas:cache:websearch:<provider>:<limit>:<query.casefold()>` c TTL `SEARCH_CACHE_TTL_S` (300 с).
  Без ключа — `configured=false` и пояснение (HTTP 200).

### 2.10 AI (`app/services/ai.py`, `api/ai.py`)

`AIService(settings, transport=None)` — провайдер-агностичный клиент OpenAI-совместимого
`POST {AI_BASE_URL}/chat/completions` (JSON-ответ, temperature 0.2, ограничение токенов; транспорт можно
подменить в тестах). Без настроенного ключа/модели — `AINotConfigured` → HTTP 503 с пояснением; UI при этом
показывает выключенный блок.

- `_load_node_context` проверяет членство в `workspace_id` и загружает `WorkspaceNode` + `Page` только этой
  рабочей области; глобальные поля `Node` и `Node.meta` не подмешиваются.
- `POST /api/ai/analyze` (`workspace_id`, `node_id`, `save_note`): загружает локальный контекст узла и текст
  страницы этой работы (до 6000 символов), просит строгий JSON `{summary, key_points, topics, hypotheses}`;
  валидирует Pydantic-схемой, вырезает URL, которых нет в исходном тексте (`_remove_unknown_urls`), обрезает
  списки; при `save_note=true` сохраняет черновик как `Note` (запрещено для демо-набора — 409). Возвращает
  `disclaimer`.
- `POST /api/ai/relations` (`apply`): передаёт модели выбранный узел (описание и текст страницы до 6000
  символов) и до 20 кандидатов **той же рабочей области** с их локальными заголовками/описаниями (до 400
  символов) и фрагментами текста страниц (до 2000 символов); модель возвращает `suggestions` с
  `candidate_index`, `relation_type` (без `LINKS_TO`/`SAME_DOMAIN`), `rationale`, `evidence_quote`,
  `confidence`. Сервер принимает только кандидатов из списка и проверяет цитату (нормализованные пробелы,
  ≥ 8 символов) по фактическому полю-источнику: `Page.text_excerpt` или сырое `Page.description`
  (URL = `Page.final_url`) либо `WorkspaceNode.description` только при отсутствии текущей `Page` и явной
  ссылке `WorkspaceNode.source_id` на workspace-scoped `Source` того же `node_id` с непустым URL. Наличие
  `Page`/`Source` само по себе или fallback описания через `node_public()` происхождение не доказывает; ручное
  описание при существующей `Page` (включая `Page.description = None`) и неизвестная цитата отклоняются.
  `evidence_url` всегда равен URL фактического источника (`Page.final_url`/`Source.url`) и не подменяется
  URL выбранного узла. Возвращаются `evidence_url_source`, `evidence_source_node_id`,
  `evidence_source_role`, `evidence_source_kind`, `evidence_source_field`; дубли и всё сверх 5 предложений
  отбрасываются, `rejected_count` возвращается. При `apply=true` (запрещено в демо — 409) создаёт/переиспользует
  связи `HYPOTHESIS` в текущем `workspace_id` с `detection_method="ai_analysis"`, `confidence` 0.05–0.45,
  `meta={ai, model, suggested_type, rationale, requires_verification: true, evidence_source_node_id,
  evidence_source_role, evidence_source_kind, evidence_source_field, evidence_url_source}`.

### 2.11 Демо-набор (`app/services/demo.py`)

Детерминированный синтетический граф: `DEMO_WORKSPACE_ID = "demo-atlas-workspace"`, 5 доменов `.example`
(`demo-searx.example`, `demo-eco.example`, `demo-archive.example`, `demo-community.example`, `demo-lab.example`),
21 узел всех 8 типов и 35 связей всех 8 типов, 6 источников, 1 заметка, коллекция; `is_demo=True` у рабочей
области и узлов/связей, `meta.demo=True`. Создаётся при первом запуске на пустой БД (`DEMO_AUTO_SEED=true`)
или по `POST /api/demo/seed`.
Все мутации (кроме удаления рабочей области) → 409. Глобальный граф и глобальный поиск демо исключают.

### 2.12 Экспорт (`app/services/export.py`)

`build_export(session, workspace_id)` — JSON с `workspace`, `nodes` (локальный контекст каждого узла;
для страниц этой работы добавляется вложенный `page`), `edges` (с `is_demo`, провенансом), `sources`,
`notes`, `collections`, `crawl_jobs`; названия в заметках/коллекциях/рёбрах берутся из контекста выбранной
работы. `export_to_markdown` — читаемый отчёт с разделами и таблицами, включая фрагмент страницы.
`GET /api/workspaces/{id}/export?format=json|markdown`.

### 2.13 API (сводка)

| Метод | Путь | Назначение |
| --- | --- | --- |
| GET | `/api/health`, `/api/metrics`, `/api/system` | Здоровье (компоненты, 503 только при недоступной БД), in-process метрики, конфигурация/лимиты/воркер/планировщик (без секретов) |
| GET/POST | `/api/workspaces` | Список (со статистикой) / создание (создаётся коллекция «Избранное») |
| GET/PATCH/DELETE | `/api/workspaces/{id}` | Детали / переименование (не демо) / удаление |
| POST | `/api/demo/seed?reset=` | (Пере)создание демо-набора |
| GET/POST | `/api/workspaces/{id}/notes`, PATCH/DELETE `/api/notes/{id}` | Заметки исследования/узла |
| GET/POST | `/api/workspaces/{id}/collections`, DELETE `/api/collections/{id}`, POST `/api/collections/{id}/items`, DELETE `.../items/{node_id}` | Коллекции |
| POST | `/api/workspaces/{id}/nodes`, `/nodes/{node_id}/attach`, `/edges` | Ручные узлы, привязка из глобального атласа, смысловые связи |
| GET | `/api/workspaces/{id}/export?format=` | Экспорт JSON/Markdown |
| POST/GET | `/api/workspaces/{id}/crawl`, `/api/workspaces/{id}/jobs` | Запуск и список обходов |
| GET | `/api/crawl/jobs/{id}` | Статус, статистика задач, последние 200 событий |
| POST | `/api/crawl/jobs/{id}/pause|resume|cancel` | Управление обходом |
| POST | `/api/crawl/jobs/{id}/rerun` | Новый обход по прошлому: переопределение лимитов, `url`, `urls` (≤ 50) |
| GET/PUT/DELETE | `/api/workspaces/{id}/schedule`, POST `.../schedule/run-now` | Расписание обхода и ручной запуск |
| GET | `/api/nodes/{id}/history?workspace_id=`, `/api/snapshots/{id}?workspace_id=` | История снимков узла и детали снимка (текст, ссылки); workspace-контекст обязателен |
| GET | `/api/workspaces/{id}/compare?base_job_id=&head_job_id=` | Сравнение двух завершённых обходов |
| GET | `/api/workspaces/{id}/review-queue` | Очередь проверки с фильтрами (`status`, `type`, `method`, confidence, даты, `has_evidence`, `stale_only`) |
| POST | `/api/workspaces/{id}/edges/review-batch` | Атомарная пакетная проверка/комментарий с аудитом |
| GET | `/api/edges/{id}/review-history?workspace_id=` | Аудит проверок связи (`EdgeReviewEvent`), только свой workspace (0.2.2) |
| GET | `/api/graph` | Граф: `mode`, `workspace_id`, `node_types`, `edge_types`, `q`, `group`, `include_rejected`, `limit` |
| GET/PATCH | `/api/nodes/{id}`, `/api/edges/{id}?workspace_id=` | Досье узла/связи (включая `review_events`), смена статуса проверки с записью `EdgeReviewEvent` (и совместимым `meta.verification_history`); edge-маршруты workspace-scoped (0.2.2) |
| GET | `/api/search`, `/api/search/web` | Поиск по графу и опциональные веб-подсказки |
| GET/POST | `/api/ai/status`, `/api/ai/analyze`, `/api/ai/relations` | AI (опционально) |

`GET /api/graph` объединяет связи с одинаковыми `(from, to, type)` в одну запись с `evidence_count`,
`edge_ids`, `evidence[]`, выбирая лучший статус/уверенность; при `group=true` узлы `PAGE`/`WEBSITE`/`DOMAIN`
сворачиваются в `cluster:<domain>` (мета: `members` до 40, `members_total`, `type_counts`, `internal_edges`).
Лимиты: узлов до 600, связей до 1200 (`GRAPH_MAX_NODES/EDGES`); при превышении — `truncated_*` и предупреждение.
В `mode=local` узлы и текстовый фильтр `q` считаются по контексту выбранной работы; в `mode=global` —
только по глобальной идентичности. `GET /api/nodes/{id}` с `workspace_id` возвращает страницу, источники,
заметки, коллекции и рёбра только этой работы; без `workspace_id` — глобальную идентичность без локальной
страницы/источников. `GET /api/edges/{id}?workspace_id=` сериализует концы ребра, evidence и историю
только в контексте указанного workspace (0.2.2); без `workspace_id` — 422, чужая/неизвестная связь — 404.

## 3. Frontend

### 3.1 Маршрутизация и состояние

- `react-router-dom`: `/` — глобальный атлас, `/w/:workspaceId` — локальное исследование. Режим выводится из
  `location.pathname` в `AtlasProvider`.
- `AtlasContext` (`state/AtlasContext.tsx`) хранит: системную информацию, список исследований, текущий граф
  (запрос при изменении режима/фильтров/версии), фильтры (`nodeTypes`, `edgeStyles`, `q`, `includeRejected`),
  `groupByDomain`, выбранный объект и историю переходов (до 30), детали узла/связи, состояние панелей и
  вкладок, тему, тосты, обходы (активное задание + polling раз в секунду), заметки, коллекции, префилл URL
  обхода из веб-поиска. В 0.2.0 добавлены `mapView` (`normal|aggregate|communities|leaves|degree`),
  `mapHighlight`, `comparison` (`runComparison`/`clearComparison`), производный `mapGraph`
  (`computeMapGraph(graph, mapView, comparison)`), методы повтора (`rerunCrawl`), расписания
  (`fetchSchedule/saveSchedule/deleteSchedule/runScheduleNow`), проверки (`fetchReviewQueue/submitReviewBatch`),
  истории (`fetchNodeHistory/fetchSnapshot`). В 0.3.0 добавлены `user/authLoading/authNotice/registrationEnabled`,
  `login/registerUser/logout/logoutAll/changePassword`, роли/права (`workspaceRole/canWrite/canAdmin/
  canDeleteWorkspace`), App показывает `AuthScreen` до подтверждения `/api/auth/me`, `api/client.ts` шлёт
  `credentials: 'include'` и `X-CSRF-Token` из памяти, при 401 очищает пользовательские данные и показывает
  вход; logout/смена пользователя сбрасывают все коллекции/досье/refs/localStorage `atlas.lastWorkspace`.
  `TopBar` содержит `AccountDialog` (смена пароля, выход, выход везде) и компактный выход; UI скрывает
  удаление/обходы для viewer/не-owner, но серверная проверка остаётся единственным источником истины.
  При смене scope/режима карты наложение сравнения сбрасывается;
  ответы сравнения привязаны к workspace. В 0.2.2 `edgeDetail`/`updateEdge`/`edgeReviewHistory` получают
  `workspace_id` (локально — из маршрута, глобально — из `GraphEdge.workspace_id` выбранной связи), а
  `Selection`/`detailKey` для связи включают этот контекст, поэтому смена исследования не показывает старое
  досье/историю.
- **Защита от устаревшего контента (0.1.1):** ответы графа и досье помечаются ключом scope
  (`mode:workspaceId`, для досье также вид и id выбранного объекта). Производные `graph`/`nodeDetail`/
  `edgeDetail` отдаются только при совпадении ключа с текущим scope; при смене исследования или режима
  старый граф/досье сразу скрываются (показывается загрузка/пустое состояние), запросы нумеруются и
  устаревшие ответы игнорируются. `GraphCanvas` при `data=null` уничтожает Sigma и очищает контейнер;
  `NodeDossier`/`EdgeDossier`/`AiSection` перемонтируются по ключу scope, поэтому локальные формы и
  результаты AI не переносятся между работами. `SearchBox` сбрасывает выдачу и инвалидирует in-flight
  запросы при смене scope. Прямой API-запрос с чужим `workspace_id` возвращает нейтральные данные и не
  раскрывает страницу другого исследования.
- `viewRef` (`lib/viewApi.ts`) — императивный мост к камере Sigma (`zoomIn/zoomOut/fit/focusNode/focusPair`),
  который заполняет `GraphCanvas`.

### 3.2 Граф (`lib/graphModel.ts`, `lib/graphViews.ts`, `components/GraphCanvas.tsx`, `MapViewBar.tsx`)

- **Представления (`graphViews.ts`, 0.2.0):** `aggregateByDomain` сворачивает `PAGE`/`WEBSITE`/`DOMAIN` одного
  сайта в `cluster:<domain>` и сливает параллельные связи групп (приоритет confirmed/confidence, список
  `edge_ids`, `evidence_count`); `louvainCommunities`/`aggregateByCommunities` — детерминированный Louvain по
  неориентированной проекции (изолированные узлы не сливаются, только группы ≥ 2); `collapseLeafPages` —
  листовые `PAGE` с единственной связью к общему соседу (≥ 2) или изолированные; `applyComparisonOverlay`
  красит узлы/рёбра статусами сравнения, добавляет квадратные узлы-призраки и синтетические рёбра
  `compare-link:*` (не выбираются в досье); `matchHighlightNodes` ищет по title/description/URL/участникам
  групп. Исходный `graph` не мутируется; агрегаты помечены `meta.kind = domain_cluster|community|leaves`.
- `buildAtlasGraph({data, theme, positions, degreeHeatmap})`: Graphology directed multigraph с ключами рёбер
  `from→to::type`; атрибуты узлов (координаты, размер по типу и степени, цвет с учётом `compareStatus` или
  трёхцветной шкалы степени `degreeHeatmap`, подпись, `labelMode: auto`, форма: круг или квадрат для
  `CLUSTER`/призраков), рёбер (`color`, `size` с бонусом за число подтверждений, `dashSize`/`gapSize`,
  `head: arrow`, `edgeStyle`, `compareStatus`/`isGhost`). `degreeColor`/`compareColor` используют
  `GRAPH_PALETTES`, синхронизированные с `--graph-*` в `tokens.css`.
- **Раскладка:** первый расчёт листа — ForceAtlas2 (`gravity 1.15`, `scalingRatio 13`, `slowDown 3`,
  `adjustSizes`, `linLogMode`, Barnes–Hut при > 100 узлах, 320 итераций; 180 при > 120 узлах) из
  детерминированной спирали. Кэш координат — `Map<scope, Map<nodeId, {x,y}>>` в `GraphCanvas`. При
  последующих изменениях существующие узлы не двигаются; новые ставятся рядом со средним позиций соседей или
  (для кластеров) участников группы; иначе — по спирали вокруг центра масс. Камера запоминается по scope.
- **Sigma 4:** декларативные `styles` + `primitives`: узлы — SDF-круги/квадраты с `layerFill`; рёбра —
  `pathCurved` (прямое при `curvature=0`; параллельные рёбра автоматически изгибаются за счёт `spread`),
  `extremityArrow`, слои `layerPlain` + `layerDashed` (пунктир рисуется цветом бумаги поверх сплошного тела,
  поэтому пунктирные связи выглядят «вырезанными» из листа). Настройки: `autoRescale`, `itemSizesReference:
  positions`, `autoRescaleContent: nodes`, `stagePadding` 84 (54 на узких экранах), `edgePickingPadding: 11`,
  `nodePickingPadding: 3`, `enableEdgeEvents`, метки `auto` (плотность 0.58; сетка подписей 112 px на десктопе
  и 168 px на телефоне, шрифт 12 / 10.5 px), `minCameraRatio 0.22`, `maxCameraRatio 3.2`, без вращения и
  перетаскивания узлов. Sigma допускает `ceil(density / ratio²)` подписей на ячейку сетки, поэтому на
  заполненном листе число подписей при обзоре регулируется размером ячейки, а приближение открывает остальные.
- **Фокус и подсветка:** reducer'ы Sigma читают `selectionFocusRef` (выбранный узел/кластер и его соседи;
  выбранное ребро и его концы) и `highlightMatchesRef` (поисковая подсветка карты). Совпадения получают
  `labelVisibility: visible`, увеличение и `zIndex=4`, остальные приглушаются (opacity 0.12/0.08); при
  активном выборе приоритет у фокуса. При `focusMode=true` остальные узлы приглушаются (opacity 0.14,
  подписи скрыты), рёбра — 0.07; выбранные объекты поднимаются по `zIndex`. При `focusMode=false` выбранное
  просто подсвечивается. Узлы-призраки сравнения показывают подпись; клики по синтетическим
  `compare:`-узлам/`compare-link`-рёбрам игнорируются.
- **Камера:** `graphToFramedGraph` + `camera.animate` (easing `quadraticInOut`, 420 мс; при
  `prefers-reduced-motion` — 0 мс). Фокус на узел — `ratio ≤ 0.68`, на ребро — ≤ 0.78, двойной клик — 0.48;
  «Показать весь лист» — `{x:0.5, y:0.5, angle:0, ratio:1}`. Если узел ещё не на листе (смена группировки или
  фильтра), запрос фокуса сохраняется в `pendingFocusRef` и применяется после перестроения.
- **События:** `clickNode` (кластер → `selectCluster`, иначе `selectNode`), `clickEdge` (через `edgeByKey`),
  `clickStage` (снять выделение), `doubleClickNode` (приблизить). `ResizeObserver` вызывает `sigma.resize()`
  при изменении ширины панелей; после загрузки шрифтов — `sigma.refresh()`.
- **Устойчивость:** если WebGL недоступен, показывается сообщение с кнопкой «Открыть список объектов»
  (вкладка «Слои»). При ошибке конфигурации Sigma эффект не роняет приложение.

### 3.3 Интерфейс и компоненты

- `TopBar`: логотип-компас, переключатель `ScopeSwitch` (глобальный ↔ локальный), `SearchBox`, кнопка
  «Новое исследование» (открывает вкладку «Исследования» и фокусирует поле), переключатели панелей, тема.
- `SearchBox`: комбобокс с `role=combobox/listbox`; debounce 260 мс; подсказки из `/api/search`, выбор мышью
  или `↑/↓` + `Enter` (переход к объекту, сброс фильтра); `Enter` без выбора — применить фильтр листа;
  `Esc` — закрыть/очистить; `/` — фокус. Секция внешнего веб-поиска появляется всегда: при выключенной
  интеграции — пояснение, при включённой — кнопка поиска, список ссылок (открываются в новой вкладке) и
  «В обход» (подставляет URL в форму обхода).
- `LeftPanel`: вкладки `Исследования` (текущее исследование, экспорт, удаление, форма обхода с монитором и
  историей + повтор/повтор с параметрами `RerunForm`, расписание `ScheduleCard` с валидацией/run-now,
  список исследований, создание нового), `Слои` (сводка листа, фильтры типов/стилей, группировка, показ
  отклонённых, сброс, доступный список `mapGraph` включая агрегаты, ручное добавление объекта), `Проверка`
  (`ReviewTab`: фильтры очереди, устаревшие наблюдения, выбор, пакетные confirm/reject/status/comment,
  read-only в демо), `Сравнение` (`CompareTab`: выбор двух завершённых обходов, сводка, группы added/changed/
  removed/not_checked, ссылки, sources_not_compared, наложение/снятие), `Журнал` (заметки и коллекции).
- `MapPlate`: картуш (лист, название, счётчики `mapGraph`, бейджи «демо-набор»/режим карты, свежесть обхода),
  `MapViewBar` (режимы `Лист/Домены/Сообщества/Листья/Степень`, поисковая подсветка со счётчиком совпадений,
  легенда степени, статус и снятие наложения сравнения), чипы активного фильтра, `GraphCanvas` с контролами
  масштаба/фокуса, состояния загрузки/пустоты/ошибки, «Исследование не найдено», водяной знак-компас.
- `RightPanel` + `dossier/*`: `DossierEmpty`, `NodeDossier` (мета, страница с availability/freshness,
  `SnapshotHistory` с раскрытием снимка/ссылками, связи, ручное добавление связи, заметки, коллекции,
  `AiSection`), `EdgeDossier` (провенанс, подтверждения, статус-кнопки, история `review_events` с fallback на
  `meta.verification_history`), `ClusterDossier` (домен/сообщество/листья, состав, разворачивание),
  скелетон загрузки и состояние ошибки.
- `BottomBar`: статус и свежесть листа, легенда-фильтр по стилям (клик = оставить выбранные стили),
  «Весь лист», «Группы доменов», «О системе» (`SystemDialog`: границы данных, среда, БД, **состояние
  компонентов/воркера/планировщика и метрики**, параметры обхода, лимиты, AI/поиск, демо; focus-trap и
  возврат фокуса по Esc). `App` удерживает фокус в открытой шторке на узких экранах и возвращает его на
  триггер/панель-рельс после закрытия.
- `Toasts`: информационные/успешные/ошибочные уведомления, автоскрытие, `aria-live`.
- `PanelRail`: вертикальные вкладки-ярлыки для повторного открытия свёрнутых панелей на десктопе.

### 3.4 Стили и адаптивность

`styles/tokens.css` — CSS-переменные дня/ночи (включая `--graph-compare-*` и `--graph-degree-*` для
`GRAPH_PALETTES`); `base.css`, `controls.css`, `layout.css`, `panels.css`, `dossier.css`, `graph.css`,
`reliability.css` (0.2.0: `mapview`, снимки, расписание, review, compare, метрики, адаптив). Вкладки левой
панели переносятся на вторую строку вместо обрезки. Брейкпоинты: `≥1240px` — три колонки; `<1240px` — панели
превращаются в абсолютные шторки с затемнением, открыта максимум одна, фокус удерживается внутри; `<900px` —
легенда нижней строки скрыта (доступна в «Слоях» и пустом досье), подписи кнопок скрываются; `<820px` —
шапка в три ряда, `MapViewBar` компактный (режимы горизонтально прокручиваются, поиск на всю ширину).
Подробности и скриншоты — в [DESIGN.md](DESIGN.md).

## 4. Инфраструктура

- **Dockerfile:** multi-stage. `node:22-alpine` собирает `frontend/dist`; `python:3.13-slim` ставит
  зависимости, обновляет pip до ≥ 26.2, копирует backend, собранный dist и `docker/entrypoint.sh`, создаёт
  непривилегированного пользователя `atlas`. Внешний `CMD` — uvicorn; воркер переопределяет команду.
- **docker/entrypoint.sh:** при `RUN_MIGRATIONS=true` выполняет `alembic -c alembic.ini upgrade head`, затем
  `exec "$@"`.
- **docker-compose.yml:** `postgres` (17-alpine, healthcheck, volume), `redis` (8-alpine, AOF, maxmemory
  128mb, healthcheck), `app` (ожидает healthy postgres/redis, миграции, healthcheck `/api/health`; порт
  публикуется только на loopback `127.0.0.1:${API_PORT:-8000}:8000`, внутри сети uvicorn слушает
  `0.0.0.0:8000`), `worker` (ожидает `app` healthy; `CRAWLER_MODE=redis`, `AUTO_CREATE_TABLES=false`). Общие
  переменные — через YAML-якорь `&backend-env`.
- **Локальный запуск** не требует Docker и Redis; Redis-режим проверяется юнит-тестами с моками и требует
  проверки на машине с Docker; в 0.2.0 добавлены реальные интеграционные тесты PostgreSQL/Redis
  (`tests/test_infra_integration.py`, запускаются в CI с сервисами `postgres:17-alpine` и `redis:8-alpine`).
- **CI (`.github/workflows/ci.yml`):** backend (Python 3.12/3.13, ruff, bandit, pip-audit, Alembic
  upgrade/check/downgrade 0004/0003/0002/upgrade на PostgreSQL, pytest с реальными PG/Redis), frontend (Node 22,
  typecheck, vitest+axe, build, npm audit), smoke (собранный SPA + SQLite: `backend/scripts/load_check.py`
  и браузерный `frontend/scripts/a11y-audit.mjs` через Chrome DevTools Protocol + axe-core на 1440/1024/390),
  docker (`docker compose config` с проверкой loopback-привязки `127.0.0.1` для default/`API_PORT`, build,
  `up --wait`, healthy-проверка, PostgreSQL/Redis/worker smoke).

## 5. Ключевые решения и компромиссы

| Решение | Почему | Компромисс |
| --- | --- | --- |
| SQLite по умолчанию локально, PostgreSQL в Compose | запуск одной командой без сервисов; при этом граф-БД с самого начала | SQLite требует прагм и аккуратности с параллельными записями; покрыто тестами |
| Inline-обход локально, Redis + воркер в Compose | нет обязательного Redis для первого запуска | в Redis-режиме нужен запущенный воркер; при недоступности Redis API откатывается в inline и сообщает об этом в `/api/system` |
| `Page` с PK `(workspace_id, node_id)` (вариант B) + контекст в `WorkspaceNode` | глобальный `Node` остаётся идентичностью; один URL — один узел, но страница/метаданные изолированы по исследованию; сохраняются имена моделей/API | у `Node` поля `description/source_id/meta` стали нейтральными; старые неоднозначные данные доступны только в legacy-таблицах |
| Связи и источники привязаны к рабочей области, узлы общие | переиспользование сущностей между исследованиями без смешения доказательств | глобальное досье показывает рёбра всех не-демо исследований, но без локальных страниц/заголовков узлов; глобальный поиск — только по идентичности |
| Провенанс на каждой связи + уникальность по `evidence_url` | нельзя «потерять» основание связи; несколько подтверждений объединяются с сохранением списка | больше строк в `edges`; API-граф выполняет слияние на чтении |
| `LINKS_TO`/`SAME_DOMAIN` только из обхода | реальная гиперссылка должна быть подтверждена HTML-первоисточником | ручное добавление таких связей намеренно недоступно |
| AI только `HYPOTHESIS` с проверкой цитат | защита от галлюцинаций и ложного доверия | AI не «открывает» новые факты и связи, только предлагает |
| Sigma 4 + Graphology | требование стека; декларативные стили и WebGL-производительность | Sigma 4 — молодой мажор; API изучен по типам/докам и проверен в браузере; тесты в jsdom мокают canvas |
| Свой лёгкий `AtlasContext` вместо внешнего state-менеджера | меньше зависимостей, достаточно для одного пользователя | при росте числа экранов возможен рефакторинг на специализированные сторы |
| Кэш раскладки и камеры по scope | карта не «прыгает» при фильтрах/обновлениях | новые узлы размещаются эвристикой, а не полным перерасчётом (осознанный компромисс) |
| Синтетический демо-набор `.example` | безопасно показывает все типы и стили без обхода | демо исключено из глобального атласа и доступно только для чтения |
| Неизменяемые `PageSnapshot` отдельно от актуальной `Page` (0.2.0) | история и сравнение обходов без потери текущего состояния и без переписывания прошлого; 304 копирует прошлый снимок | растёт число строк (политика хранения — задел `SNAPSHOT_RETENTION_MAX_PER_PAGE=0`); снимок ошибки создаётся только при существующем `Node` |
| Удаление подтверждается только 404/410 (0.2.0) | 403/429/5xx/timeout/robots/лимиты не должны ложно «удалять» страницы | осторожное отображение: консервативно помечает спорные случаи как `not_checked`, а не `removed` |
| Клиентские представления карты (`graphViews.ts`) | не менять БД и API ради визуальной агрегации; одна модель для Sigma и доступного списка | Louvain/агрегация считаются на клиенте для листа ≤ 600 узлов; для очень больших графов понадобится серверная агрегация |
| Планировщик с условным `UPDATE` due-строки (0.2.0) | один job на тик даже при параллельных процессах SQLite/PostgreSQL | расписания запускает API-процесс; при нескольких репликах API каждая опрашивает БД, но захват строки атомарен |
| In-process метрики + БД heartbeat воркера (0.2.0) | минимальная наблюдаемость без внешней инфраструктуры (Prometheus и т. п.) | метрики сбрасываются при рестарте и не агрегируются между процессами; health в Redis-режиме честно `degraded` без свежего heartbeat |
| Lease-владение заданием + `crawl_reservations` (0.2.1) | один активный обход на workspace и один владелец задания при любом числе воркеров/реплик; восстановление только после истечения lease | lease требует синхронизации часов процессов; при долгом событийном цикле lease может истечь, задание будет переобработано идемпотентно (снимок уникален по job+task) |
| Redis `volatile-lru` + `PERSIST` + сверка БД↔Redis (0.2.1) | очередь не вытесняется кэшем; потеря Redis не теряет `CrawlJob` | требуется периодическая сверка (интервал `QUEUE_RECONCILE_INTERVAL_S`); простой Redis в Redis-режиме деградирует health и задерживает выдачу, но не теряет задания |
| Edge API строго по `(edge_id, workspace_id)` (0.2.2) | единый контракт с остальными workspace-API; чужие/неизвестные id неразличимы (404), глобальный граф остаётся merged-представлением без локальных заголовков | legacy-связи с `workspace_id=NULL` не имеют исследования и недоступны в локальных edge-маршрутах/глобальном графе; внешним клиентам нужен `?workspace_id=` |
| Cookie-сессии + CSRF-header + Argon2id + RBAC (0.3.0) | HttpOnly-cookie защищает токен от JS/XSS-чтения, CSRF-токен выводится из сессии без дополнительного секрета в БД; один authz-слой для всех API | нужен TLS/Secure-cookie вне loopback; нет MFA/email-reset; rate limit в памяти процесса; участники приглашаются только из уже зарегистрированных аккаунтов |
| Первый пользователь принимает бесхозные workspace 0.2.x (0.3.0) | сохраняет локальные данные при обновлении без ручного SQL; singleton `instance_state` делает принятие атомарным | на общей установке первый зарегистрировавшийся получает все старые работы — регистрируйте первого владельца до открытия доступа |

## 6. Известные ограничения архитектуры

- В 0.3.0 добавлены аутентификация, сессии, CSRF, RBAC и multi-user изоляция, однако нет встроенного TLS,
  подтверждения email/восстановления пароля/MFA, глобального администратора и удаления аккаунта; rate limit
  auth-эндпоинтов хранится в памяти одного процесса API. Прямой доступ к БД/`.env`/процессу обходит
  приложение; первый зарегистрированный пользователь получает бесхозные workspace 0.2.x. Demo-workspace
  намеренно общий read-only для всех аутентифицированных. Для внешнего развёртывания нужны HTTPS reverse-proxy,
  `SESSION_COOKIE_SECURE=true`, резервное копирование и внешний лимит запросов (см. SECURITY.md).
- История снимков хранится полностью (ограничение `SNAPSHOT_RETENTION_MAX_PER_PAGE=0` — только задел
  политики, автоочистки нет); откат `Page` к старому снимку не предусмотрен; `PageSnapshot` растёт с каждым
  обходом. Автоматического удаления исторических узлов/рёбер нет.
- Расписание живёт в API-процессе; при остановленном API scheduled-обходы не запускаются (догоняющий запуск
  при следующем due-тике: `next_run_at <= now`, захват одного job на тик). В Redis-режиме без живого воркера
  health показывает `degraded`; несколько воркеров могут обрабатывать разные job_id, а один job защищён
  lease-владением (второй воркер не перехватывает живой lease).
- Неатрибутированные данные 0.1.0 остаются в `legacy_pages`/`legacy_node_snapshots` и не отображаются в
  UI; для их ручного разбора/переноса нужен отдельный сценарий.
- При откате `downgrade` схема 0.1.0 физически не может хранить несколько страниц на узел: лишние строки
  временно упаковываются в `meta["_atlas_downgrade_0002"]` и восстанавливаются повторным `upgrade`.
- Локализация только русская; строки не вынесены в i18n-слой.
- В Redis-режиме при рестарте/падении воркера его `running`-задание возвращается в очередь только после
  истечения lease (`WORKER_LEASE_TTL_S`), после чего переобрабатывается идемпотентно; живые lease других
  воркеров не затрагиваются, а graceful shutdown освобождает задания сразу.
- Поиск по графу переносим между SQLite и PostgreSQL: это токенный скоринг в Python по до 3000 последних
  узлов (с фильтрами по рабочей области и типу), а не SQL `tsquery`. GIN-индекс `ix_nodes_fts` создаётся для
  PostgreSQL как задел под полнотекстовый поиск на стороне БД и пока не используется запросами.
- Граф на клиенте ограничен `GRAPH_MAX_NODES/EDGES` (600/1200); большие исследования требуют фильтрации.
- Автотесты фронтенда не запускают реальный WebGL (jsdom): визуальная часть проверялась в Chrome (headless
  CDP-сценарии), включая 0.2.0 (новые режимы карты, сравнение, очередь проверки, снимки, расписание) и
  браузерный axe-аудит (`npm run a11y`). В jsdom axe запускается без правила `color-contrast`.
