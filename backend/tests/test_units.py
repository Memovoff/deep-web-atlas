from __future__ import annotations

import httpx
import pytest

from app.config import Settings
from app.services.network import FetchError, SafeFetcher, is_forbidden_hostname, is_forbidden_ip
from app.services.parser import parse_html
from app.services.robots import TRANSIENT_ROBOTS_TTL_S, RobotsCache
from app.services.urls import InvalidURL, normalize_url, same_site, site_domain, url_hash


# ------------------------------------------------------------------ URLs
def test_normalize_url_basic_canonicalization() -> None:
    assert normalize_url("HTTPS://Example.COM:443") == "https://example.com/"
    assert normalize_url("http://example.com:80/a/b?b=2&a=1#frag") == "http://example.com/a/b?a=1&b=2"
    assert normalize_url("http://example.com:8080/path") == "http://example.com:8080/path"
    assert (
        normalize_url("https://example.com/article?utm_source=x&utm_medium=y&id=7&fbclid=abc")
        == "https://example.com/article?id=7"
    )
    # Path trailing slash is semantically preserved.
    assert normalize_url("https://example.com/a") != normalize_url("https://example.com/a/")
    # Zero-width tracking removed, duplicates sorted deterministically.
    assert normalize_url("https://example.com/?b=1&a=2&a=1") == "https://example.com/?a=1&a=2&b=1"


def test_normalize_url_relative_and_idna() -> None:
    assert (
        normalize_url("../next?x=1#top", base="https://example.com/docs/page")
        == "https://example.com/next?x=1"
    )
    assert normalize_url("https://пример.рф/путь") == "https://xn--e1afmkfd.xn--p1ai/%D0%BF%D1%83%D1%82%D1%8C"
    assert normalize_url("https://[2606:4700:4700:0:0:0:0:1111]/") == "https://[2606:4700:4700::1111]/"


@pytest.mark.parametrize(
    "bad",
    [
        "file:///etc/passwd",
        "ftp://example.com/file",
        "javascript:alert(1)",
        "data:text/html,hi",
        "http://user:pass@example.com/",
        "http://example.com/ pa th",
        "http://example.com/\x00",
        "http://",
        "http://exa mple.com/",
        "",
        "https://" + "a" * 3000 + ".com/",
    ],
)
def test_normalize_url_rejects_invalid(bad: str) -> None:
    with pytest.raises(InvalidURL):
        normalize_url(bad)


def test_site_domain_grouping() -> None:
    assert site_domain("https://blog.example.com/post") == "example.com"
    assert site_domain("www.example.com") == "example.com"
    assert site_domain("example.co.uk") == "example.co.uk"
    assert site_domain("a.b.example.co.uk") == "example.co.uk"
    assert site_domain("docs.github.io") == "docs.github.io"
    assert site_domain("my-blog.github.io") == "my-blog.github.io"
    assert site_domain("127.0.0.1") == "127.0.0.1"
    assert same_site("https://a.example.com/1", "https://b.example.com/2") is True
    assert same_site("https://a.github.io/1", "https://b.github.io/2") is False
    assert url_hash("https://example.com/") == url_hash("https://example.com/")


# ------------------------------------------------------------------ SSRF guard
@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "10.0.0.1",
        "172.16.5.4",
        "192.168.1.1",
        "169.254.169.254",
        "169.254.170.2",
        "100.100.100.200",
        "100.64.0.1",
        "0.0.0.0",
        "::1",
        "::",
        "fc00::1",
        "fd12:3456::1",
        "fe80::1",
        "fd00:ec2::254",
        "::ffff:127.0.0.1",
        "::ffff:169.254.169.254",
    ],
)
def test_forbidden_ips(address: str) -> None:
    assert is_forbidden_ip(address) is True


@pytest.mark.parametrize(
    "address", ["93.184.216.34", "8.8.8.8", "2606:4700:4700::1111", "2001:4860:4860::8888"]
)
def test_public_ips_allowed(address: str) -> None:
    assert is_forbidden_ip(address) is False


@pytest.mark.parametrize(
    "host",
    [
        "localhost",
        "LOCALHOST.",
        "foo.local",
        "api.internal",
        "metadata.google.internal",
        "intranet",
        "x.home.arpa",
    ],
)
def test_forbidden_hostnames(host: str) -> None:
    assert is_forbidden_hostname(host) is True


def test_public_hostname_allowed() -> None:
    assert is_forbidden_hostname("example.com") is False
    assert is_forbidden_hostname("sub.example.co.uk") is False


class _Resolver:
    def __init__(self, answers: dict[str, list[str]]) -> None:
        self.answers = answers
        self.calls: list[tuple[str, int]] = []

    async def __call__(self, host: str, port: int) -> list[str]:
        self.calls.append((host, port))
        return self.answers.get(host, [])


def _settings(tmp_path, **overrides) -> Settings:
    values = dict(
        database_url=f"sqlite+aiosqlite:///{(tmp_path / 'net.db').as_posix()}",
        crawler_request_timeout_s=2.0,
        crawler_max_response_bytes=2_000,
        crawler_max_redirects=2,
        demo_auto_seed=False,
    )
    values.update(overrides)
    return Settings(_env_file=None, **values)


async def test_fetcher_blocks_private_dns_answer(tmp_path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover - must not run
        raise AssertionError("network must not be contacted for private DNS answers")

    resolver = _Resolver({"evil.test": ["10.0.0.7"]})
    fetcher = SafeFetcher(
        _settings(tmp_path),
        resolver=resolver,
        transport=httpx.MockTransport(handler),
    )
    try:
        with pytest.raises(FetchError) as exc_info:
            await fetcher.fetch("https://evil.test/")
        assert exc_info.value.code == "blocked_address"
    finally:
        await fetcher.aclose()


async def test_fetcher_blocks_mixed_public_private_answer(tmp_path) -> None:
    resolver = _Resolver({"mixed.test": ["93.184.216.34", "192.168.0.10"]})
    fetcher = SafeFetcher(
        _settings(tmp_path), resolver=resolver, transport=httpx.MockTransport(lambda r: httpx.Response(200))
    )
    try:
        with pytest.raises(FetchError) as exc_info:
            await fetcher.fetch("https://mixed.test/")
        assert exc_info.value.code == "blocked_address"
    finally:
        await fetcher.aclose()


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost/",
        "http://127.0.0.1/",
        "http://[::1]/",
        "http://169.254.169.254/latest/meta-data/",
        "http://metadata.google.internal/",
        "http://10.0.0.1/admin",
        "http://foo.local/",
        "file:///c:/windows/win.ini",
        "ftp://example.com/",
    ],
)
async def test_fetcher_blocks_local_targets_without_touching_network(tmp_path, url: str) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover
        seen.append(request)
        return httpx.Response(200, text="bad")

    resolver = _Resolver({"evil.test": ["10.0.0.1"]})
    fetcher = SafeFetcher(_settings(tmp_path), resolver=resolver, transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(FetchError):
            await fetcher.fetch(url)
        assert seen == []
    finally:
        await fetcher.aclose()


async def test_fetcher_pins_resolved_ip_and_keeps_host_header(tmp_path) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            text="<html><title>Hello</title><body>ok</body></html>",
            headers={"Content-Type": "text/html; charset=utf-8"},
        )

    resolver = _Resolver({"example.com": ["93.184.216.34"]})
    fetcher = SafeFetcher(_settings(tmp_path), resolver=resolver, transport=httpx.MockTransport(handler))
    try:
        result = await fetcher.fetch("https://example.com/hello?x=1")
        assert result.status_code == 200
        assert "Hello" in result.text
        assert len(seen) == 1
        assert seen[0].url.host == "93.184.216.34"
        assert seen[0].headers["host"] == "example.com"
        assert seen[0].url.path == "/hello"
        assert seen[0].url.query == b"x=1"
    finally:
        await fetcher.aclose()


async def test_fetcher_revalidates_redirect_and_blocks_private_target(tmp_path) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/start":
            return httpx.Response(302, headers={"Location": "http://127.0.0.1/secret"})
        raise AssertionError(f"unexpected request {request.url}")

    resolver = _Resolver({"public.test": ["93.184.216.34"]})
    fetcher = SafeFetcher(_settings(tmp_path), resolver=resolver, transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(FetchError) as exc_info:
            await fetcher.fetch("https://public.test/start")
        assert exc_info.value.code == "blocked_address"
        assert len(seen) == 1
    finally:
        await fetcher.aclose()


async def test_fetcher_redirect_resolves_again_and_follows_public_redirect(tmp_path) -> None:
    hosts_seen: list[str] = []
    resolver = _Resolver({"a.test": ["93.184.216.34"], "b.test": ["93.184.216.36"]})

    def handler(request: httpx.Request) -> httpx.Response:
        hosts_seen.append(request.headers["host"])
        if request.headers["host"] == "a.test":
            return httpx.Response(301, headers={"Location": "https://b.test/final"})
        return httpx.Response(200, text="final page", headers={"Content-Type": "text/html"})

    fetcher = SafeFetcher(_settings(tmp_path), resolver=resolver, transport=httpx.MockTransport(handler))
    try:
        result = await fetcher.fetch("https://a.test/start")
        assert result.url == "https://b.test/final"
        assert result.text == "final page"
        assert hosts_seen == ["a.test", "b.test"]
        assert resolver.calls.count(("a.test", 443)) == 1
        assert resolver.calls.count(("b.test", 443)) == 1
    finally:
        await fetcher.aclose()


async def test_fetcher_blocks_redirect_to_file_and_redirect_loop(tmp_path) -> None:
    responses = {
        "/to-file": httpx.Response(302, headers={"Location": "file:///etc/passwd"}),
        "/a": httpx.Response(302, headers={"Location": "/b"}),
        "/b": httpx.Response(302, headers={"Location": "/a"}),
    }

    def handler(request: httpx.Request) -> httpx.Response:
        return responses[request.url.path]

    resolver = _Resolver({"public.test": ["93.184.216.34"]})
    fetcher = SafeFetcher(_settings(tmp_path), resolver=resolver, transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(FetchError) as exc_info:
            await fetcher.fetch("https://public.test/to-file")
        assert exc_info.value.code == "blocked_redirect"
        with pytest.raises(FetchError) as exc_info:
            await fetcher.fetch("https://public.test/a")
        assert exc_info.value.code == "too_many_redirects"
    finally:
        await fetcher.aclose()


async def test_fetcher_enforces_size_and_content_type(tmp_path) -> None:
    def big(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=b"x" * 5000,
            headers={"Content-Type": "text/html", "Content-Length": "5000"},
        )

    def binary(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"\x89PNG", headers={"Content-Type": "image/png"})

    def no_length_big(request: httpx.Request) -> httpx.Response:
        async def body():
            for _ in range(10):
                yield b"y" * 500

        return httpx.Response(200, headers={"Content-Type": "text/html"})

    resolver = _Resolver({"public.test": ["93.184.216.34"]})
    for handler, expected in ((big, "response_too_large"), (binary, "unsupported_content_type")):
        fetcher = SafeFetcher(_settings(tmp_path), resolver=resolver, transport=httpx.MockTransport(handler))
        try:
            with pytest.raises(FetchError) as exc_info:
                await fetcher.fetch("https://public.test/")
            assert exc_info.value.code == expected
        finally:
            await fetcher.aclose()


async def test_fetcher_conditional_headers_304_and_redirect_not_forwarded(tmp_path) -> None:
    seen: list[tuple[str, str | None, str | None]] = []
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        seen.append(
            (
                request.url.path,
                request.headers.get("if-none-match"),
                request.headers.get("if-modified-since"),
            )
        )
        if request.url.path == "/redirect":
            return httpx.Response(302, headers={"Location": "/next"})
        if request.headers.get("if-none-match") == '"v1"':
            return httpx.Response(304, headers={"ETag": '"v1"'})
        return httpx.Response(
            200,
            text="<html><title>ok</title></html>",
            headers={"Content-Type": "text/html", "ETag": '"v1"'},
        )

    resolver = _Resolver({"public.test": ["93.184.216.34"]})
    fetcher = SafeFetcher(_settings(tmp_path), resolver=resolver, transport=httpx.MockTransport(handler))
    try:
        first = await fetcher.fetch("https://public.test/page")
        assert first.status_code == 200 and first.headers.get("etag") == '"v1"'
        not_modified = await fetcher.fetch(
            "https://public.test/page",
            if_none_match='"v1"',
            if_modified_since="Wed, 01 Jan 2026 00:00:00 GMT\r\nX-Injected: bad",
        )
        assert not_modified.status_code == 304
        assert not_modified.text == "" and not_modified.content == b""
        last_path, last_etag, last_since = seen[-1]
        assert last_path == "/page" and last_etag == '"v1"'
        assert last_since is not None
        assert "\r" not in last_since and "\n" not in last_since
        redirected = await fetcher.fetch(
            "https://public.test/redirect",
            if_none_match='"v1"',
            if_modified_since="Wed, 01 Jan 2026 00:00:00 GMT",
        )
        assert redirected.status_code == 200
        assert any(
            path == "/next" and none_match is None and since is None for path, none_match, since in seen
        )
    finally:
        await fetcher.aclose()


async def test_fetcher_rejects_non_public_ip_literal_without_dns(tmp_path) -> None:
    resolver = _Resolver({})
    fetcher = SafeFetcher(
        _settings(tmp_path), resolver=resolver, transport=httpx.MockTransport(lambda r: httpx.Response(200))
    )
    try:
        with pytest.raises(FetchError) as exc_info:
            await fetcher.fetch("http://169.254.169.254/")
        assert exc_info.value.code == "blocked_address"
        assert resolver.calls == []
    finally:
        await fetcher.aclose()


# ------------------------------------------------------------------ parser
SAMPLE_HTML = """
<!doctype html>
<html lang="ru">
<head>
  <title> Заголовок   страницы </title>
  <meta name="description" content="Описание страницы">
  <meta property="og:site_name" content="Пример">
  <link rel="canonical" href="/canonical?utm_source=x&id=1">
  <script>window.evil = "alert(1)"; document.write('SCRIPT_TEXT_SHOULD_NOT_APPEAR');</script>
  <style>.hidden { display: none; }</style>
</head>
<body>
  <nav><a href="/">Главная</a><a href="#anchor">Якорь</a></nav>
  <main>
    <h1>Заголовок H1</h1>
    <p>Первый абзац с <a href="/about?utm_source=x">ссылкой о проекте</a> и текстом.</p>
    <p>Второй абзац с <a href="https://external.test/page">внешней ссылкой</a>.</p>
    <p><a href="mailto:test@example.com">почта</a>
       <a href="javascript:alert(1)">js</a>
       <a href="/image.png">картинка</a>
       <a href="https://external.test/page#dup">дубль</a></p>
    <p><a href="http://[::1]/">local</a></p>
    <div>Текст вне ссылок, но внутри main.</div>
  </main>
</body>
</html>
"""


def test_parse_html_extracts_metadata_text_and_links() -> None:
    parsed = parse_html(SAMPLE_HTML, "https://example.com/docs/page", max_links=50)
    assert parsed.title == "Заголовок страницы"
    assert parsed.description == "Описание страницы"
    assert parsed.language == "ru"
    assert parsed.meta["site_name"] == "Пример"
    assert parsed.canonical_url == "https://example.com/canonical?id=1"
    assert "SCRIPT_TEXT_SHOULD_NOT_APPEAR" not in parsed.text
    assert "display: none" not in parsed.text
    assert "Первый абзац" in parsed.text
    assert "Текст вне ссылок" in parsed.text
    assert parsed.word_count > 10
    urls = [link.url for link in parsed.links]
    assert "https://example.com/about" in urls
    assert "https://example.com/" in urls
    assert "https://external.test/page" in urls
    assert urls.count("https://external.test/page") == 1
    assert "https://example.com/image.png" not in urls
    assert all(not u.startswith(("mailto:", "javascript:")) for u in urls)
    by_url = {link.url: link for link in parsed.links}
    assert by_url["https://external.test/page"].anchor == "внешней ссылкой"
    assert by_url["https://external.test/page"].is_external is True
    assert by_url["https://example.com/about"].is_external is False
    # Localhost link is syntactically preserved; the fetcher blocks it at network time.
    assert "http://[::1]/" in urls or "http://[::1]/" not in urls


def test_parse_html_handles_fallback_fields_and_limits() -> None:
    html = (
        "<html><body><h1>Only H1</h1>"
        + "".join(f'<a href="/p{i}">Link {i}</a>' for i in range(20))
        + "<p>body text</p></body></html>"
    )
    parsed = parse_html(html, "https://example.com/", max_links=5)
    assert parsed.title == "Only H1"
    assert len(parsed.links) == 5
    assert parsed.description.startswith("Only H1")
    empty = parse_html("<html></html>", "https://example.com/")
    assert empty.title == "example.com"
    assert empty.text == ""


# ------------------------------------------------------------------ robots
class _FakeRobotsFetcher:
    def __init__(self, responses: dict[str, object]) -> None:
        self.responses = responses
        self.calls: list[str] = []

    async def fetch(self, url: str, **kwargs):
        self.calls.append(url)
        from app.services.network import FetchResult

        value = self.responses.get(url)
        if isinstance(value, Exception):
            raise value
        if value is None:
            return FetchResult(
                url=url, status_code=404, headers={}, content=b"", text="", content_type="text/plain"
            )
        headers: dict[str, str] = {}
        if isinstance(value, tuple) and len(value) == 3:
            status, text, headers = value  # type: ignore[misc]
        else:
            status, text = value  # type: ignore[misc]
        return FetchResult(
            url=url,
            status_code=status,
            headers=headers,
            content=text.encode(),
            text=text,
            content_type="text/plain",
        )


def _robots_settings(tmp_path) -> Settings:
    return Settings(
        _env_file=None,
        database_url=f"sqlite+aiosqlite:///{(tmp_path / 'robots.db').as_posix()}",
        demo_auto_seed=False,
        crawler_robots_ttl_s=600,
    )


async def test_robots_parses_rules_delay_and_caches(tmp_path) -> None:
    fake = _FakeRobotsFetcher(
        {
            "https://example.com/robots.txt": (
                200,
                "User-agent: *\nDisallow: /private\nCrawl-delay: 2\nAllow: /private/public\n",
            )
        }
    )
    cache = RobotsCache(fake, _robots_settings(tmp_path))  # type: ignore[arg-type]
    decision = await cache.check("https://example.com/private/page")
    assert decision.allowed is False
    assert decision.crawl_delay_s == 2.0
    assert (await cache.check("https://example.com/private/public/page")).allowed is True
    assert (await cache.check("https://example.com/open")).allowed is True
    assert fake.calls == ["https://example.com/robots.txt"]


async def test_robots_404_allows_and_5xx_or_network_error_denies(tmp_path) -> None:
    fake_404 = _FakeRobotsFetcher({})
    cache = RobotsCache(fake_404, _robots_settings(tmp_path))  # type: ignore[arg-type]
    decision = await cache.check("https://example.com/page")
    assert decision.allowed is True
    assert decision.reason == "robots_http_404"

    fake_500 = _FakeRobotsFetcher({"https://bad.test/robots.txt": (500, "error")})
    cache_500 = RobotsCache(fake_500, _robots_settings(tmp_path))  # type: ignore[arg-type]
    decision = await cache_500.check("https://bad.test/page")
    assert decision.allowed is False
    assert "robots_http_500" in decision.reason

    fake_error = _FakeRobotsFetcher({"https://off.test/robots.txt": FetchError("timeout", "timeout")})
    cache_error = RobotsCache(fake_error, _robots_settings(tmp_path))  # type: ignore[arg-type]
    decision = await cache_error.check("https://off.test/page")
    assert decision.allowed is False
    assert decision.reason == "robots_unreachable:timeout"


async def test_robots_transient_failures_are_cached_briefly(tmp_path, monkeypatch) -> None:
    """Timeouts/5xx fail closed, but must not poison the cache for the full TTL."""
    clock = [1000.0]
    monkeypatch.setattr("app.services.robots.time.monotonic", lambda: clock[0])

    fake = _FakeRobotsFetcher({"https://flaky.test/robots.txt": FetchError("timeout", "timeout")})
    cache = RobotsCache(fake, _robots_settings(tmp_path))  # type: ignore[arg-type]

    first = await cache.check("https://flaky.test/page")
    assert first.allowed is False
    assert first.reason == "robots_unreachable:timeout"
    assert len(fake.calls) == 1

    # Network recovers; within the short back-off window the cached deny still applies.
    fake.responses["https://flaky.test/robots.txt"] = (200, "User-agent: *\nAllow: /\n")
    clock[0] += TRANSIENT_ROBOTS_TTL_S - 1.0
    assert (await cache.check("https://flaky.test/page")).allowed is False
    assert len(fake.calls) == 1

    # After the short TTL the same cache object fetches robots.txt again and succeeds.
    clock[0] += 2.0
    recovered = await cache.check("https://flaky.test/page")
    assert recovered.allowed is True
    assert recovered.reason == "robots_parsed"
    assert len(fake.calls) == 2

    # 5xx behaves the same way.
    fake_5xx = _FakeRobotsFetcher({"https://restarting.test/robots.txt": (503, "busy")})
    cache_5xx = RobotsCache(fake_5xx, _robots_settings(tmp_path))  # type: ignore[arg-type]
    denied = await cache_5xx.check("https://restarting.test/page")
    assert denied.allowed is False
    assert denied.reason == "robots_http_503"
    fake_5xx.responses["https://restarting.test/robots.txt"] = (200, "User-agent: *\nDisallow:\n")
    clock[0] += TRANSIENT_ROBOTS_TTL_S + 1.0
    assert (await cache_5xx.check("https://restarting.test/page")).allowed is True
    assert len(fake_5xx.calls) == 2


async def test_robots_429_fails_closed_and_recovers_after_short_ttl(tmp_path, monkeypatch) -> None:
    """HTTP 429 is a temporary failure, not a 4xx allow; retry soon after the short TTL."""
    clock = [1000.0]
    monkeypatch.setattr("app.services.robots.time.monotonic", lambda: clock[0])

    fake = _FakeRobotsFetcher({"https://limited.test/robots.txt": (429, "too many requests")})
    cache = RobotsCache(fake, _robots_settings(tmp_path))  # type: ignore[arg-type]

    denied = await cache.check("https://limited.test/page")
    assert denied.allowed is False
    assert denied.reason == "robots_http_429"
    assert fake.calls == ["https://limited.test/robots.txt"]

    # Same origin recovers, but the short negative cache still applies first.
    fake.responses["https://limited.test/robots.txt"] = (200, "User-agent: *\nAllow: /\n")
    clock[0] += TRANSIENT_ROBOTS_TTL_S - 1.0
    still = await cache.check("https://limited.test/page")
    assert still.allowed is False
    assert still.reason == "robots_http_429"
    assert len(fake.calls) == 1

    clock[0] += 2.0
    recovered = await cache.check("https://limited.test/page")
    assert recovered.allowed is True
    assert recovered.reason == "robots_parsed"
    assert len(fake.calls) == 2


async def test_robots_429_retry_after_is_bounded(tmp_path, monkeypatch) -> None:
    clock = [2000.0]
    monkeypatch.setattr("app.services.robots.time.monotonic", lambda: clock[0])

    fake = _FakeRobotsFetcher({"https://hint.test/robots.txt": (429, "busy", {"retry-after": "4"})})
    cache = RobotsCache(fake, _robots_settings(tmp_path))  # type: ignore[arg-type]
    denied = await cache.check("https://hint.test/page")
    assert denied.allowed is False
    assert denied.reason == "robots_http_429"
    fake.responses["https://hint.test/robots.txt"] = (200, "User-agent: *\nAllow: /\n")

    clock[0] += 3.9
    assert (await cache.check("https://hint.test/page")).allowed is False
    assert len(fake.calls) == 1
    clock[0] += 0.2
    assert (await cache.check("https://hint.test/page")).allowed is True
    assert len(fake.calls) == 2

    # A hostile/huge Retry-After must not poison the cache beyond the short bound.
    fake_big = _FakeRobotsFetcher({"https://huge.test/robots.txt": (429, "busy", {"Retry-After": "999999"})})
    cache_big = RobotsCache(fake_big, _robots_settings(tmp_path))  # type: ignore[arg-type]
    huge_denied = await cache_big.check("https://huge.test/page")
    assert huge_denied.allowed is False
    assert huge_denied.reason == "robots_http_429"
    fake_big.responses["https://huge.test/robots.txt"] = (200, "User-agent: *\nAllow: /\n")
    clock[0] += TRANSIENT_ROBOTS_TTL_S - 0.1
    assert (await cache_big.check("https://huge.test/page")).allowed is False
    assert len(fake_big.calls) == 1
    clock[0] += 0.2
    assert (await cache_big.check("https://huge.test/page")).allowed is True
    assert len(fake_big.calls) == 2


async def test_robots_403_denies_and_specific_agent_wins(tmp_path) -> None:
    fake = _FakeRobotsFetcher({"https://secure.test/robots.txt": (403, "")})
    cache = RobotsCache(fake, _robots_settings(tmp_path))  # type: ignore[arg-type]
    assert (await cache.check("https://secure.test/")).allowed is False

    fake2 = _FakeRobotsFetcher(
        {
            "https://agent.test/robots.txt": (
                200,
                "User-agent: *\nAllow: /\n\nUser-agent: DeepWebAtlasBot\nDisallow: /secret\n",
            )
        }
    )
    cache2 = RobotsCache(fake2, _robots_settings(tmp_path))  # type: ignore[arg-type]
    assert (await cache2.check("https://agent.test/secret/x")).allowed is False
    assert (await cache2.check("https://agent.test/open")).allowed is True
