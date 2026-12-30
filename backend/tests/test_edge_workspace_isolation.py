"""R-06: every edge detail/history/review endpoint is workspace-scoped."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from sqlalchemy import func, select

from app.models import Edge, EdgeReviewEvent, utcnow
from tests.conftest import create_workspace, make_settings, running_client

SHARED_URL = "https://edge-scope.test/shared"
EVIDENCE_URL = "https://edge-scope.test/evidence"
MISSING_ID = "00000000-0000-0000-0000-000000000000"


async def _make_node(client: Any, workspace_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    response = await client.post(f"/api/workspaces/{workspace_id}/nodes", json=payload)
    assert response.status_code == 201, response.text
    return response.json()["node"]


async def _make_edge(
    client: Any,
    workspace_id: str,
    from_node_id: str,
    to_node_id: str,
    *,
    edge_type: str = "ABOUT",
    evidence_url: str = EVIDENCE_URL,
    snippet: str,
) -> dict[str, Any]:
    response = await client.post(
        f"/api/workspaces/{workspace_id}/edges",
        json={
            "from_node_id": from_node_id,
            "to_node_id": to_node_id,
            "type": edge_type,
            "evidence_url": evidence_url,
            "evidence_snippet": snippet,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["edge"]


async def _patch_edge(
    client: Any,
    edge_id: str,
    workspace_id: str | None,
    *,
    status: str,
    note: str,
) -> Any:
    params = {"workspace_id": workspace_id} if workspace_id is not None else None
    return await client.patch(
        f"/api/edges/{edge_id}",
        params=params,
        json={"verification_status": status, "note": note},
    )


def _assert_no_secrets(payload: Any, secrets: list[str]) -> None:
    dump = json.dumps(payload, ensure_ascii=False)
    for secret in secrets:
        assert secret not in dump, secret


async def test_edge_endpoints_enforce_workspace_scope_and_isolate_review_history(
    tmp_path: Path,
) -> None:
    directory = tmp_path / "edge-scope"
    directory.mkdir()
    settings = make_settings(
        directory,
        scheduler_enabled=False,
        queue_reconcile_interval_s=0,
    )
    async with running_client(settings) as (client, app):
        ws_a = await create_workspace(client, "Edge scope A")
        ws_b = await create_workspace(client, "Edge scope B")
        a_id, b_id = ws_a["id"], ws_b["id"]

        # Same global PAGE/TOPIC nodes in both workspaces, with different local
        # page titles/descriptions; local context must never leak across them.
        page_a = await _make_node(
            client,
            a_id,
            {
                "type": "PAGE",
                "url": SHARED_URL,
                "title": "A_LOCAL_TITLE_SECRET",
                "description": "A_LOCAL_DESC_SECRET",
            },
        )
        page_b = await _make_node(
            client,
            b_id,
            {
                "type": "PAGE",
                "url": SHARED_URL,
                "title": "B_LOCAL_TITLE_SECRET",
                "description": "B_LOCAL_DESC_SECRET",
            },
        )
        assert page_a["id"] == page_b["id"]
        topic_a = await _make_node(client, a_id, {"type": "TOPIC", "title": "Shared Edge Topic"})
        topic_b = await _make_node(client, b_id, {"type": "TOPIC", "title": "Shared Edge Topic"})
        assert topic_a["id"] == topic_b["id"]

        # Identical node pair/type/evidence URL in two workspaces -> distinct edges.
        edge_a = await _make_edge(client, a_id, page_a["id"], topic_a["id"], snippet="A_EVIDENCE_SECRET")
        edge_b = await _make_edge(client, b_id, page_b["id"], topic_b["id"], snippet="B_EVIDENCE_SECRET")
        assert edge_a["id"] != edge_b["id"]
        assert edge_a["workspace_id"] == a_id and edge_b["workspace_id"] == b_id

        # A second edge in workspace A proves per-edge history separation too.
        edge_a2 = await _make_edge(
            client,
            a_id,
            topic_a["id"],
            page_a["id"],
            edge_type="RELATED_TO",
            evidence_url="https://edge-scope.test/evidence-2",
            snippet="A_SECOND_EVIDENCE_SECRET",
        )

        # Legacy/unowned edge (workspace_id NULL) exists in DB but has no research.
        async with app.state.session_factory() as session:
            legacy = Edge(
                workspace_id=None,
                from_node_id=page_a["id"],
                to_node_id=topic_a["id"],
                type="MENTIONS",
                evidence_url="https://edge-scope.test/legacy",
                evidence_snippet="LEGACY_EVIDENCE_SECRET",
                detection_method="manual",
                confidence=0.4,
                verification_status="unverified",
                meta={"legacy_marker": "LEGACY_META_SECRET"},
                discovered_at=utcnow(),
            )
            session.add(legacy)
            await session.commit()
            legacy_id = legacy.id

        # Missing workspace_id is a uniform 422 for existing, foreign and unknown ids.
        missing_detail_a = await client.get(f"/api/edges/{edge_a['id']}")
        missing_detail_none = await client.get(f"/api/edges/{MISSING_ID}")
        assert missing_detail_a.status_code == 422
        assert missing_detail_none.status_code == 422
        assert missing_detail_a.json() == missing_detail_none.json()

        missing_history_a = await client.get(f"/api/edges/{edge_a['id']}/review-history")
        missing_history_none = await client.get(f"/api/edges/{MISSING_ID}/review-history")
        assert missing_history_a.status_code == 422
        assert missing_history_none.status_code == 422
        assert missing_history_a.json() == missing_history_none.json()

        missing_patch_a = await _patch_edge(
            client, edge_a["id"], None, status="confirmed", note="NO_WORKSPACE"
        )
        missing_patch_none = await _patch_edge(
            client, MISSING_ID, None, status="confirmed", note="NO_WORKSPACE"
        )
        assert missing_patch_a.status_code == 422
        assert missing_patch_none.status_code == 422
        assert missing_patch_a.json() == missing_patch_none.json()
        # Rejected calls must not mutate anything.
        async with app.state.session_factory() as session:
            row = await session.get(Edge, edge_a["id"])
            assert row is not None and row.verification_status == "unverified"
            assert (
                await session.scalar(
                    select(func.count())
                    .select_from(EdgeReviewEvent)
                    .where(EdgeReviewEvent.edge_id == edge_a["id"])
                )
                == 0
            )

        # Own detail/history/patch work and contain only workspace A context/evidence.
        detail_a = await client.get(f"/api/edges/{edge_a['id']}", params={"workspace_id": a_id})
        assert detail_a.status_code == 200
        detail_a_json = detail_a.json()
        assert detail_a_json["workspace"]["id"] == a_id
        assert detail_a_json["edge"]["id"] == edge_a["id"]
        assert detail_a_json["from"]["title"] == "A_LOCAL_TITLE_SECRET"
        assert detail_a_json["from"]["description"] == "A_LOCAL_DESC_SECRET"
        assert detail_a_json["to"]["title"] == "Shared Edge Topic"
        assert [item["edge_id"] for item in detail_a_json["evidence"]] == [edge_a["id"]]
        assert detail_a_json["evidence"][0]["evidence_snippet"] == "A_EVIDENCE_SECRET"
        assert detail_a_json["review_events"] == []
        _assert_no_secrets(
            detail_a_json,
            [
                "B_LOCAL_TITLE_SECRET",
                "B_LOCAL_DESC_SECRET",
                "B_EVIDENCE_SECRET",
                "B_NOTE_SECRET",
            ],
        )

        patched_a = await _patch_edge(client, edge_a["id"], a_id, status="confirmed", note="A_NOTE_SECRET")
        assert patched_a.status_code == 200
        assert patched_a.json()["verification_status"] == "confirmed"
        patched_a2 = await _patch_edge(
            client, edge_a2["id"], a_id, status="confirmed", note="A_SECOND_NOTE_SECRET"
        )
        assert patched_a2.status_code == 200
        patched_b = await _patch_edge(client, edge_b["id"], b_id, status="rejected", note="B_NOTE_SECRET")
        assert patched_b.status_code == 200
        assert patched_b.json()["verification_status"] == "rejected"

        history_a = await client.get(
            f"/api/edges/{edge_a['id']}/review-history", params={"workspace_id": a_id}
        )
        assert history_a.status_code == 200
        history_a_json = history_a.json()
        assert history_a_json["edge_id"] == edge_a["id"]
        assert history_a_json["workspace_id"] == a_id
        assert len(history_a_json["events"]) == 1
        event_a = history_a_json["events"][0]
        assert event_a["workspace_id"] == a_id
        assert event_a["from_status"] == "unverified"
        assert event_a["to_status"] == "confirmed"
        assert event_a["comment"] == "A_NOTE_SECRET"
        assert event_a["action_type"] == "status_change"

        history_a2 = await client.get(
            f"/api/edges/{edge_a2['id']}/review-history", params={"workspace_id": a_id}
        )
        assert history_a2.status_code == 200
        assert [event["comment"] for event in history_a2.json()["events"]] == ["A_SECOND_NOTE_SECRET"]
        assert "A_NOTE_SECRET" not in json.dumps(history_a2.json(), ensure_ascii=False)

        history_b = await client.get(
            f"/api/edges/{edge_b['id']}/review-history", params={"workspace_id": b_id}
        )
        assert history_b.status_code == 200
        assert [event["comment"] for event in history_b.json()["events"]] == ["B_NOTE_SECRET"]
        _assert_no_secrets(
            history_b.json(),
            ["A_NOTE_SECRET", "A_SECOND_NOTE_SECRET", "A_EVIDENCE_SECRET"],
        )

        # Workspace B sees its local node context; A's local context never leaks.
        detail_b = await client.get(f"/api/edges/{edge_b['id']}", params={"workspace_id": b_id})
        assert detail_b.status_code == 200
        detail_b_json = detail_b.json()
        assert detail_b_json["workspace"]["id"] == b_id
        assert detail_b_json["from"]["title"] == "B_LOCAL_TITLE_SECRET"
        assert detail_b_json["from"]["description"] == "B_LOCAL_DESC_SECRET"
        assert detail_b_json["evidence"][0]["evidence_snippet"] == "B_EVIDENCE_SECRET"
        assert [event["comment"] for event in detail_b_json["review_events"]] == ["B_NOTE_SECRET"]
        _assert_no_secrets(
            detail_b_json,
            [
                "A_LOCAL_TITLE_SECRET",
                "A_LOCAL_DESC_SECRET",
                "A_EVIDENCE_SECRET",
                "A_NOTE_SECRET",
            ],
        )
        # Detail re-fetch for A includes its own event and no B context.
        detail_a_after = (
            await client.get(f"/api/edges/{edge_a['id']}", params={"workspace_id": a_id})
        ).json()
        assert [event["comment"] for event in detail_a_after["review_events"]] == ["A_NOTE_SECRET"]
        _assert_no_secrets(
            detail_a_after,
            ["B_LOCAL_TITLE_SECRET", "B_EVIDENCE_SECRET", "B_NOTE_SECRET"],
        )

        # Foreign workspace and unknown UUID produce the exact same 404 body.
        cross_detail_a = await client.get(f"/api/edges/{edge_a['id']}", params={"workspace_id": b_id})
        unknown_detail_b = await client.get(f"/api/edges/{MISSING_ID}", params={"workspace_id": b_id})
        cross_detail_b = await client.get(f"/api/edges/{edge_b['id']}", params={"workspace_id": a_id})
        for response in (cross_detail_a, unknown_detail_b, cross_detail_b):
            assert response.status_code == 404
            assert response.json() == {"detail": "Связь не найдена"}
        assert cross_detail_a.json() == unknown_detail_b.json()

        cross_history_a = await client.get(
            f"/api/edges/{edge_a['id']}/review-history", params={"workspace_id": b_id}
        )
        unknown_history_b = await client.get(
            f"/api/edges/{MISSING_ID}/review-history", params={"workspace_id": b_id}
        )
        cross_history_b = await client.get(
            f"/api/edges/{edge_b['id']}/review-history", params={"workspace_id": a_id}
        )
        for response in (cross_history_a, unknown_history_b, cross_history_b):
            assert response.status_code == 404
            assert response.json() == {"detail": "Связь не найдена"}
        assert cross_history_a.json() == unknown_history_b.json()

        cross_patch_a = await _patch_edge(
            client, edge_a["id"], b_id, status="rejected", note="B_INTRUDER_SECRET"
        )
        unknown_patch_b = await _patch_edge(
            client, MISSING_ID, b_id, status="rejected", note="B_INTRUDER_SECRET"
        )
        cross_patch_b = await _patch_edge(
            client, edge_b["id"], a_id, status="confirmed", note="A_INTRUDER_SECRET"
        )
        for response in (cross_patch_a, unknown_patch_b, cross_patch_b):
            assert response.status_code == 404
            assert response.json() == {"detail": "Связь не найдена"}
        assert cross_patch_a.json() == unknown_patch_b.json()

        async with app.state.session_factory() as session:
            row_a = await session.get(Edge, edge_a["id"])
            row_b = await session.get(Edge, edge_b["id"])
            assert row_a is not None and row_a.verification_status == "confirmed"
            assert row_b is not None and row_b.verification_status == "rejected"
            intruder_events = await session.scalar(
                select(func.count())
                .select_from(EdgeReviewEvent)
                .where(
                    EdgeReviewEvent.comment.in_(["B_INTRUDER_SECRET", "A_INTRUDER_SECRET", "NO_WORKSPACE"])
                )
            )
            assert intruder_events == 0
            # Defense in depth: a corrupted event row pointing at A's edge but
            # labelled with B's workspace must not leak into either workspace.
            session.add(
                EdgeReviewEvent(
                    edge_id=edge_a["id"],
                    workspace_id=b_id,
                    from_status="confirmed",
                    to_status="confirmed",
                    comment="CROSS_WORKSPACE_EVENT_SECRET",
                    action_type="status_change",
                    created_at=utcnow(),
                )
            )
            await session.commit()

        # Batch review continues to work per workspace and writes isolated history.
        batch_a_confirm = await client.post(
            f"/api/workspaces/{a_id}/edges/review-batch",
            json={
                "edge_ids": [edge_a["id"]],
                "action": "confirm",
                "comment": "A_BATCH_CONFIRM_SECRET",
            },
        )
        assert batch_a_confirm.status_code == 200, batch_a_confirm.text
        batch_a_data = batch_a_confirm.json()
        assert batch_a_data["workspace_id"] == a_id
        assert batch_a_data["events"][0]["workspace_id"] == a_id
        assert batch_a_data["events"][0]["action_type"] == "batch_status_change"

        batch_a_reject = await client.post(
            f"/api/workspaces/{a_id}/edges/review-batch",
            json={
                "edge_ids": [edge_a2["id"]],
                "action": "reject",
                "comment": "A_BATCH_REJECT_SECRET",
            },
        )
        assert batch_a_reject.status_code == 200, batch_a_reject.text
        assert batch_a_reject.json()["edges"][0]["verification_status"] == "rejected"
        batch_b_reject = await client.post(
            f"/api/workspaces/{b_id}/edges/review-batch",
            json={
                "edge_ids": [edge_b["id"]],
                "action": "reject",
                "comment": "B_BATCH_REJECT_SECRET",
            },
        )
        assert batch_b_reject.status_code == 200, batch_b_reject.text
        assert batch_b_reject.json()["events"][0]["workspace_id"] == b_id

        # Mixed-workspace batch is rejected atomically.
        mixed = await client.post(
            f"/api/workspaces/{a_id}/edges/review-batch",
            json={
                "edge_ids": [edge_a["id"], edge_b["id"]],
                "action": "comment",
                "comment": "MIXED_SHOULD_NOT_APPLY",
            },
        )
        assert mixed.status_code == 404

        history_a = (
            await client.get(f"/api/edges/{edge_a['id']}/review-history", params={"workspace_id": a_id})
        ).json()
        assert [event["comment"] for event in history_a["events"]] == [
            "A_NOTE_SECRET",
            "A_BATCH_CONFIRM_SECRET",
        ]
        assert [event["action_type"] for event in history_a["events"]] == [
            "status_change",
            "batch_status_change",
        ]
        assert {event["workspace_id"] for event in history_a["events"]} == {a_id}
        _assert_no_secrets(
            history_a,
            [
                "B_NOTE_SECRET",
                "B_BATCH_REJECT_SECRET",
                "A_BATCH_REJECT_SECRET",
                "MIXED_SHOULD_NOT_APPLY",
                "CROSS_WORKSPACE_EVENT_SECRET",
            ],
        )
        history_a2 = (
            await client.get(f"/api/edges/{edge_a2['id']}/review-history", params={"workspace_id": a_id})
        ).json()
        assert [event["comment"] for event in history_a2["events"]] == [
            "A_SECOND_NOTE_SECRET",
            "A_BATCH_REJECT_SECRET",
        ]
        assert history_a2["events"][-1]["to_status"] == "rejected"
        assert "A_BATCH_CONFIRM_SECRET" not in json.dumps(history_a2, ensure_ascii=False)

        history_b = (
            await client.get(f"/api/edges/{edge_b['id']}/review-history", params={"workspace_id": b_id})
        ).json()
        assert [event["comment"] for event in history_b["events"]] == [
            "B_NOTE_SECRET",
            "B_BATCH_REJECT_SECRET",
        ]
        assert {event["workspace_id"] for event in history_b["events"]} == {b_id}
        _assert_no_secrets(
            history_b,
            [
                "A_NOTE_SECRET",
                "A_BATCH_CONFIRM_SECRET",
                "A_BATCH_REJECT_SECRET",
                "MIXED_SHOULD_NOT_APPLY",
                "CROSS_WORKSPACE_EVENT_SECRET",
            ],
        )

        detail_a_final = (
            await client.get(f"/api/edges/{edge_a['id']}", params={"workspace_id": a_id})
        ).json()
        assert [event["comment"] for event in detail_a_final["review_events"]] == [
            "A_NOTE_SECRET",
            "A_BATCH_CONFIRM_SECRET",
        ]
        _assert_no_secrets(detail_a_final, ["CROSS_WORKSPACE_EVENT_SECRET"])
        detail_b_final = (
            await client.get(f"/api/edges/{edge_b['id']}", params={"workspace_id": b_id})
        ).json()
        assert [event["comment"] for event in detail_b_final["review_events"]] == [
            "B_NOTE_SECRET",
            "B_BATCH_REJECT_SECRET",
        ]
        _assert_no_secrets(
            detail_b_final,
            [
                "A_NOTE_SECRET",
                "A_BATCH_CONFIRM_SECRET",
                "A_LOCAL_TITLE_SECRET",
                "CROSS_WORKSPACE_EVENT_SECRET",
            ],
        )
        assert mixed.json()["detail"]

        # Review queues stay scoped even with identical global node pairs.
        queue_a = (await client.get(f"/api/workspaces/{a_id}/review-queue", params={"status": "all"})).json()
        queue_b = (await client.get(f"/api/workspaces/{b_id}/review-queue", params={"status": "all"})).json()
        queue_a_ids = {item["edge_id"] for item in queue_a["items"]}
        queue_b_ids = {item["edge_id"] for item in queue_b["items"]}
        assert queue_a_ids == {edge_a["id"], edge_a2["id"]}
        assert queue_b_ids == {edge_b["id"]}
        event_a_queue = next(item for item in queue_a["items"] if item["edge_id"] == edge_a["id"])
        assert event_a_queue["last_review_event"]["comment"] == "A_BATCH_CONFIRM_SECRET"
        assert event_a_queue["last_review_event"]["workspace_id"] == a_id
        event_b_queue = queue_b["items"][0]
        assert event_b_queue["last_review_event"]["comment"] == "B_BATCH_REJECT_SECRET"
        assert event_b_queue["last_review_event"]["workspace_id"] == b_id
        _assert_no_secrets(
            queue_a,
            [
                "B_LOCAL_TITLE_SECRET",
                "B_EVIDENCE_SECRET",
                "B_NOTE_SECRET",
                "B_BATCH_REJECT_SECRET",
            ],
        )
        _assert_no_secrets(
            queue_b,
            [
                "A_LOCAL_TITLE_SECRET",
                "A_EVIDENCE_SECRET",
                "A_NOTE_SECRET",
                "A_BATCH_CONFIRM_SECRET",
                "A_SECOND_EVIDENCE_SECRET",
                "CROSS_WORKSPACE_EVENT_SECRET",
            ],
        )

        # Exports remain workspace-scoped (edges + nested verification history).
        export_a = (await client.get(f"/api/workspaces/{a_id}/export")).json()
        export_b = (await client.get(f"/api/workspaces/{b_id}/export")).json()
        export_a_dump = json.dumps(export_a, ensure_ascii=False)
        export_b_dump = json.dumps(export_b, ensure_ascii=False)
        assert "A_NOTE_SECRET" in export_a_dump
        assert "A_LOCAL_TITLE_SECRET" in export_a_dump
        assert "B_LOCAL_TITLE_SECRET" not in export_a_dump
        assert "B_NOTE_SECRET" not in export_a_dump
        assert "B_BATCH_REJECT_SECRET" not in export_a_dump
        assert "CROSS_WORKSPACE_EVENT_SECRET" not in export_a_dump
        assert "LEGACY_EVIDENCE_SECRET" not in export_a_dump
        assert "B_LOCAL_TITLE_SECRET" in export_b_dump
        assert "B_NOTE_SECRET" in export_b_dump
        assert "A_LOCAL_TITLE_SECRET" not in export_b_dump
        assert "A_NOTE_SECRET" not in export_b_dump
        assert "A_BATCH_CONFIRM_SECRET" not in export_b_dump
        assert "CROSS_WORKSPACE_EVENT_SECRET" not in export_b_dump
        assert "LEGACY_EVIDENCE_SECRET" not in export_b_dump

        # Global graph remains a merged cross-workspace view of non-demo edges:
        # same node identity, evidence from both workspaces, but no local titles.
        global_default = (await client.get("/api/graph", params={"mode": "global"})).json()
        global_default_edge = next(
            item
            for item in global_default["edges"]
            if edge_a["id"] in set(item.get("edge_ids", [item["id"]]))
        )
        assert set(global_default_edge.get("edge_ids", [])) == {edge_a["id"]}
        assert edge_b["id"] not in set(global_default_edge.get("edge_ids", []))
        global_all = (
            await client.get(
                "/api/graph",
                params={"mode": "global", "include_rejected": "true"},
            )
        ).json()
        # The merged ABOUT edge carries evidence from both workspaces.
        about_edges = [
            item
            for item in global_all["edges"]
            if {edge_a["id"], edge_b["id"]} & set(item.get("edge_ids", [item["id"]]))
        ]
        assert len(about_edges) == 1
        merged_about = about_edges[0]
        assert {edge_a["id"], edge_b["id"]} <= set(merged_about.get("edge_ids", []))
        assert {item["workspace_id"] for item in merged_about["evidence"]} == {a_id, b_id}
        global_dump = json.dumps(global_all, ensure_ascii=False)
        assert "A_LOCAL_TITLE_SECRET" not in global_dump
        assert "B_LOCAL_TITLE_SECRET" not in global_dump
        assert "A_LOCAL_DESC_SECRET" not in global_dump
        assert "B_LOCAL_DESC_SECRET" not in global_dump
        assert "LEGACY_EVIDENCE_SECRET" not in global_dump
        assert legacy_id not in {
            edge_id for item in global_all["edges"] for edge_id in [item["id"], *item.get("edge_ids", [])]
        }

        # Local graphs remain scoped to their own edges.
        graph_a = (
            await client.get(
                "/api/graph",
                params={"mode": "local", "workspace_id": a_id, "include_rejected": "true"},
            )
        ).json()
        graph_b = (
            await client.get(
                "/api/graph",
                params={"mode": "local", "workspace_id": b_id, "include_rejected": "true"},
            )
        ).json()
        assert {edge_a["id"], edge_a2["id"]} <= {
            edge_id for item in graph_a["edges"] for edge_id in item.get("edge_ids", [item["id"]])
        }
        assert edge_b["id"] not in {
            edge_id for item in graph_a["edges"] for edge_id in item.get("edge_ids", [item["id"]])
        }
        assert edge_b["id"] in {
            edge_id for item in graph_b["edges"] for edge_id in item.get("edge_ids", [item["id"]])
        }
        assert edge_a["id"] not in {
            edge_id for item in graph_b["edges"] for edge_id in item.get("edge_ids", [item["id"]])
        }
        assert "B_LOCAL_TITLE_SECRET" not in json.dumps(graph_a, ensure_ascii=False)
        assert "A_LOCAL_TITLE_SECRET" not in json.dumps(graph_b, ensure_ascii=False)
        assert "LEGACY_EVIDENCE_SECRET" not in json.dumps(graph_a, ensure_ascii=False)
        assert "LEGACY_EVIDENCE_SECRET" not in json.dumps(graph_b, ensure_ascii=False)

        # Legacy NULL-workspace edge is invisible to every workspace endpoint.
        for workspace_id in (a_id, b_id):
            legacy_detail = await client.get(f"/api/edges/{legacy_id}", params={"workspace_id": workspace_id})
            legacy_detail_missing = await client.get(
                f"/api/edges/{MISSING_ID}", params={"workspace_id": workspace_id}
            )
            assert legacy_detail.status_code == 404
            assert legacy_detail.json() == legacy_detail_missing.json()
            assert legacy_detail.json() == {"detail": "Связь не найдена"}
            legacy_history = await client.get(
                f"/api/edges/{legacy_id}/review-history", params={"workspace_id": workspace_id}
            )
            legacy_history_missing = await client.get(
                f"/api/edges/{MISSING_ID}/review-history", params={"workspace_id": workspace_id}
            )
            assert legacy_history.status_code == 404
            assert legacy_history.json() == legacy_history_missing.json()
            legacy_patch = await _patch_edge(
                client,
                legacy_id,
                workspace_id,
                status="confirmed",
                note="LEGACY_INTRUDER_SECRET",
            )
            legacy_patch_missing = await _patch_edge(
                client,
                MISSING_ID,
                workspace_id,
                status="confirmed",
                note="LEGACY_INTRUDER_SECRET",
            )
            assert legacy_patch.status_code == 404
            assert legacy_patch.json() == legacy_patch_missing.json()
        legacy_missing_ctx = await client.get(f"/api/edges/{legacy_id}")
        assert legacy_missing_ctx.status_code == 422
        assert legacy_missing_ctx.json() == missing_detail_a.json()
        async with app.state.session_factory() as session:
            legacy_row = await session.get(Edge, legacy_id)
            assert legacy_row is not None and legacy_row.workspace_id is None
            assert legacy_row.verification_status == "unverified"
            assert legacy_row.meta == {"legacy_marker": "LEGACY_META_SECRET"}
            assert (
                await session.scalar(
                    select(func.count())
                    .select_from(EdgeReviewEvent)
                    .where(EdgeReviewEvent.edge_id == legacy_id)
                )
                == 0
            )

        # Demo workspace stays read-only through the workspace-scoped PATCH;
        # reading its detail/history works only with the demo workspace id.
        demo = (await client.post("/api/demo/seed")).json()["workspace"]
        demo_id = demo["id"]
        demo_graph = (
            await client.get("/api/graph", params={"mode": "local", "workspace_id": demo_id})
        ).json()
        demo_edge = demo_graph["edges"][0]
        demo_patch = await _patch_edge(
            client, demo_edge["id"], demo_id, status="confirmed", note="DEMO_MUTATION"
        )
        assert demo_patch.status_code == 409
        demo_patch_from_a = await _patch_edge(
            client, demo_edge["id"], a_id, status="confirmed", note="DEMO_MUTATION"
        )
        assert demo_patch_from_a.status_code == 404
        assert demo_patch_from_a.json() == {"detail": "Связь не найдена"}
        demo_detail = await client.get(f"/api/edges/{demo_edge['id']}", params={"workspace_id": demo_id})
        assert demo_detail.status_code == 200
        assert demo_detail.json()["workspace"]["id"] == demo_id
        demo_cross_detail = await client.get(f"/api/edges/{demo_edge['id']}", params={"workspace_id": a_id})
        assert demo_cross_detail.status_code == 404
        demo_history = await client.get(
            f"/api/edges/{demo_edge['id']}/review-history", params={"workspace_id": demo_id}
        )
        assert demo_history.status_code == 200
        assert demo_history.json()["workspace_id"] == demo_id
        demo_cross_history = await client.get(
            f"/api/edges/{demo_edge['id']}/review-history", params={"workspace_id": a_id}
        )
        assert demo_cross_history.status_code == 404
        assert demo_cross_history.json() == {"detail": "Связь не найдена"}
        async with app.state.session_factory() as session:
            demo_row = await session.get(Edge, demo_edge["id"])
            assert demo_row is not None
            assert demo_row.verification_status == demo_edge["verification_status"]
            assert (
                await session.scalar(
                    select(func.count())
                    .select_from(EdgeReviewEvent)
                    .where(EdgeReviewEvent.edge_id == demo_edge["id"])
                )
                == 0
            )
