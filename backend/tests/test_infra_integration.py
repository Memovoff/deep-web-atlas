"""Real PostgreSQL / Redis integration tests.

These run in CI with service containers (or locally when TEST_DATABASE_URL /
TEST_REDIS_URL are set) and are skipped otherwise. Mocks are not used here.
"""

from __future__ import annotations

import asyncio
import json
import os
from datetime import timedelta
from functools import partial
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
from alembic.config import Config
from sqlalchemy import func, select

from alembic import command
from app.api import workspaces as workspaces_api
from app.config import Settings
from app.db import create_engine, create_session_factory, init_database
from app.models import (
    CrawlEvent,
    CrawlJob,
    CrawlReservation,
    CrawlSchedule,
    CrawlTask,
    Edge,
    Node,
    Note,
    Page,
    PageSnapshot,
    Workspace,
    WorkspaceMember,
    utcnow,
)
from app.services import ai as ai_service
from app.services import authz as authz_service
from app.services import crawler as crawler_service
from app.services import scheduler as scheduler_service
from app.services.leases import claim_job_lease, guard_owned_lease, recover_expired_jobs
from app.services.queue_recovery import recover_worker_queue_state
from app.services.redis_bridge import (
    CRAWL_PROCESSING_KEY,
    CRAWL_QUEUE_KEY,
    RedisBridge,
)
from app.services.scheduler import run_due_schedules
from app.worker import run_worker
from tests.api_write_race import (
    OPERATIONS,
    add_member_to_workspace,
    restore_member_role,
    run_mutation_first,
    run_revocation_first,
    setup_operation,
)
from tests.authz_race import (
    assert_blocks_on_workspace_lock,
    finish_tasks,
    pause_after_lock,
    signal_before_lock,
)
from tests.conftest import (
    create_workspace,
    make_settings,
    register_user,
    running_client,
    running_unsigned_client,
)
from tests.test_crawler import FakeCrawlerFetcher, wait_for_job
from tests.test_queue_reliability import FakeQueueBridge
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


@pytest.mark.skipif(not PG_URL, reason="TEST_DATABASE_URL is not configured")
async def test_postgres_atomic_reservation_race_and_lease_ownership(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.setenv("ALEMBIC_DATABASE_URL", PG_URL)
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    await asyncio.to_thread(command.upgrade, cfg, "head")
    await asyncio.to_thread(command.check, cfg)

    url = "https://pg-race.test/page"
    directory = tmp_path / "pg-race"
    directory.mkdir()
    gate = asyncio.Event()

    async def on_fetch(target: str, _fetcher: Any) -> None:
        if target == url:
            await asyncio.wait_for(gate.wait(), timeout=15)

    fetcher = FakeCrawlerFetcher(
        pages={url: {"html": page_html("PG_RACE", "PG race desc", "PG race content")}},
        on_fetch=on_fetch,
    )
    settings = Settings(
        _env_file=None,
        database_url=PG_URL,
        auto_create_tables=False,
        demo_auto_seed=False,
        redis_enabled=False,
        crawler_mode="inline",
        scheduler_enabled=False,
        queue_reconcile_interval_s=0,
        app_env="test",
    )
    async with running_client(settings, fetcher=fetcher) as (client, app):
        ws = await create_workspace(client, f"PG race {uuid4().hex[:8]}")
        ws_id = ws["id"]
        try:
            body = {
                "url": url,
                "max_depth": 0,
                "max_pages": 1,
                "max_pages_per_domain": 1,
                "follow_external": False,
                "request_delay_ms": 250,
            }
            responses = await asyncio.gather(
                *(client.post(f"/api/workspaces/{ws_id}/crawl", json=body) for _ in range(6))
            )
            statuses = [response.status_code for response in responses]
            assert statuses.count(201) == 1, statuses
            assert statuses.count(409) == 5, statuses
            winner = next(r for r in responses if r.status_code == 201).json()
            session_factory = app.state.session_factory
            async with session_factory() as session:
                reservations = (
                    await session.scalars(
                        select(CrawlReservation).where(CrawlReservation.workspace_id == ws_id)
                    )
                ).all()
                assert len(reservations) == 1 and reservations[0].job_id == winner["id"]
            gate.set()
            completed = await wait_for_job(client, winner["id"], lambda item: item["status"] == "completed")
            assert completed["pages_fetched"] == 1
            async with session_factory() as session:
                assert await session.get(CrawlReservation, ws_id) is None

            # Lease ownership and concurrent claim on real PostgreSQL row locks.
            now = utcnow().replace(microsecond=0)
            async with session_factory() as session:
                expired = CrawlJob(
                    workspace_id=ws_id,
                    root_url="https://pg-race.test/expired",
                    status="running",
                    worker_id="pg-dead",
                    lease_until=now - timedelta(seconds=30),
                    max_depth=0,
                    max_pages=1,
                    max_pages_per_domain=1,
                    follow_external=False,
                    request_delay_ms=250,
                )
                live = CrawlJob(
                    workspace_id=ws_id,
                    root_url="https://pg-race.test/live",
                    status="running",
                    worker_id="pg-live",
                    lease_until=now + timedelta(seconds=60),
                    max_depth=0,
                    max_pages=1,
                    max_pages_per_domain=1,
                    follow_external=False,
                    request_delay_ms=250,
                )
                session.add_all([expired, live])
                await session.flush()
                for job_id, task_status in ((expired.id, "running"), (live.id, "running")):
                    session.add(
                        CrawlTask(
                            job_id=job_id,
                            url="https://pg-race.test/task",
                            normalized_url="https://pg-race.test/task",
                            url_hash=f"hash-{job_id}",
                            domain="pg-race.test",
                            status=task_status,
                        )
                    )
                await session.commit()
                expired_id, live_id = expired.id, live.id

            recovered = await recover_expired_jobs(session_factory)
            assert expired_id in recovered
            async with session_factory() as session:
                live_row = await session.get(CrawlJob, live_id)
                assert live_row is not None and live_row.status == "running"
                assert live_row.worker_id == "pg-live"
                expired_row = await session.get(CrawlJob, expired_id)
                assert expired_row is not None and expired_row.status == "queued"
                assert expired_row.worker_id is None and expired_row.lease_until is None

            async def claim(worker: str) -> bool:
                async with session_factory() as session:
                    claimed = await claim_job_lease(session, expired_id, worker, ttl_s=30)
                    await session.commit()
                    return claimed is not None

            claim_results = await asyncio.gather(claim("pg-owner-a"), claim("pg-owner-b"))
            assert claim_results.count(True) == 1, claim_results
            async with session_factory() as session:
                row = await session.get(CrawlJob, expired_id)
                assert row is not None and row.status == "running"
                assert row.worker_id in {"pg-owner-a", "pg-owner-b"}
                assert await claim_job_lease(session, live_id, "pg-intruder", ttl_s=30) is None
                await session.rollback()
                assert await guard_owned_lease(session, expired_id, "pg-other", ttl_s=30) is None
                await session.rollback()
        finally:
            await client.delete(f"/api/workspaces/{ws_id}")


@pytest.mark.skipif(not PG_URL, reason="TEST_DATABASE_URL is not configured")
async def test_postgres_concurrent_owner_mutations_keep_owner(tmp_path: Path, monkeypatch: Any) -> None:
    """Race concurrent owner removals and demotions on real PostgreSQL row locks."""
    monkeypatch.setenv("ALEMBIC_DATABASE_URL", PG_URL)
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    await asyncio.to_thread(command.upgrade, cfg, "head")
    await asyncio.to_thread(command.check, cfg)

    tag = uuid4().hex[:10]
    first_email = f"pg-owner1-{tag}@example.test"
    second_email = f"pg-owner2-{tag}@example.test"
    settings = Settings(
        _env_file=None,
        database_url=PG_URL,
        auto_create_tables=False,
        demo_auto_seed=False,
        redis_enabled=False,
        crawler_mode="inline",
        scheduler_enabled=False,
        queue_reconcile_interval_s=0,
        app_env="test",
        argon2_time_cost=1,
        argon2_memory_cost_kib=4096,
        argon2_parallelism=1,
        auth_register_max_attempts=50,
        auth_login_max_attempts=50,
    )
    cleanup_ids: list[str] = []
    original_lock = workspaces_api.lock_workspace_for_authorization

    def synchronized_lock():
        arrived = 0
        both_ready = asyncio.Event()

        async def lock(session: Any, workspace_id: str, *, fresh_transaction: bool = False) -> None:
            nonlocal arrived
            arrived += 1
            if arrived >= 2:
                both_ready.set()
            await asyncio.wait_for(both_ready.wait(), timeout=5)
            await original_lock(session, workspace_id, fresh_transaction=fresh_transaction)

        return lock

    async with running_unsigned_client(settings) as (first, app):
        first_data = await register_user(
            first,
            email=first_email,
            display_name="PG Owner One",
            password="OwnerOnePassw0rd!1",
        )
        first_id = first_data["user"]["id"]
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as second:
            second_data = await register_user(
                second,
                email=second_email,
                display_name="PG Owner Two",
                password="OwnerTwoPassw0rd!2",
            )
            second_id = second_data["user"]["id"]
            try:
                # Scenario 1: two owners remove themselves simultaneously.
                ws = await create_workspace(first, f"PG owner removal race {tag}")
                ws_id = ws["id"]
                cleanup_ids.append(ws_id)
                added = await first.post(
                    f"/api/workspaces/{ws_id}/members",
                    json={"email": second_email, "role": "owner"},
                )
                assert added.status_code == 201, added.text
                assert added.json()["role"] == "owner"
                monkeypatch.setattr(
                    workspaces_api,
                    "lock_workspace_for_authorization",
                    synchronized_lock(),
                )
                first_response, second_response = await asyncio.wait_for(
                    asyncio.gather(
                        first.delete(f"/api/workspaces/{ws_id}/members/{first_id}"),
                        second.delete(f"/api/workspaces/{ws_id}/members/{second_id}"),
                    ),
                    timeout=10,
                )
                statuses = {
                    first_id: first_response.status_code,
                    second_id: second_response.status_code,
                }
                assert sorted(statuses.values()) == [204, 409], (
                    statuses,
                    first_response.text,
                    second_response.text,
                )
                remaining_id = next(user_id for user_id, code in statuses.items() if code == 409)
                async with app.state.session_factory() as session:
                    members = (
                        await session.scalars(
                            select(WorkspaceMember).where(WorkspaceMember.workspace_id == ws_id)
                        )
                    ).all()
                    owners = [row for row in members if row.role == "owner"]
                    assert len(owners) == 1
                    assert owners[0].user_id == remaining_id
                remaining_client = first if remaining_id == first_id else second
                removed_client = second if remaining_id == first_id else first
                remaining_view = await remaining_client.get(f"/api/workspaces/{ws_id}")
                assert remaining_view.status_code == 200
                assert remaining_view.json()["role"] == "owner"
                assert (await removed_client.get(f"/api/workspaces/{ws_id}")).status_code == 404

                # Scenario 2: two owners demote themselves to viewer simultaneously.
                ws_b = await create_workspace(first, f"PG owner demotion race {tag}")
                ws_b_id = ws_b["id"]
                cleanup_ids.append(ws_b_id)
                added_again = await first.post(
                    f"/api/workspaces/{ws_b_id}/members",
                    json={"email": second_email, "role": "owner"},
                )
                assert added_again.status_code == 201, added_again.text
                monkeypatch.setattr(
                    workspaces_api,
                    "lock_workspace_for_authorization",
                    synchronized_lock(),
                )
                first_demote, second_demote = await asyncio.wait_for(
                    asyncio.gather(
                        first.patch(
                            f"/api/workspaces/{ws_b_id}/members/{first_id}",
                            json={"role": "viewer"},
                        ),
                        second.patch(
                            f"/api/workspaces/{ws_b_id}/members/{second_id}",
                            json={"role": "viewer"},
                        ),
                    ),
                    timeout=10,
                )
                demote_statuses = {
                    first_id: first_demote.status_code,
                    second_id: second_demote.status_code,
                }
                assert sorted(demote_statuses.values()) == [200, 409], (
                    demote_statuses,
                    first_demote.text,
                    second_demote.text,
                )
                owner_after = next(user_id for user_id, code in demote_statuses.items() if code == 409)
                async with app.state.session_factory() as session:
                    members = (
                        await session.scalars(
                            select(WorkspaceMember).where(WorkspaceMember.workspace_id == ws_b_id)
                        )
                    ).all()
                    owners = [row for row in members if row.role == "owner"]
                    assert len(owners) == 1
                    assert owners[0].user_id == owner_after
                owner_client = first if owner_after == first_id else second
                demoted_client = second if owner_after == first_id else first
                assert (await owner_client.get(f"/api/workspaces/{ws_b_id}")).json()["role"] == "owner"
                demoted_view = await demoted_client.get(f"/api/workspaces/{ws_b_id}")
                assert demoted_view.status_code == 200
                assert demoted_view.json()["role"] == "viewer"
            finally:
                for workspace_id in cleanup_ids:
                    async with app.state.session_factory() as session:
                        row = await session.get(Workspace, workspace_id)
                        if row is not None:
                            await session.delete(row)
                            await session.commit()


@pytest.mark.skipif(not PG_URL, reason="TEST_DATABASE_URL is not configured")
async def test_postgres_background_writes_serialize_with_membership_lock(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """On real PostgreSQL, background persistence waits for the workspace row lock."""
    monkeypatch.setenv("ALEMBIC_DATABASE_URL", PG_URL)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-secret-key")
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    await asyncio.to_thread(command.upgrade, cfg, "head")
    await asyncio.to_thread(command.check, cfg)

    tag = uuid4().hex[:10]
    owner_email = f"pg-bg-owner-{tag}@example.test"
    member_email = f"pg-bg-member-{tag}@example.test"
    crawler_url = f"https://pg-bg-{tag}.test/page"
    fetch_started = asyncio.Event()
    release_fetch = asyncio.Event()

    async def on_fetch(target: str, _fetcher: Any) -> None:
        if target == crawler_url:
            fetch_started.set()
            await asyncio.wait_for(release_fetch.wait(), timeout=10)

    fetcher = FakeCrawlerFetcher(
        pages={crawler_url: {"html": page_html("PG race", "desc", "content " * 20)}},
        on_fetch=on_fetch,
    )
    provider_state: dict[str, Any] = {"mode": "analyze", "returned": asyncio.Event()}

    async def ai_handler(request: httpx.Request) -> httpx.Response:
        provider_state["returned"].set()
        if provider_state["mode"] == "analyze":
            content = {
                "summary": "Проверяемый вывод AI о странице.",
                "key_points": [],
                "topics": [],
                "hypotheses": [],
            }
        else:
            content = {
                "suggestions": [
                    {
                        "candidate_index": 1,
                        "relation_type": "ABOUT",
                        "rationale": "Кандидат связан с фокусом по описанию.",
                        "evidence_quote": "Кандидат: отчёт о качестве воздуха.",
                        "confidence": 0.25,
                    }
                ]
            }
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": json.dumps(content, ensure_ascii=False)}}]},
        )

    settings = Settings(
        _env_file=None,
        database_url=PG_URL,
        auto_create_tables=False,
        demo_auto_seed=False,
        redis_enabled=False,
        crawler_mode="inline",
        scheduler_enabled=False,
        queue_reconcile_interval_s=0,
        app_env="test",
        ai_model="test-model",
        ai_base_url="https://ai.test/v1",
        argon2_time_cost=1,
        argon2_memory_cost_kib=4096,
        argon2_parallelism=1,
        auth_register_max_attempts=50,
        auth_login_max_attempts=50,
    )
    cleanup_ids: list[str] = []
    real_workspace_lock = workspaces_api.lock_workspace_for_authorization
    real_crawler_lock = getattr(
        crawler_service,
        "lock_workspace_for_authorization",
        authz_service.lock_workspace_for_authorization,
    )
    real_scheduler_lock = getattr(
        scheduler_service,
        "lock_workspace_for_authorization",
        authz_service.lock_workspace_for_authorization,
    )
    real_ai_lock = getattr(
        ai_service,
        "lock_workspace_for_authorization",
        authz_service.lock_workspace_for_authorization,
    )

    async def _no_stale_cleanup(_factory: Any) -> int:
        return 0

    monkeypatch.setattr(scheduler_service, "cleanup_stale_reservations", _no_stale_cleanup)

    async with running_unsigned_client(
        settings, fetcher=fetcher, ai_transport=httpx.MockTransport(ai_handler)
    ) as (owner, app):
        await register_user(
            owner,
            email=owner_email,
            display_name="PG BG Owner",
            password="OwnerPassw0rd!1",
        )
        ws = await create_workspace(owner, f"PG BG lock {tag}")
        ws_id = ws["id"]
        cleanup_ids.append(ws_id)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as member:
            member_data = await register_user(
                member,
                email=member_email,
                display_name="PG BG Member",
                password="MemberPassw0rd!1",
            )
            member_id = member_data["user"]["id"]
            added = await owner.post(
                f"/api/workspaces/{ws_id}/members",
                json={"email": member_email, "role": "member"},
            )
            assert added.status_code == 201, added.text
            focus = (
                await owner.post(
                    f"/api/workspaces/{ws_id}/nodes",
                    json={
                        "type": "TOPIC",
                        "title": "Фокус",
                        "url": f"https://pg-ai-{tag}.test/focus",
                        "description": "Фокус: проверяемая страница о качестве воздуха.",
                    },
                )
            ).json()["node"]
            await owner.post(
                f"/api/workspaces/{ws_id}/nodes",
                json={
                    "type": "TOPIC",
                    "title": "Кандидат",
                    "url": f"https://pg-ai-{tag}.test/candidate",
                    "description": "Кандидат: отчёт о качестве воздуха.",
                },
            )

            async def restore_member_role() -> None:
                restored = await owner.patch(
                    f"/api/workspaces/{ws_id}/members/{member_id}",
                    json={"role": "member"},
                )
                assert restored.status_code == 200, restored.text

            async def race_with_paused_revocation(
                target_module: Any,
                real_target_lock: Any,
                task_factory: Any,
                *,
                prepare: Any = None,
            ) -> Any:
                entered = asyncio.Event()
                release_revocation = asyncio.Event()
                monkeypatch.setattr(
                    workspaces_api,
                    "lock_workspace_for_authorization",
                    pause_after_lock(real_workspace_lock, entered, release_revocation),
                )
                revocation_task = asyncio.create_task(
                    owner.patch(
                        f"/api/workspaces/{ws_id}/members/{member_id}",
                        json={"role": "viewer"},
                    )
                )
                background_task: asyncio.Task[Any] | None = None
                try:
                    await asyncio.wait_for(entered.wait(), timeout=5)
                    attempted = asyncio.Event()
                    monkeypatch.setattr(
                        target_module,
                        "lock_workspace_for_authorization",
                        signal_before_lock(real_target_lock, attempted),
                        raising=False,
                    )
                    background_task = task_factory()
                    if prepare is not None:
                        prepare()
                    await assert_blocks_on_workspace_lock(background_task, attempted)
                    release_revocation.set()
                    revoked = await asyncio.wait_for(revocation_task, timeout=5)
                    assert revoked.status_code == 200, revoked.text
                    return await asyncio.wait_for(background_task, timeout=5)
                finally:
                    release_revocation.set()
                    await finish_tasks([revocation_task, background_task])
                    monkeypatch.setattr(
                        workspaces_api, "lock_workspace_for_authorization", real_workspace_lock
                    )
                    monkeypatch.setattr(
                        target_module,
                        "lock_workspace_for_authorization",
                        real_target_lock,
                        raising=False,
                    )

            try:
                # Crawler: fetch finishes while revocation holds the workspace lock.
                started = await member.post(
                    f"/api/workspaces/{ws_id}/crawl",
                    json={
                        "url": crawler_url,
                        "max_depth": 0,
                        "max_pages": 1,
                        "max_pages_per_domain": 1,
                        "follow_external": False,
                        "request_delay_ms": 250,
                    },
                )
                assert started.status_code == 201, started.text
                job_id = started.json()["id"]
                await asyncio.wait_for(fetch_started.wait(), timeout=5)
                control = app.state.crawl_manager._controls.get(job_id)
                assert control is not None and control.task is not None
                worker_task = control.task
                await race_with_paused_revocation(
                    crawler_service,
                    real_crawler_lock,
                    lambda: worker_task,
                    prepare=release_fetch.set,
                )
                async with app.state.session_factory() as session:
                    job = await session.get(CrawlJob, job_id)
                    assert job is not None
                    assert job.status == "failed"
                    assert job.error is not None and "Доступ" in job.error
                    assert (job.pages_fetched, job.pages_failed, job.pages_skipped) == (0, 0, 0)
                    assert await session.get(CrawlReservation, ws_id) is None
                    tasks = (await session.scalars(select(CrawlTask).where(CrawlTask.job_id == job_id))).all()
                    assert len(tasks) == 1
                    assert tasks[0].status == "skipped"
                    assert tasks[0].error == "authorization_revoked"
                    assert (
                        await session.scalar(
                            select(func.count()).select_from(Page).where(Page.workspace_id == ws_id)
                        )
                        == 0
                    )
                    assert (
                        await session.scalar(
                            select(func.count())
                            .select_from(PageSnapshot)
                            .where(PageSnapshot.workspace_id == ws_id)
                        )
                        == 0
                    )
                    assert (
                        await session.scalar(
                            select(func.count()).select_from(Edge).where(Edge.workspace_id == ws_id)
                        )
                        == 0
                    )
                    assert (
                        await session.scalar(
                            select(func.count()).select_from(Node).where(Node.canonical_key == crawler_url)
                        )
                        == 0
                    )
                await restore_member_role()

                # Scheduler: revocation holds the workspace lock while claim waits.
                saved = await member.put(
                    f"/api/workspaces/{ws_id}/schedule",
                    json={
                        "enabled": True,
                        "root_url": f"https://pg-schedule-{tag}.test/",
                        "interval_minutes": 60,
                        "timezone": "UTC",
                        "max_depth": 0,
                        "max_pages": 1,
                        "max_pages_per_domain": 1,
                        "follow_external": False,
                        "request_delay_ms": 250,
                    },
                )
                assert saved.status_code == 200, saved.text
                schedule_id = saved.json()["id"]
                moment = utcnow().replace(microsecond=0) + timedelta(minutes=2)
                async with app.state.session_factory() as session:
                    schedule = await session.get(CrawlSchedule, schedule_id)
                    assert schedule is not None
                    schedule.next_run_at = moment - timedelta(minutes=1)
                    await session.commit()
                    jobs_before = int(
                        await session.scalar(
                            select(func.count()).select_from(CrawlJob).where(CrawlJob.workspace_id == ws_id)
                        )
                        or 0
                    )
                started_ids = await race_with_paused_revocation(
                    scheduler_service,
                    real_scheduler_lock,
                    lambda: asyncio.create_task(
                        run_due_schedules(
                            app.state.session_factory,
                            settings,
                            app.state.crawl_manager,
                            now=moment,
                        )
                    ),
                )
                assert started_ids == []
                async with app.state.session_factory() as session:
                    schedule = await session.get(CrawlSchedule, schedule_id)
                    assert schedule is not None
                    assert schedule.enabled is False
                    assert schedule.status == "disabled"
                    assert "прав" in (schedule.last_error or "")
                    jobs_after = int(
                        await session.scalar(
                            select(func.count()).select_from(CrawlJob).where(CrawlJob.workspace_id == ws_id)
                        )
                        or 0
                    )
                    assert jobs_after == jobs_before
                    assert await session.get(CrawlReservation, ws_id) is None
                await restore_member_role()

                # AI analyze + relations: provider returns, write waits for lock.
                def create_ai_task(action_name: str) -> Any:
                    if action_name == "analyze":
                        return asyncio.create_task(
                            member.post(
                                "/api/ai/analyze",
                                json={
                                    "workspace_id": ws_id,
                                    "node_id": focus["id"],
                                    "save_note": True,
                                },
                            )
                        )
                    return asyncio.create_task(
                        member.post(
                            "/api/ai/relations",
                            json={
                                "workspace_id": ws_id,
                                "node_id": focus["id"],
                                "apply": True,
                            },
                        )
                    )

                for action in ("analyze", "relations"):
                    provider_state["mode"] = action
                    provider_state["returned"] = asyncio.Event()
                    response = await race_with_paused_revocation(
                        ai_service,
                        real_ai_lock,
                        partial(create_ai_task, action),
                    )
                    assert provider_state["returned"].is_set()
                    assert response.status_code == 403, response.text
                    assert "Доступ" in response.json()["detail"]
                    async with app.state.session_factory() as session:
                        assert (
                            await session.scalar(
                                select(func.count()).select_from(Note).where(Note.workspace_id == ws_id)
                            )
                            == 0
                        )
                        assert (
                            await session.scalar(
                                select(func.count()).select_from(Edge).where(Edge.workspace_id == ws_id)
                            )
                            == 0
                        )
                    await restore_member_role()
            finally:
                for workspace_id in cleanup_ids:
                    async with app.state.session_factory() as session:
                        row = await session.get(Workspace, workspace_id)
                        if row is not None:
                            await session.delete(row)
                            await session.commit()


@pytest.mark.skipif(not PG_URL, reason="TEST_DATABASE_URL is not configured")
async def test_postgres_api_write_endpoints_serialize_with_membership_lock(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """All synchronous workspace write APIs serialize with revocation on PostgreSQL."""
    monkeypatch.setenv("ALEMBIC_DATABASE_URL", PG_URL)
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    await asyncio.to_thread(command.upgrade, cfg, "head")
    await asyncio.to_thread(command.check, cfg)

    tag = uuid4().hex[:10]
    owner_email = f"pg-api-owner-{tag}@example.test"
    member_email = f"pg-api-member-{tag}@example.test"
    settings = Settings(
        _env_file=None,
        database_url=PG_URL,
        auto_create_tables=False,
        demo_auto_seed=False,
        redis_enabled=True,
        crawler_mode="redis",
        scheduler_enabled=False,
        queue_reconcile_interval_s=0,
        app_env="test",
        argon2_time_cost=1,
        argon2_memory_cost_kib=4096,
        argon2_parallelism=1,
        auth_register_max_attempts=50,
        auth_login_max_attempts=50,
    )
    bridge = FakeQueueBridge()
    fetcher = FakeCrawlerFetcher()
    cleanup_ids: list[str] = []
    async with running_unsigned_client(settings, fetcher=fetcher, redis_bridge=bridge) as (owner, app):
        await register_user(
            owner,
            email=owner_email,
            display_name="PG API Race Owner",
            password="OwnerPassw0rd!1",
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as member:
            member_data = await register_user(
                member,
                email=member_email,
                display_name="PG API Race Member",
                password="MemberPassw0rd!1",
            )
            member_id = member_data["user"]["id"]
            try:
                for operation in OPERATIONS:
                    ws = await create_workspace(owner, f"PG API write race {operation} {tag}")
                    ws_id = ws["id"]
                    cleanup_ids.append(ws_id)
                    await add_member_to_workspace(owner, ws_id, member_email)
                    state = await setup_operation(app, member, ws_id, operation)
                    await run_revocation_first(
                        app,
                        member,
                        workspace_id=ws_id,
                        member_id=member_id,
                        operation=operation,
                        state=state,
                        monkeypatch=monkeypatch,
                    )
                    await restore_member_role(owner, ws_id, member_id)
                    await run_mutation_first(
                        app,
                        member,
                        workspace_id=ws_id,
                        member_id=member_id,
                        operation=operation,
                        state=state,
                        monkeypatch=monkeypatch,
                    )

                # A handler exception after taking the workspace lock must
                # release it so membership changes can proceed.
                ws = await create_workspace(owner, f"PG API exception lock {tag}")
                ws_id = ws["id"]
                cleanup_ids.append(ws_id)
                await add_member_to_workspace(owner, ws_id, member_email)
                created = await member.post(
                    f"/api/workspaces/{ws_id}/collections",
                    json={"name": "Коллекция для ошибки", "description": "Описание"},
                )
                assert created.status_code == 201, created.text
                missing = await member.delete(f"/api/collections/{created.json()['id']}/items/missing-node")
                assert missing.status_code == 404, missing.text
                demoted = await asyncio.wait_for(
                    owner.patch(
                        f"/api/workspaces/{ws_id}/members/{member_id}",
                        json={"role": "viewer"},
                    ),
                    timeout=5,
                )
                assert demoted.status_code == 200, demoted.text
                denied = await member.post(
                    f"/api/workspaces/{ws_id}/notes",
                    json={"body": "Запись после отзыва прав"},
                )
                assert denied.status_code == 403, denied.text
            finally:
                for workspace_id in cleanup_ids:
                    async with app.state.session_factory() as session:
                        row = await session.get(Workspace, workspace_id)
                        if row is not None:
                            await session.delete(row)
                            await session.commit()


@pytest.mark.skipif(not REDIS_URL, reason="TEST_REDIS_URL is not configured")
async def test_redis_queue_reliability_eviction_and_db_reconciliation(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,
        database_url=f"sqlite+aiosqlite:///{(tmp_path / 'redis-reliability.db').as_posix()}",
        redis_enabled=True,
        redis_url=REDIS_URL,
        crawler_mode="redis",
        scheduler_enabled=False,
        demo_auto_seed=False,
        app_env="test",
    )
    bridge = RedisBridge(settings)
    assert await bridge.connect() is True
    client = bridge._client  # type: ignore[attr-defined]
    assert client is not None

    def _config_value(raw: Any, name: str, default: str) -> str:
        if isinstance(raw, dict):
            return str(raw.get(name, default))
        if isinstance(raw, (list, tuple)):
            for index in range(0, len(raw) - 1, 2):
                if str(raw[index]) == name:
                    return str(raw[index + 1])
        return default

    original_policy = "noeviction"
    original_maxmemory = "0"
    try:
        await client.delete(CRAWL_QUEUE_KEY, CRAWL_PROCESSING_KEY)
        cfg_policy = await client.config_get("maxmemory-policy")
        original_policy = _config_value(cfg_policy, "maxmemory-policy", "noeviction")
        cfg_max = await client.config_get("maxmemory")
        original_maxmemory = _config_value(cfg_max, "maxmemory", "0")

        # Idempotent enqueue across queue and processing lists.
        assert await bridge.enqueue_job("dup-job") is True
        assert await bridge.enqueue_job("dup-job") is True
        assert await bridge.queue_items() == ["dup-job"]
        assert int(await client.ttl(CRAWL_QUEUE_KEY)) == -1
        assert await bridge.dequeue_job(timeout=1) == "dup-job"
        assert await bridge.processing_items() == ["dup-job"]
        assert await bridge.enqueue_job("dup-job") is True
        assert await bridge.queue_items() == []
        assert await bridge.processing_items() == ["dup-job"]
        assert int(await client.ttl(CRAWL_PROCESSING_KEY)) == -1
        assert await bridge.ack_job("dup-job") is True
        assert await bridge.processing_items() == []

        # Protected keys are never writable as cache; cache keys always have TTL.
        assert await bridge.cache_set_json(CRAWL_QUEUE_KEY, ["evil"], 30) is False
        assert await bridge.cache_set_json("atlas:test:cache-ok", {"a": 1}, 5) is True
        assert await bridge.cache_get_json("atlas:test:cache-ok") == {"a": 1}
        assert 0 < int(await client.ttl("atlas:test:cache-ok")) <= 5
        await client.delete("atlas:test:cache-ok")

        # Real eviction under volatile-lru must evict only cache keys with TTL,
        # never the persistent queue key.
        assert await bridge.enqueue_job("queue-survivor") is True
        await client.config_set("maxmemory-policy", "volatile-lru")
        await client.config_set("maxmemory", "16mb")
        stats_before = await client.info("stats")
        evicted_before = int(stats_before.get("evicted_keys", 0))
        for index in range(80):
            try:
                await client.set(f"atlas:test:evict:{index}", "x" * 400_000, ex=60)
            except Exception:
                continue
        stats_after = await client.info("stats")
        evicted_after = int(stats_after.get("evicted_keys", 0))
        assert evicted_after > evicted_before
        assert await bridge.queue_items() == ["queue-survivor"]
        assert await bridge.queue_length() == 1
        assert int(await client.ttl(CRAWL_QUEUE_KEY)) == -1
        # Cleanup cache keys created by the eviction pressure loop.
        evict_keys = [key async for key in client.scan_iter(match="atlas:test:evict:*")]
        if evict_keys:
            await client.delete(*evict_keys)
        assert await bridge.ack_job("queue-survivor") is True
        await client.delete(CRAWL_QUEUE_KEY, CRAWL_PROCESSING_KEY)
        # Restore config before the DB reconciliation assertions.
        await client.config_set("maxmemory-policy", original_policy)
        await client.config_set("maxmemory", original_maxmemory)

        # DB queued jobs missing from Redis are reconciled idempotently; live
        # leases are preserved; expired leases are recovered and requeued.
        engine = create_engine(settings.database_url)
        await init_database(engine)
        factory = create_session_factory(engine)
        try:
            async with factory() as session:
                workspace = Workspace(title="Redis reconciliation")
                session.add(workspace)
                await session.commit()
                ws_id = workspace.id
            now = utcnow().replace(microsecond=0)

            async def seed(status: str, worker: str | None, lease: Any, task_status: str) -> str:
                async with factory() as session:
                    job = CrawlJob(
                        workspace_id=ws_id,
                        root_url=f"https://redis-recon.test/{uuid4().hex}",
                        status=status,
                        worker_id=worker,
                        lease_until=lease,
                        max_depth=0,
                        max_pages=1,
                        max_pages_per_domain=1,
                        follow_external=False,
                        request_delay_ms=0,
                    )
                    session.add(job)
                    await session.flush()
                    session.add(
                        CrawlTask(
                            job_id=job.id,
                            url=job.root_url,
                            normalized_url=job.root_url,
                            url_hash=f"hash-{job.id}",
                            domain="redis-recon.test",
                            status=task_status,
                        )
                    )
                    await session.commit()
                    return job.id

            queued_id = await seed("queued", None, None, "queued")
            live_id = await seed("running", "redis-live", now + timedelta(seconds=60), "running")
            expired_id = await seed("running", "redis-dead", now - timedelta(seconds=60), "running")
            await client.rpush(CRAWL_PROCESSING_KEY, live_id)
            await client.rpush(CRAWL_PROCESSING_KEY, expired_id)

            stats = await recover_worker_queue_state(factory, bridge)
            assert stats["recovered"] >= 1
            queue_items = await bridge.queue_items()
            processing_items = await bridge.processing_items()
            assert processing_items == [live_id]
            assert queued_id in queue_items and expired_id in queue_items
            assert live_id not in queue_items
            assert queue_items.count(queued_id) == 1
            async with factory() as session:
                queued_row = await session.get(CrawlJob, queued_id)
                assert queued_row is not None and queued_row.enqueued_at is not None
                live_row = await session.get(CrawlJob, live_id)
                assert live_row is not None and live_row.status == "running"
                assert live_row.worker_id == "redis-live"
                expired_row = await session.get(CrawlJob, expired_id)
                assert expired_row is not None and expired_row.status == "queued"
                assert expired_row.worker_id is None and expired_row.lease_until is None

            # Redis flush: DB is source of truth; all queued jobs are re-enqueued once.
            await client.delete(CRAWL_QUEUE_KEY, CRAWL_PROCESSING_KEY)
            stats_again = await recover_worker_queue_state(factory, bridge)
            assert stats_again["enqueued"] >= 2
            refilled = await bridge.queue_items()
            assert refilled.count(queued_id) == 1
            assert refilled.count(expired_id) == 1
            assert live_id not in refilled
            stats_third = await recover_worker_queue_state(factory, bridge)
            assert stats_third["enqueued"] == 0
            assert await bridge.queue_items() == refilled
        finally:
            await client.delete(CRAWL_QUEUE_KEY, CRAWL_PROCESSING_KEY)
            await engine.dispose()
    finally:
        await client.delete(CRAWL_QUEUE_KEY, CRAWL_PROCESSING_KEY)
        evict_keys = [key async for key in client.scan_iter(match="atlas:test:evict:*")]
        if evict_keys:
            await client.delete(*evict_keys)
        await client.config_set("maxmemory-policy", original_policy)
        await client.config_set("maxmemory", original_maxmemory)
        await bridge.close()


@pytest.mark.skipif(not REDIS_URL, reason="TEST_REDIS_URL is not configured")
async def test_redis_worker_revalidates_revoked_initiator_and_acks_denied_job(tmp_path: Path) -> None:
    directory = tmp_path / "redis-authz"
    directory.mkdir()
    settings = Settings(
        _env_file=None,
        database_url=f"sqlite+aiosqlite:///{(directory / 'worker-authz.db').as_posix()}",
        redis_enabled=True,
        redis_url=REDIS_URL,
        crawler_mode="redis",
        scheduler_enabled=False,
        queue_reconcile_interval_s=0,
        demo_auto_seed=False,
        app_env="test",
        argon2_time_cost=1,
        argon2_memory_cost_kib=4096,
        auth_register_max_attempts=50,
        auth_login_max_attempts=50,
    )
    url = "https://redis-authz.test/page"
    fetcher = FakeCrawlerFetcher(pages={url: {"html": page_html("Redis authz", "desc", "content " * 20)}})
    bridge = RedisBridge(settings)
    assert await bridge.connect() is True
    await bridge._client.delete(CRAWL_QUEUE_KEY, CRAWL_PROCESSING_KEY)  # type: ignore[attr-defined]
    try:
        async with running_unsigned_client(settings, fetcher=fetcher, redis_bridge=bridge) as (
            owner,
            app,
        ):
            await register_user(
                owner,
                email="redis-owner@example.test",
                display_name="Redis Owner",
                password="OwnerPassw0rd!1",
            )
            ws = await create_workspace(owner, "Redis authz")
            ws_id = ws["id"]
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as member:
                member_data = await register_user(
                    member,
                    email="redis-member@example.test",
                    display_name="Redis Member",
                    password="MemberPassw0rd!1",
                )
                assert (
                    await owner.post(
                        f"/api/workspaces/{ws_id}/members",
                        json={"email": "redis-member@example.test", "role": "member"},
                    )
                ).status_code == 201
                started = await member.post(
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
                assert started.status_code == 201, started.text
                job_id = started.json()["id"]
                assert started.json()["queue"] == "redis"
                assert await bridge.queue_length() == 1
                demoted = await owner.patch(
                    f"/api/workspaces/{ws_id}/members/{member_data['user']['id']}",
                    json={"role": "viewer"},
                )
                assert demoted.status_code == 200

                processed = await run_worker(settings, max_empty_polls=2)
                assert processed >= 1
                job_status = None
                for _ in range(120):
                    async with app.state.session_factory() as session:
                        row = await session.get(CrawlJob, job_id)
                        assert row is not None
                        job_status = row.status
                        events = (
                            await session.scalars(select(CrawlEvent).where(CrawlEvent.job_id == job_id))
                        ).all()
                    if job_status == "failed" and any(
                        event.event_type == "job_authorization_revoked" for event in events
                    ):
                        break
                    await asyncio.sleep(0.05)
                assert job_status == "failed"
                # The denied job was acknowledged from Redis processing.
                for _ in range(80):
                    if await bridge.processing_length() == 0:
                        break
                    await asyncio.sleep(0.05)
                assert await bridge.processing_length() == 0
                async with app.state.session_factory() as session:
                    assert await session.get(CrawlReservation, ws_id) is None
                    row = await session.get(CrawlJob, job_id)
                    assert row is not None and row.worker_id is None and row.lease_until is None
    finally:
        try:
            if await bridge.connect() and bridge._client is not None:
                await bridge._client.delete(CRAWL_QUEUE_KEY, CRAWL_PROCESSING_KEY)  # type: ignore[attr-defined]
        except Exception:
            pass
        await bridge.close()
