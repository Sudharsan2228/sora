from __future__ import annotations

from pathlib import Path

import pytest

from sora.core.events import EventBus
from sora.core.ids import new_id
from sora.engines.security.audit import GENESIS_HASH, AuditLogger
from sora.persistence.conversations import ConversationRepository
from sora.persistence.database import Database
from sora.persistence.tasks import StepCreate, TaskRepository
from sora.schemas import TaskBudgets


async def _db(tmp_path: Path) -> Database:
    db = Database(tmp_path / "phase2.db")
    await db.connect()
    return db


def _step(key: str, *, depends_on: list[str] | None = None, idempotent: bool = True) -> StepCreate:
    return StepCreate(
        step_key=key,
        title=f"Step {key}",
        skill_slug="fs.write_text",
        skill_version="1.0.0",
        arguments={"path": f"{key}.txt", "content": "x"},
        expected_outcome={"type": "path_exists", "path": f"{key}.txt"},
        depends_on=depends_on or [],
        max_attempts=2,
        timeout_seconds=10.0,
        idempotent=idempotent,
    )


async def _seed_task(db: Database) -> tuple[TaskRepository, str, str]:
    conversations = ConversationRepository(db)
    conversation = await conversations.create()
    turn_id = new_id("trn")
    await conversations.add_user_message(conversation.id, turn_id, "do a thing", "client-1")
    tasks = TaskRepository(db)
    task = await tasks.create_task(
        conversation_id=conversation.id,
        turn_id=turn_id,
        objective="do a thing",
        mode="focus",
        budgets=TaskBudgets(max_attempts_per_step=3, max_tool_calls=7),
    )
    return tasks, conversation.id, task.id


async def test_task_plan_steps_and_dependencies_round_trip(tmp_path: Path) -> None:
    db = await _db(tmp_path)
    try:
        tasks, conversation_id, task_id = await _seed_task(db)
        task = await tasks.get_task(task_id)
        assert task is not None
        assert task.status == "queued"
        assert task.budgets.max_attempts_per_step == 3
        assert task.budgets.max_tool_calls == 7
        assert task.objective == "do a thing"
        assert [item.id for item in await tasks.list_tasks(conversation_id=conversation_id)] == [task_id]

        updated = await tasks.update_task(task_id, {"status": "running", "tool_calls_used": 2})
        assert updated is not None
        assert updated.status == "running"
        assert updated.tool_calls_used == 2
        with pytest.raises(ValueError):
            await tasks.update_task(task_id, {"not_a_column": 1})

        assert await tasks.next_plan_version(task_id) == 1
        plan = await tasks.create_plan(
            task_id=task_id,
            version=1,
            rationale="two steps",
            steps=[
                _step("first"),
                _step("second", depends_on=["first"], idempotent=False),
            ],
        )
        assert plan.version == 1
        assert plan.status == "active"
        assert [(s.step_key, s.position) for s in plan.steps] == [("first", 0), ("second", 1)]
        assert plan.steps[0].depends_on == []
        assert plan.steps[0].idempotent is True
        assert plan.steps[1].depends_on == ["first"]
        assert plan.steps[1].idempotent is False
        assert await tasks.next_plan_version(task_id) == 2

        active = await tasks.get_active_plan(task_id)
        assert active is not None and active.id == plan.id
        step = await tasks.update_step(
            plan.steps[1].id,
            {"status": "failed", "attempt_count": 1, "failure_class": "transient", "last_error": {"code": "X"}},
        )
        assert step is not None
        assert step.status == "failed"
        assert step.last_error == {"code": "X"}
        step = await tasks.update_step(plan.steps[1].id, {"last_error": None, "failure_class": None})
        assert step is not None and step.last_error is None and step.failure_class is None
        with pytest.raises(ValueError):
            await tasks.update_step(plan.steps[1].id, {"unknown": True})

        await tasks.update_plan(plan.id, {"status": "superseded"})
        assert await tasks.get_active_plan(task_id) is None
        plan2 = await tasks.create_plan(
            task_id=task_id,
            version=2,
            rationale=None,
            steps=[_step("only")],
            supersedes_plan_id=plan.id,
        )
        assert await tasks.next_plan_version(task_id) == 3
        latest = await tasks.get_latest_plan(task_id)
        assert latest is not None and latest.id == plan2.id
        plans = await tasks.list_plans(task_id)
        assert [p.version for p in plans] == [1, 2]
        assert len(await tasks.list_steps_for_task(task_id)) == 3
        with pytest.raises(ValueError):
            await tasks.update_plan(plan.id, {"version": 99})
    finally:
        await db.close()


async def test_tool_calls_observations_verifications_checkpoints_and_timeline(tmp_path: Path) -> None:
    db = await _db(tmp_path)
    try:
        tasks, _, task_id = await _seed_task(db)
        task = await tasks.get_task(task_id)
        assert task is not None
        plan = await tasks.create_plan(
            task_id=task_id, version=1, rationale=None, steps=[_step("first")]
        )
        step_id = plan.steps[0].id
        call_id = await tasks.create_tool_call(
            task_id=task_id,
            step_id=step_id,
            attempt=1,
            skill_slug="fs.write_text",
            skill_version="1.0.0",
            arguments={"path": "first.txt", "content": "x"},
            policy_decision="allow",
        )
        calls = await tasks.list_tool_calls(step_id=step_id)
        assert [c["id"] for c in calls] == [call_id]
        assert calls[0]["status"] == "running"
        await tasks.update_tool_call(
            call_id,
            {"status": "executed", "duration_ms": 12, "error": None, "completed_at": "now"},
        )
        assert (await tasks.get_tool_call(call_id))["status"] == "executed"
        with pytest.raises(ValueError):
            await tasks.update_tool_call(call_id, {"nope": 1})

        observation_id = await tasks.add_observation(
            task_id=task_id,
            step_id=step_id,
            tool_call_id=call_id,
            source="perception.filesystem",
            observation_type="path_state",
            payload={"exists": True},
            summary="first.txt exists",
            artifact_ref=None,
            payload_hash="a" * 64,
        )
        verification_id = await tasks.add_verification(
            task_id=task_id,
            step_id=step_id,
            tool_call_id=call_id,
            verdict="verified",
            evidence={"checks": ["path exists"]},
            verifier="deterministic.outcome_matcher",
            verifier_version="1.0.0",
        )
        assert observation_id.startswith("obs_")
        assert verification_id.startswith("ver_")
        observations = await tasks.list_observations(step_id)
        assert observations[0]["payload_hash"] == "a" * 64
        verifications = await tasks.list_verifications(step_id)
        assert len(verifications) == 1
        latest = await tasks.get_latest_verification(step_id)
        assert latest is not None and latest["id"] == verification_id

        assert await tasks.last_checkpoint_sequence(task_id) == 0
        seq1 = await tasks.add_checkpoint(task_id, {"status": "one"}, reason="first")
        seq2 = await tasks.add_checkpoint(task_id, {"status": "two"}, reason="second")
        assert (seq1, seq2) == (1, 2)
        assert await tasks.last_checkpoint_sequence(task_id) == 2
        checkpoints = await tasks.list_checkpoints(task_id)
        assert [c["reason"] for c in checkpoints] == ["first", "second"]
        assert checkpoints[-1]["state"]["status"] == "two"
        last = await tasks.get_last_checkpoint(task_id)
        assert last is not None and last["sequence"] == 2

        approval = await tasks.create_approval(
            task_id=task_id,
            step_id=step_id,
            action_hash="b" * 64,
            capability="fs.delete",
            risk="R3",
            request={"title": "Delete"},
            expires_at="2099-01-01T00:00:00.000Z",
        )
        assert approval.status == "pending"
        assert await tasks.get_approval(approval.id) is not None
        assert [a.id for a in await tasks.list_pending_approvals()] == [approval.id]
        assert [a.id for a in await tasks.list_approvals_for_step(step_id)] == [approval.id]
        decided = await tasks.update_approval(
            approval.id, {"status": "approved", "decided_by": "tester", "request": {"title": "Changed"}}
        )
        assert decided is not None and decided.status == "approved"
        assert decided.request == {"title": "Changed"}
        assert await tasks.list_pending_approvals() == []
        with pytest.raises(ValueError):
            await tasks.update_approval(approval.id, {"nope": 1})

        events = EventBus(db)
        await events.publish(
            "task.created",
            {"task_id": task_id},
            conversation_id=task.conversation_id,
            turn_id=task.turn_id,
            task_id=task_id,
        )
        await events.publish("unrelated", {})
        await events.publish(
            "plan.created",
            {"plan_id": plan.id},
            conversation_id=task.conversation_id,
            turn_id=task.turn_id,
            task_id=task_id,
        )
        timeline = await tasks.timeline(task_id)
        assert [(event.type) for event in timeline] == ["task.created", "plan.created"]
        assert all(event.seq > 0 for event in timeline)
        replay = await events.replay(0)
        task_events = [event for event in replay if event.task_id == task_id]
        assert len(task_events) == 2
        assert task_events[0].to_dict()["task_id"] == task_id
    finally:
        await db.close()


async def test_assistant_message_lookup_by_turn_and_delivery(tmp_path: Path) -> None:
    db = await _db(tmp_path)
    try:
        conversations = ConversationRepository(db)
        conversation = await conversations.create()
        turn_id = new_id("trn")
        assert await conversations.get_assistant_message(conversation.id, turn_id) is None
        message = await conversations.add_assistant_message(
            conversation.id,
            turn_id,
            "Waiting for approval",
            route="task",
            mode="focus",
            delivery={"task_final": False, "task_id": "tsk_x"},
        )
        found = await conversations.get_assistant_message(conversation.id, turn_id)
        assert found is not None
        assert found.id == message.id
        assert found.delivery["task_final"] is False
    finally:
        await db.close()


async def test_audit_log_is_append_only_hash_chained_and_redacted(tmp_path: Path) -> None:
    db = await _db(tmp_path)
    try:
        audit = AuditLogger(db)
        sample_password = new_id("fixture")
        first = await audit.append(
            actor="user",
            action="task.created",
            task_id="tsk_1",
            result="queued",
            details={"objective": "demo", "password": sample_password, "note": "Bearer secret-token"},
        )
        second = await audit.append(
            actor="security",
            action="policy.evaluated",
            task_id="tsk_1",
            capability="fs.write",
            policy_decision="allow",
            result="allowed",
            details={"risk": "R1"},
        )
        third = await audit.append(actor="system", action="recovery.detected", result="recovering")
        assert first["prev_hash"] == GENESIS_HASH
        assert second["prev_hash"] == first["record_hash"]
        assert third["prev_hash"] == second["record_hash"]
        assert first["record_hash"] != second["record_hash"]

        stored = await db.fetchone("SELECT details_json FROM audit_log WHERE id = ?", (first["id"],))
        assert sample_password not in stored["details_json"]
        assert "secret-token" not in stored["details_json"]
        assert "[redacted]" in stored["details_json"]

        ok = await audit.verify_chain()
        assert ok["ok"] is True
        assert ok["records"] == 3
        assert ok["head"] == third["record_hash"]

        recent = await audit.list_recent(limit=10)
        assert [record.action for record in recent] == [
            "task.created",
            "policy.evaluated",
            "recovery.detected",
        ]
        assert recent[0].details["password"] == "[redacted]"

        # Tampering with a stored record breaks the chain at that record.
        await db.execute(
            "UPDATE audit_log SET details_json = ? WHERE id = ?",
            ('{"objective":"tampered"}', second["id"]),
        )
        broken = await audit.verify_chain()
        assert broken["ok"] is False
        assert broken["broken_at"] == second["id"]
        assert broken["reason"] == "record_hash"

        # Removing a record breaks the prev_hash link of its successor.
        fresh = AuditLogger(db)
        db2 = Database(tmp_path / "chain2.db")
        await db2.connect()
        try:
            audit2 = AuditLogger(db2)
            a = await audit2.append(actor="a", action="one", result="ok")
            b = await audit2.append(actor="a", action="two", result="ok")
            await db2.execute("DELETE FROM audit_log WHERE id = ?", (a["id"],))
            result = await audit2.verify_chain()
            assert result["ok"] is False
            assert result["broken_at"] == b["id"]
            assert result["reason"] == "prev_hash"
            # New appends still chain onto the stored head; verification flags it.
            c = await audit2.append(actor="a", action="three", result="ok")
            assert c["prev_hash"] == b["record_hash"]
            assert (await fresh.verify_chain())["ok"] is False
        finally:
            await db2.close()
    finally:
        await db.close()
