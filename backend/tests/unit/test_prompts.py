from __future__ import annotations

from sora.engines.cognitive.personality import PersonalityController
from sora.engines.cognitive.prompts import (
    build_converse_messages,
    build_decision_messages,
    prepare_history,
)
from sora.schemas import MessageOut


def msg(index: int, role: str = "user", content: str | None = None, status: str = "complete") -> MessageOut:
    return MessageOut(
        id=f"msg_{index}",
        conversation_id="cnv_1",
        turn_id=f"trn_{index}",
        role=role,  # type: ignore[arg-type]
        content=content if content is not None else f"message {index}",
        status=status,  # type: ignore[arg-type]
        created_at="2026-01-01T00:00:00.000Z",
    )


def test_empty_history_stays_empty() -> None:
    assert prepare_history([], max_messages=10, max_chars=1000) == []


def test_history_keeps_newest_and_respects_message_limit() -> None:
    history = [msg(i) for i in range(6)]
    selected = prepare_history(history, max_messages=3, max_chars=10_000)
    assert [m.id for m in selected] == ["msg_3", "msg_4", "msg_5"]


def test_history_respects_character_budget_but_always_keeps_newest() -> None:
    history = [
        msg(1, content="a" * 100),
        msg(2, content="b" * 100),
        msg(3, content="c" * 100),
    ]
    selected = prepare_history(history, max_messages=10, max_chars=150)
    assert [m.id for m in selected] == ["msg_3"]

    selected_two = prepare_history(history, max_messages=10, max_chars=240)
    assert [m.id for m in selected_two] == ["msg_2", "msg_3"]


def test_history_ignores_error_messages() -> None:
    history = [
        msg(1, content="hello"),
        msg(2, role="assistant", content="broken", status="error"),
        msg(3, content="again"),
    ]
    selected = prepare_history(history, max_messages=10, max_chars=10_000)
    assert [m.id for m in selected] == ["msg_1", "msg_3"]


def test_decision_messages_include_router_rules_and_roles() -> None:
    history = [msg(1, content="hi"), msg(2, role="assistant", content="hello"), msg(3, content="open vscode")]
    messages = build_decision_messages(
        history,
        personality=PersonalityController(),
        max_messages=10,
        max_chars=10_000,
    )
    assert messages[0].role == "system"
    assert "routing layer" in messages[0].content
    assert [m.role for m in messages[1:]] == ["user", "assistant", "user"]
    assert messages[-1].content == "open vscode"


def test_converse_messages_include_mode_directive() -> None:
    history = [msg(1, content="explain recursion")]
    messages = build_converse_messages(
        history,
        mode="explanation",
        personality=PersonalityController(),
        max_messages=10,
        max_chars=10_000,
    )
    assert messages[0].role == "system"
    assert "CONVERSATIONAL MODE" in messages[0].content
    assert "MODE FOR THIS TURN: explanation" in messages[0].content
    assert "Teach clearly" in messages[0].content
    assert messages[-1].content == "explain recursion"
