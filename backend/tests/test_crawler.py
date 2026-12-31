from __future__ import annotations

import asyncio
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlsplit

import httpx

from app.config import Settings
from app.models import Page
from app.services import robots as robots_service
from app.services.crawler import CrawlManager
from app.services.network import FetchError, FetchResult, is_forbidden_hostname, is_forbidden_ip
from app.services.redis_bridge import RedisBridge
from app.services.robots import TRANSIENT_ROBOTS_TTL_S
from app.worker import run_worker
from tests.conftest import create_workspace, make_settings, running_client


def html_page(title: str, paragraphs: list[str], links: list[tuple[str, str]] | None = None) -> str:
    body = "".join(f"<p>{text}</p>" for text in paragraphs)
    anchors = "".join(f'<a href="{href}">{text}</a> ' for href, text in (links or []))
    return (
        "<!doctype html><html lang='ru'><head>"
        f"<title>{title}</title><meta name='description' content='{title} — описание'>"
        "</head><body><main>"
        f"<h1>{title}</h1>{body}<div>{anchors}</div>"
        "</main></body></html>"
    )


FILLER_A = (
    "Открытые данные о качестве воздуха помогают исследователям проверять гипотезы и "
    "сравнивать наблюдения городских станций мониторинга. "
) * 5
FILLER_B = (
    "Сообщество гражданских исследователей публикует методику измерений, описывает датчики "
    "и объясняет, как готовить воспроизводимые отчёты о состоянии окружающей среды. "
) * 5


class FakeCrawlerFetcher:
    """In-memory stand-in for SafeFetcher (the SSRF boundary is tested separately)."""

    def __init__(
        self,
        pages: dict[str, dict[str, Any]] | None = None,
        robots: dict[str, str] | None = None,
        *,
        robots_errors: dict[str, Exception] | None = None,
        robots_responses: dict[str, tuple[int, str, dict[str, str]]] | None = None,
        on_fetch: Any | None = None,
        blocked_hosts: set[str] | None = None,
    ) -> None:
        self.pages = pages or {}
        self.robots = robots or {}
        self.robots_errors = robots_errors or {}
        self.robots_responses = robots_responses or {}
        self.on_fetch = on_fetch
        self.blocked_hosts = set(blocked_hosts or set())
        self.calls: list[str] = []
        self.fetch_attempts: list[str] = []
        self.resolve_calls: list[tuple[str, int]] = []
        self.conditionals: list[tuple[str, str | None, str | None]] = []
        self.robots_requests: list[str] = []

    async def resolve_public(self, host: str, port: int) -> list[str]:
        self.resolve_calls.append((host, port))
        import ipaddress

        try:
            ipaddress.ip_address(host)
            is_ip = True
        except ValueError:
            is_ip = False
        if host in self.blocked_hosts or is_forbidden_hostname(host) or (is_ip and is_forbidden_ip(host)):
            raise FetchError("blocked_address", f"Адрес {host} не является публичным")
        return ["93.184.216.34"]

    async def fetch(
        self,
        url: str,
        *,
        allowed_content_types: Any = None,
        max_bytes: int | None = None,
        max_redirects: int | None = None,
        accept: str | None = None,
        if_none_match: str | None = None,
        if_modified_since: str | None = None,
    ) -> FetchResult:
        if url.endswith("/robots.txt"):
            origin = url[: -len("/robots.txt")]
            self.robots_requests.append(origin)
            error = self.robots_errors.get(origin)
            if error is not None:
                raise error
            response = self.robots_responses.get(origin)
            if response is not None:
                status, text, headers = response
                return FetchResult(url, status, dict(headers), text.encode("utf-8"), text, "text/plain")
            text = self.robots.get(origin)
            if text is None:
                return FetchResult(url, 404, {}, b"", "", "text/plain")
            return FetchResult(url, 200, {}, text.encode("utf-8"), text, "text/plain")
        self.fetch_attempts.append(url)
        self.conditionals.append((url, if_none_match, if_modified_since))
        host = (urlsplit(url).hostname or "").lower()
        if host in self.blocked_hosts:
            raise FetchError("blocked_address", f"Адрес {host} не является публичным")
        self.calls.append(url)
        if self.on_fetch is not None:
            await self.on_fetch(url, self)
        spec = self.pages.get(url)
        if spec is None:
            return FetchResult(
                url, 404, {"content-type": "text/html"}, b"not found", "not found", "text/html"
            )
        html = spec.get("html", "")
        headers = {"content-type": "text/html; charset=utf-8"}
        headers.update(spec.get("headers") or {})
        final_url = spec.get("final_url", url)
        if spec.get("etag_304") and if_none_match == spec.get("etag"):
            return FetchResult(final_url, 304, headers, b"", "", "text/html")
        status = spec.get("status", 200)
        if status in {301, 302, 303, 307, 308} and spec.get("location"):
            return FetchResult(
                final_url, status, {**headers, "location": spec["location"]}, b"", "", "text/html"
            )
        return FetchResult(
            final_url,
            status,
            headers,
            html.encode("utf-8"),
            html,
            "text/html",
        )

    async def aclose(self) -> None:
        return None


async def wait_for_job(
    client: httpx.AsyncClient,
    job_id: str,
    predicate: Any,
    *,
    timeout: float = 10.0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    last: dict[str, Any] | None = None
    while time.monotonic() < deadline:
        response = await client.get(f"/api/crawl/jobs/{job_id}")
        assert response.status_code == 200, response.text
        last = response.json()
        if predicate(last):
            return last
        await asyncio.sleep(0.05)
    raise AssertionError(f"Crawl job condition not met in {timeout}s; last state: {last}")


async def test_crawl_flow_dedup_provenance_and_limits(tmp_path: Path) -> None:
    root_html = html_page(
        "Корень исследования",
        [FILLER_A],
        [("/a", "О проекте"), ("/dup", "Копия страницы"), ("https://external.test/x", "Внешний ресурс")],
    )
    pages = {
        "https://site.test/": {"html": root_html},
        "https://site.test/a": {
            "html": html_page(
                "О проекте",
                [FILLER_B],
                [("/a/sub", "Подробности"), ("/dup", "Копия")],
            )
        },
        "https://site.test/dup": {"html": root_html},
    }
    fetcher = FakeCrawlerFetcher(pages=pages)
    directory = tmp_path / "crawl-flow"
    directory.mkdir()
    settings = make_settings(directory, crawler_request_delay_ms=250)
    async with running_client(settings, fetcher=fetcher) as (client, _app):
        ws = await create_workspace(client, "Обход сайта")
        ws_id = ws["id"]
        started = await client.post(
            f"/api/workspaces/{ws_id}/crawl",
            json={
                "url": "https://site.test/",
                "max_depth": 1,
                "max_pages": 8,
                "max_pages_per_domain": 8,
                "follow_external": False,
                "request_delay_ms": 250,
            },
        )
        assert started.status_code == 201, started.text
        created = started.json()
        assert created["queue"] == "inline"
        job = await wait_for_job(client, created["id"], lambda item: item["status"] == "completed")
        assert job["pages_fetched"] == 3
        assert job["pages_failed"] == 0
        assert job["pages_skipped"] == 0
        assert job["nodes_discovered"] > 0
        assert job["finished_at"] is not None
        assert job["stats"]["fetched"] == 3
        assert job["stats"]["total"] == 3

        page_events = [event for event in job["events"] if event["event_type"] == "page_fetched"]
        assert len(page_events) == 3
        duplicate_events = [event for event in page_events if event["data"].get("duplicate_of")]
        assert len(duplicate_events) == 1
        assert duplicate_events[0]["data"]["url"] == "https://site.test/dup"
        assert any(event["event_type"] == "job_completed" for event in job["events"])

        # Crawl discovered URLs must never fetch external hosts when follow_external=False.
        assert "https://external.test/x" not in fetcher.fetch_attempts
        assert "https://site.test/a/sub" not in fetcher.fetch_attempts
        assert set(fetcher.calls) == {
            "https://site.test/",
            "https://site.test/a",
            "https://site.test/dup",
        }

        graph = (await client.get("/api/graph", params={"mode": "local", "workspace_id": ws_id})).json()
        nodes = graph["nodes"]
        edges = graph["edges"]
        # DOMAIN and PAGE nodes can share the same URL (https://site.test/), so
        # key page lookups by PAGE nodes only.
        page_nodes = [node for node in nodes if node["type"] == "PAGE"]
        by_url = {node["url"]: node for node in page_nodes}
        root = by_url["https://site.test/"]
        a_page = by_url["https://site.test/a"]
        dup = by_url["https://site.test/dup"]
        placeholder = by_url["https://site.test/a/sub"]
        assert root["role"] == "seed" and root["verification_status"] == "confirmed"
        assert a_page["role"] == "discovered"
        assert placeholder["verification_status"] == "unverified"
        assert placeholder["meta"].get("crawled") is False
        assert "https://external.test/x" not in by_url
        domain_nodes = [node for node in nodes if node["type"] == "DOMAIN"]
        assert [node["title"] for node in domain_nodes] == ["site.test"]
        assert all(node["is_demo"] is False for node in nodes)

        link_edges = [edge for edge in edges if edge["type"] == "LINKS_TO"]
        link_pairs = {(edge["from_node_id"], edge["to_node_id"]): edge for edge in link_edges}
        root_to_a = link_pairs[(root["id"], a_page["id"])]
        assert root_to_a["is_real_link"] is True and root_to_a["style"] == "link"
        assert root_to_a["evidence_url"] == "https://site.test/"
        assert root_to_a["evidence_snippet"] == "О проекте"
        assert root_to_a["detection_method"] == "html_anchor"
        assert root_to_a["verification_status"] == "confirmed"
        assert root_to_a["confidence"] == 1.0
        assert root_to_a["discovered_at"]
        assert (root["id"], dup["id"]) in link_pairs
        a_to_placeholder = link_pairs[(a_page["id"], placeholder["id"])]
        assert a_to_placeholder["evidence_url"] == "https://site.test/a"
        assert a_to_placeholder["evidence_snippet"] == "Подробности"
        # Duplicate page content was not expanded into further links.
        assert not any(edge["from_node_id"] == dup["id"] and edge["type"] == "LINKS_TO" for edge in edges)
        # Every crawled page is structurally tied to its domain node.
        same_domain = [edge for edge in edges if edge["type"] == "SAME_DOMAIN"]
        assert {edge["to_node_id"] for edge in same_domain} == {domain_nodes[0]["id"]}
        assert {edge["from_node_id"] for edge in same_domain} >= {root["id"], a_page["id"], dup["id"]}
        assert all(edge["is_real_link"] is False for edge in same_domain)
        assert graph["meta"]["last_crawl_finished_at"] is not None

        detail = (await client.get(f"/api/nodes/{root['id']}", params={"workspace_id": ws_id})).json()
        assert detail["page"]["final_url"] == "https://site.test/"
        assert detail["page"]["http_status"] == 200
        assert detail["page"]["language"] == "ru"
        assert "Открытые данные" in detail["page"]["text_excerpt"]
        assert detail["page"]["word_count"] >= 30
        crawl_sources = [source for source in detail["sources"] if source["kind"] == "crawl"]
        assert len(crawl_sources) == 1 and crawl_sources[0]["url"] == "https://site.test/"
        assert crawl_sources[0]["http_status"] == 200
        assert detail["role"] == "seed"
        assert detail["edges"]

        # Global atlas includes the crawled real data (not demo), with evidence.
        global_graph = (await client.get("/api/graph", params={"mode": "global"})).json()
        assert global_graph["meta"]["is_demo"] is False
        assert len(global_graph["nodes"]) >= 4
        global_link = next(
            edge
            for edge in global_graph["edges"]
            if edge["from_node_id"] == root["id"] and edge["to_node_id"] == a_page["id"]
        )
        assert global_link["evidence_url"] == "https://site.test/"
        # Global search matches identity (URL/domain) and must not expose a
        # workspace-local page title as if it were global metadata.
        global_local_title = (
            await client.get("/api/search", params={"q": "проект", "mode": "global"})
        ).json()
        assert global_local_title["count"] == 0
        global_search = (await client.get("/api/search", params={"q": "site.test", "mode": "global"})).json()
        assert global_search["count"] >= 1


async def test_crawl_respects_robots_allow_exceptions(tmp_path: Path) -> None:
    pages = {
        "https://site.test/": {
            "html": html_page(
                "Главная",
                [FILLER_A],
                [
                    ("/private/secret", "Секрет"),
                    ("/private/public/ok", "Публичный раздел"),
                    ("/open", "Открытая страница"),
                ],
            )
        },
        "https://site.test/private/public/ok": {"html": html_page("Публичный раздел", [FILLER_B])},
        "https://site.test/open": {
            "html": html_page("Открытая страница", [(FILLER_A + " Дополнение про открытость.")])
        },
    }
    robots = {
        "https://site.test": "User-agent: *\nDisallow: /private\nAllow: /private/public\nCrawl-delay: 0\n"
    }
    fetcher = FakeCrawlerFetcher(pages=pages, robots=robots)
    directory = tmp_path / "crawl-robots"
    directory.mkdir()
    async with running_client(make_settings(directory), fetcher=fetcher) as (client, _app):
        ws = await create_workspace(client, "Robots")
        started = await client.post(
            f"/api/workspaces/{ws['id']}/crawl",
            json={
                "url": "https://site.test/",
                "max_depth": 1,
                "max_pages": 8,
                "follow_external": False,
                "request_delay_ms": 250,
            },
        )
        assert started.status_code == 201
        job = await wait_for_job(client, started.json()["id"], lambda item: item["status"] == "completed")
        assert job["pages_fetched"] == 3
        assert job["pages_skipped"] == 1
        assert job["pages_failed"] == 0
        assert "https://site.test/private/secret" not in fetcher.fetch_attempts
        assert "https://site.test/private/public/ok" in fetcher.calls
        skipped = [event for event in job["events"] if event["event_type"] == "page_skipped"]
        assert len(skipped) == 1
        assert skipped[0]["data"]["reason"] == "robots_disallowed"
        assert skipped[0]["data"]["url"] == "https://site.test/private/secret"
        # robots.txt itself is the only robots request for the origin.
        assert fetcher.fetch_attempts.count("https://site.test/private/secret") == 0


async def test_crawl_unreachable_robots_fails_closed_with_clear_message(tmp_path: Path) -> None:
    pages = {"https://off.test/page": {"html": html_page("Страница", [FILLER_A])}}
    fetcher = FakeCrawlerFetcher(
        pages=pages,
        robots_errors={"https://off.test": FetchError("timeout", "Истекло время ожидания ответа")},
    )
    directory = tmp_path / "crawl-robots-timeout"
    directory.mkdir()
    async with running_client(make_settings(directory), fetcher=fetcher) as (client, _app):
        ws = await create_workspace(client, "Robots timeout")
        started = await client.post(
            f"/api/workspaces/{ws['id']}/crawl",
            json={"url": "https://off.test/page", "max_pages": 1, "request_delay_ms": 250},
        )
        assert started.status_code == 201
        job = await wait_for_job(client, started.json()["id"], lambda item: item["status"] == "completed")
        # Fail-closed: the page itself was never requested.
        assert job["pages_fetched"] == 0
        assert job["pages_skipped"] == 1
        assert "https://off.test/page" not in fetcher.fetch_attempts
        skipped = [event for event in job["events"] if event["event_type"] == "page_skipped"]
        assert len(skipped) == 1
        assert skipped[0]["data"]["reason"] == "robots_unreachable"
        message = skipped[0]["message"]
        assert "Не удалось получить robots.txt (timeout)" in message
        assert "fail-closed" in message
        assert "Страница запрещена robots.txt" not in message


async def test_crawl_robots_429_fails_closed_recovers_and_never_removes_pages(
    tmp_path: Path, monkeypatch: Any
) -> None:
    clock = [1000.0]
    monkeypatch.setattr(robots_service, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    url = "https://limited.test/page"
    fetcher = FakeCrawlerFetcher(
        pages={url: {"html": html_page("Страница", [FILLER_A])}},
        robots={"https://limited.test": "User-agent: *\nAllow: /\n"},
    )
    directory = tmp_path / "crawl-robots-429"
    directory.mkdir()
    settings = make_settings(directory, scheduler_enabled=False)
    async with running_client(settings, fetcher=fetcher) as (client, app):
        ws = await create_workspace(client, "Robots 429")
        ws_id = ws["id"]

        async def run_crawl() -> dict[str, Any]:
            started = await client.post(
                f"/api/workspaces/{ws_id}/crawl",
                json={
                    "url": url,
                    "max_depth": 0,
                    "max_pages": 1,
                    "max_pages_per_domain": 1,
                    "follow_external": False,
                    "request_delay_ms": 250,
                },
            )
            assert started.status_code == 201, started.text
            return await wait_for_job(
                client, started.json()["id"], lambda item: item["status"] in {"completed", "failed"}
            )

        first = await run_crawl()
        assert first["status"] == "completed"
        assert first["pages_fetched"] == 1
        assert first["pages_removed"] == 0
        graph = (await client.get("/api/graph", params={"mode": "local", "workspace_id": ws_id})).json()
        node = next(node for node in graph["nodes"] if node["type"] == "PAGE" and node["url"] == url)
        async with app.state.session_factory() as session:
            page = await session.get(Page, {"workspace_id": ws_id, "node_id": node["id"]})
            assert page is not None
            original_hash = page.content_hash
            original_title = page.title
            assert original_hash is not None
        page_fetches_before = fetcher.fetch_attempts.count(url)
        robots_requests_before = len(fetcher.robots_requests)

        # robots.txt now rate-limits (429): fail closed, skip the page, never fetch it.
        fetcher.robots_responses["https://limited.test"] = (429, "too many requests", {})
        app.state.crawl_manager.robots.clear()
        skipped_job = await run_crawl()
        assert skipped_job["status"] == "completed"
        assert skipped_job["pages_fetched"] == 0
        assert skipped_job["pages_skipped"] == 1
        assert skipped_job["pages_failed"] == 0
        assert skipped_job["pages_removed"] == 0
        assert fetcher.fetch_attempts.count(url) == page_fetches_before
        events = [event for event in skipped_job["events"] if event["event_type"] == "page_skipped"]
        assert len(events) == 1
        assert events[0]["data"]["reason"] == "robots_unreachable"
        assert "HTTP 429" in events[0]["message"]
        assert "fail-closed" in events[0]["message"]
        async with app.state.session_factory() as session:
            page_after = await session.get(Page, {"workspace_id": ws_id, "node_id": node["id"]})
            assert page_after is not None
            assert page_after.title == original_title
            assert page_after.content_hash == original_hash
            assert page_after.availability_status == "temporary_error"
            assert page_after.freshness_status == "stale"
            assert page_after.last_error_code == "robots_unreachable"

        # After the short negative-cache TTL the same cache refetches robots.txt and recovers.
        clock[0] += TRANSIENT_ROBOTS_TTL_S + 1.0
        fetcher.robots_responses["https://limited.test"] = (
            200,
            "User-agent: *\nAllow: /\n",
            {},
        )
        recovered = await run_crawl()
        assert recovered["status"] == "completed"
        assert recovered["pages_fetched"] == 1
        assert recovered["pages_skipped"] == 0
        assert recovered["pages_failed"] == 0
        assert recovered["pages_removed"] == 0
        assert fetcher.fetch_attempts.count(url) == page_fetches_before + 1
        assert len(fetcher.robots_requests) == robots_requests_before + 2
        async with app.state.session_factory() as session:
            page_recovered = await session.get(Page, {"workspace_id": ws_id, "node_id": node["id"]})
            assert page_recovered is not None
            assert page_recovered.content_hash == original_hash
            assert page_recovered.availability_status == "available"
            assert page_recovered.freshness_status == "current"
            assert page_recovered.last_error_code is None


async def test_crawl_pause_and_resume(tmp_path: Path) -> None:
    slow_started = asyncio.Event()
    slow_release = asyncio.Event()

    async def on_fetch(url: str, _fetcher: Any) -> None:
        if url == "https://site.test/slow":
            slow_started.set()
            await asyncio.wait_for(slow_release.wait(), timeout=5)

    pages = {
        "https://site.test/": {"html": html_page("Старт", [FILLER_A], [("/slow", "Медленная страница")])},
        "https://site.test/slow": {"html": html_page("Медленная страница", [FILLER_B], [("/tail", "Хвост")])},
        "https://site.test/tail": {"html": html_page("Хвост", [(FILLER_A + " Завершающий текст.")])},
    }
    fetcher = FakeCrawlerFetcher(pages=pages, on_fetch=on_fetch)
    directory = tmp_path / "crawl-pause"
    directory.mkdir()
    async with running_client(make_settings(directory), fetcher=fetcher) as (client, _app):
        ws = await create_workspace(client, "Пауза")
        started = await client.post(
            f"/api/workspaces/{ws['id']}/crawl",
            json={
                "url": "https://site.test/",
                "max_depth": 2,
                "max_pages": 8,
                "follow_external": False,
                "request_delay_ms": 250,
            },
        )
        assert started.status_code == 201
        job_id = started.json()["id"]
        await asyncio.wait_for(slow_started.wait(), timeout=5)

        paused = await client.post(f"/api/crawl/jobs/{job_id}/pause")
        assert paused.status_code == 200
        assert paused.json()["status"] == "paused"
        slow_release.set()

        job = await wait_for_job(client, job_id, lambda item: item["pages_fetched"] == 2)
        assert job["status"] == "paused"
        await asyncio.sleep(0.4)
        still = (await client.get(f"/api/crawl/jobs/{job_id}")).json()
        assert still["status"] == "paused"
        assert still["pages_fetched"] == 2
        assert still["finished_at"] is None
        assert "https://site.test/tail" not in fetcher.calls

        resumed = await client.post(f"/api/crawl/jobs/{job_id}/resume")
        assert resumed.status_code == 200
        assert resumed.json()["status"] == "running"
        finished = await wait_for_job(client, job_id, lambda item: item["status"] == "completed")
        assert finished["pages_fetched"] == 3
        assert finished["pages_failed"] == 0
        assert fetcher.calls.count("https://site.test/slow") == 1
        types = [event["event_type"] for event in finished["events"]]
        assert "job_paused" in types and "job_resumed" in types and "job_completed" in types


async def test_crawl_cancel_stops_worker(tmp_path: Path) -> None:
    hang_started = asyncio.Event()
    hang_release = asyncio.Event()

    async def on_fetch(url: str, _fetcher: Any) -> None:
        if url == "https://site.test/hang":
            hang_started.set()
            await asyncio.wait_for(hang_release.wait(), timeout=5)

    pages = {
        "https://site.test/": {
            "html": html_page("Старт", [FILLER_A], [("/hang", "Зависшая"), ("/other", "Другая")])
        },
        "https://site.test/hang": {"html": html_page("Зависшая", [FILLER_B])},
        "https://site.test/other": {"html": html_page("Другая", [FILLER_A + " ещё"])},
    }
    fetcher = FakeCrawlerFetcher(pages=pages, on_fetch=on_fetch)
    directory = tmp_path / "crawl-cancel"
    directory.mkdir()
    async with running_client(make_settings(directory), fetcher=fetcher) as (client, _app):
        ws = await create_workspace(client, "Отмена")
        started = await client.post(
            f"/api/workspaces/{ws['id']}/crawl",
            json={
                "url": "https://site.test/",
                "max_depth": 1,
                "max_pages": 8,
                "follow_external": False,
                "request_delay_ms": 250,
            },
        )
        assert started.status_code == 201
        job_id = started.json()["id"]
        await asyncio.wait_for(hang_started.wait(), timeout=5)
        cancelled = await client.post(f"/api/crawl/jobs/{job_id}/cancel")
        assert cancelled.status_code == 200
        assert cancelled.json()["status"] == "cancelled"
        hang_release.set()
        await asyncio.sleep(0.5)
        job = (await client.get(f"/api/crawl/jobs/{job_id}")).json()
        assert job["status"] == "cancelled"
        assert job["pages_fetched"] == 1  # only the root page was persisted
        assert job["stats"]["running"] == 0
        assert job["stats"]["queued"] == 0
        assert job["stats"]["skipped"] >= 1
        assert any(event["event_type"] == "job_cancelled" for event in job["events"])
        assert fetcher.calls.count("https://site.test/other") == 0
        # Terminal jobs cannot be paused, resumed or cancelled again.
        assert (await client.post(f"/api/crawl/jobs/{job_id}/pause")).status_code == 409
        assert (await client.post(f"/api/crawl/jobs/{job_id}/resume")).status_code == 409
        assert (await client.post(f"/api/crawl/jobs/{job_id}/cancel")).status_code == 409


async def test_crawl_budget_and_ssrf_guard_on_discovered_links(tmp_path: Path) -> None:
    # 1. max_pages caps work and leaves remaining tasks skipped with a reason.
    # max_pages_per_domain caps same-domain queuing (seed included), so an external
    # link is what leaves an unprocessed queued task once the page budget is spent.
    budget_pages = {
        "https://site.test/": {
            "html": html_page(
                "Старт",
                [FILLER_A],
                [
                    ("/one", "Первая"),
                    ("/two", "Вторая"),
                    ("https://other.test/x", "Внешняя"),
                ],
            )
        },
        "https://site.test/one": {"html": html_page("Первая", [FILLER_B])},
        "https://site.test/two": {"html": html_page("Вторая", [FILLER_A + " 1"])},
        "https://other.test/x": {"html": html_page("Внешняя", [FILLER_B + " 2"])},
    }
    fetcher = FakeCrawlerFetcher(pages=budget_pages)
    directory = tmp_path / "crawl-budget"
    directory.mkdir()
    async with running_client(make_settings(directory), fetcher=fetcher) as (client, _app):
        ws = await create_workspace(client, "Бюджет")
        started = await client.post(
            f"/api/workspaces/{ws['id']}/crawl",
            json={
                "url": "https://site.test/",
                "max_depth": 1,
                "max_pages": 2,
                "max_pages_per_domain": 2,
                "follow_external": True,
                "request_delay_ms": 250,
            },
        )
        assert started.status_code == 201
        job = await wait_for_job(client, started.json()["id"], lambda item: item["status"] == "completed")
        assert job["pages_fetched"] == 2
        assert job["stats"]["skipped"] == 1
        assert job["stats"]["fetched"] == 2 and job["stats"]["total"] == 3
        completed = next(event for event in job["events"] if event["event_type"] == "job_completed")
        assert completed["data"]["reason"] == "budget_exhausted"
        assert completed["data"]["tasks_not_processed"] == 1
        assert len(fetcher.calls) == 2
        dispatched = {
            url for url in ("https://site.test/one", "https://other.test/x") if url in fetcher.calls
        }
        assert len(dispatched) == 1
        assert "https://site.test/two" not in fetcher.calls  # over the per-domain cap
        # A second crawl cannot start while the workspace has an active job or after completion it can.
        second = await client.post(
            f"/api/workspaces/{ws['id']}/crawl",
            json={"url": "https://site.test/one", "max_depth": 0, "max_pages": 1, "request_delay_ms": 250},
        )
        assert second.status_code == 201
        await wait_for_job(client, second.json()["id"], lambda item: item["status"] == "completed")

    # 2. A discovered link to a cloud-metadata address is recorded as an anchor, but
    #    the fetch step refuses it before any network access (defense in depth).
    metadata_html = html_page(
        "Ссылки",
        [FILLER_A],
        [("http://169.254.169.254/latest/meta-data/", "Метаданные"), ("/safe", "Безопасная")],
    )
    ssrf_pages = {
        "https://site.test/": {"html": metadata_html},
        "https://site.test/safe": {"html": html_page("Безопасная", [FILLER_B])},
    }
    fetcher2 = FakeCrawlerFetcher(pages=ssrf_pages, blocked_hosts={"169.254.169.254"})
    directory2 = tmp_path / "crawl-ssrf"
    directory2.mkdir()
    async with running_client(make_settings(directory2), fetcher=fetcher2) as (client, _app):
        ws = await create_workspace(client, "SSRF")
        started = await client.post(
            f"/api/workspaces/{ws['id']}/crawl",
            json={
                "url": "https://site.test/",
                "max_depth": 1,
                "max_pages": 5,
                "follow_external": True,
                "request_delay_ms": 250,
            },
        )
        assert started.status_code == 201
        job = await wait_for_job(client, started.json()["id"], lambda item: item["status"] == "completed")
        assert job["pages_fetched"] == 2  # root + /safe
        assert job["pages_failed"] == 1
        assert "http://169.254.169.254/latest/meta-data/" not in fetcher2.calls
        failures = [event for event in job["events"] if event["event_type"] == "page_error"]
        assert len(failures) == 1
        assert failures[0]["data"]["url"] == "http://169.254.169.254/latest/meta-data/"
        assert failures[0]["data"]["reason"] == "blocked_address"
        graph = (await client.get("/api/graph", params={"mode": "local", "workspace_id": ws["id"]})).json()
        metadata_nodes = [
            node for node in graph["nodes"] if node.get("url") == "http://169.254.169.254/latest/meta-data/"
        ]
        assert len(metadata_nodes) == 1
        assert metadata_nodes[0]["verification_status"] == "unverified"
        assert metadata_nodes[0]["meta"].get("crawled") is False


# ---------------------------------------------------------------- Redis bridge
class _FakeBridge:
    def __init__(self, *, fail: bool = False) -> None:
        self.connected = True
        self.fail = fail
        self.enqueued: list[str] = []

    async def enqueue_job(self, job_id: str) -> bool:
        if self.fail:
            raise RuntimeError("redis is down")
        self.enqueued.append(job_id)
        return True


async def test_redis_bridge_optional_when_disabled(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,
        database_url=f"sqlite+aiosqlite:///{(tmp_path / 'redis.db').as_posix()}",
        redis_enabled=False,
        demo_auto_seed=False,
    )
    bridge = RedisBridge(settings)
    assert await bridge.connect() is False
    assert bridge.connected is False
    assert await bridge.enqueue_job("job") is False
    assert await bridge.dequeue_job(timeout=1) is None
    assert await bridge.queue_length() == 0
    assert await bridge.cache_get_json("key") is None
    assert await bridge.cache_set_json("key", {"a": 1}, 30) is False
    await bridge.close()
    assert bridge.connected is False


async def test_crawl_manager_dispatches_to_redis_with_inline_fallback(tmp_path: Path) -> None:
    directory = tmp_path / "dispatch"
    directory.mkdir()
    settings = make_settings(directory, crawler_mode="redis")
    bridge = _FakeBridge()
    manager = CrawlManager(
        settings,
        None,
        fetcher=FakeCrawlerFetcher(),
        redis_bridge=bridge,  # type: ignore[arg-type]
    )
    started: list[str] = []
    manager.start = started.append  # type: ignore[method-assign]
    try:
        assert await manager.dispatch("job-1") == "redis"
        assert bridge.enqueued == ["job-1"]
        assert started == []
        # Unknown paused job (e.g. API process without the worker control): enqueue again.
        assert await manager.resume_dispatch("job-1") == "redis"
        assert bridge.enqueued == ["job-1", "job-1"]
        # When Redis fails, the inline background worker is used as fallback.
        bridge.fail = True
        assert await manager.dispatch("job-2") == "inline"
        assert started == ["job-2"]
        # With inline mode configured, Redis is not used even if connected.
        inline_settings = make_settings(directory, crawler_mode="inline")
        inline_manager = CrawlManager(
            inline_settings,
            None,
            fetcher=FakeCrawlerFetcher(),
            redis_bridge=bridge,  # type: ignore[arg-type]
        )
        inline_started: list[str] = []
        inline_manager.start = inline_started.append  # type: ignore[method-assign]
        assert await inline_manager.dispatch("job-3") == "inline"
        assert inline_started == ["job-3"]
    finally:
        await manager.shutdown()
        await inline_manager.shutdown()


async def test_worker_requires_redis(tmp_path: Path) -> None:
    directory = tmp_path / "worker"
    directory.mkdir()
    settings = make_settings(directory, redis_enabled=False, crawler_mode="redis")
    try:
        await run_worker(settings, max_empty_polls=1)
    except RuntimeError as exc:
        assert "Redis" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("worker must refuse to start without Redis")
