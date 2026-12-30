"""Redis integration: background crawl queue and optional short-lived cache.

Redis is the production/Compose transport between the API and the standalone
crawler worker. When Redis is unavailable (zero-config local dev, tests) the
bridge reports `connected=False` and callers fall back to the in-process
background worker/recovery; nothing crashes and base functionality is preserved.

Reliability invariants (0.2.1):
- queue and processing keys never get a TTL and must never be used as cache keys;
- cache writes always use SETEX so `volatile-lru` can only evict cache entries;
- enqueue is idempotent across queue and processing lists;
- in-flight recovery can preserve jobs owned by live workers (pass `preserve`).
"""

from __future__ import annotations

import json
import logging
from contextlib import suppress
from typing import Any

from ..config import Settings
from ..logging_setup import redact_text

logger = logging.getLogger("atlas.redis")

CRAWL_QUEUE_KEY = "atlas:crawl:queue"
CRAWL_PROCESSING_KEY = "atlas:crawl:processing"
PROTECTED_QUEUE_PREFIX = "atlas:crawl:"

_ENQUEUE_LUA = """
local function contains(key, value)
  local items = redis.call('LRANGE', key, 0, -1)
  for i = 1, #items do
    if items[i] == value then return true end
  end
  return false
end
redis.call('PERSIST', KEYS[1])
redis.call('PERSIST', KEYS[2])
if contains(KEYS[1], ARGV[1]) then return 2 end
if contains(KEYS[2], ARGV[1]) then return 3 end
redis.call('RPUSH', KEYS[1], ARGV[1])
return 1
"""

_REQUEUE_LUA = """
local preserve = {}
for i = 1, #ARGV do
  preserve[ARGV[i]] = true
end
local items = redis.call('LRANGE', KEYS[2], 0, -1)
local moved = 0
for _, item in ipairs(items) do
  if not preserve[item] then
    redis.call('LREM', KEYS[2], 1, item)
    local exists = false
    local queued = redis.call('LRANGE', KEYS[1], 0, -1)
    for _, q in ipairs(queued) do
      if q == item then exists = true break end
    end
    if not exists then
      redis.call('RPUSH', KEYS[1], item)
    end
    moved = moved + 1
  end
end
redis.call('PERSIST', KEYS[1])
redis.call('PERSIST', KEYS[2])
return moved
"""


def is_protected_queue_key(key: str) -> bool:
    return key in {CRAWL_QUEUE_KEY, CRAWL_PROCESSING_KEY} or key.startswith(PROTECTED_QUEUE_PREFIX)


def _decode(value: Any) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)


class RedisBridge:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._client: Any | None = None
        self._connected = False
        self.last_error: str | None = None

    @property
    def connected(self) -> bool:
        return self._connected and self._client is not None

    def _safe_error(self, exc: Exception) -> str:
        message = redact_text(f"{type(exc).__name__}: {exc}")
        self.last_error = message[:500]
        return self.last_error

    async def connect(self) -> bool:
        if not self.settings.redis_enabled:
            return False
        try:
            from redis.asyncio import Redis
        except ImportError:  # pragma: no cover - dependency is pinned
            logger.warning("Пакет redis не установлен; Redis-режим недоступен.")
            return False
        if self._client is not None:
            with suppress(Exception):
                await self._client.aclose()
            self._client = None
        client = Redis.from_url(
            self.settings.redis_url,
            decode_responses=True,
            socket_connect_timeout=self.settings.redis_connect_timeout_s,
            socket_timeout=self.settings.redis_connect_timeout_s + 2.0,
            health_check_interval=30,
        )
        try:
            await client.ping()
        except Exception as exc:  # redis.exceptions.RedisError and connection errors
            safe = self._safe_error(exc)
            logger.warning(
                "Redis недоступен (%s). Фоновые задачи работают во встроенном режиме, кэш отключён.",
                safe,
            )
            try:
                await client.aclose()
            except Exception as close_exc:  # pragma: no cover - best effort cleanup
                logger.debug("Redis client close failed: %s", redact_text(close_exc))
            self._client = None
            self._connected = False
            return False
        self._client = client
        self._connected = True
        self.last_error = None
        await self._warn_if_eviction_policy_is_unsafe()
        return True

    async def _warn_if_eviction_policy_is_unsafe(self) -> None:
        """Warn when Redis could evict non-TTL queue keys under memory pressure."""
        if self._client is None:
            return
        try:
            raw = await self._client.config_get("maxmemory-policy")
        except Exception:
            return
        policy: Any = None
        if isinstance(raw, dict):
            policy = raw.get("maxmemory-policy")
        elif isinstance(raw, (list, tuple)):
            for index in range(0, len(raw) - 1, 2):
                if _decode(raw[index]) == "maxmemory-policy":
                    policy = _decode(raw[index + 1])
                    break
        if policy in {"allkeys-lru", "allkeys-lfu", "allkeys-random"}:
            logger.warning(
                "Redis maxmemory-policy=%s может вытеснять ключи очереди обхода; "
                "используйте volatile-lru (все cache-ключи с TTL) или noeviction.",
                policy,
            )

    async def close(self) -> None:
        client = self._client
        self._client = None
        self._connected = False
        if client is not None:
            try:
                await client.aclose()
            except Exception as close_exc:  # pragma: no cover - best effort cleanup
                logger.debug("Redis client close failed: %s", redact_text(close_exc))

    # ------------------------------------------------------------ crawl queue
    async def enqueue_job(self, job_id: str) -> bool:
        """Idempotently append a job id to the queue (never duplicates)."""
        if not self.connected:
            return False
        try:
            result = await self._client.eval(_ENQUEUE_LUA, 2, CRAWL_QUEUE_KEY, CRAWL_PROCESSING_KEY, job_id)
            self.last_error = None
            return int(result or 0) in {1, 2, 3}
        except Exception as exc:
            logger.warning("Не удалось поставить задачу обхода в Redis: %s", self._safe_error(exc))
            self._connected = False
            return False

    async def dequeue_job(self, timeout: int = 2) -> str | None:
        """Atomically move one job from queue to processing (no silent loss)."""
        if not self.connected:
            return None
        try:
            item = await self._client.blmove(CRAWL_QUEUE_KEY, CRAWL_PROCESSING_KEY, timeout, "LEFT", "RIGHT")
        except Exception as exc:
            logger.warning("Ошибка чтения очереди Redis: %s", self._safe_error(exc))
            self._connected = False
            return None
        if not item:
            return None
        return _decode(item)

    async def ack_job(self, job_id: str) -> bool:
        """Acknowledge successful processing of a job from the processing list."""
        if not self.connected:
            return False
        try:
            await self._client.lrem(CRAWL_PROCESSING_KEY, 1, job_id)
            await self._client.persist(CRAWL_PROCESSING_KEY)
            self.last_error = None
            return True
        except Exception as exc:
            logger.warning("Не удалось подтвердить задачу в Redis: %s", self._safe_error(exc))
            self._connected = False
            return False

    async def requeue_inflight(self, preserve: set[str] | None = None) -> int:
        """Return unfinished in-flight jobs to the queue.

        Jobs whose ids are listed in `preserve` stay in the processing list so a
        starting worker never steals jobs actively owned by live workers.
        """
        if not self.connected:
            return 0
        preserved = sorted(preserve or set())
        try:
            moved = await self._client.eval(
                _REQUEUE_LUA, 2, CRAWL_QUEUE_KEY, CRAWL_PROCESSING_KEY, *preserved
            )
            self.last_error = None
            return int(moved or 0)
        except Exception as exc:
            logger.warning("Не удалось вернуть in-flight задачи Redis в очередь: %s", self._safe_error(exc))
            self._connected = False
            try:
                items = await self._client.lrange(CRAWL_PROCESSING_KEY, 0, -1)
                queued = set(await self._client.lrange(CRAWL_QUEUE_KEY, 0, -1))
                moved = 0
                for raw in items or []:
                    item = _decode(raw)
                    if item in preserved:
                        continue
                    await self._client.lrem(CRAWL_PROCESSING_KEY, 1, item)
                    if item not in queued:
                        await self._client.rpush(CRAWL_QUEUE_KEY, item)
                        queued.add(item)
                    moved += 1
                await self._client.persist(CRAWL_QUEUE_KEY)
                await self._client.persist(CRAWL_PROCESSING_KEY)
                self._connected = True
                self.last_error = None
                return moved
            except Exception:
                return 0

    async def queue_items(self) -> list[str]:
        if not self.connected:
            return []
        try:
            return [_decode(item) for item in (await self._client.lrange(CRAWL_QUEUE_KEY, 0, -1)) or []]
        except Exception as exc:
            self._safe_error(exc)
            self._connected = False
            return []

    async def processing_items(self) -> list[str]:
        if not self.connected:
            return []
        try:
            return [_decode(item) for item in (await self._client.lrange(CRAWL_PROCESSING_KEY, 0, -1)) or []]
        except Exception as exc:
            self._safe_error(exc)
            self._connected = False
            return []

    async def queue_contains(self, job_id: str) -> bool:
        return job_id in await self.queue_items() or job_id in await self.processing_items()

    async def queue_length(self) -> int:
        if not self.connected:
            return 0
        try:
            return int(await self._client.llen(CRAWL_QUEUE_KEY))
        except Exception:
            return 0

    async def processing_length(self) -> int:
        if not self.connected:
            return 0
        try:
            return int(await self._client.llen(CRAWL_PROCESSING_KEY))
        except Exception:
            return 0

    async def ping(self) -> bool:
        """Live health probe; updates connected flag on failure."""
        if not self.settings.redis_enabled or self._client is None:
            self._connected = False
            return False
        try:
            await self._client.ping()
            self._connected = True
            return True
        except Exception as exc:
            self._safe_error(exc)
            self._connected = False
            return False

    # ------------------------------------------------------------------ cache
    async def cache_get_json(self, key: str) -> Any | None:
        if not self.connected:
            return None
        try:
            raw = await self._client.get(key)
        except Exception as exc:
            logger.debug("Redis cache read failed: %s", self._safe_error(exc))
            return None
        if not raw:
            return None
        try:
            return json.loads(raw)
        except (TypeError, ValueError):
            return None

    async def cache_set_json(self, key: str, value: Any, ttl_seconds: int) -> bool:
        if not self.connected or is_protected_queue_key(key):
            return False
        try:
            await self._client.setex(key, max(1, int(ttl_seconds)), json.dumps(value, ensure_ascii=False))
            return True
        except Exception as exc:
            logger.debug("Redis cache write failed: %s", self._safe_error(exc))
            return False
