"""robots.txt policy handling with conservative fail-closed behavior.

Implements the RFC 9309 matching rules that matter for a polite crawler:
longest matching path wins, Allow wins on equal length, `*` and `$` wildcards
are supported, and groups are selected by product-token match before `*`.
(A small in-house parser is used because Python's stdlib RobotFileParser still
uses first-match-wins semantics and would mis-handle `Allow` exceptions.)
"""

from __future__ import annotations

import math
import re
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from urllib.parse import quote, urlsplit

from ..config import Settings
from .network import ROBOTS_CONTENT_TYPES, FetchError, SafeFetcher

_PATH_SAFE = "/*$?&=:@!$'()*+,;-._~%"

# A transient failure (timeout, connection error, HTTP 429/5xx) must fail
# closed for the current request, but caching that failure for the full robots
# TTL (1 hour by default) would lock a site out after a short network blip or
# rate-limit window. Keep such negative results only briefly so an explicit
# retry can succeed. Retry-After can shorten the wait but is safely bounded:
# a hostile/huge header must not poison the cache or trigger a tight retry loop.
TRANSIENT_ROBOTS_TTL_S = 15.0
ROBOTS_RETRY_AFTER_MIN_S = 1.0
ROBOTS_RETRY_AFTER_MAX_S = TRANSIENT_ROBOTS_TTL_S


@dataclass(frozen=True)
class RobotsDecision:
    allowed: bool
    crawl_delay_s: float | None = None
    reason: str = ""


@dataclass(frozen=True)
class _Rule:
    allow: bool
    pattern: str
    regex: re.Pattern[str]

    @classmethod
    def build(cls, allow: bool, raw_pattern: str) -> _Rule:
        anchored_end = raw_pattern.endswith("$")
        body = raw_pattern[:-1] if anchored_end else raw_pattern
        normalized = quote(body, safe=_PATH_SAFE)
        parts = [re.escape(part) for part in normalized.split("*")]
        expression = "^" + ".*".join(parts) + ("$" if anchored_end else "")
        return cls(allow=allow, pattern=normalized, regex=re.compile(expression))


@dataclass
class _Group:
    agents: list[str] = field(default_factory=list)
    rules: list[_Rule] = field(default_factory=list)
    crawl_delay_s: float | None = None


@dataclass
class _RobotsRules:
    groups: list[_Group]

    def _selected_groups(self, agent_token: str) -> list[_Group]:
        token = agent_token.casefold()
        specific = [
            group
            for group in self.groups
            if any(agent != "*" and agent.casefold() in token for agent in group.agents)
        ]
        if specific:
            return specific
        return [group for group in self.groups if "*" in group.agents]

    def crawl_delay(self, agent_token: str) -> float | None:
        for group in self._selected_groups(agent_token):
            if group.crawl_delay_s is not None:
                return group.crawl_delay_s
        return None

    def can_fetch(self, agent_token: str, path_and_query: str) -> bool:
        target = quote(path_and_query or "/", safe=_PATH_SAFE)
        best: _Rule | None = None
        for group in self._selected_groups(agent_token):
            for rule in group.rules:
                if not rule.regex.match(target):
                    continue
                if best is None:
                    best = rule
                    continue
                if len(rule.pattern) > len(best.pattern) or (
                    len(rule.pattern) == len(best.pattern) and rule.allow and not best.allow
                ):
                    best = rule
        if best is None:
            return True
        return best.allow


def parse_robots(text: str) -> _RobotsRules:
    """Parse robots.txt text into rule groups (tolerant of unknown directives)."""
    groups: list[_Group] = []
    current: _Group | None = None
    seen_rule = False
    for raw_line in text.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line or ":" not in line:
            continue
        key, value = line.split(":", 1)
        key = key.strip().lower()
        value = value.strip()
        if key == "user-agent":
            if current is None or seen_rule:
                current = _Group()
                groups.append(current)
                seen_rule = False
            if value:
                current.agents.append(value)
            continue
        if current is None or not current.agents:
            continue
        if key in {"allow", "disallow"}:
            seen_rule = True
            if not value:
                # An empty Disallow means "allow everything" and adds no rule.
                continue
            current.rules.append(_Rule.build(key == "allow", value))
        elif key == "crawl-delay":
            seen_rule = True
            try:
                delay = float(value)
            except ValueError:
                continue
            if delay >= 0:
                current.crawl_delay_s = delay
    return _RobotsRules(groups=groups)


def _retry_after_seconds(headers: dict[str, str]) -> float | None:
    """Parse a bounded Retry-After header (delta-seconds or HTTP-date).

    Returns ``None`` for a missing, malformed or non-positive value so the
    caller falls back to the default short transient TTL. Valid values are
    clamped into [ROBOTS_RETRY_AFTER_MIN_S, ROBOTS_RETRY_AFTER_MAX_S].
    """
    raw: str | None = None
    for key, value in headers.items():
        if str(key).lower() == "retry-after":
            raw = str(value)
            break
    if raw is None or not raw.strip():
        return None
    value = raw.strip()
    try:
        seconds = float(value)
    except ValueError:
        try:
            target = parsedate_to_datetime(value)
        except (TypeError, ValueError, OverflowError):
            return None
        if target is None:
            return None
        if target.tzinfo is None:
            target = target.replace(tzinfo=UTC)
        seconds = (target - datetime.now(UTC)).total_seconds()
    if not math.isfinite(seconds) or seconds <= 0:
        return None
    return max(ROBOTS_RETRY_AFTER_MIN_S, min(seconds, ROBOTS_RETRY_AFTER_MAX_S))


@dataclass
class _CachedPolicy:
    expires_at: float
    rules: _RobotsRules | None
    allow_all: bool = False
    deny_all: bool = False
    reason: str = ""


class RobotsCache:
    """Caches robots.txt per origin. No authorization bypass is attempted."""

    def __init__(self, fetcher: SafeFetcher, settings: Settings) -> None:
        self._fetcher = fetcher
        self._settings = settings
        self._agent_token = settings.crawler_user_agent.split("/", 1)[0] or "DeepWebAtlasBot"
        self._cache: dict[str, _CachedPolicy] = {}

    @staticmethod
    def _origin(url: str) -> str:
        parts = urlsplit(url)
        scheme = (parts.scheme or "https").lower()
        host = (parts.hostname or "").lower()
        if ":" in host:
            host = f"[{host}]"
        port = parts.port
        default_port = 443 if scheme == "https" else 80
        if port and port != default_port:
            host = f"{host}:{port}"
        return f"{scheme}://{host}"

    def _store(
        self,
        origin: str,
        *,
        rules: _RobotsRules | None = None,
        allow_all: bool = False,
        deny_all: bool = False,
        reason: str = "",
        ttl_s: float | None = None,
    ) -> _CachedPolicy:
        ttl = self._settings.crawler_robots_ttl_s if ttl_s is None else ttl_s
        policy = _CachedPolicy(
            expires_at=time.monotonic() + ttl,
            rules=rules,
            allow_all=allow_all,
            deny_all=deny_all,
            reason=reason,
        )
        self._cache[origin] = policy
        return policy

    async def _policy_for(self, origin: str) -> _CachedPolicy:
        cached = self._cache.get(origin)
        if cached and cached.expires_at > time.monotonic():
            return cached
        robots_url = f"{origin}/robots.txt"
        try:
            result = await self._fetcher.fetch(
                robots_url,
                allowed_content_types=ROBOTS_CONTENT_TYPES,
                max_bytes=self._settings.crawler_robots_max_bytes,
                max_redirects=2,
                accept="text/plain,*/*;q=0.1",
            )
        except FetchError as exc:
            # RFC 9309: unreachable robots.txt is treated as a complete disallow.
            # A robots.txt pointing to a non-public address is also denied.
            # Network timeouts/errors are cached only briefly so a retry after a
            # transient outage is not blocked for the whole robots TTL.
            transient = exc.code in {"timeout", "network_error"}
            return self._store(
                origin,
                deny_all=True,
                reason=f"robots_unreachable:{exc.code}",
                ttl_s=TRANSIENT_ROBOTS_TTL_S if transient else None,
            )

        status = result.status_code
        if 200 <= status < 300:
            if not result.text.strip():
                return self._store(origin, allow_all=True, reason="robots_empty")
            try:
                rules = parse_robots(result.text)
            except Exception:  # malformed robots.txt: fail closed
                return self._store(origin, deny_all=True, reason="robots_malformed")
            return self._store(origin, rules=rules, reason="robots_parsed")
        if status == 429:
            # Rate limiting is a temporary failure, not 4xx "unavailable":
            # fail closed and retry after a short bounded delay.
            retry_ttl = _retry_after_seconds(result.headers) or TRANSIENT_ROBOTS_TTL_S
            return self._store(
                origin,
                deny_all=True,
                reason="robots_http_429",
                ttl_s=retry_ttl,
            )
        if status in (401, 403):
            return self._store(origin, deny_all=True, reason=f"robots_http_{status}")
        if 400 <= status < 500:
            # Unavailable (404/410/other 4xx): crawling is allowed.
            return self._store(origin, allow_all=True, reason=f"robots_http_{status}")
        # 5xx and other unexpected statuses: fail closed now, but retry soon —
        # the origin may simply be restarting or rate-limiting briefly.
        retry_ttl = _retry_after_seconds(result.headers) or TRANSIENT_ROBOTS_TTL_S
        return self._store(
            origin,
            deny_all=True,
            reason=f"robots_http_{status}",
            ttl_s=retry_ttl,
        )

    async def check(self, url: str) -> RobotsDecision:
        origin = self._origin(url)
        policy = await self._policy_for(origin)
        if policy.deny_all:
            return RobotsDecision(False, None, policy.reason)
        if policy.allow_all or policy.rules is None:
            return RobotsDecision(True, None, policy.reason or "robots_allow_all")
        parts = urlsplit(url)
        target = parts.path or "/"
        if parts.query:
            target = f"{target}?{parts.query}"
        allowed = policy.rules.can_fetch(self._agent_token, target)
        delay = policy.rules.crawl_delay(self._agent_token)
        return RobotsDecision(allowed, delay, "robots_parsed")

    def clear(self) -> None:
        self._cache.clear()
