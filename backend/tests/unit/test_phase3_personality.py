from __future__ import annotations

import pytest

from sora.engines.cognitive.personality import (
    OVERRIDE_CLEAR,
    PersonalityController,
    detect_explicit_override,
    opening_key,
)
from sora.engines.cognitive.prompts import build_converse_messages
from sora.schemas import MessageOut


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Focus mode", "focus"),
        ("Switch to focus mode please", "focus"),
        ("Be more concise from now on", "focus"),
        ("Explain in detail", "explanation"),
        ("Use teaching mode for this", "explanation"),
        ("Let's go casual mode", "casual"),
        ("Be supportive right now", "supportive"),
        ("Excite me with excited mode", "excited"),
        ("Auto mode", OVERRIDE_CLEAR),
        ("Clear the mode override", OVERRIDE_CLEAR),
        ("Switch back to normal mode", OVERRIDE_CLEAR),
    ],
)
def test_detect_explicit_override_matches_explicit_instructions(text: str, expected: str) -> None:
    assert detect_explicit_override(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "Focus on the second point",
        "Explain recursion in detail",  # not the exact override idiom
        "Can you explain what concise means?",
        "What does excited mean?",
        "This is a focused explanation",
        "",
    ],
)
def test_detect_explicit_override_ignores_ordinary_language(text: str) -> None:
    assert detect_explicit_override(text) is None


def test_mode_has_hysteresis_before_switching() -> None:
    controller = PersonalityController(stability_turns=2)
    assert controller.resolve_for_conversation("cnv", "casual", None) == "casual"
    # One conflicting proposal is not enough to flip the voice's character.
    assert controller.resolve_for_conversation("cnv", "explanation", None) == "casual"
    assert controller.resolve_for_conversation("cnv", "explanation", None) == "explanation"
    # Returning to the current mode resets any pending change.
    assert controller.resolve_for_conversation("cnv", "focus", None) == "explanation"
    assert controller.resolve_for_conversation("cnv", "casual", None) == "explanation"
    assert controller.resolve_for_conversation("cnv", "focus", None) == "explanation"
    assert controller.resolve_for_conversation("cnv", "focus", None) == "focus"


def test_explicit_override_is_immediate_and_sticky() -> None:
    controller = PersonalityController(stability_turns=2)
    controller.resolve_for_conversation("cnv", "casual", None)
    assert controller.resolve_for_conversation("cnv", "excited", "focus") == "focus"
    assert controller.current_mode("cnv") == "focus"
    # The next model proposal cannot immediately undo the explicit override.
    assert controller.resolve_for_conversation("cnv", "supportive", "focus") == "focus"
    # Clearing the override lets the next proposal take effect immediately.
    controller.clear_override("cnv")
    assert controller.resolve_for_conversation("cnv", "supportive", None) == "supportive"


def test_mode_states_are_per_conversation() -> None:
    controller = PersonalityController(stability_turns=2)
    controller.resolve_for_conversation("a", "casual", None)
    controller.resolve_for_conversation("b", "focus", None)
    assert controller.resolve_for_conversation("a", "excited", None) == "casual"
    assert controller.resolve_for_conversation("b", "excited", None) == "focus"
    assert controller.current_mode("missing") is None


def test_repetition_tracking_flags_openings_and_stock_phrases() -> None:
    controller = PersonalityController()
    first = "Great question! Here is how recursion works."
    second = "Great question! A recursive function calls itself."
    controller.note_reply("cnv", first)
    assert controller.recent_openings("cnv") == [opening_key(first)]
    assert controller.overused_stock("cnv", threshold=2) == []

    controller.note_reply("cnv", second)
    assert controller.overused_stock("cnv", threshold=2) == ["great question"]
    directives = controller.repetition_directives("cnv")
    assert "ANTI-REPETITION" not in directives  # directive body only; prompt adds heading
    assert "Do not reuse" in directives
    assert '"great question"' in directives
    assert "Great question! Here" in directives or "great question here" in directives


def test_repetition_directives_are_empty_for_new_conversation() -> None:
    controller = PersonalityController()
    assert controller.repetition_directives("new") == ""
    assert controller.repetition_directives(None) == ""


def test_converse_prompt_carries_repetition_guard() -> None:
    controller = PersonalityController()
    controller.note_reply("cnv", "Certainly! Here is the answer.")
    controller.note_reply("cnv", "Certainly! You can do it like this.")
    history = [
        MessageOut(
            id="msg_1",
            conversation_id="cnv",
            turn_id="trn_1",
            role="user",
            content="How?",
            created_at="2026-01-01T00:00:00.000Z",
        )
    ]
    messages = build_converse_messages(
        history,
        mode="focus",
        personality=controller,
        max_messages=10,
        max_chars=5000,
        repetition=controller.repetition_directives("cnv"),
    )
    system = messages[0].content
    assert "ANTI-REPETITION:" in system
    assert "certainly" in system
    assert "Focus" in controller.directive("focus") or "direct" in controller.directive("focus")


def test_personality_rejects_invalid_stability_turns() -> None:
    with pytest.raises(ValueError):
        PersonalityController(stability_turns=0)
