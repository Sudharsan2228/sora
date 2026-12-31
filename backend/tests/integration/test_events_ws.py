from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from fixtures.fake_ollama import FakeOllama, json_action, stream_action
from helpers import AUTH, TEST_TOKEN, decision

from sora.api.app import create_app


def _wait_for_turn(client: TestClient, conversation_id: str, turn_id: str, timeout: float = 5.0) -> dict:
    deadline = time.time() + timeout
    while True:
        response = client.get(f"/api/v1/conversations/{conversation_id}", headers=AUTH)
        assert response.status_code == 200
        detail = response.json()
        if any(m["role"] == "assistant" and m["turn_id"] == turn_id for m in detail["messages"]):
            return detail
        if time.time() > deadline:
            raise AssertionError(f"Turn {turn_id} did not complete: {detail}")
        time.sleep(0.02)


def _read_until(ws, event_type: str, *, turn_id: str | None = None, limit: int = 50) -> list[dict]:
    events: list[dict] = []
    for _ in range(limit):
        event = ws.receive_json()
        events.append(event)
        if event["type"] == event_type and (turn_id is None or event.get("turn_id") == turn_id):
            return events
    raise AssertionError(f"Did not receive {event_type} for turn {turn_id}; got {events}")


def test_websocket_rejects_bad_authentication_frames(make_settings, fake_ollama: FakeOllama) -> None:
    app = create_app(make_settings())
    with TestClient(app) as client:
        with client.websocket_connect("/api/v1/events") as ws:
            ws.send_json({"type": "auth", "token": "wrong-token"})
            with pytest.raises(WebSocketDisconnect) as excinfo:
                ws.receive_json()
            assert excinfo.value.code == 4401

        with client.websocket_connect("/api/v1/events") as ws:
            ws.send_json({"type": "hello", "token": TEST_TOKEN})
            with pytest.raises(WebSocketDisconnect) as excinfo:
                ws.receive_json()
            assert excinfo.value.code == 4401

        with client.websocket_connect("/api/v1/events") as ws:
            ws.send_json({"type": "auth", "token": TEST_TOKEN, "since": -1})
            with pytest.raises(WebSocketDisconnect) as excinfo:
                ws.receive_json()
            assert excinfo.value.code == 4400


def test_websocket_replays_persisted_events_then_streams_live_turn(
    make_settings, fake_ollama: FakeOllama
) -> None:
    app = create_app(make_settings())

    fake_ollama.queue(
        json_action(decision("converse", "casual")),
        stream_action("First ", "response."),
    )
    with TestClient(app) as client:
        conversation = client.post("/api/v1/conversations", headers=AUTH).json()
        first_post = client.post(
            f"/api/v1/conversations/{conversation['id']}/messages",
            headers=AUTH,
            json={"content": "First question", "client_message_id": "ws-1"},
        )
        assert first_post.status_code == 202
        first_turn = first_post.json()["turn_id"]
        first_detail = _wait_for_turn(client, conversation["id"], first_turn)
        completed = [m for m in first_detail["messages"] if m["turn_id"] == first_turn and m["role"] == "assistant"]
        assert completed[0]["content"] == "First response."

        with client.websocket_connect("/api/v1/events") as ws:
            ws.send_json({"type": "auth", "token": TEST_TOKEN, "since": 0})
            replay = _read_until(ws, "assistant.completed", turn_id=first_turn)
            replay_types = [event["type"] for event in replay]
            assert replay_types[0] == "message.created"
            assert "turn.started" in replay_types
            assert "assistant.started" in replay_types
            assert "assistant.delta" in replay_types
            assert replay_types[-1] == "assistant.completed"
            # _read_until stops at assistant.completed, so the completed/settled
            # presence frames are still queued and arrive afterwards.
            assert [event["payload"]["state"] for event in replay if event["type"] == "agent.state"] == [
                "thinking",
                "speaking",
            ]
            deltas = "".join(e["payload"]["delta"] for e in replay if e["type"] == "assistant.delta")
            assert deltas == "First response."
            assert replay[-1]["payload"]["message"]["content"] == "First response."
            assert [e["seq"] for e in replay] == sorted(e["seq"] for e in replay)
            assert len({e["seq"] for e in replay}) == len(replay)

            first_event = replay[0]
            assert first_event["v"] == 1
            assert first_event["conversation_id"] == conversation["id"]
            assert first_event["turn_id"] == first_turn
            assert first_event["payload"]["message"]["role"] == "user"
            assert first_event["ts"].endswith("Z")

            fake_ollama.queue(
                json_action(decision("converse", "focus")),
                stream_action("Second ", "response."),
            )
            second_post = client.post(
                f"/api/v1/conversations/{conversation['id']}/messages",
                headers=AUTH,
                json={"content": "Second question", "client_message_id": "ws-2"},
            )
            assert second_post.status_code == 202
            # Presence frames still queued from the first turn (completed, and the
            # later settle to dormant) arrive before the second turn starts.
            second_turn = second_post.json()["turn_id"]
            live = _read_until(ws, "assistant.completed", turn_id=second_turn)
            live_types = [event["type"] for event in live if event["type"] != "agent.state"]
            assert live_types[0] == "message.created"
            assert "turn.started" in live_types
            assert "assistant.started" in live_types
            assert "assistant.delta" in live_types
            assert live_types[-1] == "assistant.completed"
            assert all(e["seq"] > replay[-1]["seq"] for e in live)
            assert [e["seq"] for e in live] == sorted(e["seq"] for e in live)
            live_text = "".join(e["payload"]["delta"] for e in live if e["type"] == "assistant.delta")
            assert live_text == "Second response."
            completed_frame = [e for e in live if e["type"] == "assistant.completed"][-1]
            # Phase 3 stability: one differing model proposal is not enough to
            # flip the conversation mode; it stays on the established "casual".
            assert completed_frame["payload"]["message"]["mode"] == "casual"

        detail = client.get(f"/api/v1/conversations/{conversation['id']}", headers=AUTH).json()
        assert [m["content"] for m in detail["messages"]] == [
            "First question",
            "First response.",
            "Second question",
            "Second response.",
        ]
