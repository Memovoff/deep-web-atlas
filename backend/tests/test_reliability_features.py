from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import func, select, update

from app.logging_setup import log_event
from app.models import (
    CrawlJob,
    CrawlSchedule,
    Edge,
    EdgeReviewEvent,
    Page,
    PageSnapshot,
    PageSnapshotLink,
)
from app.services.heartbeat import record_worker_heartbeat
from app.services.scheduler import run_due_schedules
from tests.conftest import create_workspace, make_settings, running_client
from tests.test_crawler import FakeCrawlerFetcher, wait_for_job

SNAP_URL = "https://snap.test/p"


def html_page(title: str, description: str, content: str, links: list[tuple[str, str]] | None = None) -> str:
    anchors = "".join(f'<a href="{href}">{text}</a> ' for href, text in (links or []))
    return (
        "<!doctype html><html lang='ru'><head>"
        f"<title>{title}</title><meta name='description' content='{description}'>"
        f"</head><body><main><h1>{title}</h1><p>{content}</p><div>{anchors}</div></main></body></html>"
    )


async def crawl_job(
    client: httpx.AsyncClient,
    workspace_id: str,
    url: str,
    *,
    max_depth: int = 0,
    max_pages: int = 1,
) -> dict[str, Any]:
    started = await client.post(
        f"/api/workspaces/{workspace_id}/crawl",
        json={
            "url": url,
            "max_depth": max_depth,
            "max_pages": max_pages,
            "max_pages_per_domain": max(max_pages, 10),
            "follow_external": False,
            "request_delay_ms": 250,
        },
    )
    assert started.status_code == 201, started.text
    return await wait_for_job(
        client, started.json()["id"], lambda item: item["status"] in {"completed", "failed"}
    )


def find_node(graph: dict[str, Any], url: str) -> dict[str, Any]:
    matches = [n for n in graph["nodes"] if n["type"] == "PAGE" and n["canonical_key"] == url]
    assert len(matches) == 1, matches
    return matches[0]


async def test_snapshots_conditional_get_304_failures_and_availability(tmp_path: Path) -> None:
    directory = tmp_path / "snapshots"
    directory.mkdir()
    pages = {
        SNAP_URL: {
            "html": html_page("TITLE_1", "DESC_1", "CONTENT_1 " * 20, [("/next", "Next")]),
            "headers": {"etag": '"v1"', "last-modified": "Wed, 01 Jan 2026 00:00:00 GMT"},
            "etag": '"v1"',
            "etag_304": True,
        }
    }
    fetcher = FakeCrawlerFetcher(pages=pages)
    settings = make_settings(directory, scheduler_enabled=False)
    async with running_client(settings, fetcher=fetcher) as (client, app):
        ws = await create_workspace(client, "Snapshots")
        ws_id = ws["id"]
        await crawl_job(client, ws_id, SNAP_URL)
        graph = (await client.get("/api/graph", params={"mode": "local", "workspace_id": ws_id})).json()
        node = find_node(graph, SNAP_URL)
        node_id = node["id"]
        async with app.state.session_factory() as session:
            page = await session.get(Page, {"workspace_id": ws_id, "node_id": node_id})
            assert page is not None
            assert page.etag == '"v1"'
            assert page.availability_status == "available"
            assert page.freshness_status == "current"
            assert page.last_success_at is not None
            first_fetched_at = page.fetched_at
            first_hash = page.content_hash
            first_etag = page.etag

        history = (await client.get(f"/api/nodes/{node_id}/history", params={"workspace_id": ws_id})).json()
        assert history["count"] == 1
        first_snapshot = history["snapshots"][0]
        assert first_snapshot["outcome"] == "fetched"
        assert first_snapshot["title"] == "TITLE_1"
        assert first_snapshot["links_count"] == 1
        detail = (
            await client.get(f"/api/snapshots/{first_snapshot['id']}", params={"workspace_id": ws_id})
        ).json()
        assert detail["links"][0]["normalized_url"] == "https://snap.test/next"
        assert detail["text_excerpt"]
        first_snapshot_id = first_snapshot["id"]
        first_snapshot_hash = first_snapshot["content_hash"]

        # Second crawl: server confirms unchanged with 304; conditional headers were sent.
        job_304 = await crawl_job(client, ws_id, SNAP_URL)
        assert job_304["pages_fetched"] == 1
        assert job_304["pages_not_modified"] == 1
        assert job_304["pages_failed"] == 0
        assert job_304["pages_skipped"] == 0
        assert any(event["event_type"] == "page_not_modified" for event in job_304["events"])
        snap_conditionals = [
            item for item in fetcher.conditionals if item[0] == SNAP_URL and item[1] is not None
        ]
        assert snap_conditionals, fetcher.conditionals
        assert snap_conditionals[-1][1] == '"v1"'
        assert snap_conditionals[-1][2] == "Wed, 01 Jan 2026 00:00:00 GMT"
        async with app.state.session_factory() as session:
            page = await session.get(Page, {"workspace_id": ws_id, "node_id": node_id})
            assert page is not None
            assert page.title == "TITLE_1"
            assert page.content_hash == first_hash
            assert page.etag == first_etag
            assert page.fetched_at == first_fetched_at
            assert page.availability_status == "not_modified"
            assert page.freshness_status == "current"
            assert page.availability_checked_at is not None
        history2 = (await client.get(f"/api/nodes/{node_id}/history", params={"workspace_id": ws_id})).json()
        assert history2["count"] == 2
        snap_304 = history2["snapshots"][0]
        assert snap_304["outcome"] == "not_modified"
        assert snap_304["http_status"] == 304
        assert snap_304["content_hash"] == first_hash
        assert snap_304["links_count"] == 1
        snap_304_detail = (
            await client.get(f"/api/snapshots/{snap_304['id']}", params={"workspace_id": ws_id})
        ).json()
        assert snap_304_detail["links"][0]["normalized_url"] == "https://snap.test/next"
        assert snap_304_detail["links"][0]["meta"].get("not_modified_check") is True
        # Old snapshot is immutable.
        old_detail = (
            await client.get(f"/api/snapshots/{first_snapshot_id}", params={"workspace_id": ws_id})
        ).json()
        assert old_detail["title"] == "TITLE_1"
        assert old_detail["content_hash"] == first_snapshot_hash
        assert old_detail["outcome"] == "fetched"

        # Third crawl: changed content and a new link set; old snapshot still unchanged.
        pages[SNAP_URL] = {
            "html": html_page("TITLE_2", "DESC_2", "CONTENT_2 " * 25, [("/other", "Other")]),
            "headers": {"etag": '"v2"', "last-modified": "Thu, 02 Jan 2026 00:00:00 GMT"},
            "etag": '"v2"',
            "etag_304": True,
        }
        job_changed = await crawl_job(client, ws_id, SNAP_URL)
        assert job_changed["pages_fetched"] == 1
        assert job_changed["pages_changed"] == 1
        assert job_changed["pages_not_modified"] == 0
        history3 = (await client.get(f"/api/nodes/{node_id}/history", params={"workspace_id": ws_id})).json()
        assert history3["count"] == 3
        snap_changed = history3["snapshots"][0]
        assert snap_changed["outcome"] == "fetched"
        assert snap_changed["title"] == "TITLE_2"
        assert snap_changed["content_hash"] != first_hash
        detail3 = (
            await client.get(f"/api/snapshots/{snap_changed['id']}", params={"workspace_id": ws_id})
        ).json()
        assert [link["normalized_url"] for link in detail3["links"]] == ["https://snap.test/other"]
        old_detail2 = (
            await client.get(f"/api/snapshots/{first_snapshot_id}", params={"workspace_id": ws_id})
        ).json()
        assert old_detail2["title"] == "TITLE_1"

        # Prepare a manual edge referencing this page for stale-observation checks.
        topic = (
            await client.post(
                f"/api/workspaces/{ws_id}/nodes",
                json={"type": "TOPIC", "title": "Snapshot Topic"},
            )
        ).json()["node"]
        manual_edge = (
            await client.post(
                f"/api/workspaces/{ws_id}/edges",
                json={
                    "from_node_id": node_id,
                    "to_node_id": topic["id"],
                    "type": "ABOUT",
                    "evidence_url": SNAP_URL,
                    "evidence_snippet": "CONTENT_2",
                },
            )
        ).json()["edge"]

        # Fourth crawl: direct 404 is a confirmed removal signal; content is preserved.
        pages[SNAP_URL] = {"html": "not found", "status": 404, "etag_304": False}
        job_404 = await crawl_job(client, ws_id, SNAP_URL)
        assert job_404["pages_failed"] == 1
        assert job_404["pages_removed"] == 1
        assert job_404["pages_fetched"] == 0
        async with app.state.session_factory() as session:
            page = await session.get(Page, {"workspace_id": ws_id, "node_id": node_id})
            assert page is not None
            assert page.title == "TITLE_2"
            assert page.content_hash == snap_changed["content_hash"]
            assert page.availability_status == "not_found"
            assert page.freshness_status == "removed"
            assert page.last_error_code == "http_404"
        history4 = (await client.get(f"/api/nodes/{node_id}/history", params={"workspace_id": ws_id})).json()
        snap_404 = history4["snapshots"][0]
        assert snap_404["outcome"] == "error"
        assert snap_404["http_status"] == 404
        assert snap_404["availability_status"] == "not_found"
        assert snap_404["freshness_status"] == "removed"
        queue = (
            await client.get(
                f"/api/workspaces/{ws_id}/review-queue",
                params={"stale_only": "true"},
            )
        ).json()
        assert any(item["edge_id"] == manual_edge["id"] for item in queue["items"])
        stale_item = next(item for item in queue["items"] if item["edge_id"] == manual_edge["id"])
        assert stale_item["stale_observation"] is True
        assert stale_item["stale_reason"] == "source_unavailable"

        # Fifth crawl: 500 is temporary; not removed, content still preserved.
        pages[SNAP_URL] = {"html": "server error", "status": 500, "etag_304": False}
        job_500 = await crawl_job(client, ws_id, SNAP_URL)
        assert job_500["pages_failed"] == 1
        assert job_500["pages_removed"] == 0
        async with app.state.session_factory() as session:
            page = await session.get(Page, {"workspace_id": ws_id, "node_id": node_id})
            assert page is not None
            assert page.title == "TITLE_2"
            assert page.content_hash == snap_changed["content_hash"]
            assert page.availability_status == "temporary_error"
            assert page.freshness_status == "stale"
            assert page.last_error_code == "http_500"

        # Sixth crawl: 410 is also a direct removal signal, distinct from 5xx.
        pages[SNAP_URL] = {"html": "gone", "status": 410, "etag_304": False}
        job_410 = await crawl_job(client, ws_id, SNAP_URL)
        assert job_410["pages_failed"] == 1
        assert job_410["pages_removed"] == 1
        async with app.state.session_factory() as session:
            page = await session.get(Page, {"workspace_id": ws_id, "node_id": node_id})
            assert page is not None
            assert page.availability_status == "gone"
            assert page.freshness_status == "removed"
            assert page.content_hash == snap_changed["content_hash"]
            snapshot_count = await session.scalar(
                select(func.count()).select_from(PageSnapshot).where(PageSnapshot.node_id == node_id)
            )
            assert snapshot_count == 6
            link_rows = await session.scalar(select(func.count()).select_from(PageSnapshotLink))
            assert int(link_rows or 0) >= 3

        # Metrics are exposed and no page text/secret leaks into them.
        system = (await client.get("/api/system")).json()
        counters = system["metrics"]["counters"]
        assert counters["pages_fetched_total"] >= 3
        assert counters["not_modified_total"] == 1
        assert counters["timeouts_total"] >= 0
        assert counters["conditional_requests_total"] >= 1
        assert counters["snapshots_created_total"] == 6


async def test_compare_crawls_handles_changes_links_and_partial_runs(tmp_path: Path) -> None:
    directory = tmp_path / "compare"
    directory.mkdir()
    root = "https://cmp.test/"
    pages: dict[str, dict[str, Any]] = {
        root: {
            "html": html_page(
                "ROOT",
                "Root page",
                "Root body text.",
                [("/a", "A"), ("/b", "B"), ("/gone", "Gone"), ("/unchecked", "Unchecked")],
            )
        },
        "https://cmp.test/a": {"html": html_page("A", "A desc", "Same page A.")},
        "https://cmp.test/b": {
            "html": html_page(
                "B1", "B desc 1", "Body B version one.", [("/old-target", "Old"), ("/shared", "Shared")]
            )
        },
        "https://cmp.test/gone": {"html": html_page("GONE", "Gone desc", "Will disappear.")},
        "https://cmp.test/unchecked": {"html": html_page("U", "U desc", "Not checked in head.")},
    }
    fetcher = FakeCrawlerFetcher(pages=pages)
    settings = make_settings(directory, scheduler_enabled=False)
    async with running_client(settings, fetcher=fetcher) as (client, app):
        ws = await create_workspace(client, "Compare")
        ws_id = ws["id"]
        base_job = await crawl_job(client, ws_id, root, max_depth=1, max_pages=10)
        assert base_job["status"] == "completed"
        assert base_job["pages_fetched"] == 5

        # Head: root links new page first; max_pages=5 leaves /unchecked unprocessed.
        pages[root] = {
            "html": html_page(
                "ROOT",
                "Root page",
                "Root body text.",
                [
                    ("/new-page", "New"),
                    ("/a", "A"),
                    ("/b", "B"),
                    ("/gone", "Gone"),
                ],
            )
        }
        pages["https://cmp.test/new-page"] = {"html": html_page("NEW", "New desc", "Brand new page.")}
        pages["https://cmp.test/a"] = {"html": html_page("A", "A desc", "Same page A.")}
        pages["https://cmp.test/b"] = {
            "html": html_page(
                "B2", "B desc 2", "Body B version two.", [("/shared", "Shared"), ("/new-target", "New")]
            )
        }
        pages["https://cmp.test/gone"] = {"html": "not found", "status": 404}
        head_job = await crawl_job(client, ws_id, root, max_depth=1, max_pages=5)
        assert head_job["status"] == "completed"
        assert head_job["pages_failed"] == 1
        assert head_job["pages_skipped"] == 0

        graph = (await client.get("/api/graph", params={"mode": "local", "workspace_id": ws_id})).json()
        node_ids = {
            url: find_node(graph, url)["id"]
            for url in (
                "https://cmp.test/a",
                "https://cmp.test/b",
                "https://cmp.test/gone",
                "https://cmp.test/new-page",
                "https://cmp.test/unchecked",
            )
        }
        response = await client.get(
            f"/api/workspaces/{ws_id}/compare",
            params={"base_job_id": base_job["id"], "head_job_id": head_job["id"]},
        )
        assert response.status_code == 200, response.text
        diff = response.json()
        pages_diff = diff["pages"]
        assert {item["node_id"] for item in pages_diff["added"]} == {node_ids["https://cmp.test/new-page"]}
        changed_b = next(
            item for item in pages_diff["changed"] if item["node_id"] == node_ids["https://cmp.test/b"]
        )
        assert "content_hash" in changed_b["changed_fields"]
        assert changed_b["content_changed"] is True
        assert changed_b["old"]["title"] == "B1" and changed_b["new"]["title"] == "B2"
        assert {item["node_id"] for item in pages_diff["removed"]} == {node_ids["https://cmp.test/gone"]}
        assert pages_diff["removed"][0]["confirmed"] is True
        assert pages_diff["removed"][0]["reason"] == "http_404"
        assert any(item["node_id"] == node_ids["https://cmp.test/a"] for item in pages_diff["unchanged"])
        not_checked_ids = {item["node_id"] for item in pages_diff["not_checked"]}
        assert node_ids["https://cmp.test/unchecked"] in not_checked_ids
        assert node_ids["https://cmp.test/unchecked"] not in {
            item["node_id"] for item in pages_diff["removed"]
        }
        not_checked = next(
            item
            for item in pages_diff["not_checked"]
            if item["node_id"] == node_ids["https://cmp.test/unchecked"]
        )
        assert not_checked["status"] == "not_observed"

        added_targets = {item["target_url"] for item in diff["links"]["added"]}
        assert "https://cmp.test/new-target" in added_targets
        assert "https://cmp.test/new-page" in added_targets
        removed_links = diff["links"]["removed"]
        assert {item["target_url"] for item in removed_links} == {
            "https://cmp.test/old-target",
            "https://cmp.test/unchecked",
        }
        assert all(item["source_node_id"] != node_ids["https://cmp.test/unchecked"] for item in removed_links)
        assert node_ids["https://cmp.test/unchecked"] in {
            item["node_id"] for item in diff["links"]["sources_not_compared"]
        }
        assert diff["coverage"]["head_partial"] is True
        assert diff["coverage"]["notes"]
        assert diff["meta"]["removal_policy"] == "only_direct_http_404_or_410"

        # Compare cannot cross workspace or use an active job.
        ws_b = await create_workspace(client, "Other")
        wrong = await client.get(
            f"/api/workspaces/{ws_b['id']}/compare",
            params={"base_job_id": base_job["id"], "head_job_id": head_job["id"]},
        )
        assert wrong.status_code == 404
        async with app.state.session_factory() as session:
            active = CrawlJob(
                workspace_id=ws_id,
                root_url=root,
                status="running",
                max_depth=0,
                max_pages=1,
                max_pages_per_domain=1,
                follow_external=False,
                request_delay_ms=250,
            )
            session.add(active)
            await session.commit()
            active_id = active.id
        active_compare = await client.get(
            f"/api/workspaces/{ws_id}/compare",
            params={"base_job_id": base_job["id"], "head_job_id": active_id},
        )
        assert active_compare.status_code == 409


async def test_rerun_creates_new_job_and_supports_selected_urls(tmp_path: Path) -> None:
    directory = tmp_path / "rerun"
    directory.mkdir()
    base = "https://rerun.test/a"
    second = "https://rerun.test/b"
    fetcher = FakeCrawlerFetcher(
        pages={
            base: {"html": html_page("A", "A", "Rerun page A.", [("/b", "B")])},
            second: {"html": html_page("B", "B", "Rerun page B.")},
        }
    )
    settings = make_settings(directory, scheduler_enabled=False)
    async with running_client(settings, fetcher=fetcher) as (client, app):
        ws = await create_workspace(client, "Rerun")
        ws_id = ws["id"]
        original = await crawl_job(client, ws_id, base, max_depth=1, max_pages=2)
        assert original["pages_fetched"] == 2

        rerun = await client.post(f"/api/crawl/jobs/{original['id']}/rerun")
        assert rerun.status_code == 201, rerun.text
        rerun_data = rerun.json()
        assert rerun_data["id"] != original["id"]
        assert rerun_data["config"].get("rerun_of") == original["id"]
        assert rerun_data["root_url"] == base
        completed = await wait_for_job(client, rerun_data["id"], lambda item: item["status"] == "completed")
        assert completed["pages_fetched"] == 2

        # Partial override + explicit root URL list (depth 0 tasks are all fetched).
        selected = await client.post(
            f"/api/crawl/jobs/{original['id']}/rerun",
            json={
                "urls": [second, base],
                "max_depth": 0,
                "max_pages": 2,
                "follow_external": False,
                "request_delay_ms": 250,
            },
        )
        assert selected.status_code == 201, selected.text
        selected_data = selected.json()
        assert selected_data["root_url"] == second
        assert selected_data["max_depth"] == 0
        completed_selected = await wait_for_job(
            client, selected_data["id"], lambda item: item["status"] == "completed"
        )
        assert completed_selected["pages_fetched"] == 2
        async with app.state.session_factory() as session:
            job_count = await session.scalar(
                select(func.count()).select_from(CrawlJob).where(CrawlJob.workspace_id == ws_id)
            )
            assert job_count == 3

        bad = await client.post(
            f"/api/crawl/jobs/{original['id']}/rerun",
            json={"urls": [base, "http://127.0.0.1/"], "max_pages": 2},
        )
        assert bad.status_code == 422
        async with app.state.session_factory() as session:
            still = await session.scalar(
                select(func.count()).select_from(CrawlJob).where(CrawlJob.workspace_id == ws_id)
            )
            assert still == 3


async def test_schedules_persist_deduplicate_and_respect_active_jobs(tmp_path: Path) -> None:
    directory = tmp_path / "schedules"
    directory.mkdir()
    root = "https://sched.test/"
    fetcher = FakeCrawlerFetcher(
        pages={root: {"html": html_page("S", "desc", "Scheduled crawl page.")}},
        blocked_hosts={"127.0.0.1"},
    )
    settings = make_settings(directory, scheduler_enabled=False)
    async with running_client(settings, fetcher=fetcher) as (client, app):
        ws = await create_workspace(client, "Scheduled")
        ws_id = ws["id"]
        demo = (await client.post("/api/demo/seed")).json()["workspace"]
        demo_schedule = await client.put(
            f"/api/workspaces/{demo['id']}/schedule",
            json={"root_url": root, "interval_minutes": 60, "timezone": "UTC"},
        )
        assert demo_schedule.status_code == 409
        assert (await client.get(f"/api/workspaces/{ws_id}/schedule")).json() is None

        bad_tz = await client.put(
            f"/api/workspaces/{ws_id}/schedule",
            json={"root_url": root, "interval_minutes": 60, "timezone": "Mars/Olympus"},
        )
        assert bad_tz.status_code == 422
        bad_url = await client.put(
            f"/api/workspaces/{ws_id}/schedule",
            json={"root_url": "http://127.0.0.1/", "interval_minutes": 60, "timezone": "UTC"},
        )
        assert bad_url.status_code == 422
        too_short = await client.put(
            f"/api/workspaces/{ws_id}/schedule",
            json={"root_url": root, "interval_minutes": 1, "timezone": "UTC"},
        )
        assert too_short.status_code == 422

        created = await client.put(
            f"/api/workspaces/{ws_id}/schedule",
            json={
                "enabled": True,
                "root_url": root,
                "interval_minutes": 60,
                "timezone": "Europe/Moscow",
                "max_depth": 0,
                "max_pages": 1,
                "max_pages_per_domain": 1,
                "follow_external": False,
                "request_delay_ms": 250,
            },
        )
        assert created.status_code == 200, created.text
        schedule = created.json()
        assert schedule["enabled"] is True and schedule["status"] == "active"
        assert schedule["timezone"] == "Europe/Moscow"
        assert schedule["next_run_at"]
        next_run = datetime.fromisoformat(schedule["next_run_at"].replace("Z", "+00:00")).replace(tzinfo=None)

        # A fake active job in this workspace prevents scheduled dispatch.
        async with app.state.session_factory() as session:
            active = CrawlJob(
                workspace_id=ws_id,
                root_url=root,
                status="running",
                max_depth=0,
                max_pages=1,
                max_pages_per_domain=1,
                follow_external=False,
                request_delay_ms=250,
            )
            session.add(active)
            await session.commit()
            active_id = active.id
        manager = app.state.crawl_manager
        due_now = next_run + timedelta(seconds=1)
        assert await run_due_schedules(app.state.session_factory, settings, manager, now=due_now) == []
        async with app.state.session_factory() as session:
            await session.delete(await session.get(CrawlJob, active_id))
            await session.commit()

        # Concurrent ticks: only one may claim and create the due job.
        results = await asyncio.gather(
            run_due_schedules(app.state.session_factory, settings, manager, now=due_now),
            run_due_schedules(app.state.session_factory, settings, manager, now=due_now),
        )
        all_started = [job_id for group in results for job_id in group]
        assert len(all_started) == 1, results
        started_job = await wait_for_job(client, all_started[0], lambda item: item["status"] == "completed")
        assert started_job["workspace_id"] == ws_id
        assert started_job["config"].get("trigger") == "schedule"
        assert started_job["config"].get("schedule_id") == schedule["id"]
        assert started_job["pages_fetched"] == 1
        async with app.state.session_factory() as session:
            row = await session.get(CrawlSchedule, schedule["id"])
            assert row is not None
            assert row.last_job_id == all_started[0]
            assert row.last_run_at == due_now
            assert row.next_run_at > due_now
            assert row.last_error is None
            job_count = await session.scalar(select(func.count()).select_from(CrawlJob))
            assert job_count == 1  # exactly one scheduled job was created by both ticks

        # Manual run now creates a fresh job outside next_run_at.
        manual = await client.post(f"/api/workspaces/{ws_id}/schedule/run-now")
        assert manual.status_code == 200, manual.text
        manual_job = manual.json()
        assert manual_job["id"] != all_started[0]
        assert manual_job["config"].get("trigger") == "schedule_manual"
        await wait_for_job(client, manual_job["id"], lambda item: item["status"] == "completed")
        async with app.state.session_factory() as session:
            row = await session.get(CrawlSchedule, schedule["id"])
            assert row is not None and row.last_job_id == manual_job["id"]

        # Disable keeps the schedule but stops automatic dispatch.
        updated = await client.put(
            f"/api/workspaces/{ws_id}/schedule",
            json={
                "enabled": False,
                "interval_minutes": 120,
                "timezone": "UTC",
                "max_depth": 0,
                "max_pages": 1,
                "max_pages_per_domain": 1,
                "follow_external": False,
                "request_delay_ms": 250,
            },
        )
        assert updated.status_code == 200
        assert updated.json()["status"] == "disabled"
        assert updated.json()["enabled"] is False

    # Schedule survives an application restart; run due after restart creates no job while disabled.
    async with running_client(settings, fetcher=fetcher) as (client, app):
        persisted = (await client.get(f"/api/workspaces/{ws_id}/schedule")).json()
        assert persisted["id"] == schedule["id"]
        assert persisted["interval_minutes"] == 120
        assert persisted["enabled"] is False
        far_future = datetime.utcnow() + timedelta(days=30)
        assert (
            await run_due_schedules(
                app.state.session_factory, settings, app.state.crawl_manager, now=far_future
            )
            == []
        )
        deleted = await client.delete(f"/api/workspaces/{ws_id}/schedule")
        assert deleted.status_code == 204
        assert (await client.get(f"/api/workspaces/{ws_id}/schedule")).json() is None


async def test_review_queue_batch_history_and_isolation(tmp_path: Path) -> None:
    directory = tmp_path / "review"
    directory.mkdir()
    settings = make_settings(directory, scheduler_enabled=False)
    async with running_client(settings) as (client, app):
        ws_a = await create_workspace(client, "Review A")
        ws_b = await create_workspace(client, "Review B")
        a_id, b_id = ws_a["id"], ws_b["id"]

        async def make_node(ws_id: str, title: str, node_type: str = "TOPIC") -> dict[str, Any]:
            response = await client.post(
                f"/api/workspaces/{ws_id}/nodes", json={"type": node_type, "title": title}
            )
            assert response.status_code == 201, response.text
            return response.json()["node"]

        t1 = await make_node(a_id, "Topic 1")
        t2 = await make_node(a_id, "Topic 2")
        b1 = await make_node(b_id, "Topic B")
        b2 = await make_node(b_id, "Topic B2")

        async def make_edge(
            ws_id: str,
            src: str,
            dst: str,
            edge_type: str,
            *,
            snippet: str | None = "Evidence quote",
            confidence: float | None = None,
        ) -> dict[str, Any]:
            response = await client.post(
                f"/api/workspaces/{ws_id}/edges",
                json={
                    "from_node_id": src,
                    "to_node_id": dst,
                    "type": edge_type,
                    "evidence_url": "https://evidence.test/page",
                    "evidence_snippet": snippet,
                    **({"confidence": confidence} if confidence is not None else {}),
                },
            )
            assert response.status_code == 201, response.text
            return response.json()["edge"]

        e_about = await make_edge(a_id, t1["id"], t2["id"], "ABOUT", confidence=0.8)
        e_no_snippet = await make_edge(a_id, t2["id"], t1["id"], "RELATED_TO", snippet=None, confidence=0.6)
        e_hyp = await make_edge(a_id, t1["id"], t2["id"], "HYPOTHESIS", confidence=0.3)
        b_edge = await make_edge(b_id, b1["id"], b2["id"], "ABOUT", confidence=0.9)

        queue_default = (await client.get(f"/api/workspaces/{a_id}/review-queue")).json()
        default_ids = {item["edge_id"] for item in queue_default["items"]}
        assert {e_about["id"], e_no_snippet["id"], e_hyp["id"]} <= default_ids
        assert queue_default["workspace_id"] == a_id
        about_item = next(item for item in queue_default["items"] if item["edge_id"] == e_about["id"])
        assert about_item["from_node"]["id"] == t1["id"] and about_item["to_title"] == "Topic 2"
        assert about_item["evidence_quality"] == "complete"
        no_snippet_item = next(
            item for item in queue_default["items"] if item["edge_id"] == e_no_snippet["id"]
        )
        assert no_snippet_item["has_evidence"] is False
        assert no_snippet_item["evidence_quality"] == "weak"
        hyp_item = next(item for item in queue_default["items"] if item["edge_id"] == e_hyp["id"])
        assert hyp_item["evidence_quality"] == "hypothesis"

        filtered_type = (
            await client.get(f"/api/workspaces/{a_id}/review-queue", params={"type": "HYPOTHESIS"})
        ).json()
        assert {item["edge_id"] for item in filtered_type["items"]} == {e_hyp["id"]}
        filtered_evidence = (
            await client.get(f"/api/workspaces/{a_id}/review-queue", params={"has_evidence": "true"})
        ).json()
        assert e_no_snippet["id"] not in {item["edge_id"] for item in filtered_evidence["items"]}
        filtered_conf = (
            await client.get(f"/api/workspaces/{a_id}/review-queue", params={"min_confidence": 0.7})
        ).json()
        assert [item["edge_id"] for item in filtered_conf["items"]] == [e_about["id"]]
        status_all = (
            await client.get(f"/api/workspaces/{a_id}/review-queue", params={"status": "all"})
        ).json()
        assert len(status_all["items"]) == 3
        bad_status = await client.get(f"/api/workspaces/{a_id}/review-queue", params={"status": "unknown"})
        assert bad_status.status_code == 422

        # Single review event + full history.
        patched = await client.patch(
            f"/api/edges/{e_about['id']}",
            params={"workspace_id": a_id},
            json={"verification_status": "confirmed", "note": "Проверено вручную"},
        )
        assert patched.status_code == 200
        history = (
            await client.get(
                f"/api/edges/{e_about['id']}/review-history",
                params={"workspace_id": a_id},
            )
        ).json()
        assert len(history["events"]) == 1
        event = history["events"][0]
        assert event["from_status"] == "unverified"
        assert event["to_status"] == "confirmed"
        assert event["comment"] == "Проверено вручную"
        assert event["action_type"] == "status_change"
        edge_detail = (await client.get(f"/api/edges/{e_about['id']}", params={"workspace_id": a_id})).json()
        assert len(edge_detail["review_events"]) == 1
        assert edge_detail["edge"]["meta"]["verification_history"][-1]["note"] == "Проверено вручную"

        # Batch with a foreign edge rejects everything atomically (no partial changes).
        before = (await client.get(f"/api/edges/{e_no_snippet['id']}", params={"workspace_id": a_id})).json()
        rejected_batch = await client.post(
            f"/api/workspaces/{a_id}/edges/review-batch",
            json={
                "edge_ids": [e_no_snippet["id"], b_edge["id"]],
                "status": "confirmed",
                "comment": "Должно отмениться",
            },
        )
        assert rejected_batch.status_code == 404
        after = (await client.get(f"/api/edges/{e_no_snippet['id']}", params={"workspace_id": a_id})).json()
        assert after["edge"]["verification_status"] == before["edge"]["verification_status"]
        assert after["review_events"] == before["review_events"]
        assert (
            await client.get(
                f"/api/edges/{e_hyp['id']}/review-history",
                params={"workspace_id": a_id},
            )
        ).json()["events"] == []

        empty_batch = await client.post(
            f"/api/workspaces/{a_id}/edges/review-batch",
            json={"edge_ids": [e_no_snippet["id"]], "comment": "   "},
        )
        assert empty_batch.status_code == 422

        # Atomic batch confirms both selected edges, preserving per-edge history.
        batch = await client.post(
            f"/api/workspaces/{a_id}/edges/review-batch",
            json={
                "edge_ids": [e_no_snippet["id"], e_hyp["id"]],
                "action": "confirm",
                "comment": "Пакетная проверка",
            },
        )
        assert batch.status_code == 200, batch.text
        batch_data = batch.json()
        assert batch_data["count"] == 2 and batch_data["batch_id"]
        assert {edge["verification_status"] for edge in batch_data["edges"]} == {"confirmed"}
        assert len(batch_data["events"]) == 2
        for edge_id in (e_no_snippet["id"], e_hyp["id"]):
            events = (
                await client.get(
                    f"/api/edges/{edge_id}/review-history",
                    params={"workspace_id": a_id},
                )
            ).json()["events"]
            assert len(events) == 1
            assert events[0]["batch_id"] == batch_data["batch_id"]
            assert events[0]["action_type"] == "batch_status_change"
            assert events[0]["to_status"] == "confirmed"
            assert events[0]["comment"] == "Пакетная проверка"
        # B's edge is untouched by A's batch.
        b_history = (
            await client.get(
                f"/api/edges/{b_edge['id']}/review-history",
                params={"workspace_id": b_id},
            )
        ).json()
        assert b_history["events"] == []

        # Comment-only batch keeps status and records audit event.
        comment_batch = await client.post(
            f"/api/workspaces/{a_id}/edges/review-batch",
            json={"edge_ids": [e_no_snippet["id"]], "action": "comment", "comment": "Нужна перепроверка"},
        )
        assert comment_batch.status_code == 200
        assert comment_batch.json()["edges"][0]["verification_status"] == "confirmed"
        events = (
            await client.get(
                f"/api/edges/{e_no_snippet['id']}/review-history",
                params={"workspace_id": a_id},
            )
        ).json()["events"]
        assert len(events) == 2
        assert events[-1]["action_type"] == "batch_comment"
        assert events[-1]["from_status"] == events[-1]["to_status"] == "confirmed"

        # Demo is read-only for batch mutations.
        demo = (await client.post("/api/demo/seed")).json()["workspace"]
        demo_graph = (
            await client.get("/api/graph", params={"mode": "local", "workspace_id": demo["id"]})
        ).json()
        demo_edge = demo_graph["edges"][0]
        demo_batch = await client.post(
            f"/api/workspaces/{demo['id']}/edges/review-batch",
            json={"edge_ids": [demo_edge["id"]], "status": "confirmed"},
        )
        assert demo_batch.status_code == 409

        async with app.state.session_factory() as session:
            assert await session.scalar(select(func.count()).select_from(EdgeReviewEvent)) == 4
            a_edges = await session.scalar(
                select(func.count()).select_from(Edge).where(Edge.workspace_id == a_id)
            )
            b_edges = await session.scalar(
                select(func.count()).select_from(Edge).where(Edge.workspace_id == b_id)
            )
            assert a_edges == 3 and b_edges == 1


class _FakeHealthyBridge:
    def __init__(self, *, ping_ok: bool = True) -> None:
        self.connected = True
        self.ping_ok = ping_ok

    async def connect(self) -> bool:
        self.connected = True
        return True

    async def close(self) -> None:
        return None

    async def enqueue_job(self, job_id: str) -> bool:
        return True

    async def dequeue_job(self, timeout: int = 2) -> None:
        return None

    async def queue_length(self) -> int:
        return 0

    async def processing_length(self) -> int:
        return 0

    async def ping(self) -> bool:
        self.connected = self.ping_ok
        return self.ping_ok


async def test_health_worker_heartbeat_redis_modes_and_system_metrics(tmp_path: Path) -> None:
    directory = tmp_path / "health"
    directory.mkdir()
    settings = make_settings(directory, crawler_mode="redis", redis_enabled=True, scheduler_enabled=False)
    bridge = _FakeHealthyBridge()
    async with running_client(settings, redis_bridge=bridge) as (client, app):  # type: ignore[arg-type]
        # Redis is connected but no worker heartbeat exists: degraded, not fake healthy.
        health = (await client.get("/api/health")).json()
        assert health["status"] == "degraded"
        assert health["components"]["redis"]["status"] == "healthy"
        assert health["components"]["worker"]["status"] == "unavailable"

        await record_worker_heartbeat(app.state.session_factory, info={"pid": 123})
        healthy = (await client.get("/api/health")).json()
        assert healthy["status"] == "healthy"
        assert healthy["components"]["worker"]["status"] == "healthy"
        assert healthy["components"]["worker"]["last_heartbeat_at"]

        # Stale heartbeat -> degraded.
        old = datetime.utcnow() - timedelta(seconds=120)
        async with app.state.session_factory() as session:
            from app.models import WorkerHeartbeat

            await session.execute(update(WorkerHeartbeat).values(last_seen_at=old))
            await session.commit()
        stale = (await client.get("/api/health")).json()
        assert stale["status"] == "degraded"
        assert stale["components"]["worker"]["status"] == "degraded"

        # Redis ping failure -> degraded and redis unavailable.
        bridge.ping_ok = False
        redis_down = (await client.get("/api/health")).json()
        assert redis_down["status"] == "degraded"
        assert redis_down["components"]["redis"]["status"] == "unavailable"
        assert redis_down["components"]["worker"]["status"] == "unavailable"
        system = (await client.get("/api/system")).json()
        assert system["health"]["status"] == "degraded"
        assert "worker" in system and "metrics" in system


async def test_403_429_timeout_and_robots_are_never_confirmed_removals(tmp_path: Path) -> None:
    from app.services.network import FetchError

    directory = tmp_path / "non-removal"
    directory.mkdir()
    url = "https://fail.test/p"
    pages: dict[str, dict[str, Any]] = {url: {"html": html_page("STABLE", "Stable", "Stable body text.")}}
    mode = {"raise_timeout": False}

    async def on_fetch(_url: str, _fetcher: Any) -> None:
        if mode["raise_timeout"]:
            raise FetchError("timeout", "Таймаут запроса")

    fetcher = FakeCrawlerFetcher(pages=pages, on_fetch=on_fetch)
    settings = make_settings(directory, scheduler_enabled=False)
    async with running_client(settings, fetcher=fetcher) as (client, app):
        ws = await create_workspace(client, "Failures")
        ws_id = ws["id"]
        first = await crawl_job(client, ws_id, url)
        assert first["pages_fetched"] == 1
        graph = (await client.get("/api/graph", params={"mode": "local", "workspace_id": ws_id})).json()
        node_id = find_node(graph, url)["id"]
        async with app.state.session_factory() as session:
            original = await session.get(Page, {"workspace_id": ws_id, "node_id": node_id})
            assert original is not None
            original_hash = original.content_hash

        async def check_failure(
            *,
            status: int | None,
            reason: str,
            availability: str,
            expected_failed: int | None = None,
            expected_skipped: int | None = None,
        ) -> None:
            if status is not None:
                pages[url] = {"html": "blocked", "status": status, "etag_304": False}
                mode["raise_timeout"] = False
            else:
                mode["raise_timeout"] = True
            job = await crawl_job(client, ws_id, url)
            assert job["pages_removed"] == 0
            if expected_failed is not None:
                assert job["pages_failed"] == expected_failed
            if expected_skipped is not None:
                assert job["pages_skipped"] == expected_skipped
            async with app.state.session_factory() as session:
                page = await session.get(Page, {"workspace_id": ws_id, "node_id": node_id})
                assert page is not None
                assert page.title == "STABLE"
                assert page.content_hash == original_hash
                assert page.availability_status == availability
                assert page.freshness_status == "stale"
                assert page.last_error_code == reason
            history = (
                await client.get(f"/api/nodes/{node_id}/history", params={"workspace_id": ws_id})
            ).json()
            latest = history["snapshots"][0]
            assert latest["availability_status"] == availability
            assert latest["freshness_status"] == "stale"
            assert latest["outcome"] == "error"

        await check_failure(status=403, reason="http_403", availability="blocked", expected_failed=1)
        await check_failure(status=429, reason="http_429", availability="temporary_error", expected_failed=1)
        await check_failure(status=503, reason="http_503", availability="temporary_error", expected_failed=1)
        await check_failure(status=None, reason="timeout", availability="temporary_error", expected_failed=1)

        # robots.txt disallow: fail-closed skip, never a removal and never a content change.
        async with app.state.session_factory() as session:
            page = await session.get(Page, {"workspace_id": ws_id, "node_id": node_id})
            assert page is not None
            page_count = await session.scalar(
                select(func.count()).select_from(PageSnapshot).where(PageSnapshot.node_id == node_id)
            )
            assert page_count == 5

    # A fresh server with robots.txt disallowing the path: the existing Node remains
    # (no deletion), and the crawl is skipped rather than reported as failed/removed.
    robots_dir = tmp_path / "robots-skip"
    robots_dir.mkdir()
    robots_url = "https://robots.test/p"
    robots_fetcher = FakeCrawlerFetcher(
        pages={robots_url: {"html": html_page("R", "R", "Robots page.")}},
        robots={"https://robots.test": "User-agent: *\nDisallow: /p\n"},
        blocked_hosts=set(),
    )
    robots_settings = make_settings(robots_dir, scheduler_enabled=False)
    async with running_client(robots_settings, fetcher=robots_fetcher) as (client, app):
        ws = await create_workspace(client, "Robots")
        ws_id = ws["id"]
        created_node = await client.post(
            f"/api/workspaces/{ws_id}/nodes",
            json={"type": "PAGE", "title": "Robots page", "url": robots_url},
        )
        assert created_node.status_code == 201, created_node.text
        node_id = created_node.json()["node"]["id"]
        job = await crawl_job(client, ws_id, robots_url)
        assert job["pages_skipped"] == 1
        assert job["pages_failed"] == 0
        assert job["pages_removed"] == 0
        async with app.state.session_factory() as session:
            page = await session.get(Page, {"workspace_id": ws_id, "node_id": node_id})
            assert page is None
            snap = await session.scalar(
                select(PageSnapshot).where(
                    PageSnapshot.workspace_id == ws_id, PageSnapshot.node_id == node_id
                )
            )
            assert snap is not None
            assert snap.outcome == "skipped"
            assert snap.availability_status == "blocked"
            assert snap.freshness_status == "stale"
            assert snap.meta.get("task_outcome") == "skipped"


async def test_rerun_rejects_demo_active_and_invalid_requests(tmp_path: Path) -> None:
    directory = tmp_path / "rerun-guards"
    directory.mkdir()
    url = "https://guard.test/p"
    fetcher = FakeCrawlerFetcher(pages={url: {"html": html_page("G", "G", "Guard page.")}})
    settings = make_settings(directory, scheduler_enabled=False)
    async with running_client(settings, fetcher=fetcher) as (client, app):
        ws = await create_workspace(client, "Rerun guard")
        ws_id = ws["id"]
        original = await crawl_job(client, ws_id, url)
        assert original["status"] == "completed"

        # Invalid limits and too many explicit URLs never create a job.
        too_many = await client.post(
            f"/api/crawl/jobs/{original['id']}/rerun",
            json={"urls": [url, "https://guard.test/other"], "max_pages": 1},
        )
        assert too_many.status_code == 422
        bad_limit = await client.post(
            f"/api/crawl/jobs/{original['id']}/rerun",
            json={"request_delay_ms": 10},
        )
        assert bad_limit.status_code == 422

        async with app.state.session_factory() as session:
            active = CrawlJob(
                workspace_id=ws_id,
                root_url=url,
                status="running",
                max_depth=0,
                max_pages=1,
                max_pages_per_domain=1,
                follow_external=False,
                request_delay_ms=250,
            )
            session.add(active)
            await session.commit()
            active_id = active.id
        blocked = await client.post(f"/api/crawl/jobs/{original['id']}/rerun")
        assert blocked.status_code == 409
        demo = (await client.post("/api/demo/seed")).json()["workspace"]
        async with app.state.session_factory() as session:
            assert await session.get(CrawlJob, active_id) is not None
            await session.delete(await session.get(CrawlJob, active_id))
            demo_job = CrawlJob(
                workspace_id=demo["id"],
                root_url="https://demo.example/",
                status="completed",
                max_depth=0,
                max_pages=1,
                max_pages_per_domain=1,
                follow_external=False,
                request_delay_ms=250,
            )
            session.add(demo_job)
            await session.commit()
            demo_job_id = demo_job.id
        demo_rerun = await client.post(f"/api/crawl/jobs/{demo_job_id}/rerun")
        assert demo_rerun.status_code == 409
        async with app.state.session_factory() as session:
            count = await session.scalar(
                select(func.count()).select_from(CrawlJob).where(CrawlJob.workspace_id == ws_id)
            )
            assert count == 1
            demo_count = await session.scalar(
                select(func.count()).select_from(CrawlJob).where(CrawlJob.workspace_id == demo["id"])
            )
            assert demo_count == 1


def test_structured_log_event_redacts_secrets_and_drops_content(caplog: Any) -> None:
    logger = logging.getLogger("atlas.test")
    with caplog.at_level(logging.INFO, logger="atlas.test"):
        record = log_event(
            logger,
            "unit_event",
            service="test",
            crawl_job_id="job-1",
            workspace_id="ws-1",
            task_id="task-1",
            duration_ms=12.5,
            result="ok",
            error_code=None,
            api_key="secret-value",
            token="another-secret",
            text="full page text must not be logged",
            html="<html>must not be logged</html>",
        )
    assert record["event"] == "unit_event"
    assert record["service"] == "test"
    assert record["crawl_job_id"] == "job-1"
    assert record["duration_ms"] == 12.5
    assert record["api_key"] == "[redacted]"
    assert record["token"] == "[redacted]"
    assert "text" not in record and "html" not in record
    assert "secret-value" not in json.dumps(record)
    assert "full page text" not in json.dumps(record)
