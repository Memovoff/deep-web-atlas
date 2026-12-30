"""In-process metrics for diagnostics.

Counters are intentionally cheap and in-memory; durable job/snapshot data remains
in the database. They are exposed through /api/system and /api/metrics and are
useful for local troubleshooting and load checks without extra DB writes.
"""

from __future__ import annotations

from collections import defaultdict
from threading import Lock
from typing import Any


class MetricsRegistry:
    def __init__(self) -> None:
        self._lock = Lock()
        self._counters: dict[str, float] = defaultdict(float)
        self._gauges: dict[str, float] = defaultdict(float)

    def reset(self) -> None:
        with self._lock:
            self._counters.clear()
            self._gauges.clear()

    def inc(self, name: str, amount: float = 1.0) -> None:
        with self._lock:
            self._counters[name] += amount

    def set_gauge(self, name: str, value: float) -> None:
        with self._lock:
            self._gauges[name] = value

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            counters = {key: round(value, 3) for key, value in sorted(self._counters.items())}
            gauges = {key: round(value, 3) for key, value in sorted(self._gauges.items())}
        duration_ms = counters.get("crawl_duration_ms_total", 0.0)
        runs = counters.get("crawls_finished_total", 0.0)
        defaults = {
            "pages_fetched_total": 0,
            "pages_failed_total": 0,
            "pages_skipped_total": 0,
            "http_4xx_total": 0,
            "http_5xx_total": 0,
            "timeouts_total": 0,
            "robots_failures_total": 0,
            "crawl_duration_ms_total": 0,
            "crawls_finished_total": 0,
            "nodes_discovered_total": 0,
            "nodes_created_total": 0,
            "edges_created_total": 0,
            "conditional_requests_total": 0,
            "not_modified_total": 0,
            "snapshots_created_total": 0,
            "pages_changed_total": 0,
        }
        merged = {key: round(float(value), 3) for key, value in defaults.items()}
        merged.update(counters)
        return {
            "counters": merged,
            "gauges": gauges,
            "crawl_duration_ms_avg": round(duration_ms / runs, 2) if runs else 0.0,
        }


metrics = MetricsRegistry()
