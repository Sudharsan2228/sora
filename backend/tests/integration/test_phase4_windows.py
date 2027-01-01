from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from fixtures.fake_ollama import FakeOllama, json_action
from helpers import AUTH, plan, plan_step, run_app, task_decision
from sora.engines.perception.windows import WindowsProcessObserver
from voice_fakes import FakeWorkerFactory


class FakeProcessApi:
    def list_processes(self, _limit: int) -> list[dict[str, int | str | None]]:
        return [
            {"process_id": 5150, "process_name": "Code.exe"},
            {"process_id": 8181, "process_name": "node.exe"},
        ]


@pytest.mark.parametrize("reply", ["Yes", "No", "expired", "changed", "ambiguous"])
async def test_voice_decision_resolves_only_the_presented_action(make_settings, fake_ollama, reply):
    objective = "Open VS Code on the project folder"
    fake_ollama.queue(
        json_action(task_decision(objective, "focus")),
        json_action(plan(plan_step(
            "open_project", "windows.launch_app", {"app_id": "vscode", "workspace_path": "project"},
            {"type": "process_running", "process_name": "Code.exe"}, title="Open VS Code on project",
        ))),
    )
    async with run_app(make_settings()) as h:
        (h.settings.workspace_path / "project").mkdir()
        services = h.app.state.services
        services.perception.processes = WindowsProcessObserver(FakeProcessApi())
        factory = FakeWorkerFactory()
        services.voice._worker_factory = factory
        launches = []

        async def launch(args, _ctx):
            launches.append(args)
            return {"app_id": "vscode", "process_id": 5150, "process_name": "Code.exe"}

        await services.skills.register(services.skills.require("windows.launch_app").manifest, launch)
        conversation_id = (await h.create_conversation())["id"]
        accepted = await h.post_message(conversation_id, objective)
        detail = await h.wait_for_turn(conversation_id, accepted["turn_id"])
        offer = detail["messages"][-1]
        approval_id = offer["delivery"]["approval_id"]
        approval = await services.tasks.get_approval(approval_id)
        assert approval is not None and approval.status == "pending"
        assert "Open VS Code" in offer["content"]
        if reply == "expired":
            await services.tasks.update_approval(approval_id, {"expires_at": "2001-01-01T00:00:00Z"})
        if reply == "changed":
            await services.db.execute(
                "UPDATE steps SET arguments_json = ? WHERE id = ?",
                (json.dumps({"app_id": "explorer", "workspace_path": "project"}), approval.step_id),
            )
        auth = await h.client.put("/api/v1/voice/microphone", headers=AUTH, json={"allowed": True})
        assert auth.status_code == 200
        start = await h.client.post(
            "/api/v1/voice/session/start", headers=AUTH, json={"conversation_id": conversation_id},
        )
        assert start.status_code == 200, start.text
        utterance = "Yes, or maybe no" if reply == "ambiguous" else "No" if reply == "No" else "Yes"
        worker = factory.workers[0]
        await worker.emit("transcript.final", {"utterance_id": "utt_1", "text": utterance, "speech_ms": 600})
        turn_id = (await services.repository.list_context_messages(conversation_id, 10))[-1].turn_id
        detail = await h.wait_for_turn(conversation_id, turn_id)
        assert len(launches) == (1 if reply == "Yes" else 0), detail
        if reply == "Yes":
            assert detail["messages"][-1]["delivery"]["task_status"] == "completed"
            for utterance_id in ("utt_1", "utt_2"):
                await worker.emit("transcript.final", {"utterance_id": utterance_id, "text": "Yes", "speech_ms": 600})
            followup = (await services.repository.list_context_messages(conversation_id, 10))[-1]
            detail = await h.wait_for_turn(conversation_id, followup.turn_id)
            assert len(launches) == 1 and "no pending action" in detail["messages"][-1]["content"]


async def _wait_for_status(h: Any, task_id: str, expected: str) -> dict[str, Any]:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + 5
    while loop.time() < deadline:
        response = await h.client.get(f"/api/v1/tasks/{task_id}", headers=AUTH)
        assert response.status_code == 200, response.text
        task = response.json()
        if task["status"] == expected:
            return task
        await asyncio.sleep(0.01)
    raise AssertionError(f"task {task_id} did not reach {expected}")


async def test_allowlisted_app_launch_uses_trusted_approval_and_fresh_verification(
    make_settings, fake_ollama: FakeOllama
) -> None:
    objective = "Open VS Code on the project folder"
    fake_ollama.queue(
        json_action(task_decision(objective, "focus")),
        json_action(
            plan(
                plan_step(
                    "open_project",
                    "windows.launch_app",
                    {"app_id": "vscode", "workspace_path": "project"},
                    {"type": "process_running", "process_name": "Code.exe"},
                    title="Open VS Code on project",
                )
            )
        ),
    )
    async with run_app(make_settings()) as h:
        (h.settings.workspace_path / "project").mkdir()
        services = h.app.state.services
        services.perception.processes = WindowsProcessObserver(FakeProcessApi())
        launches: list[dict[str, Any]] = []

        async def approved_launch(args: dict[str, Any], _ctx: Any) -> dict[str, Any]:
            launches.append(dict(args))
            return {
                "app_id": "vscode",
                "process_id": 5150,
                "process_name": "Code.exe",
            }

        manifest = services.skills.require("windows.launch_app").manifest
        await services.skills.register(manifest, approved_launch)
        conversation = await h.create_conversation()
        accepted = await h.post_message(
            conversation["id"], objective, "phase4-open-project"
        )
        detail = await h.wait_for_turn(conversation["id"], accepted["turn_id"])
        task_id = detail["messages"][-1]["delivery"]["task_id"]

        pending = (
            await h.client.get(
                f"/api/v1/approvals?task_id={task_id}&status=pending", headers=AUTH
            )
        ).json()
        assert len(pending) == 1
        approval = pending[0]
        assert approval["capability"] == "app.launch"
        assert approval["risk"] == "R2"
        assert launches == []

        presence_approval = h.app.state.services.presence.snapshot()["detail"]["approval"]
        assert presence_approval["arguments"] == {
            "app_id": "vscode",
            "workspace_path": "project",
        }
        assert presence_approval["capability"] == "app.launch"

        decided = await h.client.post(
            f"/api/v1/approvals/{approval['id']}/decision",
            headers=AUTH,
            json={"decision": "approved"},
        )
        assert decided.status_code == 200, decided.text
        final = await _wait_for_status(h, task_id, "completed")

        assert launches == [{"app_id": "vscode", "workspace_path": "project"}]
        assert final["plan"]["steps"][0]["status"] == "verified"
        timeline = (
            await h.client.get(f"/api/v1/tasks/{task_id}/timeline", headers=AUTH)
        ).json()
        event_types = [event["type"] for event in timeline["events"]]
        assert "approval.requested" in event_types
        assert "approval.decided" in event_types
        assert "verification.completed" in event_types


async def test_workspace_process_start_is_approved_and_verified_by_pid(
    make_settings, fake_ollama: FakeOllama
) -> None:
    objective = "Start the project server"
    fake_ollama.queue(
        json_action(task_decision(objective, "focus")),
        json_action(
            plan(
                plan_step(
                    "start_server",
                    "windows.start_process",
                    {
                        "runtime": "node",
                        "workspace_path": "project/server.js",
                        "arguments": ["--port", "4173"],
                    },
                    {"type": "process_running", "process_name": "node.exe"},
                    title="Start project server",
                )
            )
        ),
    )
    async with run_app(make_settings()) as h:
        project = h.settings.workspace_path / "project"
        project.mkdir()
        (project / "server.js").write_text("// test fixture\n", encoding="utf-8")
        services = h.app.state.services
        services.perception.processes = WindowsProcessObserver(FakeProcessApi())
        starts: list[dict[str, Any]] = []

        async def approved_start(args: dict[str, Any], _ctx: Any) -> dict[str, Any]:
            starts.append(dict(args))
            return {
                "runtime": args["runtime"],
                "process_id": 8181,
                "process_name": "node.exe",
                "workspace_path": args["workspace_path"],
            }

        manifest = services.skills.require("windows.start_process").manifest
        await services.skills.register(manifest, approved_start)
        conversation = await h.create_conversation()
        accepted = await h.post_message(
            conversation["id"], objective, "phase4-start-project-process"
        )
        detail = await h.wait_for_turn(conversation["id"], accepted["turn_id"])
        task_id = detail["messages"][-1]["delivery"]["task_id"]
        approvals = (
            await h.client.get(
                f"/api/v1/approvals?task_id={task_id}&status=pending", headers=AUTH
            )
        ).json()
        assert len(approvals) == 1
        assert approvals[0]["capability"] == "process.manage"
        assert approvals[0]["risk"] == "R2"
        assert starts == []

        decision = await h.client.post(
            f"/api/v1/approvals/{approvals[0]['id']}/decision",
            headers=AUTH,
            json={"decision": "approved"},
        )
        assert decision.status_code == 200, decision.text
        task = await _wait_for_status(h, task_id, "completed")

        assert starts == [
            {
                "runtime": "node",
                "workspace_path": "project/server.js",
                "arguments": ["--port", "4173"],
            }
        ]
        assert task["plan"]["steps"][0]["status"] == "verified"
