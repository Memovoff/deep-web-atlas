"""Real PostgreSQL / Redis integration tests.

These run in CI with service containers (or locally when TEST_DATABASE_URL /
TEST_REDIS_URL are set) and are skipped otherwise. Mocks are not used here.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any

import pytest
from alembic.config import Config
from sqlalchemy import func, select

from alembic import command
from app.config import Settings
from app.models import Node, Page, PageSnapshot, Workspace
from app.services.redis_bridge import (
    CRAWL_PROCESSING_KEY,
    CRAWL_QUEUE_KEY,
    RedisBridge,
)
from app.worker import run_worker
from tests.conftest import make_settings, running_client
from tests.test_crawler import FakeCrawlerFetcher, wait_for_job
from tests.test_workspace_isolation import page_html

BACKEND_DIR = Path(__file__).resolve().parents[1]
PG_URL = os.getenv("TEST_DATABASE_URL", "").strip()
REDIS_URL = os.getenv("TEST_REDIS_URL", "").strip()


@pytest.mark.skipif(not PG_URL, reason="TEST_DATABASE_URL is not configured")
async def test_postgres_migrations_isolation_snapshots_and_cascade(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.setenv("ALEMBIC_DATABASE_URL", PG_URL)
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    await asyncio.to_thread(command.upgrade, cfg, "head")
    await asyncio.to_thread(command.check, cfg)

    url = "https://pg.test/article"
    directory = tmp_path / "pg"
    directory.mkdir()
    pages = {url: {"html": page_html("PG_A", "PG_DESC_A", "PG_CONTENT_A")}}
    fetcher = FakeCrawlerFetcher(pages=pages)
    settings = Settings(
        _env_file=None,
        database_url=PG_URL,
        auto_create_tables=False,
        demo_auto_seed=False,
        redis_enabled=False,
        crawler_mode="inline",
        scheduler_enabled=False,
        app_env="test",
    )
    async with running_client(settings, fetcher=fetcher) as (client, app):
        ws_a = (await client.post("/api/workspaces", json={"title": "PG A"})).json()
        ws_b = (await client.post("/api/workspaces", json={"title": "PG B"})).json()
        a_id, b_id = ws_a["id"], ws_b["id"]
        try:

            async def crawl(ws_id: str) -> None:
                response = await client.post(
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
                assert response.status_code == 201, response.text
                await wait_for_job(client, response.json()["id"], lambda item: item["status"] == "completed")

            await crawl(a_id)
            fetcher.pages[url] = {"html": page_html("PG_B", "PG_DESC_B", "PG_CONTENT_B")}
            await crawl(b_id)
            fetcher.pages[url] = {"html": page_html("PG_A2", "PG_DESC_A2", "PG_CONTENT_A2")}
            await crawl(a_id)  # repeat A with new content; B must stay isolated

            graph_a = (await client.get("/api/graph", params={"mode": "local", "workspace_id": a_id})).json()
            node_id = next(
                node["id"]
                for node in graph_a["nodes"]
                if node["type"] == "PAGE" and node["canonical_key"] == url
            )
            graph_b = (await client.get("/api/graph", params={"mode": "local", "workspace_id": b_id})).json()
            assert any(node["id"] == node_id and node["title"] == "PG_B" for node in graph_b["nodes"])
            detail_a = (await client.get(f"/api/nodes/{node_id}", params={"workspace_id": a_id})).json()
            detail_b = (await client.get(f"/api/nodes/{node_id}", params={"workspace_id": b_id})).json()
            assert "PG_CONTENT_A2" in detail_a["page"]["text_excerpt"]
            assert "PG_CONTENT_B" not in detail_a["page"]["text_excerpt"]
            assert "PG_CONTENT_B" in detail_b["page"]["text_excerpt"]
            assert "PG_CONTENT_A2" not in detail_b["page"]["text_excerpt"]
            history = (
                await client.get(f"/api/nodes/{node_id}/history", params={"workspace_id": a_id})
            ).json()
            history_b = (
                await client.get(f"/api/nodes/{node_id}/history", params={"workspace_id": b_id})
            ).json()
            assert history["count"] == 2
            assert history_b["count"] == 1
            async with app.state.session_factory() as session:
                assert (
                    await session.scalar(
                        select(func.count()).select_from(Node).where(Node.canonical_key == url)
                    )
                    == 1
                )
                snapshots = await session.scalar(
                    select(func.count())
                    .select_from(PageSnapshot)
                    .where(PageSnapshot.workspace_id == a_id, PageSnapshot.node_id == node_id)
                )
                assert int(snapshots or 0) == 2
                pages_count = await session.scalar(
                    select(func.count()).select_from(Page).where(Page.node_id == node_id)
                )
                assert pages_count == 2

            # Deleting A must cascade its snapshots/pages on PostgreSQL, keeping B's.
            deleted = await client.delete(f"/api/workspaces/{a_id}")
            assert deleted.status_code == 204
            async with app.state.session_factory() as session:
                assert await session.get(Workspace, a_id) is None
                assert await session.get(Node, node_id) is not None
                assert (
                    await session.scalar(
                        select(func.count())
                        .select_from(PageSnapshot)
                        .where(PageSnapshot.workspace_id == a_id)
                    )
                    == 0
                )
                assert (
                    await session.scalar(
                        select(func.count()).select_from(Page).where(Page.workspace_id == b_id)
                    )
                    == 1
                )
        finally:
            await client.delete(f"/api/workspaces/{a_id}")
            await client.delete(f"/api/workspaces/{b_id}")


@pytest.mark.skipif(not REDIS_URL, reason="TEST_REDIS_URL is not configured")
async def test_redis_queue_ack_requeue_cache_and_worker_heartbeat(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,
        database_url=f"sqlite+aiosqlite:///{(tmp_path / 'worker.db').as_posix()}",
        redis_enabled=True,
        redis_url=REDIS_URL,
        crawler_mode="redis",
        scheduler_enabled=False,
        demo_auto_seed=False,
        app_env="test",
    )
    bridge = RedisBridge(settings)
    assert await bridge.connect() is True
    try:
        await bridge._client.delete(CRAWL_QUEUE_KEY, CRAWL_PROCESSING_KEY)  # type: ignore[attr-defined]
        assert await bridge.enqueue_job("job-1") is True
        assert await bridge.enqueue_job("job-2") is True
        assert await bridge.queue_length() == 2
        first = await bridge.dequeue_job(timeout=1)
        assert first == "job-1"
        assert await bridge.queue_length() == 1
        assert await bridge.processing_length() == 1
        assert await bridge.ack_job("job-1") is True
        assert await bridge.processing_length() == 0
        second = await bridge.dequeue_job(timeout=1)
        assert second == "job-2"
        assert await bridge.processing_length() == 1
        # Simulate a worker crash: a fresh bridge requeues the in-flight id.
        bridge2 = RedisBridge(settings)
        assert await bridge2.connect() is True
        try:
            requeued = await bridge2.requeue_inflight()
            assert requeued == 1
            assert await bridge2.processing_length() == 0
            assert await bridge2.queue_length() == 1
            assert await bridge2.dequeue_job(timeout=1) == "job-2"
            assert await bridge2.ack_job("job-2") is True
        finally:
            await bridge2.close()

        # Cache: valid JSON round-trip, TTL, corrupt payload ignored safely.
        assert await bridge.cache_set_json("atlas:test:key", {"a": 1}, 30) is True
        assert await bridge.cache_get_json("atlas:test:key") == {"a": 1}
        ttl = await bridge._client.ttl("atlas:test:key")  # type: ignore[attr-defined]
        assert 0 < int(ttl) <= 30
        await bridge._client.set("atlas:test:bad", "{broken json", ex=30)  # type: ignore[attr-defined]
        assert await bridge.cache_get_json("atlas:test:bad") is None
        await bridge._client.delete("atlas:test:key", "atlas:test:bad")  # type: ignore[attr-defined]
    finally:
        await bridge.close()

    # Real worker start/heartbeat with an empty queue (no external site access).
    processed = await run_worker(settings, max_empty_polls=1)
    assert processed == 0
    from app.db import create_engine, create_session_factory
    from app.services.heartbeat import get_worker_heartbeat

    engine = create_engine(settings.database_url)
    factory = create_session_factory(engine)
    try:
        async with factory() as session:
            heartbeat = await get_worker_heartbeat(session)
            assert heartbeat is not None
            assert heartbeat.last_seen_at is not None
    finally:
        await engine.dispose()


async def test_redis_transient_outage_reports_unavailable_health(tmp_path: Path) -> None:
    # A deliberately unreachable port: bridge must degrade cleanly, not crash callers.
    settings = make_settings(
        tmp_path,
        redis_enabled=True,
        redis_url="redis://127.0.0.1:1/0",
        crawler_mode="inline",
        scheduler_enabled=False,
    )
    fetcher = FakeCrawlerFetcher(
        pages={"https://fallback.test/": {"html": page_html("F", "F", "Fallback works.")}}
    )
    async with running_client(settings, fetcher=fetcher) as (client, app):
        health = (await client.get("/api/health")).json()
        assert health["status"] == "healthy"  # local inline mode does not depend on optional Redis
        assert health["components"]["redis"]["status"] == "unavailable"
        assert health["components"]["worker"]["status"] == "healthy"
        assert app.state.redis is not None
        # A crawl still works through inline fallback with Redis unavailable.
        ws = (await client.post("/api/workspaces", json={"title": "Fallback"})).json()
        response = await client.post(
            f"/api/workspaces/{ws['id']}/crawl",
            json={
                "url": "https://fallback.test/",
                "max_depth": 0,
                "max_pages": 1,
                "follow_external": False,
                "request_delay_ms": 250,
            },
        )
        assert response.status_code == 201
        job = await wait_for_job(client, response.json()["id"], lambda item: item["status"] == "completed")
        assert job["pages_fetched"] == 1
