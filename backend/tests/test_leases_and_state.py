"""R-03: worker lease ownership, renewal, stale-worker guards and state machine."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import func, select

from app.config import Settings
from app.db import create_engine, create_session_factory, init_database
from app.enums import TaskStatus
from app.models import (
    CrawlEvent,
    CrawlJob,
    CrawlTask,
    Page,
    PageSnapshot,
    Workspace,
    utcnow,
)
from app.services.crawler import CrawlManager, FetchOutcome
from app.services.job_state import (
    ALLOWED_JOB_TRANSITIONS,
    JobStateError,
    apply_job_status,
    assert_transition,
    can_transition,
)
from app.services.leases import (
    claim_job_lease,
    guard_owned_lease,
    recover_expired_jobs,
    release_owned_jobs,
    renew_worker_leases,
)
from app.services.network import FetchResult
from app.services.parser import ParsedPage
from tests.conftest import create_workspace, make_settings, running_client
from tests.test_crawler import FakeCrawlerFetcher, wait_for_job
from tests.test_workspace_isolation import page_html

URL = "https://lease.test/page"


def test_job_state_machine_allows_only_valid_transitions() -> None:
    assert can_transition("queued", "running")
    assert can_transition("running", "paused")
    assert can_transition("paused", "completed")
    assert can_transition("running", "queued")  # lease recovery / graceful release
    for terminal in ("completed", "failed", "cancelled"):
        assert not can_transition(terminal, "running")
        assert not can_transition(terminal, "queued")
        assert not can_transition(terminal, "paused")
        assert ALLOWED_JOB_TRANSITIONS[terminal] == frozenset()
    assert not can_transition("queued", "completed")
    assert can_transition("running", "running")
    assert_transition("completed", "completed")
    with pytest.raises(JobStateError):
        assert_transition("completed", "running")

    job = CrawlJob(
        id="job-state",
        workspace_id="ws-state",
        root_url=URL,
        status="queued",
        worker_id="w1",
        lease_until=None,
    )
    apply_job_status(job, "queued")  # no-op allowed
    apply_job_status(job, "running")
    assert job.status == "running" and job.started_at is not None
    apply_job_status(job, "paused")
    assert job.status == "paused" and job.worker_id == "w1"
    apply_job_status(job, "running", clear_lease=True)
    assert job.worker_id is None and job.lease_until is None
    apply_job_status(job, "completed")
    assert job.status == "completed" and job.finished_at is not None
    assert job.worker_id is None and job.lease_until is None
    with pytest.raises(JobStateError):
        apply_job_status(job, "failed")


async def _setup_db(tmp_path: Path, name: str = "leases.db") -> tuple[Settings, Any, Any]:
    settings = make_settings(
        tmp_path,
        database_url=f"sqlite+aiosqlite:///{(tmp_path / name).as_posix()}",
        scheduler_enabled=False,
        queue_reconcile_interval_s=0,
        crawler_request_delay_ms=0,
    )
    engine = create_engine(settings.database_url)
    await init_database(engine)
    session_factory = create_session_factory(engine)
    return settings, engine, session_factory


async def _make_workspace(session_factory: Any, title: str = "Lease WS") -> str:
    async with session_factory() as session:
        workspace = Workspace(title=title)
        session.add(workspace)
        await session.commit()
        return workspace.id


async def _make_job(
    session_factory: Any,
    workspace_id: str,
    *,
    url: str = URL,
    status: str = "queued",
    task_status: str = "queued",
    worker_id: str | None = None,
    lease_until: Any = None,
    max_pages: int = 1,
) -> tuple[str, str]:
    async with session_factory() as session:
        job = CrawlJob(
            workspace_id=workspace_id,
            root_url=url,
            status=status,
            worker_id=worker_id,
            lease_until=lease_until,
            max_depth=0,
            max_pages=max_pages,
            max_pages_per_domain=max_pages,
            follow_external=False,
            request_delay_ms=0,
            started_at=utcnow() if status in {"running", "paused"} else None,
        )
        session.add(job)
        await session.flush()
        task = CrawlTask(
            job_id=job.id,
            url=url,
            normalized_url=url,
            url_hash=f"hash-{job.id}",
            domain="lease.test",
            depth=0,
            status=task_status,
        )
        session.add(task)
        await session.commit()
        return job.id, task.id


def _outcome(url: str = URL, title: str = "Lease page") -> FetchOutcome:
    parsed = ParsedPage(
        title=title,
        description="Lease test page",
        text="Lease test content " * 30,
        language="ru",
        canonical_url=url,
        links=[],
        meta={},
    )
    fetched = FetchResult(
        url=url,
        status_code=200,
        headers={"content-type": "text/html"},
        content=b"<html></html>",
        text="<html></html>",
        content_type="text/html",
    )
    return FetchOutcome("fetched", parsed=parsed, fetched=fetched)


async def test_only_expired_lease_is_recovered_and_stale_worker_cannot_mutate(
    tmp_path: Path,
) -> None:
    settings, engine, session_factory = await _setup_db(tmp_path, "stale.db")
    managers: list[CrawlManager] = []
    try:
        ws_id = await _make_workspace(session_factory)
        now = utcnow().replace(microsecond=0)
        live_id, _ = await _make_job(
            session_factory,
            ws_id,
            status="running",
            task_status="running",
            worker_id="worker-live",
            lease_until=now + timedelta(seconds=60),
        )
        expired_id, expired_task_id = await _make_job(
            session_factory,
            ws_id,
            status="running",
            task_status="running",
            worker_id="worker-dead",
            lease_until=now - timedelta(seconds=60),
        )
        legacy_id, _ = await _make_job(
            session_factory,
            ws_id,
            status="running",
            task_status="running",
            worker_id=None,
            lease_until=None,
        )
        untracked_id, _ = await _make_job(
            session_factory,
            ws_id,
            status="running",
            task_status="running",
            worker_id="worker-untracked",
            lease_until=None,
        )

        recovered = await recover_expired_jobs(session_factory)
        assert recovered == [expired_id]
        async with session_factory() as session:
            expired = await session.get(CrawlJob, expired_id)
            assert expired is not None
            assert expired.status == "queued"
            assert expired.worker_id is None and expired.lease_until is None
            expired_task = await session.get(CrawlTask, expired_task_id)
            assert expired_task is not None and expired_task.status == "queued"
            live = await session.get(CrawlJob, live_id)
            assert live is not None and live.status == "running"
            assert live.worker_id == "worker-live" and live.lease_until is not None
            legacy = await session.get(CrawlJob, legacy_id)
            assert legacy is not None and legacy.status == "running"
            assert legacy.worker_id is None and legacy.lease_until is None
            untracked = await session.get(CrawlJob, untracked_id)
            assert untracked is not None and untracked.status == "running"
            assert untracked.worker_id == "worker-untracked"
            assert untracked.lease_until is None
            event_types = list(
                (
                    await session.scalars(
                        select(CrawlEvent.event_type).where(CrawlEvent.job_id == expired_id)
                    )
                ).all()
            )
            assert "job_lease_expired" in event_types

        # Live lease cannot be stolen; null-lease legacy rows are not expired rows.
        async with session_factory() as session:
            assert await claim_job_lease(session, live_id, "worker-other", ttl_s=30) is None
            await session.rollback()
            # NULL lease with another recorded owner is not proof of expiry.
            assert await claim_job_lease(session, untracked_id, "worker-other", ttl_s=30) is None
            await session.rollback()
            assert await guard_owned_lease(session, legacy_id, "worker-other", ttl_s=30) is None
            await session.rollback()
            claimed = await claim_job_lease(session, expired_id, "worker-other", ttl_s=30)
            assert claimed is not None
            assert claimed.status == "running"
            assert claimed.worker_id == "worker-other"
            assert claimed.lease_until is not None and claimed.lease_until > now
            await session.commit()

        # Stale worker ownership after reassignment: reads/writes must not corrupt.
        job_id, task_id = await _make_job(session_factory, ws_id)
        manager_a = CrawlManager(
            settings,
            session_factory,
            fetcher=FakeCrawlerFetcher(),
            worker_id="worker-a",
        )
        manager_b = CrawlManager(
            settings,
            session_factory,
            fetcher=FakeCrawlerFetcher(),
            worker_id="worker-b",
        )
        managers.extend([manager_a, manager_b])
        assert await manager_a._prepare_worker(job_id) == "claimed"
        snapshot_a = await manager_a._claim_next(job_id)
        assert snapshot_a is not None
        async with session_factory() as session:
            job = await session.get(CrawlJob, job_id)
            assert job is not None
            assert job.status == "running" and job.worker_id == "worker-a"
            # A second worker cannot reclaim a live lease.
            assert await manager_b._prepare_worker(job_id) == "busy"

        # Simulate a hung worker: expire the lease and recover the job.
        async with session_factory() as session:
            job = await session.get(CrawlJob, job_id)
            assert job is not None
            job.lease_until = utcnow().replace(microsecond=0) - timedelta(seconds=5)
            await session.commit()
        assert await recover_expired_jobs(session_factory) == [job_id]
        assert await manager_b._prepare_worker(job_id) == "claimed"
        snapshot_b = await manager_b._claim_next(job_id)
        assert snapshot_b is not None

        # Stale worker A cannot persist an outcome or mark the job failed.
        assert await manager_a._apply_outcome(job_id, task_id, _outcome()) is False
        await manager_a._mark_failed(job_id)
        async with session_factory() as session:
            job = await session.get(CrawlJob, job_id)
            assert job is not None
            assert job.status == "running"
            assert job.worker_id == "worker-b"
            assert job.pages_failed == 0 and job.pages_fetched == 0
            task = await session.get(CrawlTask, task_id)
            assert task is not None and task.status == TaskStatus.RUNNING.value
            assert await session.scalar(select(func.count()).select_from(PageSnapshot)) == 0
            assert await session.scalar(select(func.count()).select_from(Page)) == 0

        # New owner B completes the job exactly once; reprocessing is idempotent.
        assert await manager_b._apply_outcome(job_id, task_id, _outcome()) is True
        async with session_factory() as session:
            job = await session.get(CrawlJob, job_id)
            assert job is not None
            assert job.status == "completed"
            assert job.pages_fetched == 1
            assert job.worker_id is None and job.lease_until is None
            task = await session.get(CrawlTask, task_id)
            assert task is not None and task.status == TaskStatus.FETCHED.value
            assert await session.scalar(select(func.count()).select_from(PageSnapshot)) == 1
        assert await recover_expired_jobs(session_factory) == []
    finally:
        for manager in managers:
            await manager.shutdown()
        await engine.dispose()


async def test_two_managers_compete_for_one_job_with_single_fetch(tmp_path: Path) -> None:
    settings, engine, session_factory = await _setup_db(tmp_path, "compete.db")
    managers: list[CrawlManager] = []
    try:
        ws_id = await _make_workspace(session_factory)
        job_id, _task_id = await _make_job(session_factory, ws_id)
        calls: list[str] = []
        started = asyncio.Event()

        async def on_fetch(url: str, _fetcher: Any) -> None:
            calls.append(url)
            started.set()
            await asyncio.sleep(0.15)

        pages = {URL: {"html": page_html("Compete", "Compete desc", "Compete content " * 20)}}
        fetcher_a = FakeCrawlerFetcher(pages=pages, on_fetch=on_fetch)
        fetcher_b = FakeCrawlerFetcher(pages=pages, on_fetch=on_fetch)
        manager_a = CrawlManager(settings, session_factory, fetcher=fetcher_a, worker_id="worker-a")
        manager_b = CrawlManager(settings, session_factory, fetcher=fetcher_b, worker_id="worker-b")
        managers.extend([manager_a, manager_b])
        manager_a.start(job_id)
        manager_b.start(job_id)
        tasks = [
            control.task
            for manager in managers
            for control in manager._controls.values()
            if control.task is not None
        ]
        assert len(tasks) == 2
        await asyncio.wait_for(asyncio.gather(*tasks), timeout=5)
        assert calls == [URL]
        async with session_factory() as session:
            job = await session.get(CrawlJob, job_id)
            assert job is not None
            assert job.status == "completed"
            assert job.pages_fetched == 1
            assert job.worker_id is None and job.lease_until is None
            assert await session.scalar(select(func.count()).select_from(PageSnapshot)) == 1
            started_events = await session.scalar(
                select(func.count())
                .select_from(CrawlEvent)
                .where(CrawlEvent.job_id == job_id, CrawlEvent.event_type == "job_started")
            )
            assert started_events == 1
    finally:
        for manager in managers:
            await manager.shutdown()
        await engine.dispose()


async def test_lease_renewal_heartbeat_extends_lease_and_release_requeues(tmp_path: Path) -> None:
    settings, engine, session_factory = await _setup_db(tmp_path, "renew.db")
    settings = settings.model_copy(
        update={
            "worker_lease_ttl_s": 0.5,
            "worker_heartbeat_interval_s": 0.1,
        }
    )
    manager: CrawlManager | None = None
    try:
        ws_id = await _make_workspace(session_factory)
        job_id, task_id = await _make_job(session_factory, ws_id)
        started = asyncio.Event()
        gate = asyncio.Event()

        async def on_fetch(url: str, _fetcher: Any) -> None:
            started.set()
            await asyncio.wait_for(gate.wait(), timeout=5)

        fetcher = FakeCrawlerFetcher(
            pages={URL: {"html": page_html("Renew", "Renew desc", "Renew content " * 20)}},
            on_fetch=on_fetch,
        )
        manager = CrawlManager(settings, session_factory, fetcher=fetcher, worker_id="worker-renew")
        manager.start(job_id)
        await asyncio.wait_for(started.wait(), timeout=5)
        async with session_factory() as session:
            job = await session.get(CrawlJob, job_id)
            assert job is not None
            assert job.status == "running" and job.worker_id == "worker-renew"
            first_lease = job.lease_until
            assert first_lease is not None
        # Renewal runs in the background while the fetch is blocked (TTL=0.5s).
        extended = None
        for _ in range(40):
            async with session_factory() as session:
                job = await session.get(CrawlJob, job_id)
                assert job is not None
                assert job.status == "running"
                assert job.worker_id == "worker-renew"
                assert job.lease_until is not None
                if job.lease_until > first_lease:
                    extended = job.lease_until
                    break
            await asyncio.sleep(0.05)
        assert extended is not None and extended > first_lease
        renewed, lost = await renew_worker_leases(
            session_factory, "worker-renew", ttl_s=10, active_job_ids={job_id}
        )
        assert renewed == [job_id] and lost == []
        gate.set()
        for _ in range(100):
            async with session_factory() as session:
                job = await session.get(CrawlJob, job_id)
                assert job is not None
                if job.status == "completed":
                    break
            await asyncio.sleep(0.05)
        async with session_factory() as session:
            job = await session.get(CrawlJob, job_id)
            assert job is not None and job.status == "completed"
            assert job.worker_id is None and job.lease_until is None
        await manager.shutdown()
        manager = None

        # Graceful release returns owned running jobs and tasks to queued.
        owner = "worker-release"
        async with session_factory() as session:
            job = await session.get(CrawlJob, job_id)
            assert job is not None
            task = await session.get(CrawlTask, task_id)
            assert task is not None
            job.status = "running"
            job.worker_id = owner
            job.lease_until = utcnow() + timedelta(seconds=30)
            job.pages_fetched = 0
            job.finished_at = None
            task.status = "running"
            await session.commit()
        released = await release_owned_jobs(session_factory, owner)
        assert released == [job_id]
        async with session_factory() as session:
            job = await session.get(CrawlJob, job_id)
            assert job is not None
            assert job.status == "queued"
            assert job.worker_id is None and job.lease_until is None
            task = await session.get(CrawlTask, task_id)
            assert task is not None and task.status == "queued"
            # Another worker can immediately claim the released job.
            claimed = await claim_job_lease(session, job_id, "worker-next", ttl_s=30)
            assert claimed is not None and claimed.worker_id == "worker-next"
            await session.commit()
    finally:
        if manager is not None:
            await manager.shutdown()
        await engine.dispose()


async def test_paused_owned_lease_is_renewed_and_recovery_skips_paused(tmp_path: Path) -> None:
    settings, engine, session_factory = await _setup_db(tmp_path, "paused-lease.db")
    try:
        ws_id = await _make_workspace(session_factory)
        now = utcnow().replace(microsecond=0)
        paused_id, _ = await _make_job(
            session_factory,
            ws_id,
            status="paused",
            task_status="queued",
            worker_id="worker-paused",
            lease_until=now - timedelta(seconds=5),
        )
        # Expired running-only recovery must not touch a paused job.
        assert await recover_expired_jobs(session_factory, now=now) == []
        async with session_factory() as session:
            job = await session.get(CrawlJob, paused_id)
            assert job is not None
            assert job.status == "paused" and job.worker_id == "worker-paused"
            assert job.lease_until == now - timedelta(seconds=5)

        renewed, lost = await renew_worker_leases(
            session_factory,
            "worker-paused",
            ttl_s=30,
            active_job_ids={paused_id},
            now=now,
        )
        assert renewed == [paused_id] and lost == []
        async with session_factory() as session:
            job = await session.get(CrawlJob, paused_id)
            assert job is not None
            assert job.status == "paused"
            assert job.worker_id == "worker-paused"
            assert job.lease_until == now + timedelta(seconds=30)

        # A paused job owned by another worker is reported as lost for this
        # worker's active control; paused rows of this worker are never lost.
        other_id, _ = await _make_job(
            session_factory,
            ws_id,
            status="paused",
            task_status="queued",
            worker_id="worker-other",
            lease_until=now + timedelta(seconds=30),
        )
        renewed2, lost2 = await renew_worker_leases(
            session_factory,
            "worker-paused",
            ttl_s=30,
            active_job_ids={paused_id, other_id, "missing-job"},
            now=now,
        )
        assert renewed2 == [paused_id]
        assert set(lost2) == {other_id, "missing-job"}
    finally:
        await engine.dispose()


async def test_resume_while_fetch_inflight_retries_and_completes(tmp_path: Path) -> None:
    directory = tmp_path / "resume-inflight"
    directory.mkdir()
    started = asyncio.Event()
    release = asyncio.Event()

    async def on_fetch(url: str, _fetcher: Any) -> None:
        if url == URL:
            started.set()
            await asyncio.wait_for(release.wait(), timeout=5)

    fetcher = FakeCrawlerFetcher(
        pages={URL: {"html": page_html("Resume inflight", "desc", "Resume content " * 20)}},
        on_fetch=on_fetch,
    )
    settings = make_settings(
        directory,
        scheduler_enabled=False,
        queue_reconcile_interval_s=0,
    )
    async with running_client(settings, fetcher=fetcher) as (client, app):
        ws = await create_workspace(client, "Resume inflight")
        started_resp = await client.post(
            f"/api/workspaces/{ws['id']}/crawl",
            json={
                "url": URL,
                "max_depth": 0,
                "max_pages": 1,
                "max_pages_per_domain": 1,
                "follow_external": False,
                "request_delay_ms": 250,
            },
        )
        assert started_resp.status_code == 201, started_resp.text
        job_id = started_resp.json()["id"]
        await asyncio.wait_for(started.wait(), timeout=5)

        paused = await client.post(f"/api/crawl/jobs/{job_id}/pause")
        assert paused.status_code == 200 and paused.json()["status"] == "paused"
        resumed = await client.post(f"/api/crawl/jobs/{job_id}/resume")
        assert resumed.status_code == 200 and resumed.json()["status"] == "running"
        # The in-flight fetch finishes after resume cleared ownership: its stale
        # outcome must be dropped and the task retried, never left RUNNING.
        release.set()
        completed = await wait_for_job(client, job_id, lambda item: item["status"] == "completed")
        assert completed["pages_fetched"] == 1
        assert completed["stats"]["running"] == 0
        assert completed["stats"]["queued"] == 0
        async with app.state.session_factory() as session:
            job = await session.get(CrawlJob, job_id)
            assert job is not None
            assert job.status == "completed"
            assert job.worker_id is None and job.lease_until is None
            assert (
                await session.scalar(
                    select(func.count()).select_from(PageSnapshot).where(PageSnapshot.crawl_job_id == job_id)
                )
                == 1
            )
            assert (
                await session.scalar(
                    select(func.count()).select_from(Page).where(Page.workspace_id == ws["id"])
                )
                == 1
            )
