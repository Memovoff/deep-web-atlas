"""Small in-process fixed-window rate limiter for authentication endpoints.

The application is a modular monolith with one API process in the supported
deployment; counters live in memory and are intentionally not used for
authorization decisions. A shared proxy/CDN should add its own edge limiting.
"""

from __future__ import annotations

import math
import threading
import time
from collections import deque


class RateLimiter:
    def __init__(self, *, max_keys: int = 10_000) -> None:
        self._events: dict[str, deque[float]] = {}
        self._lock = threading.Lock()
        self._max_keys = max_keys

    def check(self, key: str, *, limit: int, window_s: float) -> int | None:
        """Record an attempt unless the limit is exceeded.

        Returns ``None`` when allowed, otherwise the number of seconds to wait.
        """
        if limit <= 0 or window_s <= 0:
            return None
        now = time.monotonic()
        cutoff = now - window_s
        with self._lock:
            bucket = self._events.get(key)
            if bucket is None:
                if len(self._events) >= self._max_keys:
                    self._prune_locked(now, window_s)
                bucket = deque()
                self._events[key] = bucket
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= limit:
                oldest = bucket[0]
                return max(1, int(math.ceil(window_s - (now - oldest))))
            bucket.append(now)
            return None

    def reset(self, key: str) -> None:
        with self._lock:
            self._events.pop(key, None)

    def clear(self) -> None:
        with self._lock:
            self._events.clear()

    def _prune_locked(self, now: float, window_s: float) -> None:
        cutoff = now - window_s
        stale = [key for key, bucket in self._events.items() if not bucket or bucket[-1] <= cutoff]
        for key in stale:
            self._events.pop(key, None)
        # Still full (very high traffic): drop the oldest keys deterministically.
        while len(self._events) >= self._max_keys:
            oldest_key = next(iter(self._events))
            self._events.pop(oldest_key, None)
