from __future__ import annotations

import asyncio
from collections import Counter

from helpers import AUTH, run_app
from sora.engines.execution.errors import TransientSkillError
from sora.engines.planning.planner import PlanProposal
from sora.engines.skills.manifest import SkillManifest
from sora.persistence.tasks import StepCreate
from sora.schemas import TaskBudgets


async def wait_for_task(services, task_id, status):
    async with asyncio.timeout(12):
        while (task := await services.orchestrator.get_task(task_id)).status != status:
            assert task.status not in {"completed", "failed", "blocked", "cancelled"}, task
            await asyncio.sleep(0.02)
    return task


def proposal(path, *, idempotent=True):
    return PlanProposal("Verify a workspace write.", [
        StepCreate(
            step_key="write",
            title=f"Write {path}",
            skill_slug="test.mixed_workload",
            skill_version="1.0.0",
            arguments={"path": path},
            expected_outcome={"type": "path_exists", "path": path},
            idempotent=idempotent,
        ),
    ])


async def queue_task(runner, cid, turn_id, path, *, idempotent=True):
    task = await runner.create_task(
        conversation_id=cid, turn_id=turn_id, objective=f"Write {path}", mode="focus", budgets=TaskBudgets(),
    )
    await runner._persist_plan(task, proposal(path, idempotent=idempotent), supersedes_plan_id=None)
    runner.submit_background(task.id, continuation=False)
    return task


async def test_mixed_queue_keeps_serving_when_a_background_task_pauses(make_settings):
    async with run_app(make_settings()) as h:
        services = h.app.state.services
        runner = services.orchestrator
        gates = {f"gated-{index}.txt": asyncio.Event() for index in range(2)}
        started: asyncio.Queue[str] = asyncio.Queue()
        invocations: Counter[str] = Counter()

        async def write(args, ctx):
            name = args["path"]
            invocations[name] += 1
            await started.put(name)
            if gate := gates.get(name):
                await gate.wait()
            (ctx.workspace_root / name).write_text("verified", encoding="utf-8")
            return {"written": True}

        manifest = SkillManifest(
            slug="test.mixed_workload", version="1.0.0", name="Mixed workload test",
            description="A bounded test writer.", capabilities=["fs.write"],
            input_schema={
                "type": "object", "required": ["path"], "additionalProperties": False,
                "properties": {"path": {"type": "string"}},
            },
            output_schema={"type": "object"},
            supported_outcomes=["path_exists"], handler="test.mixed_workload",
        )
        await services.skills.register(manifest, write)
        cid = (await h.create_conversation())["id"]
        jobs = {}
        names = [*gates, *(f"ordinary-{index}.txt" for index in range(12))]
        for index, name in enumerate(names):
            job = await queue_task(runner, cid, f"test_turn_{index}", name)
            jobs[name] = job.id
        try:
            async with asyncio.timeout(6):
                assert {await started.get(), await started.get()} == set(gates)
                first = jobs["gated-0.txt"]
                pause = asyncio.create_task(h.client.post(f"/api/v1/tasks/{first}/pause", headers=AUTH))
                while not runner._controls[first].pause_requested:
                    await asyncio.sleep(0.01)
                gates["gated-0.txt"].set()
                assert (await pause).json()["status"] == "paused"
                assert (await started.get()).startswith("ordinary-")
                assert (await h.client.get("/api/v1/tasks", headers=AUTH)).status_code == 200
                pending = jobs["ordinary-11.txt"]
                assert (await h.client.post(f"/api/v1/tasks/{pending}/cancel", headers=AUTH)).json()["status"] == "cancelled"
                assert (await h.client.post(f"/api/v1/tasks/{first}/resume", headers=AUTH)).status_code == 200
        finally:
            for gate in gates.values():
                gate.set()
        for name, task_id in jobs.items():
            if name == "ordinary-11.txt":
                assert invocations[name] == 0
                continue
            assert (await wait_for_task(services, task_id, "completed")).tool_calls_used == 1
            assert invocations[name] == 1


async def test_restart_offers_queued_task_and_keeps_exhausted_time_budget(make_settings):
    settings = make_settings()
    async with run_app(settings) as h:
        services = h.app.state.services
        cid = (await h.create_conversation())["id"]
        queued = await services.orchestrator.create_task(
            conversation_id=cid, turn_id="queued_test_turn", objective="Wait for resume", mode="focus",
        )
        active = await services.tasks.create_task(
            conversation_id=cid, turn_id="active_test_turn", objective="Exhausted budget",
            mode="focus", budgets=TaskBudgets(task_timeout_seconds=5), status="planning",
        )
        await services.tasks.open_execution_budget(active.id, 0, 5)

    async with run_app(settings) as h:
        services = h.app.state.services
        for task_id in [queued.id, active.id]:
            assert (await services.tasks.get_task(task_id)).status == "recovering"
        response = await h.client.post(f"/api/v1/tasks/{active.id}/resume", headers=AUTH)
        assert response.status_code == 200
        final = await wait_for_task(services, active.id, "failed")
        assert (final.error_code, final.model_calls_used, final.tool_calls_used) == ("TASK_TIMEOUT", 0, 0)
        assert (await services.tasks.get_task(queued.id)).status == "recovering"


async def test_nonidempotent_transient_failure_verifies_without_retrying(make_settings):
    async with run_app(make_settings()) as h:
        services = h.app.state.services
        calls = 0

        async def unknown_outcome(_args, _ctx):
            nonlocal calls
            calls += 1
            raise TransientSkillError("TEST_UNKNOWN_OUTCOME", "The action did not report an outcome.")

        await services.skills.register(SkillManifest(
            slug="test.mixed_workload", version="1.0.0", name="Test uncertain outcome",
            description="Fails with an unknown outcome.", capabilities=["fs.write"],
            input_schema={"type": "object"},
            output_schema={"type": "object"}, supported_outcomes=["path_exists"],
            idempotent=False, handler="test.mixed_workload",
        ), unknown_outcome)
        task = await queue_task(
            services.orchestrator, (await h.create_conversation())["id"], "uncertain_test_turn",
            "not-written.txt", idempotent=False,
        )
        result = await wait_for_task(services, task.id, "blocked")
        assert result.error_code == "UNCERTAIN_STEP_REQUIRES_REVIEW"
        assert calls == 1
        assert any(
            event.type == "verification.completed"
            for event in (await services.orchestrator.timeline(task.id)).events
        )
