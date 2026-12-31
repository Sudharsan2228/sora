from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from fixtures.fake_ollama import FakeOllama, error_action, json_action, raw_action
from helpers import AUTH, plan, plan_step, run_app, task_decision, write_step

from sora.engines.execution.errors import TransientSkillError
from sora.engines.skills.manifest import SkillContext, SkillManifest


def _custom_manifest(
    slug: str,
    *,
    capabilities: list[str],
    outcomes: list[str] | None = None,
    idempotent: bool = True,
    timeout_seconds: float = 10.0,
) -> SkillManifest:
    return SkillManifest(
        slug=slug,
        version="1.0.0",
        name="Test capability",
        description="Test-only generic skill used to inject failures and timing.",
        capabilities=capabilities,
        input_schema={
            "type": "object",
            "properties": {"path": {"type": "string", "minLength": 1}},
            "required": ["path"],
            "additionalProperties": False,
        },
        output_schema={"type": "object"},
        supported_outcomes=outcomes or ["path_exists"],
        idempotent=idempotent,
        timeout_seconds=timeout_seconds,
        handler="test.handler",
    )


async def _wait_for_task(
    h: Any, task_id: str, statuses: set[str], *, timeout: float = 5.0
) -> dict[str, Any]:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    body: dict[str, Any] | None = None
    while loop.time() < deadline:
        response = await h.client.get(f"/api/v1/tasks/{task_id}", headers=AUTH)
        assert response.status_code == 200
        body = response.json()
        if body["status"] in statuses:
            return body
        await asyncio.sleep(0.02)
    raise AssertionError(f"Task {task_id} did not reach {statuses}; last={body}")


async def _wait_for_final_message(
    h: Any, conversation_id: str, *, timeout: float = 5.0
) -> dict[str, Any]:
    """Wait for the background final task message (task_final: true).

    A task reaches its terminal status a moment before the orchestrator
    appends and publishes the final assistant message, so tests that inspect
    the transcript must wait for the message itself, not only the task row.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    messages: list[dict[str, Any]] = []
    while loop.time() < deadline:
        response = await h.client.get(
            f"/api/v1/conversations/{conversation_id}", headers=AUTH
        )
        assert response.status_code == 200
        messages = response.json()["messages"]
        finals = [
            message
            for message in messages
            if message["role"] == "assistant"
            and (message.get("delivery") or {}).get("task_final") is True
        ]
        if finals:
            return finals[-1]
        await asyncio.sleep(0.02)
    raise AssertionError(
        f"No final task message arrived; last={messages[-1] if messages else None}"
    )


async def _wait_for_presence(h: Any, state: str, *, timeout: float = 5.0) -> dict[str, Any]:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    snapshot: dict[str, Any] = {}
    while loop.time() < deadline:
        snapshot = h.app.state.services.presence.snapshot()
        if snapshot["state"] == state:
            return snapshot
        await asyncio.sleep(0.01)
    raise AssertionError(f"Presence never reached {state}; last={snapshot}")


async def _audit_actions(h: Any) -> list[str]:
    response = await h.client.get("/api/v1/audit?limit=500", headers=AUTH)
    assert response.status_code == 200
    return [record["action"] for record in response.json()]


async def _assert_audit_ok(h: Any) -> dict[str, Any]:
    response = await h.client.get("/api/v1/audit/verify", headers=AUTH)
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True, body
    return body


async def _start_delete_task(
    h: Any, fake_ollama: FakeOllama, *, filename: str = "notes.txt"
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], str, dict[str, Any]]:
    objective = f"Delete {filename} from the workspace"
    fake_ollama.queue(
        json_action(task_decision(objective, "focus")),
        json_action(
            plan(
                plan_step(
                    "delete_notes",
                    "fs.delete_path",
                    {"path": filename},
                    {"type": "path_missing", "path": filename},
                    title=f"Delete {filename}",
                )
            )
        ),
    )
    conversation = await h.create_conversation()
    accepted = await h.post_message(conversation["id"], objective, "delete-1")
    detail = await h.wait_for_turn(conversation["id"], accepted["turn_id"])
    assistant = detail["messages"][-1]
    task_id = assistant["delivery"]["task_id"]
    approvals = (
        await h.client.get(
            f"/api/v1/approvals?task_id={task_id}&status=pending", headers=AUTH
        )
    ).json()
    assert len(approvals) == 1
    return conversation, detail, assistant, task_id, approvals[0]


# --------------------------------------------------------------------------- #
# Successful execution, DAG ordering and evidence
# --------------------------------------------------------------------------- #


async def test_dependent_steps_run_in_order_and_are_verified(
    make_settings, fake_ollama: FakeOllama
) -> None:
    objective = "Create a docs folder and verify a readme inside it"
    fake_ollama.queue(
        json_action(task_decision(objective, "focus")),
        json_action(
            plan(
                plan_step(
                    "make_docs",
                    "fs.create_directory",
                    {"path": "docs"},
                    {"type": "directory_listed", "path": "docs"},
                    title="Create docs folder",
                ),
                write_step(
                    "write_readme",
                    "docs/readme.txt",
                    "SORA Phase 2 verified this file.",
                    expect_text="verified this file",
                    title="Write readme",
                    depends_on=["make_docs"],
                ),
                plan_step(
                    "read_back",
                    "fs.read_text",
                    {"path": "docs/readme.txt"},
                    {"type": "path_exists", "path": "docs/readme.txt"},
                    title="Read readme back",
                    depends_on=["write_readme"],
                ),
            )
        ),
    )
    async with run_app(make_settings()) as h:
        conversation = await h.create_conversation()
        accepted = await h.post_message(conversation["id"], objective, "dag-1")
        detail = await h.wait_for_turn(conversation["id"], accepted["turn_id"])
        assistant = detail["messages"][-1]
        delivery = assistant["delivery"]
        task_id = delivery["task_id"]
        assert delivery["task_status"] == "completed"
        assert delivery["task_final"] is True

        workspace = h.settings.workspace_path
        assert (workspace / "docs" / "readme.txt").read_text(encoding="utf-8") == (
            "SORA Phase 2 verified this file."
        )

        task = await _wait_for_task(h, task_id, {"completed"})
        assert task["tool_calls_used"] == 3
        assert task["replans_used"] == 0
        assert task["model_calls_used"] == 1
        plan_body = task["plan"]
        assert plan_body["version"] == 1
        assert [step["status"] for step in plan_body["steps"]] == [
            "verified",
            "verified",
            "verified",
        ]
        assert plan_body["steps"][1]["depends_on"] == ["make_docs"]
        assert plan_body["steps"][2]["depends_on"] == ["write_readme"]

        timeline = await h.client.get(f"/api/v1/tasks/{task_id}/timeline", headers=AUTH)
        assert timeline.status_code == 200
        events = timeline.json()["events"]
        completed_keys = [
            event["payload"]["step_key"]
            for event in events
            if event["type"] == "step.completed"
        ]
        assert completed_keys == ["make_docs", "write_readme", "read_back"]
        verified_keys = [
            event["payload"]["step_key"]
            for event in events
            if event["type"] == "verification.completed"
            and event["payload"]["verdict"] == "verified"
        ]
        assert verified_keys == ["make_docs", "write_readme", "read_back"]
        # Each side effect is bracketed by checkpoints on both sides.
        checkpoints = await h.app.state.services.tasks.list_checkpoints(task_id)
        reasons = [checkpoint["reason"] for checkpoint in checkpoints]
        assert reasons.count("before_side_effect") == 3
        assert reasons.count("after_side_effect") == 3
        assert reasons.index("before_side_effect") < reasons.index("after_side_effect")
        assert reasons[-1] == "task_completed"

        # Task-scoped events carry task_id in the event envelope.
        replayed = await h.app.state.services.events.replay(0)
        task_events = [event for event in replayed if event.task_id == task_id]
        assert task_events
        assert all(event.to_dict()["task_id"] == task_id for event in task_events)

        # Independent evidence: observations and verifications were persisted.
        steps = plan_body["steps"]
        for step in steps:
            observations = await h.app.state.services.tasks.list_observations(step["id"])
            assert len(observations) == 1
            assert observations[0]["source"] == "perception.filesystem"
            assert len(observations[0]["payload_hash"]) == 64
            verifications = await h.app.state.services.tasks.list_verifications(step["id"])
            assert len(verifications) == 1
            assert verifications[0]["verdict"] == "verified"
            assert verifications[0]["verifier"] == "deterministic.outcome_matcher"

        actions = await _audit_actions(h)
        for expected in (
            "task.created",
            "plan.created",
            "policy.evaluated",
            "tool_call.started",
            "tool_call.executed",
            "verification.passed",
            "task.completed",
        ):
            assert expected in actions, (expected, actions)
        assert "policy.denied" not in actions
        await _assert_audit_ok(h)


# --------------------------------------------------------------------------- #
# Model output is only a proposal
# --------------------------------------------------------------------------- #


async def test_invalid_plan_is_rejected_then_corrected_within_replan_budget(
    make_settings, fake_ollama: FakeOllama
) -> None:
    objective = "Write hello.txt with a greeting"
    fake_ollama.queue(
        json_action(task_decision(objective, "focus")),
        json_action(
            plan(
                plan_step(
                    "launch_browser",
                    "app.launch",
                    {"name": "chrome"},
                    {"type": "path_exists", "path": "hello.txt"},
                )
            )
        ),
        json_action(plan(write_step("write_hello", "hello.txt", "hello there", expect_text="hello"))),
    )
    async with run_app(make_settings()) as h:
        conversation = await h.create_conversation()
        accepted = await h.post_message(conversation["id"], objective, "reject-1")
        detail = await h.wait_for_turn(conversation["id"], accepted["turn_id"])
        assistant = detail["messages"][-1]
        task_id = assistant["delivery"]["task_id"]
        assert assistant["delivery"]["task_status"] == "completed"

        task = await _wait_for_task(h, task_id, {"completed"})
        assert task["replans_used"] == 1
        assert task["model_calls_used"] == 2
        assert task["plan"]["version"] == 1  # rejected drafts are never persisted
        assert len(await h.app.state.services.tasks.list_plans(task_id)) == 1
        assert (h.settings.workspace_path / "hello.txt").read_text(encoding="utf-8") == "hello there"

        # The second planner request received feedback about the rejected draft.
        assert len(fake_ollama.requests) == 3
        planner_request = fake_ollama.requests[2]["payload"]
        assert "PLAN_UNKNOWN_SKILL" in planner_request["messages"][-1]["content"]
        assert "app.launch" in planner_request["messages"][-1]["content"]

        actions = await _audit_actions(h)
        assert "plan.rejected" in actions
        assert actions.index("plan.rejected") < actions.index("plan.created")
        timeline = await h.client.get(f"/api/v1/tasks/{task_id}/timeline", headers=AUTH)
        types = [event["type"] for event in timeline.json()["events"]]
        assert "plan.rejected" in types
        assert types.count("planning.started") == 1
        rejected = next(event for event in timeline.json()["events"] if event["type"] == "plan.rejected")
        assert rejected["payload"]["reason"]["code"] == "PLAN_UNKNOWN_SKILL"
        await _assert_audit_ok(h)


async def test_unparseable_planner_output_fails_within_budget(
    make_settings, fake_ollama: FakeOllama
) -> None:
    objective = "Do something the planner cannot format"
    fake_ollama.queue(
        json_action(task_decision(objective, "focus")),
        raw_action("I think you should create a file, but this is not JSON."),
        raw_action("Still not JSON."),
        raw_action("A third non-JSON answer."),
        raw_action("And a fourth."),
    )
    async with run_app(make_settings(task_max_replans=1)) as h:
        conversation = await h.create_conversation()
        accepted = await h.post_message(conversation["id"], objective, "bad-plan-1")
        detail = await h.wait_for_turn(conversation["id"], accepted["turn_id"])
        assistant = detail["messages"][-1]
        task_id = assistant["delivery"]["task_id"]
        assert assistant["delivery"]["task_status"] == "failed"
        assert "PLAN_UNPARSEABLE" in assistant["content"]

        task = await _wait_for_task(h, task_id, {"failed"})
        assert task["error_code"] == "PLAN_UNPARSEABLE"
        assert task["replans_used"] == 1
        assert task["tool_calls_used"] == 0
        assert task["model_calls_used"] == 4
        # Turn decision + two planner attempts, each with one structured repair.
        assert len(fake_ollama.requests) == 5
        assert await h.app.state.services.tasks.list_plans(task_id) == []
        assert await h.app.state.services.tasks.list_tool_calls(task_id=task_id) == []
        actions = await _audit_actions(h)
        assert actions.count("plan.rejected") == 2
        await _assert_audit_ok(h)


async def test_planner_clarification_blocks_without_side_effects(
    make_settings, fake_ollama: FakeOllama
) -> None:
    objective = "Write the report"
    question = "Which file name and content should the report have?"
    fake_ollama.queue(
        json_action(task_decision(objective, "focus")),
        json_action({"rationale": "missing detail", "clarification_question": question, "steps": []}),
    )
    async with run_app(make_settings()) as h:
        conversation = await h.create_conversation()
        accepted = await h.post_message(conversation["id"], objective, "clarify-1")
        detail = await h.wait_for_turn(conversation["id"], accepted["turn_id"])
        assistant = detail["messages"][-1]
        task_id = assistant["delivery"]["task_id"]
        assert assistant["delivery"]["task_status"] == "blocked"
        assert question in assistant["content"]

        task = await _wait_for_task(h, task_id, {"blocked"})
        assert task["error_code"] == "CLARIFICATION_REQUIRED"
        assert task["tool_calls_used"] == 0
        assert task["replans_used"] == 0
        assert list(h.settings.workspace_path.iterdir()) == []
        assert await h.app.state.services.tasks.list_approvals(task_id=task_id) == []
        actions = await _audit_actions(h)
        assert "task.clarification_requested" in actions
        assert "tool_call.started" not in actions
        await _assert_audit_ok(h)


# --------------------------------------------------------------------------- #
# Retries, replans and budgets
# --------------------------------------------------------------------------- #


async def test_transient_failure_retries_and_then_verifies(
    make_settings, fake_ollama: FakeOllama
) -> None:
    objective = "Write flaky.txt"
    calls = 0

    async def flaky_handler(args: dict[str, Any], ctx: SkillContext) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise TransientSkillError("FLAKY_IO", "Simulated transient failure.")
        (ctx.workspace_root / args["path"]).write_text("completed on retry", encoding="utf-8")
        return {"ok": True}

    manifest = _custom_manifest("test.flaky_write", capabilities=["fs.write"])
    fake_ollama.queue(
        json_action(task_decision(objective, "focus")),
        json_action(
            plan(
                plan_step(
                    "flaky",
                    "test.flaky_write",
                    {"path": "flaky.txt"},
                    {"type": "path_exists", "path": "flaky.txt"},
                    title="Write flaky file",
                )
            )
        ),
    )
    async with run_app(make_settings(task_retry_backoff_seconds=0.0)) as h:
        await h.app.state.services.skills.register(manifest, flaky_handler)
        conversation = await h.create_conversation()
        accepted = await h.post_message(conversation["id"], objective, "flaky-1")
        detail = await h.wait_for_turn(conversation["id"], accepted["turn_id"])
        assistant = detail["messages"][-1]
        task_id = assistant["delivery"]["task_id"]
        assert assistant["delivery"]["task_status"] == "completed"

        task = await _wait_for_task(h, task_id, {"completed"})
        assert calls == 2
        assert task["tool_calls_used"] == 2
        assert task["replans_used"] == 0
        assert task["plan"]["version"] == 1
        step = task["plan"]["steps"][0]
        assert step["status"] == "verified"
        assert step["attempt_count"] == 2
        assert (h.settings.workspace_path / "flaky.txt").read_text(encoding="utf-8") == "completed on retry"
        tool_calls = await h.app.state.services.tasks.list_tool_calls(step_id=step["id"])
        assert [call["status"] for call in tool_calls] == ["failed", "executed"]
        assert "Flaky" not in "".join(step.get("last_error") or {})
        verifications = await h.app.state.services.tasks.list_verifications(step["id"])
        assert [json.loads(item["evidence_json"])["verdict"] if False else item["verdict"] for item in verifications] == ["verified"]
        actions = await _audit_actions(h)
        assert "tool_call.failed" in actions
        assert "step.retry_scheduled" in actions
        timeline = await h.client.get(f"/api/v1/tasks/{task_id}/timeline", headers=AUTH)
        types = [event["type"] for event in timeline.json()["events"]]
        assert "step.retry_scheduled" in types
        assert types.count("verification.completed") == 1
        await _assert_audit_ok(h)


async def test_verification_failure_replans_with_feedback_and_recovers(
    make_settings, fake_ollama: FakeOllama
) -> None:
    objective = "Write token.txt containing EXPECTED_TOKEN"
    fake_ollama.queue(
        json_action(task_decision(objective, "focus")),
        json_action(
            plan(write_step("write_token", "token.txt", "wrong content", expect_text="EXPECTED_TOKEN"))
        ),
        json_action(
            plan(write_step("write_token_fixed", "token.txt", "now EXPECTED_TOKEN", expect_text="EXPECTED_TOKEN"))
        ),
    )
    async with run_app(make_settings()) as h:
        conversation = await h.create_conversation()
        accepted = await h.post_message(conversation["id"], objective, "replan-1")
        detail = await h.wait_for_turn(conversation["id"], accepted["turn_id"])
        assistant = detail["messages"][-1]
        task_id = assistant["delivery"]["task_id"]
        assert assistant["delivery"]["task_status"] == "completed"
        assert "Done." in assistant["content"]

        task = await _wait_for_task(h, task_id, {"completed"})
        assert task["replans_used"] == 1
        assert task["tool_calls_used"] == 2
        assert task["model_calls_used"] == 2
        plans = await h.app.state.services.tasks.list_plans(task_id)
        assert [item.version for item in plans] == [1, 2]
        assert plans[0].status == "superseded"
        assert plans[1].status == "completed"
        assert plans[1].supersedes_plan_id == plans[0].id
        assert (h.settings.workspace_path / "token.txt").read_text(encoding="utf-8") == "now EXPECTED_TOKEN"

        # The replan request carried the failed verification evidence.
        assert len(fake_ollama.requests) == 3
        feedback_text = fake_ollama.requests[2]["payload"]["messages"][-1]["content"]
        assert "verification_mismatch" in feedback_text
        assert "VERIFICATION_FAILED" in feedback_text
        assert "write_token" in feedback_text

        actions = await _audit_actions(h)
        assert "verification.failed" in actions
        assert "step.replan_requested" in actions
        assert actions.count("plan.created") == 2
        timeline = await h.client.get(f"/api/v1/tasks/{task_id}/timeline", headers=AUTH)
        events = timeline.json()["events"]
        verdicts = [
            event["payload"]["verdict"]
            for event in events
            if event["type"] == "verification.completed"
        ]
        assert verdicts == ["failed", "verified"]
        assert [event["payload"]["version"] for event in events if event["type"] == "plan.created"] == [1, 2]
        await _assert_audit_ok(h)


async def test_persistent_verification_failure_blocks_when_replan_budget_is_exhausted(
    make_settings, fake_ollama: FakeOllama
) -> None:
    objective = "Write token.txt containing EXPECTED_TOKEN"
    wrong = plan(write_step("write_token", "token.txt", "still wrong", expect_text="EXPECTED_TOKEN"))
    fake_ollama.queue(
        json_action(task_decision(objective, "focus")),
        json_action(wrong),
        json_action(wrong),
    )
    async with run_app(make_settings(task_max_replans=1)) as h:
        conversation = await h.create_conversation()
        accepted = await h.post_message(conversation["id"], objective, "replan-exhaust-1")
        detail = await h.wait_for_turn(conversation["id"], accepted["turn_id"])
        assistant = detail["messages"][-1]
        task_id = assistant["delivery"]["task_id"]
        assert assistant["delivery"]["task_status"] == "blocked"
        assert "REPLAN_BUDGET_EXHAUSTED" in assistant["content"]
        assert "No further action was taken." in assistant["content"]

        task = await _wait_for_task(h, task_id, {"blocked"})
        assert task["replans_used"] == 1
        assert task["tool_calls_used"] == 2
        assert task["model_calls_used"] == 2
        assert task["error_code"] == "REPLAN_BUDGET_EXHAUSTED"
        assert len(await h.app.state.services.tasks.list_plans(task_id)) == 2
        assert len(fake_ollama.requests) == 3  # no planner call after the budget is spent
        assert (h.settings.workspace_path / "token.txt").read_text(encoding="utf-8") == "still wrong"
        actions = await _audit_actions(h)
        assert "step.replan_requested" in actions
        assert "task.blocked" in actions
        await _assert_audit_ok(h)


async def test_tool_call_budget_blocks_before_second_side_effect(
    make_settings, fake_ollama: FakeOllama
) -> None:
    objective = "Create a folder and a file"
    fake_ollama.queue(
        json_action(task_decision(objective, "focus")),
        json_action(
            plan(
                plan_step(
                    "make_dir",
                    "fs.create_directory",
                    {"path": "budget"},
                    {"type": "directory_listed", "path": "budget"},
                ),
                write_step("write_file", "budget/file.txt", "x", depends_on=["make_dir"]),
            )
        ),
    )
    async with run_app(make_settings(task_max_tool_calls=1)) as h:
        conversation = await h.create_conversation()
        accepted = await h.post_message(conversation["id"], objective, "budget-tool-1")
        detail = await h.wait_for_turn(conversation["id"], accepted["turn_id"])
        assistant = detail["messages"][-1]
        task_id = assistant["delivery"]["task_id"]
        assert assistant["delivery"]["task_status"] == "blocked"
        assert "TOOL_CALL_BUDGET_EXHAUSTED" in assistant["content"]

        task = await _wait_for_task(h, task_id, {"blocked"})
        assert task["error_code"] == "TOOL_CALL_BUDGET_EXHAUSTED"
        assert task["tool_calls_used"] == 1
        statuses = [step["status"] for step in task["plan"]["steps"]]
        assert statuses == ["verified", "blocked"]
        assert (h.settings.workspace_path / "budget").is_dir()
        assert not (h.settings.workspace_path / "budget" / "file.txt").exists()
        assert len(await h.app.state.services.tasks.list_tool_calls(task_id=task_id)) == 1
        await _assert_audit_ok(h)


async def test_model_call_budget_blocks_before_extra_planner_request(
    make_settings, fake_ollama: FakeOllama
) -> None:
    objective = "Write token.txt containing EXPECTED_TOKEN"
    fake_ollama.queue(
        json_action(task_decision(objective, "focus")),
        json_action(plan(write_step("write_token", "token.txt", "nope", expect_text="EXPECTED_TOKEN"))),
    )
    async with run_app(make_settings(task_max_model_calls=1)) as h:
        conversation = await h.create_conversation()
        accepted = await h.post_message(conversation["id"], objective, "budget-model-1")
        detail = await h.wait_for_turn(conversation["id"], accepted["turn_id"])
        assistant = detail["messages"][-1]
        task_id = assistant["delivery"]["task_id"]
        assert assistant["delivery"]["task_status"] == "blocked"
        assert "MODEL_CALL_BUDGET_EXHAUSTED" in assistant["content"]

        task = await _wait_for_task(h, task_id, {"blocked"})
        assert task["error_code"] == "MODEL_CALL_BUDGET_EXHAUSTED"
        assert task["model_calls_used"] == 1
        assert task["tool_calls_used"] == 1
        assert len(fake_ollama.requests) == 2  # turn decision + the single allowed planner call
        await _assert_audit_ok(h)


# --------------------------------------------------------------------------- #
# Security: default deny and approvals bound to the exact action
# --------------------------------------------------------------------------- #


async def test_path_escape_is_denied_before_any_tool_call(
    make_settings, fake_ollama: FakeOllama
) -> None:
    objective = "Write outside the workspace"
    fake_ollama.queue(
        json_action(task_decision(objective, "focus")),
        json_action(
            plan(
                write_step(
                    "escape",
                    "../escape.txt",
                    "should never be written",
                    expect_exists=True,
                )
            )
        ),
    )
    async with run_app(make_settings()) as h:
        conversation = await h.create_conversation()
        accepted = await h.post_message(conversation["id"], objective, "escape-1")
        detail = await h.wait_for_turn(conversation["id"], accepted["turn_id"])
        assistant = detail["messages"][-1]
        task_id = assistant["delivery"]["task_id"]
        assert assistant["delivery"]["task_status"] == "blocked"
        assert "PATH_TRAVERSAL" in assistant["content"]

        task = await _wait_for_task(h, task_id, {"blocked"})
        assert task["error_code"] == "PATH_TRAVERSAL"
        assert task["tool_calls_used"] == 0
        assert task["plan"]["steps"][0]["status"] == "blocked"
        assert not (h.settings.workspace_path.parent / "escape.txt").exists()
        assert not (h.settings.workspace_path / "escape.txt").exists()
        assert await h.app.state.services.tasks.list_tool_calls(task_id=task_id) == []
        actions = await _audit_actions(h)
        assert "policy.denied" in actions
        assert "tool_call.started" not in actions
        timeline = await h.client.get(f"/api/v1/tasks/{task_id}/timeline", headers=AUTH)
        types = [event["type"] for event in timeline.json()["events"]]
        assert "security.denied" in types
        assert "tool_call.started" not in types
        await _assert_audit_ok(h)


async def test_disabled_network_capability_is_default_denied(
    make_settings, fake_ollama: FakeOllama
) -> None:
    objective = "Send data to an external service"
    handler_calls = 0

    async def network_handler(args: dict[str, Any], ctx: SkillContext) -> dict[str, Any]:
        nonlocal handler_calls
        handler_calls += 1
        return {"ok": True}

    manifest = _custom_manifest("test.network_probe", capabilities=["network.outbound"])
    fake_ollama.queue(
        json_action(task_decision(objective, "focus")),
        json_action(
            plan(
                plan_step(
                    "probe",
                    "test.network_probe",
                    {"path": "anything"},
                    {"type": "path_exists", "path": "anything"},
                )
            )
        ),
    )
    async with run_app(make_settings()) as h:
        await h.app.state.services.skills.register(manifest, network_handler)
        conversation = await h.create_conversation()
        accepted = await h.post_message(conversation["id"], objective, "network-1")
        detail = await h.wait_for_turn(conversation["id"], accepted["turn_id"])
        assistant = detail["messages"][-1]
        task_id = assistant["delivery"]["task_id"]
        assert assistant["delivery"]["task_status"] == "blocked"
        assert "CAPABILITY_DENIED" in assistant["content"]

        task = await _wait_for_task(h, task_id, {"blocked"})
        assert task["error_code"] == "CAPABILITY_DENIED"
        assert task["tool_calls_used"] == 0
        assert handler_calls == 0
        assert await h.app.state.services.tasks.list_approvals(task_id=task_id) == []
        actions = await _audit_actions(h)
        assert "policy.denied" in actions
        assert "tool_call.started" not in actions
        await _assert_audit_ok(h)


async def test_destructive_action_waits_for_approval_and_executes_after_approval(
    make_settings, fake_ollama: FakeOllama
) -> None:
    async with run_app(make_settings()) as h:
        workspace = h.settings.workspace_path
        (workspace / "notes.txt").write_text("important notes", encoding="utf-8")

        conversation, _, assistant, task_id, approval = await _start_delete_task(h, fake_ollama)
        assert assistant["delivery"]["task_status"] == "awaiting_approval"
        assert assistant["delivery"]["task_final"] is False
        assert "approval" in assistant["content"].lower()

        # Nothing was executed while waiting.
        assert (workspace / "notes.txt").exists()
        assert approval["status"] == "pending"
        assert approval["risk"] == "R3"
        assert approval["capability"] == "fs.delete"
        assert len(approval["action_hash"]) == 64
        assert approval["request"]["arguments"] == {"path": "notes.txt"}
        assert approval["expires_at"] > approval["created_at"]
        pending_task = await _wait_for_task(h, task_id, {"awaiting_approval"})
        assert pending_task["tool_calls_used"] == 0
        assert pending_task["plan"]["steps"][0]["status"] == "awaiting_approval"
        assert await h.app.state.services.tasks.list_tool_calls(task_id=task_id) == []

        presence = h.app.state.services.presence.snapshot()
        assert presence["state"] == "approval_required"
        assert presence["detail"]["approval"]["id"] == approval["id"]
        assert presence["detail"]["approval"]["risk"] == "R3"
        assert presence["detail"]["approval"]["title"] == "Delete notes.txt"
        assert presence["detail"]["task"]["progress"] == {"completed": 0, "total": 1}

        # A resume cannot bypass the approval gate.
        premature = await h.client.post(f"/api/v1/tasks/{task_id}/resume", headers=AUTH)
        assert premature.status_code == 409
        assert premature.json()["error"]["code"] == "APPROVAL_REQUIRED"
        assert (workspace / "notes.txt").exists()

        decided = await h.client.post(
            f"/api/v1/approvals/{approval['id']}/decision",
            headers=AUTH,
            json={"decision": "approved"},
        )
        assert decided.status_code == 200, decided.text
        decided_body = decided.json()
        assert decided_body["approval"]["status"] == "approved"
        assert decided_body["approval"]["decided_by"] == "local-user"
        assert decided_body["approval"]["decision_channel"] == "ui"

        final = await _wait_for_task(h, task_id, {"completed"})
        assert final["tool_calls_used"] == 1
        assert final["plan"]["steps"][0]["status"] == "verified"
        assert not (workspace / "notes.txt").exists()
        trashed = list((workspace / ".sora" / "trash").glob("*/notes.txt"))
        assert len(trashed) == 1
        assert trashed[0].read_text(encoding="utf-8") == "important notes"

        await _wait_for_final_message(h, conversation["id"])
        conversation_detail = (
            await h.client.get(f"/api/v1/conversations/{conversation['id']}", headers=AUTH)
        ).json()
        task_messages = [
            message
            for message in conversation_detail["messages"]
            if message["role"] == "assistant" and message["turn_id"] == conversation_detail["messages"][-1]["turn_id"]
        ]
        assert len(task_messages) == 2
        assert task_messages[0]["delivery"]["task_final"] is False
        final_message = task_messages[-1]
        assert final_message["delivery"]["task_final"] is True
        assert final_message["delivery"]["task_status"] == "completed"
        assert "Done." in final_message["content"]

        await _wait_for_presence(h, "completed")

        # The approval cannot be decided twice.
        again = await h.client.post(
            f"/api/v1/approvals/{approval['id']}/decision",
            headers=AUTH,
            json={"decision": "approved"},
        )
        assert again.status_code == 409
        assert again.json()["error"]["code"] == "APPROVAL_ALREADY_DECIDED"

        timeline = await h.client.get(f"/api/v1/tasks/{task_id}/timeline", headers=AUTH)
        events = timeline.json()["events"]
        types = [event["type"] for event in events]
        for expected in (
            "approval.requested",
            "approval.decided",
            "tool_call.started",
            "tool_call.completed",
            "verification.completed",
            "step.completed",
            "task.completed",
        ):
            assert expected in types, types
        started = next(event for event in events if event["type"] == "tool_call.started")
        assert started["payload"]["policy_decision"] == "approval_required"
        assert started["payload"]["approval_id"] == approval["id"]

        actions = await _audit_actions(h)
        assert "approval.requested" in actions
        assert "approval.approved" in actions
        assert "tool_call.executed" in actions
        await _assert_audit_ok(h)


async def test_rejected_approval_blocks_without_executing(
    make_settings, fake_ollama: FakeOllama
) -> None:
    async with run_app(make_settings()) as h:
        workspace = h.settings.workspace_path
        (workspace / "notes.txt").write_text("keep me", encoding="utf-8")
        conversation, _, _, task_id, approval = await _start_delete_task(h, fake_ollama)

        rejected = await h.client.post(
            f"/api/v1/approvals/{approval['id']}/decision",
            headers=AUTH,
            json={"decision": "rejected"},
        )
        assert rejected.status_code == 200, rejected.text
        body = rejected.json()
        assert body["approval"]["status"] == "rejected"
        assert body["task"]["status"] == "blocked"
        assert body["task"]["error_code"] == "APPROVAL_REJECTED"

        task = await _wait_for_task(h, task_id, {"blocked"})
        assert task["error_code"] == "APPROVAL_REJECTED"
        assert task["tool_calls_used"] == 0
        assert task["plan"]["steps"][0]["status"] == "blocked"
        assert (workspace / "notes.txt").read_text(encoding="utf-8") == "keep me"
        assert await h.app.state.services.tasks.list_tool_calls(task_id=task_id) == []
        assert list((workspace / ".sora").glob("trash/*")) == []
        await _wait_for_presence(h, "error")
        assert (
            await h.client.get(f"/api/v1/approvals?task_id={task_id}&status=pending", headers=AUTH)
        ).json() == []

        conversation_detail = (
            await h.client.get(f"/api/v1/conversations/{conversation['id']}", headers=AUTH)
        ).json()
        final_message = conversation_detail["messages"][-1]
        assert final_message["delivery"]["task_final"] is True
        assert final_message["delivery"]["task_status"] == "blocked"
        assert "rejected" in final_message["content"].lower()

        again = await h.client.post(
            f"/api/v1/approvals/{approval['id']}/decision",
            headers=AUTH,
            json={"decision": "approved"},
        )
        assert again.status_code == 409
        assert again.json()["error"]["code"] == "APPROVAL_ALREADY_DECIDED"

        resume = await h.client.post(f"/api/v1/tasks/{task_id}/resume", headers=AUTH)
        assert resume.status_code == 409
        assert resume.json()["error"]["code"] == "TASK_NOT_RESUMABLE"

        actions = await _audit_actions(h)
        assert "approval.rejected" in actions
        assert "tool_call.started" not in actions
        await _assert_audit_ok(h)


async def test_approval_for_mutated_action_is_rejected(
    make_settings, fake_ollama: FakeOllama
) -> None:
    async with run_app(make_settings()) as h:
        workspace = h.settings.workspace_path
        (workspace / "notes.txt").write_text("important notes", encoding="utf-8")
        (workspace / "other.txt").write_text("other notes", encoding="utf-8")
        _, _, _, task_id, approval = await _start_delete_task(h, fake_ollama)

        # Simulate tampering with the stored step after approval was requested.
        step = await h.app.state.services.tasks.get_step(approval["step_id"])
        assert step is not None
        mutated = {**step.arguments, "path": "other.txt"}
        await h.app.state.services.db.execute(
            "UPDATE steps SET arguments_json = ? WHERE id = ?",
            (json.dumps(mutated), step.id),
        )
        refreshed_step = await h.app.state.services.tasks.get_step(step.id)
        assert refreshed_step is not None
        from sora.engines.orchestration.orchestrator import action_hash_for_step

        assert action_hash_for_step(refreshed_step) != approval["action_hash"]

        response = await h.client.post(
            f"/api/v1/approvals/{approval['id']}/decision",
            headers=AUTH,
            json={"decision": "approved"},
        )
        assert response.status_code == 409, response.text
        assert response.json()["error"]["code"] == "APPROVAL_ACTION_MISMATCH"

        task = await _wait_for_task(h, task_id, {"blocked"})
        assert task["error_code"] == "APPROVAL_ACTION_MISMATCH"
        assert task["tool_calls_used"] == 0
        assert (workspace / "notes.txt").exists()
        assert (workspace / "other.txt").exists()
        assert await h.app.state.services.tasks.list_tool_calls(task_id=task_id) == []
        stored = await h.app.state.services.tasks.get_approval(approval["id"])
        assert stored is not None and stored.status == "expired"
        actions = await _audit_actions(h)
        assert "approval.invalidated" in actions
        assert "approval.approved" not in actions
        assert "tool_call.started" not in actions
        await _assert_audit_ok(h)


async def test_expired_approval_is_rejected_without_executing(
    make_settings, fake_ollama: FakeOllama
) -> None:
    async with run_app(make_settings()) as h:
        workspace = h.settings.workspace_path
        (workspace / "notes.txt").write_text("important notes", encoding="utf-8")
        _, _, _, task_id, approval = await _start_delete_task(h, fake_ollama)

        past = (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat().replace("+00:00", "Z")
        await h.app.state.services.db.execute(
            "UPDATE approvals SET expires_at = ? WHERE id = ?", (past, approval["id"])
        )
        response = await h.client.post(
            f"/api/v1/approvals/{approval['id']}/decision",
            headers=AUTH,
            json={"decision": "approved"},
        )
        assert response.status_code == 409, response.text
        assert response.json()["error"]["code"] == "APPROVAL_EXPIRED"

        task = await _wait_for_task(h, task_id, {"blocked"})
        assert task["error_code"] == "APPROVAL_EXPIRED"
        assert task["tool_calls_used"] == 0
        assert (workspace / "notes.txt").exists()
        assert await h.app.state.services.tasks.list_tool_calls(task_id=task_id) == []
        stored = await h.app.state.services.tasks.get_approval(approval["id"])
        assert stored is not None and stored.status == "expired"
        actions = await _audit_actions(h)
        assert "approval.expired" in actions
        assert "tool_call.started" not in actions
        await _assert_audit_ok(h)


async def test_cancelling_an_approval_wait_cancels_task_and_request(
    make_settings, fake_ollama: FakeOllama
) -> None:
    async with run_app(make_settings()) as h:
        workspace = h.settings.workspace_path
        (workspace / "notes.txt").write_text("important notes", encoding="utf-8")
        _, _, _, task_id, approval = await _start_delete_task(h, fake_ollama)

        cancelled = await h.client.post(f"/api/v1/tasks/{task_id}/cancel", headers=AUTH)
        assert cancelled.status_code == 200, cancelled.text
        assert cancelled.json()["status"] == "cancelled"
        assert cancelled.json()["error_code"] == "CANCELLED"
        # Cancelling an already-cancelled task is idempotent.
        again = await h.client.post(f"/api/v1/tasks/{task_id}/cancel", headers=AUTH)
        assert again.status_code == 200
        assert again.json()["status"] == "cancelled"

        task = await _wait_for_task(h, task_id, {"cancelled"})
        assert task["tool_calls_used"] == 0
        assert task["plan"]["steps"][0]["status"] == "cancelled"
        assert (workspace / "notes.txt").exists()
        stored = await h.app.state.services.tasks.get_approval(approval["id"])
        assert stored is not None and stored.status == "cancelled"
        decision = await h.client.post(
            f"/api/v1/approvals/{approval['id']}/decision",
            headers=AUTH,
            json={"decision": "approved"},
        )
        assert decision.status_code == 409
        assert decision.json()["error"]["code"] == "APPROVAL_ALREADY_DECIDED"
        actions = await _audit_actions(h)
        assert "task.cancelled" in actions
        await _assert_audit_ok(h)


# --------------------------------------------------------------------------- #
# Crash recovery: never blindly repeat an uncertain side effect
# --------------------------------------------------------------------------- #


async def test_crash_recovery_marks_recovering_and_resumes_idempotent_step_safely(
    make_settings, fake_ollama: FakeOllama
) -> None:
    settings = make_settings(task_retry_backoff_seconds=0.0)
    started = asyncio.Event()
    original_calls = 0

    async def hanging_handler(args: dict[str, Any], ctx: SkillContext) -> dict[str, Any]:
        nonlocal original_calls
        original_calls += 1
        started.set()
        await asyncio.Event().wait()  # simulated process death mid-step
        return {"ok": True}

    manifest = _custom_manifest("test.slow_write", capabilities=["fs.write"], idempotent=True)
    step_draft = plan_step(
        "write_slow",
        "test.slow_write",
        {"path": "slow.txt"},
        {"type": "path_exists", "path": "slow.txt"},
    )
    fake_ollama.queue(
        json_action(task_decision("Write slow.txt", "focus")),
        json_action(plan(step_draft)),
    )
    workspace = settings.workspace_path

    async with run_app(settings) as h:
        await h.app.state.services.skills.register(manifest, hanging_handler)
        conversation = await h.create_conversation()
        accepted = await h.post_message(conversation["id"], "Write slow.txt", "crash-1")
        await asyncio.wait_for(started.wait(), 5.0)
        tasks = await h.app.state.services.tasks.list_tasks(
            conversation_id=conversation["id"]
        )
        assert len(tasks) == 1
        task_id = tasks[0].id
        assert tasks[0].status == "running"
        calls = await h.app.state.services.tasks.list_tool_calls(task_id=task_id)
        assert len(calls) == 1 and calls[0]["status"] == "running"
        # Leaving run_app cancels the turn mid-step, like a crash/restart.
    assert original_calls == 1
    assert not (workspace / "slow.txt").exists()

    resumed_calls = 0

    async def completing_handler(args: dict[str, Any], ctx: SkillContext) -> dict[str, Any]:
        nonlocal resumed_calls
        resumed_calls += 1
        (ctx.workspace_root / args["path"]).write_text("finished after recovery", encoding="utf-8")
        return {"ok": True}

    async with run_app(settings) as h2:
        services = h2.app.state.services
        # Startup recovery ran before the first request was served.
        recovered = await services.tasks.get_task(task_id)
        assert recovered is not None
        tasks = await services.tasks.list_tasks(conversation_id=recovered.conversation_id)
        assert [item.status for item in tasks] == ["recovering"]
        detail = await _wait_for_task(h2, task_id, {"recovering"})
        assert detail["error_code"] is None
        step = detail["plan"]["steps"][0]
        assert step["status"] == "pending"
        assert step["attempt_count"] == 1
        assert step["max_attempts"] == 2
        assert step["idempotent"] is True
        assert step["last_error"]["code"] == "RECOVERY_OUTCOME_UNKNOWN"
        assert detail["tool_calls_used"] == 1
        # The interrupted call is recorded, and nothing was retried automatically.
        tool_calls = await services.tasks.list_tool_calls(step_id=step["id"])
        assert [call["status"] for call in tool_calls] == ["interrupted"]
        assert "PROCESS_INTERRUPTED" in tool_calls[0]["error_json"]
        assert not (workspace / "slow.txt").exists()
        assert resumed_calls == 0
        verifications = await services.tasks.list_verifications(step["id"])
        assert len(verifications) == 1
        assert json.loads(verifications[0]["evidence_json"])["recovery"] is True
        assert verifications[0]["verdict"] == "failed"

        conversation_detail = (
            await h2.client.get(f"/api/v1/conversations/{recovered.conversation_id}", headers=AUTH)
        ).json()
        offer = conversation_detail["messages"][-1]
        assert offer["role"] == "assistant"
        assert offer["delivery"]["task_status"] == "recovering"
        assert offer["delivery"]["task_final"] is False
        assert "restarted" in offer["content"]

        actions = await _audit_actions(h2)
        for expected in (
            "recovery.detected",
            "recovery.step_retry_required",
        ):
            assert expected in actions, actions

        await services.skills.register(manifest, completing_handler)
        resumed = await h2.client.post(f"/api/v1/tasks/{task_id}/resume", headers=AUTH)
        assert resumed.status_code == 200, resumed.text
        assert resumed.json()["status"] in {"queued", "recovering", "running", "completed"}

        final = await _wait_for_task(h2, task_id, {"completed"})
        assert final["tool_calls_used"] == 2
        assert final["plan"]["steps"][0]["status"] == "verified"
        assert final["plan"]["steps"][0]["attempt_count"] == 2
        assert resumed_calls == 1
        assert (workspace / "slow.txt").read_text(encoding="utf-8") == "finished after recovery"
        tool_calls = await services.tasks.list_tool_calls(step_id=step["id"])
        assert [call["status"] for call in tool_calls] == ["interrupted", "executed"]

        final_message = await _wait_for_final_message(h2, recovered.conversation_id)
        assert final_message["delivery"]["task_final"] is True
        assert final_message["delivery"]["task_status"] == "completed"
        assert "Done." in final_message["content"]

        timeline = await h2.client.get(f"/api/v1/tasks/{task_id}/timeline", headers=AUTH)
        types = [event["type"] for event in timeline.json()["events"]]
        for expected in ("task.recovering", "task.state_changed", "task.completed"):
            assert expected in types, types
        actions = await _audit_actions(h2)
        assert "recovery.resumed" in actions
        assert "tool_call.executed" in actions
        await _assert_audit_ok(h2)


async def test_crash_recovery_marks_non_idempotent_unknown_outcome_uncertain_and_never_retries(
    make_settings, fake_ollama: FakeOllama
) -> None:
    settings = make_settings(task_retry_backoff_seconds=0.0)
    started = asyncio.Event()
    handler_calls = 0

    async def hanging_handler(args: dict[str, Any], ctx: SkillContext) -> dict[str, Any]:
        nonlocal handler_calls
        handler_calls += 1
        started.set()
        await asyncio.Event().wait()  # never completes its side effect before the crash
        return {"ok": True}

    manifest = _custom_manifest(
        "test.slow_delete",
        capabilities=["fs.write"],
        outcomes=["path_missing"],
        idempotent=False,
    )
    step_draft = plan_step(
        "remove_slow",
        "test.slow_delete",
        {"path": "target.txt"},
        {"type": "path_missing", "path": "target.txt"},
    )
    fake_ollama.queue(
        json_action(task_decision("Remove target.txt", "focus")),
        json_action(plan(step_draft)),
    )
    workspace = settings.workspace_path
    workspace.mkdir(parents=True, exist_ok=True)
    (workspace / "target.txt").write_text("still here", encoding="utf-8")

    async with run_app(settings) as h:
        await h.app.state.services.skills.register(manifest, hanging_handler)
        conversation = await h.create_conversation()
        accepted = await h.post_message(conversation["id"], "Remove target.txt", "crash-nonidem-1")
        await asyncio.wait_for(started.wait(), 5.0)
        tasks = await h.app.state.services.tasks.list_tasks(conversation_id=conversation["id"])
        assert len(tasks) == 1
        task_id = tasks[0].id
        assert tasks[0].status == "running"
    assert handler_calls == 1

    async with run_app(settings) as h2:
        services = h2.app.state.services
        task = await services.tasks.get_task(task_id)
        assert task is not None
        assert task.status == "blocked"
        assert task.error_code == "UNCERTAIN_STEP_REQUIRES_REVIEW"
        assert task.tool_calls_used == 1
        detail = await _wait_for_task(h2, task_id, {"blocked"})
        step = detail["plan"]["steps"][0]
        assert step["status"] == "uncertain"
        assert step["idempotent"] is False
        assert step["last_error"]["code"] == "UNCERTAIN_STEP_REQUIRES_REVIEW"
        # The side effect was never blindly repeated.
        assert handler_calls == 1
        tool_calls = await services.tasks.list_tool_calls(step_id=step["id"])
        assert len(tool_calls) == 1
        assert tool_calls[0]["status"] == "interrupted"
        assert (workspace / "target.txt").read_text(encoding="utf-8") == "still here"

        verifications = await services.tasks.list_verifications(step["id"])
        assert len(verifications) == 1
        assert verifications[0]["verdict"] == "failed"
        assert json.loads(verifications[0]["evidence_json"])["recovery"] is True

        final_message = await _wait_for_final_message(h2, task.conversation_id)
        assert final_message["delivery"]["task_final"] is True
        assert final_message["delivery"]["task_status"] == "blocked"
        assert "UNCERTAIN_STEP_REQUIRES_REVIEW" in final_message["content"]

        for path, code in (
            (f"/api/v1/tasks/{task_id}/resume", "TASK_NOT_RESUMABLE"),
            (f"/api/v1/tasks/{task_id}/retry", "TASK_NOT_RETRYABLE"),
        ):
            response = await h2.client.post(path, headers=AUTH)
            assert response.status_code == 409
            assert response.json()["error"]["code"] == code
        assert handler_calls == 1

        actions = await _audit_actions(h2)
        assert "recovery.step_uncertain" in actions
        assert "task.blocked" in actions
        timeline = await h2.client.get(f"/api/v1/tasks/{task_id}/timeline", headers=AUTH)
        events = timeline.json()["events"]
        uncertain_events = [
            event
            for event in events
            if event["type"] == "step.state_changed"
            and event["payload"].get("status") == "uncertain"
        ]
        assert len(uncertain_events) == 1
        assert uncertain_events[0]["payload"]["recovery"] is True
        await _assert_audit_ok(h2)


async def test_crash_recovery_verifies_side_effect_that_already_happened(
    make_settings, fake_ollama: FakeOllama
) -> None:
    settings = make_settings(task_retry_backoff_seconds=0.0)
    started = asyncio.Event()

    async def write_then_hang(args: dict[str, Any], ctx: SkillContext) -> dict[str, Any]:
        (ctx.workspace_root / args["path"]).write_text("already written", encoding="utf-8")
        started.set()
        await asyncio.Event().wait()  # crash after the side effect, before returning
        return {"ok": True}

    manifest = _custom_manifest("test.slow_write", capabilities=["fs.write"], idempotent=True)
    step_draft = plan_step(
        "write_slow",
        "test.slow_write",
        {"path": "slow.txt"},
        {"type": "path_exists", "path": "slow.txt"},
    )
    fake_ollama.queue(
        json_action(task_decision("Write slow.txt", "focus")),
        json_action(plan(step_draft)),
    )
    workspace = settings.workspace_path

    async with run_app(settings) as h:
        await h.app.state.services.skills.register(manifest, write_then_hang)
        conversation = await h.create_conversation()
        await h.post_message(conversation["id"], "Write slow.txt", "crash-verified-1")
        await asyncio.wait_for(started.wait(), 5.0)
        tasks = await h.app.state.services.tasks.list_tasks(conversation_id=conversation["id"])
        task_id = tasks[0].id
    assert (workspace / "slow.txt").read_text(encoding="utf-8") == "already written"

    async with run_app(settings) as h2:
        services = h2.app.state.services
        task = await services.tasks.get_task(task_id)
        assert task is not None
        assert task.status == "recovering"
        detail = await _wait_for_task(h2, task_id, {"recovering"})
        step = detail["plan"]["steps"][0]
        assert step["status"] == "verified"
        assert detail["tool_calls_used"] == 1
        verifications = await services.tasks.list_verifications(step["id"])
        assert [item["verdict"] for item in verifications] == ["verified"]
        assert json.loads(verifications[0]["evidence_json"])["recovery"] is True
        actions = await _audit_actions(h2)
        assert "recovery.step_verified" in actions

        resumed = await h2.client.post(f"/api/v1/tasks/{task_id}/resume", headers=AUTH)
        assert resumed.status_code == 200, resumed.text
        final = await _wait_for_task(h2, task_id, {"completed"})
        # No second side effect was needed or executed.
        assert final["tool_calls_used"] == 1
        tool_calls = await services.tasks.list_tool_calls(step_id=step["id"])
        assert [call["status"] for call in tool_calls] == ["interrupted"]
        assert (workspace / "slow.txt").read_text(encoding="utf-8") == "already written"
        await _assert_audit_ok(h2)


# --------------------------------------------------------------------------- #
# User controls: pause, resume, cancel
# --------------------------------------------------------------------------- #


async def test_pause_stops_between_steps_and_resume_continues(
    make_settings, fake_ollama: FakeOllama
) -> None:
    settings = make_settings(task_retry_backoff_seconds=0.0)
    started = asyncio.Event()
    release = asyncio.Event()
    calls: list[str] = []

    async def gated_write(args: dict[str, Any], ctx: SkillContext) -> dict[str, Any]:
        calls.append(args["path"])
        if args["path"] == "first.txt":
            started.set()
            await release.wait()
        (ctx.workspace_root / args["path"]).write_text("written by SORA", encoding="utf-8")
        return {"ok": True}

    manifest = _custom_manifest("test.gated_write", capabilities=["fs.write"])
    objective = "Write first.txt and then second.txt"
    fake_ollama.queue(
        json_action(task_decision(objective, "focus")),
        json_action(
            plan(
                plan_step(
                    "first",
                    "test.gated_write",
                    {"path": "first.txt"},
                    {"type": "path_exists", "path": "first.txt"},
                ),
                plan_step(
                    "second",
                    "test.gated_write",
                    {"path": "second.txt"},
                    {"type": "path_exists", "path": "second.txt"},
                    depends_on=["first"],
                ),
            )
        ),
    )
    workspace = settings.workspace_path
    async with run_app(settings) as h:
        await h.app.state.services.skills.register(manifest, gated_write)
        conversation = await h.create_conversation()
        accepted = await h.post_message(conversation["id"], objective, "pause-1")
        await asyncio.wait_for(started.wait(), 5.0)
        tasks = await h.app.state.services.tasks.list_tasks(conversation_id=conversation["id"])
        task_id = tasks[0].id
        orchestrator = h.app.state.services.orchestrator

        pause_request = asyncio.create_task(
            h.client.post(f"/api/v1/tasks/{task_id}/pause", headers=AUTH)
        )
        # Wait until the running task has actually observed the pause request,
        # so the test does not depend on request scheduling timing.
        deadline = asyncio.get_running_loop().time() + 3.0
        while not orchestrator._controls[task_id].pause_requested:
            assert asyncio.get_running_loop().time() < deadline
            await asyncio.sleep(0.01)
        assert not pause_request.done()
        release.set()
        paused_response = await pause_request
        assert paused_response.status_code == 200, paused_response.text
        paused = paused_response.json()
        assert paused["status"] == "paused"
        assert paused["paused_reason"] == "user_paused"
        assert calls == ["first.txt"]
        assert (workspace / "first.txt").read_text(encoding="utf-8") == "written by SORA"
        assert not (workspace / "second.txt").exists()
        assert paused["tool_calls_used"] == 1
        paused_detail = await _wait_for_task(h, task_id, {"paused"})
        assert paused_detail["plan"]["steps"][0]["status"] == "verified"
        assert paused_detail["plan"]["steps"][1]["status"] == "pending"
        checkpoints = await h.app.state.services.tasks.list_checkpoints(task_id)
        assert checkpoints[-1]["reason"] == "task_paused"

        # Pausing an already paused task is idempotent.
        again = await h.client.post(f"/api/v1/tasks/{task_id}/pause", headers=AUTH)
        assert again.status_code == 200
        assert again.json()["status"] == "paused"
        assert calls == ["first.txt"]

        resumed = await h.client.post(f"/api/v1/tasks/{task_id}/resume", headers=AUTH)
        assert resumed.status_code == 200, resumed.text
        assert resumed.json()["status"] in {"running", "completed"}
        final = await _wait_for_task(h, task_id, {"completed"})
        assert calls == ["first.txt", "second.txt"]
        assert (workspace / "second.txt").read_text(encoding="utf-8") == "written by SORA"
        assert final["tool_calls_used"] == 2
        assert [step["status"] for step in final["plan"]["steps"]] == ["verified", "verified"]

        final_message = await _wait_for_final_message(h, conversation["id"])
        assert final_message["delivery"]["task_status"] == "completed"
        assert final_message["delivery"]["task_final"] is True

        all_checkpoints = await h.app.state.services.tasks.list_checkpoints(task_id)
        reasons = [item["reason"] for item in all_checkpoints]
        assert reasons.index("task_paused") < reasons.index("task_resumed")
        assert reasons[-1] == "task_completed"
        timeline = await h.client.get(f"/api/v1/tasks/{task_id}/timeline", headers=AUTH)
        state_changes = [
            event["payload"]
            for event in timeline.json()["events"]
            if event["type"] == "task.state_changed"
        ]
        assert any(
            item["status"] == "paused" and item["reason"] == "user_paused"
            for item in state_changes
        )
        assert any(
            item["status"] == "running" and item["previous"] == "paused"
            for item in state_changes
        )
        actions = await _audit_actions(h)
        assert "task.paused" in actions
        assert "task.resumed" in actions
        await _assert_audit_ok(h)


async def test_cancel_stops_remaining_steps_and_never_runs_them(
    make_settings, fake_ollama: FakeOllama
) -> None:
    settings = make_settings(task_retry_backoff_seconds=0.0)
    started = asyncio.Event()
    release = asyncio.Event()
    calls: list[str] = []

    async def gated_write(args: dict[str, Any], ctx: SkillContext) -> dict[str, Any]:
        calls.append(args["path"])
        if args["path"] == "first.txt":
            started.set()
            await release.wait()
        (ctx.workspace_root / args["path"]).write_text("written by SORA", encoding="utf-8")
        return {"ok": True}

    manifest = _custom_manifest("test.gated_write", capabilities=["fs.write"])
    objective = "Write first.txt and then an unwanted second.txt"
    fake_ollama.queue(
        json_action(task_decision(objective, "focus")),
        json_action(
            plan(
                plan_step(
                    "first",
                    "test.gated_write",
                    {"path": "first.txt"},
                    {"type": "path_exists", "path": "first.txt"},
                ),
                plan_step(
                    "second",
                    "test.gated_write",
                    {"path": "second.txt"},
                    {"type": "path_exists", "path": "second.txt"},
                    depends_on=["first"],
                ),
            )
        ),
    )
    workspace = settings.workspace_path
    async with run_app(settings) as h:
        await h.app.state.services.skills.register(manifest, gated_write)
        conversation = await h.create_conversation()
        accepted = await h.post_message(conversation["id"], objective, "cancel-run-1")
        await asyncio.wait_for(started.wait(), 5.0)
        tasks = await h.app.state.services.tasks.list_tasks(conversation_id=conversation["id"])
        task_id = tasks[0].id
        orchestrator = h.app.state.services.orchestrator

        cancel_request = asyncio.create_task(
            h.client.post(f"/api/v1/tasks/{task_id}/cancel", headers=AUTH)
        )
        deadline = asyncio.get_running_loop().time() + 3.0
        while not orchestrator._controls[task_id].cancel_requested:
            assert asyncio.get_running_loop().time() < deadline
            await asyncio.sleep(0.01)
        release.set()
        cancelled_response = await cancel_request
        assert cancelled_response.status_code == 200, cancelled_response.text
        cancelled = cancelled_response.json()
        assert cancelled["status"] == "cancelled"
        assert cancelled["error_code"] == "CANCELLED"
        assert calls == ["first.txt"]
        assert (workspace / "first.txt").exists()
        assert not (workspace / "second.txt").exists()
        assert cancelled["tool_calls_used"] == 1
        cancelled_detail = await _wait_for_task(h, task_id, {"cancelled"})
        assert [step["status"] for step in cancelled_detail["plan"]["steps"]] == [
            "verified",
            "cancelled",
        ]
        assert cancelled_detail["plan"]["status"] == "failed"

        final_message = await _wait_for_final_message(h, conversation["id"])
        assert final_message["delivery"]["task_status"] == "cancelled"
        assert final_message["delivery"]["task_final"] is True
        assert final_message["role"] == "assistant"

        actions = await _audit_actions(h)
        assert "task.cancelled" in actions
        assert "tool_call.executed" in actions
        timeline = await h.client.get(f"/api/v1/tasks/{task_id}/timeline", headers=AUTH)
        types = [event["type"] for event in timeline.json()["events"]]
        assert "task.cancelled" in types
        checkpoints = await h.app.state.services.tasks.list_checkpoints(task_id)
        assert checkpoints[-1]["reason"] == "task_cancelled"

        # Cancelled tasks are not resumable.
        resume = await h.client.post(f"/api/v1/tasks/{task_id}/resume", headers=AUTH)
        assert resume.status_code == 409
        assert resume.json()["error"]["code"] == "TASK_NOT_RESUMABLE"
        await _assert_audit_ok(h)


# --------------------------------------------------------------------------- #
# Restart safety around pending and already-granted approvals
# --------------------------------------------------------------------------- #


async def test_restart_while_awaiting_approval_keeps_request_decidable(
    make_settings, fake_ollama: FakeOllama
) -> None:
    settings = make_settings()
    workspace = settings.workspace_path
    workspace.mkdir(parents=True, exist_ok=True)
    (workspace / "notes.txt").write_text("important notes", encoding="utf-8")

    async with run_app(settings) as h:
        conversation, _, _, task_id, approval = await _start_delete_task(h, fake_ollama)
        before = (
            await h.client.get(f"/api/v1/conversations/{conversation['id']}", headers=AUTH)
        ).json()
        assert len([m for m in before["messages"] if m["role"] == "assistant"]) == 1

    async with run_app(settings) as h2:
        services = h2.app.state.services
        task = await services.tasks.get_task(task_id)
        assert task is not None
        assert task.status == "awaiting_approval"
        stored = await services.tasks.get_approval(approval["id"])
        assert stored is not None and stored.status == "pending"
        actions = await _audit_actions(h2)
        assert "recovery.approval_revalidated" in actions
        checkpoints = await services.tasks.list_checkpoints(task_id)
        assert "recovery_approval_validated" in [item["reason"] for item in checkpoints]
        timeline = await h2.client.get(f"/api/v1/tasks/{task_id}/timeline", headers=AUTH)
        assert "approval.revalidated" in [event["type"] for event in timeline.json()["events"]]
        assert "task.recovering" not in [event["type"] for event in timeline.json()["events"]]
        # Recovery did not spam the conversation; the request was simply revalidated.
        after = (
            await h2.client.get(f"/api/v1/conversations/{conversation['id']}", headers=AUTH)
        ).json()
        assert len([m for m in after["messages"] if m["role"] == "assistant"]) == 1
        # Nothing was executed by recovery.
        assert (workspace / "notes.txt").exists()
        assert await services.tasks.list_tool_calls(task_id=task_id) == []
        presence = services.presence.snapshot()
        assert presence["state"] == "approval_required"
        assert presence["detail"]["approval"]["id"] == approval["id"]

        decided = await h2.client.post(
            f"/api/v1/approvals/{approval['id']}/decision",
            headers=AUTH,
            json={"decision": "approved"},
        )
        assert decided.status_code == 200, decided.text
        final = await _wait_for_task(h2, task_id, {"completed"})
        assert final["tool_calls_used"] == 1
        assert final["plan"]["steps"][0]["status"] == "verified"
        assert not (workspace / "notes.txt").exists()
        assert len(await services.tasks.list_tool_calls(task_id=task_id)) == 1
        await _assert_audit_ok(h2)


async def test_restart_after_approval_granted_executes_once_without_reasking(
    make_settings, fake_ollama: FakeOllama
) -> None:
    settings = make_settings()
    workspace = settings.workspace_path
    workspace.mkdir(parents=True, exist_ok=True)
    (workspace / "notes.txt").write_text("important notes", encoding="utf-8")

    async with run_app(settings) as h:
        conversation, _, _, task_id, approval = await _start_delete_task(h, fake_ollama)
        # Simulate the crash window after the approval decision was committed
        # but before the background execution had started.
        await h.app.state.services.db.execute(
            "UPDATE approvals SET status = 'approved', decided_by = ?, decision_channel = ?, "
            "decided_at = ? WHERE id = ?",
            ("local-user", "ui", "2026-01-01T00:00:00.000Z", approval["id"]),
        )
        task = await h.app.state.services.tasks.get_task(task_id)
        assert task is not None and task.status == "awaiting_approval"

    async with run_app(settings) as h2:
        services = h2.app.state.services
        final = await _wait_for_task(h2, task_id, {"completed"})
        assert final["tool_calls_used"] == 1
        assert final["plan"]["steps"][0]["status"] == "verified"
        assert not (workspace / "notes.txt").exists()
        tool_calls = await services.tasks.list_tool_calls(task_id=task_id)
        assert len(tool_calls) == 1
        # No new approval was requested after recovery.
        approvals = await services.tasks.list_approvals(task_id=task_id)
        assert len(approvals) == 1 and approvals[0].status == "approved"
        actions = await _audit_actions(h2)
        assert "recovery.approval_revalidated" in actions
        # The single approval.requested record is the one from before the restart.
        assert actions.count("approval.requested") == 1
        assert "tool_call.executed" in actions

        final_message = await _wait_for_final_message(h2, conversation["id"])
        detail = (
            await h2.client.get(f"/api/v1/conversations/{conversation['id']}", headers=AUTH)
        ).json()
        final_messages = [
            message
            for message in detail["messages"]
            if message["role"] == "assistant"
            and message["delivery"].get("task_final") is True
        ]
        assert len(final_messages) == 1
        assert final_message["delivery"]["task_status"] == "completed"
        await _assert_audit_ok(h2)


async def test_restart_while_awaiting_approval_with_changed_action_blocks(
    make_settings, fake_ollama: FakeOllama
) -> None:
    settings = make_settings()
    workspace = settings.workspace_path
    workspace.mkdir(parents=True, exist_ok=True)
    (workspace / "notes.txt").write_text("important notes", encoding="utf-8")
    (workspace / "other.txt").write_text("other notes", encoding="utf-8")

    async with run_app(settings) as h:
        conversation, _, _, task_id, approval = await _start_delete_task(h, fake_ollama)
        step = await h.app.state.services.tasks.get_step(approval["step_id"])
        assert step is not None
        await h.app.state.services.db.execute(
            "UPDATE steps SET arguments_json = ? WHERE id = ?",
            (json.dumps({**step.arguments, "path": "other.txt"}), step.id),
        )

    async with run_app(settings) as h2:
        services = h2.app.state.services
        task = await services.tasks.get_task(task_id)
        assert task is not None
        assert task.status == "blocked"
        assert task.error_code == "APPROVAL_STATE_INVALID"
        assert task.tool_calls_used == 0
        assert await services.tasks.list_tool_calls(task_id=task_id) == []
        assert (workspace / "notes.txt").exists()
        assert (workspace / "other.txt").exists()
        stored = await services.tasks.get_approval(approval["id"])
        assert stored is not None and stored.status == "cancelled"
        decision = await h2.client.post(
            f"/api/v1/approvals/{approval['id']}/decision",
            headers=AUTH,
            json={"decision": "approved"},
        )
        assert decision.status_code == 409
        final_message = await _wait_for_final_message(h2, conversation["id"])
        assert final_message["delivery"]["task_final"] is True
        assert final_message["delivery"]["task_status"] == "blocked"
        actions = await _audit_actions(h2)
        assert "task.blocked" in actions
        assert "tool_call.started" not in actions
        await _assert_audit_ok(h2)


# --------------------------------------------------------------------------- #
# Model provider failures surface honestly and within budget
# --------------------------------------------------------------------------- #


async def test_model_failure_during_planning_fails_task_with_provider_code(
    make_settings, fake_ollama: FakeOllama
) -> None:
    objective = "Write hello.txt"
    fake_ollama.queue(
        json_action(task_decision(objective, "focus")),
        error_action("model runner crashed", status=500),
    )
    async with run_app(make_settings()) as h:
        conversation = await h.create_conversation()
        accepted = await h.post_message(conversation["id"], objective, "model-fail-1")
        detail = await h.wait_for_turn(conversation["id"], accepted["turn_id"])
        assistant = detail["messages"][-1]
        task_id = assistant["delivery"]["task_id"]
        assert assistant["delivery"]["task_status"] == "failed"
        assert "MODEL_REQUEST_FAILED" in assistant["content"]
        assert "No further action was taken." in assistant["content"]

        task = await _wait_for_task(h, task_id, {"failed"})
        assert task["error_code"] == "MODEL_REQUEST_FAILED"
        assert task["tool_calls_used"] == 0
        assert task["model_calls_used"] == 1
        # A transport/provider error is not retried by the JSON repair loop.
        assert len(fake_ollama.requests) == 2
        assert await h.app.state.services.tasks.list_plans(task_id) == []
        assert await h.app.state.services.tasks.list_tool_calls(task_id=task_id) == []
        assert list(h.settings.workspace_path.iterdir()) == []
        actions = await _audit_actions(h)
        assert "task.failed" in actions
        assert "tool_call.started" not in actions
        await _assert_audit_ok(h)
