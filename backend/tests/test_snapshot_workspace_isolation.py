"""R-05: snapshot APIs require workspace context and never disclose foreign UUIDs."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from tests.conftest import create_workspace, make_settings, running_client
from tests.test_crawler import FakeCrawlerFetcher, wait_for_job

URL = "https://iso.test/page"
A_ONLY = "https://iso.test/a-only"


def _html(title: str, description: str, content: str, links: list[tuple[str, str]]) -> str:
    anchors = "".join(f"<a href='{href}'>{label}</a>" for href, label in links)
    repeated = (content + " ") * 6
    return (
        "<!doctype html><html lang='ru'><head>"
        f"<title>{title}</title><meta name='description' content='{description}'>"
        "</head><body><main>"
        f"<h1>{title}</h1><p>{repeated}</p>{anchors}"
        "</main></body></html>"
    )


async def _crawl(client: Any, workspace_id: str, url: str = URL) -> dict[str, Any]:
    response = await client.post(
        f"/api/workspaces/{workspace_id}/crawl",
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
    return await wait_for_job(client, response.json()["id"], lambda item: item["status"] == "completed")


def _page_node(graph: dict[str, Any], url: str = URL) -> dict[str, Any]:
    matches = [node for node in graph["nodes"] if node["type"] == "PAGE" and node["canonical_key"] == url]
    assert len(matches) == 1, matches
    return matches[0]


async def test_snapshot_endpoints_require_workspace_and_hide_foreign_ids(tmp_path: Path) -> None:
    directory = tmp_path / "snapshot-iso"
    directory.mkdir()
    pages = {
        URL: {
            "html": _html(
                "A_TITLE_1",
                "A_DESC_1",
                "A_SECRET_CONTENT_1",
                [("/shared-target", "A_LINK_LABEL")],
            )
        },
        A_ONLY: {"html": _html("A_ONLY_TITLE", "A_ONLY_DESC", "A_ONLY_SECRET", [])},
    }
    fetcher = FakeCrawlerFetcher(pages=pages)
    settings = make_settings(directory, scheduler_enabled=False, queue_reconcile_interval_s=0)
    async with running_client(settings, fetcher=fetcher) as (client, app):
        ws_a = await create_workspace(client, "Snapshot isolation A")
        ws_b = await create_workspace(client, "Snapshot isolation B")
        a_id, b_id = ws_a["id"], ws_b["id"]

        job_a1 = await _crawl(client, a_id)
        pages[URL] = {
            "html": _html(
                "B_TITLE",
                "B_DESC",
                "B_SECRET_CONTENT",
                [("/shared-target", "B_LINK_LABEL")],
            )
        }
        job_b = await _crawl(client, b_id)
        pages[URL] = {
            "html": _html(
                "A_TITLE_2",
                "A_DESC_2",
                "A_SECRET_CONTENT_2",
                [("/shared-target", "A_LINK_LABEL_2")],
            )
        }
        job_a2 = await _crawl(client, a_id)
        await _crawl(client, a_id, A_ONLY)

        graph_a = (await client.get("/api/graph", params={"mode": "local", "workspace_id": a_id})).json()
        graph_b = (await client.get("/api/graph", params={"mode": "local", "workspace_id": b_id})).json()
        node_id = _page_node(graph_a)["id"]
        assert _page_node(graph_b)["id"] == node_id  # global identity, local context
        a_only_node_id = _page_node(graph_a, A_ONLY)["id"]

        # Node history is workspace-scoped and checks membership without disclosure.
        history_a = (await client.get(f"/api/nodes/{node_id}/history", params={"workspace_id": a_id})).json()
        history_b = (await client.get(f"/api/nodes/{node_id}/history", params={"workspace_id": b_id})).json()
        assert history_a["count"] == 2
        assert {item["title"] for item in history_a["snapshots"]} == {"A_TITLE_1", "A_TITLE_2"}
        assert history_b["count"] == 1
        assert history_b["snapshots"][0]["title"] == "B_TITLE"
        dump_a = json.dumps(history_a, ensure_ascii=False)
        dump_b = json.dumps(history_b, ensure_ascii=False)
        assert "B_TITLE" not in dump_a and "B_SECRET_CONTENT" not in dump_a
        assert "A_TITLE" not in dump_b and "A_SECRET_CONTENT" not in dump_b
        assert (await client.get(f"/api/nodes/{node_id}/history")).status_code == 422
        foreign_node = await client.get(f"/api/nodes/{a_only_node_id}/history", params={"workspace_id": b_id})
        missing_node = await client.get(
            "/api/nodes/00000000-0000-0000-0000-000000000000/history",
            params={"workspace_id": b_id},
        )
        assert foreign_node.status_code == 404
        assert missing_node.status_code == 404
        assert foreign_node.json() == missing_node.json()

        a_snapshots = history_a["snapshots"]
        a_latest = next(item for item in a_snapshots if item["title"] == "A_TITLE_2")
        a_first = next(item for item in a_snapshots if item["title"] == "A_TITLE_1")
        b_snapshot = history_b["snapshots"][0]

        # Snapshot detail requires workspace_id (422), and foreign/missing IDs are
        # indistinguishable (same 404 body) regardless of whether the ID exists.
        assert (await client.get(f"/api/snapshots/{a_latest['id']}")).status_code == 422
        foreign_snapshot = await client.get(f"/api/snapshots/{a_latest['id']}", params={"workspace_id": b_id})
        missing_snapshot = await client.get(
            "/api/snapshots/00000000-0000-0000-0000-000000000000",
            params={"workspace_id": b_id},
        )
        assert foreign_snapshot.status_code == 404
        assert missing_snapshot.status_code == 404
        assert foreign_snapshot.json() == missing_snapshot.json()
        assert (
            await client.get(f"/api/snapshots/{b_snapshot['id']}", params={"workspace_id": a_id})
        ).status_code == 404

        detail_a = (
            await client.get(f"/api/snapshots/{a_latest['id']}", params={"workspace_id": a_id})
        ).json()
        detail_b = (
            await client.get(f"/api/snapshots/{b_snapshot['id']}", params={"workspace_id": b_id})
        ).json()
        assert detail_a["workspace_id"] == a_id
        assert detail_a["title"] == "A_TITLE_2"
        assert "A_SECRET_CONTENT_2" in detail_a["text_excerpt"]
        assert detail_a["links"][0]["normalized_url"] == "https://iso.test/shared-target"
        assert detail_a["links"][0]["target_title"].startswith("A_LINK_LABEL")
        assert detail_b["workspace_id"] == b_id
        assert detail_b["title"] == "B_TITLE"
        assert "B_SECRET_CONTENT" in detail_b["text_excerpt"]
        assert detail_b["links"][0]["normalized_url"] == "https://iso.test/shared-target"
        assert detail_b["links"][0]["target_title"] == "B_LINK_LABEL"
        detail_a_dump = json.dumps(detail_a, ensure_ascii=False)
        detail_b_dump = json.dumps(detail_b, ensure_ascii=False)
        assert "B_TITLE" not in detail_a_dump and "B_SECRET_CONTENT" not in detail_a_dump
        assert "B_LINK_LABEL" not in detail_a_dump
        assert "A_TITLE" not in detail_b_dump and "A_SECRET_CONTENT" not in detail_b_dump
        assert "A_LINK_LABEL" not in detail_b_dump

        # Compare cannot mix jobs across workspaces or leak foreign snapshots.
        ok_compare = await client.get(
            f"/api/workspaces/{a_id}/compare",
            params={"base_job_id": job_a1["id"], "head_job_id": job_a2["id"]},
        )
        assert ok_compare.status_code == 200, ok_compare.text
        compare_dump = json.dumps(ok_compare.json(), ensure_ascii=False)
        assert "A_TITLE_2" in compare_dump and "B_TITLE" not in compare_dump
        assert "B_SECRET_CONTENT" not in compare_dump
        cross_compare = await client.get(
            f"/api/workspaces/{a_id}/compare",
            params={"base_job_id": job_a1["id"], "head_job_id": job_b["id"]},
        )
        assert cross_compare.status_code == 404
        cross_compare_b = await client.get(
            f"/api/workspaces/{b_id}/compare",
            params={"base_job_id": job_a1["id"], "head_job_id": job_b["id"]},
        )
        assert cross_compare_b.status_code == 404

        # Exports stay within the requested workspace (including page text).
        export_a = (await client.get(f"/api/workspaces/{a_id}/export")).json()
        export_b = (await client.get(f"/api/workspaces/{b_id}/export")).json()
        export_a_dump = json.dumps(export_a, ensure_ascii=False)
        export_b_dump = json.dumps(export_b, ensure_ascii=False)
        assert "A_SECRET_CONTENT_2" in export_a_dump and "A_ONLY_SECRET" in export_a_dump
        assert "B_SECRET_CONTENT" not in export_a_dump and "B_TITLE" not in export_a_dump
        assert "B_SECRET_CONTENT" in export_b_dump and "B_TITLE" in export_b_dump
        assert "A_SECRET_CONTENT" not in export_b_dump and "A_TITLE" not in export_b_dump
        markdown_a = (await client.get(f"/api/workspaces/{a_id}/export", params={"format": "markdown"})).text
        assert "A_SECRET_CONTENT_2" in markdown_a
        assert "B_SECRET_CONTENT" not in markdown_a and "B_TITLE" not in markdown_a
        assert a_first["id"] != a_latest["id"]
