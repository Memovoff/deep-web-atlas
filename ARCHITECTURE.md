# Архитектура DEEP WEB ATLAS

Версия: `0.1.0-mvp`. Стиль — **модульный монолит**: один backend-процесс (API + сервисы) и один frontend
(SPA), с возможностью вынести обработчик обхода в отдельный процесс через Redis-очередь. Микросервисы не
используются: для локального исследовательского инструмента их эксплуатационная цена выше пользы.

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
│                                                                                          │
│ services: crawler ──► network (SafeFetcher) ──► robots ──► parser (selectolax/trafilatura)│
│           graph (ensure_*, провенанс)   search (граф + brave/tavily)   ai (OpenAI-compat) │
│           demo (синтетический набор)    export (JSON/MD)               redis_bridge      │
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
  предупреждение в лог и работа без кэша).
- **Режим Compose:** PostgreSQL (`postgres:17-alpine`), Redis (`redis:8-alpine`), контейнер `app`
  (API + статика SPA, миграции Alembic в entrypoint), контейнер `worker` (`python -m app.worker`).
  API ставит `job_id` в список Redis, воркер забирает и запускает тот же `CrawlManager`.

## 2. Backend

### 2.1 Точка сборки и жизненный цикл

`app/main.py::create_app(settings=None, *, fetcher=None, ai_transport=None, frontend_dist=None, redis_bridge=None)`

- Создаёт async engine и фабрику сессий (`app/db.py`).
- `lifespan`: при `AUTO_CREATE_TABLES=true` создаёт схему (`init_database`), при `DEMO_AUTO_SEED=true` и
  пустой БД сеет демо-набор; подключает `RedisBridge`; создаёт `CrawlManager`; в Redis-режиме не запускает
  inline-воркер; иначе «подбирает» прерванные задания (`recover_interrupted_jobs`). При завершении —
  `manager.shutdown()`, закрытие Redis и engine.
- CORS для локального Vite (`CORS_ORIGINS`, по умолчанию `localhost:5173`, `127.0.0.1:5173`).
- Обработчики ошибок: `RequestValidationError` → 422 с русским `detail` и списком `errors`;
  необработанные исключения → 500 с общим сообщением и логом.
- Раздача SPA: `frontend/dist` (`index.html` + `assets/*`), fallback на `index.html` для клиентских
  маршрутов `/w/:id`; пути вне `dist` отклоняются. `/api/*` не перехватываются.
- Роутеры: `system` (`/api/health`, `/api/system`), `workspaces` (+ notes, collections, manual nodes/edges,
  export, `/api/demo/seed`), `crawl`, `graph`, `search`, `ai`.

### 2.2 Конфигурация (`app/config.py`)

`Settings` (pydantic-settings, читает окружение и `.env` / `../.env`). Ключевые группы: приложение,
БД (`DATABASE_URL`, `AUTO_CREATE_TABLES`, `DEMO_AUTO_SEED`), краулер (UA, таймаут 15 с, лимит ответа 1,5 МБ,
robots ≤ 256 КБ, редиректы ≤ 5, ссылок на страницу ≤ 60, задержка 750 мс, TTL robots 1 ч, глобальная
параллельность 2), лимиты запуска (глубина ≤ 3, страниц ≤ 50, на домен ≤ 20), лимиты графа (узлов 600,
связей 1200), Redis (`CRAWLER_MODE`, `REDIS_URL`, TTL кэша поиска), опциональные поиск и AI.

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

### 2.4 Модель данных

Подробно — [DATA_MODEL.md](DATA_MODEL.md). Кратко: 12 таблиц; узлы глобальные (`nodes.canonical_key`
уникален), членство в исследовании — `workspace_nodes`, связи (`edges`) и источники (`sources`) привязаны к
рабочей области; `pages` — извлечённое содержимое страницы (1:1 с узлом-страницей); задания обхода —
`crawl_jobs` / `crawl_tasks` / `crawl_events`; заметки и коллекции — внутри рабочей области.

### 2.5 Сервис графа (`app/services/graph.py`)

- `ensure_node` / `ensure_edge` / `ensure_workspace_node` / `ensure_source` — идемпотентные upsert-примитивы
  с `SAVEPOINT` и обработкой `IntegrityError` (гонки при параллельных задачах).
- `edge_style(type)` → `link | structural | semantic | hypothesis`; `REAL_LINK_TYPES = {LINKS_TO}`.
- `node_public`, `edge_public` — единые представления для API (включая `is_real_link`, `is_demo`, `style`).
- `link_page_to_domain` создаёт узел `DOMAIN` и структурную связь `PAGE → DOMAIN` типа `SAME_DOMAIN`.
- `workspace_stats` — агрегаты для списка исследований.

### 2.6 Краулер (`app/services/crawler.py`)

`CrawlManager` — менеджер заданий (один на процесс): `start(job_id)`, `pause`, `cancel`, `trigger` (для
воркера), `shutdown`.

**Постановка (`POST /api/workspaces/{id}/crawl`):** проверка прав/демо, лимитов глубины/страниц/домена/задержки
(250–10 000 мс), отсутствия активного задания в этой рабочей области, `manager.validate_target(url)`
(нормализация + DNS-проверка публичности). Создаются `CrawlJob` и корневая `CrawlTask` (depth 0);
`workspace.seed_url` обновляется. `manager.dispatch(job_id)`:
- в Redis-режиме при доступном Redis — `LPUSH atlas:crawl:queue <job_id>` (обработает `app.worker`);
- иначе — inline `asyncio.create_task(self._run_job(...))`.

**Цикл `_run_job`:**
1. `_prepare_worker`: вернуть `running`-задачи в `queued` (после рестарта), перевести job в `running`, событие
   `job_started`.
2. `_claim_next`: проверка статуса (pause/cancel), лимита `max_pages`, выбор следующей `queued`-задачи по
   `(depth, discovered_at, id)`, перевод в `running`. Если задач нет — `_complete_job`.
3. `_fetch_page`: robots → задержка (`request_delay_ms` или `Crawl-delay`, если > 15 с — пропуск) → троттлинг
   по хосту → `SafeFetcher.fetch` → проверка HTTP 2xx → `parse_html`. Ошибки классифицируются в
   `skipped` / `error` с кодом и сообщением.
4. `_apply_outcome`: одна транзакция на страницу — дедупликация (нормализованный URL как `canonical_key`;
   для страниц ≥ 30 слов — сравнение `content_hash` с загруженными страницами этой рабочей области;
   дубликат не плодит связи и не расширяет очередь), upsert узла `PAGE`, `Page`, `Source` (`kind=crawl`),
   членство `seed`/`discovered`,
   `SAME_DOMAIN` к домену, обработка ссылок (`_store_links`: узлы-цели `PAGE` с `crawled=false`, связи
   `LINKS_TO` с `anchor`/`is_external`, `SAME_DOMAIN` для домена цели, постановка новых задач с учётом
   `follow_external`, `max_depth`, `max_pages_per_domain`, лимита очереди `max(max_pages*2, 10)` и
   уникальности `(job_id, url_hash)`), инкремент счётчиков, событие `page_fetched`, `_maybe_complete`.
5. `_complete_job`: статус `completed`, оставшиеся `queued`-задачи → `skipped` (`budget_exhausted` или
   `queue_empty`), событие `job_completed`. `running`-задачи не трогаются (страница уже обработана).
6. При исключении в `_apply_outcome` задача помечается `error` с кодом `persist_error`, инкрементируется
   `pages_failed`, пишется событие `persist_error`; задание продолжает работу.

**Пауза/продолжение/отмена:** `pause` (API меняет статус и событие, inline-контрол снимает `resume_event`);
`resume` (только из `paused`; в Redis-режиме повторно ставит job_id в очередь, если воркер не держит контроль);
`cancel` (статус `cancelled`, `queued`/`running`-задачи → `skipped` с `cancelled_by_user`, контрол отменяется).
При старте API/воркера `recover_interrupted_jobs` помечает зависшие `running`-задачи и (в inline-режиме)
задания как `paused`, чтобы пользователь мог явно продолжить.

**Восстановление после сбоя:** состояние задания и задач хранится в БД; в Redis-режиме после перезапуска
воркера `queued`-задачи остаются в очереди и будут взяты при повторном запуске (job_id в Redis-списке
идемпотентен: `trigger` перезапускает незавершённое задание).

### 2.7 Сетевой слой (`app/services/network.py`)

`SafeFetcher` — единственный путь краулера во внешнюю сеть. См. [SECURITY.md](SECURITY.md):
- `resolve_public(host, port)` — резолвинг через `loop.getaddrinfo` с таймаутом 5 с; отклонение localhost и
  служебных суффиксов; для IP-литералов — проверка без DNS; fail-closed при любом непубличном адресе среди
  ответов (включая IPv4-mapped IPv6 и metadata-диапазоны).
- `fetch`: нормализация URL, ручной обход редиректов (до 5) с повторной проверкой каждого URL; подключение к
  IP-литералу с заголовком `Host` и TLS SNI исходного хоста; `trust_env=False`, отключён keep-alive;
  лимит размера тела; допустимые `Content-Type` только HTML/XHTML (для robots — text/plain и др.);
  ошибки классифицируются в `FetchError` с кодом.
- `RobotsCache` (`services/robots.py`): загрузка `/robots.txt` через `SafeFetcher` с TTL 1 ч, парсер правил
  (User-agent, Allow/Disallow, Crawl-delay, wildcards `*`/`$`), выбор группы по токену продукта
  `DeepWebAtlasBot`, fallback на `*`; правила без группы `*` не разрешают обход (RFC 9309); 401/403/5xx и
  сетевые ошибки → запрет (fail-closed), 404 → разрешено. Временные сбои (`timeout`, `network_error`, HTTP 5xx)
  кэшируются кратко — 15 с (`TRANSIENT_ROBOTS_TTL_S`), чтобы повторный обход после сетевого сбоя не блокировался
  на весь час; в событии обхода такие случаи помечаются кодом `robots_unreachable` и понятным сообщением.

### 2.8 Парсер (`app/services/parser.py`)

`parse_html(html, url, max_links=60)` → `ParsedPage(title, description, language, canonical_url, excerpt,
word_count, links, meta)`. Извлечение: selectolax (Lexbor) для `<title>`, meta description, canonical,
`lang`, `hreflang`, `author`, `site_name`, якорей; Trafilatura — основной текст/описание; fallback — текст из
`<body>` без скриптов/стилей. Ссылки: только `http/https`, нормализуются, относительные разрешаются,
отбрасываются `javascript:`/`mailto:`/фрагменты, дедупликация по URL, ограничение `max_links`, флаг
`is_external` по сайту. HTML не исполняется и не передаётся в LLM как инструкции.

### 2.9 Поиск (`app/api/search.py`, `services/search.py`)

- `GET /api/search?q=&mode=global|local&workspace_id=&types=&limit=` — поиск по **сохранённому** графу:
  Unicode-токенизация (casefold), скоринг по вхождению в title/description/url, фильтр по типу, в local —
  только узлы рабочей области, в global — без демо. Возвращает `results`, `count`, `notice`.
- `GET /api/search/web?q=&limit=` — прокси к провайдеру (`brave` или `tavily`) как **подсказки** для стартовых
  URL. Результаты не добавляются в граф. При наличии Redis кэшируются по ключу
  `atlas:cache:websearch:<provider>:<limit>:<query.casefold()>` c TTL `SEARCH_CACHE_TTL_S` (300 с).
  Без ключа — `configured=false` и пояснение (HTTP 200).

### 2.10 AI (`app/services/ai.py`, `api/ai.py`)

`AIService(settings, transport=None)` — провайдер-агностичный клиент OpenAI-совместимого
`POST {AI_BASE_URL}/chat/completions` (JSON-ответ, temperature 0.2, ограничение токенов; транспорт можно
подменить в тестах). Без настроенного ключа/модели — `AINotConfigured` → HTTP 503 с пояснением; UI при этом
показывает выключенный блок.

- `POST /api/ai/analyze` (`workspace_id`, `node_id`, `save_note`): загружает узел и текст страницы (до 6000
  символов), просит строгий JSON `{summary, key_points, topics, hypotheses}`; валидирует Pydantic-схемой,
  вырезает URL, которых нет в исходном тексте (`_remove_unknown_urls`), обрезает списки; при `save_note=true`
  сохраняет черновик как `Note` (запрещено для демо-набора — 409). Возвращает `disclaimer`.
- `POST /api/ai/relations` (`apply`): передаёт модели выбранный узел и до 20 кандидатов из той же рабочей
  области; модель возвращает `suggestions` с `candidate_index`, `relation_type` (без `LINKS_TO`),
  `rationale`, `evidence_quote`, `confidence`. Сервер принимает только кандидатов из списка, проверяет, что
  цитата (нормализованные пробелы, ≥ 8 символов) дословно входит в текст выбранного узла или описание
  кандидата, отбрасывает дубли и всё сверх 5 предложений; `rejected_count` возвращается. При `apply=true`
  (запрещено в демо — 409) создаёт/переиспользует связи `HYPOTHESIS` с `detection_method="ai_analysis"`,
  `confidence` в диапазоне 0.05–0.45, `meta={ai_rationale, ai_evidence_quote, ai_suggested_type,
  requires_verification: true}`.

### 2.11 Демо-набор (`app/services/demo.py`)

Детерминированный синтетический граф: `DEMO_WORKSPACE_ID = "demo-atlas-workspace"`, 5 доменов `.example`
(`demo-searx.example`, `demo-eco.example`, `demo-archive.example`, `demo-community.example`, `demo-lab.example`),
21 узел всех 8 типов и 35 связей всех 8 типов, 6 источников, 1 заметка, коллекция; `is_demo=True` у рабочей
области и узлов/связей, `meta.demo=True`. Создаётся при первом запуске на пустой БД (`DEMO_AUTO_SEED=true`)
или по `POST /api/demo/seed`.
Все мутации (кроме удаления рабочей области) → 409. Глобальный граф и глобальный поиск демо исключают.

### 2.12 Экспорт (`app/services/export.py`)

`build_export(session, workspace_id)` — JSON со словарём `meta` (включая `coverage_statement`,
`disclaimer`), `workspace`, `nodes`, `edges` (с `is_demo`, провенансом), `sources`, `notes`, `collections`.
`export_to_markdown` — читаемый отчёт с разделами и таблицами. `GET /api/workspaces/{id}/export?format=json|markdown`.

### 2.13 API (сводка)

| Метод | Путь | Назначение |
| --- | --- | --- |
| GET | `/api/health`, `/api/system` | Здоровье, конфигурация, лимиты, границы данных (без секретов) |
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
| GET | `/api/graph` | Граф: `mode`, `workspace_id`, `node_types`, `edge_types`, `q`, `group`, `include_rejected`, `limit` |
| GET/PATCH | `/api/nodes/{id}`, `/api/edges/{id}` | Досье узла/связи, смена статуса проверки (история в `meta.verification_history`) |
| GET | `/api/search`, `/api/search/web` | Поиск по графу и опциональные веб-подсказки |
| GET/POST | `/api/ai/status`, `/api/ai/analyze`, `/api/ai/relations` | AI (опционально) |

`GET /api/graph` объединяет связи с одинаковыми `(from, to, type)` в одну запись с `evidence_count`,
`edge_ids`, `evidence[]`, выбирая лучший статус/уверенность; при `group=true` узлы `PAGE`/`WEBSITE`/`DOMAIN`
сворачиваются в `cluster:<domain>` (мета: `members` до 40, `members_total`, `type_counts`, `internal_edges`).
Лимиты: узлов до 600, связей до 1200 (`GRAPH_MAX_NODES/EDGES`); при превышении — `truncated_*` и предупреждение.

## 3. Frontend

### 3.1 Маршрутизация и состояние

- `react-router-dom`: `/` — глобальный атлас, `/w/:workspaceId` — локальное исследование. Режим выводится из
  `location.pathname` в `AtlasProvider`.
- `AtlasContext` (`state/AtlasContext.tsx`) хранит: системную информацию, список исследований, текущий граф
  (запрос при изменении режима/фильтров/версии), фильтры (`nodeTypes`, `edgeStyles`, `q`, `includeRejected`),
  `groupByDomain`, выбранный объект и историю переходов (до 30), детали узла/связи, состояние панелей и
  вкладок, тему, тосты, обходы (активное задание + polling раз в секунду), заметки, коллекции, префилл URL
  обхода из веб-поиска. Мутации вызывают API и обновляют граф/детали/список исследований.
- `viewRef` (`lib/viewApi.ts`) — императивный мост к камере Sigma (`zoomIn/zoomOut/fit/focusNode/focusPair`),
  который заполняет `GraphCanvas`.

### 3.2 Граф (`lib/graphModel.ts`, `components/GraphCanvas.tsx`)

- `buildAtlasGraph({data, theme, positions})`: Graphology directed multigraph с ключами рёбер
  `from→to::type`; атрибуты узлов (координаты, размер по типу и степени, цвет, подпись, `labelMode: auto`,
  форма: круг или квадрат для `CLUSTER`), рёбер (`color`, `size` с бонусом за число подтверждений,
  `dashSize`/`gapSize`, `head: arrow`, `edgeStyle`).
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
- **Фокус:** reducer'ы Sigma читают `selectionFocusRef` (выбранный узел/кластер и его соседи; выбранное ребро и
  его концы). При `focusMode=true` остальные узлы приглушаются (opacity 0.14, подписи скрыты), рёбра — 0.07;
  выбранные объекты поднимаются по `zIndex`. При `focusMode=false` выбранное просто подсвечивается.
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
  историей, список исследований, создание нового), `Слои` (сводка листа, фильтры типов/стилей, группировка,
  показ отклонённых, сброс, доступный список объектов, ручное добавление объекта), `Журнал` (заметки и
  коллекции).
- `MapPlate`: картуш (лист, название, счётчики, бейджи «демо-набор»/«группы по доменам», свежесть обхода),
  чипы активного фильтра, `GraphCanvas` с контролами масштаба/фокуса, состояния загрузки/пустоты/ошибки,
  «Исследование не найдено», водяной знак-компас.
- `RightPanel` + `dossier/*`: `DossierEmpty` (инструкция «Как читать связи», легенда типов, сводка листа,
  дисклеймер демо), `NodeDossier` (мета, страница и выдержка, связи по стилям, ручное добавление смысловой
  связи, заметки, коллекции, `AiSection`), `EdgeDossier` (провенанс и все подтверждения, статус-кнопки
  проверки, история), `ClusterDossier` (состав группы, разворачивание), скелетон загрузки и состояние ошибки.
- `BottomBar`: статус и свежесть листа, легенда-фильтр по стилям (клик = оставить выбранные стили),
  «Весь лист», «Группы доменов», «О системе» (`SystemDialog`: границы данных, среда, БД, параметры обхода,
  лимиты, состояние AI/поиска, демо).
- `Toasts`: информационные/успешные/ошибочные уведомления, автоскрытие, `aria-live`.
- `PanelRail`: вертикальные вкладки-ярлыки для повторного открытия свёрнутых панелей на десктопе.

### 3.4 Стили и адаптивность

`styles/tokens.css` — CSS-переменные дня/ночи; `base.css`, `controls.css`, `layout.css`, `panels.css`,
`dossier.css`, `graph.css`. Брейкпоинты: `≥1240px` — три колонки; `<1240px` — панели превращаются в
абсолютные шторки с затемнением, открыта максимум одна; `<900px` — легенда нижней строки скрыта (доступна в
«Слоях» и пустом досье), подписи кнопок скрываются; `<820px` — шапка в три ряда (бренд/действия,
переключатель режима, поиск). Подробности и скриншоты — в [DESIGN.md](DESIGN.md).

## 4. Инфраструктура

- **Dockerfile:** multi-stage. `node:22-alpine` собирает `frontend/dist`; `python:3.13-slim` ставит
  зависимости, обновляет pip до ≥ 26.2, копирует backend, собранный dist и `docker/entrypoint.sh`, создаёт
  непривилегированного пользователя `atlas`. Внешний `CMD` — uvicorn; воркер переопределяет команду.
- **docker/entrypoint.sh:** при `RUN_MIGRATIONS=true` выполняет `alembic -c alembic.ini upgrade head`, затем
  `exec "$@"`.
- **docker-compose.yml:** `postgres` (17-alpine, healthcheck, volume), `redis` (8-alpine, AOF, maxmemory
  128mb, healthcheck), `app` (ожидает healthy postgres/redis, миграции, healthcheck `/api/health`),
  `worker` (ожидает `app` healthy; `CRAWLER_MODE=redis`, `AUTO_CREATE_TABLES=false`). Общие переменные —
  через YAML-якорь `&backend-env`.
- **Локальный запуск** не требует Docker и Redis; Redis-режим проверяется юнит-тестами с моками и требует
  проверки на машине с Docker.

## 5. Ключевые решения и компромиссы

| Решение | Почему | Компромисс |
| --- | --- | --- |
| SQLite по умолчанию локально, PostgreSQL в Compose | запуск одной командой без сервисов; при этом граф-БД с самого начала | SQLite требует прагм и аккуратности с параллельными записями; покрыто тестами |
| Inline-обход локально, Redis + воркер в Compose | нет обязательного Redis для первого запуска | в Redis-режиме нужен запущенный воркер; при недоступности Redis API откатывается в inline и сообщает об этом в `/api/system` |
| Связи и источники привязаны к рабочей области, узлы общие | переиспользование сущностей между исследованиями без смешения доказательств | досье узла в глобальном режиме показывает связи всех не-демо исследований |
| Провенанс на каждой связи + уникальность по `evidence_url` | нельзя «потерять» основание связи; несколько подтверждений объединяются с сохранением списка | больше строк в `edges`; API-граф выполняет слияние на чтении |
| `LINKS_TO`/`SAME_DOMAIN` только из обхода | реальная гиперссылка должна быть подтверждена HTML-первоисточником | ручное добавление таких связей намеренно недоступно |
| AI только `HYPOTHESIS` с проверкой цитат | защита от галлюцинаций и ложного доверия | AI не «открывает» новые факты и связи, только предлагает |
| Sigma 4 + Graphology | требование стека; декларативные стили и WebGL-производительность | Sigma 4 — молодой мажор; API изучен по типам/докам и проверен в браузере; тесты в jsdom мокают canvas |
| Свой лёгкий `AtlasContext` вместо внешнего state-менеджера | меньше зависимостей, достаточно для одного пользователя | при росте числа экранов возможен рефакторинг на специализированные сторы |
| Кэш раскладки и камеры по scope | карта не «прыгает» при фильтрах/обновлениях | новые узлы размещаются эвристикой, а не полным перерасчётом (осознанный компромисс) |
| Синтетический демо-набор `.example` | безопасно показывает все типы и стили без обхода | демо исключено из глобального атласа и доступно только для чтения |

## 6. Известные ограничения архитектуры

- Нет аутентификации/авторизации и мультипользовательской изоляции — инструмент локальный.
- Локализация только русская; строки не вынесены в i18n-слой.
- В Redis-режиме при рестарте воркера незавершённые `running`-задачи помечаются пропущенными и требуют
  повторного запуска; задание продолжает оставшиеся `queued`-задачи после `trigger`.
- Поиск по графу переносим между SQLite и PostgreSQL: это токенный скоринг в Python по до 3000 последних
  узлов (с фильтрами по рабочей области и типу), а не SQL `tsquery`. GIN-индекс `ix_nodes_fts` создаётся для
  PostgreSQL как задел под полнотекстовый поиск на стороне БД и пока не используется запросами.
- Граф на клиенте ограничен `GRAPH_MAX_NODES/EDGES` (600/1200); большие исследования требуют фильтрации.
- Автотесты фронтенда не запускают реальный WebGL (jsdom): визуальная часть проверялась вручную в Chrome
  (включая headless CDP-сценарии).
