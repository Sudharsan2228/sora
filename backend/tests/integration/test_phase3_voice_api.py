from __future__ import annotations

import asyncio
import json
from typing import Any

from fixtures.fake_ollama import FakeOllama, json_action, stream_action
from helpers import AUTH, decision, run_app
from voice_fakes import FakeWorkerFactory, make_profile_payload

from sora.voice.worker_client import VoiceWorkerError


async def _wait_for_voice_reply(
    h: Any, conversation_id: str, *, timeout: float = 5.0
) -> dict[str, Any]:
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        response = await h.client.get(
            f"/api/v1/conversations/{conversation_id}", headers=AUTH
        )
        assert response.status_code == 200, response.text
        detail = response.json()
        assistants = [
            message for message in detail["messages"] if message["role"] == "assistant"
        ]
        if assistants:
            return assistants[-1]
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError(f"No voice assistant reply arrived; detail={detail}")
        await asyncio.sleep(0.02)


async def _event_payloads(h: Any, event_type: str) -> list[dict[str, Any]]:
    rows = await h.app.state.services.db.fetchall(
        "SELECT payload_json FROM events WHERE type = ? ORDER BY seq ASC", (event_type,)
    )
    return [json.loads(row["payload_json"]) for row in rows]


async def test_voice_routes_require_auth(make_settings) -> None:
    async with run_app(make_settings()) as h:
        for method, path in [
            ("get", "/api/v1/voice/status"),
            ("get", "/api/v1/voice/settings"),
            ("get", "/api/v1/voice/profiles"),
            ("get", "/api/v1/voice/devices"),
            ("post", "/api/v1/voice/session/start"),
            ("post", "/api/v1/voice/interrupt"),
            ("get", "/api/v1/voice/metrics"),
        ]:
            response = await h.client.request(method, path)
            assert response.status_code == 401, (method, path, response.text)


async def test_voice_status_settings_and_validation_errors(make_settings) -> None:
    async with run_app(make_settings()) as h:
        status = await h.client.get("/api/v1/voice/status", headers=AUTH)
        assert status.status_code == 200, status.text
        body = status.json()
        assert body["enabled"] is True
        assert body["state"] == "idle"
        assert body["worker"]["connected"] is False
        assert body["session"]["active"] is False
        assert body["active_profile_id"] is None
        assert body["wake_word"] == {
            "enabled": False,
            "available": False,
            "code": "WAKE_WORD_UNAVAILABLE",
        }
        assert body["settings"]["echo_mode"] == "headset"
        assert body["settings"]["speed"] == 1.0

        settings = await h.client.get("/api/v1/voice/settings", headers=AUTH)
        assert settings.status_code == 200
        assert settings.json()["barge_in_enabled"] is True

        for payload, code in [
            ({}, "VOICE_SETTING_EMPTY"),
            ({"not_a_setting": 1}, "VOICE_SETTING_UNKNOWN"),
            ({"echo_mode": "laptop"}, "VOICE_SETTING_INVALID"),
            ({"speed": 9.0}, "VOICE_SETTING_INVALID"),
            ({"barge_in_enabled": "yes"}, "VOICE_SETTING_INVALID"),
        ]:
            response = await h.client.patch(
                "/api/v1/voice/settings", headers=AUTH, json=payload
            )
            assert response.status_code == 422, (payload, response.text)
            assert response.json()["error"]["code"] == code

        patched = await h.client.patch(
            "/api/v1/voice/settings",
            headers=AUTH,
            json={
                "echo_mode": "speaker",
                "barge_in_enabled": False,
                "output_volume": 0.6,
                "speed": 1.25,
                "input_device": None,
                "output_device": "Fake Headphones",
            },
        )
        assert patched.status_code == 200, patched.text
        result = patched.json()
        assert result["applied_to_worker"] is False
        # input_device was already None, so it is not reported as changed.
        assert set(result["changed"]) == {
            "echo_mode",
            "barge_in_enabled",
            "output_volume",
            "speed",
            "output_device",
        }
        assert result["settings"]["echo_mode"] == "speaker"
        assert result["settings"]["speed"] == 1.25
        assert result["settings"]["output_volume"] == 0.6

        # Settings persist across a fresh app instance on the same data dir.
        settings_obj = h.settings

    async with run_app(settings_obj) as h2:
        stored = await h2.client.get("/api/v1/voice/settings", headers=AUTH)
        assert stored.status_code == 200
        assert stored.json()["echo_mode"] == "speaker"
        assert stored.json()["speed"] == 1.25
        assert stored.json()["output_device"] == "Fake Headphones"


async def test_voice_profiles_devices_session_and_metrics_api(make_settings) -> None:
    async with run_app(make_settings()) as h:
        factory = FakeWorkerFactory()
        h.app.state.services.voice._worker_factory = factory
        data_dir = h.settings.data_dir

        payload = make_profile_payload(data_dir, profile_id="voice_primary", name="Primary Voice")
        created = await h.client.post("/api/v1/voice/profiles", headers=AUTH, json=payload)
        assert created.status_code == 201, created.text
        profile = created.json()
        assert profile["id"] == "voice_primary"
        assert profile["valid"] is True
        assert profile["active"] is False
        assert profile["consent_recorded"] is True

        duplicate = await h.client.post("/api/v1/voice/profiles", headers=AUTH, json=payload)
        assert duplicate.status_code == 409
        assert duplicate.json()["error"]["code"] == "VOICE_PROFILE_EXISTS"

        bad = dict(payload, id="voice_bad", consent_recorded=False)
        rejected = await h.client.post("/api/v1/voice/profiles", headers=AUTH, json=bad)
        assert rejected.status_code == 422
        assert rejected.json()["error"]["code"] == "VOICE_PROFILE_CONSENT"

        listed = await h.client.get("/api/v1/voice/profiles", headers=AUTH)
        assert listed.status_code == 200
        assert [item["id"] for item in listed.json()] == ["voice_primary"]

        fetched = await h.client.get("/api/v1/voice/profiles/voice_primary", headers=AUTH)
        assert fetched.status_code == 200
        assert fetched.json()["name"] == "Primary Voice"
        missing = await h.client.get("/api/v1/voice/profiles/nope", headers=AUTH)
        assert missing.status_code == 404

        updated = await h.client.patch(
            "/api/v1/voice/profiles/voice_primary",
            headers=AUTH,
            json={"name": "Renamed Voice", "version": 2, "speed": 1.1},
        )
        assert updated.status_code == 200, updated.text
        assert updated.json()["name"] == "Renamed Voice"
        assert updated.json()["version"] == 2
        assert updated.json()["speed"] == 1.1

        bad_update = await h.client.patch(
            "/api/v1/voice/profiles/voice_primary",
            headers=AUTH,
            json={"speed": 8.0},
        )
        assert bad_update.status_code == 422
        assert bad_update.json()["error"]["code"] == "VOICE_PROFILE_SPEED"

        activated = await h.client.post(
            "/api/v1/voice/profiles/voice_primary/activate", headers=AUTH
        )
        assert activated.status_code == 200, activated.text
        assert activated.json()["active"] is True
        worker = factory.current
        assert worker.commands("profile.validate")[-1]["profile"]["id"] == "voice_primary"
        assert worker.commands("profile.activate")[-1]["profile"]["id"] == "voice_primary"

        status = await h.client.get("/api/v1/voice/status", headers=AUTH)
        assert status.status_code == 200
        assert status.json()["active_profile_id"] == "voice_primary"
        assert status.json()["worker"]["connected"] is True

        devices = await h.client.get("/api/v1/voice/devices", headers=AUTH)
        assert devices.status_code == 200, devices.text
        devices_body = devices.json()
        assert devices_body["inputs"][0]["name"] == "Fake Microphone"
        assert devices_body["outputs"][0]["name"] == "Fake Headphones"
        assert devices_body["default_input"] == 0
        assert devices_body["selected_input"] is None
        assert devices_body["settings"]["echo_mode"] == "headset"

        selected = await h.client.post(
            "/api/v1/voice/devices/select",
            headers=AUTH,
            json={"input": 0, "output": "Fake Headphones"},
        )
        assert selected.status_code == 200, selected.text
        selected_body = selected.json()
        assert selected_body["selected_input"] == 0
        assert selected_body["selected_output"] == "Fake Headphones"
        assert selected_body["applied_to_worker"] is True
        assert selected_body["applies_to"] == "next_session"
        assert worker.commands("devices.select") == [
            {"input": 0, "output": "Fake Headphones"}
        ]

        empty_select = await h.client.post(
            "/api/v1/voice/devices/select", headers=AUTH, json={}
        )
        assert empty_select.status_code == 422
        assert empty_select.json()["error"]["code"] == "VOICE_DEVICE_SELECT_EMPTY"

        ping = await h.client.post("/api/v1/voice/ping", headers=AUTH)
        assert ping.status_code == 200
        assert ping.json()["ok"] is True

        metrics = await h.client.get("/api/v1/voice/metrics", headers=AUTH)
        assert metrics.status_code == 200
        assert metrics.json()["connected"] is True
        assert metrics.json()["core"]["session_active"] is False

        started = await h.client.post(
            "/api/v1/voice/session/start", headers=AUTH, json={"activation": "manual"}
        )
        assert started.status_code == 200, started.text
        started_body = started.json()
        assert started_body["session"]["active"] is True
        assert started_body["session"]["activation"] == "manual"
        assert started_body["state"] == "listening"
        assert started_body["active_profile_id"] == "voice_primary"
        assert worker.commands("session.start")

        # Starting again is idempotent.
        again = await h.client.post("/api/v1/voice/session/start", headers=AUTH, json={})
        assert again.status_code == 200
        assert again.json()["session"]["id"] == started_body["session"]["id"]
        assert len(worker.commands("session.start")) == 1

        # Presence follows the real voice state.
        presence = await h.client.get("/api/v1/presence", headers=AUTH)
        assert presence.status_code == 200
        assert presence.json()["state"] == "listening"

        nothing_to_interrupt = await h.client.post("/api/v1/voice/interrupt", headers=AUTH)
        assert nothing_to_interrupt.status_code == 200
        assert nothing_to_interrupt.json() == {"interrupted": False, "reason": "nothing_playing"}

        stopped = await h.client.post("/api/v1/voice/session/stop", headers=AUTH)
        assert stopped.status_code == 200, stopped.text
        assert stopped.json()["session"]["active"] is False
        assert stopped.json()["state"] == "idle"
        assert worker.commands("session.stop")

        deactivated = await h.client.post(
            "/api/v1/voice/profiles/deactivate", headers=AUTH
        )
        assert deactivated.status_code == 200
        assert deactivated.json()["active_profile_id"] is None
        assert factory.workers  # settings/status routes never spawned extra workers
        assert len(factory.workers) == 1


async def test_voice_end_to_end_transcript_streams_chunked_speech_and_barge_in(
    make_settings, fake_ollama: FakeOllama
) -> None:
    async with run_app(
        make_settings(voice_chunk_min_chars=12, voice_chunk_max_chars=120)
    ) as h:
        factory = FakeWorkerFactory()
        h.app.state.services.voice._worker_factory = factory
        conversation = await h.create_conversation()
        conversation_id = conversation["id"]

        payload = make_profile_payload(
            h.settings.data_dir, profile_id="voice_primary", name="Primary Voice"
        )
        created = await h.client.post("/api/v1/voice/profiles", headers=AUTH, json=payload)
        assert created.status_code == 201, created.text
        activated = await h.client.post(
            "/api/v1/voice/profiles/voice_primary/activate", headers=AUTH
        )
        assert activated.status_code == 200, activated.text
        worker = factory.current

        # Use the full settings path for a persisted speed change.
        speed = await h.client.patch(
            "/api/v1/voice/settings", headers=AUTH, json={"speed": 1.25}
        )
        assert speed.status_code == 200, speed.text
        assert speed.json()["applied_to_worker"] is True

        started = await h.client.post(
            "/api/v1/voice/session/start",
            headers=AUTH,
            json={"conversation_id": conversation_id, "activation": "manual"},
        )
        assert started.status_code == 200, started.text
        assert started.json()["state"] == "listening"
        session_id = started.json()["session"]["id"]

        fake_ollama.queue(
            json_action(decision("converse", "focus")),
            stream_action("First sentence. ", "Second sentence."),
        )
        await worker.emit(
            "transcript.partial",
            {"utterance_id": "u1", "text": "Explain something"},
        )
        partial_status = (await h.client.get("/api/v1/voice/status", headers=AUTH)).json()
        assert partial_status["partial_transcript"] == "Explain something"
        assert partial_status["state"] == "listening"

        await worker.emit(
            "transcript.final",
            {"utterance_id": "u1", "text": "Explain something useful.", "speech_ms": 950},
        )
        reply = await _wait_for_voice_reply(h, conversation_id)
        assert reply["content"] == "First sentence. Second sentence."
        assert reply["mode"] == "focus"
        delivery = reply["delivery"]
        assert delivery["route"] == "converse"
        assert delivery["mode"] == "focus"
        assert delivery["spoken"] is True
        assert delivery["voice_profile_id"] == "voice_primary"
        assert delivery["interrupted"] is False
        assert delivery["voice_epoch"] == 1
        assert delivery["chunks_spoken"] == 2
        turn_id = reply["turn_id"]

        detail = await h.client.get(
            f"/api/v1/conversations/{conversation_id}", headers=AUTH
        )
        assert detail.status_code == 200
        user_messages = [m for m in detail.json()["messages"] if m["role"] == "user"]
        assert [m["content"] for m in user_messages] == ["Explain something useful."]
        assert user_messages[0]["client_message_id"] == f"voice:{session_id}:u1"

        speaks = worker.commands("speak")
        assert [item["chunk_id"] for item in speaks] == ["c1", "c2"]
        assert [item["text"] for item in speaks] == [
            "First sentence.",
            "Second sentence.",
        ]
        assert all(item["epoch"] == 1 and item["turn_id"] == turn_id for item in speaks)
        assert speaks[0]["delivery"] == {"speed": 1.25, "language": "en", "mode": "focus"}
        assert worker.commands("speak.finish") == [{"epoch": 1}]

        status = (await h.client.get("/api/v1/voice/status", headers=AUTH)).json()
        assert status["active_turn_id"] is None
        assert status["partial_transcript"] == ""

        await worker.emit(
            "speech.started",
            {"epoch": 1, "turn_id": turn_id, "chunk_id": "c1", "audio_seconds": 0.4},
        )
        started_events = await _event_payloads(h, "voice.speech_started")
        assert started_events[-1]["epoch"] == 1
        assert started_events[-1]["turn_id"] == turn_id
        status = (await h.client.get("/api/v1/voice/status", headers=AUTH)).json()
        assert status["state"] == "speaking"

        # Manual barge-in stops playback while the text turn/task state is untouched.
        interrupted = await h.client.post("/api/v1/voice/interrupt", headers=AUTH)
        assert interrupted.status_code == 200, interrupted.text
        assert interrupted.json()["interrupted"] is True
        assert interrupted.json()["epoch"] == 1
        assert interrupted.json()["turn_id"] == turn_id
        assert worker.commands("speech.cancel")[-1] == {"epoch": 1, "reason": "user_stop"}
        interrupted_events = await _event_payloads(h, "voice.interrupted")
        assert interrupted_events[-1]["turn_id"] == turn_id
        assert interrupted_events[-1]["reason"] == "user_stop"
        status = (await h.client.get("/api/v1/voice/status", headers=AUTH)).json()
        assert status["state"] == "interrupted"

        # A partial transcript clears the interrupted UI state immediately.
        await worker.emit("transcript.partial", {"utterance_id": "u2", "text": "Actually"})
        status = (await h.client.get("/api/v1/voice/status", headers=AUTH)).json()
        assert status["state"] == "listening"
        assert status["partial_transcript"] == "Actually"

        # Duplicate finals for the same utterance are ignored (no second user message).
        await worker.emit(
            "transcript.final",
            {"utterance_id": "u1", "text": "Explain something useful."},
        )
        detail = await h.client.get(
            f"/api/v1/conversations/{conversation_id}", headers=AUTH
        )
        user_messages = [m for m in detail.json()["messages"] if m["role"] == "user"]
        assert len(user_messages) == 1

        stopped = await h.client.post("/api/v1/voice/session/stop", headers=AUTH)
        assert stopped.status_code == 200
        assert stopped.json()["state"] == "idle"


async def test_voice_disabled_and_unavailable_worker_errors(make_settings) -> None:
    async with run_app(make_settings(voice_enabled=False)) as h:
        status = await h.client.get("/api/v1/voice/status", headers=AUTH)
        assert status.status_code == 200
        assert status.json()["enabled"] is False
        assert status.json()["state"] == "idle"

        disabled = await h.client.post(
            "/api/v1/voice/session/start", headers=AUTH, json={}
        )
        assert disabled.status_code == 409
        assert disabled.json()["error"]["code"] == "VOICE_DISABLED"

        settings = await h.client.get("/api/v1/voice/settings", headers=AUTH)
        assert settings.status_code == 200

    async with run_app(make_settings()) as h:
        factory = FakeWorkerFactory(
            fail_connect=VoiceWorkerError(
                "VOICE_WORKER_START_FAILED", "python missing", retryable=True
            )
        )
        h.app.state.services.voice._worker_factory = factory
        failed = await h.client.post(
            "/api/v1/voice/ping", headers=AUTH
        )
        assert failed.status_code == 503
        assert failed.json()["error"]["code"] == "VOICE_WORKER_UNAVAILABLE"
        assert failed.json()["error"]["details"]["worker_code"] == "VOICE_WORKER_START_FAILED"

        session = await h.client.post(
            "/api/v1/voice/session/start", headers=AUTH, json={}
        )
        assert session.status_code == 503
        assert session.json()["error"]["code"] == "VOICE_WORKER_UNAVAILABLE"
        assert len(factory.workers) == 2
