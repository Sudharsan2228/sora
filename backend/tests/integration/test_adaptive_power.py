from __future__ import annotations

import asyncio

from fixtures.fake_ollama import json_action
from helpers import AUTH, plan, plan_step, run_app, task_decision, write_step
from voice_fakes import FakeWorkerFactory

POWER = "/api/v1/system/power"
VOICE = "/api/v1/voice/session/start"
MICROPHONE = "/api/v1/voice/microphone"


async def test_gaming_stops_voice_and_blocks_inference_without_unloading_shared_model(make_settings):
    async with run_app(make_settings(voice_enabled=True)) as h:
        services = h.app.state.services
        factory = FakeWorkerFactory()
        services.voice._worker_factory = factory
        conversation = await h.create_conversation()
        session = {"conversation_id": conversation["id"]}
        assert (await h.client.put(POWER, json={"mode": "gaming"})).status_code == 401
        assert (await h.client.post(VOICE, headers=AUTH, json=session)).status_code == 200
        worker = factory.current
        status = await h.client.put(POWER, headers=AUTH, json={"mode": "gaming"})
        assert status.status_code == 200, status.text
        assert status.json()["model_release"] == "shared_not_unloaded"
        assert status.json()["settled"] is True
        assert worker.close_calls == [True]
        assert any(command == "session.stop" for command, _ in worker.calls)
        assert (await h.client.put(POWER, headers=AUTH, json={"mode": "gaming"})).json() == status.json()
        assert (await h.client.post(VOICE, headers=AUTH, json=session)).status_code == 409
        assert (await h.client.post("/api/v1/models/probe", headers=AUTH)).status_code == 409
        assert len(factory.workers) == 1
        response = await h.client.post(
            f"/api/v1/conversations/{conversation['id']}/messages",
            headers=AUTH, json={"content": "hello", "client_message_id": "gaming-block"},
        )
        assert response.status_code == 409

        assert (await h.client.put(MICROPHONE, headers=AUTH, json={"allowed": False})).status_code == 200
        assert (await h.client.put(POWER, headers=AUTH, json={"mode": "normal"})).status_code == 200
        assert (await h.client.post(VOICE, headers=AUTH, json=session)).status_code == 409
        assert len(factory.workers) == 1
        assert (await h.client.put(MICROPHONE, headers=AUTH, json={"allowed": True})).status_code == 200
        assert (await h.client.post(VOICE, headers=AUTH, json=session)).status_code == 200
        assert len(factory.workers) == 2


async def test_deep_sleep_defers_during_active_voice(make_settings):
    async with run_app(make_settings(voice_enabled=True)) as h:
        factory = FakeWorkerFactory()
        h.app.state.services.voice._worker_factory = factory
        assert (await h.client.post(VOICE, headers=AUTH, json={})).status_code == 200
        deep = await h.client.put(POWER, headers=AUTH, json={"mode": "deep_sleep"})
        assert deep.json()["settled"] is False
        assert factory.current.connected
        assert (await h.client.post("/api/v1/voice/session/stop", headers=AUTH)).status_code == 200
        deep = await h.client.put(POWER, headers=AUTH, json={"mode": "deep_sleep"})
        assert deep.json()["settled"] is True
        assert factory.current.closed


async def test_gaming_waits_for_running_write_and_preserves_delete_approval(make_settings, fake_ollama):
    started = asyncio.Event()
    finish_write = asyncio.Event()
    write = write_step("write", "project.txt", "saved")
    delete = plan_step(
        "remove", "fs.delete_path", {"path": "project.txt"},
        {"type": "path_missing", "path": "project.txt"}, depends_on=["write"],
    )
    objective = "Write project.txt, then delete it"
    fake_ollama.queue(json_action(task_decision(objective, "focus")), json_action(plan(write, delete)))
    async with run_app(make_settings()) as h:
        services = h.app.state.services
        builtin = services.skills.require("fs.write_text")
        target = h.settings.workspace_path / "project.txt"

        async def delayed_write(args, ctx):
            started.set()
            await finish_write.wait()
            return await builtin.handler(args, ctx)

        await services.skills.register(builtin.manifest, delayed_write)
        conversation = await h.create_conversation()
        accepted = await h.post_message(conversation["id"], objective, "gaming-checkpoint")
        try:
            await asyncio.wait_for(started.wait(), 5)
            game = await h.client.put(POWER, headers=AUTH, json={"mode": "gaming"})
            assert game.json()["settled"] is False
            assert not target.exists()
        finally:
            finish_write.set()

        task_id = (await services.tasks.list_tasks(conversation_id=conversation["id"]))[0].id
        async with asyncio.timeout(5):
            while True:
                game = await h.client.put(POWER, headers=AUTH, json={"mode": "gaming"})
                if game.json()["settled"]:
                    break
                await asyncio.sleep(0.02)
        assert (await services.tasks.get_task(task_id)).status == "paused"
        assert target.read_text() == "saved"
        task = (await h.client.get(f"/api/v1/tasks/{task_id}", headers=AUTH)).json()
        assert task["plan"]["steps"][0]["status"] == "verified"
        assert task["plan"]["steps"][1]["status"] == "pending"

        await h.client.put(POWER, headers=AUTH, json={"mode": "normal"})
        await h.wait_for_turn(conversation["id"], accepted["turn_id"])
        pending = await services.tasks.list_approvals(task_id=task_id, status="pending")
        assert len(pending) == 1
        assert (await h.client.put(POWER, headers=AUTH, json={"mode": "gaming"})).json()["settled"]
        still_pending = await services.tasks.list_approvals(task_id=task_id, status="pending")
        assert [approval.id for approval in still_pending] == [pending[0].id]
        assert target.exists()
