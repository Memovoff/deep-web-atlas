# DEEP WEB ATLAS

**Локальный исследовательский атлас публичного веба.** Управляемый обход сайтов → разбор и дедупликация
страниц → граф связей с доказательствами → интерактивная карта, где у каждой связи виден первоисточник,
метод обнаружения, дата, уверенность и статус проверки.

Версия: **0.1.0-mvp** · Интерфейс на русском языке · Локальный запуск без обязательных внешних сервисов.
**Репозиторий:** <https://github.com/Memovoff/deep-web-atlas> (ветка `main`, тег `v0.1.0-mvp`).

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
  Узлы общие для атласа, связи и доказательства принадлежат рабочей области. Ручное добавление смысловых
  узлов и связей, смена статуса проверки с историей, экспорт в JSON и Markdown.
- **Карта (Sigma.js 4 + Graphology).** Центральная «плита» карты, панель журнала слева и досье объекта
  справа; поиск по сохранённому графу с быстрым переходом и фильтром листа; фильтры по типам объектов и
  стилям связей; группировка по доменам; фокус на выбранном; масштаб, панорама, «весь лист»; легенда,
  совмещённая с фильтром; ночная тема; адаптивные панели-шторки на планшете и телефоне.
- **Демо-набор.** Синтетический граф (21 объект, 35 связей, все 8 типов узлов и связей) на зарезервированных
  доменах `.example`. Явно помечен как демо, доступен только для чтения и исключён из глобального атласа.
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
| `AI_MODEL`, `OPENAI_API_KEY` | пусто | Включают AI-анализ (любой OpenAI-совместимый endpoint через `AI_BASE_URL`) |
| `SEARCH_PROVIDER`, `SEARCH_API_KEY` | пусто | Включают внешний веб-поиск (`brave` или `tavily`) |

Полный список — в [.env.example](.env.example).

## Запуск через Docker Compose (PostgreSQL + Redis + API + воркер)

```powershell
Copy-Item .env.example .env   # при необходимости отредактируйте
docker compose up --build
```

- `postgres` — PostgreSQL 17 (основная база).
- `redis` — Redis 8: очередь `atlas:crawl:queue` и кэш веб-поиска.
- `app` — FastAPI + собранный фронтенд; при старте выполняет `alembic upgrade head` (`RUN_MIGRATIONS=true`).
- `worker` — отдельный процесс `python -m app.worker`, забирает задания обхода из Redis; обход не зависит от
  пользовательских HTTP-запросов.

Интерфейс: <http://127.0.0.1:8000/>.

> **Статус проверки:** локально проверены SQLite-режим, Alembic-миграции (SQLite) и весь код; **Docker Compose,
> PostgreSQL и Redis в этой среде не запускались** (нет Docker daemon / сервисов). Конфигурация написана, но
> требует проверки на машине с Docker — см. «Что проверено» ниже.

## Как пользоваться

1. **Демо-набор** открывается сразу: переключатель «Глобальный ↔ Локально» в шапке, список исследований — во
   вкладке «Исследования» слева. Демо доступно только для чтения.
2. **Создайте своё исследование** (кнопка «Новое исследование» в шапке или форма внизу вкладки «Исследования»).
3. **Запустите обход**: укажите стартовый URL и лимиты (глубина ≤ 3, страниц ≤ 50, на домен ≤ 20, задержка
   250–10 000 мс). Наблюдайте прогресс, события, паузу/продолжение/отмену. По завершении карта обновится.
4. **Исследуйте карту**: клик по узлу или связи открывает досье; «Слои» — фильтры типов, стилей связей,
   группировка по доменам, список объектов (альтернатива карте для клавиатуры) и ручное добавление объекта.
5. **Проверяйте связи**: в досье связи — источник, цитата, метод, уверенность; статус проверки меняется вручную
   и попадает в историю. «Отклонённые» связи скрываются с листа (переключатель в «Слоях»).
6. **Заметки и коллекции** — во вкладке «Журнал» и в досье объекта. Экспорт исследования — JSON / Markdown.
7. **Поиск в шапке**: подсказки из сохранённого графа; `Enter` применяет запрос как фильтр листа; клик по
   подсказке открывает объект. Клавиша `/` фокусирует поиск.
8. **Легенда в нижней строке** одновременно служит фильтром по стилям связей. Кнопка «О системе» показывает
   лимиты, режим обхода, состояние AI/поиска и заявление о границах данных.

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
│   │   ├── api/            # FastAPI-роутеры: system, workspaces, crawl, graph, search, ai
│   │   ├── services/       # crawler, network, parser, robots, graph, demo, search, ai, export, redis_bridge
│   │   ├── models.py       # SQLAlchemy-модели
│   │   ├── schemas.py      # Pydantic-схемы запросов
│   │   ├── config.py       # настройки из окружения
│   │   ├── db.py           # async engine, сессии, инициализация SQLite/PostgreSQL
│   │   ├── main.py         # create_app, lifespan, раздача SPA
│   │   └── worker.py       # автономный воркер очереди Redis
│   ├── alembic/            # миграции (0001_initial_schema)
│   ├── tests/              # pytest: 91 тест
│   ├── requirements.txt    # runtime-зависимости (закреплённые версии)
│   └── requirements-dev.txt
├── frontend/
│   ├── src/
│   │   ├── api/            # типы и клиент REST API
│   │   ├── state/          # AtlasContext (состояние приложения)
│   │   ├── lib/            # метки, форматирование, модель графа Sigma, ключи
│   │   ├── components/     # TopBar, LeftPanel, MapPlate, GraphCanvas, RightPanel, BottomBar, досье, поиск
│   │   ├── styles/         # токены, базовые стили, контролы, раскладка, панели, досье, карта
│   │   └── test/           # настройка Vitest/jsdom
│   └── package.json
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
.\.venv\Scripts\python.exe -m ruff check app tests
.\.venv\Scripts\python.exe -m bandit -q -r app
.\.venv\Scripts\python.exe -m pip_audit --cache-dir .cache\pip-audit --progress-spinner off
```

Из каталога `frontend`:

```powershell
npm run typecheck
npm run test
npm run build
```

Миграции (пример для SQLite; для PostgreSQL — с `DATABASE_URL`):

```powershell
cd backend
$env:ALEMBIC_DATABASE_URL="sqlite+aiosqlite:///./data/alembic_check.db"
.\.venv\Scripts\python.exe -m alembic upgrade head
.\.venv\Scripts\python.exe -m alembic check
```

## Что проверено, а что нет

**Проверено в этой среде (Windows, Python 3.12 / 3.13-совместимый код, Node 22.14, Chrome headless):**

- 91 backend-тест (`pytest`): API, SSRF-защита, robots, краулер на фейковом fetcher, AI на моках, экспорт,
  прагмы SQLite, заголовки безопасности; `ruff check`, `bandit`, `pip-audit` — без замечаний.
- Alembic: `upgrade head` → `check` (нет расхождений) → `downgrade base` → повторный `upgrade head` на SQLite.
- Frontend: `tsc --noEmit`, `vitest` (19 тестов: форматирование, модель графа, интеграционные сценарии UI с
  подменённым API и canvas), production-сборка Vite; `npm audit` — 0 уязвимостей (включая dev-зависимости).
- Ручная проверка API и интерфейса в реальном Chrome (CDP): десктоп 1440×900, планшет 1024×768, телефон 390×844;
  клики по узлам и связям на WebGL-карте, масштаб/панорама, группировка, ночная тема, поиск, фильтр, досье,
  шторки, диалог «О системе», отсутствие ошибок в консоли.
- **Реальный обход публичных сайтов**: `example.com` (через API) и `docs.python.org/3/tutorial/...`
  (через интерфейс, 125 объектов / 252 связи за 4 страницы; часть страниц не загрузилась из-за нестабильного
  DNS в среде — это честно отражено в журнале обхода).
- Исправлена и покрыта тестом проблема SQLite на Windows: `PRAGMA temp_store=MEMORY` + WAL один раз при старте
  + `busy_timeout`, иначе при больших страницах и недоступном `%TEMP%` возникала ошибка `unable to open database file`.

**Не проверено локально (ограничения среды):**

- **PostgreSQL, Redis и Docker Compose в рантайме.** Docker-демон, PostgreSQL и Redis в среде отсутствуют.
  Код и конфигурация для них написаны; миграции проверены только на SQLite. Redis-очередь и воркер проверены
  юнит-тестами с моками. Перед продакшеном запустите `docker compose up --build` на машине с Docker.
- **Живые AI- и веб-поиск-провайдеры.** Не задавались ключи; сценарии проверены с моками транспорта. UI-блок AI
  при выключенной интеграции проверен в браузере; включённый режим — тестами API/сервиса.

## Репозиторий и передача разработчику

Код опубликован на GitHub: **<https://github.com/Memovoff/deep-web-atlas>** (публичный репозиторий, ветка
`main`, тег `v0.1.0-mvp`). Внешний каталог `D:\all project\Code` содержит посторонние файлы и в репозиторий не
входит.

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

- Проект рассчитан на **локальное использование одним исследователем**: аутентификации и разграничения доступа
  нет, поэтому не выставляйте его в открытый интернет без обратного прокси с аутентификацией.
- Обход — только публичные HTTP(S)-ресурсы; `robots.txt`, задержки и лимиты обязательны. Подробности угроз и
  мер — в [SECURITY.md](SECURITY.md).
- Покрытие интернета не заявляется; данные ограничены выполненными обходами и ручными добавлениями.

## Документация

- [AGENTS.md](AGENTS.md) — правила и команды для разработчиков и AI-агентов.
- [ARCHITECTURE.md](ARCHITECTURE.md) — архитектура, потоки данных, решения и компромиссы.
- [PRODUCT_SPEC.md](PRODUCT_SPEC.md) — продукт, сценарии, объём MVP и границы.
- [DATA_MODEL.md](DATA_MODEL.md) — модель данных и правила графа.
- [SECURITY.md](SECURITY.md) — модель угроз и меры защиты.
- [DESIGN.md](DESIGN.md) — арт-направление, дизайн-система, доступность, визуальная проверка.
- [ROADMAP.md](ROADMAP.md) — планы развития.
- [CHANGELOG.md](CHANGELOG.md) — история изменений.
