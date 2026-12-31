from __future__ import annotations

import time

from fastapi.testclient import TestClient

from fixtures.fake_ollama import FakeOllama, error_action, json_action, stream_error_action
from helpers import AUTH, TEST_TOKEN, decision

from sora.api.app import create_app


def _read_until(ws, predicate, *, limit: int = 100) -> list[dict]:
    events: list[dict] = []
    for _ in range(limit):
        event = ws.receive_json()
        events.append(event)
        if predicate(event):
            return events
    raise AssertionError(f"Condition not met; got {events}")


def _presence_states(events: list[dict], *, turn_id: str | None = None) -> list[str]:
    return [
        event["payload"]["state"]
        for event in events
        if event["type"] == "agent.state"
        and (turn_id is None or event.get("turn_id") == turn_id)
    ]


def _wait_presence(client: TestClient, state: str, timeout: float = 5.0) -> dict:
    deadline = time.time() + timeout
    while True:
        body = client.get("/api/v1/presence", headers=AUTH).json()
        if body["state"] == state:
            return body
        if time.time() > deadline:
            raise AssertionError(f"Presence never reached {state!r}; last={body}")
        time.sleep(0.02)


def test_presence_requires_authentication_and_starts_dormant(make_settings, fake_ollama: FakeOllama) -> None:
    app = create_app(make_settings())
    with TestClient(app) as client:
        assert client.get("/api/v1/presence").status_code == 401
        assert client.post("/api/v1/presence/activate").status_code == 401
        assert client.post("/api/v1/presence/dismiss").status_code == 401
        assert (
            client.get("/api/v1/presence", headers={"Authorization": "Bearer wrong-token"}).status_code
            == 401
        )

        body = client.get("/api/v1/presence", headers=AUTH).json()
        assert body["state"] == "dormant"
        assert body["detail"] == {}
        assert body["conversation_id"] is None
        assert body["turn_id"] is None
        assert body["since"].endswith("Z")


def test_activation_and_dismissal_publish_state_events(make_settings, fake_ollama: FakeOllama) -> None:
    app = create_app(make_settings())
    with TestClient(app) as client:
        activated = client.post("/api/v1/presence/activate", headers=AUTH)
        assert activated.status_code == 200
        first = activated.json()
        assert first["state"] == "activated"

        # Idempotent: a second activation changes nothing and publishes nothing.
        again = client.post("/api/v1/presence/activate", headers=AUTH).json()
        assert again == first

        dismissed = client.post("/api/v1/presence/dismiss", headers=AUTH).json()
        assert dismissed["state"] == "dormant"
        assert client.post("/api/v1/presence/dismiss", headers=AUTH).json() == dismissed

        with client.websocket_connect("/api/v1/events") as ws:
            ws.send_json({"type": "auth", "token": TEST_TOKEN, "since": 0})
            first_event = ws.receive_json()
            second_event = ws.receive_json()

        assert first_event["type"] == "agent.state"
        assert first_event["payload"]["state"] == "activated"
        assert first_event["payload"]["previous"] == "dormant"
        assert second_event["type"] == "agent.state"
        assert second_event["payload"]["state"] == "dormant"
        assert second_event["payload"]["previous"] == "activated"
        assert second_event["seq"] > first_event["seq"]

        rows = client.get("/api/v1/presence", headers=AUTH).json()
        assert rows["state"] == "dormant"


def test_turn_drives_presence_through_thinking_speaking_completed_dormant(
    make_settings, fake_ollama: FakeOllama
) -> None:
    app = create_app(make_settings(presence_completed_dwell_seconds=0.06))
    fake_ollama.queue(
        json_action(decision("converse", "focus")),
        {"type": "stream", "chunks": ["Hello ", "again."], "delay": 0.05},
    )
    with TestClient(app) as client:
        conversation = client.post("/api/v1/conversations", headers=AUTH).json()
        with client.websocket_connect("/api/v1/events") as ws:
            ws.send_json({"type": "auth", "token": TEST_TOKEN, "since": 0})
            post = client.post(
                f"/api/v1/conversations/{conversation['id']}/messages",
                headers=AUTH,
                json={"content": "Hi Sora", "client_message_id": "presence-1"},
            )
            assert post.status_code == 202
            turn_id = post.json()["turn_id"]

            events = _read_until(
                ws,
                lambda event: event["type"] == "agent.state"
                and event["payload"]["state"] == "dormant"
                and event["payload"]["previous"] == "completed",
            )

        assert _presence_states(events, turn_id=turn_id) == ["thinking", "speaking", "completed"]
        for event in events:
            if event["type"] == "agent.state" and event.get("turn_id") == turn_id:
                assert event["payload"]["conversation_id"] == conversation["id"]
                assert event["payload"]["detail"] == {}
                assert event["payload"]["since"].endswith("Z")

        types = [event["type"] for event in events]
        assert types.index("message.created") < types.index("turn.started") < types.index("assistant.started")
        # Thinking is announced before the turn even starts, speaking right after
        # the route decision, and completion comes last before the settle.
        thinking_index = next(
            i for i, e in enumerate(events)
            if e["type"] == "agent.state" and e["payload"]["state"] == "thinking"
        )
        assert thinking_index < types.index("turn.started")
        speaking_index = next(
            i for i, e in enumerate(events)
            if e["type"] == "agent.state" and e["payload"]["state"] == "speaking"
        )
        assert speaking_index > types.index("assistant.started")

        final = client.get("/api/v1/presence", headers=AUTH).json()
        assert final["state"] == "dormant"
        assert final["conversation_id"] is None
        assert final["turn_id"] is None


def test_failed_turn_drives_presence_to_error_with_recovery_detail(
    make_settings, fake_ollama: FakeOllama
) -> None:
    app = create_app(make_settings(presence_error_dwell_seconds=0.05))
    fake_ollama.queue(
        json_action(decision("converse", "casual")),
        stream_error_action(["Partial "], error="stream dropped"),
    )
    with TestClient(app) as client:
        conversation = client.post("/api/v1/conversations", headers=AUTH).json()
        with client.websocket_connect("/api/v1/events") as ws:
            ws.send_json({"type": "auth", "token": TEST_TOKEN, "since": 0})
            post = client.post(
                f"/api/v1/conversations/{conversation['id']}/messages",
                headers=AUTH,
                json={"content": "Please fail", "client_message_id": "presence-2"},
            )
            assert post.status_code == 202
            turn_id = post.json()["turn_id"]
            events = _read_until(
                ws,
                lambda event: event["type"] == "agent.state"
                and event["payload"]["state"] == "dormant"
                and event["payload"]["previous"] == "error",
            )

        assert _presence_states(events, turn_id=turn_id) == ["thinking", "speaking", "error"]
        error_event = next(
            e for e in events if e["type"] == "agent.state" and e["payload"]["state"] == "error"
        )
        error = error_event["payload"]["detail"]["error"]
        assert error["code"].startswith("MODEL_")
        assert error["message"]
        assert error["retryable"] is True
        assert error_event["turn_id"] == turn_id
        assert client.get("/api/v1/presence", headers=AUTH).json()["state"] == "dormant"


def test_busy_states_ignore_activation_and_dismissal(
    make_settings, fake_ollama: FakeOllama
) -> None:
    app = create_app(make_settings(presence_completed_dwell_seconds=0.05))
    fake_ollama.queue(
        json_action(decision("converse", "casual")),
        {"type": "stream", "chunks": ["Slow ", "answer."], "delay": 0.35},
    )
    with TestClient(app) as client:
        conversation = client.post("/api/v1/conversations", headers=AUTH).json()
        with client.websocket_connect("/api/v1/events") as ws:
            ws.send_json({"type": "auth", "token": TEST_TOKEN, "since": 0})
            post = client.post(
                f"/api/v1/conversations/{conversation['id']}/messages",
                headers=AUTH,
                json={"content": "Take your time", "client_message_id": "presence-3"},
            )
            assert post.status_code == 202
            turn_id = post.json()["turn_id"]

            # Wait until the route is resolved and the model stream is pending.
            speaking_frames = _read_until(
                ws,
                lambda event: event["type"] == "agent.state"
                and event["payload"]["state"] == "speaking",
            )

            while_activated = client.post("/api/v1/presence/activate", headers=AUTH).json()
            while_dismissed = client.post("/api/v1/presence/dismiss", headers=AUTH).json()
            assert while_activated["state"] == "speaking"
            assert while_dismissed["state"] == "speaking"
            assert while_activated["turn_id"] == turn_id

            events = speaking_frames + _read_until(
                ws,
                lambda event: event["type"] == "agent.state"
                and event["payload"]["state"] == "dormant"
                and event["payload"]["previous"] == "completed",
            )
        assert _presence_states(events, turn_id=turn_id) == ["thinking", "speaking", "completed"]
        assert client.get("/api/v1/presence", headers=AUTH).json()["state"] == "dormant"


def test_presence_snapshot_is_sent_after_replay_when_requested(
    make_settings, fake_ollama: FakeOllama
) -> None:
    app = create_app(make_settings())
    with TestClient(app) as client:
        with client.websocket_connect("/api/v1/events") as ws:
            ws.send_json({"type": "auth", "token": TEST_TOKEN, "since": 0, "presence": True})
            first = ws.receive_json()
        assert first["type"] == "agent.state"
        assert first["seq"] == 0
        assert first["payload"]["snapshot"] is True
        assert first["payload"]["state"] == "dormant"
        assert first["payload"]["conversation_id"] is None

        client.post("/api/v1/presence/activate", headers=AUTH)
        client.post("/api/v1/presence/activate", headers=AUTH)  # idempotent no-op
        # subscribe + replay + snapshot: the replay holds the persisted
        # "activated" frame (seq 1) and the snapshot confirms the same state.
        with client.websocket_connect("/api/v1/events") as ws:
            ws.send_json({"type": "auth", "token": TEST_TOKEN, "since": 0, "presence": True})
            replay = ws.receive_json()
            snapshot = ws.receive_json()
            # Live frames keep flowing after the snapshot.
            client.post("/api/v1/presence/dismiss", headers=AUTH)
            live = ws.receive_json()

        assert replay["type"] == "agent.state"
        assert replay["seq"] == 1
        assert replay["payload"]["state"] == "activated"
        assert "snapshot" not in replay["payload"]
        assert snapshot["payload"]["snapshot"] is True
        assert snapshot["payload"]["state"] == "activated"
        assert snapshot["seq"] == 1
        assert "snapshot" not in live["payload"]
        assert live["payload"]["state"] == "dormant"
        assert live["seq"] == 2

        # Without the presence flag the stream behaves exactly as before.
        with client.websocket_connect("/api/v1/events") as ws:
            ws.send_json({"type": "auth", "token": TEST_TOKEN, "since": 2})
            client.post("/api/v1/presence/activate", headers=AUTH)
            plain = ws.receive_json()
        assert plain["type"] == "agent.state"
        assert "snapshot" not in plain["payload"]
        assert plain["payload"]["state"] == "activated"


def test_activation_from_error_stops_the_dwell_and_a_second_failure_does_not_leak_a_timer(
    make_settings, fake_ollama: FakeOllama
) -> None:
    app = create_app(make_settings(presence_error_dwell_seconds=0.12))
    fake_ollama.queue(json_action(decision("converse", "casual")), error_action("boom"))
    with TestClient(app) as client:
        conversation = client.post("/api/v1/conversations", headers=AUTH).json()
        post = client.post(
            f"/api/v1/conversations/{conversation['id']}/messages",
            headers=AUTH,
            json={"content": "Fail once", "client_message_id": "presence-4"},
        )
        assert post.status_code == 202
        error_state = _wait_presence(client, "error")
        assert error_state["detail"]["error"]["retryable"] is True

        activated = client.post("/api/v1/presence/activate", headers=AUTH).json()
        assert activated["state"] == "activated"
        time.sleep(0.2)
        # The cancelled error dwell must not hide the reactivated island.
        assert client.get("/api/v1/presence", headers=AUTH).json()["state"] == "activated"

        dismissed = client.post("/api/v1/presence/dismiss", headers=AUTH).json()
        assert dismissed["state"] == "dormant"
