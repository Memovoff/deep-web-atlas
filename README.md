<p align="center">
  <img src="docs/logo.svg" width="84" height="84" alt="Логотип DEEP WEB ATLAS — компас-роза">
</p>

<h1 align="center">DEEP WEB ATLAS</h1>

<p align="center">
  <strong>Локальный исследовательский атлас публичного веба</strong><br>
  Управляемый обход → разбор и дедупликация → граф связей с провенансом → интерактивная карта
</p>

<p align="center">
  <img alt="Версия 0.3.1" src="https://img.shields.io/badge/version-0.3.1-1e6f63?style=flat-square">
  <img alt="Python 3.12+" src="https://img.shields.io/badge/Python-3.12%2B-17212b?style=flat-square">
  <img alt="Node.js 22" src="https://img.shields.io/badge/Node.js-22-3c5870?style=flat-square">
  <img alt="PostgreSQL 17 или SQLite" src="https://img.shields.io/badge/storage-PostgreSQL%2017%20%7C%20SQLite-a47527?style=flat-square">
  <img alt="Docker Compose" src="https://img.shields.io/badge/Docker-Compose-1e6f63?style=flat-square">
</p>

**DEEP WEB ATLAS** помогает провести собственное исследование публичного веба: вы задаёте стартовые URL и
лимиты, приложение аккуратно обходит страницы, сохраняет снимки наблюдений и строит граф, где у каждой связи
видны первоисточник, цитата, метод обнаружения, дата, уверенность и статус проверки.

> **Текущая версия — 0.3.1 «Post-Merge Hardening»** (патч к 0.3.0 «Security & Multi-user Isolation»).
> Уточнён провенанс AI-цитат: цитата привязывается к фактическому источнику (`Page.final_url`/`Source.url`),
> а описания без проверяемого источника отклоняются. `robots.txt` с HTTP 429 временно запрещает обход
> (fail-closed, ограниченный `Retry-After`). В 0.3.0 добавлены локальные аккаунты, серверные cookie-сессии,
> CSRF-защита, роли `owner` / `admin` / `member` / `viewer` и изоляция исследований между пользователями.
> Локальный запуск по-прежнему работает без обязательных внешних сервисов: SQLite и встроенный обработчик
> обхода включены по умолчанию; PostgreSQL, Redis, AI и веб-поиск подключаются по мере необходимости.

> **Границы данных.** Это не зеркало интернета и не замена поисковой системе. Атлас показывает только то, что
> вы сознательно обошли, сохранили и проверили; полнота интернета не заявляется — на карте границы вашего
> обхода. Обход не обходит авторизацию, CAPTCHA и paywall, соблюдает `robots.txt` и ограничения по целям.

![DEEP WEB ATLAS: демо-набор на карте в дневной теме](docs/screenshots/desktop-atlas.png)

*Демо-набор: синтетический граф на зарезервированных доменах `.example`. Интерфейс оформлен как разворот
печатного атласа: полевой журнал слева, карта-плита в центре, досье объекта справа.*

**Разделы:** [Возможности](#возможности) · [Стек](#стек) · [Быстрый старт](#быстрый-старт) ·
[Docker Compose](#docker-compose) · [Как пользоваться](#как-пользоваться) · [Скриншоты](#скриншоты) ·
[Обновление базы](#обновление-существующей-базы) · [Переменные окружения](#переменные-окружения) ·
[Структура](#архитектура-и-структура) · [Проверки и CI](#проверки-и-ci) ·
[Безопасность](#безопасность-и-ограничения) · [О проекте](#о-проекте) · [Документация](#документация)

## Возможности

- **Управляемый обход (краулер).** Только HTTP/HTTPS; проверка `robots.txt` (RFC 9309-совместимый парсер,
  fail-closed, включая HTTP 429 с временным запретом и ограниченным `Retry-After`); блокировка localhost,
  приватных, loopback, link-local, multicast и cloud-metadata адресов
  (IPv4 и IPv6); DNS-проверка до запроса и повторная на каждом редиректе; подключение к проверенному IP с
  сохранением `Host`/TLS SNI (защита от DNS-rebinding); лимиты глубины, страниц, страниц на домен, времени,
  редиректов, размера ответа и `Content-Type`; пауза, продолжение, отмена и журнал событий.
- **Разбор, снимки и проверка доступности.** [selectolax](https://github.com/lexbor/lexbor) (Lexbor) и
  Trafilatura; нормализация URL, извлечение заголовка, описания, языка, canonical, текста и ссылок;
  дедупликация по URL и хешу текста в пределах исследования. Каждый обход сохраняет неизменяемые снимки
  `PageSnapshot` / `PageSnapshotLink`. Повторный обход отправляет `If-None-Match` / `If-Modified-Since`;
  `304` не меняет контент, хеш и дату и переиспользует прошлые снимок и ссылки. Доступность и свежесть
  хранятся отдельно от статуса проверки: **только явные HTTP 404/410** помечают страницу удалённой;
  `403/401/451/robots` — `blocked`, `429/5xx/timeout/сеть` — `temporary_error`; ошибки не удаляют
  исторические узлы, рёбра и сохранённый текст.
- **Граф с провенансом.** 8 типов узлов (`DOMAIN`, `WEBSITE`, `PAGE`, `PROJECT`, `ORGANIZATION`,
  `COMMUNITY`, `TOPIC`, `PERSON`) и агрегат `CLUSTER`; 8 типов связей (`LINKS_TO`, `SAME_DOMAIN`, `MENTIONS`,
  `ABOUT`, `AUTHORED_BY`, `REFERENCES`, `RELATED_TO`, `HYPOTHESIS`). Каждая связь хранит источник, цитату,
  метод, дату, уверенность и статус проверки. Реальные гиперссылки визуально и текстово отделены от смысловых
  связей и гипотез; `LINKS_TO`/`SAME_DOMAIN` создаёт только краулер по первоисточнику.
- **Исследования и карта.** Отдельные рабочие области со своим графом, заметками, коллекциями, обходами,
  расписанием и историей. Узел `Node` — глобальная идентичность, а контекст (`WorkspaceNode` / `Page`)
  принадлежит конкретному исследованию: повторный обход того же URL в другом исследовании не перезаписывает
  первое. Карта на **Sigma.js 4 + Graphology** с поиском, фильтрами по типам и стилям, группировкой по
  доменам, режимами представления **Домены / Сообщества / Листья / Степень**, поисковой подсветкой и
  наложением сравнения обходов; дневная и ночная темы; адаптивные панели-шторки на планшете и телефоне.
- **Проверка доказательств, сравнение и расписания.** Вкладка **«Проверка»** — очередь связей с фильтрами по
  статусу, типу, методу, уверенности, датам и цитате, признаком устаревшего наблюдения и атомарными пакетными
  действиями; каждое событие пишется в `EdgeReviewEvent`. Вкладка **«Сравнение»** показывает добавленные,
  изменённые, удалённые (только подтверждённые 404/410), неизменные и непроверенные страницы, различия ссылок
  и предупреждение о частичных обходах. Одно расписание на исследование (интервал 15–43200 минут, часовой
  пояс, лимиты, включение/выключение, ручной запуск); повтор обхода — с прежними параметрами или через форму
  с новыми лимитами и списком URL.
- **Аккаунты, роли и multi-user изоляция (0.3.0).** Регистрация, вход и выход; серверные cookie-сессии с
  отзывом (`logout`, `logout-all`, смена пароля отзывает остальные сессии и ротирует cookie); пароли —
  только Argon2id-хеши; сессионные токены хранятся как SHA-256-хеши; CSRF-заголовок `X-CSRF-Token` для
  мутаций; rate limit на auth-эндпоинты; безопасные ответы без секретов. UI не показывает ложный успех выхода:
  при сетевой ошибке/отклонённом CSRF локальные данные сохраняются, показывается ошибка и доступен повтор.
  Роли workspace: `owner` (всё, включая удаление и управление владельцами), `admin` (запись, метаданные,
  управление `member`/`viewer`), `member` (запись исследовательских данных), `viewer` (чтение и экспорт).
  Все API и id-маршруты проверяют членство через `services/authz.py`: чужой workspace или объект → uniform
  `404`, недостаточно прав → `403`, мутация demo → `409`. Изменения владельцев/ролей и фоновые проверки+
  запись сериализуются общей блокировкой строки workspace (PostgreSQL `FOR UPDATE` / SQLite write lock):
  worker перепроверяет права инициатора перед claim и после fetch, планировщик — после DNS-валидации внутри
  claim-транзакции, AI save/apply — после ответа провайдера. Первый зарегистрированный пользователь однократно
  принимает существующие бесхозные работы 0.2.x (включая demo) как `owner`; последующие пользователи видят
  demo только для чтения и приглашаются в исследования по email. Подробнее — [SECURITY.md](SECURITY.md).
- **Надёжность и наблюдаемость (0.2.1).** Redis-очередь хранит `CrawlJob id` в `queue`/`processing`
  (`BLMOVE`), enqueue идемпотентен, ключи очереди защищены от вытеснения (`PERSIST`), кэш использует TTL
  (`SETEX`). `CrawlJob` в БД — источник истины; при потере Redis или перезапуске очередь сверяется с БД.
  Заданием владеет один воркер через lease (`worker_id`, `lease_until`), lease продлевается в фоне, зависшие
  задания восстанавливаются только после истечения lease, устаревший воркер не может записать результат.
  Все пути запуска обхода используют атомарную резервацию workspace (`crawl_reservations`), поэтому в одном
  исследовании не бывает двух активных обходов. `/api/health`, `/api/system`, `/api/metrics` показывают
  компоненты, heartbeat воркера, планировщик и метрики; структурные JSON-логи проходят санитайзер секретов.
- **Демо-набор и опциональные интеграции.** Синтетический граф на доменах `.example` явно помечен как демо,
  общий и доступный только для чтения, исключён из глобального атласа. AI-анализ через любой
  OpenAI-совместимый `/chat/completions` строго валидирует JSON, удаляет неизвестные URL, создаёт только
  `HYPOTHESIS` с дословной цитатой из подтверждённого текста: `Page.text_excerpt` или сырое
  `Page.description` (URL = `Page.final_url`) либо `WorkspaceNode.description` только при отсутствии
  текущей `Page` и явной ссылке `WorkspaceNode.source_id` на `Source` того же workspace и узла. Ручное
  описание при существующей `Page` (включая `Page.description = None`) и наличие `Source` без явной
  привязки доказательством не считаются; неизвестные цитаты отклоняются, URL выбранного узла не подменяет
  источник кандидата. Внешний веб-поиск (`brave` / `tavily`) возвращает подсказки для стартовых URL. Без
  ключей обе функции выключены, базовые возможности работают полностью.

## Стек

| Слой | Технологии |
| --- | --- |
| Frontend | TypeScript, React 19, Vite 8, React Router 7, Sigma.js 4, Graphology, lucide-react; self-hosted шрифты Golos Text / Literata / JetBrains Mono |
| Backend | Python 3.12+ (Docker — 3.13), FastAPI, Pydantic 2, SQLAlchemy 2 (async), Alembic, Uvicorn |
| Обработка | HTTPX, selectolax 1.0 (Lexbor), Trafilatura |
| Хранилище | PostgreSQL 17 (основной режим, Docker Compose); SQLite (локальный режим без настройки); Redis 8 (очередь обхода и кратковременный кэш) |
| Аутентификация | Argon2id (`argon2-cffi`), HttpOnly cookie-сессии, CSRF-токен, встроенный rate limiter |
| Инфраструктура | Docker Compose, multi-stage `Dockerfile`, GitHub Actions CI |

Обоснование стека, границ модульного монолита и принятых компромиссов — в [ARCHITECTURE.md](ARCHITECTURE.md).

## Быстрый старт

### Локально без Docker (Windows / PowerShell)

Нужны **Python 3.12+**, **Node.js 22.13+** (проверено на 22.14; тестовый `jsdom@29` требует Node ≥ 22.13) и npm.

```powershell
# 1. Backend-зависимости
cd backend
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# 2. Сборка frontend (в том же окне или во втором терминале из корня ATLAS)
cd ..\frontend
npm install
npm run build

# 3. Запуск API и собранного SPA
cd ..\backend
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Откройте <http://127.0.0.1:8000/>. При первом запуске создаётся `backend/data/atlas.db`, применяется схема
SQLite и добавляется демо-набор. При первом открытии зарегистрируйте аккаунт: он станет владельцем
существующих бесхозных исследований. Swagger UI доступен на <http://127.0.0.1:8000/docs>.

Для разработки интерфейса с горячей перезагрузкой:

```powershell
cd frontend
npm run dev        # http://localhost:5173, /api проксируется на 127.0.0.1:8000
```

На Linux/macOS те же шаги выполняются с `.venv/bin/python` и `python3`; запуск backend и Vite dev-сервера
остаётся тем же. Для локального запуска не нужны Docker, PostgreSQL и Redis: используется SQLite и
`CRAWLER_MODE=inline`.

### Docker Compose

```powershell
Copy-Item .env.example .env   # при необходимости отредактируйте
docker compose up --build
```

Интерфейс: <http://127.0.0.1:8000/> (порт хоста задаётся `API_PORT`). В Compose работают:

- `postgres` — PostgreSQL 17, основная база;
- `redis` — Redis 8: очередь `atlas:crawl:queue` / `atlas:crawl:processing` и кэш веб-поиска;
- `app` — FastAPI и собранный SPA; при старте выполняет `alembic upgrade head` (`RUN_MIGRATIONS=true`),
  опрашивает расписания и обслуживает `/api/health`;
- `worker` — отдельный процесс `python -m app.worker`: забирает задания из Redis, запускает `CrawlManager`,
  пишет heartbeat в БД, подтверждает завершённые задания и восстанавливает in-flight очередь.

API публикуется **только на `127.0.0.1`** (`127.0.0.1:${API_PORT:-8000}:8000`): аутентификация и RBAC
включены, но HTTP без TLS не должен выставляться наружу. Для доступа с других машин используйте
reverse-proxy с HTTPS и установите `SESSION_COOKIE_SECURE=true`. Внутри Compose-сети `app` слушает
`0.0.0.0:8000`, чтобы worker, SPA и healthcheck работали без изменений. Подробнее — [SECURITY.md](SECURITY.md).

## Как пользоваться

1. **Демо-набор** открывается сразу: переключатель «Глобальный ↔ Локально» в шапке, список исследований — во
   вкладке «Исследования» слева. Демо доступно только для чтения.
2. **Создайте исследование** кнопкой «Новое исследование» в шапке или формой внизу вкладки «Исследования».
3. **Запустите обход**: укажите стартовый URL и лимиты (глубина ≤ 3, страниц ≤ 50, на домен ≤ 20, задержка
   250–10 000 мс). Наблюдайте прогресс, события, паузу/продолжение/отмену; после завершения карта обновится.
4. **Исследуйте карту**: клик по узлу или связи открывает досье; «Слои» — фильтры типов и стилей связей,
   группировка по доменам, доступный список объектов (альтернатива карте для клавиатуры) и ручное добавление
   объекта. Над листом `MapViewBar`: режимы «Лист / Домены / Сообщества / Листья / Степень» и поле
   «Подсветить на карте…» со счётчиком совпадений.
5. **Проверяйте связи**: в досье связи — источник, цитата, метод, уверенность; статус проверки меняется вручную
   и попадает в историю. «Отклонённые» связи скрываются с листа (переключатель в «Слоях»). Вкладка
   **«Проверка»** — очередь доказательств с фильтрами, устаревшими наблюдениями, выбором нескольких связей и
   пакетными действиями «Подтвердить», «Отклонить», «Применить статус», «Комментарий»; в демо-наборе кнопки
   отключены.
6. **Снимки и сравнение**: в досье страницы — «История снимков» (раскрытие текста и ссылок, статусы 304 и
   ошибок, доступность и свежесть). Вкладка **«Сравнение»**: выберите базовый и проверяемый завершённые обходы
   → сводка и группы «добавлено / изменено / удалено (только 404/410) / не проверено / без изменений»,
   различия ссылок и наложение на карту. Отсутствие страницы из-за лимита, ошибки или таймаута — это «не
   проверено», а не удаление.
7. **Расписание и повтор**: в «Исследованиях» под формой обхода — «Расписание обхода» (URL, интервал, часовой
   пояс, лимиты; «Сохранить», «Запустить сейчас», «Удалить»). В «Прошлых обходах» — «Повторить» и «Параметры»
   (изменённые лимиты и/или список дополнительных URL).
8. **Заметки, коллекции и экспорт** — во вкладке «Журнал» и в досье объекта; экспорт исследования в JSON и
   Markdown.
9. **Поиск в шапке**: подсказки из сохранённого графа; `Enter` применяет запрос как фильтр листа; клик по
   подсказке открывает объект. Клавиша `/` фокусирует поиск.
10. **Легенда в нижней строке** одновременно служит фильтром по стилям связей. Кнопка «О системе» показывает
    лимиты, режим обхода, состояние AI/поиска, заявление о границах данных, компоненты, heartbeat и метрики.

Горячие клавиши: `/` — поиск, `Enter` — применить фильтр или выбрать подсказку, `Esc` — закрыть слой, шторку
или диалог, стрелки `←`/`→` — переключение вкладок журнала. Профиль и выход — в меню аккаунта в шапке.

## Скриншоты

| | |
| --- | --- |
| ![Досье узла](docs/screenshots/desktop-node-dossier.png) | ![Досье связи](docs/screenshots/desktop-edge-dossier.png) |
| Досье узла: контекст, источник, связи и заметки | Досье связи: провенанс, цитата, метод и статус проверки |
| ![Группировка по доменам](docs/screenshots/desktop-grouped-domains.png) | ![Ночная съёмка](docs/screenshots/desktop-night-survey.png) |
| Группировка по доменам: агрегат-группа | Ночная тема «ночная съёмка» |
| ![Реальный обход](docs/screenshots/desktop-real-crawl.png) | ![Планшет](docs/screenshots/tablet-map.png) |
| Реальный обход docs.python.org: карта и досье загруженной страницы | Планшет 1024×768: карта во всю ширину |
| ![Мобильная карта](docs/screenshots/mobile-map.png) | ![Мобильное досье](docs/screenshots/mobile-dossier.png) |
| Телефон 390×844: карта | Телефон 390×844: досье-шторка |

Исходные снимки лежат в [`docs/screenshots/`](docs/screenshots/), логотип — [`docs/logo.svg`](docs/logo.svg).

## Обновление существующей базы

Схема меняется только через Alembic; исторические миграции `0001`–`0004` не переписываются. **Перед любым
обновлением сделайте резервную копию базы.** В Docker Compose миграции применяет entrypoint сервиса `app`
(`RUN_MIGRATIONS=true`); после обновления backend пересоберите frontend (`npm run build`) и перезапустите
сервисы. Если `DATABASE_URL` задан в `.env`, Alembic использует его; для разовой проверки можно задать
`ALEMBIC_DATABASE_URL`.

| Переход | Миграция | Что меняется |
| --- | --- | --- |
| 0.1.0 → 0.1.1 | `0002_workspace_isolated_pages` | Изоляция `pages`/`workspace_nodes`, архив неатрибутированных строк |
| 0.1.1 → 0.2.0 | `0003_reliability_history_review` | Снимки, расписания, события проверок, heartbeat, доступность/свежесть |
| 0.2.0 → 0.2.1 | `0004_reliability_hardening` | Lease/queue-поля заданий и таблица резерваций `crawl_reservations` |
| 0.2.1 → 0.2.2 | не требуется | Контракт Edge API требует `?workspace_id=<id>` |
| 0.2.2 → 0.3.0 | `0005_security_multiuser_isolation` | Пользователи, сессии, участники, `instance_state`, инициаторы заданий |
| 0.3.0 → 0.3.1 | не требуется | Провенанс AI-цитат и fail-closed `robots.txt` HTTP 429; схема не меняется |

### 0.3.0 → 0.3.1

Новая миграция **не требуется**: схема остаётся на `0005_security_multiuser_isolation`. Патч исправляет
атрибуцию цитат AI-гипотез: учитывается фактическое поле-источник (`Page.text_excerpt`, сырое
`Page.description`, либо `WorkspaceNode.description` только без текущей `Page` и с явной ссылкой
`WorkspaceNode.source_id` на `Source` того же workspace/узла), а ручные описания без доказуемого источника
отклоняются. Также исправлена обработка HTTP 429 при загрузке `robots.txt` (fail-closed с коротким временным
кэшем и ограниченным `Retry-After`). После обновления пересоберите frontend (`npm run build`) и перезапустите
backend.

### 0.2.2 → 0.3.0

Миграция `0005_security_multiuser_isolation` добавляет таблицы `users`, `sessions`, `workspace_members`,
`instance_state` и nullable-колонки `created_by_user_id` в `crawl_jobs`/`crawl_schedules`. Существующие данные
0.2.x сохраняются; legacy-строки с `workspace_id = NULL` остаются недоступны API. После обновления пересоберите
frontend, сделайте резервную копию БД и выполните Alembic из `backend`:

```powershell
Copy-Item data\atlas.db data\atlas-0.2.2.backup.db
.\.venv\Scripts\python.exe -m alembic current        # ожидается 0004
.\.venv\Scripts\python.exe -m alembic upgrade head   # 0004 → 0005
.\.venv\Scripts\python.exe -m alembic check          # без расхождений
```

При первом открытии UI зарегистрируйте первый аккаунт: он однократно становится `owner` всех существующих
рабочих областей без участников (включая demo), чтобы данные 0.2.x не потерялись. Последующие пользователи
получают только demo read-only и приглашения в конкретные исследования. Пароли и сессионные cookie передаются
по сети — за пределами loopback используйте HTTPS reverse-proxy и `SESSION_COOKIE_SECURE=true`.
`alembic downgrade 0004` удаляет учётные записи, сессии, членство и колонки инициаторов, сохраняя остальные
данные; после отката API снова работает без аутентификации — только для локального восстановления.

### 0.2.1 → 0.2.2

Новая миграция **не требуется**: схема остаётся на `0004_reliability_hardening`. Изменение контракта API:
`GET/PATCH /api/edges/{id}` и `GET /api/edges/{id}/review-history` теперь обязаны передавать
`?workspace_id=<id>` (без него `422`). После обновления пересоберите frontend (`npm run build`) и перезапустите
backend; существующие данные, снимки, история проверок и резервации сохраняются.

### 0.2.0 → 0.2.1

Миграция `0004_reliability_hardening` добавляет lease/queue-поля задания (`crawl_jobs.worker_id`,
`lease_until`, `enqueued_at`, `queue_error`, индексы) и таблицу атомарных резерваций `crawl_reservations`;
исторические `0001`–`0003` не переписываются. Существующие исследования, снимки, история, расписания и задания
сохраняются; незавершённые inline-задания возвращаются в очередь и продолжаются:

```powershell
Copy-Item data\atlas.db data\atlas-0.2.0.backup.db
.\.venv\Scripts\python.exe -m alembic current        # ожидается 0003
.\.venv\Scripts\python.exe -m alembic upgrade head   # 0003 → 0004
.\.venv\Scripts\python.exe -m alembic check          # без расхождений
```

`downgrade 0003` удаляет только новые поля и таблицу резерваций 0.2.1, не затрагивая снимки, расписания и
историю 0.2.0. После обновления пересоберите frontend и перезапустите backend.

### 0.1.1 → 0.2.0

Миграция `0003_reliability_history_review` добавляет снимки, расписания, события проверок, heartbeat и поля
доступности/свежести; исторические `0001`/`0002` не переписываются. Существующие исследования, страницы,
связи, заметки, коллекции, задания и история проверок сохраняются; `meta.verification_history` переносится в
`edge_review_events`:

```powershell
Copy-Item data\atlas.db data\atlas-0.1.1.backup.db
.\.venv\Scripts\python.exe -m alembic current        # ожидается 0002
.\.venv\Scripts\python.exe -m alembic upgrade head   # 0002 → 0003
.\.venv\Scripts\python.exe -m alembic check          # без расхождений
```

`downgrade 0002` обратим для схемы, но удаляет снимки, расписания и события проверок — делайте backup. После
обновления пересоберите frontend и перезапустите backend.

### 0.1.0 → 0.1.1

Локальный запуск 0.1.0 создавал SQLite-схему через `create_all` без записи в `alembic_version`; миграция
`0002` меняет `pages` и `workspace_nodes`, поэтому перед первым запуском 0.1.1 сделайте резервную копию и
примените Alembic из `backend` (если база уже управляется Alembic и стоит на `0001`, шаг `stamp` не нужен —
проверьте через `alembic current`):

```powershell
Copy-Item data\atlas.db data\atlas-0.1.0.backup.db
.\.venv\Scripts\python.exe -m alembic current        # если таблицы alembic_version ещё нет — будет пусто
.\.venv\Scripts\python.exe -m alembic stamp 0001     # только для базы 0.1.0 без alembic_version
.\.venv\Scripts\python.exe -m alembic upgrade head
```

Неатрибутированные старые страницы и поля `Node` сохраняются в `legacy_pages` и `legacy_node_snapshots` и в API
не показываются; существующие исследования, связи, источники, заметки и коллекции переносятся.

## Переменные окружения

Скопируйте [`.env.example`](.env.example) в `.env` (или `backend/.env`) и меняйте при необходимости. Секретов в
репозитории нет. Основное:

| Переменная | По умолчанию | Назначение |
| --- | --- | --- |
| `DATABASE_URL` | `sqlite+aiosqlite:///./data/atlas.db` | SQLite локально или `postgresql+asyncpg://...` |
| `CRAWLER_MODE` | `inline` | `inline` — обработчик внутри API; `redis` — очередь для `python -m app.worker` |
| `REDIS_URL` | `redis://localhost:6379/0` | Очередь обхода и кэш веб-поиска; при недоступности Redis локальный режим работает через inline |
| `CORS_ORIGINS` | `http://localhost:5173,http://127.0.0.1:5173` | Allowlist origins для CORS с credentials; в Compose пусто (same-origin) |
| `CRAWLER_USER_AGENT` | `DeepWebAtlasBot/0.1 (+local-research; respects robots.txt)` | User-Agent обхода |
| `SCHEDULER_ENABLED`, `SCHEDULER_POLL_S` | `true`, `15` | Фоновый цикл расписаний в API и период опроса (сек) |
| `SCHEDULER_MIN_INTERVAL_MINUTES`, `SCHEDULER_MAX_INTERVAL_MINUTES` | `15`, `43200` | Допустимый интервал расписания |
| `SNAPSHOT_TEXT_MAX_CHARS`, `SNAPSHOT_RETENTION_MAX_PER_PAGE` | `4000`, `0` | Выдержка в снимке; `0` — хранить всю историю (политика хранения — задел) |
| `WORKER_HEARTBEAT_INTERVAL_S`, `WORKER_HEARTBEAT_TIMEOUT_S` | `5`, `30` | Heartbeat Redis-воркера в БД и порог свежести |
| `AI_MODEL`, `OPENAI_API_KEY` | пусто | Включают AI-анализ (OpenAI-совместимый endpoint через `AI_BASE_URL`) |
| `SEARCH_PROVIDER`, `SEARCH_API_KEY` | пусто | Включают внешний веб-поиск (`brave` или `tavily`) |
| `ALLOW_REGISTRATION` | `true` | Разрешить публичную регистрацию; `false` — только существующие аккаунты |
| `SESSION_COOKIE_NAME`, `SESSION_TTL_HOURS` | `atlas_session`, `168` | Имя HttpOnly cookie сессии и срок жизни (часы) |
| `SESSION_COOKIE_SECURE` | `false` | `true` обязательно за HTTPS reverse-proxy (Secure cookie) |
| `AUTH_RATE_LIMIT_ENABLED`, `AUTH_RATE_LIMIT_WINDOW_S` | `true`, `300` | Встроенный лимит попыток регистрации, входа и смены пароля (в памяти процесса) |
| `AUTH_LOGIN_MAX_ATTEMPTS`, `AUTH_REGISTER_MAX_ATTEMPTS`, `AUTH_PASSWORD_MAX_ATTEMPTS` | `10`, `5`, `5` | Число попыток в окне лимита |
| `ARGON2_TIME_COST`, `ARGON2_MEMORY_COST_KIB`, `ARGON2_PARALLELISM` | `2`, `19456`, `1` | Параметры Argon2id-хеширования паролей |

Полный список — в [`.env.example`](.env.example).

## Архитектура и структура

```text
Браузер (React SPA) ──/api──▶ FastAPI ──▶ PostgreSQL / SQLite
                                  │
                                  ├─▶ Redis queue (CrawlJob id) ─▶ app.worker ─▶ SafeFetcher ─▶ parser
                                  │                                         └─▶ граф, снимки, провенанс
                                  ├─▶ планировщик расписаний (в процессе API)
                                  └─▶ опционально AI / web search
```

В локальном режиме `CRAWLER_MODE=inline` обработчик обхода работает в процессе API и не требует Redis;
в Docker Compose API и отдельный воркер обмениваются заданиями через Redis, а источником истины остаётся БД.

```text
ATLAS/
├── backend/
│   ├── app/
│   │   ├── api/                 # system, auth, workspaces, crawl, graph, search, ai, history, review, schedules, deps
│   │   ├── services/            # crawler, network, parser, robots, graph, demo, search, ai, export, scheduler,
│   │   │                        # leases, reservations, queue_recovery, auth, authz, passwords, rate_limit, ...
│   │   ├── models.py            # SQLAlchemy-модели: граф, снимки, задания, расписания, пользователи, сессии
│   │   ├── schemas.py           # Pydantic-схемы запросов
│   │   ├── config.py            # настройки из окружения
│   │   ├── db.py                # async engine, сессии, инициализация SQLite/PostgreSQL
│   │   ├── main.py              # create_app, lifespan, CORS/security headers, раздача SPA
│   │   ├── logging_setup.py     # JSON-логи и санитайзер секретов
│   │   └── worker.py            # python -m app.worker
│   ├── alembic/versions/        # 0001_initial_schema … 0005_security_multiuser_isolation
│   ├── scripts/load_check.py    # воспроизводимый HTTP load/smoke check (stdlib)
│   ├── tests/                   # pytest: API, auth, RBAC/изоляция, краулер, надёжность, миграции, infra_integration
│   ├── requirements.txt         # runtime-зависимости (закреплённые версии)
│   └── requirements-dev.txt
├── frontend/
│   ├── src/
│   │   ├── api/                 # client.ts, types.ts
│   │   ├── state/AtlasContext.tsx
│   │   ├── lib/                 # graphModel, graphViews, labels, format, keys, viewApi
│   │   ├── components/          # AuthScreen, AccountDialog, TopBar, panels, MapPlate, GraphCanvas, досье
│   │   ├── styles/              # tokens, base, controls, layout, panels, dossier, graph, reliability, auth
│   │   └── test/setup.ts
│   ├── scripts/a11y-audit.mjs   # axe-core через Chrome CDP (1440/1024/390, overflow, console)
│   └── package.json
├── docs/logo.svg
├── docs/screenshots/            # снимки интерфейса из реального браузера
├── .github/workflows/ci.yml
├── docker/entrypoint.sh
├── Dockerfile
├── docker-compose.yml
├── .env.example
└── README.md, AGENTS.md, ARCHITECTURE.md, PRODUCT_SPEC.md, DATA_MODEL.md,
    SECURITY.md, DESIGN.md, ROADMAP.md, CHANGELOG.md
```

## Проверки и CI

### Backend

Из каталога `backend` (для тестов и линтеров нужны dev-зависимости:
`.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt`):

```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m ruff check app tests scripts
.\.venv\Scripts\python.exe -m ruff format --check app tests scripts
.\.venv\Scripts\python.exe -m bandit -q -r app
.\.venv\Scripts\python.exe -m pip_audit --cache-dir .cache\pip-audit --progress-spinner off
```

Интеграционные тесты PostgreSQL/Redis включаются переменными `TEST_DATABASE_URL` и `TEST_REDIS_URL`; без
них `tests/test_infra_integration.py` пропускает соответствующие проверки. Миграции на временной SQLite-базе:

```powershell
cd backend
$env:ALEMBIC_DATABASE_URL="sqlite+aiosqlite:///./data/alembic_check.db"
.\.venv\Scripts\python.exe -m alembic upgrade head
.\.venv\Scripts\python.exe -m alembic check
```

Нагрузочная проверка (только stdlib; логинится или регистрирует smoke-аккаунт с `--register`, создаёт и
удаляет временное исследование, внешние сайты не обходит):

```powershell
.\.venv\Scripts\python.exe scripts\load_check.py --base-url http://127.0.0.1:8000 --workspace-id demo-atlas-workspace --email smoke@example.test --password <local-password> --register --requests 80 --concurrency 4 --out ..\.cache\load-report.json
```

### Frontend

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

### GitHub Actions

Workflow [`.github/workflows/ci.yml`](.github/workflows/ci.yml) запускает четыре группы проверок:

- **Backend** на Python 3.12 и 3.13 с сервисами `postgres:17-alpine` и `redis:8-alpine`: ruff/format, bandit,
  pip-audit, Alembic `upgrade head` / `check` / `downgrade 0004` / `0003` / `0002` с повторным `upgrade`,
  `pytest` включая реальные PostgreSQL/Redis интеграционные тесты.
- **Frontend** на Node 22: `npm ci`, typecheck, Vitest + axe, production-сборка, `npm audit --audit-level=high`.
- **Smoke**: собранный SPA на SQLite с auth; `load_check.py` и браузерный аудит `a11y-audit.mjs`; отчёты
  загружаются артефактами.
- **Docker Compose**: проверка loopback-публикации (`127.0.0.1`), сборка и запуск PostgreSQL 17 + Redis 8 +
  app + worker, healthcheck, auth-smoke, проверка `volatile-lru`/AOF и сохранности очереди после рестарта Redis.

Локально без Docker проверяются SQLite-режим, inline-воркер и миграции SQLite; реальные PostgreSQL 17, Redis 8
и Compose проверяются в CI на машине с Docker.

#### Рекомендуемая защита ветки `main` (настраивается вручную)

На момент 0.3.1 ветка `main` не защищена (`protected=false`). Настройки GitHub из репозитория не меняются;
владельцу репозитория рекомендуется включить Ruleset или Branch Protection rule для `main`:

- требовать изменения только через pull request (запрет прямого push в `main`);
- требовать, чтобы ветка была актуальна относительно `main` перед merge (Require branches to be up to date);
- требовать успешного прохождения всех пяти CI-проверок (status checks), привязанных к приложению GitHub Actions:
  - `Backend · Python 3.12 · PostgreSQL 17 + Redis 8`
  - `Backend · Python 3.13 · PostgreSQL 17 + Redis 8`
  - `Frontend · Node 22`
  - `Smoke · load check + browser accessibility (axe)`
  - `Docker Compose · PostgreSQL 17 + Redis 8 + app + worker`
- запретить force push и удаление ветки `main`; не включать bypass для администраторов (или минимизировать его).

## Безопасность и ограничения

- **Аутентификация и сессии.** Пароли хранятся только как Argon2id-хеши; сессионные токены — как SHA-256-хеши.
  Cookie `atlas_session` — `HttpOnly`, `SameSite=Lax`, `Path=/`, `Secure` при `SESSION_COOKIE_SECURE=true`.
  Все изменяющие запросы защищённых маршрутов требуют `X-CSRF-Token`; CORS — только allowlist с credentials,
  без wildcard (значения `*` и не-HTTP origins отклоняются при загрузке настроек). Подробная модель угроз и
  меры — в [SECURITY.md](SECURITY.md).
- **RBAC и изоляция.** В workspace всегда остаётся хотя бы один `owner`; изменения состава/ролей, фоновые
  проверки+запись и все синхронные workspace write-маршруты (заметки, коллекции, ручные узлы/связи, состояние
  обхода, расписания, review batch, edge PATCH, workspace/demo, участники, AI save/apply) сериализуются общей
  блокировкой строки workspace с повторной авторизацией под ней и удержанием до commit; id-only маршруты
  перезагружают ресурс после взятия блокировки. Исключения — login/logout/logout-all/change-password/sessions
  (аккаунт/сессии), создание новой работы и read-only запросы; register принимает бесхозные workspace под
  `instance_state` claim и workspace lock. Чужой объект и несуществующий объект возвращают одинаковый `404`;
  demo-мутации отклоняются с `409`.
  Если отзыв прав фиксируется первым, worker не сохраняет результат и переводит job в `failed` с событием
  `job_authorization_revoked`, scheduler отключает расписание, а AI возвращает `403` без сохранения. Если
  синхронная запись получила блокировку первой, отзыв ждёт её commit. Поэтому заметки и коллекции не получают
  изменений от уже отозванного пользователя; служебные статусы job и расписания при безопасной остановке
  могут измениться.
- **Развёртывание.** Проект не содержит встроенного TLS, восстановления пароля, подтверждения email и MFA;
  rate limit auth-эндпоинтов хранится в памяти процесса и не является распределённым. Не выставляйте API в
  открытый интернет без HTTPS reverse-proxy, `SESSION_COOKIE_SECURE=true` и внешнего ограничения запросов;
  для нескольких реплик API добавьте общий rate limit на edge. Swagger UI `/docs` предназначен для локальной
  разработки — в публичном развёртывании закройте его на reverse-proxy.
- **Первый пользователь.** Первый зарегистрированный аккаунт однократно принимает все существующие
  бесхозные workspace 0.2.x (включая demo) как `owner`; последующие пользователи получают demo только для
  чтения и приглашения в конкретные исследования. Legacy-строки с `workspace_id = NULL` недоступны API и
  сохраняются только для восстановления.
- **Данные и обход.** Обход — только публичные HTTP(S)-ресурсы; `robots.txt`, задержки и лимиты обязательны.
  Покрытие интернета не заявляется; данные ограничены выполненными обходами и ручными добавлениями. Снимки
  `PageSnapshot` хранятся бессрочно (автоочистки нет; `SNAPSHOT_RETENTION_MAX_PER_PAGE` — задел политики),
  поэтому база растёт с каждым обходом; откат `Page` к старому снимку не предусмотрен.
- **Расписания и AI.** Расписание — одно на исследование, запускается процессом API; при нескольких репликах
  захват due-строки атомарен, но пропущенные во время простоя тики не наверстываются серией запусков.
  Cron-выражения не поддерживаются. AI и веб-поиск опциональны и требуют ключей; при их использовании
  выбранные данные отправляются внешнему провайдеру.

## О проекте

**DEEP WEB ATLAS — локальный исследовательский атлас публичного веба: управляемый обход, граф связей с
провенансом и интерактивная карта.** Текущая версия — 0.3.1 «Post-Merge Hardening» (база 0.3.0 «Security &
Multi-user Isolation»). Проект развивается как модульный монолит: FastAPI и React SPA, SQLite для локального
запуска без настройки, PostgreSQL 17 и Redis 8 для Docker Compose. Исходный код:
<https://github.com/Memovoff/deep-web-atlas> (ветка по умолчанию `main`, тег MVP `v0.1.0-mvp`).

```powershell
git clone https://github.com/Memovoff/deep-web-atlas.git
cd deep-web-atlas
```

Новому разработчику стоит начать с [AGENTS.md](AGENTS.md) (правила и инварианты), затем
[ARCHITECTURE.md](ARCHITECTURE.md) (устройство и потоки данных) и [SECURITY.md](SECURITY.md) (модель угроз).
Перед отправкой изменений убедитесь, что ветка не `main`, и создайте отдельную feature-ветку; изменения
попадают в `main` через pull request после прохождения CI.

## Документация

- [AGENTS.md](AGENTS.md) — правила, команды и инварианты для разработчиков и AI-агентов.
- [ARCHITECTURE.md](ARCHITECTURE.md) — архитектура, потоки данных, решения и компромиссы.
- [PRODUCT_SPEC.md](PRODUCT_SPEC.md) — продукт, сценарии, объём MVP и границы.
- [DATA_MODEL.md](DATA_MODEL.md) — модель данных и правила графа.
- [SECURITY.md](SECURITY.md) — модель угроз, аутентификация, RBAC и меры защиты.
- [DESIGN.md](DESIGN.md) — арт-направление, дизайн-система, доступность и визуальная проверка.
- [ROADMAP.md](ROADMAP.md) — планы развития.
- [CHANGELOG.md](CHANGELOG.md) — история изменений.
