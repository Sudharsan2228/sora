from __future__ import annotations

import json
from typing import Any

import aiosqlite

from sora.core.ids import new_id, utc_now
from sora.persistence.database import Database
from sora.schemas import ConversationDetail, ConversationSummary, MessageOut, Mode, Route

DEFAULT_TITLE = "New session"


def _title_from_content(content: str) -> str:
    normalised = " ".join(content.split())
    if not normalised:
        return DEFAULT_TITLE
    if len(normalised) <= 48:
        return normalised
    return normalised[:47].rstrip() + "…"


def _loads(value: str | None) -> Any:
    if value is None:
        return None
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return None


def _conversation_from_row(row: aiosqlite.Row) -> ConversationSummary:
    return ConversationSummary(
        id=row["id"],
        title=row["title"],
        mode_override=row["mode_override"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _message_from_row(row: aiosqlite.Row) -> MessageOut:
    return MessageOut(
        id=row["id"],
        conversation_id=row["conversation_id"],
        turn_id=row["turn_id"],
        role=row["role"],
        content=row["content"],
        status=row["status"],
        route=row["route"],
        mode=row["mode"],
        delivery=_loads(row["delivery_json"]),
        client_message_id=row["client_message_id"],
        error=_loads(row["error_json"]),
        created_at=row["created_at"],
    )


class ConversationRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def create(self, title: str | None = None) -> ConversationSummary:
        conversation_id = new_id("cnv")
        now = utc_now()
        clean_title = " ".join((title or "").split()) or DEFAULT_TITLE
        await self.db.execute(
            """
            INSERT INTO conversations (id, title, mode_override, created_at, updated_at)
            VALUES (?, ?, NULL, ?, ?)
            """,
            (conversation_id, clean_title[:120], now, now),
        )
        return ConversationSummary(
            id=conversation_id,
            title=clean_title[:120],
            mode_override=None,
            created_at=now,
            updated_at=now,
        )

    async def list(self) -> list[ConversationSummary]:
        rows = await self.db.fetchall(
            "SELECT * FROM conversations ORDER BY updated_at DESC, rowid DESC"
        )
        return [_conversation_from_row(row) for row in rows]

    async def get_summary(self, conversation_id: str) -> ConversationSummary | None:
        row = await self.db.fetchone(
            "SELECT * FROM conversations WHERE id = ?", (conversation_id,)
        )
        return _conversation_from_row(row) if row else None

    async def get_detail(self, conversation_id: str) -> ConversationDetail | None:
        summary = await self.get_summary(conversation_id)
        if summary is None:
            return None
        message_rows = await self.db.fetchall(
            "SELECT * FROM messages WHERE conversation_id = ? ORDER BY rowid ASC",
            (conversation_id,),
        )
        seq_row = await self.db.fetchone("SELECT COALESCE(MAX(seq), 0) AS seq FROM events")
        return ConversationDetail(
            **summary.model_dump(),
            messages=[_message_from_row(row) for row in message_rows],
            last_event_seq=int(seq_row["seq"]) if seq_row else 0,
        )

    async def update_mode_override(
        self, conversation_id: str, mode_override: Mode | None
    ) -> ConversationSummary | None:
        existing = await self.get_summary(conversation_id)
        if existing is None:
            return None
        now = utc_now()
        await self.db.execute(
            "UPDATE conversations SET mode_override = ?, updated_at = ? WHERE id = ?",
            (mode_override, now, conversation_id),
        )
        return await self.get_summary(conversation_id)

    async def get_user_message_by_client_id(
        self, conversation_id: str, client_message_id: str
    ) -> MessageOut | None:
        row = await self.db.fetchone(
            """
            SELECT * FROM messages
            WHERE conversation_id = ? AND client_message_id = ?
            """,
            (conversation_id, client_message_id),
        )
        return _message_from_row(row) if row else None

    async def add_user_message(
        self,
        conversation_id: str,
        turn_id: str,
        content: str,
        client_message_id: str,
    ) -> MessageOut:
        message_id = new_id("msg")
        now = utc_now()
        await self.db.execute(
            """
            INSERT INTO messages (
                id, conversation_id, turn_id, role, content, status,
                route, mode, delivery_json, error_json, client_message_id, created_at
            )
            VALUES (?, ?, ?, 'user', ?, 'complete', NULL, NULL, NULL, NULL, ?, ?)
            """,
            (message_id, conversation_id, turn_id, content, client_message_id, now),
        )
        await self.db.execute(
            """
            UPDATE conversations
            SET updated_at = ?,
                title = CASE WHEN title = ? THEN ? ELSE title END
            WHERE id = ?
            """,
            (now, DEFAULT_TITLE, _title_from_content(content), conversation_id),
        )
        return MessageOut(
            id=message_id,
            conversation_id=conversation_id,
            turn_id=turn_id,
            role="user",
            content=content,
            status="complete",
            client_message_id=client_message_id,
            created_at=now,
        )

    async def add_assistant_message(
        self,
        conversation_id: str,
        turn_id: str,
        content: str,
        *,
        status: str = "complete",
        route: Route | None = None,
        mode: Mode | None = None,
        delivery: dict[str, Any] | None = None,
        error: dict[str, Any] | None = None,
    ) -> MessageOut:
        message_id = new_id("msg")
        now = utc_now()
        await self.db.execute(
            """
            INSERT INTO messages (
                id, conversation_id, turn_id, role, content, status,
                route, mode, delivery_json, error_json, client_message_id, created_at
            )
            VALUES (?, ?, ?, 'assistant', ?, ?, ?, ?, ?, ?, NULL, ?)
            """,
            (
                message_id,
                conversation_id,
                turn_id,
                content,
                status,
                route,
                mode,
                json.dumps(delivery, ensure_ascii=False) if delivery is not None else None,
                json.dumps(error, ensure_ascii=False) if error is not None else None,
                now,
            ),
        )
        await self.db.execute(
            "UPDATE conversations SET updated_at = ? WHERE id = ?",
            (now, conversation_id),
        )
        return MessageOut(
            id=message_id,
            conversation_id=conversation_id,
            turn_id=turn_id,
            role="assistant",
            content=content,
            status=status,
            route=route,
            mode=mode,
            delivery=delivery,
            error=error,
            created_at=now,
        )

    async def get_assistant_message(
        self, conversation_id: str, turn_id: str
    ) -> MessageOut | None:
        """Return the newest assistant message for a turn, if one exists."""
        row = await self.db.fetchone(
            """
            SELECT * FROM messages
            WHERE conversation_id = ? AND turn_id = ? AND role = 'assistant'
            ORDER BY rowid DESC
            LIMIT 1
            """,
            (conversation_id, turn_id),
        )
        return _message_from_row(row) if row is not None else None

    async def list_context_messages(
        self, conversation_id: str, limit: int
    ) -> list[MessageOut]:
        """Return the newest complete messages, in chronological order.

        Error messages are deliberately excluded so a failed turn does not
        become permanent model context.
        """
        rows = await self.db.fetchall(
            """
            SELECT * FROM messages
            WHERE conversation_id = ? AND status = 'complete'
            ORDER BY rowid DESC
            LIMIT ?
            """,
            (conversation_id, limit),
        )
        messages = [_message_from_row(row) for row in rows]
        messages.reverse()
        return messages
