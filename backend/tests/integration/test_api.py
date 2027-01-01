from __future__ import annotations

import json
import os
import time

from fixtures.fake_ollama import (
    FakeOllama,
    error_action,
    json_action,
    stream_action,
    stream_error_action,
)
from helpers import (
    AUTH,
    TEST_TOKEN,
    decision,
    plan,
    run_app,
    task_decision,
    write_step,
)

from sora.config import Settings
from sora.engines.cognitive.personality import STYLE_DIRECTIVES
from sora.engines.perception.windows import ForegroundWindow, WindowsPerceptionUnavailable


async def test_health_is_public_and_reports_model_state(make_settings, fake_ollama: FakeOllama) -> None:
    async with run_app(make_settings()) as h:
        health = await h.client.get("/api/v1/health")
        assert health.status_code == 200
        body = health.json()
        assert body["status"] == "ok"
        assert body["database"] == "ok"
        assert body["version"] == "0.1.0"
        assert body["model"]["configured_model"] == "qwen3.5:4b"
        assert body["model"]["runtime_reachable"] is True
        assert body["model"]["available"] is True
        assert body["model"]["runtime_version"] == "0.0.0-fake"


async def test_protected_routes_require_bearer_token(make_settings) -> None:
    async with run_app(make_settings()) as h:
        for method, path in [
            ("get", "/api/v1/conversations"),
            ("get", "/api/v1/system/info"),
            ("get", "/api/v1/system/foreground-window"),
            ("get", f"/api/v1/artifacts/screenshots/{'a' * 32}"),
            ("get", "/api/v1/models"),
            ("post", "/api/v1/models/probe"),
            ("get", "/api/v1/tasks"),
            ("get", "/api/v1/approvals"),
            ("get", "/api/v1/skills"),
            ("get", "/api/v1/audit"),
            ("get", "/api/v1/audit/verify"),
        ]:
            response = await getattr(h.client, method)(path)
            assert response.status_code == 401
            error = response.json()["error"]
            assert error["code"] == "UNAUTHORIZED"
            assert error["retryable"] is False
            assert error["trace_id"].startswith("err_")
            assert response.headers["www-authenticate"] == "Bearer"

        wrong = await h.client.get(
            "/api/v1/conversations", headers={"Authorization": "Bearer definitely-wrong"}
        )
        assert wrong.status_code == 401
        assert wrong.json()["error"]["code"] == "UNAUTHORIZED"


async def test_system_info_reports_voice_mvp_limits(make_settings) -> None:
    async with run_app(make_settings()) as h:
        info = await h.client.get("/api/v1/system/info", headers=AUTH)
        assert info.status_code == 200
        body = info.json()
        assert body["app"] == "SORA"
        assert body["phase"] == "windows_control_in_progress"
        assert body["task_execution_enabled"] is True
        assert body["voice_enabled"] is True
        assert body["max_user_message_chars"] == 8000
        assert body["workspace_root"] == str(h.settings.workspace_path)
        assert h.settings.workspace_path.is_dir()

        models = await h.client.get("/api/v1/models", headers=AUTH)
        assert models.status_code == 200
        model_body = models.json()
        assert model_body["model_available"] is True
        assert model_body["installed_models"] == ["qwen3.5:4b"]


async def test_foreground_window_is_protected_and_returns_bounded_observation(make_settings) -> None:
    async with run_app(make_settings()) as h:
        class FakeWindowObserver:
            async def observe(self) -> ForegroundWindow:
                return ForegroundWindow(
                    title="SORA - Workspace",
                    process_id=1234,
                    process_name="notepad.exe",
                )

        h.app.state.services.windows = FakeWindowObserver()
        response = await h.client.get("/api/v1/system/foreground-window", headers=AUTH)

        assert response.status_code == 200
        body = response.json()
        assert body["title"] == "SORA - Workspace"
        assert body["process_id"] == 1234
        assert body["process_name"] == "notepad.exe"
        assert body["observed_at"].endswith("Z")


async def test_foreground_window_reports_unsupported_host(make_settings) -> None:
    async with run_app(make_settings()) as h:
        class UnavailableWindowObserver:
            async def observe(self) -> ForegroundWindow:
                raise WindowsPerceptionUnavailable("Foreground-window inspection requires Windows.")

        h.app.state.services.windows = UnavailableWindowObserver()
        response = await h.client.get("/api/v1/system/foreground-window", headers=AUTH)

        assert response.status_code == 503
        assert response.json()["error"]["code"] == "WINDOW_OBSERVATION_UNAVAILABLE"


async def test_screenshot_artifact_route_is_authenticated_and_expires(make_settings) -> None:
    settings = make_settings()
    async with run_app(settings) as h:
        artifact_id = "a" * 32
        artifact_path = (
            settings.data_dir / "artifacts" / "screenshots" / f"{artifact_id}.png"
        )
        artifact_path.parent.mkdir(parents=True, exist_ok=True)
        png = b"\x89PNG\r\n\x1a\nphase4-test"
        artifact_path.write_bytes(png)

        response = await h.client.get(
            f"/api/v1/artifacts/screenshots/{artifact_id}", headers=AUTH
        )
        assert response.status_code == 200
        assert response.headers["content-type"] == "image/png"
        assert response.content == png

        unauthorized = await h.client.get(
            f"/api/v1/artifacts/screenshots/{artifact_id}"
        )
        assert unauthorized.status_code == 401

        expired_id = "b" * 32
        expired_path = artifact_path.with_name(f"{expired_id}.png")
        expired_path.write_bytes(png)
        old_time = time.time() - 86_401
        os.utime(expired_path, (old_time, old_time))
        expired = await h.client.get(
            f"/api/v1/artifacts/screenshots/{expired_id}", headers=AUTH
        )
        assert expired.status_code == 404


async def test_model_probe_endpoint(make_settings, fake_ollama: FakeOllama) -> None:
    fake_ollama.queue(json_action({"status": "ready"}))
    async with run_app(make_settings()) as h:
        response = await h.client.post("/api/v1/models/probe", headers=AUTH)
        assert response.status_code == 200
        body = response.json()
        assert body["ok"] is True
        assert body["structured_output_ok"] is True
        assert body["installed"] is True


async def test_converse_turn_streams_and_persists(make_settings, fake_ollama: FakeOllama) -> None:
    fake_ollama.queue(
        json_action(decision("converse", "casual")),
        stream_action("Hello", ", ", "world."),
    )
    async with run_app(make_settings()) as h:
        conversation = await h.create_conversation()
        accepted = await h.post_message(conversation["id"], "Hi Sora", "client-1")
        assert accepted["duplicate"] is False
        assert accepted["user_message"]["role"] == "user"
        assert accepted["user_message"]["content"] == "Hi Sora"

        detail = await h.wait_for_turn(conversation["id"], accepted["turn_id"])
        assert [m["role"] for m in detail["messages"]] == ["user", "assistant"]
        assistant = detail["messages"][1]
        assert assistant["content"] == "Hello, world."
        assert assistant["status"] == "complete"
        assert assistant["route"] == "converse"
        assert assistant["mode"] == "casual"
        assert assistant["delivery"] == {
            "mode": "casual",
            "route": "converse",
            "voice_profile_id": None,
            "spoken": False,
        }
        assert detail["title"] == "Hi Sora"

        assert len(fake_ollama.requests) == 2
        decision_request = fake_ollama.requests[0]["payload"]
        assert decision_request["stream"] is False
        assert [m["role"] for m in decision_request["messages"]] == ["system", "user"]
        assert "routing layer" in decision_request["messages"][0]["content"]

        stream_request = fake_ollama.requests[1]["payload"]
        assert stream_request["stream"] is True
        system_prompt = stream_request["messages"][0]["content"]
        assert "CONVERSATIONAL MODE" in system_prompt
        assert "MODE FOR THIS TURN: casual" in system_prompt
        assert STYLE_DIRECTIVES["casual"] in system_prompt
        assert stream_request["messages"][1] == {"role": "user", "content": "Hi Sora"}


async def test_mode_override_wins_and_can_be_cleared(make_settings, fake_ollama: FakeOllama) -> None:
    fake_ollama.queue(
        json_action(decision("converse", "casual")),
        stream_action("Focused answer."),
    )
    async with run_app(make_settings()) as h:
        conversation = await h.create_conversation()
        patched = await h.client.patch(
            f"/api/v1/conversations/{conversation['id']}",
            headers=AUTH,
            json={"mode_override": "focus"},
        )
        assert patched.status_code == 200
        assert patched.json()["mode_override"] == "focus"

        accepted = await h.post_message(conversation["id"], "Explain this briefly", "client-1")
        detail = await h.wait_for_turn(conversation["id"], accepted["turn_id"])
        assistant = detail["messages"][-1]
        assert assistant["mode"] == "focus"
        assert assistant["delivery"]["mode"] == "focus"
        system_prompt = fake_ollama.requests[1]["payload"]["messages"][0]["content"]
        assert "MODE FOR THIS TURN: focus" in system_prompt
        assert STYLE_DIRECTIVES["focus"] in system_prompt

        cleared = await h.client.patch(
            f"/api/v1/conversations/{conversation['id']}",
            headers=AUTH,
            json={"mode_override": "auto"},
        )
        assert cleared.status_code == 200
        assert cleared.json()["mode_override"] is None


async def test_task_route_executes_validated_plan_and_verifies(
    make_settings, fake_ollama: FakeOllama
) -> None:
    objective = "Create notes.txt in the workspace with the word hello"
    fake_ollama.queue(
        json_action(task_decision(objective, "focus")),
        json_action(
            plan(
                write_step("write_notes", "notes.txt", "hello from SORA", expect_text="hello")
            )
        ),
    )
    async with run_app(make_settings()) as h:
        conversation = await h.create_conversation()
        accepted = await h.post_message(conversation["id"], objective, "client-task")
        detail = await h.wait_for_turn(conversation["id"], accepted["turn_id"])
        assistant = detail["messages"][-1]
        assert assistant["route"] == "task"
        assert assistant["mode"] == "focus"
        assert assistant["status"] == "complete"
        assert "Done." in assistant["content"]
        assert "Verified steps (1 of 1)" in assistant["content"]
        delivery = assistant["delivery"]
        assert delivery["task_execution_enabled"] is True
        assert delivery["task_final"] is True
        assert delivery["task_status"] == "completed"
        assert delivery["task_id"].startswith("tsk_")
        # Turn decision + planner proposal, both non-streaming structured calls.
        assert len(fake_ollama.requests) == 2
        assert all(request["payload"]["stream"] is False for request in fake_ollama.requests)
        # The skill actually ran in the workspace and was independently verified.
        target = h.settings.workspace_path / "notes.txt"
        assert target.read_text(encoding="utf-8") == "hello from SORA"

        task = await h.client.get(f"/api/v1/tasks/{delivery['task_id']}", headers=AUTH)
        assert task.status_code == 200
        task_body = task.json()
        assert task_body["status"] == "completed"
        assert task_body["tool_calls_used"] == 1
        assert task_body["plan"]["version"] == 1
        assert task_body["plan"]["steps"][0]["status"] == "verified"

        timeline = await h.client.get(
            f"/api/v1/tasks/{delivery['task_id']}/timeline", headers=AUTH
        )
        assert timeline.status_code == 200
        types = [event["type"] for event in timeline.json()["events"]]
        for expected in (
            "task.created",
            "planning.started",
            "plan.created",
            "security.evaluated",
            "tool_call.started",
            "tool_call.completed",
            "observation.recorded",
            "verification.completed",
            "step.completed",
            "task.completed",
        ):
            assert expected in types, types

        audit = await h.client.get("/api/v1/audit/verify", headers=AUTH)
        assert audit.status_code == 200
        assert audit.json()["ok"] is True
        assert audit.json()["records"] > 5




async def test_duplicate_client_message_id_is_idempotent(make_settings, fake_ollama: FakeOllama) -> None:
    fake_ollama.queue(
        json_action(decision("converse", "casual")),
        stream_action("Only once."),
    )
    async with run_app(make_settings()) as h:
        conversation = await h.create_conversation()
        first = await h.post_message(conversation["id"], "Hello", "same-key")
        await h.wait_for_turn(conversation["id"], first["turn_id"])
        requests_before = len(fake_ollama.requests)

        second = await h.post_message(conversation["id"], "Hello again?", "same-key")
        assert second["duplicate"] is True
        assert second["user_message"]["id"] == first["user_message"]["id"]
        assert second["turn_id"] == first["turn_id"]
        assert second["user_message"]["content"] == "Hello"
        assert len(fake_ollama.requests) == requests_before

        detail = (
            await h.client.get(f"/api/v1/conversations/{conversation['id']}", headers=AUTH)
        ).json()
        assert [m["role"] for m in detail["messages"]] == ["user", "assistant"]
        assert detail["messages"][1]["content"] == "Only once."


async def test_invalid_structured_decision_is_repaired_and_turn_succeeds(
    make_settings, fake_ollama: FakeOllama
) -> None:
    fake_ollama.queue(
        json_action(decision("task", "focus", None)),
        json_action(decision("converse", "supportive")),
        stream_action("Recovered."),
    )
    async with run_app(make_settings()) as h:
        conversation = await h.create_conversation()
        accepted = await h.post_message(conversation["id"], "I feel stuck", "client-repair")
        detail = await h.wait_for_turn(conversation["id"], accepted["turn_id"])
        assistant = detail["messages"][-1]
        assert assistant["status"] == "complete"
        assert assistant["content"] == "Recovered."
        assert assistant["mode"] == "supportive"
        assert len(fake_ollama.requests) == 3
        repair_messages = fake_ollama.requests[1]["payload"]["messages"]
        assert repair_messages[-1]["role"] == "user"
        assert "did not satisfy the schema" in repair_messages[-1]["content"]


async def test_model_failure_is_persisted_and_excluded_from_later_context(
    make_settings, fake_ollama: FakeOllama
) -> None:
    fake_ollama.queue(error_action("ollama exploded", 500))
    async with run_app(make_settings()) as h:
        conversation = await h.create_conversation()
        accepted = await h.post_message(conversation["id"], "First message", "client-1")
        detail = await h.wait_for_turn(conversation["id"], accepted["turn_id"])
        failed = detail["messages"][-1]
        assert failed["role"] == "assistant"
        assert failed["status"] == "error"
        assert failed["content"] == ""
        assert failed["error"]["code"] == "MODEL_REQUEST_FAILED"
        assert failed["error"]["retryable"] is True

        fake_ollama.queue(
            json_action(decision("converse", "casual")),
            stream_action("Fine now."),
        )
        second = await h.post_message(conversation["id"], "Second message", "client-2")
        detail = await h.wait_for_turn(conversation["id"], second["turn_id"])
        assert detail["messages"][-1]["status"] == "complete"
        assert detail["messages"][-1]["content"] == "Fine now."

        stream_request = fake_ollama.requests[-1]["payload"]
        assert [m["role"] for m in stream_request["messages"]] == ["system", "user", "user"]
        assert [m["content"] for m in stream_request["messages"][1:]] == [
            "First message",
            "Second message",
        ]
        assert "ollama exploded" not in json.dumps(stream_request)


async def test_stream_failure_midway_keeps_partial_text_as_error_message(
    make_settings, fake_ollama: FakeOllama
) -> None:
    fake_ollama.queue(
        json_action(decision("converse", "casual")),
        stream_error_action(["Partial ", "answer"], "connection lost"),
    )
    async with run_app(make_settings()) as h:
        conversation = await h.create_conversation()
        accepted = await h.post_message(conversation["id"], "Tell me something", "client-stream")
        detail = await h.wait_for_turn(conversation["id"], accepted["turn_id"])
        assistant = detail["messages"][-1]
        assert assistant["status"] == "error"
        assert assistant["content"] == "Partial answer"
        assert assistant["error"]["code"] == "MODEL_REQUEST_FAILED"
        assert "connection lost" in assistant["error"]["message"]


async def test_model_unavailable_produces_honest_error(make_settings, fake_ollama: FakeOllama) -> None:
    settings: Settings = make_settings(
        ollama_base_url="http://127.0.0.1:9",
        model_connect_timeout_seconds=0.3,
        model_read_timeout_seconds=1.0,
    )
    async with run_app(settings) as h:
        health = await h.client.get("/api/v1/health")
        assert health.status_code == 200
        assert health.json()["model"]["runtime_reachable"] is False
        assert health.json()["model"]["available"] is False

        models = await h.client.get("/api/v1/models", headers=AUTH)
        assert models.status_code == 200
        assert models.json()["model_available"] is False
        assert models.json()["error"]

        probe = await h.client.post("/api/v1/models/probe", headers=AUTH)
        assert probe.status_code == 200
        assert probe.json()["ok"] is False

        conversation = await h.create_conversation()
        accepted = await h.post_message(conversation["id"], "Hello?", "client-offline")
        detail = await h.wait_for_turn(conversation["id"], accepted["turn_id"])
        assistant = detail["messages"][-1]
        assert assistant["status"] == "error"
        assert assistant["error"]["code"] == "MODEL_UNAVAILABLE"
        assert "Ollama" in assistant["error"]["message"]


async def test_request_validation_and_not_found_errors_use_envelope(make_settings) -> None:
    async with run_app(make_settings(max_user_message_chars=20)) as h:
        missing = await h.client.get("/api/v1/conversations/cnv_missing", headers=AUTH)
        assert missing.status_code == 404
        assert missing.json()["error"]["code"] == "NOT_FOUND"

        conversation = await h.create_conversation()
        empty = await h.client.post(
            f"/api/v1/conversations/{conversation['id']}/messages",
            headers=AUTH,
            json={"content": "   ", "client_message_id": "c-empty"},
        )
        assert empty.status_code == 422
        assert empty.json()["error"]["code"] == "INVALID_MESSAGE"

        too_long = await h.client.post(
            f"/api/v1/conversations/{conversation['id']}/messages",
            headers=AUTH,
            json={"content": "x" * 21, "client_message_id": "c-long"},
        )
        assert too_long.status_code == 422
        assert too_long.json()["error"]["code"] == "MESSAGE_TOO_LONG"
        assert too_long.json()["error"]["details"] == {"limit": 20, "length": 21}

        invalid_body = await h.client.post(
            f"/api/v1/conversations/{conversation['id']}/messages",
            headers=AUTH,
            json={"content": "hello"},
        )
        assert invalid_body.status_code == 422
        error = invalid_body.json()["error"]
        assert error["code"] == "VALIDATION_ERROR"
        assert error["details"]["errors"][0]["loc"][-1] == "client_message_id"

        bad_mode = await h.client.patch(
            f"/api/v1/conversations/{conversation['id']}",
            headers=AUTH,
            json={"mode_override": "angry"},
        )
        assert bad_mode.status_code == 422
        assert bad_mode.json()["error"]["code"] == "VALIDATION_ERROR"

        not_found_message = await h.client.post(
            "/api/v1/conversations/cnv_missing/messages",
            headers=AUTH,
            json={"content": "hello", "client_message_id": "c-1"},
        )
        assert not_found_message.status_code == 404

        detail = await h.client.get(
            f"/api/v1/conversations/{conversation['id']}", headers=AUTH
        )
        assert detail.status_code == 200
        assert detail.json()["messages"] == []


async def test_conversation_list_and_detail_shape(make_settings) -> None:
    async with run_app(make_settings()) as h:
        created = await h.create_conversation()
        await h.client.patch(
            f"/api/v1/conversations/{created['id']}", headers=AUTH, json={"mode_override": "excited"}
        )
        listing = await h.client.get("/api/v1/conversations", headers=AUTH)
        assert listing.status_code == 200
        items = listing.json()
        assert len(items) == 1
        assert items[0]["id"] == created["id"]
        assert items[0]["mode_override"] == "excited"

        detail = await h.client.get(f"/api/v1/conversations/{created['id']}", headers=AUTH)
        assert detail.status_code == 200
        body = detail.json()
        assert body["messages"] == []
        assert body["last_event_seq"] >= 1
