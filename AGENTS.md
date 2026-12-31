# AGENTS.md — правила работы с репозиторием DEEP WEB ATLAS

Документ для разработчиков и AI-агентов. Читайте его целиком перед изменениями.

## Что это

DEEP WEB ATLAS — локальный исследовательский атлас публичного веба: управляемый обход → парсинг и
дедупликация → граф с провенансом → интерактивная карта (Sigma.js). Интерфейс русскоязычный; код,
идентификаторы и комментарии — на английском, пользовательские строки — на русском.

Версия: `0.3.1` — Post-Merge Hardening (база `0.3.0` Security & Multi-user Isolation, 0.2.0–0.2.2; тег MVP:
`v0.1.0-mvp`). Патч 0.3.1 не меняет схему БД (миграций нет).

## Стек и жёсткие ограничения

- **Frontend:** TypeScript + React + Vite + **Sigma.js 4** + **Graphology**. Никакого другого фреймворка.
- **Backend:** Python 3.12+ (в Docker — 3.13), FastAPI, Pydantic 2, SQLAlchemy 2 async, Alembic.
- **Обработка:** HTTPX, selectolax (`from selectolax.lexbor import LexborHTMLParser`), Trafilatura.
  BeautifulSoup не использовать.
- **Хранилище:** граф хранится в PostgreSQL с самого начала (SQLite — только zero-config локальный режим и
  тесты); Redis — очередь обхода и кратковременный кэш. Не заменять на «граф в памяти» или файлы.
- **Архитектура:** модульный монолит. Не дробить на микросервисы без доказанной необходимости.
- **Обход:** краулер не зависит от пользовательских HTTP-запросов (inline-фоновая задача локально или
  отдельный воркер в Redis-режиме). Правила безопасности — в [SECURITY.md](SECURITY.md), их нельзя ослаблять.
- **AI:** только за отдельным интерфейсом, опционально, provider-agnostic (OpenAI-совместимый
  `/chat/completions`). Без ключей всё работает. AI не выдумывает URL/источники/узлы, связи — только
  `HYPOTHESIS` с цитатой.
- **Новые зависимости:** сначала проверить актуальность, лицензию и безопасность; обосновать необходимость.
  Не тянуть тяжёлые библиотеки ради мелочи.

## Структура

```text
backend/app/
  main.py            create_app(), lifespan, CORS, обработчики ошибок, раздача frontend/dist
  config.py          Settings (pydantic-settings, env/.env)
  db.py              async engine, сессии, прагмы SQLite, init_database
  models.py          SQLAlchemy: Workspace, Node, WorkspaceNode, Edge, Source, Page,
                     CrawlJob, CrawlTask, CrawlEvent, Note, Collection, CollectionItem,
                     ProviderConfig, LegacyPage, LegacyNodeSnapshot; 0.2.0: PageSnapshot,
                     PageSnapshotLink, CrawlSchedule, EdgeReviewEvent, WorkerHeartbeat;
                     0.3.0: User, UserSession, WorkspaceMember, InstanceState
  logging_setup.py   StructuredFormatter + log_event + LogRecordFactory-санитайзер секретов (JSON-строки)
  schemas.py         Pydantic-схемы запросов
  enums.py           NodeType, EdgeType, VerificationStatus, JobStatus, TaskStatus, WorkspaceRole, методы
  api/               system.py, workspaces.py, crawl.py, graph.py, search.py, ai.py, deps.py;
                     0.2.0: history.py (снимки/сравнение), review.py (очередь/батч), schedules.py;
                     0.3.0: auth.py (register/login/logout/me/change-password/sessions), deps AuthDep/CSRF
  services/
    crawler.py       CrawlManager: постановка задач, воркер, пауза/резюм/отмена, персистенция;
                     условный GET, снимки, availability/freshness, метрики/логи
    network.py       SafeFetcher: SSRF-проверки, DNS-пиннинг, редиректы, лимиты, If-None-Match/304
    robots.py        парсер robots.txt (RFC 9309), fail-closed, кэш TTL
    parser.py        извлечение заголовка/описания/языка/текста/ссылок
    urls.py          нормализация URL, домены, хеши, запрещённые схемы
    graph.py         ensure_node/edge/workspace_node/source, edge_style, node_public/edge_public
    demo.py          синтетический демо-набор (workspace id = demo-atlas-workspace)
    search.py        поиск по графу + опциональные провайдеры brave/tavily
    ai.py            AIService: анализ узла, гипотезы связей, валидация цитат
    export.py        JSON/Markdown-экспорт и COVERAGE_STATEMENT
    redis_bridge.py  очередь Redis (BLMOVE processing/ack/requeue) + JSON-кэш, reconnect/fallback
    review.py        атомарная проверка связи, EdgeReviewEvent, аудит
    scheduler.py     run_due_schedules: fitting next_run_at, conditional claim, dispatch
    heartbeat.py     heartbeat воркера в БД и проверка свежести
    metrics.py       In-process MetricsRegistry (/api/metrics, /api/system)
    job_state.py     явная машина состояний CrawlJob (0.2.1)
    leases.py        worker_id/lease_until: claim/guard/renew/recover/release (0.2.1)
    reservations.py  атомарная crawl_reservations + create_reserved_crawl_job (0.2.1)
    queue_recovery.py сверка БД↔Redis, восстановление lease, maintenance_loop (0.2.1)
    passwords.py     Argon2id PasswordService, политика пароля (0.3.0)
    auth.py          регистрация, сессии/токены/CSRF, одноразовое принятие legacy workspace (0.3.0)
    authz.py         роли workspace, матрица прав, резолверы доступа, revalidation фоновых задач (0.3.0)
    rate_limit.py    in-memory rate limiter auth-эндпоинтов (0.3.0)
  worker.py          python -m app.worker — потребитель Redis-очереди, lease/reconnect/heartbeat/requeue/ack
backend/alembic/     env.py + versions/0001_initial_schema.py, 0002_workspace_isolated_pages.py,
                     0003_reliability_history_review.py, 0004_reliability_hardening.py,
                     0005_security_multiuser_isolation.py
                     (исторические 0001–0004 не переписывать; 0005 — миграция 0.3.0; далее только новые)
backend/scripts/     load_check.py — воспроизводимый HTTP load check (stdlib)
backend/tests/       pytest (asyncio_mode=auto): API, юниты, краулер, AI, БД, reliability,
                     migration_0002/0003/0004/0005, secret_sanitization, leases_and_state, queue_reliability,
                     reservations, scheduler_hardening, snapshot_workspace_isolation,
                     edge_workspace_isolation (0.2.2), auth/membership_roles/multi_user_isolation/
                     authz_background (0.3.0), infra_integration (PostgreSQL/Redis по env)
frontend/src/
  App.tsx, main.tsx  каркас: AuthScreen/загрузка сессии, TopBar, LeftPanel, MapPlate, RightPanel,
                     BottomBar, Toasts; AccountDialog (смена пароля/выход/выход везде)
  api/               client.ts (fetch-обёртка, credentials include, X-CSRF-Token), types.ts
  state/             AtlasContext.tsx — единое состояние (режим из URL, граф, mapView/mapGraph,
                     сравнение, обходы, расписания, review, заметки)
  lib/               labels.ts, format.ts, keys.ts, viewApi.ts, graphModel.ts (Sigma + FA2),
                     graphViews.ts (агрегация, Louvain, листья, compare overlay, highlight)
  components/        AuthScreen, AccountDialog, TopBar, SearchBox, ScopeSwitch, LeftPanel + left/* (Research,
                     Layers, Review, Compare, Journal), MapPlate, MapViewBar, GraphCanvas,
                     RightPanel + dossier/* (SnapshotHistory), BottomBar, SystemDialog, Toasts, ui.tsx
  scripts/           a11y-audit.mjs — axe-core + Chrome CDP (1440/1024/390, overflow, console; login required)
  styles/            tokens.css, base.css, controls.css, layout.css, panels.css, dossier.css,
                     graph.css, reliability.css, auth.css
```

## Команды

Backend (из `ATLAS/backend`; в PowerShell для читаемой кириллицы: `$env:PYTHONIOENCODING="utf-8"`):

```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m ruff check app tests scripts
.\.venv\Scripts\python.exe -m ruff format app tests scripts
.\.venv\Scripts\python.exe -m bandit -q -r app
.\.venv\Scripts\python.exe -m pip_audit --cache-dir .cache\pip-audit --progress-spinner off
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
.\.venv\Scripts\python.exe -m app.worker            # только с Redis (CRAWLER_MODE=redis)
.\.venv\Scripts\python.exe -m alembic upgrade head
$env:ALEMBIC_DATABASE_URL="sqlite+aiosqlite:///./data/alembic_check.db"
.\.venv\Scripts\python.exe -m alembic check
.\.venv\Scripts\python.exe scripts\load_check.py --base-url http://127.0.0.1:8000 --workspace-id demo-atlas-workspace --email smoke@example.test --password <password> --register
```

Интеграционные тесты PostgreSQL/Redis (`tests/test_infra_integration.py`) запускаются при заданных
`TEST_DATABASE_URL` и `TEST_REDIS_URL` (в CI — сервисы `postgres:17-alpine`, `redis:8-alpine`), иначе
пропускаются. Нагрузочная проверка использует только stdlib; браузерный аудит доступности — `npm run a11y`.

Frontend (из `ATLAS/frontend`):

```powershell
npm run dev          # Vite :5173, /api → 127.0.0.1:8000
npm run typecheck    # tsc --noEmit
npm run test         # vitest run (jsdom 29.1.1 + axe-core)
npm run build        # tsc --noEmit && vite build → dist/
npm run a11y         # axe-core через Chrome CDP (нужен сервер, Chrome и ATLAS_A11Y_EMAIL/ATLAS_A11Y_PASSWORD)
```

## Инварианты, которые нельзя нарушать

1. **Провенанс каждой связи.** `Edge` всегда имеет `evidence_url`, `detection_method`, `confidence`,
   `verification_status`, `discovered_at`. Идентичность связи в рабочей области:
   `(workspace_id, from_node_id, to_node_id, type, evidence_url)` — уникальный индекс.
   Новые типы связей/методы добавлять через `enums.py`, `EDGE_STYLE_BY_TYPE` в `services/graph.py` и
   `frontend/src/lib/labels.ts`.
2. **`LINKS_TO` и `SAME_DOMAIN` создаёт только краулер** по первоисточнику. Ручные связи (API/UI) — только
   смысловые (`MENTIONS`, `ABOUT`, `AUTHORED_BY`, `REFERENCES`, `RELATED_TO`, `HYPOTHESIS`).
3. **`HYPOTHESIS` всегда имеет статус `hypothesis`**; AI-связи дополнительно помечаются
   `detection_method="ai_analysis"`, `confidence ≤ 0.45`, `meta.requires_verification = True`.
   Цитата AI-гипотезы проверяется дословно по фактическому полю-источнику: `Page.text_excerpt` и сырое
   `Page.description` подтверждаются `Page.final_url`; `WorkspaceNode.description` допустимо только при
   отсутствии текущей `Page` и явной ссылке `WorkspaceNode.source_id` на workspace-scoped `Source` того же
   `node_id`. Наличие `Page`/`Source` само по себе или fallback через `node_public()` происхождение не
   доказывает: ручное описание при существующей `Page` (включая `Page.description = None`), описание без
   явной привязки/URL и неизвестные цитаты отклоняются; `evidence_url` никогда не подменяется URL выбранного
   узла. Провенанс (`evidence_source_node_id`, `evidence_source_role`, `evidence_source_kind`,
   `evidence_source_field`, `evidence_url_source`) возвращается в dry-run и хранится в `Edge.meta`.
4. **Рабочие области.** Узлы общие (канонический ключ уникален глобально), но глобальный `Node` хранит
   только идентичность: нейтральный `title`, без локальных `description`/`source_id`/`meta`. Контекст узла
   (`title`, `description`, `source_id`, `confidence`, `verification_status`, `meta`, `updated_at`) живёт в
   `WorkspaceNode`, содержимое страницы — в `Page` с PK `(workspace_id, node_id)`. Связи, источники, страницы,
   заметки и коллекции принадлежат рабочей области; поиск, досье, AI и экспорт используют только контекст
   выбранного `workspace_id`, глобальные API — только глобальную идентичность. Глобальный граф исключает
   демо-набор. Неатрибутированные старые данные — только в `legacy_pages`/`legacy_node_snapshots` (не в API).
5. **Демо-набор только для чтения.** `demo-atlas-workspace` (`is_demo=True`, узлы/связи с `is_demo`/`meta.demo`):
   любые мутации, кроме удаления самого исследования, отклоняются с HTTP 409. Демо не попадает в глобальный
   граф и в результаты глобального поиска.
6. **Безопасность обхода.** Нельзя убирать проверки `SafeFetcher` (private/loopback/link-local/metadata IPv4
   и IPv6, DNS-пиннинг, повторная проверка на редиректах, только http/https, лимиты размера/типа/времени),
   `robots.txt` fail-closed (включая HTTP 429 с reason `robots_http_429` и коротким временным кэшем/ограниченным
   `Retry-After`), задержки, лимиты глубины/страниц/домена. Новые сетевые вызовы — только через
   `SafeFetcher`. Содержимое страниц — недоверенные данные, никакого исполнения/интерпретации инструкций.
7. **AI и веб-поиск опциональны.** Ни один базовый маршрут не должен требовать ключей. Ошибка/недоступность
   Redis или AI не ломает поиск, граф, заметки и экспорт.
8. **Секреты не попадают в репозиторий, логи, API и UI.** В `/api/system` отдаётся только факт настройки и
   имена переменных окружения.
9. **Честность данных.** Не заявлять полноту интернета; показывать `coverage_statement`, лимиты, демо-пометки,
   количество ошибок/пропусков обхода. Не подменять реальные данные моками в production-коде.
10. **Совместимость URL/API.** Меняя схему ответов API, синхронно обновляйте `frontend/src/api/types.ts`,
    тесты и документацию.
11. **Снимки страниц неизменяемы (0.2.0), API снимков workspace-scoped (0.2.1).** `PageSnapshot` принадлежит
    `(workspace_id, crawl_job_id)` и создаётся только обходом/повторной проверкой; уникальность
    `(crawl_job_id, crawl_task_id)`. Снимки не редактируются и не удаляются при последующих обходах; `Page`
    остаётся актуальным состоянием, а `PageSnapshot` — историей наблюдений. `PageSnapshotLink` хранит
    нормализованные ссылки снимка; при удалении целевого узла `target_node_id` становится `NULL`, снимок и
    ссылка остаются. `GET /api/snapshots/{id}` требует `workspace_id` (422 без него) и ищет по
    `(id, workspace_id)`; чужой/несуществующий UUID даёт одинаковый 404. `GET /api/nodes/{id}/history`
    проверяет членство узла в workspace (чужие/отсутствующие → uniform 404); сравнение/экспорт/вложенные
    ссылки используют только контекст выбранного workspace.
12. **Удаление страницы подтверждается только 404/410.** `not_found`/`gone` и `freshness=removed`
    выставляются только при прямом HTTP 404/410 (и инкрементируют `pages_removed`). 403/401/451/robots —
    `blocked/stale`; 429/5xx/timeout/сеть/парсинг — `temporary_error/stale`; отмена/непроверенная —
    `not_checked/stale`; 304 — `not_modified/current` без изменения контента/хеша/etag/fetched_at. Ошибки
    никогда не удаляют исторические узлы/рёбра и не затирают сохранённый текст. Сравнение обходов считает
    удалённой только страницу с явным error-снимком 404/410; остальные отсутствующие в head-обходе идут в
    `not_checked`, а различия ссылок считаются только для успешно проверенных в обоих обходах источников.
13. **Проверка связей атомарна и аудируема.** Пакетная проверка (`POST .../edges/review-batch`) сначала
    валидирует все id (все принадлежат текущей рабочей области; чужие/отсутствующие → 404 без частичных
    изменений), затем меняет статусы и пишет `EdgeReviewEvent` в одной транзакции. `action=confirm|reject`
    отображаются в статус, `action=comment` статус не меняет и пишет событие с `from_status==to_status`;
    `comment` без статуса/действия → 422. Демо → 409. Исходная AI-гипотеза при создании получает событие
    `created_ai_hypothesis`; последующие проверки не переписывают `detection_method`/происхождение.
    `meta.verification_history` поддерживается для совместимости, но источник истины — `EdgeReviewEvent`.
14. **Расписания, резервации, lease и очередь (0.2.1).** `CrawlSchedule` — одно на workspace, `next_run_at` —
    naive UTC; интервал ограничен настройками (`scheduler_min/max_interval_minutes`), часовой пояс
    валидируется. Планировщик (`run_due_schedules`) сначала проверяет цель/лимиты, пропускает workspace с
    активным/приостановленным обходом и захватывает due-строку условным
    `UPDATE ... WHERE next_run_at <= now AND enabled` первым оператором транзакции (SQLite и PostgreSQL).
    Ручной `/schedule/run-now` создаёт новый обход вне `next_run_at`. Все пути создания обхода
    (`POST /crawl`, rerun, run-now, планировщик) используют `services/reservations.py`: атомарная строка
    `crawl_reservations` (PK `workspace_id`, UNIQUE `job_id`) создаётся в одной транзакции с `CrawlJob`/задачей;
    `POST /crawl`, rerun и `run-now` вызывают `create_reserved_crawl_job`, а `run_due_schedules` — примитив
    `reserve_crawl_slot` + `create_crawl_job` внутри уже захваченной транзакции расписания; конфликт → 409
    без частичных строк; терминальные переходы удаляют резервацию в той же транзакции; устаревшие строки
    чистятся при обслуживании/конфликте. Заданием владеет один воркер через lease
    (`worker_id`, `lease_until`): claim/renew/guard — атомарные условные `UPDATE` первым write в транзакции
    (PostgreSQL row lock / SQLite write lock), фоновое продление lease, восстановление только записей с
    `lease_until < now` (NULL-lease legacy не трогать; NULL lease у строки с другим `worker_id` также не
    даёт права на claim), pause сохраняет lease для in-flight результата, resume очищает владение, а
    отклонённый stale-outcome во время resume не оставляет задачу в `RUNNING` (цикл перезахватывает
    задание и сбрасывает `RUNNING`-задачу в `queued` для идемпотентного повтора), graceful shutdown
    освобождает задания. Явная машина состояний `job_state.py`
    управляет переходами `CrawlJob` (из терминальных выходов нет). Redis-очередь использует
    `BLMOVE queue→processing`, идемпотентный `enqueue_job` (Lua: queue+processing), `ack_job` после
    терминального/пропавшего/приостановленного job, `requeue_inflight(preserve=...)` и сверку БД↔Redis
    (`queue_recovery.py`) при старте/реконнекте/обслуживании; queue-ключи `PERSIST` и не имеют TTL, cache —
    только `SETEX`; Compose использует `volatile-lru` + AOF; сбой Redis не теряет `CrawlJob` и не ломает
    inline-режим, а `enqueued_at`/`queue_error` отражают постановку.
15. **Наблюдаемость без утечек.** Структурные логи — JSON-строки через `StructuredFormatter`/`log_event`;
    ключи, похожие на секреты, редактируются (`[redacted]`), поля `text/html/content/body/headers`
    отбрасываются. Единый санитайзер (`LogRecordFactory` + `redact_text`/`sanitize_structure`) применяется
    ко всем логам, traceback'ам, `caplog`, сторонним логгерам и структурированным событиям: URL userinfo/DSN
    любых схем, IPv4/IPv6, query-параметры, заголовки, Bearer/Basic, `key=value`, вложенные структуры и
    зарегистрированные секреты настроек/окружения; сырые DSN/URL/ключи не попадают в ошибки воркера/Redis,
    `queue_error`, `last_error` расписаний. `/api/health` возвращает английские статусы
    `healthy|degraded|unavailable` (503 только при недоступности БД), `/api/metrics` — счётчики/среднюю
    длительность обхода текущего процесса, `/api/system` — компоненты, heartbeat воркера, планировщик и
    метрики. Heartbeat воркера хранится в БД и считается свежим по `worker_heartbeat_timeout_s`.
16. **Графовые представления клиентские.** Режимы карты (`normal|aggregate|communities|leaves|degree`) и
    наложение сравнения считаются в `frontend/src/lib/graphViews.ts` из ответа API и не меняют БД; исходный
    `graph` остаётся для фильтров/экспорта, `mapGraph` — для Sigma и синхронного доступного списка в «Слоях».
    Агрегаты (`CLUSTER`: `domain_cluster`, `community` Louvain, `leaves`) — только представление, клик по ним
    открывает `ClusterDossier`; демо-флаги и провенанс сохраняются.
17. **Edge API workspace-scoped (0.2.2).** `GET /api/edges/{edge_id}`, `GET /api/edges/{edge_id}/review-history`
    и `PATCH /api/edges/{edge_id}` требуют `workspace_id` (отсутствует/пуст → 422 до запроса к БД, одинаково
    для существующего и неизвестного id) и ищут связь по `(edge_id, workspace_id)`. Чужой workspace,
    несуществующий id и legacy-связь с `workspace_id = NULL` → одинаковый 404 (`Связь не найдена`);
    `review_events`/история/evidence/локальный контекст концов фильтруются по тому же workspace, `PATCH`
    сохраняет demo-защиту (409) и пишет событие с workspace связи. Глобальный граф не ломается: он
    объединяет не-демо связи с заполненным `workspace_id` и отдаёт provenance с `workspace_id`, без локальных
    заголовков; NULL-workspace связи в нём и в локальных edge-маршрутах не показываются. Frontend передаёт
    `workspace_id` в `edgeDetail`/`updateEdge`/`edgeReviewHistory` (локально — из маршрута, глобально — из
    выбранной `GraphEdge`) и сбрасывает досье/историю при смене исследования.
18. **Аутентификация, сессии и CSRF (0.3.0).** Все `/api/*`, кроме `/api/health` и `/api/auth/register|login`
    (и идемпотентного logout), требуют действующую cookie-сессию `atlas_session` (HttpOnly, SameSite=Lax,
    Secure по `SESSION_COOKIE_SECURE`). Пароли — только Argon2id-хеши, сессионные токены — только SHA-256-хеши;
    login даёт uniform 401 для неверного пароля/неизвестного/неактивного email; logout/logout-all/смена пароля
    отзывают сессии; смена пароля ротирует cookie. Все небезопасные методы защищённых маршрутов требуют
    `X-CSRF-Token` (domain-separated SHA-256 от raw session token, constant-time); CORS — только allowlist с
    credentials, без wildcard (валидатор `Settings` отклоняет `*` и не-HTTP origins). Auth-эндпоинты имеют
    in-memory rate limit (`429` + `Retry-After`), все `/api/*`
    ответы — `Cache-Control: no-store`. Не логируйте пароли/токены/CSRF/cookie; санитайзер редактирует их.
19. **RBAC и multi-user изоляция (0.3.0).** Роли workspace: `owner` (удаление workspace, назначение/снятие
    владельцев/админов, всё остальное), `admin` (запись, метаданные workspace, управление member/viewer),
    `member` (запись исследовательских данных), `viewer` (только чтение/экспорт). Централизованные резолверы —
    `services/authz.py`; каждый workspace/id-маршрут обязан проверять членство и право: не-член → uniform 404,
    недостаточно прав → 403, demo-мутация → 409 (demo — неявный read-only viewer; удаление/сброс только owner).
    В workspace всегда ≥1 owner; изменения состава/ролей сериализуются общей блокировкой строки workspace
    `lock_workspace_for_authorization` (PostgreSQL `SELECT ... FOR UPDATE` / SQLite write lock через `UPDATE
    workspaces`; `fresh_transaction=True` закрывает предварительную read-транзакцию, чтобы SQLite не апгрейдил
    старый WAL-снимок) с перепроверкой роли актора и owner_count в той же транзакции.
    Глобальный граф/поиск/досье/attach видят только доступные пользователю
    не-демо работы; legacy NULL-workspace строки недоступны; коллекции и экспорт фильтруют узлы по членству.
    Единый порядок блокировок — workspace → дочерние строки (members; crawl_schedules/reservations/crawl_jobs;
    crawl_tasks/snapshots/pages; notes/collections/collection_items/edges). `create_reserved_crawl_job` тоже
    берёт workspace lock первой и под ней перепроверяет `created_by_user_id` (отзыв во время DNS/SSRF
    `validate_target` → `403` без job/резервации); `PUT /schedule` после `validate_target` берёт lock,
    перепроверяет право и перечитывает расписание. Все синхронные workspace-scoped write-маршруты
    (workspace update/delete, demo seed/reset, notes create/update/delete, collections create/delete/items,
    manual nodes/attach/edges, crawl start/rerun/pause/resume/cancel, schedules put/delete/run-now, review batch,
    edge PATCH, members add/update/remove, AI save/apply) берут этот lock до финальной проверки/изменения и
    держат до commit; id-only routes (notes/collections/jobs) сначала читают только `workspace_id` для выбора
    lock, затем перезагружают ресурс с `populate_existing=True` и повторно проверяют существование,
    членство, активность пользователя и право. `effective_workspace_role`/`resolve_workspace_access`/
    `require_resource_workspace`/`authorize_workspace_actor` обновляют Workspace/User из БД, чтобы не
    использовать stale ORM после `fresh_transaction`. Исключения: auth login/logout/logout-all/change-password/
    sessions (уровень аккаунта/сессии, не workspace membership); register создаёт аккаунт/сессию, а
    одноразовое принятие бесхозных workspace делает после `instance_state` claim под workspace lock каждого
    workspace с повторной проверкой отсутствия участников; `POST /workspaces` (новая работа, отзывать нечего),
    read-only GET и AI без save/apply; `GET /auth/me` обновляет только `last_seen_at`.
    Worker перед prepare/claim и каждым task claim, после fetch и в ветке persist-ошибки; планировщик перед
    перепроверкой/отключением/claim/обновлением ошибки; AI save/apply после ответа провайдера — все берут
    этот workspace lock до перечитывания `created_by_user_id` (активный пользователь + право записи) и
    держат его до commit. При отзыве, закоммиченном первым, фоновая/API операция видит новую роль и не пишет
    пользовательские данные: отозванный job → `failed` + событие `job_authorization_revoked` и удаление
    резервации без страниц/снимков, расписание → `disabled` без нового job, AI → `403` без note/рёбер,
    заметки/коллекции/состояние job/расписание не меняются; при persistence-first отзыв ждёт commit. Legacy
    null-инициатор допустим только в workspace без участников или с активным writer.
    Первый зарегистрированный пользователь однократно принимает бесхозные workspace 0.2.x (включая demo)
    через `instance_state`; последующие — только по приглашению. История и старые данные сохраняются,
    `downgrade 0004` удаляет только auth-таблицы/поля инициаторов.

## Правила фронтенда

- Состояние — в `AtlasContext`; компоненты не делают fetch напрямую, кроме `SearchBox` (поиск/веб-поиск) и
  `CrawlCard` (ленивая загрузка журнала прошлого обхода) — там это локально и уместно. История снимков,
  расписание, сравнение и очередь проверки ходят в API через методы контекста (`fetchNodeHistory`,
  `fetchSnapshot`, `fetchSchedule`, `runComparison`, `fetchReviewQueue`, `submitReviewBatch`); детали/история/
  изменение связи (`edgeDetail`/`edgeReviewHistory`/`updateEdge`) всегда передают `workspace_id` (локально из
  маршрута, глобально из выбранной `GraphEdge.workspace_id`) и сбрасываются при смене scope.
- Аутентификация (0.3.0): `App.tsx` до подтверждения `/api/auth/me` показывает загрузку, затем `AuthScreen`
  (вход/регистрация) или приложение. `api/client.ts` передаёт `credentials: 'include'`, добавляет
  `X-CSRF-Token` из памяти на небезопасные методы, при 401 на защищённом запросе вызывает обработчик контекста;
  токен не хранится в localStorage. `AtlasContext` хранит `user/authLoading/authNotice/registrationEnabled`,
  методы `login/registerUser/logout/logoutAll/changePassword`, роли (`workspaceRole`, `canWrite`, `canAdmin`,
  `canDeleteWorkspace`); `logout`/`logoutAll` возвращают `LogoutResult` (`server_revoked`/`session_expired`/
  `failed`): только подтверждённый серверный `204` или общий `401`-обработчик истёкшей сессии очищают все данные,
  refs, sequence-счётчики, `authNotice` и `atlas.lastWorkspace`; при сетевой ошибке/`403` CSRF/`5xx` локальный
  вход и данные сохраняются, показывается честная ошибка и доступен повтор. `AccountDialog` показывает
  pending/disabled/`aria-busy`, ошибку `role=alert` и кнопку повтора для выхода и выхода на всех устройствах;
  `TopBar` показывает pending и error toast. Эффекты данных зависят от `activeUserId`. `AccountDialog` также
  меняет пароль; UI скрывает удаление/обходы для viewer/не-owner, но серверная проверка всегда обязательна.
- Вкладки левой панели 0.2.0: «Исследования» (обход + расписание + повтор с параметрами), «Слои»
  (фильтры + доступный список того, что нарисовано на карте), «Проверка» (очередь, фильтры, пакетные
  действия), «Сравнение» (два обхода, группы различий, наложение на карту), «Журнал». На узких экранах
  вкладки переносятся на вторую строку.
- Режим карты определяется URL: `/` — глобальный атлас, `/w/:workspaceId` — локальное исследование.
- Sigma v4: декларативные `styles` и `primitives` (`sigma/rendering`), не CSS-подмена цветов канваса. Палитра
  канваса в `GRAPH_PALETTES` (`lib/labels.ts`) должна совпадать с CSS-переменными в `styles/tokens.css`.
- Модель графа (`lib/graphModel.ts`): ForceAtlas2 запускается один раз на «лист» (scope); дальше позиции
  кэшируются, новые узлы ставятся рядом с соседями/центром масс — карта не «прыгает» при фильтрации и
  обновлениях. Ключ ребра: `${from}→${to}::${type}` (см. также `lib/keys.ts`).
- Кластеры (`cluster:<domain>`, `community:N`, `leaves:<parent>`) — только агрегат представления; в БД их
  нет. Клик по кластеру открывает `ClusterDossier`, не `NodeDossier`. `MapViewBar` управляет режимом карты,
  поисковой подсветкой (`mapHighlight`) и наложением сравнения; статусы сравнения и степень окрашиваются в
  `buildAtlasGraph`, палитры `GRAPH_PALETTES` синхронизированы с `--graph-*` в `tokens.css`.
- Токены и стили — в `styles/*.css`; не хардкодить цвета в компонентах без необходимости. Новые UI-элементы
  должны иметь состояния hover/focus-visible/disabled, работать в дневной и ночной темах, на 390px и с
  клавиатуры. См. [DESIGN.md](DESIGN.md).
- Доступность: у интерактивных элементов есть доступные имена; канвас дублируется списком объектов во
  вкладке «Слои» (именно `mapGraph`, включая агрегаты и наложение сравнения); модальные слои и шторки на
  узких экранах закрываются по `Esc` с возвратом фокуса на триггер, удерживают `Tab` внутри (focus-trap);
  новые контролы имеют hover/focus-visible/disabled и работают в обеих темах. `npm run a11y` (axe-core
  через Chrome CDP) проверяет 1440/1024/390, системный диалог, переполнение по горизонтали и консоль; в
  jsdom-тестах axe запускается без `color-contrast` (контраст проверяется в реальном браузере).

## Правила бэкенда

- Все запросы к БД асинхронные (`AsyncSession`). Для SQLite-специфичных вещей — проверка `is_sqlite`.
- Схема БД меняется только через новую миграцию Alembic (`alembic revision --autogenerate` после правки
  моделей; проверьте сгенерированный файл). Не редактируйте применённые миграции `0001` и `0002`.
- Изоляция исследований: `Page` имеет PK `(workspace_id, node_id)`; глобальный `Node` — только идентичность;
  локальные `title/description/source_id/meta/confidence/verification_status` — в `WorkspaceNode`/`Page`.
  Любой новый локальный запрос/сериализация обязаны фильтроваться по `workspace_id`; глобальные ответы не
  должны использовать локальный контекст. Легаси-таблицы (`legacy_pages`, `legacy_node_snapshots`) в API не
  отдаются.
- Ошибки валидации Pydantic переводятся в понятные русские сообщения в `main.py`.
- Аутентификация/авторизация (0.3.0): новые маршруты обязаны объявлять `CurrentUserDep`/`AuthDep` (кроме
  публичного health/auth) и проверять workspace через `services/authz.py`; не добавляйте ручных обходов
  `workspace_members`/demo-правил. Не возвращайте пароли/хеши/токены/CSRF в ответах и логах; для новых
  auth-действий используйте `RateLimiter` и безопасные русские сообщения. При изменении моделей обновляйте
  `alembic check`, `tests/test_migration_0005.py` и `SECURITY.md`/`DATA_MODEL.md`.
- `DATE`/`DateTime`: в БД — naive UTC, в API — ISO-строка с `Z` (`iso_utc`).
- Долгие операции не блокируют event loop: сеть и парсинг — асинхронно/в потоке; тяжёлый парсинг — см.
  `parser.py`.
- SQLite-прагмы: `foreign_keys=ON`, `busy_timeout=30000`, `temp_store=MEMORY` на каждое соединение;
  `journal_mode=WAL` выставляется один раз в `init_database`. Не возвращайте `PRAGMA journal_mode=WAL` в
  per-connection listener и не убирайте `temp_store=MEMORY` без причины (см. CHANGELOG 0.1.0).

## Тесты

- Любая правка логики сопровождается тестом (pytest для backend, Vitest для frontend).
- Внешняя сеть в тестах запрещена: `SafeFetcher` принимает `resolver`/`transport`, AI — `transport`,
  `httpx.MockTransport`. Для UI-тестов API подменяется через `vi.stubGlobal('fetch', ...)`, а `GraphCanvas`
  мокается (jsdom без WebGL).
- Перед завершением задачи прогоните: `pytest`, `ruff check`, `bandit`, `npm run typecheck`, `npm run test`,
  `npm run build`. Не заявляйте, что проверка пройдена, если она не запускалась.
- Тесты изоляции и миграции: `tests/test_workspace_isolation.py`, `tests/test_migration_0002.py`,
  `tests/test_migration_0003.py`. При изменении моделей/миграций проверяйте `alembic upgrade head`,
  `alembic check`, `downgrade 0001` и повторный `upgrade head` на временной SQLite-базе; не редактируйте
  `0001_initial_schema.py` и `0002_workspace_isolated_pages.py` (новые изменения — только новой миграцией).
- 0.2.0-тесты: `tests/test_reliability_features.py` (снимки/304/404/410/403/429/5xx/timeout/robots, сравнение,
  повтор, расписания и гонка due-тиков, review queue/батч/аудит/демо, health/heartbeat, логи) и
  `tests/test_infra_integration.py` (реальные PostgreSQL 17 и Redis 8 при `TEST_DATABASE_URL`/`TEST_REDIS_URL`;
  иначе skip). 0.2.1-тесты: `test_secret_sanitization.py`, `test_leases_and_state.py`,
  `test_queue_reliability.py`, `test_reservations.py`, `test_scheduler_hardening.py`,
  `test_snapshot_workspace_isolation.py`, `test_migration_0004.py`, плюс PG/Redis проверки в
  `test_infra_integration.py`. 0.2.2-тесты: `test_edge_workspace_isolation.py` (edge detail/history/PATCH,
  legacy NULL, global graph, batch/demo), регрессия resume-in-flight в `test_leases_and_state.py` и frontend
  `src/api/client.test.ts`. 0.3.0-тесты: `test_auth.py` (Argon2id, cookie flags, CSRF, logout/смена пароля/
  отзыв/expire, rate limit, uniform login, отсутствие секретов в логах), `test_membership_roles.py`
  (owner/admin/member/viewer, последний owner, demo read-only/сброс, конкурентные owner-операции SQLite),
  `test_multi_user_isolation.py` (A/B на всех маршрутах и id-only, attach, global scope, NULL legacy,
  коллекции/экспорт), `test_authz_background.py` и Redis-тест в `test_infra_integration.py` (revalidation
  worker/scheduler, отзыв во время fetch/validate_target, детерминированные lock-race тесты prepare/claim,
  final persistence, scheduler claim и AI analyze/relations через события/отдельную DB-сессию; проверка
  повторного `403` при отзыве во время `validate_target` для создания обхода; реальный PostgreSQL-тест
  конкурентных owner-операций и сериализации фоновых записей с membership lock),
  `test_api_write_locking.py` + `api_write_race.py` (notes update/delete, collection delete, item add/remove,
  crawl pause/resume/cancel, schedule delete — revocation-first и mutation-first через события/отдельные DB
  сессии; release lock после exception; stale ORM activity/workspace refresh; scheduler vs schedule delete;
  run-now vs delete с rollback), `test_migration_0005.py`, обновлённые `test_security_headers.py`
  (CORS/credentials/no-store/валидатор CORS), `test_ai.py` (revalidation после ответа провайдера и lock-race
  analyze/relations). В `test_infra_integration.py` добавлен PostgreSQL-тест всех девяти API write-сценариев
  (оба порядка) и release lock после exception. Frontend: `Auth.test.tsx` (logout/logout-all success,
  network/CSRF/5xx error, retry, expired 401, pending states, axe) / `client.test.ts`. Существующие тесты
  переведены на авто-аутентифицированный fixture с CSRF; добавлен `running_unsigned_client` для негативных
  проверок.
  CI: `.github/workflows/ci.yml` (backend 3.12/3.13 с сервисами Postgres/Redis, Alembic downgrade
  0004/0003/0002, frontend, smoke с auth load_check.py и a11y-audit.mjs, docker compose с проверкой
  Redis volatile-lru/AOF и рестарта Redis).
  0.3.1-тесты: `test_ai.py` (провенанс цитат focus/candidate page text, сырое `Page.description`, ручное
  описание при существующей `Page`/`Page.description=None` отклоняется, `WorkspaceNode.description` с
  явным `source_id` без `Page` допустимо, `Source` без явной ссылки/чужой workspace недостаточен,
  workspace isolation, цитата в обоих источниках, выдуманная цитата, dry-run/apply провенанс, дедупликация
  повторного apply), `test_units.py` (429 `robots_http_429`, короткий TTL, ограниченный `Retry-After`,
  восстановление) и `test_crawler.py` (429 fail-closed без fetch страницы, `pages_removed=0`, восстановление
  после TTL).

## Особенности локальной среды (Windows)

- `%TEMP%` в песочнице может быть недоступен для записи: `tempfile` и SQLite уходят в текущий каталог. Поэтому
  в `.gitignore` и `.dockerignore` добавлены `pytest-of-*`, `*.db*`, `backend/.cache`; SQLite использует
  `temp_store=MEMORY`. Не коммитьте `backend/data/`, `pytest-of-winme/`, `.ruff_cache/`, `frontend/dist/`,
  `node_modules/`.
- `pip_audit` требует `--cache-dir .cache\pip-audit`.
- `jsdom` закреплён на `29.1.1`: он требует Node ≥ 22.13 (в среде Node 22.14), тогда как `jsdom@31` требует
  Node ≥ 22.22; более старые `jsdom` (≤ 27) тянут уязвимый `parse5` по данным `npm audit`.
- В PowerShell кириллица в `Get-Content`/выводе может выглядеть искажённой из-за консоли; файлы в UTF-8.
  Для скриптов задавайте `$env:PYTHONIOENCODING="utf-8"; $env:PYTHONUTF8="1"`.
- Git: если проект лежит внутри родительского репозитория с посторонними файлами — **не делайте** в нём
  `git add .`, `git reset`, `git checkout` и коммиты. Работайте только внутри каталога `ATLAS/`.

## Как добавить функциональность (кратко)

- **Новый API-маршрут:** `app/api/<domain>.py` → подключить роутер в `main.py` → Pydantic-схема в
  `schemas.py` → функция-клиент и тип в `frontend/src/api/` → тест API.
- **Новый тип узла/связи:** `enums.py` → `EDGE_STYLE_BY_TYPE`/`REAL_LINK_TYPES` (если связь) →
  `frontend/src/api/types.ts` → `lib/labels.ts` (`NODE_TYPE_LABELS`/`EDGE_TYPE_LABELS`, стили, цвета) →
  миграция не нужна (строковые enum-поля) → тесты.
- **Изменение дизайна:** сначала [DESIGN.md](DESIGN.md) (токены и правила), затем `styles/tokens.css` и
  компоненты; проверьте обе темы и три контрольные ширины (1440, 1024, 390).
