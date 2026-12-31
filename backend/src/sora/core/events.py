from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from typing import Any

from sora.core.ids import utc_now
from sora.persistence.database import Database


@dataclass(frozen=True, slots=True)
class Event:
    seq: int
    type: str
    created_at: str
    conversation_id: str | None
    turn_id: str | None
    payload: dict[str, Any]
    task_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "v": 1,
            "seq": self.seq,
            "ts": self.created_at,
            "type": self.type,
            "conversation_id": self.conversation_id,
            "turn_id": self.turn_id,
            "task_id": self.task_id,
            "payload": self.payload,
        }


class EventBus:
    """Persist events, then fan them out to live WebSocket subscribers.

    Events that belong to a task are also appended to ``task_events`` so
    ``GET /tasks/{id}/timeline`` can return a complete, ordered task history
    without scanning every event in the database.
    """

    def __init__(self, db: Database) -> None:
        self.db = db
        self._subscribers: dict[int, asyncio.Queue[Event]] = {}
        self._next_subscriber_id = 1
        self._publish_lock = asyncio.Lock()

    async def publish(
        self,
        event_type: str,
        payload: dict[str, Any],
        *,
        conversation_id: str | None = None,
        turn_id: str | None = None,
        task_id: str | None = None,
    ) -> Event:
        created_at = utc_now()
        payload_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        async with self._publish_lock:
            seq = await self.db.execute(
                """
                INSERT INTO events (
                    type, conversation_id, turn_id, task_id, payload_json, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (event_type, conversation_id, turn_id, task_id, payload_json, created_at),
            )
            if task_id is not None:
                await self.db.execute(
                    """
                    INSERT INTO task_events (task_id, event_seq, type, created_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (task_id, seq, event_type, created_at),
                )
            event = Event(
                seq=seq,
                type=event_type,
                created_at=created_at,
                conversation_id=conversation_id,
                turn_id=turn_id,
                payload=payload,
                task_id=task_id,
            )
            for queue in list(self._subscribers.values()):
                queue.put_nowait(event)
            return event

    def subscribe(self) -> tuple[int, asyncio.Queue[Event]]:
        subscriber_id = self._next_subscriber_id
        self._next_subscriber_id += 1
        queue: asyncio.Queue[Event] = asyncio.Queue()
        self._subscribers[subscriber_id] = queue
        return subscriber_id, queue

    def unsubscribe(self, subscriber_id: int) -> None:
        self._subscribers.pop(subscriber_id, None)

    async def replay(self, since: int, *, limit: int = 5000) -> list[Event]:
        rows = await self.db.fetchall(
            """
            SELECT seq, type, conversation_id, turn_id, task_id, payload_json, created_at
            FROM events
            WHERE seq > ?
            ORDER BY seq ASC
            LIMIT ?
            """,
            (since, limit),
        )
        events: list[Event] = []
        for row in rows:
            try:
                payload = json.loads(row["payload_json"])
            except json.JSONDecodeError:
                payload = {}
            events.append(
                Event(
                    seq=row["seq"],
                    type=row["type"],
                    created_at=row["created_at"],
                    conversation_id=row["conversation_id"],
                    turn_id=row["turn_id"],
                    payload=payload,
                    task_id=row["task_id"],
                )
            )
        return events
