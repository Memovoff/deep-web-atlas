"""URL validation, normalization and site (registrable-domain) grouping."""

from __future__ import annotations

import hashlib
import re
from urllib.parse import parse_qsl, quote, urlencode, urljoin, urlsplit, urlunsplit

MAX_URL_LENGTH = 2048
ALLOWED_SCHEMES = {"http", "https"}

TRACKING_PARAMS = {
    "fbclid",
    "gclid",
    "yclid",
    "mc_cid",
    "mc_eid",
    "igshid",
    "msclkid",
    "twclid",
    "ref_src",
    "ref_url",
    "spm",
    "_ga",
    "_gl",
}

# Pragmatic subset of the Public Suffix List. It is intentionally small and
# deterministic; see DATA_MODEL.md for the limitation and the planned upgrade.
_MULTI_LABEL_SUFFIXES = {
    "co.uk",
    "org.uk",
    "ac.uk",
    "gov.uk",
    "me.uk",
    "com.au",
    "net.au",
    "org.au",
    "edu.au",
    "gov.au",
    "co.jp",
    "ne.jp",
    "or.jp",
    "go.jp",
    "ac.jp",
    "com.br",
    "net.br",
    "org.br",
    "com.cn",
    "net.cn",
    "org.cn",
    "gov.cn",
    "com.tr",
    "net.tr",
    "org.tr",
    "co.in",
    "net.in",
    "org.in",
    "co.nz",
    "net.nz",
    "org.nz",
    "co.za",
    "com.ua",
    "org.ua",
    "com.pl",
    "com.mx",
    "com.ar",
    "com.sg",
    "com.hk",
    "com.tw",
    "co.kr",
    "co.il",
    "com.my",
    "com.vn",
    "com.ph",
    "com.pk",
    "com.eg",
    "com.sa",
    "com.ng",
    "com.co",
    "com.pe",
    "com.ve",
}

# Hosting platforms where each subdomain is an independent site.
_HOSTING_SUFFIXES = {
    "github.io",
    "gitlab.io",
    "netlify.app",
    "vercel.app",
    "pages.dev",
    "workers.dev",
    "readthedocs.io",
    "blogspot.com",
    "wordpress.com",
    "herokuapp.com",
    "azurewebsites.net",
    "appspot.com",
    "fly.dev",
    "onrender.com",
}

_HOST_RE = re.compile(
    r"^(?=.{1,253}$)([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)*[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$"
)


class InvalidURL(ValueError):
    """Raised when a URL cannot be used for a public web resource."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


def normalize_url(raw: str, base: str | None = None) -> str:
    """Return a canonical http(s) URL or raise InvalidURL.

    - only http/https;
    - no embedded credentials;
    - host is lower-cased / IDNA encoded, default port removed, fragment removed;
    - tracking query parameters removed and the remaining query sorted.
    Path semantics (including trailing slash) are preserved to avoid merging
    genuinely different pages.
    """
    if not isinstance(raw, str):
        raise InvalidURL("invalid_url", "URL должен быть строкой")
    value = raw.strip()
    if not value:
        raise InvalidURL("invalid_url", "Пустой URL")
    if _has_control_chars(value) or any(ch.isspace() for ch in value):
        raise InvalidURL("invalid_url", "URL содержит управляющие символы или пробелы")
    if len(value) > MAX_URL_LENGTH * 2:
        raise InvalidURL("invalid_url", "URL слишком длинный")
    if base:
        value = urljoin(base, value)
    try:
        parts = urlsplit(value)
    except ValueError as exc:
        raise InvalidURL("invalid_url", "Некорректный URL") from exc

    scheme = parts.scheme.lower()
    if scheme not in ALLOWED_SCHEMES:
        raise InvalidURL("unsupported_scheme", "Разрешены только http и https")
    if parts.username is not None or parts.password is not None:
        raise InvalidURL("credentials_not_allowed", "URL с логином или паролем запрещён")

    host = parts.hostname
    if not host:
        raise InvalidURL("invalid_url", "В URL отсутствует хост")
    host = host.rstrip(".").lower()
    if ":" in host:
        # IPv6 literal: validate and canonicalize; public/private policy is
        # enforced by the SSRF guard before any connection is made.
        import ipaddress

        try:
            host = str(ipaddress.IPv6Address(host.split("%", 1)[0]))
        except ValueError as exc:
            raise InvalidURL("invalid_url", "Некорректный IPv6-адрес") from exc
    else:
        try:
            host = host.encode("idna").decode("ascii")
        except UnicodeError as exc:
            raise InvalidURL("invalid_url", "Некорректное доменное имя") from exc
        if not _HOST_RE.match(host):
            raise InvalidURL("invalid_url", "Некорректное доменное имя")

    try:
        port = parts.port
    except ValueError as exc:
        raise InvalidURL("invalid_url", "Некорректный порт") from exc
    if port is not None and not (1 <= port <= 65535):
        raise InvalidURL("invalid_url", "Некорректный порт")
    if port in {80, 443} and scheme in {"http", "https"} and port == (80 if scheme == "http" else 443):
        port = None

    path = parts.path or "/"
    if not path.startswith("/"):
        path = "/" + path
    # Percent-encode non-ASCII and unsafe characters while preserving existing escapes.
    path = quote(path, safe="/:@!$&'()*+,;=-._~%")
    if len(path) > MAX_URL_LENGTH:
        raise InvalidURL("invalid_url", "Слишком длинный путь")

    query_pairs: list[tuple[str, str]] = []
    for key, val in parse_qsl(parts.query, keep_blank_values=True):
        lowered = key.lower()
        if lowered.startswith("utm_") or lowered in TRACKING_PARAMS:
            continue
        query_pairs.append((key, val))
    query_pairs.sort(key=lambda item: (item[0], item[1]))
    query = urlencode(query_pairs, doseq=True)

    netloc = host
    if ":" in host:  # IPv6 literal
        netloc = f"[{host}]"
    if port is not None:
        netloc = f"{netloc}:{port}"
    normalized = urlunsplit((scheme, netloc, path, query, ""))
    if len(normalized) > MAX_URL_LENGTH:
        raise InvalidURL("invalid_url", "URL превышает допустимую длину")
    return normalized


def is_http_url(raw: str) -> bool:
    try:
        normalize_url(raw)
        return True
    except InvalidURL:
        return False


def url_hash(normalized_url: str) -> str:
    return hashlib.sha256(normalized_url.encode("utf-8")).hexdigest()


def hostname_of(url: str) -> str:
    try:
        host = urlsplit(url).hostname
    except ValueError as exc:
        raise InvalidURL("invalid_url", "Некорректный URL") from exc
    if not host:
        raise InvalidURL("invalid_url", "В URL отсутствует хост")
    return host.rstrip(".").lower()


def site_domain(host_or_url: str) -> str:
    """Return a stable site grouping key for a hostname or URL.

    Subdomains are grouped into the registrable domain, except for known shared
    hosting suffixes where every subdomain is a separate site. `www.` is ignored.
    """
    value = host_or_url.strip().lower()
    if "://" in value:
        value = hostname_of(value)
    value = value.rstrip(".")
    if not value:
        return value
    # IP literals (v4 and v6) are their own site.
    if re.fullmatch(r"\d{1,3}(?:\.\d{1,3}){3}", value) or ":" in value:
        return value
    labels = [label for label in value.split(".") if label]
    if len(labels) >= 2 and labels[0] == "www":
        labels = labels[1:]
    if len(labels) <= 2:
        return ".".join(labels)
    tail3 = ".".join(labels[-3:])
    tail2 = ".".join(labels[-2:])
    if tail2 in _HOSTING_SUFFIXES:
        return ".".join(labels[-3:])
    if tail2 in _MULTI_LABEL_SUFFIXES:
        return tail3
    return tail2


def same_site(left: str, right: str) -> bool:
    try:
        return site_domain(left) == site_domain(right)
    except InvalidURL:
        return False


def looks_like_url(value: str) -> bool:
    text = value.strip()
    if not text or " " in text:
        return False
    if text.lower().startswith(("http://", "https://")):
        return True
    return bool(re.fullmatch(r"(?:[a-z0-9-]+\.)+[a-z]{2,}(?::\d+)?(?:/\S*)?", text, re.I))
