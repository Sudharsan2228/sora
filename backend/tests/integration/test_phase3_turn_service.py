from __future__ import annotations

import json
from typing import Any

from fixtures.fake_ollama import FakeOllama, json_action, stream_action
from helpers import AUTH, decision, run_app


def _assistant(detail: dict[str, Any], turn_id: str) -> dict[str, Any]:
    matches = [
        message
        for message in detail["messages"]
        if message["role"] == "assistant" and message["turn_id"] == turn_id
    ]
    assert matches, detail
    return matches[-1]


async def _conversation(h: Any, conversation_id: str) -> dict[str, Any]:
    response = await h.client.get(f"/api/v1/conversations/{conversation_id}", headers=AUTH)
    assert response.status_code == 200, response.text
    return response.json()


async def _conversation_updated(h: Any, conversation_id: str) -> list[dict[str, Any]]:
    rows = await h.app.state.services.db.fetchall(
        "SELECT payload_json FROM events WHERE type = 'conversation.updated' "
        "AND conversation_id = ? ORDER BY seq ASC",
        (conversation_id,),
    )
    return [json.loads(row["payload_json"]) for row in rows]


async def test_explicit_override_persists_until_auto_mode_clears_it(
    make_settings, fake_ollama: FakeOllama
) -> None:
    async with run_app(make_settings()) as h:
        conversation = await h.create_conversation()
        conversation_id = conversation["id"]

        # The model proposes "excited", but the user explicitly asked for Focus mode.
        fake_ollama.queue(
            json_action(decision("converse", "excited")),
            stream_action("Direct answer."),
        )
        first = await h.post_message(conversation_id, "Focus mode please.", "p3-1")
        detail = await h.wait_for_turn(conversation_id, first["turn_id"])
        message = _assistant(detail, first["turn_id"])
        assert message["mode"] == "focus"
        assert message["delivery"]["mode"] == "focus"
        stored = await _conversation(h, conversation_id)
        assert stored["mode_override"] == "focus"
        updated = await _conversation_updated(h, conversation_id)
        assert updated[-1]["reason"] == "explicit_mode"
        assert updated[-1]["conversation"]["mode_override"] == "focus"

        # The override sticks on the next turn even though the model proposes casual.
        fake_ollama.queue(
            json_action(decision("converse", "casual")),
            stream_action("Still focused."),
        )
        second = await h.post_message(conversation_id, "What next?", "p3-2")
        detail = await h.wait_for_turn(conversation_id, second["turn_id"])
        assert _assistant(detail, second["turn_id"])["mode"] == "focus"
        assert (await _conversation(h, conversation_id))["mode_override"] == "focus"

        # "Auto mode" clears the override; the same turn's model proposal applies.
        fake_ollama.queue(
            json_action(decision("converse", "casual")),
            stream_action("Back to normal."),
        )
        third = await h.post_message(conversation_id, "Auto mode", "p3-3")
        detail = await h.wait_for_turn(conversation_id, third["turn_id"])
        assert _assistant(detail, third["turn_id"])["mode"] == "casual"
        assert (await _conversation(h, conversation_id))["mode_override"] is None
        updated = await _conversation_updated(h, conversation_id)
        assert updated[-1]["reason"] == "explicit_mode_auto"
        assert updated[-1]["conversation"]["mode_override"] is None


async def test_ordinary_phrase_and_model_single_proposal_do_not_switch_mode(
    make_settings, fake_ollama: FakeOllama
) -> None:
    async with run_app(make_settings()) as h:
        conversation = await h.create_conversation()
        conversation_id = conversation["id"]
        fake_ollama.queue(
            json_action(decision("converse", "casual")),
            stream_action("First casual reply."),
        )
        first = await h.post_message(conversation_id, "Focus on the second point", "p3-ordinary")
        detail = await h.wait_for_turn(conversation_id, first["turn_id"])
        assert _assistant(detail, first["turn_id"])["mode"] == "casual"
        assert (await _conversation(h, conversation_id))["mode_override"] is None
        assert await _conversation_updated(h, conversation_id) == []

        # A single differing proposal is not enough to flip the mode...
        fake_ollama.queue(
            json_action(decision("converse", "focus")),
            stream_action("Second reply."),
        )
        second = await h.post_message(conversation_id, "Next question", "p3-stable-1")
        detail = await h.wait_for_turn(conversation_id, second["turn_id"])
        assert _assistant(detail, second["turn_id"])["mode"] == "casual"

        # ...but two consecutive identical proposals do switch it.
        fake_ollama.queue(
            json_action(decision("converse", "focus")),
            stream_action("Third reply."),
        )
        third = await h.post_message(conversation_id, "Another question", "p3-stable-2")
        detail = await h.wait_for_turn(conversation_id, third["turn_id"])
        assert _assistant(detail, third["turn_id"])["mode"] == "focus"
        assert (await _conversation(h, conversation_id))["mode_override"] is None


async def test_patch_mode_override_clears_personality_state(
    make_settings, fake_ollama: FakeOllama
) -> None:
    async with run_app(make_settings()) as h:
        conversation = await h.create_conversation()
        conversation_id = conversation["id"]
        fake_ollama.queue(
            json_action(decision("converse", "casual")),
            stream_action("Focused reply."),
        )
        first = await h.post_message(conversation_id, "Focus mode", "p3-patch-1")
        detail = await h.wait_for_turn(conversation_id, first["turn_id"])
        assert _assistant(detail, first["turn_id"])["mode"] == "focus"

        patched = await h.client.patch(
            f"/api/v1/conversations/{conversation_id}",
            headers=AUTH,
            json={"mode_override": "auto"},
        )
        assert patched.status_code == 200, patched.text
        assert patched.json()["mode_override"] is None

        # After clearing, the next proposal applies immediately (no leftover focus state).
        fake_ollama.queue(
            json_action(decision("converse", "supportive")),
            stream_action("Warm reply."),
        )
        second = await h.post_message(conversation_id, "I am stuck", "p3-patch-2")
        detail = await h.wait_for_turn(conversation_id, second["turn_id"])
        assert _assistant(detail, second["turn_id"])["mode"] == "supportive"


async def test_repetition_guard_tracks_replies_and_reaches_the_next_prompt(
    make_settings, fake_ollama: FakeOllama
) -> None:
    async with run_app(make_settings()) as h:
        conversation = await h.create_conversation()
        conversation_id = conversation["id"]
        for index in (1, 2):
            fake_ollama.queue(
                json_action(decision("converse", "casual")),
                stream_action(f"Great question! Here is answer number {index}."),
            )
            accepted = await h.post_message(conversation_id, f"Question {index}", f"p3-rep-{index}")
            await h.wait_for_turn(conversation_id, accepted["turn_id"])

        fake_ollama.queue(
            json_action(decision("converse", "casual")),
            stream_action("Here is a fresh start."),
        )
        third = await h.post_message(conversation_id, "Question 3", "p3-rep-3")
        await h.wait_for_turn(conversation_id, third["turn_id"])

        converse_requests = [
            request
            for request in fake_ollama.requests
            if any(
                message.get("role") == "system" and "SORA" in str(message.get("content", ""))
                for message in request["payload"].get("messages", [])
            )
        ]
        assert len(converse_requests) >= 3
        system_prompt = converse_requests[-1]["payload"]["messages"][0]["content"]
        assert "ANTI-REPETITION:" in system_prompt
        assert "great question here is answer number 1" in system_prompt
        assert "great question here is answer number 2" in system_prompt
        assert '"great question"' in system_prompt


async def test_repetition_stock_phrase_included_after_reuse(
    make_settings, fake_ollama: FakeOllama
) -> None:
    async with run_app(make_settings()) as h:
        conversation = await h.create_conversation()
        conversation_id = conversation["id"]
        for index in (1, 2):
            fake_ollama.queue(
                json_action(decision("converse", "casual")),
                stream_action(f"Certainly! Answer {index} follows."),
            )
            accepted = await h.post_message(conversation_id, f"Q{index}", f"p3-stock-{index}")
            await h.wait_for_turn(conversation_id, accepted["turn_id"])
        fake_ollama.queue(
            json_action(decision("converse", "casual")),
            stream_action("Direct answer."),
        )
        third = await h.post_message(conversation_id, "Q3", "p3-stock-3")
        await h.wait_for_turn(conversation_id, third["turn_id"])
        system_prompt = fake_ollama.requests[-1]["payload"]["messages"][0]["content"]
        assert "ANTI-REPETITION:" in system_prompt
        assert "filler phrases are already overused" in system_prompt
        assert '"certainly"' in system_prompt
