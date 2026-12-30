# DEEP WEB ATLAS

**Локальный исследовательский атлас публичного веба.** Управляемый обход сайтов → разбор и дедупликация
страниц → граф связей с доказательствами → интерактивная карта, где у каждой связи виден первоисточник,
метод обнаружения, дата, уверенность и статус проверки.

Версия: **0.3.0** (Security & Multi-user Isolation; база 0.2.0–0.2.2 — Reliability / Workspace Scope) ·
Интерфейс на русском языке · Локальный запуск без обязательных внешних сервисов (аккаунты и роли уже включены).
**Репозиторий:** <https://github.com/Memovoff/deep-web-atlas> (ветка `main`; тег MVP `v0.1.0-mvp`).

> Это не зеркало интернета и не замена поисковой системе. Атлас показывает только то, что вы сознательно
> обошли, сохранили и проверили. Полнота интернета не заявляется: на карте — границы вашего обхода.

![Карта демо-набора в дневной теме](docs/screenshots/desktop-atlas.png)

## Что уже работает

- **Управляемый обход (краулер).** Только HTTP/HTTPS; проверка `robots.txt` (RFC 9309-совместимый парсер,
  fail-closed); блокировка localhost, приватных, loopback, link-local, multicast и cloud-metadata адресов
  (IPv4 и IPv6); DNS-проверка до запроса и повторная на каждом редиректе; подключение к проверенному IP с
  сохранением `Host`/TLS SNI (защита от DNS-rebinding); лимиты глубины, страниц, страниц на домен, времени,
  редиректов, размера ответа и `Content-Type`; пауза, продолжение и отмена; журнал событий. Без обхода
  авторизации, CAPTCHA и paywall.
- **Парсинг и дедупликация.** [selectolax](https://github.com/lexbor/lexbor) (Lexbor) + Trafilatura;
  нормализация URL, извлечение заголовка/описания/языка/canonical/текста/ссылок, дедупликация по
  нормализованному URL и хешу текста страницы. HTML и текст страницы рассматриваются только как недоверенные
  данные.
- **Граф с провенансом.** Узлы 8 типов (`DOMAIN`, `WEBSITE`, `PAGE`, `PROJECT`, `ORGANIZATION`, `COMMUNITY`,
  `TOPIC`, `PERSON`) и агрегат `CLUSTER`; связи 8 типов (`LINKS_TO`, `SAME_DOMAIN`, `MENTIONS`, `ABOUT`,
  `AUTHORED_BY`, `REFERENCES`, `RELATED_TO`, `HYPOTHESIS`). Каждая связь хранит источник, цитату, метод,
  дату, уверенность и статус проверки; реальные гиперссылки визуально и текстово отделены от смысловых
  связей и гипотез.
- **Локальные исследования.** Отдельные рабочие области со своим графом, заметками, коллекциями и обходами.
  Узел (`Node`) — глобальная идентичность (один URL — один узел), а содержимое страницы (`Page`), заголовок,
  описание, метаданные и источник узла принадлежат конкретному исследованию (`WorkspaceNode`/`Page`).
  Повторный обход одного URL в другом исследовании не перезаписывает первое; поиск, досье, AI и экспорт
  используют только данные выбранной работы, а глобальный атлас не подмешивает случайные локальные данные.
  Ручное добавление смысловых узлов и связей, смена статуса проверки с историей, экспорт в JSON и Markdown.
- **Карта (Sigma.js 4 + Graphology).** Центральная «плита» карты, панель журнала слева и досье объекта
  справа; поиск по сохранённому графу с быстрым переходом и фильтром листа; фильтры по типам объектов и
  стилям связей; группировка по доменам; фокус на выбранном; масштаб, панорама, «весь лист»; легенда,
  совмещённая с фильтром; ночная тема; адаптивные панели-шторки на планшете и телефоне. В 0.2.0 добавлены
  режимы представления листа (`MapViewBar`): **Домены** (агрегация), **Сообщества** (Louvain по модульности),
  **Листья** (сворачивание периферийных страниц), **Степень** (тепловая карта степеней), поисковая подсветка
  совпадений и наложение сравнения обходов; всё это клиентские представления, доступный список в «Слоях»
  повторяет текущий лист.
- **Снимки и условный обход (0.2.0).** Каждый обход сохраняет неизменяемые снимки наблюдений
  (`PageSnapshot`, `PageSnapshotLink`) с историей в досье страницы. Повторный обход отправляет
  `If-None-Match`/`If-Modified-Since`; `304` не меняет контент/хеш/дату и копирует текст и ссылки прошлого
  снимка. Доступность и свежесть хранятся отдельно от статуса проверки: **только явные 404/410** помечают
  страницу удалённой; `403/401/451/robots` — `blocked`, `429/5xx/timeout/сеть` — `temporary_error`, отмена
  или непроверенная страница — `not_checked`; ошибки не удаляют исторические узлы/рёбра и сохранённый текст.
- **Сравнение обходов и повтор (0.2.0).** Вкладка «Сравнение»: два завершённых обхода → добавленные,
  изменённые, удалённые (только подтверждённые 404/410), непроверенные и неизменные страницы, различия
  ссылок, предупреждение о частичных обходах и наложение статусов на карту. Повтор обхода — с теми же
  параметрами или через форму с изменёнными лимитами/списком URL (`POST /api/crawl/jobs/{id}/rerun`).
- **Расписания и проверка доказательств (0.2.0).** Одно расписание на исследование (интервал 15–43200 мин,
  часовой пояс, лимиты, включение/выключение, ручной «Запустить сейчас»); due-тик атомарно захватывает
  расписание и пропускает workspace с активным обходом. Вкладка «Проверка» — очередь связей с фильтрами по
  статусу/типу/методу/уверенности/датам/цитате, признаком устаревшего наблюдения и атомарными пакетными
  действиями (подтвердить, отклонить, статус, комментарий без смены статуса). Каждое событие пишется в
  `EdgeReviewEvent`; исходная AI-гипотеза сохраняет происхождение; демо — только чтение.
- **Наблюдаемость (0.2.0).** `/api/health` и `/api/system` отдают компоненты (`backend`, `database`, `redis`,
  `worker`, `scheduler`), heartbeat воркера из БД и метрики; 503 только при недоступной БД. В Redis-режиме
  без свежего heartbeat/Redis статус честно `degraded`. `/api/metrics` — счётчики и средняя длительность
  обхода. Логи — однострочный JSON с редактированием секретов (`logging_setup`). Диалог «О системе»
  показывает состояние, heartbeat и метрики.
- **Надёжность 0.2.1 (Reliability Hardening).** Очередь Redis защищена от вытеснения (`volatile-lru` только
  для cache-ключей с TTL, queue/processing — `PERSIST`), enqueue идемпотентен, потеря/перезапуск Redis
  восстанавливается сверкой с БД (`CrawlJob` — источник истины, поля `enqueued_at`/`queue_error`), воркер
  переживает временный отказ Redis. Каждым `CrawlJob` владеет один воркер через lease (`worker_id`,
  `lease_until`) с фоновым продлением; второй воркер не перехватывает живой lease, «зависшие» задания
  восстанавливаются только после истечения lease, устаревший воркер не может записать результат. Ручной
  запуск, повтор, `run-now` и планировщик используют атомарную резервацию workspace (`crawl_reservations`,
  PostgreSQL/SQLite), поэтому в workspace не может одновременно появиться два активных обхода. История,
  сравнение, снимки и вложенные ссылки требуют `workspace_id`; чужой UUID снимка/узла возвращает 404 без
  раскрытия существования. Все логи, traceback'и и структурированные события проходят единый санитайзер
  (DSN/URL с логином-паролем, IPv4/IPv6, query-параметры, заголовки, Bearer/Basic, известные секреты окружения).
- **Workspace scope связей 0.2.2 (R-06).** `GET /api/edges/{id}`, `GET /api/edges/{id}/review-history` и
  `PATCH /api/edges/{id}` требуют явный `workspace_id` (без него `422`); связь ищется по паре
  `(edge_id, workspace_id)`, чужой/несуществующий id и legacy-связь с `workspace_id = NULL` дают одинаковый
  `404`. Детали связи, evidence, локальные заголовки/описания концов и `review_events`/история принадлежат
  только запрошенному исследованию; demo-связи нельзя менять (`409`). Глобальный граф по-прежнему объединяет
  не-демо связи с provenance и `workspace_id`, не показывая локальные заголовки и legacy-связи без workspace.
  Frontend передаёт `workspace_id` из маршрута (локально) или выбранной связи (глобально) и сбрасывает старое
  досье/историю при смене исследования.
- **Аккаунты, роли и multi-user изоляция (0.3.0).** Регистрация/вход/выход, серверные cookie-сессии с
  отзывом (logout, logout-all, смена пароля отзывает остальные сессии), Argon2id-хеши паролей, CSRF-заголовок
  `X-CSRF-Token` для мутаций, rate limit на auth-эндпоинты и безопасные ошибки. Роли workspace: `owner`
  (всё, включая удаление и управление владельцами), `admin` (запись, метаданные, управление member/viewer),
  `member` (запись исследовательских данных), `viewer` (только чтение/экспорт). Все API и id-маршруты
  проверяют членство в workspace централизованно (`services/authz.py`); чужой workspace/объект → uniform 404,
  недостаточно прав → 403, demo-мутации → 409. Глобальный граф/поиск/досье объединяют только доступные
  пользователю не-демо работы; legacy-строки с `workspace_id = NULL` недоступны; worker и планировщик
  перепроверяют права инициатора задания/расписания перед выполнением. Первый зарегистрированный пользователь
  однократно получает существующие бесхозные работы 0.2.x (включая demo) как `owner`; последующие пользователи
  видят demo только для чтения и приглашаются в работы по email. Подробнее — [SECURITY.md](SECURITY.md).
- **Демо-набор.** Синтетический граф (21 объект, 35 связей, все 8 типов узлов и связей) на зарезервированных
  доменах `.example`. Явно помечен как демо, доступен только для чтения (общий read-only для всех
  аутентифицированных пользователей) и исключён из глобального атласа.
- **Необязательные интеграции.** AI-анализ через любой OpenAI-совместимый `/chat/completions` (строгая
  валидация, удаление неизвестных URL, гипотезы только с дословной цитатой, только статус `HYPOTHESIS`);
  внешний веб-поиск (`brave` / `tavily`) как подсказки для стартовых URL. Без ключей обе функции выключены,
  базовые возможности работают полностью.

## Стек

| Слой | Технологии |
| --- | --- |
| Frontend | TypeScript, React 19, Vite 8, React Router, Sigma.js 4, Graphology, lucide-react, шрифты Golos Text / Literata / JetBrains Mono (self-hosted) |
| Backend | Python 3.12+, FastAPI, Pydantic 2, SQLAlchemy 2 (async), Alembic |
| Обработка | HTTPX, selectolax 1.0 (Lexbor), Trafilatura |
| Хранилище | PostgreSQL (основной режим, Docker Compose); SQLite (локальный режим без настройки); Redis (очередь обхода и кратковременный кэш) |
| Инфраструктура | Docker Compose, `Dockerfile` (multi-stage), GitHub |

Обоснование стека и границ модульного монолита — в [ARCHITECTURE.md](ARCHITECTURE.md).

## Быстрый старт (Windows / PowerShell, локально, без Docker)

Нужны **Python 3.12+**, **Node.js 22.13+** (проверено на 22.14; `jsdom@29` в тестах требует Node ≥ 22.13) и npm.

```powershell
# 1. Backend
cd backend
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000

# 2. Frontend (в другом окне)
cd frontend
npm install
npm run build
```

После сборки фронтенда **FastAPI сам раздаёт интерфейс**: откройте <http://127.0.0.1:8000/>.
При первом запуске создаётся `backend/data/atlas.db`, применяется схема и добавляется демо-набор.

### Обновление существующей локальной базы 0.1.0 → 0.1.1

Локальный запуск 0.1.0 создавал SQLite-схему через `create_all` без записи в `alembic_version`; миграция
`0002` меняет `pages` и `workspace_nodes`, поэтому перед первым запуском 0.1.1 сделайте резервную копию и
примените Alembic из каталога `backend` (если база уже управляется Alembic и стоит на `0001`, шаг `stamp`
не нужен — проверьте через `alembic current`):

```powershell
Copy-Item data\atlas.db data\atlas-0.1.0.backup.db
.\.venv\Scripts\python.exe -m alembic current        # если таблицы alembic_version ещё нет — будет пусто
.\.venv\Scripts\python.exe -m alembic stamp 0001     # только для базы 0.1.0 без alembic_version
.\.venv\Scripts\python.exe -m alembic upgrade head
```

Если `DATABASE_URL` задан в `.env`, Alembic использует его; для разовой проверки можно задать
`ALEMBIC_DATABASE_URL`. В Docker Compose миграция выполняется автоматически при старте `app`.
Неатрибутированные старые страницы/поля `Node` сохраняются в `legacy_pages` и `legacy_node_snapshots` и в
API не показываются; существующие исследования, связи, источники, заметки и коллекции переносятся.

### Обновление существующей локальной базы 0.1.1 → 0.2.0

Миграция `0003_reliability_history_review` добавляет снимки, расписания, события проверок, heartbeat и поля
доступности/свежести; исторические `0001`/`0002` не переписываются. Перед первым запуском 0.2.0 сделайте
резервную копию и примените Alembic из каталога `backend` (существующие исследования, страницы, связи,
заметки, коллекции, задания и история проверок сохраняются; `meta.verification_history` переносится в
`edge_review_events`):

```powershell
Copy-Item data\atlas.db data\atlas-0.1.1.backup.db
.\.venv\Scripts\python.exe -m alembic current        # ожидается 0002
.\.venv\Scripts\python.exe -m alembic upgrade head   # 0002 → 0003
.\.venv\Scripts\python.exe -m alembic check          # без расхождений
```

`downgrade 0002` обратим для схемы, но удаляет снимки/расписания/события проверок — делайте backup.
После обновления пересоберите frontend (`npm run build`) и перезапустите backend.

### Обновление существующей локальной базы 0.2.0 → 0.2.1

Миграция `0004_reliability_hardening` добавляет lease/queue-поля задания (`crawl_jobs.worker_id`,
`lease_until`, `enqueued_at`, `queue_error`, индексы) и таблицу атомарных резерваций
`crawl_reservations`; исторические `0001`–`0003` не переписываются. Перед первым запуском 0.2.1 сделайте
резервную копию и примените Alembic из каталога `backend` (существующие исследования, снимки, история,
расписания и задания сохраняются; незавершённые inline-задания будут возвращены в очередь и продолжены):

```powershell
Copy-Item data\atlas.db data\atlas-0.2.0.backup.db
.\.venv\Scripts\python.exe -m alembic current        # ожидается 0003
.\.venv\Scripts\python.exe -m alembic upgrade head   # 0003 → 0004
.\.venv\Scripts\python.exe -m alembic check          # без расхождений
```

`downgrade 0003` удаляет только новые поля/таблицу 0.2.1 (резервации и lease-состояние), не затрагивая
снимки/расписания/историю 0.2.0. После обновления пересоберите frontend (`npm run build`) и перезапустите
backend.

### Обновление 0.2.1 → 0.2.2

Новая миграция **не требуется**: схема остаётся на `0004_reliability_hardening`. Изменение контракта API:
локальные запросы деталей/истории/изменения связи (`GET/PATCH /api/edges/{id}`, `GET
/api/edges/{id}/review-history`) теперь обязаны передавать `?workspace_id=<id>` (без него 422). После
обновления пересоберите frontend (`npm run build`) и перезапустите backend; существующие данные, снимки,
история проверок и резервации сохраняются.

### Обновление 0.2.2 → 0.3.0

Миграция `0005_security_multiuser_isolation` добавляет таблицы `users`, `sessions`, `workspace_members`,
`instance_state` и nullable-колонки `created_by_user_id` в `crawl_jobs`/`crawl_schedules`; существующие
данные 0.2.x сохраняются, `workspace_id = NULL` legacy-строки остаются недоступны API. После обновления
пересоберите frontend (`npm run build`), сделайте резервную копию БД и выполните Alembic из `backend`:

```powershell
Copy-Item data\atlas.db data\atlas-0.2.2.backup.db
.\.venv\Scripts\python.exe -m alembic current        # ожидается 0004
.\.venv\Scripts\python.exe -m alembic upgrade head   # 0004 → 0005
.\.venv\Scripts\python.exe -m alembic check          # без расхождений
```

При первом открытии UI зарегистрируйте первый аккаунт: он однократно становится `owner` всех существующих
рабочих областей без участников (включая demo), чтобы данные 0.2.x не потерялись. Последующие пользователи
получают только demo read-only и приглашения участников в конкретные исследования. Пароли и сессионные
cookie передаются по сети — за пределами loopback используйте HTTPS reverse-proxy и
`SESSION_COOKIE_SECURE=true`. `alembic downgrade 0004` удаляет учетные записи/сессии/членство и колонки
инициаторов, сохраняя остальные данные (после отката API снова работает без аутентификации — только для
локального восстановления).

Для разработки интерфейса с горячей перезагрузкой:

```powershell
cd frontend
npm run dev        # http://localhost:5173, /api проксируется на 127.0.0.1:8000
```

Документация API (Swagger UI) доступна на <http://127.0.0.1:8000/docs>.

### Переменные окружения

Скопируйте `.env.example` в `.env` (или `backend/.env`) и меняйте при необходимости. Секретов в репозитории нет.
Основное:

| Переменная | По умолчанию | Назначение |
| --- | --- | --- |
| `DATABASE_URL` | `sqlite+aiosqlite:///./data/atlas.db` | SQLite локально или `postgresql+asyncpg://...` |
| `CRAWLER_MODE` | `inline` | `inline` — фоновый обработчик внутри API; `redis` — очередь для `python -m app.worker` |
| `REDIS_URL` | `redis://localhost:6379/0` | Очередь обхода и кэш веб-поиска; если Redis недоступен, локальный режим работает через inline |
| `CRAWLER_USER_AGENT` | `DeepWebAtlasBot/0.1 (+local-research; respects robots.txt)` | Честный User-Agent обхода |
| `SCHEDULER_ENABLED`, `SCHEDULER_POLL_S` | `true`, `15` | Фоновый цикл расписаний в API и период опроса (сек) |
| `SCHEDULER_MIN/MAX_INTERVAL_MINUTES` | `15`, `43200` | Допустимый интервал расписания |
| `SNAPSHOT_TEXT_MAX_CHARS`, `SNAPSHOT_RETENTION_MAX_PER_PAGE` | `4000`, `0` | Выдержка в снимке; `0` — хранить всю историю (политика хранения — задел) |
| `WORKER_HEARTBEAT_INTERVAL_S`, `WORKER_HEARTBEAT_TIMEOUT_S` | `5`, `30` | Heartbeat Redis-воркера в БД и порог свежести |
| `AI_MODEL`, `OPENAI_API_KEY` | пусто | Включают AI-анализ (любой OpenAI-совместимый endpoint через `AI_BASE_URL`) |
| `SEARCH_PROVIDER`, `SEARCH_API_KEY` | пусто | Включают внешний веб-поиск (`brave` или `tavily`) |
| `ALLOW_REGISTRATION` | `true` | Разрешить публичную регистрацию; `false` — только существующие аккаунты |
| `SESSION_COOKIE_NAME`, `SESSION_TTL_HOURS` | `atlas_session`, `168` | Имя HttpOnly cookie сессии и срок жизни (часы) |
| `SESSION_COOKIE_SECURE` | `false` | `true` обязательно за HTTPS reverse-proxy (Secure cookie) |
| `AUTH_RATE_LIMIT_ENABLED`, `AUTH_RATE_LIMIT_WINDOW_S` | `true`, `300` | Встроенный лимит попыток регистрации/входа/смены пароля (в памяти процесса) |
| `AUTH_LOGIN_MAX_ATTEMPTS`, `AUTH_REGISTER_MAX_ATTEMPTS`, `AUTH_PASSWORD_MAX_ATTEMPTS` | `10`, `5`, `5` | Число попыток в окне лимита |
| `ARGON2_TIME_COST`, `ARGON2_MEMORY_COST_KIB`, `ARGON2_PARALLELISM` | `2`, `19456`, `1` | Параметры Argon2id-хеширования паролей |

Полный список — в [.env.example](.env.example).

## Запуск через Docker Compose (PostgreSQL + Redis + API + воркер)

```powershell
Copy-Item .env.example .env   # при необходимости отредактируйте
docker compose up --build
```

- `postgres` — PostgreSQL 17 (основная база).
- `redis` — Redis 8: очередь `atlas:crawl:queue` (+ `atlas:crawl:processing` для in-flight) и кэш веб-поиска.
- `app` — FastAPI + собранный фронтенд; при старте выполняет `alembic upgrade head` (`RUN_MIGRATIONS=true`),
  опрашивает расписания и обслуживает `/api/health`.
- `worker` — отдельный процесс `python -m app.worker`: `BLMOVE` из очереди в processing, запуск
  `CrawlManager`, heartbeat в БД, `ack_job`/`requeue_inflight`; обход не зависит от пользовательских
  HTTP-запросов. В Compose переданы настройки планировщика, снимков и heartbeat (см. `docker-compose.yml`).

Интерфейс: <http://127.0.0.1:8000/> (порт хоста задаётся `API_PORT`). API публикуется **только на
`127.0.0.1`** (`127.0.0.1:${API_PORT:-8000}:8000`): аутентификация и RBAC уже включены, но loopback остаётся
безопасным значением по умолчанию для локального HTTP (без TLS). Внутри Compose-сети `app` по-прежнему
слушает `0.0.0.0:8000`, так что worker, SPA и healthcheck работают без изменений; для публикации на внешние
интерфейсы используйте reverse-proxy с TLS и установите `SESSION_COOKIE_SECURE=true`. Подробнее —
[SECURITY.md](SECURITY.md).

> **Статус проверки:** локально проверены SQLite-режим, Alembic-миграции (SQLite) и весь код, включая
> браузерную проверку 0.2.0; **Docker Compose, PostgreSQL 17 и Redis 8 в этой среде в рантайме не
> запускались** (Docker daemon недоступен: `npipe:////./pipe/dockerDesktopLinuxEngine`, WSL2 не установлен).
> Проверен только `docker compose config`; реальные интеграционные тесты PostgreSQL/Redis и docker-job
> добавлены в `.github/workflows/ci.yml` и требуют запуска в CI/на машине с Docker — см. «Что проверено».

## Как пользоваться

1. **Демо-набор** открывается сразу: переключатель «Глобальный ↔ Локально» в шапке, список исследований — во
   вкладке «Исследования» слева. Демо доступно только для чтения.
2. **Создайте своё исследование** (кнопка «Новое исследование» в шапке или форма внизу вкладки «Исследования»).
3. **Запустите обход**: укажите стартовый URL и лимиты (глубина ≤ 3, страниц ≤ 50, на домен ≤ 20, задержка
   250–10 000 мс). Наблюдайте прогресс, события, паузу/продолжение/отмену. По завершении карта обновится.
4. **Исследуйте карту**: клик по узлу или связи открывает досье; «Слои» — фильтры типов, стилей связей,
   группировка по доменам, список объектов (альтернатива карте для клавиатуры) и ручное добавление объекта.
   Над листом `MapViewBar`: режимы «Лист / Домены / Сообщества / Листья / Степень» и поле «Подсветить на
   карте…» со счётчиком совпадений.
5. **Проверяйте связи**: в досье связи — источник, цитата, метод, уверенность; статус проверки меняется вручную
   и попадает в историю (`EdgeReviewEvent`). «Отклонённые» связи скрываются с листа (переключатель в «Слоях»).
   Вкладка **«Проверка»** — очередь доказательств: фильтры, устаревшие наблюдения (источник изменился или
   получил 404/410 после обнаружения связи), выбор нескольких связей и пакетные «Подтвердить», «Отклонить»,
   «Применить статус», «Комментарий» (не меняет статус). Пакет атомарен и пишет аудит по каждой связи; в
   демо-наборе кнопки отключены.
6. **Снимки и сравнение**: в досье страницы — «История снимков» (раскрытие текста/ссылок, статусы 304/ошибок,
   доступность и свежесть). Вкладка **«Сравнение»**: выберите базовый и проверяемый завершённые обходы →
   сводка и группы «добавлено / изменено / удалено (только 404/410) / не проверено / без изменений»,
   различия ссылок и наложение на карту. Отсутствие страницы из-за лимита/ошибки/таймаута — это «не
   проверено», а не удаление.
7. **Расписание и повтор**: в «Исследованиях» под формой обхода — «Расписание обхода» (URL, интервал, часовой
   пояс, лимиты; «Сохранить», «Запустить сейчас», «Удалить»). В «Прошлых обходах» — «Повторить» и
   «Параметры» (изменённые лимиты и/или список дополнительных URL).
8. **Заметки и коллекции** — во вкладке «Журнал» и в досье объекта. Экспорт исследования — JSON / Markdown.
9. **Поиск в шапке**: подсказки из сохранённого графа; `Enter` применяет запрос как фильтр листа; клик по
   подсказке открывает объект. Клавиша `/` фокусирует поиск.
10. **Легенда в нижней строке** одновременно служит фильтром по стилям связей. Кнопка «О системе» показывает
    лимиты, режим обхода, состояние AI/поиска, заявление о границах данных, состояние компонентов/воркера/
    планировщика, heartbeat и метрики.

Горячие клавиши: `/` — поиск, `Enter` — применить фильтр/выбрать подсказку, `Esc` — закрыть слой, шторку или
диалог, стрелки `←`/`→` — переключение вкладок журнала.

## Скриншоты

| | |
| --- | --- |
| ![Досье узла](docs/screenshots/desktop-node-dossier.png) | ![Досье связи](docs/screenshots/desktop-edge-dossier.png) |
| Досье узла: источник, выдержка, связи, заметки | Досье связи: провенанс, цитата, метод, статус проверки |
| ![Группировка по доменам](docs/screenshots/desktop-grouped-domains.png) | ![Ночная съёмка](docs/screenshots/desktop-night-survey.png) |
| Группировка по доменам: агрегат-группа | Ночная тема «ночная съёмка» |
| ![Реальный обход](docs/screenshots/desktop-real-crawl.png) | ![Планшет](docs/screenshots/tablet-map.png) |
| Реальный обход docs.python.org: досье загруженной страницы (125 объектов, 252 связи) | Планшет 1024×768: карта во всю ширину |
| ![Мобильная карта](docs/screenshots/mobile-map.png) | ![Мобильное досье](docs/screenshots/mobile-dossier.png) |
| Телефон 390×844: карта | Телефон 390×844: досье-шторка |

## Структура репозитория

```text
ATLAS/
├── backend/
│   ├── app/
│   │   ├── api/            # FastAPI: system, workspaces, crawl, graph, search, ai, history, review, schedules
│   │   ├── services/       # crawler, network, parser, robots, graph, demo, search, ai, export, redis_bridge,
│   │   │                   # review, scheduler, heartbeat, metrics
│   │   ├── logging_setup.py # JSON-логи с redaction секретов
│   │   ├── models.py       # SQLAlchemy-модели (включая PageSnapshot, CrawlSchedule, EdgeReviewEvent, WorkerHeartbeat)
│   │   ├── schemas.py      # Pydantic-схемы запросов
│   │   ├── config.py       # настройки из окружения (включая планировщик/heartbeat/снимки)
│   │   ├── db.py           # async engine, сессии, инициализация SQLite/PostgreSQL
│   │   ├── main.py         # create_app, lifespan (+ планировщик), раздача SPA
│   │   └── worker.py       # воркер Redis-очереди: BLMOVE/ack/requeue, heartbeat
│   ├── alembic/            # 0001_initial_schema, 0002_workspace_isolated_pages,
│   │                       # 0003_reliability_history_review (0001/0002 не переписываются)
│   ├── scripts/load_check.py  # воспроизводимый HTTP load check (stdlib)
│   ├── tests/              # pytest: API, краулер, AI, изоляция, migration_0002/0003,
│   │                       # reliability_features, infra_integration (PostgreSQL/Redis по env)
│   ├── requirements.txt    # runtime-зависимости (закреплённые версии)
│   └── requirements-dev.txt
├── frontend/
│   ├── src/
│   │   ├── api/            # типы и клиент REST API
│   │   ├── state/          # AtlasContext (состояние приложения: режимы карты, сравнение, review, расписания)
│   │   ├── lib/            # метки, форматирование, модель графа Sigma, graphViews (агрегация/сообщества/сравнение)
│   │   ├── components/     # TopBar, LeftPanel + left/* (Research, Layers, Review, Compare, Journal),
│   │   │                   # MapPlate, MapViewBar, GraphCanvas, RightPanel + dossier/*, BottomBar, SystemDialog
│   │   ├── styles/         # токены, базовые стили, контролы, раскладка, панели, досье, карта, reliability.css
│   │   └── test/           # настройка Vitest/jsdom
│   ├── scripts/a11y-audit.mjs  # axe-core через Chrome CDP (1440/1024/390, overflow, console)
│   └── package.json
├── .github/workflows/ci.yml   # backend 3.12/3.13 + PostgreSQL 17 + Redis 8, frontend, smoke, docker
├── docker/entrypoint.sh
├── docs/screenshots/       # снимки интерфейса (сделаны в реальном браузере)
├── Dockerfile, docker-compose.yml, .dockerignore, .env.example, .gitignore
├── README.md, AGENTS.md, ARCHITECTURE.md, PRODUCT_SPEC.md, DATA_MODEL.md,
│   SECURITY.md, DESIGN.md, ROADMAP.md, CHANGELOG.md
```

## Тесты и проверки

Из каталога `backend`:

```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m ruff check app tests scripts
.\.venv\Scripts\python.exe -m ruff format --check app tests scripts
.\.venv\Scripts\python.exe -m bandit -q -r app
.\.venv\Scripts\python.exe -m pip_audit --cache-dir .cache\pip-audit --progress-spinner off
```

Интеграционные тесты PostgreSQL/Redis включаются переменными `TEST_DATABASE_URL` и `TEST_REDIS_URL`; без
них два теста `tests/test_infra_integration.py` пропускаются (`skipped`). Нагрузочная проверка (только
stdlib; логинится (или регистрирует smoke-аккаунт с `--register`), создаёт и удаляет временное исследование,
внешние сайты не обходит):

```powershell
.\.venv\Scripts\python.exe scripts\load_check.py --base-url http://127.0.0.1:8000 --workspace-id demo-atlas-workspace --email smoke@example.test --password <local-password> --register --requests 80 --concurrency 4 --out ..\.cache\load-report.json
```

Из каталога `frontend`:

```powershell
npm run typecheck
npm run test
npm run build
npm run a11y         # против http://127.0.0.1:8000/ (нужен Chrome и ATLAS_A11Y_EMAIL/ATLAS_A11Y_PASSWORD)
node scripts/a11y-audit.mjs --url http://127.0.0.1:8000/ --email smoke@example.test --password <local-password> --out path\to\report.json
```

`npm run a11y` использует `axe-core` (devDependency) и Chrome через DevTools Protocol: проверяет 1440, 1024 и
390 px, отсутствие горизонтального переполнения, ошибок консоли, системный диалог и правила axe (включая
`color-contrast`). В jsdom-тестах (`npm run test`) axe запускается без `color-contrast`.

Миграции (пример для SQLite; для PostgreSQL — с `DATABASE_URL`):

```powershell
cd backend
$env:ALEMBIC_DATABASE_URL="sqlite+aiosqlite:///./data/alembic_check.db"
.\.venv\Scripts\python.exe -m alembic upgrade head
.\.venv\Scripts\python.exe -m alembic check
```

CI (`.github/workflows/ci.yml`) запускает: backend на Python 3.12 и 3.13 с сервисами `postgres:17-alpine` и
`redis:8-alpine` (ruff, bandit, pip-audit, Alembic `upgrade/check/downgrade 0004/0003/0002/upgrade`,
pytest с реальными интеграционными тестами PostgreSQL/Redis), frontend на Node 22 (typecheck, vitest+axe,
build, `npm audit`), smoke (собранный SPA на SQLite: `load_check.py` + `a11y-audit.mjs`) и Docker Compose
(`config`, `build`, `up --wait`, health/worker/Redis-проверки, `volatile-lru`/AOF и рестарт Redis с проверкой
сохранности queue-ключа).

## Что проверено, а что нет

**Проверено для 0.3.0 в этой среде (Windows, Python 3.13 venv, Node 22.14, SQLite):**

- **Backend:** `pytest` — **148 passed, 5 skipped** (skip — реальные PostgreSQL/Redis тесты
  `tests/test_infra_integration.py`, требующие `TEST_DATABASE_URL`/`TEST_REDIS_URL`; в CI они выполняются).
  В наборе: все регрессии 0.2.0–0.2.2 (SSRF/robots, краулер, снимки/сравнение, review, расписания,
  lease/резервации/очередь, изоляция workspace/edge) + новые `test_auth.py` (Argon2id, cookie-флаги, CSRF,
  logout/смена пароля/отзыв/expire, rate limit, uniform login, отсутствие секретов в логах),
  `test_membership_roles.py` (матрица owner/admin/member/viewer, последний owner, demo read-only/сброс),
  `test_multi_user_isolation.py` (A/B на всех API и id-маршрутах, attach, глобальные границы, legacy NULL,
  коллекции), `test_authz_background.py` (worker/scheduler revalidation и legacy-инициатор),
  `test_migration_0005.py`, обновлённые `test_security_headers.py` (CORS/credentials/no-store) и
  Redis-worker revalidation тест в `test_infra_integration.py`. `ruff check app tests scripts`,
  `ruff format --check`, `bandit -q -r app`, `pip-audit` — без замечаний; `docker compose config -q` и
  `--format json` (default/`API_PORT`) подтверждают loopback-публикацию `host_ip=127.0.0.1`.
- **Alembic:** на SQLite проверены `upgrade head`, `check`, `downgrade 0004` → `upgrade head` → `check`,
  downgrade `0003`/`0002` → `upgrade head`; `test_migration_0005.py` проверяет сохранение данных 0.2.x,
  одноразовое принятие workspace первым пользователем, недоступность NULL legacy-строк и обратимый
  downgrade до `0004` с повторным upgrade. Исторические `0001`–`0004` не изменялись.
- **Frontend:** `tsc --noEmit`, `vitest` — **52 passed** (включая `Auth.test.tsx`: вход/регистрация/ошибка
  входа/смена пароля/logout-all/очистка данных между пользователями/401-истечение/axe экранов входа и
  регистрации; `client.test.ts`: `credentials: 'include'`, CSRF на мутациях, обработчик 401; обновлённые
  `App.test.tsx`), production-сборка Vite; `npm audit --audit-level=high` — 0 уязвимостей.
- **Локальный smoke 0.3.0:** `backend/scripts/load_check.py` с регистрацией/логином/CSRF выполнил 20
  запросов (concurrency 2) — `passed=true`, 0 ошибок, create/read/delete workspace успешны; Chrome CDP
  axe-аудит `frontend/scripts/a11y-audit.mjs` под аутентифицированной сессией — PASS на 1440/1024/390 и в
  системном диалоге (0 нарушений, 0 ошибок консоли, без горизонтального переполнения).
- **CI 0.3.0 (GitHub Actions):** workflow обновлён (ruff/format включая `0005`, Alembic downgrade
  0004/0003/0002, backend 3.12/3.13 с PostgreSQL 17/Redis 8, frontend, smoke с auth load_check/a11y, Docker
  Compose с auth smoke/loopback/Redis restart). Результат запуска на PR фиксируется в описании PR и финальном
  отчёте.

**НЕ ПРОВЕРЕНО локально (ограничения среды; проверяется в CI):**

- **PostgreSQL 17, Redis 8 и Docker Compose локально в рантайме — NOT RUN.** Docker daemon на локальной
  машине недоступен (`npipe:////./pipe/dockerDesktopLinuxEngine`, WSL2 не установлен), локальных
  PostgreSQL/Redis нет. Реальные PostgreSQL 17/Redis 8 интеграционные тесты (включая атомарные миграции
  0005 и Redis-worker revalidation), Compose-стек и рестарт Redis выполняются в CI workflow на PR.
- **Живые AI- и веб-поиск-провайдеры (NOT RUN):** ключи не задавались; сценарии проверены с моками
  транспорта. UI-блок AI при выключенной интеграции проверен в браузере.

## Репозиторий и передача разработчику

Код опубликован на GitHub: **<https://github.com/Memovoff/deep-web-atlas>** (публичный репозиторий, ветка
`main`, тег `v0.1.0-mvp`).

```powershell
git clone https://github.com/Memovoff/deep-web-atlas.git
cd deep-web-atlas
```

С чего начать другому разработчику: [README.md](README.md) (запуск и проверки) → [AGENTS.md](AGENTS.md)
(правила и инварианты) → [ARCHITECTURE.md](ARCHITECTURE.md) (устройство). Известные ограничения и что не
проверялось — в разделах выше и в [CHANGELOG.md](CHANGELOG.md).

Чтобы отправить изменения:

```powershell
git add -A
git commit -m "…"
git push origin main
```

## Ограничения и безопасность

- Проект поддерживает **локальные аккаунты, роли и multi-user изоляцию** (`owner`/`admin`/`member`/`viewer`),
  но не содержит встроенного TLS/восстановления пароля/MFA и распределённого rate limit. Не выставляйте его в
  открытый интернет без HTTPS reverse-proxy, `SESSION_COOKIE_SECURE=true` и внешнего ограничения запросов;
  первый зарегистрированный пользователь принимает существующие бесхозные работы 0.2.x.
- Обход — только публичные HTTP(S)-ресурсы; `robots.txt`, задержки и лимиты обязательны. Подробности угроз и
  мер — в [SECURITY.md](SECURITY.md).
- Покрытие интернета не заявляется; данные ограничены выполненными обходами и ручными добавлениями.
- Снимки страниц (`PageSnapshot`) хранятся бессрочно (автоочистки нет; `SNAPSHOT_RETENTION_MAX_PER_PAGE` —
  задел политики), поэтому база растёт с каждым обходом; откат `Page` к старому снимку не предусмотрен.
- Расписание — одно на исследование, запускается API-процессом; при нескольких репликах API захват due-строки
  атомарен, но пропущенные во время простоя тики не наверстываются серией запусков (один обход на следующий
  due-тик). Расписания с cron-выражениями не поддерживаются.

## Документация

- [AGENTS.md](AGENTS.md) — правила и команды для разработчиков и AI-агентов.
- [ARCHITECTURE.md](ARCHITECTURE.md) — архитектура, потоки данных, решения и компромиссы.
- [PRODUCT_SPEC.md](PRODUCT_SPEC.md) — продукт, сценарии, объём MVP и границы.
- [DATA_MODEL.md](DATA_MODEL.md) — модель данных и правила графа.
- [SECURITY.md](SECURITY.md) — модель угроз и меры защиты.
- [DESIGN.md](DESIGN.md) — арт-направление, дизайн-система, доступность, визуальная проверка.
- [ROADMAP.md](ROADMAP.md) — планы развития.
- [CHANGELOG.md](CHANGELOG.md) — история изменений.
