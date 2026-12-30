"""SSRF-safe HTTP fetching for untrusted public web pages.

Security model:
- only http/https, no embedded credentials, no localhost/intranet hostnames;
- DNS is resolved before every request; *all* returned A/AAAA addresses must be
  globally routable, otherwise the request fails closed;
- the connection goes to the vetted IP literal while Host / TLS SNI keep the
  original hostname, which closes the DNS-rebinding window between check and use;
- every redirect is re-validated and re-resolved; redirects are followed manually;
- proxy environment variables are ignored, content type and response size are
  bounded, and redirects / response bodies have hard limits.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from urllib.parse import urlsplit, urlunsplit

import httpx

from ..config import Settings
from .urls import InvalidURL, normalize_url

Resolver = Callable[[str, int], Awaitable[list[str]]]

HTML_CONTENT_TYPES = ("text/html", "application/xhtml+xml")
ROBOTS_CONTENT_TYPES = ("text/plain", "text/html", "application/xhtml+xml", "")

LOCAL_HOSTNAMES = {
    "localhost",
    "metadata",
    "metadata.google.internal",
    "instance-data",
    "instance-data.ec2.internal",
}
LOCAL_HOST_SUFFIXES = (".localhost", ".local", ".internal", ".home.arpa", ".localdomain")

# Explicitly named metadata endpoints (several are already covered by
# `is_global`, but failing closed here documents the intent and survives
# stdlib classification changes).
BLOCKED_METADATA_ADDRESSES = {
    "169.254.169.254",
    "169.254.170.2",
    "100.100.100.200",
    "fd00:ec2::254",
}

REDIRECT_STATUSES = {301, 302, 303, 307, 308}


@dataclass(frozen=True)
class FetchResult:
    url: str
    status_code: int
    headers: dict[str, str]
    content: bytes
    text: str
    content_type: str


class FetchError(Exception):
    """A request was refused or failed. `code` is stable for API/UI handling."""

    def __init__(self, code: str, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def _strip_zone(ip_text: str) -> str:
    return ip_text.split("%", 1)[0]


def is_forbidden_ip(value: str) -> bool:
    """True when an IP literal must never be contacted by the crawler."""
    try:
        ip = ipaddress.ip_address(_strip_zone(value))
    except ValueError:
        return True
    if str(ip) in BLOCKED_METADATA_ADDRESSES:
        return True
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return is_forbidden_ip(str(ip.ipv4_mapped))
    return bool(
        ip.is_unspecified
        or ip.is_loopback
        or ip.is_private
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or not ip.is_global
    )


def is_forbidden_hostname(host: str) -> bool:
    lowered = _strip_zone(host.strip().lower()).rstrip(".")
    if not lowered:
        return True
    if lowered in LOCAL_HOSTNAMES:
        return True
    if any(lowered.endswith(suffix) for suffix in LOCAL_HOST_SUFFIXES):
        return True
    # Single-label names are intranet-style names and never valid public hosts.
    if "." not in lowered and ":" not in lowered:
        return True
    return False


async def default_resolver(host: str, port: int) -> list[str]:
    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError, OSError):
        return []
    addresses: list[str] = []
    for info in infos:
        sockaddr = info[4]
        address = str(sockaddr[0])
        if address not in addresses:
            addresses.append(address)
    return addresses


def _authority_host(host: str) -> str:
    return f"[{host}]" if ":" in host else host


def _sanitize_header(value: str) -> str:
    """HTTP header values come from stored remote responses; keep them single-line."""
    cleaned = value.replace("\r", " ").replace("\n", " ").strip()
    return cleaned[:512]


class SafeFetcher:
    def __init__(
        self,
        settings: Settings,
        *,
        resolver: Resolver | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._settings = settings
        self._resolver = resolver or default_resolver
        self._transport = transport
        self._client: httpx.AsyncClient | None = None

    def _client_instance(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(self._settings.crawler_request_timeout_s),
                follow_redirects=False,
                trust_env=False,
                transport=self._transport,
                # Keep-alive is disabled so an IP-pinned connection can never be
                # reused for a different hostname.
                limits=httpx.Limits(max_connections=20, max_keepalive_connections=0),
            )
        return self._client

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def resolve_public(self, host: str, port: int) -> list[str]:
        if is_forbidden_hostname(host):
            raise FetchError("blocked_host", "Локальные и служебные имена хостов запрещены")
        literal: ipaddress.IPv4Address | ipaddress.IPv6Address | None
        try:
            literal = ipaddress.ip_address(_strip_zone(host))
        except ValueError:
            literal = None
        if literal is not None:
            if is_forbidden_ip(str(literal)):
                raise FetchError("blocked_address", "IP-адрес не является публичным")
            return [str(literal)]
        try:
            addresses = await asyncio.wait_for(self._resolver(host, port), timeout=5.0)
        except TimeoutError as exc:
            raise FetchError("dns_error", "Не удалось разрешить доменное имя") from exc
        except OSError as exc:
            raise FetchError("dns_error", "Не удалось разрешить доменное имя") from exc
        if not addresses:
            raise FetchError("dns_error", "Домен не разрешается в IP-адрес")
        # Fail closed if any record is non-public: a mixed answer is a red flag.
        for address in addresses:
            if is_forbidden_ip(address):
                raise FetchError(
                    "blocked_address",
                    "Домен указывает на непубличный IP-адрес",
                )
        return addresses

    @staticmethod
    def _pinned_url(ip: str, port: int, scheme: str, path: str, query: str) -> str:
        default_port = 80 if scheme == "http" else 443
        netloc = _authority_host(ip)
        if port != default_port:
            netloc = f"{netloc}:{port}"
        return urlunsplit((scheme, netloc, path or "/", query, ""))

    async def _read_limited(self, response: httpx.Response, max_bytes: int) -> bytes:
        content_length = response.headers.get("content-length")
        if content_length and content_length.isdigit() and int(content_length) > max_bytes:
            raise FetchError(
                "response_too_large",
                "Ответ превышает допустимый размер",
                status_code=response.status_code,
            )
        chunks: list[bytes] = []
        total = 0
        async for chunk in response.aiter_bytes():
            total += len(chunk)
            if total > max_bytes:
                raise FetchError(
                    "response_too_large",
                    "Ответ превышает допустимый размер",
                    status_code=response.status_code,
                )
            chunks.append(chunk)
        return b"".join(chunks)

    async def fetch(
        self,
        url: str,
        *,
        allowed_content_types: tuple[str, ...] = HTML_CONTENT_TYPES,
        max_bytes: int | None = None,
        max_redirects: int | None = None,
        accept: str = "text/html,application/xhtml+xml;q=0.9,*/*;q=0.1",
        if_none_match: str | None = None,
        if_modified_since: str | None = None,
    ) -> FetchResult:
        try:
            current = normalize_url(url)
        except InvalidURL as exc:
            raise FetchError("invalid_url", exc.message) from exc

        limit_bytes = max_bytes or self._settings.crawler_max_response_bytes
        redirect_limit = self._settings.crawler_max_redirects if max_redirects is None else max_redirects
        redirects = 0
        client = self._client_instance()

        while True:
            parts = urlsplit(current)
            scheme = parts.scheme
            host = (parts.hostname or "").lower()
            port = parts.port or (443 if scheme == "https" else 80)
            addresses = await self.resolve_public(host, port)
            ip = addresses[0]
            pinned = self._pinned_url(ip, port, scheme, parts.path, parts.query)
            headers = {
                "Host": self._host_header(host, port, scheme),
                "User-Agent": self._settings.crawler_user_agent,
                "Accept": accept,
                "Accept-Language": "ru,en;q=0.8",
                "Connection": "close",
            }
            # Validators belong to the original URL only: do not forward them
            # across a redirect to a different resource/host.
            if redirects == 0:
                if if_none_match:
                    headers["If-None-Match"] = _sanitize_header(if_none_match)
                if if_modified_since:
                    headers["If-Modified-Since"] = _sanitize_header(if_modified_since)
            client.cookies.clear()
            request = client.build_request("GET", pinned, headers=headers, extensions={"sni_hostname": host})
            response: httpx.Response | None = None
            try:
                response = await client.send(request, stream=True)
            except httpx.TimeoutException as exc:
                raise FetchError("timeout", "Истекло время ожидания ответа") from exc
            except httpx.HTTPError as exc:
                raise FetchError("network_error", "Сетевая ошибка при загрузке страницы") from exc

            try:
                status = response.status_code
                if status in REDIRECT_STATUSES:
                    location = response.headers.get("location")
                    if not location:
                        raise FetchError(
                            "bad_redirect",
                            "Редирект без заголовка Location",
                            status_code=status,
                        )
                    redirects += 1
                    if redirects > redirect_limit:
                        raise FetchError("too_many_redirects", "Слишком много редиректов")
                    try:
                        current = normalize_url(location, base=current)
                    except InvalidURL as exc:
                        raise FetchError("blocked_redirect", "Редирект ведёт на недопустимый URL") from exc
                    continue

                content_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                if status < 200 or status >= 300:
                    return FetchResult(
                        url=current,
                        status_code=status,
                        headers=dict(response.headers),
                        content=b"",
                        text="",
                        content_type=content_type,
                    )
                if content_type not in allowed_content_types:
                    raise FetchError(
                        "unsupported_content_type",
                        f"Неподдерживаемый тип содержимого: {content_type or 'не указан'}",
                        status_code=status,
                    )
                body = await self._read_limited(response, limit_bytes)
                charset = response.charset_encoding or "utf-8"
                try:
                    text = body.decode(charset, errors="replace")
                except LookupError:
                    text = body.decode("utf-8", errors="replace")
                return FetchResult(
                    url=current,
                    status_code=status,
                    headers=dict(response.headers),
                    content=body,
                    text=text,
                    content_type=content_type,
                )
            except FetchError:
                raise
            except httpx.HTTPError as exc:
                raise FetchError("network_error", "Ошибка чтения ответа") from exc
            finally:
                if response is not None:
                    await response.aclose()

    @staticmethod
    def _host_header(host: str, port: int, scheme: str) -> str:
        default_port = 80 if scheme == "http" else 443
        authority = _authority_host(host)
        return authority if port == default_port else f"{authority}:{port}"
