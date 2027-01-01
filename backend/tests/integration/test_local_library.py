import asyncio

from fixtures.fake_ollama import json_action, stream_action
from helpers import AUTH, run_app


async def test_memory_survives_restart_and_only_relevant_unshadowed_data_enters_turn(make_settings, fake_ollama):
    settings = make_settings()
    async with run_app(settings) as h:
        conversation = await h.create_conversation()
        cid = conversation["id"]
        assert (await h.client.get("/api/v1/memory")).status_code == 401
        for method in ("PUT", "DELETE"):
            preflight = await h.client.options("/api/v1/memory/example", headers={
                "Origin": "http://tauri.localhost", "Access-Control-Request-Method": method,
                "Access-Control-Request-Headers": "authorization,content-type",
            })
            assert preflight.status_code == 200
        values = [
            {"label": "Editor", "value": "Vim"},
            {"label": "Editor", "value": "VS Code", "conversation_id": cid},
            {"label": "Editor color", "value": "amber", "sensitivity": "private"},
            {"label": "Favorite breakfast", "value": "oatmeal"},
        ]
        ids = []
        for value in values:
            response = await h.client.post("/api/v1/memory", headers=AUTH, json=value)
            assert response.status_code == 200, response.text
            ids.append(response.json()["id"])
        rejected = await h.client.post("/api/v1/memory", headers=AUTH,
                                       json={"label": "API key", "value": "do-not-store"})
        assert rejected.status_code == 422

    async with run_app(settings) as h:
        fake_ollama.queue(
            json_action({"route": "converse", "mode": "focus", "objective": None, "confidence": 1}),
            stream_action("Use VS Code."),
        )
        accepted = await h.post_message(cid, "Which editor do I prefer?", "memory-editor")
        conversation = await h.wait_for_turn(cid, accepted["turn_id"])
        delivery = conversation["messages"][-1]["delivery"]
        assert [source["id"] for source in delivery["memory_sources"]] == [ids[1]]
        prompt = fake_ollama.requests[-1]["payload"]["messages"][0]["content"]
        assert "VS Code" in prompt
        assert not any(value in prompt for value in ("Vim", "oatmeal", "amber"))
        assert (await h.client.delete(f"/api/v1/memory/{ids[1]}", headers=AUTH)).status_code == 204
        retrieved = await h.app.state.services.memory.retrieve("editor", cid)
        assert [item.value for item in retrieved] == ["Vim"]


async def test_memory_draft_waits_for_review_and_can_replace_an_older_fact(make_settings, fake_ollama):
    async with run_app(make_settings()) as h:
        cid = (await h.create_conversation())["id"]
        old = {"kind": "fact", "label": "Editor", "value": "Vim", "conversation_id": cid}
        assert (await h.client.post("/api/v1/memory", headers=AUTH, json=old)).status_code == 200
        fake_ollama.queue(json_action({"kind": "fact", "label": "Editor", "value": "VS Code"}))
        accepted = await h.post_message(cid, "Remember that my editor is VS Code.", "draft-editor")
        reply = (await h.wait_for_turn(cid, accepted["turn_id"]))["messages"][-1]
        assert "drafted a memory" in reply["content"]
        items = (await h.client.get("/api/v1/memory", params={"conversation_id": cid}, headers=AUTH)).json()
        draft = next(item for item in items if item["approval_state"] == "pending")
        assert draft["source"] == "inferred" and draft["confidence"] == 0.5
        store = h.app.state.services.memory
        assert [item.value for item in await store.retrieve("editor", cid)] == ["Vim"]
        reviewed = await h.client.put(
            f"/api/v1/memory/{draft['id']}", headers=AUTH, json={**old, "value": "VS Code"},
        )
        assert reviewed.status_code == 200, reviewed.text
        assert reviewed.json()["source_id"] == draft["source_id"]
        assert [item.value for item in await store.retrieve("editor", cid)] == ["VS Code"]


async def test_sqlite_vector_retrieves_synonyms_without_keyword_match(make_settings):
    async with run_app(make_settings()) as h:
        cid = (await h.create_conversation())["id"]
        store = h.app.state.services.memory
        if not store.db.vector_search_available:
            import pytest

            pytest.skip("SQLite extensions are unavailable in this Python build")

        async def embed(_model, text):
            return [1.0, 0.0, 0.0] if text.startswith("Other") else [1.0, 0.0]

        store.model, store.embed = "test-model", embed
        for label, value, sensitivity in (
            ("Editor", "VS Code", "normal"),
            ("Private", "Vim", "private"),
            ("Other", "Different dimension", "normal"),
        ):
            response = await h.client.post(
                "/api/v1/memory", headers=AUTH, json={"label": label, "value": value, "sensitivity": sensitivity},
            )
            assert response.status_code == 200, response.text
        assert [item.label for item in await store.retrieve("IDE", cid)] == ["Editor"]


async def test_document_draft_and_conversation_episode_keep_distinct_sources(make_settings, fake_ollama):
    settings = make_settings()
    async with run_app(settings) as h:
        cid = (await h.create_conversation())["id"]
        (settings.workspace_path / "project.md").write_text("Release branch: winter", encoding="utf-8")
        endpoint = "/api/v1/memory/document-drafts"
        invalid = await h.client.post(endpoint, headers=AUTH, json={"path": "../project.md", "conversation_id": cid})
        assert invalid.status_code == 422
        fake_ollama.queue(json_action({"kind": "fact", "label": "Release branch", "value": "winter"}))
        result = await h.client.post(endpoint, headers=AUTH, json={"path": "project.md", "conversation_id": cid})
        assert result.status_code == 201, result.text
        draft = result.json()
        assert (draft["source"], draft["source_id"], draft["approval_state"]) == ("document", "project.md", "pending")
        store = h.app.state.services.memory
        assert await store.retrieve("release branch", cid) == []

        episode = await h.client.post("/api/v1/memory/conversation-episodes", headers=AUTH, json={
            "conversation_id": cid, "label": "Release retro", "value": "Build passed on Friday.",
        })
        assert episode.status_code == 201, episode.text
        assert episode.json()["source"] == "conversation"
        early_recall = await h.client.get("/api/v1/memory/search", headers=AUTH, params={"q": "retro"})
        assert early_recall.json() == []
        recall = await h.client.get("/api/v1/memory/search", headers=AUTH, params={"q": "retro", "conversation_id": cid})
        assert [item["source_id"] for item in recall.json()] == [cid]


async def test_reviewed_workflow_runs_generic_steps_and_can_roll_back(make_settings, fake_ollama):
    settings = make_settings()
    async with run_app(settings) as h:
        conversation = await h.create_conversation()
        (settings.workspace_path / "guide.md").write_text("Read notes.txt in the workspace.", encoding="utf-8")
        (settings.workspace_path / "notes.txt").write_text("local notes", encoding="utf-8")
        draft = {"name": "Read project notes", "steps": [{"action": "read_text", "path": "notes.txt"}]}
        fake_ollama.queue(json_action(draft), json_action(draft))
        endpoint = "/api/v1/workflows"
        body = {"slug": "read_notes", "path": "guide.md"}
        first = await h.client.post(f"{endpoint}/candidates", headers=AUTH, json=body)
        assert first.status_code == 201, first.text
        one = first.json()
        assert one["sandbox_steps"] == 1
        second = await h.client.post(f"{endpoint}/candidates", headers=AUTH, json=body)
        assert second.status_code == 201, second.text
        two = second.json()
        assert (one["version"], two["version"]) == (1, 2)
        assert await h.app.state.services.tasks.list_tasks() == []

        run_body = {"conversation_id": conversation["id"], "review_hash": one["review_hash"]}
        route = f"{endpoint}/read_notes"
        assert (await h.client.post(f"{route}/1/runs", headers=AUTH, json=run_body)).status_code == 409
        assert (await h.client.put(f"{route}/1/review", headers=AUTH,
                                   json={"decision": "enable", "review_hash": "0" * 64})).status_code == 409
        for version in (one, two, one):
            review = await h.client.put(f"{route}/{version['version']}/review", headers=AUTH,
                                        json={"decision": "enable", "review_hash": version["review_hash"]})
            assert review.status_code == 200, review.text
        queued = await h.client.post(f"{route}/1/runs", headers=AUTH, json=run_body)
        assert queued.status_code == 202, queued.text
        task_id = queued.json()["id"]
        async with asyncio.timeout(5):
            while True:
                task = (await h.client.get(f"/api/v1/tasks/{task_id}", headers=AUTH)).json()
                if task["status"] == "completed":
                    break
                assert task["status"] not in {"blocked", "failed"}, task
                await asyncio.sleep(0.02)
        assert task["plan"]["steps"][0]["status"] == "verified"
        assert task["model_calls_used"] == 0
        assert (await h.client.put(f"{route}/1/review", headers=AUTH,
                                   json={"decision": "disable", "review_hash": one["review_hash"]})).status_code == 200
        assert (await h.client.post(f"{route}/1/runs", headers=AUTH, json=run_body)).status_code == 409


async def test_workflow_rejects_invented_paths_and_blocks_queued_run_after_disable(make_settings, fake_ollama):
    settings = make_settings()
    async with run_app(settings) as h:
        (settings.workspace_path / "guide.md").write_text("Read notes.txt.", encoding="utf-8")
        (settings.workspace_path / "notes.txt").write_text("Notes.", encoding="utf-8")
        wrong = json_action({"name": "Other file", "steps": [{"action": "read_text", "path": "other.txt"}]})
        correct = json_action({"name": "Notes", "steps": [{"action": "read_text", "path": "notes.txt"}]})
        fake_ollama.queue(wrong, correct)
        body = {"slug": "read_notes", "path": "guide.md"}
        response = await h.client.post("/api/v1/workflows/candidates", headers=AUTH, json=body)
        assert response.status_code == 422, response.text
        response = await h.client.post("/api/v1/workflows/candidates", headers=AUTH, json=body)
        assert response.status_code == 201, response.text
        review_hash = response.json()["review_hash"]
        version = "/api/v1/workflows/read_notes/1"
        review = {"decision": "enable", "review_hash": review_hash}
        assert (await h.client.put(version + "/review", headers=AUTH, json=review)).status_code == 200
        cid = (await h.create_conversation())["id"]
        runner = h.app.state.services.orchestrator
        runner.set_power_suspended(True)
        try:
            response = await h.client.post(version + "/runs", headers=AUTH, json={
                "conversation_id": cid, "review_hash": review_hash,
            })
            assert response.status_code == 202, response.text
            task_id = response.json()["id"]
            assert (await h.client.put(version + "/review", headers=AUTH,
                                       json={**review, "decision": "disable"})).status_code == 200
        finally:
            runner.set_power_suspended(False)
        async with asyncio.timeout(5):
            while (task := await runner.get_task(task_id)).status != "blocked":
                await asyncio.sleep(0.02)
        assert task.error_code == "WORKFLOW_DISABLED" and task.tool_calls_used == 0


async def test_workflow_rejects_model_write_proposal(make_settings, fake_ollama):
    settings = make_settings()
    async with run_app(settings) as h:
        (settings.workspace_path / "guide.md").write_text("Do something unsafe.", encoding="utf-8")
        proposal = json_action({"name": "Invalid", "steps": [{"action": "write_text", "path": "bad.txt"}]})
        fake_ollama.queue(proposal, proposal)
        response = await h.client.post("/api/v1/workflows/candidates", headers=AUTH,
                                       json={"slug": "bad_flow", "path": "guide.md"})
        assert response.status_code == 422
        assert not (settings.workspace_path / "bad.txt").exists()


async def test_background_dispatch_is_bounded_deduplicated_and_prioritizes_continuation(make_settings, monkeypatch):
    async with run_app(make_settings()) as h:
        runner = h.app.state.services.orchestrator
        releases = {key: asyncio.Event() for key in ("one", "two", "ordinary", "continue")}
        started: asyncio.Queue[str] = asyncio.Queue()

        async def run(task_id, *, drive_presence=False, background=False):
            assert background
            started.put_nowait(task_id)
            await releases[task_id].wait()

        monkeypatch.setattr(runner, "run_task", run)
        runner.submit_background("one", continuation=False)
        runner.submit_background("two", continuation=False)
        runner.submit_background("ordinary", continuation=False)
        runner.submit_background("ordinary", continuation=False)
        runner.submit_background("continue")
        async with asyncio.timeout(3):
            assert {await started.get(), await started.get()} == {"one", "two"}
            assert started.empty()
            releases["one"].set()
            assert await started.get() == "continue"
            releases["continue"].set()
            assert await started.get() == "ordinary"
            releases["two"].set()
            releases["ordinary"].set()
            await asyncio.gather(*runner._background)
        assert started.empty()
