#!/usr/bin/env python3
"""Reproducible HTTP load / smoke check for DEEP WEB ATLAS.

Uses only the Python standard library so it can run against any deployed or
local server without installing extra packages. By default it issues read
requests to existing endpoints and (unless --no-write) creates and deletes a
throwaway workspace to exercise the write path. It never crawls external sites.

Exit codes:
  0  all requests succeeded and p95 latency is within --max-p95-ms
  1  an HTTP/transport error occurred, a check failed, or p95 exceeded limit
  2  invalid CLI usage
"""

from __future__ import annotations

import argparse
import http.cookiejar
import json
import os
import random
import statistics
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any


class SmokeAuthError(RuntimeError):
    pass


class HttpSession:
    """Cookie + CSRF aware stdlib HTTP client for smoke/load checks."""

    def __init__(self, base_url: str) -> None:
        self.base_url = base_url.rstrip("/")
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))
        self.csrf_token: str | None = None

    def request(
        self,
        method: str,
        path: str,
        *,
        payload: dict[str, Any] | None = None,
        timeout: float = 15.0,
    ) -> tuple[int | None, Any, str | None, float]:
        url = self.base_url + path
        body = None
        headers = {"Accept": "application/json"}
        if payload is not None:
            body = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if method.upper() not in {"GET", "HEAD", "OPTIONS"} and self.csrf_token:
            headers["X-CSRF-Token"] = self.csrf_token
        request = urllib.request.Request(url, data=body, method=method, headers=headers)
        started = time.perf_counter()
        try:
            # CLI target is http(s) only; urlopen is intentional for a dependency-free smoke tool.
            with self.opener.open(request, timeout=timeout) as response:  # nosec B310
                raw = response.read()
                duration = (time.perf_counter() - started) * 1000.0
                parsed = json.loads(raw.decode("utf-8")) if raw else None
                return response.status, parsed, None, duration
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            duration = (time.perf_counter() - started) * 1000.0
            try:
                parsed = json.loads(raw.decode("utf-8")) if raw else None
            except ValueError:
                parsed = raw.decode("utf-8", errors="replace")
            return exc.code, parsed, f"HTTP {exc.code}", duration
        except Exception as exc:  # noqa: BLE001 - report transport failures as data
            duration = (time.perf_counter() - started) * 1000.0
            return None, None, f"{type(exc).__name__}: {exc}", duration


def authenticate_session(
    session: HttpSession,
    *,
    email: str,
    password: str,
    display_name: str,
    allow_register: bool,
    timeout: float,
) -> dict[str, Any]:
    status, body, error, duration = session.request(
        "POST",
        "/api/auth/login",
        payload={"email": email, "password": password},
        timeout=timeout,
    )
    registered = False
    if status == 401 and allow_register:
        status, body, error, duration = session.request(
            "POST",
            "/api/auth/register",
            payload={"email": email, "display_name": display_name, "password": password},
            timeout=timeout,
        )
        registered = status == 201
    if status not in {200, 201} or not isinstance(body, dict):
        raise SmokeAuthError(f"authentication failed (HTTP {status}): {error or body}")
    token = body.get("csrf_token")
    if not isinstance(token, str) or not token:
        raise SmokeAuthError("authentication response did not include csrf_token")
    session.csrf_token = token
    return {
        "status": status,
        "duration_ms": round(duration, 2),
        "registered": registered,
        "email": email,
    }


def utc_now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


@dataclass
class Sample:
    endpoint: str
    method: str
    status: int | None
    duration_ms: float
    error: str | None = None


@dataclass
class Stats:
    latencies: list[float] = field(default_factory=list)
    errors: int = 0
    statuses: dict[str, int] = field(default_factory=dict)

    def add(self, sample: Sample) -> None:
        self.latencies.append(sample.duration_ms)
        key = str(sample.status) if sample.status is not None else "error"
        self.statuses[key] = self.statuses.get(key, 0) + 1
        if sample.error or sample.status is None or sample.status >= 400:
            self.errors += 1

    def merge(self, other: Stats) -> None:
        self.latencies.extend(other.latencies)
        self.errors += other.errors
        for key, value in other.statuses.items():
            self.statuses[key] = self.statuses.get(key, 0) + value


def percentile(sorted_values: list[float], fraction: float) -> float:
    if not sorted_values:
        return 0.0
    index = min(len(sorted_values) - 1, max(0, int(round(fraction * (len(sorted_values) - 1)))))
    return sorted_values[index]


def summarize(latencies: list[float], errors: int, statuses: dict[str, int]) -> dict[str, Any]:
    ordered = sorted(latencies)
    return {
        "requests": len(ordered),
        "errors": errors,
        "error_rate": round(errors / len(ordered), 4) if ordered else 0.0,
        "status_codes": dict(sorted(statuses.items())),
        "latency_ms": {
            "min": round(ordered[0], 2) if ordered else 0.0,
            "mean": round(statistics.fmean(ordered), 2) if ordered else 0.0,
            "p50": round(percentile(ordered, 0.50), 2),
            "p95": round(percentile(ordered, 0.95), 2),
            "p99": round(percentile(ordered, 0.99), 2),
            "max": round(ordered[-1], 2) if ordered else 0.0,
        },
    }


def request_json(
    base_url: str,
    method: str,
    path: str,
    *,
    payload: dict[str, Any] | None = None,
    timeout: float = 15.0,
) -> tuple[int | None, Any, str | None, float]:
    url = base_url.rstrip("/") + path
    body = None
    headers = {"Accept": "application/json"}
    if payload is not None:
        body = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=body, method=method, headers=headers)
    started = time.perf_counter()
    try:
        # CLI target is http(s) only; urlopen is intentional for a dependency-free load script.
        with urllib.request.urlopen(request, timeout=timeout) as response:  # nosec B310
            raw = response.read()
            duration = (time.perf_counter() - started) * 1000.0
            parsed = json.loads(raw.decode("utf-8")) if raw else None
            return response.status, parsed, None, duration
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        duration = (time.perf_counter() - started) * 1000.0
        try:
            parsed = json.loads(raw.decode("utf-8")) if raw else None
        except ValueError:
            parsed = raw.decode("utf-8", errors="replace")
        return exc.code, parsed, f"HTTP {exc.code}", duration
    except Exception as exc:  # noqa: BLE001 - report transport failures as data
        duration = (time.perf_counter() - started) * 1000.0
        return None, None, f"{type(exc).__name__}: {exc}", duration


def build_read_paths(base_url: str, workspace_id: str | None) -> list[str]:
    paths = [
        "/api/health",
        "/api/workspaces",
        "/api/graph?mode=global",
        "/api/system",
        "/api/metrics",
    ]
    if workspace_id:
        quoted = urllib.parse.quote(workspace_id, safe="")
        paths.extend(
            [
                f"/api/graph?mode=local&workspace_id={quoted}",
                f"/api/workspaces/{quoted}/review-queue?limit=50",
                f"/api/workspaces/{quoted}/jobs",
                f"/api/workspaces/{quoted}/schedule",
            ]
        )
    return paths


def run_load(args: argparse.Namespace) -> dict[str, Any]:
    started_at = utc_now()
    started = time.perf_counter()
    session = HttpSession(args.base_url)
    auth_info = authenticate_session(
        session,
        email=args.email,
        password=args.password,
        display_name=args.name,
        allow_register=args.register,
        timeout=args.timeout,
    )
    paths = build_read_paths(args.base_url, args.workspace_id)

    # Warmup establishes connections and loads caches before measuring.
    for path in paths[:3]:
        session.request("GET", path, timeout=args.timeout)

    plan = [paths[index % len(paths)] for index in range(args.requests)]
    # Deterministic request mix; pseudo-randomness is not used for cryptography.
    random.Random(args.seed).shuffle(plan)  # nosec B311

    def worker(path: str) -> Sample:
        status, _payload, error, duration = session.request("GET", path, timeout=args.timeout)
        return Sample(endpoint=path, method="GET", status=status, duration_ms=duration, error=error)

    per_endpoint: dict[str, Stats] = {path: Stats() for path in paths}
    overall = Stats()
    samples: list[Sample] = []
    with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        for sample in pool.map(worker, plan):
            samples.append(sample)
            overall.add(sample)
            per_endpoint[sample.endpoint].add(sample)

    elapsed = time.perf_counter() - started
    health_status, health_body, _health_error, _health_ms = session.request(
        "GET", "/api/health", timeout=args.timeout
    )

    report: dict[str, Any] = {
        "generated_at": started_at,
        "base_url": args.base_url.rstrip("/"),
        "auth": auth_info,
        "config": {
            "requests": args.requests,
            "concurrency": args.concurrency,
            "timeout_s": args.timeout,
            "seed": args.seed,
            "workspace_id": args.workspace_id,
        },
        "duration_s": round(elapsed, 3),
        "requests_per_second": round(len(samples) / elapsed, 2) if elapsed > 0 else 0.0,
        "overall": summarize(overall.latencies, overall.errors, overall.statuses),
        "endpoints": {
            path: summarize(stats.latencies, stats.errors, stats.statuses)
            for path, stats in per_endpoint.items()
        },
        "health": {
            "http_status": health_status,
            "status": health_body.get("status") if isinstance(health_body, dict) else None,
            "components": {
                key: value.get("status") if isinstance(value, dict) else value
                for key, value in (health_body.get("components") or {}).items()
            }
            if isinstance(health_body, dict)
            else {},
        },
        "failures": [
            {"endpoint": item.endpoint, "status": item.status, "error": item.error}
            for item in samples
            if item.error or item.status is None or item.status >= 400
        ][:20],
    }

    write_report: dict[str, Any] = {"enabled": not args.no_write}
    if not args.no_write:
        title = f"Load check {datetime.now(UTC).strftime('%Y%m%d-%H%M%S')}"
        create_status, created, create_error, create_ms = session.request(
            "POST",
            "/api/workspaces",
            payload={"title": title, "query": "ephemeral load check"},
            timeout=args.timeout,
        )
        workspace_id = created.get("id") if isinstance(created, dict) else None
        write_report.update(
            {
                "create_workspace": {
                    "status": create_status,
                    "duration_ms": round(create_ms, 2),
                    "workspace_id": workspace_id,
                    "error": create_error,
                }
            }
        )
        if create_status == 201 and workspace_id:
            quoted = urllib.parse.quote(str(workspace_id), safe="")
            graph_status, graph_body, graph_error, graph_ms = session.request(
                "GET",
                f"/api/graph?mode=local&workspace_id={quoted}",
                timeout=args.timeout,
            )
            delete_status, _delete_body, delete_error, delete_ms = session.request(
                "DELETE", f"/api/workspaces/{quoted}", timeout=args.timeout
            )
            write_report.update(
                {
                    "read_new_workspace": {
                        "status": graph_status,
                        "duration_ms": round(graph_ms, 2),
                        "nodes": len(graph_body.get("nodes") or []) if isinstance(graph_body, dict) else None,
                        "error": graph_error,
                    },
                    "delete_workspace": {
                        "status": delete_status,
                        "duration_ms": round(delete_ms, 2),
                        "error": delete_error,
                    },
                }
            )
    report["write_check"] = write_report

    failures: list[str] = []
    if overall.errors:
        failures.append(f"{overall.errors} of {len(samples)} read requests failed")
    if health_status != 200:
        failures.append(f"/api/health returned {health_status}")
    if report["overall"]["latency_ms"]["p95"] > args.max_p95_ms:
        failures.append(
            f"p95 latency {report['overall']['latency_ms']['p95']} ms exceeds {args.max_p95_ms} ms"
        )
    if not args.no_write:
        if write_report.get("create_workspace", {}).get("status") != 201:
            failures.append("ephemeral workspace creation failed")
        elif write_report.get("read_new_workspace", {}).get("status") != 200:
            failures.append("reading the new workspace failed")
        elif write_report.get("delete_workspace", {}).get("status") != 204:
            failures.append("ephemeral workspace deletion failed (cleanup may be incomplete)")
    report["passed"] = not failures
    report["failures"] = failures
    return report


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="DEEP WEB ATLAS reproducible load check")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--requests", type=int, default=60)
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--timeout", type=float, default=15.0)
    parser.add_argument("--workspace-id", default=None)
    parser.add_argument("--email", default=os.getenv("ATLAS_LOAD_EMAIL", ""))
    parser.add_argument("--password", default=os.getenv("ATLAS_LOAD_PASSWORD", ""))
    parser.add_argument("--name", default="Load check user")
    parser.add_argument(
        "--register",
        action="store_true",
        help="Register the account if login returns 401 (fresh smoke database)",
    )
    parser.add_argument("--seed", type=int, default=20261230)
    parser.add_argument("--max-p95-ms", type=float, default=2000.0)
    parser.add_argument("--no-write", action="store_true")
    parser.add_argument(
        "--out", "--json-out", dest="json_out", default=None, help="Write JSON report to a file"
    )
    args = parser.parse_args(argv)
    if args.requests < 1:
        parser.error("--requests must be >= 1")
    if args.concurrency < 1:
        parser.error("--concurrency must be >= 1")
    if args.timeout <= 0:
        parser.error("--timeout must be > 0")
    if not args.email or not args.password:
        parser.error(
            "authentication required: pass --email/--password or set ATLAS_LOAD_EMAIL/ATLAS_LOAD_PASSWORD"
        )
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        report = run_load(args)
    except SmokeAuthError as exc:
        print(f"Load check FAILED: {exc}", file=sys.stderr)
        return 1
    output = json.dumps(report, ensure_ascii=False, indent=2)
    if args.json_out:
        with open(args.json_out, "w", encoding="utf-8") as handle:
            handle.write(output + "\n")
    print(output)
    if not report["passed"]:
        print("\nLoad check FAILED:", "; ".join(report["failures"]), file=sys.stderr)
        return 1
    print(
        f"\nLoad check PASSED: {report['overall']['requests']} requests, "
        f"{report['requests_per_second']} rps, p95={report['overall']['latency_ms']['p95']} ms",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
