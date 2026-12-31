# История изменений

Формат основан на [Keep a Changelog](https://keepachangelog.com/ru/1.1.0/), версии — по
[Semantic Versioning](https://semver.org/lang/ru/).

## [0.3.1] — 2026-12-31

**Post-Merge Hardening.** Патч после 0.3.0: исправлены провенанс цитат AI-гипотез связей и обработка HTTP 429
при загрузке `robots.txt`. Новых возможностей, миграций и изменений frontend нет; схема остаётся
`0005_security_multiuser_isolation`.

### Исправлено

- **Провенанс AI-цитат.** `suggest_relations` больше не подменяет URL источника цитаты URL выбранного узла и
  проверяет происхождение по фактическому полю. `Page.text_excerpt` и сырое `Page.description` атрибутируются
  `Page.final_url`; fallback `WorkspaceNode.description` через `node_public()` больше не считается описанием
  страницы. `WorkspaceNode.description` допустимо только при отсутствии текущей `Page` и явной ссылке
  `WorkspaceNode.source_id` на workspace-scoped `Source` того же `node_id` с непустым URL (URL =
  `Source.url`). Ручное описание при существующей `Page` (включая сценарий `Page.description = None`), наличие
  `Source` без явной привязки/ссылка на чужой workspace или узел, а также выдуманные/неизвестные цитаты
  отклоняются; `rejected_count` учитывает их. Приоритет при совпадении: focus page text → candidate page
  text → focus `Page.description` → candidate `Page.description` → focus linked description → candidate
  linked description. В dry-run возвращаются `evidence_url_source`, `evidence_source_node_id`,
  `evidence_source_role`, `evidence_source_kind`, `evidence_source_field`, которые также сохраняются в
  `Edge.meta`. Сохранены ограничения: только `HYPOTHESIS`, `detection_method="ai_analysis"`, `confidence`
  0.05–0.45, `requires_verification=true`, событие `created_ai_hypothesis`, запрет `LINKS_TO`/`SAME_DOMAIN`,
  дедупликация повторного apply. Переписан `test_ai_relations_quotes_hypotheses_and_apply` и добавлены
  регрессионные тесты A–H на реальном API-пути: ручные описания focus/candidate при существующей `Page`
  (`Page.description = None`), подтверждённые `Page.description`/`Page.text_excerpt`, явный `Source` без
  `Page`, `Source` без явной ссылки, отсутствие источника, выдуманная цитата, разные URL focus/candidate,
  изоляция описаний/Page/Source между workspace, dry-run/apply провенанс и отсутствие дублей при повторном
  apply; обновлены AI lock/revocation и PostgreSQL-тесты, где описание кандидата имеет проверяемый URL.
- **`robots.txt` HTTP 429.** Ранее 429 попадал в общий 4xx-allow; теперь он fail-closed с reason
  `robots_http_429` и коротким временным deny-кэшем (`TRANSIENT_ROBOTS_TTL_S=15 с`). `Retry-After`
  (delta-seconds или HTTP-date) учитывается безопасно в пределах 1–15 с; некорректное/неположительное
  значение игнорируется. После TTL `robots.txt` запрашивается заново. Crawler сообщает `robots_unreachable`
  с явным «HTTP 429 … fail-closed», не запрашивает страницу, не удаляет существующую `Page` и не увеличивает
  `pages_removed`; восстановление после TTL возвращает `available/current`. 401/403, 5xx, сетевые/таймаут-сбои
  и некорректные правила остаются fail-closed, 404/410 — allow, 200-правила не меняются. Добавлены тесты в
  `test_units.py` (429, TTL, ограниченный `Retry-After`, восстановление) и `test_crawler.py` (fail-closed,
  отсутствие fetch страницы, `pages_removed=0`, восстановление без ложного удаления).

### Изменено

- **Дорожная карта и документация.** `ROADMAP.md` выровнен: `0.3.1 — Post-Merge Hardening`, `0.4.0 — Content
  Intelligence`, `0.5.0 — Knowledge Graph`, `1.0.0 — полноценная исследовательская платформа`; раздел
  «Публикация и совместная работа» перенесён в будущие направления без номера версии. `README.md`,
  `SECURITY.md`, `ARCHITECTURE.md`, `PRODUCT_SPEC.md`, `DATA_MODEL.md`, `AGENTS.md` синхронизированы с
  поведением 0.3.1 и версией; README «О проекте» приведён к смысловому baseline «локальный исследовательский
  атлас публичного веба: управляемый обход, граф связей с провенансом и интерактивная карта».
- **Версия `0.3.1`.** backend `Settings.app_version`/`pyproject.toml`, `.env.example`, frontend
  `package.json`/`package-lock.json`, тестовые ожидания версии; миграций нет.
- **Защита `main` (ручная рекомендация).** Live-проверка GitHub: `main.protected=false`, protection/rulesets
  отсутствуют. В README зафиксирована точная рекомендация Ruleset/Branch Protection с пятью фактическими
  именами CI-проверок (PR-only, up-to-date branch, no force push/delete); настройки GitHub не изменялись.

### Проверено локально (0.3.1)

- Backend: `pytest -q` — **179 passed, 8 skipped** (skip — реальные PostgreSQL/Redis тесты: `TEST_DATABASE_URL`/
  `TEST_REDIS_URL` не заданы, локальный Docker daemon недоступен); `ruff check`, `ruff format --check`, `bandit`,
  `pip-audit` — без замечаний; SQLite Alembic `upgrade head` / `check` / `downgrade 0004` / `upgrade` /
  `check` — PASS (схема `0005`, миграций в 0.3.1 нет); `docker compose config -q` — PASS.
- Frontend: `npm run typecheck`, `vitest` — **61 passed** (6 файлов), `npm run build`, `npm audit --audit-level=high`
  — 0 уязвимостей; UI-код не менялся.
- Smoke (текущее дерево): `load_check.py` — 80 запросов, 0 ошибок, p95 88.79 мс, write-check create/read/delete
  PASS; Chrome CDP axe-аудит под аутентификацией (1440/1024/390 + системный диалог) — 0 нарушений/ошибок консоли.
  Реальные PostgreSQL 17/Redis 8/Docker Compose проверяются в CI workflow после push ветки (локальный Docker
  daemon отсутствует).
- Регрессионные тесты проверены на базовом `main` (`027390c`) с подменёнными тест-файлами: 4 падения (AI
  provenance, два unit-теста `robots_http_429`, crawler-тест 429), на исправлении — PASS. Тесты повторного
  аудита провенанса на предыдущем HEAD ветки (`8131f10`): 2 падения
  (`test_ai_relation_provenance_rejects_unconfirmed_manual_descriptions`,
  `test_ai_relation_provenance_accepts_page_description_and_explicit_source`), на текущем исправлении все
  `test_ai.py` — PASS.

## [0.3.0] — 2026-12-30

**Security & Multi-user Isolation.** Серверная модель `User → Workspace → Project Data`: регистрация/вход/
выход, cookie-сессии с отзывом, Argon2id-пароли, CSRF-защита, rate limit auth-эндпоинтов, роли
`owner`/`admin`/`member`/`viewer` и централизованная проверка доступа для всех API, включая id-only маршруты.
Добавлена миграция `0005_security_multiuser_isolation`; данные 0.2.x сохраняются, первый зарегистрированный
пользователь однократно принимает бесхозные рабочие области, legacy `workspace_id = NULL` остаются
недоступными, а worker/планировщик перепроверяют права инициатора перед выполнением.

### Добавлено

- **Аутентификация и сессии.** `backend/app/api/auth.py`, `services/auth.py`, `services/passwords.py`:
  `POST /api/auth/register|login|logout|logout-all|change-password`, `GET /api/auth/me|sessions`,
  `DELETE /api/auth/sessions/{id}`. Пароли — только Argon2id-хеши (`argon2-cffi==25.1.0`, параметры
  `ARGON2_*`, политика длины 10–128), неизвестный email проверяется dummy-хешем, ошибки входа единообразны.
  Сессионный токен — 48 случайных байт в HttpOnly/SameSite=Lax cookie `atlas_session` (Secure по
  `SESSION_COOKIE_SECURE`), в БД только SHA-256-хеш, `expires_at`/`revoked_at`; logout отзывает сессию,
  logout-all — все, смена пароля отзывает все и ротирует cookie/CSRF. CSRF-заголовок `X-CSRF-Token` обязателен
  для всех небезопасных методов (domain-separated SHA-256 от raw token, constant-time). Rate limiter
  (`429` + `Retry-After`) для register/login/change-password; `ALLOW_REGISTRATION` отключает регистрацию.
- **Роли и авторизация.** `WorkspaceRole` и `services/authz.py`: `owner` (удаление workspace, управление
  владельцами/админами, полный доступ), `admin` (запись, метаданные, управление member/viewer), `member`
  (запись исследовательских данных), `viewer` (чтение/экспорт). Защита последнего владельца (409), demo —
  неявный read-only viewer для всех аутентифицированных, сброс/удаление только owner (409/403). API членства:
  `GET/POST /api/workspaces/{id}/members`, `PATCH/DELETE .../members/{user_id}`. Все рабочие области, заметки,
  коллекции, узлы/связи, обходы, снимки, история, сравнение, review, расписания, экспорт, AI, поиск и
  id-маршруты проверяют членство/роль; не-член получает uniform 404, нехватка права — 403, demo-мутация — 409.
  Глобальный граф/поиск/досье ограничены доступными пользователю не-демо работами; `attach` не позволяет
  привязать чужой угаданный узел; коллекции показывают только узлы своей работы; `/api/system` считает задания
  в доступных работах, `/api/metrics` требует вход; `/api/health` остаётся публичным для healthcheck.
- **UI аутентификации.** `AuthScreen` (вход/регистрация, безопасные ошибки, тема, 390px), `AccountDialog`
  (профиль, смена пароля, выход, выход на всех устройствах), индикатор загрузки сессии и кнопка выхода в
  `TopBar`; `api/client.ts` использует `credentials: 'include'` и CSRF-токен из памяти (не localStorage);
  глобальный обработчик 401 очищает состояние и показывает сообщение об истёкшей сессии. `logout`/`logoutAll`
  возвращают результат (`server_revoked`/`session_expired`/`failed`): локальные данные и CSRF очищаются только
  при подтверждённом ответе сервера или через обработчик истёкшей сессии; при сетевой ошибке, `403` CSRF или
  `5xx` пользователь остаётся в системе, видит честную ошибку и может повторить запрос. `AccountDialog`
  показывает pending/disabled/`aria-busy`, ошибку `role=alert` и кнопку повтора отдельно для выхода и выхода на
  всех устройствах; `TopBar` показывает pending и error toast. Выход/смена пользователя/истёкшая сессия
  сбрасывают граф, досье, заметки, коллекции, задания, фильтры, selection/history, sequence-счётчики и
  `localStorage.atlas.lastWorkspace`. Viewer/не-owner не видят удаление/обходы в UI (сервер всё равно проверяет).
- **Worker/scheduler/AI revalidation и сериализация записи.** `crawl_jobs.created_by_user_id`/
  `crawl_schedules.created_by_user_id` (nullable FK SET NULL) заполняются API; `CrawlManager` перед
  prepare/claim и каждым task claim и `scheduler` перед тиком/claim проверяют активность пользователя, не-demo
  workspace и право записи. Все фоновые проверки и последующая запись (worker prepare/claim/task claim, fetch
  outcome и persist-ошибка; scheduler claim/disable/target-ошибка/job-create-ошибка; AI save/apply) сериализуются
  общей блокировкой строки workspace `lock_workspace_for_authorization` (PostgreSQL `SELECT ... FOR UPDATE`,
  SQLite write transaction; `fresh_transaction=True` закрывает предварительную read-транзакцию) с единым
  порядком workspace → дочерние строки и удержанием до commit. `create_reserved_crawl_job` также берёт
  workspace lock первой и перепроверяет `created_by_user_id` под ней (отзыв во время `validate_target` → `403`
  без job/резервации); `PUT /schedule` после DNS-проверки берёт lock, перепроверяет право и перечитывает
  расписание; `POST /schedule/run-now` перечитывает расписание под lock и откатывает job при параллельном
  удалении расписания (`422`). Все синхронные workspace-scoped write-маршруты (workspace update/delete, demo
  seed/reset, notes create/update/delete, collections create/delete/items, ручные узлы/attach/edges, crawl
  start/rerun/pause/resume/cancel, schedules put/delete/run-now, review batch, edge PATCH, members
  add/update/remove, AI save/apply) используют тот же lock первым; id-only маршруты заметок/коллекций/job
  перезагружают ресурс с `populate_existing=True` после lock и повторно проверяют принадлежность workspace,
  членство, активность пользователя и право. Резолверы `authz` обновляют Workspace/User из БД, чтобы не
  использовать stale ORM после `fresh_transaction`. Одноразовое принятие бесхозных workspace при регистрации
  первого пользователя также берёт workspace lock каждого workspace после атомарного `instance_state` claim.
  Исключения — `login/logout/logout-all/change-password/sessions` (уровень аккаунта/сессий), создание
  новой работы и read-only запросы; `GET /auth/me` обновляет только `last_seen_at`. При отзыве доступа job
  переходит в `failed` с событием `job_authorization_revoked`, задачи — в `skipped`, резервация удаляется;
  расписание отключается (`disabled`, безопасный `last_error`), AI возвращает `403` без записи, заметки,
  коллекции, состояние job и расписание не меняются; при persistence-first отзыв ждёт commit. Legacy-задачи
  без инициатора допускаются только для workspace без участников или с активным writer. Redis хранит только
  job_id; права всегда проверяются по БД.
- **Аудит безопасности и гонок (0.3.0).** Изменения состава/ролей workspace и фоновые записи используют общую
  блокировку строки workspace с повторной проверкой роли актора/инициатора и `owner_count` в той же
  транзакции — одновременные удаление/понижение владельцев не могут оставить workspace без owner, а отзыв прав
  не может разойтись с сохранением результата crawler/scheduler/AI. Экспорт коллекций фильтрует элементы по
  `WorkspaceNode`, `CORS_ORIGINS` отклоняет wildcard/не-HTTP origins. Добавлены детерминированные lock-race
  тесты (события и отдельная DB-сессия, без `sleep`-синхронизации) для claim/persistence crawler, scheduler
  claim, AI analyze/relations и повторной проверки права при создании обхода после `validate_target`; они
  проверяются на pre-fix (`ab616b7` — падают) и на исправлении; добавлен реальный PostgreSQL-тест сериализации
  фоновых записей с membership lock.
- **Финальный API locking hardening.** Закрыты оставшиеся синхронные write-маршруты: `PATCH/DELETE
  /notes/{id}`, `DELETE /collections/{id}`, `POST/DELETE /collections/{id}/items...`, `POST
  /crawl/jobs/{id}/pause|resume|cancel` и `DELETE /workspaces/{id}/schedule` теперь берут общий workspace
  lock, перезагружают ресурс с `populate_existing=True` и повторно проверяют принадлежность workspace,
  членство/активность/право до commit. `run_schedule_now` откатывает job, если расписание удалено под
  блокировкой; scheduler и удаление расписания сериализуются в обе стороны. Добавлены детерминированные
  SQLite-тесты обоих порядков (revocation-first и mutation-first) для всех девяти операций, тест освобождения
  lock при исключении, тест обновления stale Workspace/User, тесты scheduler/delete и run-now/delete;
  девять race-сценариев подтверждённо падают на pre-fix `d23968d`. В `test_infra_integration.py` добавлен
  PostgreSQL-тест всех девяти операций в обоих порядках и освобождения lock после исключения.
- **Миграция `0005_security_multiuser_isolation`.** Таблицы `users`, `sessions`, `workspace_members`,
  `instance_state` (singleton) и колонки/индексы `created_by_user_id` в `crawl_jobs`/`crawl_schedules`.
  Первый зарегистрированный пользователь однократно (атомарный `UPDATE instance_state`) получает `owner` всех
  существующих workspace без участников (включая demo); последующие пользователи — только приглашения и
  read-only demo. NULL-workspace legacy-строки сохраняются, но недоступны API. `downgrade 0004` удаляет только
  auth-таблицы/колонки инициаторов, сохраняя данные.
- **Безопасность/наблюдаемость.** CORS с `allow_credentials=true` только для явного allowlist и заголовков
  `Accept/Content-Type/X-CSRF-Token`; все `/api/*` ответы `Cache-Control: no-store`/`Pragma: no-cache`, добавлен
  `X-Permitted-Cross-Domain-Policies: none`; санитайзер логов дополнительно редактирует `csrf`/`csrf_token`;
  логи auth-событий не содержат паролей/токенов/cookie/CSRF; `argon2-cffi` и bindings добавлены в
  `requirements.txt`/`pyproject.toml` (Argon2id). SSRF/robots/сетевые проверки не изменялись.
- **Документация/скрипты.** `README.md`, `SECURITY.md`, `ARCHITECTURE.md`, `DATA_MODEL.md`, `AGENTS.md`,
  `ROADMAP.md`, `PRODUCT_SPEC.md`, `.env.example`, `docker-compose.yml` обновлены под 0.3.0; `load_check.py`
  получил cookie/CSRF-аутентификацию (`--email/--password/--register`), `a11y-audit.mjs` логинится через
  `/api/auth/login`/`register` и устанавливает cookie в Chrome; smoke/Docker CI обновлены.

### Тесты

- Backend: `tests/test_auth.py` (Argon2id, cookie-флаги, CSRF, logout/смена пароля/отзыв/истечение, rate limit,
  uniform login, отсутствие секретов в логах), `tests/test_membership_roles.py` (матрица ролей, последний
  owner, demo read-only/сброс, конкурентные self-removal SQLite), `tests/test_multi_user_isolation.py`
  (A/B на всех API/id-маршрутах, attach, глобальные границы, NULL legacy, коллекции/экспорт),
  `tests/test_authz_background.py` + Redis-тест в `test_infra_integration.py` (revalidation worker/scheduler,
  отзыв во время fetch/validate_target, детерминированные lock-race тесты prepare/claim, final persistence,
  scheduler claim, AI analyze/relations и повторной проверки при создании обхода; реальный PostgreSQL-тест
  конкурентных owner-операций и сериализации фоновых записей с membership lock),
  `tests/test_api_write_locking.py` + `api_write_race.py` (notes update/delete, collection delete, item
  add/remove, crawl pause/resume/cancel, schedule delete — оба порядка; lock release после exception; stale
  Workspace/User refresh; scheduler vs delete; run-now vs delete с rollback), `tests/test_migration_0005.py`
  (сохранение 0.2.x, первый пользователь, NULL legacy, downgrade/upgrade), обновлённые
  `test_security_headers.py` (CORS/credentials/no-store/валидатор CORS), `test_ai.py` (revalidation после
  ответа провайдера и lock-race analyze/relations). В `test_infra_integration.py` добавлен
  PostgreSQL-тест всех девяти API write-сценариев (оба порядка) и release lock после exception.
  Существующие тесты переведены на авто-аутентифицированный fixture с CSRF; добавлен
  `running_unsigned_client` для негативных проверок.
- Frontend: `src/Auth.test.tsx` (вход/регистрация/ошибка входа/смена пароля/logout-all/очистка состояния между
  пользователями/401-истечение сессии; отдельно logout: network/CSRF/5xx error + retry, expired session, pending
  state; отдельно logout-all: success, network/CSRF error + retry, expired 401), расширен
  `src/api/client.test.ts` (credentials, CSRF на мутациях, обработчик 401); обновлены `App.test.tsx`
  (auth/me mock и роли) и общие тесты.

### Остаточные ограничения

- Нет TLS в самом приложении (используйте HTTPS reverse-proxy и `SESSION_COOKIE_SECURE=true`), нет email-
  подтверждения/восстановления пароля/MFA/удаления аккаунта/глобального администратора; rate limit
  auth-эндпоинтов — in-memory одного процесса; demo-workspace общий read-only для всех аутентифицированных;
  приглашение по email доступно только для уже зарегистрированного аккаунта. Первый зарегистрированный
  пользователь получает бесхозные workspace 0.2.x — не открывайте регистрацию посторонним до создания своего
  аккаунта. Прямой доступ к БД/файлам/env обходит приложение. Полный список — в [SECURITY.md](SECURITY.md).

### Проверено локально (0.3.0)

- Backend: `pytest` — **173 passed, 8 skipped** (skip — реальные PostgreSQL/Redis тесты, выполняются в CI);
  `ruff check`, `ruff format --check`, `bandit`, `pip-audit` — без замечаний; SQLite Alembic
  `upgrade head`/`check`/`downgrade 0004`/`upgrade`/`downgrade 0003/0002`/`upgrade` — PASS.
- Frontend: `npm run typecheck`, `vitest` — **61 passed**, `npm run build`, `npm audit --audit-level=high` —
  0 уязвимостей.
- Smoke: `load_check.py` с auth/CSRF (8 запросов, 0 ошибок), Chrome CDP axe-аудит под аутентификацией PASS
  (1440/1024/390 + системный диалог, 0 нарушений/ошибок консоли), `docker compose config` только
  loopback-публикация `127.0.0.1`. Реальные PostgreSQL 17/Redis 8/Docker Compose и Redis-worker revalidation
  проверяются в CI workflow на PR (локальный Docker daemon недоступен).

## [0.2.2] — 2026-12-30

**Workspace Scope Finalization & Pre-Merge Verification.** Закрыт дефект R-06 (workspace scope API связей) из
независимого аудита 0.2.1; повторно проверены направления R-01…R-05 и устранена найденная при регрессии
гонка pause/resume во время in-flight fetch. Новая миграция не требуется: схема остаётся на
`0004_reliability_hardening`, существующих `edges.workspace_id`/индексов и `edge_review_events.workspace_id`
достаточно.

### Исправлено

- **R-06 — workspace scope связей.** `GET /api/edges/{edge_id}`, `GET /api/edges/{edge_id}/review-history` и
  `PATCH /api/edges/{edge_id}` теперь требуют явный `workspace_id` (отсутствует/пустой → `422` до любого
  обращения к БД, одинаково для существующего и неизвестного id). Связь ищется строго по паре
  `(edge_id, workspace_id)`: чужой workspace, несуществующий id и legacy-связь с `workspace_id = NULL`
  возвращают одинаковый `404` (`Связь не найдена`). Детали связи используют локальный контекст узлов,
  evidence и `review_events` только этого workspace; история фильтруется по `edge_id` и `workspace_id`
  (испорченное событие с чужим workspace не отдаётся). `PATCH` изменяет только связь своего workspace,
  сохраняет demo-защиту (`409` для demo workspace, `404` при попытке изменить demo-связь из другого
  workspace) и пишет `EdgeReviewEvent` с workspace связи. Очередь проверки дополнительно фильтрует
  `last_review_event` по workspace. Глобальный граф не изменён: он по-прежнему объединяет не-демо связи с
  заполненным `workspace_id` и отдаёт provenance с `workspace_id`, не подмешивая локальные заголовки/описания;
  legacy-связи с `workspace_id = NULL` в глобальном графе и локальных edge-маршрутах не показываются
  (фиктивная принадлежность к workspace не создаётся).
- **R-03 (найдено при регрессии):** resume во время незавершённого fetch больше не оставляет задачу в
  `running` навсегда: отклонённый из-за потери ownership результат не завершает воркер, следующий цикл
  перезахватывает задание, сбрасывает `RUNNING`-задачу в `queued` и повторяет обработку идемпотентно.
  `claim_job_lease` больше не считает `lease_until = NULL` у строки с другим `worker_id` доказательством
  истечения lease (NULL-lease legacy-строки без владельца по-прежнему обрабатываются отдельно).
- **R-01…R-05** повторно проверены по коду и тестам: очередь Redis (`volatile-lru`/`PERSIST`, идемпотентный
  enqueue, сверка БД↔Redis, outage/graceful shutdown), санитайзер секретов (URL/DSN/токены/traceback/
  structured/сторонние логгеры), lease-владение и восстановление только просроченных lease, атомарные
  резервации API/rerun/run-now/планировщика, workspace-изоляция снимков/истории/сравнения/экспорта.

### Изменено

- Frontend: `api.edgeDetail(edgeId, workspaceId)`, `api.updateEdge(edgeId, workspaceId, body)` и
  `api.edgeReviewHistory(edgeId, workspaceId)` передают `workspace_id`; в локальном режиме используется
  workspace из маршрута, в глобальном — `workspace_id` выбранной связи (без произвольных fallback).
  `Selection` для связи хранит workspace-контекст, ключ досье включает его, при смене исследования выбор и
  старое досье/история сбрасываются. `EdgeDossier` после batch-подтверждения/отклонения/комментария
  показывает обновлённую историю проверок.
- Версия `0.2.2` (backend `Settings.app_version`, `frontend/package.json`/lock, `.env.example`).
- Актуализировано описание планировщика: `run_due_schedules` использует `reserve_crawl_slot` +
  `create_crawl_job` в уже захваченной транзакции расписания, а `create_reserved_crawl_job` — ручные API
  (`POST /crawl`, rerun, `schedule/run-now`).

### Финальное pre-merge усиление (0.2.2)

- **Безопасная публикация API в Docker Compose.** `app` теперь публикует порт только на loopback:
  `127.0.0.1:${API_PORT:-8000}:8000` (переменная `API_PORT` сохранена). Внутри compose-сети `app` по-прежнему
  слушает `0.0.0.0:8000`, поэтому worker, healthcheck и SPA работают без изменений. Добавлен
  автотест `backend/tests/test_compose_config.py`, проверяющий итоговую конфигурацию через
  `docker compose config --format json` для стандартного и переопределённого `API_PORT` (`host_ip=127.0.0.1`,
  `target=8000`, `postgres/redis/worker` без публикации портов), и явный шаг проверки в docker-job CI.
- **Leases documentation.** Docstring/комментарии `renew_worker_leases` приведены в соответствие с
  намеренной семантикой: lease продлевается и для `RUNNING`, и для `PAUSED`-заданий, принадлежащих воркеру,
  чтобы in-flight fetch, уже выполнявшийся на момент паузы, мог сохранить результат через
  `guard_owned_lease(allow_paused=True)`; `recover_expired_jobs` по-прежнему восстанавливает только
  `RUNNING`-строки с истёкшим lease. Поведение не менялось; добавлен тест
  `test_paused_owned_lease_is_renewed_and_recovery_skips_paused`.
- **Модель безопасности в `SECURITY.md`.** Явно зафиксировано: приложение локальное однопользовательское,
  рассчитано на доверенную среду, без аутентификации/полноценной multi-user изоляции; `workspace_id` — это
  семантическая изоляция данных, а не контроль доступа. Перечислены id-адресуемые маршруты без обязательного
  `workspace_id` (`crawl/jobs/{id}` и pause/resume/cancel/rerun, `notes/{id}`, `collections/{id}` и элементы) и
  их ограничение; полноценная API workspace isolation отнесена к отдельной задаче 0.3.0. Документация
  Docker Compose обновлена под loopback-публикацию.

### Тесты

- Новый `backend/tests/test_edge_workspace_isolation.py`: HTTP-сценарии A/B (своя связь/история/PATCH,
  missing workspace → 422, чужой/несуществующий id → одинаковый 404, одна связь не содержит событий другой,
  одинаковые глобальные узлы и пары узлов не смешивают контекст/историю, batch confirm/reject, очередь
  проверки, экспорт, глобальный граф, legacy NULL-edge, demo 409/404, испорченное cross-workspace событие).
- `backend/tests/test_leases_and_state.py`: регрессия resume во время in-flight fetch, защита lease
  `NULL` у строки с другим владельцем и тест продления lease paused-задачи.
- `backend/tests/test_compose_config.py`: итоговая `docker compose config --format json` для default и
  `API_PORT=18080` (loopback host IP, target 8000, внутренние сервисы без ports).
- Frontend: новый `src/api/client.test.ts` (workspace_id в URL detail/history/PATCH, обработка 404/422);
  `App.test.tsx` проверяет `?workspace_id=` в detail/PATCH, переключение ws-1 → ws-2 без старого досье,
  отображение истории после batch confirm/comment/reject. Всего **45 frontend-тестов**.
- Локально: backend **133 passed, 4 skipped** (skip — защищённые реальные PG/Redis тесты), frontend
  typecheck/vitest 45/build/npm audit PASS, ruff/ruff format/bandit/pip-audit PASS, Chrome CDP axe-аудит
  (1440/1024/390 + системный диалог) PASS, `docker compose config` PASS (default и `API_PORT=18080`,
  `host_ip=127.0.0.1`). CI (GitHub Actions)
  [run 52822900732](https://github.com/Memovoff/deep-web-atlas/actions/runs/52822900732) на `9a98719` прошёл
  все 5 проверок: backend 3.12/3.13 с PostgreSQL 17 и Redis 8 — **137 passed** в каждом, frontend 45 passed,
  Alembic downgrade `0004`/`0003`, smoke, Docker Compose (loopback-проверка `127.0.0.1` для default и
  `API_PORT=18080`, health/worker/Redis, рестарт Redis). Предыдущий run `52817450624` на `d9c40be` — 134 passed ×2.

## [0.2.1] — 2026-12-30

**Reliability Hardening.** Устранение пяти дефектов аудита 0.2.0: защита очереди Redis от вытеснения и
потери заданий, единый санитайзер секретов во всех логах/traceback'ах, lease-владение заданиями воркером,
атомарная резервация активного обхода workspace, workspace-контекст для API снимков. Исторические миграции
`0001`–`0003` не изменялись; новая миграция — `0004_reliability_hardening`.

### Добавлено

- **R-01 — надёжная очередь Redis.** `docker-compose.yml` переведён на `--maxmemory-policy volatile-lru`
  (вытесняются только ключи с TTL); queue/processing-ключи получают `PERSIST`, cache-запись всегда через
  `SETEX` и запрещена для защищённых queue-ключей. `enqueue_job` идемпотентен (Lua проверяет queue и
  processing), `requeue_inflight(preserve=...)` не трогает задания живых воркеров. Добавлена сверка
  БД↔Redis (`services/queue_recovery.py`): `reconcile_queued_jobs` возвращает в очередь `queued`-задания,
  потерянные в Redis; `recover_worker_queue_state` истекает только просроченные lease, убирает
  terminal/paused из processing и переотправляет in-flight. Периодическое обслуживание работает в API
  lifespan (`QUEUE_RECONCILE_INTERVAL_S`), при старте/реконнекте и в цикле воркера. Поля
  `CrawlJob.enqueued_at`/`queue_error` отражают результат постановки в очередь (ошибка санитизируется);
  при сбое Redis сохраняется inline-fallback, а задание остаётся в БД.
- **R-02 — единый санитайзер секретов.** `logging_setup` устанавливает `LogRecordFactory`, поэтому
  редактируются обычные сообщения, `logger.exception`/traceback, `caplog`, сторонние логгеры и
  структурированные события (`StructuredFormatter`/`log_event`). Поддерживаются URL со схемами
  (`redis`/`postgresql`/`mysql`/`https` и др.) с логином/паролем, IPv4/IPv6, URL без credentials,
  чувствительные query-параметры, заголовки (`Authorization`, `Cookie`, `X-Api-Key`), `Bearer`/`Basic`,
  JSON/`key=value`-присваивания, вложенные словари/списки и зарегистрированные значения настроек/окружения.
  Из ошибки запуска воркера удалён raw `redis_url`; ошибки `RedisBridge` логируются и сохраняются в
  `last_error` только после санитизации; `alembic/env.py` не отключает логгеры приложения.
- **R-03 — lease-владение и восстановление зависших заданий.** В `crawl_jobs` добавлены `worker_id` и
  `lease_until` (индексы `(status, lease_until)`, `worker_id`). `services/leases.py` реализует атомарные
  условные `UPDATE` для claim/renew/guard, продление lease фоновой задачей `CrawlManager` и воркером,
  освобождение при graceful shutdown и восстановление только просроченных lease (`lease_until < now`,
  `NULL`-lease legacy-строки не считаются просроченными). `_prepare_worker`, `_claim_next`,
  `_apply_outcome`, `_complete_job`, `_mark_failed` проверяют владение и lease; устаревший воркер не может
  изменить переназначенное задание. Захват задачи условный (`queued`→`running`), повторная обработка
  идемпотентна по уникальности `(crawl_job_id, crawl_task_id)`. Pause сохраняет lease для in-flight
  результата, resume очищает владение для нового claim, cancel/терминальные статусы отклоняют stale-записи.
  Для inline-режима рестарт возвращает прерванные задания в очередь и перезапускает их.
- **R-04 — атомарная резервация обхода.** Новая таблица `crawl_reservations` (PK `workspace_id`, nullable
  unique `job_id`, оба FK CASCADE, `created_at`). Общий helper `services/reservations.py`
  (`create_reserved_crawl_job`, `reserve_crawl_slot`, `cleanup_stale_reservations`) создаёт резервацию и
  `CrawlJob`/задачу в одной транзакции. Ручные пути (`POST /crawl`, `rerun`, `schedule/run-now`) вызывают
  `create_reserved_crawl_job`; `run_due_schedules` в уже захваченной транзакции расписания использует
  `reserve_crawl_slot` + `create_crawl_job`. Конфликт возвращает предсказуемый `409` с русским сообщением; lock/unique-конфликты
  SQLite/PostgreSQL обрабатываются ретраями; устаревшие резервации (без job/терминальные) удаляются, в том
  числе при старте/обслуживании. Резервация снимается в той же транзакции, что и терминальный переход
  (`completed`/`failed`/`cancelled`) или каскадом при удалении job/workspace.
- **R-05 — workspace-контекст снимков.** `GET /api/snapshots/{id}` требует `workspace_id` (422 без него) и
  выбирает снимок по `(id, workspace_id)`; чужой/несуществующий UUID возвращает одинаковый `404`.
  `GET /api/nodes/{id}/history` проверяет членство узла в workspace (чужой/отсутствующий узел — uniform
  `404`). История, сравнение, вложенные ссылки/заголовки целей и экспорт остаются в пределах workspace.
  Frontend `api.snapshot(snapshotId, workspaceId)` и `AtlasContext.fetchSnapshot` передают `workspace_id`.
- **Явная машина состояний `CrawlJob`.** `services/job_state.py`: допустимые переходы
  `queued/running/paused → running/paused/completed/failed/cancelled/queued` (терминальные — без выходов),
  `apply_job_status` синхронизирует lease/finished_at; API pause/resume/cancel и краулер используют её.
- **Настройки:** `WORKER_LEASE_TTL_S=30`, `QUEUE_RECONCILE_INTERVAL_S=5` (`.env.example`).

### Изменено

- `serialize_job` отдаёт `enqueued_at`/`queue_error`; frontend-тип `CrawlJob` дополнен этими полями.
- `main.py`: Redis-режим на старте вызывает `recover_worker_queue_state`, inline — `recover_inline_jobs_on_startup`;
  добавлен фоновый `maintenance_loop`; shutdown освобождает задания процесса (`release_jobs=True`) и
  останавливает фоновые циклы.
- `worker.py`: воркер создаёт `CrawlManager` с lease, продлевает/восстанавливает состояние, при старте,
  реконнекте и периодически сверяет очередь с БД, не перехватывает живой lease другого воркера, пробуждает
  локально приостановленные задания после resume, корректно возвращает in-flight задания при остановке.
- `redis_bridge.py`: Lua для enqueue/requeue, `PERSIST` queue-ключей, проверка `maxmemory-policy` с
  предупреждением, санитизация `last_error` и логов.
- Версия `0.2.1` (backend `Settings.app_version`, `frontend/package.json`/lock, `.env.example`).

### Исправлено

- Redis `allkeys-lru` мог вытеснять ключи очереди при давлении памяти — заменён на `volatile-lru` для
  Compose, queue-ключи защищены `PERSIST` и проверяются в тестах.
- Секреты могли попасть в обычные логи/traceback'и и ошибку подключения Redis/воркера — закрыто единым
  санитайзером и регрессионными тестами.
- Второй воркер/рестарт могли перехватить живой обход или перевести running→paused; теперь владение
  подтверждается conditional UPDATE и lease, просроченные lease восстанавливаются в очередь.
- Гонка API/планировщика могла создать два активных обхода в workspace; теперь атомарная резервация.
- `GET /api/snapshots/{id}` и история узла раскрывали/отдавали снимки без workspace-контекста; закрыто.

### Инфраструктура и тесты

- Новые регрессионные наборы: `tests/test_secret_sanitization.py`, `tests/test_leases_and_state.py`,
  `tests/test_queue_reliability.py`, `tests/test_reservations.py`, `tests/test_scheduler_hardening.py`,
  `tests/test_snapshot_workspace_isolation.py`, `tests/test_migration_0004.py`; обновлён
  `tests/test_reliability_features.py` (snapshot detail с `workspace_id`).
- `tests/test_infra_integration.py` дополнен реальными проверками PostgreSQL (гонка резерваций, ownership
  lease, concurrent claim) и Redis (идемпотентность, `volatile-lru` вытеснение при сохранении queue-ключа,
  сверка/восстановление после потери очереди). CI: проверка downgrade `0004`/`0003` на PostgreSQL, docker-job
  проверяет `volatile-lru`/AOF и переживание рестарта Redis с сохранением queue-ключа.
- Локальные проверки на среде без Docker: backend pytest/ruff/bandit/pip-audit, frontend typecheck/test/build/
  npm audit; реальные PostgreSQL 17/Redis 8/Compose выполняются в GitHub Actions.

## [0.2.0] — 2026-12-30

**Reliability & Verification.** Надёжная история наблюдений страниц, сравнение обходов, расписания, очередь
проверки доказательств с аудитом, режимы интеллектуального представления карты, наблюдаемость и
инфраструктура CI. Исторические миграции `0001`/`0002` не изменялись; новые изменения схемы — только в
`0003_reliability_history_review`.

### Добавлено

- **Неизменяемые снимки страниц (`PageSnapshot`, `PageSnapshotLink`).** Уникальность
  `(crawl_job_id, crawl_task_id)`, привязка к workspace/node/job/task (FK CASCADE), ссылки снимка с
  `target_node_id ON DELETE SET NULL`. Поля `outcome` (`fetched`/`not_modified`/`error`/`skipped`),
  `availability_status`, `freshness_status`, `error_code`, `text_excerpt`, `content_hash`, `etag`,
  `last_modified`, `meta`. Снимок ошибки/пропуска создаётся только при существующем `Node`; снимки и
  сохранённый контент не перезаписываются последующими обходами.
- **Условный GET и раздельные доступность/свежесть.** `SafeFetcher` отправляет `If-None-Match`/
  `If-Modified-Since` (очистка CR/LF, только до первого редиректа); `304` не парсится, обновляет
  `not_modified/current`, `availability_checked_at`/`last_success_at`, копирует текст и ссылки прошлого
  снимка (`not_modified_check=true`), пишет событие `page_not_modified`, увеличивает
  `pages_not_modified` и `pages_fetched`. В `Page` добавлены `availability_status`, `freshness_status`,
  `availability_checked_at`, `last_success_at`, `last_error_code`; в `CrawlJob` — `pages_not_modified`,
  `pages_changed`, `pages_removed`.
- **Классификация сбоев без ложного удаления.** 404/410 → `not_found`/`gone` + `removed` (+`pages_removed`);
  401/403/451/robots → `blocked/stale`; 429/5xx/timeout/сеть/парсинг → `temporary_error/stale`; отмена →
  `not_checked/stale`. Покрыто тестами для 403, 429, 503, timeout и robots.txt.
- **История и сравнение обходов.** `GET /api/nodes/{id}/history?workspace_id=`, `GET /api/snapshots/{id}`,
  `GET /api/workspaces/{id}/compare?base_job_id=&head_job_id=`. Сравнение: added/changed/removed (только
  подтверждённые 404/410)/unchanged/not_checked (`unavailable` при ошибке, `not_observed` при отсутствии
  наблюдения), различия ссылок только для успешно проверенных в обоих обходах источников, `coverage.notes`
  и `partial` для частичных обходов. Сравнение чужих/активных job отклоняется (404/409). В досье страницы —
  блок «История снимков» с раскрытием текста, хеша/ETag и ссылок.
- **Повтор обхода.** `POST /api/crawl/jobs/{id}/rerun` с необязательными переопределениями лимитов,
  `url`/`urls` (≤ 50 и ≤ `max_pages`), проверками безопасности и demo/active (409); в UI — «Повторить» и
  форма «Параметры» (лимиты и дополнительные URL).
- **Расписания обхода.** Таблица `crawl_schedules` (одна на workspace, `next_run_at` naive UTC, timezone
  проверяется `zoneinfo`), API `GET/PUT/DELETE /api/workspaces/{id}/schedule`, `POST .../schedule/run-now`;
  фоновый цикл в lifespan API. `run_due_schedules` валидирует цель, пропускает workspace с активным/
  приостановленным job, захватывает due-строку условным `UPDATE` первым оператором транзакции (SQLite и
  PostgreSQL) и создаёт/диспатчит ровно один job; расписание переживает рестарт.
- **Очередь проверки доказательств и аудит.** `GET /api/workspaces/{id}/review-queue` (по умолчанию
  `unverified,hypothesis`; `status=all|comma-list`, тип, метод, уверенность, даты, `has_evidence`,
  `stale_only`), `POST .../edges/review-batch` (атомарная валидация всех id в workspace до мутаций, 404 без
  частичных изменений; `action=confirm|reject|comment`, статус, комментарий; comment-only сохраняет статус),
  `GET /api/edges/{id}/review-history`; `EdgeReviewEvent` пишется при PATCH, batch и создании AI-гипотезы
  (`created_ai_hypothesis`). Досье связи показывает `review_events` с fallback на `meta.verification_history`;
  демо — только чтение (UI-кнопки отключены, API 409). Вкладка «Проверка»: фильтры, устаревшие наблюдения
  (источник изменился/стал 404/410 после обнаружения связи) первыми, мультивыбор и пакетные действия.
- **Интеллект карты (клиентские представления).** `MapViewBar`: режимы «Лист», «Домены» (агрегация
  `PAGE`/`WEBSITE`/`DOMAIN`), «Сообщества» (детерминированный Louvain по модульности, изолированные узлы не
  сливаются), «Листья» (сворачивание периферийных `PAGE`, структурные `SAME_DOMAIN` игнорируются при
  определении листа), «Степень» (трёхцветная шкала); поисковая подсветка совпадений со счётчиком; наложение
  статусов сравнения (added/changed/removed/not_checked, квадратные узлы-призраки и синтетические ссылки).
  Доступный список в «Слоях» синхронен с `mapGraph`; `ClusterDossier` различает домен/сообщество/листья.
- **Наблюдаемость.** `/api/health` и `/api/system`: компоненты `backend/database/redis/worker/scheduler`,
  heartbeat воркера из `worker_heartbeats`, due-расписания; 503 только при недоступной БД; в Redis-режиме
  `degraded` без Redis/свежего heartbeat. `/api/metrics` — in-process счётчики и средняя длительность обхода.
  `logging_setup` — однострочный JSON, редактирование ключей-секретов, удаление `text/html/content/body/headers`.
  Диалог «О системе» показывает состояние, heartbeat и метрики.
- **Надёжная Redis-очередь.** `BLMOVE queue→processing`, `ack_job`, `requeue_inflight` (Lua + fallback без
  Lua), переподключение; воркер пишет heartbeat и подтверждает обработку для терминальных/приостановленных/
  отсутствующих job.
- **Скрипты и CI.** `backend/scripts/load_check.py` (stdlib, чтение + создание/удаление временного
  workspace), `frontend/scripts/a11y-audit.mjs` (axe-core 4.14.1 через Chrome DevTools Protocol: 1440/1024/
  390, системный диалог, overflow, console). `.github/workflows/ci.yml`: backend Python 3.12/3.13 с
  сервисами PostgreSQL 17 и Redis 8 (ruff, bandit, pip-audit, Alembic, pytest с реальными интеграционными
  тестами), frontend Node 22, smoke (load + axe), docker compose build/up/health. В `docker-compose.yml`
  проброшены настройки снимков/планировщика/heartbeat; `.env.example` дополнен.

### Изменено

- `SafeFetcher.fetch` принимает условные заголовки и возвращает 304 без тела; тестовый `FakeCrawlerFetcher`
  расширен для 304/редиректов/условных запросов.
- `serialize_job` отдаёт `rerun_of` (из `config`) и счётчики 0.2.0; `page_public`/`node_public` отдают
  доступность/свежесть; системный `limits` содержит лимиты планировщика и снимков.
- `CrawlCard`: счётчики 304/изменено/удалено, повтор и повтор с параметрами, форма расписания в
  «Исследованиях». `AtlasContext`: `mapView`, `mapHighlight`, `comparison`, `mapGraph`, методы повтора,
  расписаний, проверки, истории снимков; наложение сбрасывается при смене режима карты/scope.
- `SystemDialog`: блок «Состояние и наблюдаемость», focus-trap по `Tab`, возврат фокуса по `Esc`.
- Вкладки левой панели: «Исследования», «Слои», «Проверка», «Сравнение», «Журнал» (перенос на вторую строку
  вместо обрезки). `GraphCanvas` использует `mapGraph`, поддерживает подсветку, призраков сравнения,
  степень; `App` удерживает фокус в шторках на узких экранах и возвращает его после `Esc`.
- Версия `0.2.0` (backend `Settings.app_version`, `frontend/package.json`/lock, `.env.example`); документация
  обновлена во всех девяти файлах.

### Исправлено

- Доступное имя логотипа не совпадало с видимым текстом (axe `label-content-name-mismatch`) — `aria-label`
  убран, имя формируется из видимого текста.
- `<header>` внутри системного диалога создавал второй `banner`-landmark — заменён на `<div>`.
- Изоляционный тест обновлён под новую семантику: неудачный обход меняет только availability/freshness,
  не содержимое страницы.

### Безопасность

- Сохранены SSRF/DNS-пиннинг/robots/лимиты/изоляция workspace/демо read-only; все новые входы валидируются
  (URL расписания/повтора через `validate_target`, лимиты, длительности, статусы, владение `edge_ids`).
- Секреты не попадают в JSON-логи (redaction), `/api/system`, `/api/metrics`, метрики и UI.
- Пакетная проверка не раскрывает существование чужих id (404 до мутаций), демо → 409; комментарии ограничены
  Pydantic (`max_length=1000`).

### Инфраструктура

- Docker Compose: PostgreSQL 17, Redis 8, app, worker; добавлены env планировщика/heartbeat/снимков;
  healthcheck/порядок запуска сохранены. Локальный Docker daemon в среде отсутствовал — проверен только
  `docker compose config`; реальный запуск стека проверен в CI job `docker` (успешно).
- Исправления по итогам первых прогонов CI: `alembic check` на PostgreSQL игнорирует служебный
  `ix_nodes_fts`; `load_check.py` принимает `--out`; docker-job ждёт агрегатный `status=healthy`
  (heartbeat воркера), а не вложенный статус; headless Chrome в axe-аудите запускается с software WebGL
  (`--use-gl=angle --use-angle=swiftshader --enable-unsafe-swiftshader`); PG-интеграционный тест использует
  отдельные фикстуры A/B/A2. GitHub Actions run `52789202243` — все 5 проверок success (backend 3.12/3.13
  с PostgreSQL 17 + Redis 8, frontend, smoke load+axe, Docker Compose).

### Тесты

- Backend: **110 passed, 2 skipped** локально (skip — PostgreSQL/Redis интеграционные тесты без env).
  Добавлены `tests/test_reliability_features.py` (9 тестов: снимки/304/404/410/403/429/5xx/timeout/robots,
  сравнение и частичные обходы, повтор и его ограничения, расписания/гонка/рестарт, review queue/batch/аудит/
  изоляция/демо, health/heartbeat/метрики, логи), `tests/test_migration_0003.py`, `tests/test_infra_integration.py`
  (3 теста для реальных PostgreSQL/Redis; в CI), обновлены `test_units.py`, `test_crawler.py`, `test_ai.py`,
  `test_api.py`, `test_workspace_isolation.py`. `ruff`, `bandit`, `pip-audit` — чисто.
- Frontend: **43 passed** (было 20): новые тесты `graphViews`, сравнение/наложение/степень в `graphModel`,
  10 новых интеграционных сценариев в `App.test.tsx` (режимы карты и кластер, история снимков, расписание,
  повтор, очередь/батч/аудит, демо read-only, сравнение/наложение, health/metrics и focus-trap диалога,
  focus-trap шторки, axe без `color-contrast`). `tsc`, `vite build`, `npm audit` — чисто.
- Скрипты: браузерный axe-аудит — PASS (1440/1024/390 + диалог, 0 нарушений/overflow/console); load check —
  80 запросов, 0 ошибок, RPS 87.2, p95 79.2 ms, p99 101.2 ms (SQLite локально).

### Известные ограничения

- **Локально NOT RUN:** PostgreSQL 17/Redis 8/Docker Compose в рантайме (Docker daemon недоступен, WSL2 нет),
  реальные интеграционные PG/Redis тесты (skip на локальной машине), живые AI/веб-поиск провайдеры. При этом
  GitHub Actions workflow успешно проверен (run `52789202243`: backend 3.12/3.13 + PostgreSQL 17 + Redis 8,
  frontend, smoke load+axe, docker compose — все success).
- Снимки хранятся бессрочно (`SNAPSHOT_RETENTION_MAX_PER_PAGE=0` — задел политики), автоочистки нет; откат
  `Page` к старому снимку не предусмотрен.
- Расписание — одно на исследование, без cron-выражений; планировщик работает в API-процессе (пропущенные
  при простое тики не наверстываются серией запусков).
- Нагрузочная проверка покрывает HTTP API/чтение/запись workspace, а не параллельный краулинг внешних сайтов;
  агрегация/Louvain считаются на клиенте для лимита листа (≤ 600 узлов).
- Аутентификации/ролей нет (локальный инструмент); см. SECURITY.md.

## [0.1.1] — 2026-12-30

**Data Integrity & Workspace Isolation.** Исправлена фундаментальная проблема смешения данных между
исследованиями: раньше `Page` имела PK `node_id` (одна страница на весь проект), а обход и ручные действия
писали локальные `title`/`description`/`meta`/`source_id` в глобальный `Node`. В результате обход того же URL
в исследовании B перезаписывал страницу и метаданные, которые видела исследование A.

### Изменено

- **Модель данных и хранилище (`0.1.1`):**
  - выбран вариант B: `Page` получила `workspace_id`, составной PK `(workspace_id, node_id)`, FK на
    `workspaces.id`/`nodes.id` с `ON DELETE CASCADE`, индексы `ix_pages_node_id`,
    `ix_pages_workspace_content_hash`, `ix_pages_workspace_fetched_at`; одна актуальная страница на пару
    «исследование + узел»;
  - `WorkspaceNode` получил локальный контекст узла: `title`, `description`, `source_id`, `confidence`,
    `verification_status`, `meta`, `updated_at`; `Node` теперь хранит только глобальную идентичность
    (для `PAGE` — нейтральный URL, без локальных описания/источника/метаданных); обход больше не мутирует
    существующий глобальный `Node`;
  - добавлены legacy-таблицы `legacy_pages` и `legacy_node_snapshots` (не отдаются API) для старых
    записей, владельца которых нельзя доказать;
  - удаление workspace каскадно удаляет его `pages`, `workspace_nodes`, `sources`, `edges`, `notes`,
    `collections`, задания, но сохраняет общие `nodes` и данные других исследований.
- **Новая миграция Alembic `0002_workspace_isolated_pages`:**
  - историческая `0001_initial_schema` не изменялась;
  - страница переносится только при однозначной атрибуции по `pages.source_id`/`nodes.source_id` → `Source`
    → существующий `workspace` (все явные ссылки должны быть валидны и согласованы); отсутствие ссылки,
    битая/чужая ссылка или конфликт workspace → `legacy_pages`, без копирования во все исследования;
  - старые изменяемые поля `Node` переносятся в `WorkspaceNode` только при однозначном владельце, иначе
    сохраняются в `legacy_node_snapshots`, а глобальный `Node` очищается до нейтральной идентичности;
  - существующие исследования, связи, источники, заметки, коллекции и задания сохраняются;
  - `upgrade`, `downgrade` и повторный `upgrade` поддержаны; при downgrade в старую схему с одним `pages` на
    `node_id` лишние страницы новых исследований временно сохраняются в
    `meta["_atlas_downgrade_0002"]` и восстанавливаются при повторном upgrade;
  - миграция использует переносимые Alembic-операции и отражённые типизированные таблицы без диалектного
    SQL; проверена на SQLite, на PostgreSQL не запускалась (нет сервера в среде).
- **Краулер:** результат обхода пишется в `Page(workspace_id, node_id)`, контекст `WorkspaceNode` и `Source`
  только своей рабочей области; `content_hash`-дедупликация ограничена `workspace_id`; повторный обход
  обновляет только своё исследование; пустой/неудачный обход не затирает прежние данные; сохранение
  устойчиво к параллельной записи (savepoint/upsert).
- **API графа, досье и ручные операции:** локальный граф/досье/заметки/коллекции используют
  `WorkspaceNode` + `Page` выбранного `workspace_id`; локальные источники и рёбра фильтруются строго по
  workspace; подмена `workspace_id` не раскрывает страницу/источники другого исследования; глобальный граф,
  поиск и досье не подмешивают локальные заголовки/описания/страницы.
- **Поиск:** локальный учитывает локальный контекст и `Page.text_excerpt`; глобальный — только глобальную
  идентичность (`title`/URL/domain/canonical_key), без локальных описаний/заголовков/текстов и демо.
- **Экспорт JSON/Markdown:** только данные выбранного исследования; в JSON-узел добавлено вложенное поле
  `page` (если есть локальная страница), в Markdown — фрагмент страницы; заголовки в заметках, коллекциях и
  рёбрах берутся из локального контекста.
- **AI:** `_load_node_context`, анализ и подбор связей читают только `WorkspaceNode`/`Page` текущего
  `workspace_id`; кандидаты и цитаты проверяются по локальным описаниям/тексту; чужой `workspace_id` даёт
  `404` до вызова провайдера; валидация ответов, ограничение уверенности и `HYPOTHESIS` сохранены.
- **Демо-набор:** синтетические страницы хранятся в `Page` демо-workspace, тексты для AI/поиска берутся из
  `Page.text_excerpt`; глобальный `Node` демо-узлов также нейтрален.
- **Frontend:** ответы графа/досье помечаются scope-ключом (`mode:workspaceId` + выбранный объект); при
  смене исследования или глобального/локального режима старый граф/досье сразу скрываются, устаревшие
  ответы игнорируются по sequence-номеру, `GraphCanvas` очищает Sigma при отсутствии данных, досье/AI-блок
  перемонтируются по ключу scope, `SearchBox` сбрасывает выдачу и in-flight запросы. Визуальная концепция
  «Атласный разворот» не менялась.
- **Документация:** обновлены `DATA_MODEL.md`, `ARCHITECTURE.md`, `SECURITY.md`, `README.md`, `ROADMAP.md`,
  `AGENTS.md`; добавлен раздел обновления существующей локальной БД 0.1.0 → 0.1.1 (включая `alembic stamp
  0001` для баз, созданных через `create_all` без `alembic_version`).
- **Тесты:** 98 backend-тестов (добавлены 5 тестов изоляции и 2 теста миграции на старой SQLite-схеме:
  атрибуция/legacy/каскады/индексы/PK, downgrade/повторный upgrade и roundtrip нескольких страниц), 20
  frontend-тестов (добавлен тест отсутствия устаревшего досье при переключении workspace/global).

### Известные ограничения

- PostgreSQL, Redis и Docker Compose не запускались в среде разработки (нет Docker daemon/серверов);
  миграция `0002` проверена на SQLite, на PostgreSQL — только написана переносимо и не запускалась.
- AI- и веб-поиск-провайдеры не проверялись с реальными ключами (только моки транспорта).
- Нет аутентификации/авторизации: изоляция workspace — семантика данных, а не контроль доступа; любой, кто
  достучался до API, может указать id любого workspace.
- История снимков страниц не реализована: хранится актуальное состояние на `(workspace_id, node_id)`.
- Неатрибутированные данные 0.1.0 доступны только в `legacy_pages`/`legacy_node_snapshots`, без UI.
- Поиск по графу — токенный скоринг в Python (до 3000 последних узлов), не полнотекстовый индекс.

## [0.1.0-mvp] — 2026-12-30

Первый публичный MVP: локальный исследовательский атлас публичного веба.

Репозиторий: <https://github.com/Memovoff/deep-web-atlas> (ветка `main`, тег `v0.1.0-mvp`).

### Добавлено

- **Backend (FastAPI, SQLAlchemy 2 async, Pydantic 2):**
  - модель данных из 12 таблиц (workspaces, nodes, workspace_nodes, edges, sources, pages, crawl_jobs,
    crawl_tasks, crawl_events, notes, collections, collection_items) и миграция Alembic `0001_initial_schema`;
  - REST API: система и здоровье, исследования, заметки, коллекции, ручные узлы/связи, привязка узлов,
    экспорт JSON/Markdown, обходы (запуск, список, статус, пауза, продолжение, отмена), граф (глобальный и
    локальный, фильтры, группировка по доменам, слияние подтверждений), досье узла/связи, смена статуса
    проверки, поиск по графу, веб-поиск, AI-анализ и гипотезы связей, демо-сид;
  - управляемый краулер: `robots.txt` (свой парсер, fail-closed), задержки, лимиты глубины/страниц/домена,
    троттлинг по хосту, пауза/продолжение/отмена, дедупликация страниц, журнал событий, восстановление
    прерванных заданий;
  - `SafeFetcher`: защита от SSRF (IPv4/IPv6, metadata, localhost, приватные диапазоны), DNS-пиннинг,
    повторная проверка редиректов, лимиты размера/типа/времени, запрет не-HTTP(S) схем;
  - парсинг: selectolax 1.0 (Lexbor) + Trafilatura, извлечение метаданных, текста, ссылок;
  - режимы обхода: `inline` (встроенный фоновый обработчик) и `redis` (очередь + `python -m app.worker`);
    fallback на inline при недоступности Redis; Redis-кэш веб-поиска;
  - опциональный AI-слой (OpenAI-совместимый провайдер): строгая валидация, удаление неизвестных URL,
    проверка дословных цитат, связи только `HYPOTHESIS` с уверенностью ≤ 0.45; 503 без ключа;
  - опциональный веб-поиск `brave`/`tavily` как источник подсказок (не узлов);
  - синтетический демо-набор на `.example` (21 узел, 35 связей, все 8 типов узлов и связей): только чтение,
    исключён из глобального графа и поиска, автосев на пустой БД;
  - middleware заголовков безопасности (CSP для SPA, `X-Content-Type-Options`, `X-Frame-Options`,
    `Referrer-Policy`, `Permissions-Policy`); Swagger/ReDoc исключены из CSP;
  - раздача собранного SPA из FastAPI с fallback на `index.html`.
- **Frontend (React 19, TypeScript, Vite 8, Sigma.js 4, Graphology):**
  - арт-направление «Атласный разворот»: три колонки (журнал — плита карты — досье), картуш, неатлайн,
    бумажно-чернильная палитра с вердигри/охрой/оксидом, шрифты Golos Text, Literata, JetBrains Mono
    (self-hosted), ночная тема;
  - карта: декларативные стили Sigma 4, четыре стиля связей (сплошная стрелка, точки, длинный штрих,
    короткий оксидный штрих), изгиб параллельных рёбер, auto-подписи на бумажных плашках, фокус с
    приглушением окружения, масштаб/панорама/«весь лист», двойной клик, сохранение раскладки и камеры;
  - журнал исследования: вкладки «Исследования» (текущее исследование, экспорт, удаление, форма обхода с
    валидацией и живым монитором, история обходов, список исследований, создание), «Слои» (фильтры типов
    объектов и стилей связей, группировка по доменам, показ отклонённых, сброс, доступный список объектов,
    ручное добавление объекта), «Журнал» (заметки, коллекции);
  - досье: пустое состояние с обучающей легендой и сводкой листа; узел (метаданные, страница с выдержкой,
    связи по стилям, ручное добавление связи, заметки, коллекции, AI-блок); связь (провенанс, все
    подтверждения, статусы проверки с комментарием и историей); кластер (состав, разворачивание);
    скелетоны и состояния ошибок;
  - поиск-комбобокс: подсказки из графа, выбор с клавиатуры, `Enter` — фильтр листа, `/` — фокус,
    опциональные веб-подсказки с кнопкой «В обход»;
  - нижняя строка: статус и свежесть, кликабельная легенда-фильтр, «Весь лист», «Группы доменов»,
    диалог «О системе и границах данных»;
  - адаптивность: шторки на планшете/телефоне с подложкой и `Esc`, компактная шапка, компактные настройки
    карты для узких экранов, отсутствие горизонтального скролла на 390px;
  - доступность: семантические ориентиры, роли вкладок/комбобокса/диалога, `aria-live`, видимый фокус,
    `prefers-reduced-motion`, список объектов как клавиатурная альтернатива канвасу.
- **Инфраструктура и документация:**
  - `Dockerfile` (multi-stage, non-root), `docker-compose.yml` (PostgreSQL 17, Redis 8, app с миграциями,
    worker), `docker/entrypoint.sh`;
  - `.env.example`, `.gitignore`, `.dockerignore`;
  - документация: `README.md`, `AGENTS.md`, `ARCHITECTURE.md`, `PRODUCT_SPEC.md`, `DATA_MODEL.md`,
    `SECURITY.md`, `DESIGN.md`, `ROADMAP.md`, `CHANGELOG.md`, скриншоты в `docs/screenshots/`;
  - тесты: 91 backend (pytest), 19 frontend (Vitest + Testing Library).

### Исправлено в ходе разработки MVP

- **Ложная блокировка сайтов после кратковременного сбоя сети при проверке `robots.txt`:**
  `robots_unreachable:timeout` / `network_error` и HTTP 5xx кэшировались как запрет на весь TTL (1 час),
  поэтому повторный обход не проходил даже после восстановления сети, а сообщение («Страница запрещена
  robots.txt») вводило в заблуждение. Теперь временные сбои кэшируются кратко (`TRANSIENT_ROBOTS_TTL_S = 15 с`),
  fail-closed для текущего запроса сохраняется; сообщения уточнены: «Не удалось получить robots.txt (timeout) —
  страница пропущена (fail-closed), повторите обход позже», «Страница запрещена правилами robots.txt».
  Регрессия покрыта тестами `test_robots_transient_failures_are_cached_briefly` и
  `test_crawl_unreachable_robots_fails_closed_with_clear_message`.
- **SQLite на Windows с недоступным `%TEMP%`:** сохранение больших страниц падало с
  `sqlite3.OperationalError: unable to open database file` (SQLite не мог создать временные файлы
  statement journal). Решение: `PRAGMA temp_store=MEMORY` на каждое соединение, `busy_timeout=30000`
  (`timeout=30` для файла), `PRAGMA journal_mode=WAL` — один раз в `init_database`, а не на каждом новом
  соединении. Регрессионный тест — `backend/tests/test_db.py`. Проверено тремя параллельными реальными
  обходами без ошибок сохранения.
- **Подсчёт страниц при завершении обхода:** `_complete_job` помечает пропущенными только задачи в
  статусе `queued`, не затрагивая только что обработанную `running`-задачу.
- **Ручной узел:** повторное добавление существующего узла по каноническому ключу больше не перезаписывает
  его установленный заголовок (только дополняет пустое описание и привязывает к исследованию).
- **Экспорт:** связи в выгрузке включают признак `is_demo`.
- **UI (по результатам проверки в браузере):** исправлено дублирование чисел в сводке «Слоёв»,
  горизонтальная полоса прокрутки в панели, наложение подписей на карте (плотность, сокращение, отступы),
  двойные кавычки в цитате связи, дублирование даты в «Обнаружено», перенос иконки копирования URL,
  избыточное приближение камеры при выборе, скрытые подписи легенды на 1000px, малая зона попадания по
  рёбрам (`edgePickingPadding`), мелкий граф и наложение подписей на телефоне.
- **Тесты и зависимости:** `jsdom` закреплён на `29.1.1` (требует Node ≥ 22.13, совместим с 22.14;
  `jsdom@31` требовал Node ≥ 22.22, а `jsdom` ≤ 27 тянул уязвимый `parse5`). `npm audit` — 0 уязвимостей.
  В `vite.config.ts` подключён setup-файл с заглушкой WebGL-констант для импорта Sigma в jsdom.

### Известные ограничения

- PostgreSQL, Redis и Docker Compose не запускались в среде разработки (нет Docker daemon/серверов);
  конфигурация и код написаны, миграции проверены только на SQLite, Redis-режим — юнит-тестами с моками.
- AI- и веб-поиск-провайдеры не проверялись с реальными ключами (только моки транспорта); UI-блок AI при
  включённой интеграции не проходил ручную проверку в браузере.
- Нет аутентификации/ролей; инструмент предназначен для локального использования одним исследователем.
- Поиск по графу — токенный скоринг в Python (до 3000 последних узлов), не полнотекстовый индекс.
- Покрытие интернета не заявляется; в среде наблюдались транзиентные ошибки DNS при обходе внешних сайтов —
  они честно отображаются в журнале обхода как ошибки страниц.
