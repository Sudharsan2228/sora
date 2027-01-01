from __future__ import annotations

from pathlib import Path

import pytest

from sora.core.ids import new_id
from sora.core.events import EventBus
from sora.persistence.conversations import ConversationRepository
from sora.persistence.database import Database


async def _fresh_db(path: Path) -> Database:
    db = Database(path)
    await db.connect()
    return db


async def test_migrations_are_applied_once_and_survive_reopen(tmp_path: Path) -> None:
    path = tmp_path / "sora.db"
    db = await _fresh_db(path)
    rows = await db.fetchall("SELECT version FROM schema_migrations")
    assert [row["version"] for row in rows] == [
        "0001_initial",
        "0002_agent_kernel",
        "0003_voice",
        "0004_memory",
        "0005_workflows",
        "0006_memory_provenance",
            "0007_execution_budget",
            "0008_editor_context",
    ]
    await db.execute("INSERT INTO conversations (id, title, created_at, updated_at) VALUES ('c1', 't', 'now', 'now')")
    await db.close()

    reopened = await _fresh_db(path)
    versions = await reopened.fetchall("SELECT version FROM schema_migrations")
    assert len(versions) == len(rows)
    conversation = await reopened.fetchone("SELECT * FROM conversations WHERE id = 'c1'")
    assert conversation is not None
    await reopened.close()


async def test_conversation_lifecycle_and_context_filtering(tmp_path: Path) -> None:
    db = await _fresh_db(tmp_path / "sora.db")
    repo = ConversationRepository(db)
    try:
        conversation = await repo.create()
        assert conversation.title == "New session"
        assert conversation.mode_override is None

        turn_id = new_id("trn")
        user = await repo.add_user_message(
            conversation.id, turn_id, "  Help me understand recursion  ", "client-1"
        )
        assert user.role == "user"
        assert user.content == "  Help me understand recursion  "

        summary = await repo.get_summary(conversation.id)
        assert summary is not None
        assert summary.title == "Help me understand recursion"

        good = await repo.add_assistant_message(
            conversation.id,
            turn_id,
            "Recursion is a function calling itself.",
            route="converse",
            mode="explanation",
            delivery={"mode": "explanation", "route": "converse"},
        )
        assert good.mode == "explanation"
        assert good.delivery == {"mode": "explanation", "route": "converse"}

        failed = await repo.add_assistant_message(
            conversation.id,
            new_id("trn"),
            "partial",
            status="error",
            error={"code": "MODEL_UNAVAILABLE", "message": "down", "retryable": True},
        )
        assert failed.status == "error"
        assert failed.error is not None

        context = await repo.list_context_messages(conversation.id, 10)
        assert [m.id for m in context] == [user.id, good.id]

        found = await repo.get_user_message_by_client_id(conversation.id, "client-1")
        assert found is not None and found.id == user.id
        assert await repo.get_user_message_by_client_id(conversation.id, "missing") is None

        updated = await repo.update_mode_override(conversation.id, "focus")
        assert updated is not None and updated.mode_override == "focus"
        updated = await repo.update_mode_override(conversation.id, None)
        assert updated is not None and updated.mode_override is None

        detail = await repo.get_detail(conversation.id)
        assert detail is not None
        assert [m.id for m in detail.messages] == [user.id, good.id, failed.id]
        assert detail.last_event_seq == 0
    finally:
        await db.close()


async def test_context_respects_limit_and_returns_chronological_order(tmp_path: Path) -> None:
    db = await _fresh_db(tmp_path / "sora.db")
    repo = ConversationRepository(db)
    try:
        conversation = await repo.create("Named session")
        first_turn = new_id("trn")
        for index in range(5):
            await repo.add_user_message(conversation.id, first_turn, f"user {index}", f"c-{index}")
        await repo.add_assistant_message(conversation.id, first_turn, "answer")
        context = await repo.list_context_messages(conversation.id, 3)
        assert [m.content for m in context] == ["user 3", "user 4", "answer"]
        detail = await repo.get_detail(conversation.id)
        assert detail is not None and detail.title == "Named session"
    finally:
        await db.close()


async def test_get_detail_reports_latest_event_seq(tmp_path: Path) -> None:
    db = await _fresh_db(tmp_path / "sora.db")
    repo = ConversationRepository(db)
    bus = EventBus(db)
    try:
        conversation = await repo.create()
        event = await bus.publish("test.event", {"x": 1}, conversation_id=conversation.id)
        detail = await repo.get_detail(conversation.id)
        assert detail is not None
        assert detail.last_event_seq == event.seq
        assert await repo.get_summary("missing") is None
        assert await repo.get_detail("missing") is None
        assert await repo.update_mode_override("missing", "focus") is None
    finally:
        await db.close()


@pytest.mark.parametrize("mode", [None, "casual", "focus", "supportive", "excited", "explanation"])
async def test_mode_override_round_trip(tmp_path: Path, mode: str | None) -> None:
    db = await _fresh_db(tmp_path / "sora.db")
    repo = ConversationRepository(db)
    try:
        conversation = await repo.create()
        updated = await repo.update_mode_override(conversation.id, mode)  # type: ignore[arg-type]
        assert updated is not None and updated.mode_override == mode
    finally:
        await db.close()
