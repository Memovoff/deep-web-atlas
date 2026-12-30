"""Redis integration: background crawl queue and optional short-lived cache.

Redis is the production/Compose transport between the API and the standalone
crawler worker. When Redis is unavailable (zero-config local dev, tests) the
bridge reports `connected=False` and callers fall back to the in-process
background worker; nothing crashes and base functionality is preserved.
"""

from __future__ import annotations

import json
import logging
from contextlib import suppress
from typing import Any

from ..config import Settings

logger = logging.getLogger("atlas.redis")

CRAWL_QUEUE_KEY = "atlas:crawl:queue"
CRAWL_PROCESSING_KEY = "atlas:crawl:processing"

_REQUEUE_LUA = """
local items = redis.call('LRANGE', KEYS[2], 0, -1)
for i = #items, 1, -1 do
  redis.call('RPUSH', KEYS[1], items[i])
end
redis.call('DEL', KEYS[2])
return #items
"""


class RedisBridge:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._client: Any | None = None
        self._connected = False

    @property
    def connected(self) -> bool:
        return self._connected and self._client is not None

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
            logger.warning(
                "Redis недоступен (%s: %s). Фоновые задачи работают во встроенном режиме, кэш отключён.",
                type(exc).__name__,
                exc,
            )
            try:
                await client.aclose()
            except Exception as close_exc:  # pragma: no cover - best effort cleanup
                logger.debug("Redis client close failed: %s", close_exc)
            self._client = None
            self._connected = False
            return False
        self._client = client
        self._connected = True
        return True

    async def close(self) -> None:
        client = self._client
        self._client = None
        self._connected = False
        if client is not None:
            try:
                await client.aclose()
            except Exception as close_exc:  # pragma: no cover - best effort cleanup
                logger.debug("Redis client close failed: %s", close_exc)

    # ------------------------------------------------------------ crawl queue
    async def enqueue_job(self, job_id: str) -> bool:
        if not self.connected:
            return False
        try:
            await self._client.rpush(CRAWL_QUEUE_KEY, job_id)
            return True
        except Exception as exc:
            logger.warning("Не удалось поставить задачу обхода в Redis: %s", exc)
            self._connected = False
            return False

    async def dequeue_job(self, timeout: int = 2) -> str | None:
        """Atomically move one job from queue to processing (no silent loss)."""
        if not self.connected:
            return None
        try:
            item = await self._client.blmove(CRAWL_QUEUE_KEY, CRAWL_PROCESSING_KEY, timeout, "LEFT", "RIGHT")
        except Exception as exc:
            logger.warning("Ошибка чтения очереди Redis: %s", exc)
            self._connected = False
            return None
        if not item:
            return None
        if isinstance(item, bytes):
            return item.decode("utf-8", errors="replace")
        return str(item)

    async def ack_job(self, job_id: str) -> bool:
        """Acknowledge successful processing of a job from the processing list."""
        if not self.connected:
            return False
        try:
            await self._client.lrem(CRAWL_PROCESSING_KEY, 1, job_id)
            return True
        except Exception as exc:
            logger.warning("Не удалось подтвердить задачу в Redis: %s", exc)
            self._connected = False
            return False

    async def requeue_inflight(self) -> int:
        """Return unfinished in-flight jobs to the queue (worker restart recovery)."""
        if not self.connected:
            return 0
        try:
            moved = await self._client.eval(_REQUEUE_LUA, 2, CRAWL_QUEUE_KEY, CRAWL_PROCESSING_KEY)
            return int(moved or 0)
        except Exception as exc:
            logger.warning("Не удалось вернуть in-flight задачи Redis в очередь: %s", exc)
            self._connected = False
            try:
                items = await self._client.lrange(CRAWL_PROCESSING_KEY, 0, -1)
                for item in reversed(items or []):
                    await self._client.rpush(CRAWL_QUEUE_KEY, item)
                await self._client.delete(CRAWL_PROCESSING_KEY)
                return len(items or [])
            except Exception:
                return 0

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
        except Exception:
            self._connected = False
            return False

    # ------------------------------------------------------------------ cache
    async def cache_get_json(self, key: str) -> Any | None:
        if not self.connected:
            return None
        try:
            raw = await self._client.get(key)
        except Exception:
            return None
        if not raw:
            return None
        try:
            return json.loads(raw)
        except (TypeError, ValueError):
            return None

    async def cache_set_json(self, key: str, value: Any, ttl_seconds: int) -> bool:
        if not self.connected:
            return False
        try:
            await self._client.setex(key, max(1, ttl_seconds), json.dumps(value, ensure_ascii=False))
            return True
        except Exception:
            return False
