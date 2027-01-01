from __future__ import annotations

import asyncio
from typing import Any

from fixtures.fake_ollama import FakeOllama, json_action
from helpers import AUTH, plan, plan_step, run_app, task_decision, write_step


async def _completed_task(h: Any, fake_ollama: FakeOllama) -> tuple[dict[str, Any], str]:
    objective = "Create api-notes.txt containing hello"
    fake_ollama.queue(
        json_action(task_decision(objective, "focus")),
        json_action(
            plan(write_step("write_notes", "api-notes.txt", "hello from api", expect_text="hello"))
        ),
    )
    conversation = await h.create_conversation()
    accepted = await h.post_message(conversation["id"], objective, "api-task-1")
    detail = await h.wait_for_turn(conversation["id"], accepted["turn_id"])
    return conversation, detail["messages"][-1]["delivery"]["task_id"]


async def test_skills_api_lists_builtin_catalog_without_handler_details(make_settings) -> None:
    async with run_app(make_settings()) as h:
        response = await h.client.get("/api/v1/skills", headers=AUTH)
        assert response.status_code == 200
        skills = response.json()
        by_slug = {item["slug"]: item for item in skills}
        assert {
            "fs.create_directory",
            "fs.delete_path",
            "fs.list_directory",
            "fs.read_text",
            "fs.write_text",
        } <= set(by_slug)
        for slug, item in by_slug.items():
            assert item["version"] == "1.0.0"
            assert item["status"] == "enabled"
            assert item["source"] == "builtin"
            assert len(item["manifest_hash"]) == 64
            assert item["input_schema"]["type"] == "object"
            assert item["output_schema"]["type"] == "object"
            assert item["supported_outcomes"]
            assert item["capabilities"]
            assert "handler" not in item
            assert item["description"]
            assert item["name"]
        assert by_slug["fs.delete_path"]["idempotent"] is False
        assert by_slug["fs.delete_path"]["capabilities"] == ["fs.delete"]
        assert by_slug["fs.write_text"]["idempotent"] is True
        assert by_slug["fs.write_text"]["capabilities"] == ["fs.write"]

        one = await h.client.get("/api/v1/skills/fs.write_text", headers=AUTH)
        assert one.status_code == 200
        assert one.json()["slug"] == "fs.write_text"

        app_launch = await h.client.get("/api/v1/skills/windows.launch_app", headers=AUTH)
        assert app_launch.status_code == 200
        assert app_launch.json()["capabilities"] == ["app.launch"]

        # The catalog endpoint is protected like every other API route.
        unauthorized = await h.client.get("/api/v1/skills")
        assert unauthorized.status_code == 401


async def test_task_endpoints_expose_detail_timeline_and_limits(
    make_settings, fake_ollama: FakeOllama
) -> None:
    async with run_app(make_settings()) as h:
        conversation, task_id = await _completed_task(h, fake_ollama)

        listing = await h.client.get(
            f"/api/v1/tasks?conversation_id={conversation['id']}&limit=10", headers=AUTH
        )
        assert listing.status_code == 200
        assert [item["id"] for item in listing.json()] == [task_id]
        other = await h.client.get(
            "/api/v1/tasks?conversation_id=cnv_other", headers=AUTH
        )
        assert other.status_code == 200
        assert other.json() == []
        for bad_limit in (0, 201):
            bad = await h.client.get(f"/api/v1/tasks?limit={bad_limit}", headers=AUTH)
            assert bad.status_code == 422
            assert bad.json()["error"]["code"] == "VALIDATION_ERROR"

        detail_response = await h.client.get(f"/api/v1/tasks/{task_id}", headers=AUTH)
        assert detail_response.status_code == 200
        detail = detail_response.json()
        assert detail["id"] == task_id
        assert detail["status"] == "completed"
        assert detail["objective"] == "Create api-notes.txt containing hello"
        assert detail["mode"] == "focus"
        assert detail["tool_calls_used"] == 1
        assert detail["replans_used"] == 0
        assert detail["model_calls_used"] == 1
        assert detail["completed_at"] is not None
        assert detail["budgets"]["max_replans"] == h.settings.task_max_replans
        assert detail["plan"]["version"] == 1
        assert detail["plan"]["status"] == "completed"
        assert detail["plan"]["steps"][0]["status"] == "verified"
        assert detail["plan"]["steps"][0]["expected_outcome"]["type"] == "file_contains"
        assert detail["approvals"] == []
        assert detail["last_checkpoint_sequence"] > 0

        timeline = await h.client.get(f"/api/v1/tasks/{task_id}/timeline", headers=AUTH)
        assert timeline.status_code == 200
        body = timeline.json()
        assert body["task_id"] == task_id
        events = body["events"]
        seqs = [event["seq"] for event in events]
        assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs)
        assert events[0]["type"] == "task.created"
        types = [event["type"] for event in events]
        assert "task.completed" in types
        # The turn's final assistant message is published with the same task_id
        # and therefore appears after the task's own completion events.
        assert types.index("task.completed") < types.index("assistant.completed")
        assert types[-1] == "assistant.completed"

        # Terminal tasks reject conflicting controls in a structured way.
        for path, code in (
            ("pause", "TASK_NOT_RUNNABLE"),
            ("resume", "TASK_NOT_RESUMABLE"),
            ("retry", "TASK_NOT_RETRYABLE"),
        ):
            response = await h.client.post(f"/api/v1/tasks/{task_id}/{path}", headers=AUTH)
            assert response.status_code == 409, (path, response.text)
            assert response.json()["error"]["code"] == code
        cancel = await h.client.post(f"/api/v1/tasks/{task_id}/cancel", headers=AUTH)
        assert cancel.status_code == 200
        assert cancel.json()["status"] == "completed"

        for method, path in (
            ("get", "/api/v1/tasks/tsk_missing"),
            ("get", "/api/v1/tasks/tsk_missing/timeline"),
            ("post", "/api/v1/tasks/tsk_missing/pause"),
            ("post", "/api/v1/tasks/tsk_missing/resume"),
            ("post", "/api/v1/tasks/tsk_missing/cancel"),
            ("post", "/api/v1/tasks/tsk_missing/retry"),
        ):
            missing = await getattr(h.client, method)(path, headers=AUTH)
            assert missing.status_code == 404, (path, missing.text)
            assert missing.json()["error"]["code"] == "NOT_FOUND"


async def test_approval_endpoints_validate_requests_and_decisions(
    make_settings, fake_ollama: FakeOllama
) -> None:
    async with run_app(make_settings()) as h:
        workspace = h.settings.workspace_path
        (workspace / "old.txt").write_text("keep me", encoding="utf-8")

        empty = await h.client.get("/api/v1/approvals", headers=AUTH)
        assert empty.status_code == 200
        assert empty.json() == []
        bad_status = await h.client.get("/api/v1/approvals?status=bogus", headers=AUTH)
        assert bad_status.status_code == 422
        assert bad_status.json()["error"]["code"] == "VALIDATION_ERROR"
        for bad_limit in (0, 501):
            bad = await h.client.get(f"/api/v1/approvals?limit={bad_limit}", headers=AUTH)
            assert bad.status_code == 422

        missing = await h.client.get("/api/v1/approvals/apr_missing", headers=AUTH)
        assert missing.status_code == 404
        assert missing.json()["error"]["code"] == "NOT_FOUND"
        missing_decision = await h.client.post(
            "/api/v1/approvals/apr_missing/decision",
            headers=AUTH,
            json={"decision": "approved"},
        )
        assert missing_decision.status_code == 404
        assert missing_decision.json()["error"]["code"] == "NOT_FOUND"

        objective = "Delete old.txt from the workspace"
        fake_ollama.queue(
            json_action(task_decision(objective, "focus")),
            json_action(
                plan(
                    plan_step(
                        "delete_old",
                        "fs.delete_path",
                        {"path": "old.txt"},
                        {"type": "path_missing", "path": "old.txt"},
                        title="Delete old.txt",
                    )
                )
            ),
        )
        conversation = await h.create_conversation()
        accepted = await h.post_message(conversation["id"], objective, "api-approval-1")
        detail = await h.wait_for_turn(conversation["id"], accepted["turn_id"])
        task_id = detail["messages"][-1]["delivery"]["task_id"]

        pending = await h.client.get(
            f"/api/v1/approvals?task_id={task_id}&status=pending", headers=AUTH
        )
        assert pending.status_code == 200
        approvals = pending.json()
        assert len(approvals) == 1
        approval = approvals[0]
        assert approval["status"] == "pending"
        assert approval["risk"] == "R3"
        assert approval["capability"] == "fs.delete"
        assert approval["request"]["title"] == "Delete old.txt"
        assert approval["request"]["arguments"] == {"path": "old.txt"}
        assert len(approval["action_hash"]) == 64
        assert (
            await h.client.get(f"/api/v1/approvals?task_id={task_id}&status=approved", headers=AUTH)
        ).json() == []
        fetched = await h.client.get(f"/api/v1/approvals/{approval['id']}", headers=AUTH)
        assert fetched.status_code == 200
        assert fetched.json() == approval

        # Invalid decision payloads are rejected before any state changes.
        for payload in ({}, {"decision": "maybe"}, {"decision": "APPROVED"}, {"decision": 1}):
            bad = await h.client.post(
                f"/api/v1/approvals/{approval['id']}/decision",
                headers=AUTH,
                json=payload,
            )
            assert bad.status_code == 422, (payload, bad.text)
            assert bad.json()["error"]["code"] == "VALIDATION_ERROR"
        still_pending = await h.client.get(f"/api/v1/approvals/{approval['id']}", headers=AUTH)
        assert still_pending.json()["status"] == "pending"
        assert (workspace / "old.txt").exists()
        assert detail["messages"][-1]["delivery"]["task_status"] == "awaiting_approval"
        assert detail["messages"][-1]["delivery"]["task_final"] is False

        decided = await h.client.post(
            f"/api/v1/approvals/{approval['id']}/decision",
            headers=AUTH,
            json={"decision": "approved"},
        )
        assert decided.status_code == 200, decided.text
        body = decided.json()
        assert body["approval"]["status"] == "approved"
        assert body["approval"]["decided_by"] == "local-user"
        assert body["approval"]["decision_channel"] == "ui"
        assert body["approval"]["decided_at"] is not None
        assert body["task"]["id"] == task_id

        deadline = asyncio.get_running_loop().time() + 5.0
        status = None
        while asyncio.get_running_loop().time() < deadline:
            response = await h.client.get(f"/api/v1/tasks/{task_id}", headers=AUTH)
            status = response.json()["status"]
            if status == "completed":
                break
            await asyncio.sleep(0.02)
        assert status == "completed"
        assert not (workspace / "old.txt").exists()
        task_detail = (await h.client.get(f"/api/v1/tasks/{task_id}", headers=AUTH)).json()
        assert len(task_detail["approvals"]) == 1
        assert task_detail["approvals"][0]["status"] == "approved"
        assert task_detail["plan"]["steps"][0]["status"] == "verified"

        # Terminal approvals cannot be decided again.
        again = await h.client.post(
            f"/api/v1/approvals/{approval['id']}/decision",
            headers=AUTH,
            json={"decision": "rejected"},
        )
        assert again.status_code == 409
        assert again.json()["error"]["code"] == "APPROVAL_ALREADY_DECIDED"


async def test_audit_api_returns_ordered_records_and_detects_tampering(
    make_settings, fake_ollama: FakeOllama
) -> None:
    async with run_app(make_settings()) as h:
        _, task_id = await _completed_task(h, fake_ollama)

        response = await h.client.get("/api/v1/audit?limit=500", headers=AUTH)
        assert response.status_code == 200
        records = response.json()
        assert len(records) >= 7
        ids = [record["id"] for record in records]
        assert ids == sorted(ids) and len(set(ids)) == len(ids)
        actions = [record["action"] for record in records]
        for expected in (
            "task.created",
            "plan.created",
            "policy.evaluated",
            "tool_call.started",
            "tool_call.executed",
            "verification.passed",
            "task.completed",
        ):
            assert expected in actions
        assert all(record["details"] is not None for record in records)
        completed_record = next(r for r in records if r["action"] == "task.completed")
        assert completed_record["task_id"] == task_id
        assert completed_record["details"]["tool_calls_used"] == 1
        # The chain links every record to its predecessor.
        assert records[0]["prev_hash"] == "0" * 64
        for previous, current in zip(records, records[1:]):
            assert current["prev_hash"] == previous["record_hash"]
        assert records[-1]["prev_hash"] == records[-2]["record_hash"]

        window = await h.client.get("/api/v1/audit?limit=5", headers=AUTH)
        assert window.status_code == 200
        tail = window.json()
        assert len(tail) == 5
        assert [record["id"] for record in tail] == ids[-5:]
        for bad_limit in (0, 501):
            bad = await h.client.get(f"/api/v1/audit?limit={bad_limit}", headers=AUTH)
            assert bad.status_code == 422
            assert bad.json()["error"]["code"] == "VALIDATION_ERROR"

        verify = await h.client.get("/api/v1/audit/verify", headers=AUTH)
        assert verify.status_code == 200
        verified = verify.json()
        assert verified["ok"] is True
        assert verified["records"] == len(records)
        assert verified["head"] == records[-1]["record_hash"]
        assert verified["broken_at"] is None
        assert verified["reason"] is None

        # Directly tampering with a stored row breaks the chain visibly.
        target = records[2]
        await h.app.state.services.db.execute(
            "UPDATE audit_log SET details_json = ? WHERE id = ?",
            ('{"tampered": true}', target["id"]),
        )
        broken = await h.client.get("/api/v1/audit/verify", headers=AUTH)
        assert broken.status_code == 200
        broken_body = broken.json()
        assert broken_body["ok"] is False
        assert broken_body["broken_at"] == target["id"]
        assert broken_body["reason"] == "record_hash"
        assert broken_body["records"] == len(records)
