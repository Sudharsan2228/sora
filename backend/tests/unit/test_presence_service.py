from __future__ import annotations

import asyncio
from typing import Any

import pytest

from sora.presence.service import AGENT_STATE_EVENT, PresenceService


class FakeEvents:
    def __init__(self) -> None:
        self.published: list[dict[str, Any]] = []

    async def publish(
        self,
        event_type: str,
        payload: dict[str, Any],
        *,
        conversation_id: str | None = None,
        turn_id: str | None = None,
    ) -> None:
        self.published.append(
            {
                "type": event_type,
                "payload": payload,
                "conversation_id": conversation_id,
                "turn_id": turn_id,
            }
        )

    def states(self) -> list[str]:
        return [item["payload"]["state"] for item in self.published]


def build(**kwargs: Any) -> tuple[PresenceService, FakeEvents]:
    events = FakeEvents()
    presence = PresenceService(events, **kwargs)  # type: ignore[arg-type]
    return presence, events


async def test_initial_state_is_dormant_and_publishes_nothing() -> None:
    presence, events = build()
    assert presence.state == "dormant"
    assert presence.snapshot() == {
        "state": "dormant",
        "since": presence.snapshot()["since"],
        "detail": {},
        "conversation_id": None,
        "turn_id": None,
    }
    assert events.published == []


async def test_activation_toggles_and_is_idempotent() -> None:
    presence, events = build()

    activated = await presence.activate()
    assert activated["state"] == "activated"
    assert await presence.activate() == activated
    assert events.states() == ["activated"]

    dismissed = await presence.dismiss()
    assert dismissed["state"] == "dormant"
    # Dismissing while already dormant changes nothing and publishes nothing.
    assert await presence.dismiss() == dismissed
    assert events.states() == ["activated", "dormant"]

    first, second = events.published
    assert first["type"] == AGENT_STATE_EVENT
    assert first["payload"]["previous"] == "dormant"
    assert second["payload"]["previous"] == "activated"
    assert first["payload"]["since"].endswith("Z")


@pytest.mark.parametrize(
    "busy_state", ["listening", "thinking", "speaking", "executing", "approval_required"]
)
async def test_activate_and_dismiss_are_ignored_while_busy(busy_state: str) -> None:
    presence, events = build()
    await presence.set_busy_state(
        busy_state,  # type: ignore[arg-type]
        detail={"note": "busy"},
        conversation_id="cnv_1",
        turn_id="trn_1",
    )
    before = presence.snapshot()

    assert await presence.activate() == before
    assert await presence.dismiss() == before
    assert events.states() == [busy_state]


async def test_set_busy_state_rejects_non_busy_states() -> None:
    presence, _events = build()
    for state in ("dormant", "activated", "completed", "error"):
        with pytest.raises(ValueError):
            await presence.set_busy_state(state)  # type: ignore[arg-type]


async def test_turn_lifecycle_emits_thinking_speaking_completed() -> None:
    presence, events = build(completed_dwell_seconds=0)
    await presence.turn_begin(conversation_id="cnv_1", turn_id="trn_1")
    await presence.turn_streaming(conversation_id="cnv_1", turn_id="trn_1")
    await presence.turn_completed(conversation_id="cnv_1", turn_id="trn_1")

    assert events.states() == ["thinking", "speaking", "completed"]
    thinking, speaking, completed = events.published
    for item in events.published:
        assert item["type"] == AGENT_STATE_EVENT
        assert item["conversation_id"] == "cnv_1"
        assert item["turn_id"] == "trn_1"
    assert [item["payload"]["previous"] for item in events.published] == [
        "dormant",
        "thinking",
        "speaking",
    ]
    assert thinking["payload"]["detail"] == {}
    assert speaking["payload"]["detail"] == {}
    assert completed["payload"]["detail"] == {}
    assert presence.snapshot()["state"] == "completed"
    assert presence.snapshot()["conversation_id"] == "cnv_1"


async def test_turn_events_from_a_superseded_turn_are_ignored() -> None:
    presence, events = build()
    await presence.turn_begin(conversation_id="cnv_1", turn_id="trn_1")
    await presence.turn_begin(conversation_id="cnv_1", turn_id="trn_2")

    await presence.turn_streaming(conversation_id="cnv_1", turn_id="trn_1")
    await presence.turn_completed(conversation_id="cnv_1", turn_id="trn_1")
    await presence.turn_failed(
        conversation_id="cnv_1", turn_id="trn_1", error={"code": "X", "message": "old"}
    )
    assert events.states() == ["thinking", "thinking"]
    assert presence.snapshot()["turn_id"] == "trn_2"

    await presence.turn_streaming(conversation_id="cnv_1", turn_id="trn_2")
    await presence.turn_completed(conversation_id="cnv_1", turn_id="trn_2")
    assert events.states() == ["thinking", "thinking", "speaking", "completed"]


async def test_failed_turn_emits_error_with_public_error_detail() -> None:
    presence, events = build(error_dwell_seconds=0)
    error = {"code": "MODEL_UNAVAILABLE", "message": "Ollama is not running.", "retryable": True}
    await presence.turn_begin(conversation_id="cnv_1", turn_id="trn_1")
    await presence.turn_failed(conversation_id="cnv_1", turn_id="trn_1", error=error)

    assert events.states() == ["thinking", "error"]
    snapshot = presence.snapshot()
    assert snapshot["state"] == "error"
    assert snapshot["detail"] == {"error": error}
    assert snapshot["turn_id"] == "trn_1"


async def test_completed_turn_settles_to_dormant_after_the_dwell() -> None:
    presence, events = build(completed_dwell_seconds=0.02)
    await presence.turn_begin(conversation_id="cnv_1", turn_id="trn_1")
    await presence.turn_completed(conversation_id="cnv_1", turn_id="trn_1")
    assert presence.state == "completed"

    await asyncio.sleep(0.01)
    assert presence.state == "completed"
    await asyncio.sleep(0.04)
    assert presence.state == "dormant"
    assert events.states() == ["thinking", "completed", "dormant"]
    settle = events.published[-1]
    assert settle["payload"]["previous"] == "completed"
    assert settle["payload"]["conversation_id"] is None
    assert presence.snapshot()["conversation_id"] is None

    await presence.shutdown()


async def test_error_settles_to_dormant_after_the_error_dwell() -> None:
    presence, events = build(error_dwell_seconds=0.02)
    await presence.turn_begin(conversation_id="cnv_1", turn_id="trn_1")
    await presence.turn_failed(
        conversation_id="cnv_1", turn_id="trn_1", error={"code": "X", "message": "boom"}
    )
    await asyncio.sleep(0.05)
    assert events.states() == ["thinking", "error", "dormant"]
    assert events.published[-1]["payload"]["previous"] == "error"


async def test_activation_cancels_a_pending_settle() -> None:
    presence, events = build(completed_dwell_seconds=0.03)
    await presence.turn_begin(conversation_id="cnv_1", turn_id="trn_1")
    await presence.turn_completed(conversation_id="cnv_1", turn_id="trn_1")
    await presence.activate()
    assert presence.state == "activated"

    await asyncio.sleep(0.08)
    assert presence.state == "activated"
    assert events.states() == ["thinking", "completed", "activated"]
    await presence.shutdown()


async def test_a_new_turn_cancels_a_pending_settle_and_dismissal_cancels_it_too() -> None:
    presence, events = build(error_dwell_seconds=0.02)
    await presence.turn_begin(conversation_id="cnv_1", turn_id="trn_1")
    await presence.turn_failed(
        conversation_id="cnv_1", turn_id="trn_1", error={"code": "X", "message": "boom"}
    )
    dismissed = await presence.dismiss()
    assert dismissed["state"] == "dormant"
    await asyncio.sleep(0.05)
    assert events.states() == ["thinking", "error", "dormant"]
    await presence.shutdown()

    presence2, events2 = build(completed_dwell_seconds=0.03)
    await presence2.turn_begin(conversation_id="cnv_1", turn_id="trn_1")
    await presence2.turn_completed(conversation_id="cnv_1", turn_id="trn_1")
    await presence2.turn_begin(conversation_id="cnv_1", turn_id="trn_2")
    await asyncio.sleep(0.07)
    assert presence2.state == "thinking"
    assert events2.states() == ["thinking", "completed", "thinking"]
    await presence2.shutdown()


async def test_zero_dwell_disables_auto_settle_and_shutdown_stops_timers() -> None:
    presence, events = build(completed_dwell_seconds=0)
    await presence.turn_completed(conversation_id="cnv_1", turn_id="trn_1")
    await asyncio.sleep(0.03)
    assert presence.state == "dormant"  # completed without a matching active turn is ignored

    presence2, events2 = build(completed_dwell_seconds=5)
    await presence2.turn_begin(conversation_id="cnv_1", turn_id="trn_1")
    await presence2.turn_completed(conversation_id="cnv_1", turn_id="trn_1")
    await presence2.shutdown()
    assert presence2.state == "completed"
    # Calls after shutdown are inert.
    assert await presence2.activate() == presence2.snapshot()
    assert events2.states() == ["thinking", "completed"]


async def test_same_state_with_new_detail_is_published() -> None:
    presence, events = build()
    await presence.set_busy_state("executing", detail={"objective": "One"}, turn_id="trn_1")
    await presence.set_busy_state("executing", detail={"objective": "One"}, turn_id="trn_1")
    await presence.set_busy_state("executing", detail={"objective": "Two"}, turn_id="trn_1")
    assert events.states() == ["executing", "executing"]
    assert events.published[-1]["payload"]["previous"] == "executing"
    assert events.published[-1]["payload"]["detail"] == {"objective": "Two"}
    assert presence.snapshot()["state"] == "executing"
