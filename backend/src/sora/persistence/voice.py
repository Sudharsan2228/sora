from __future__ import annotations

import json
from typing import Any

import aiosqlite

from sora.core.ids import utc_now
from sora.persistence.database import Database
from sora.schemas import VoiceProfileRecord, VoiceSessionRecord


def _loads(value: str | None) -> Any:
    if value is None:
        return None
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return None


def _profile_from_row(row: aiosqlite.Row) -> VoiceProfileRecord:
    return VoiceProfileRecord(
        id=row["id"],
        name=row["name"],
        version=row["version"],
        engine=row["engine"],
        language=row["language"],
        active=bool(row["active"]),
        source_path=row["source_path"],
        raw=_loads(row["raw_json"]) or {},
        valid=bool(row["valid"]),
        validation_error=_loads(row["validation_error_json"]),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _session_from_row(row: aiosqlite.Row) -> VoiceSessionRecord:
    return VoiceSessionRecord(
        id=row["id"],
        conversation_id=row["conversation_id"],
        profile_id=row["profile_id"],
        state=row["state"],
        activation=row["activation"],
        ptt_active=bool(row["ptt_active"]),
        started_at=row["started_at"],
        ended_at=row["ended_at"],
        metadata=_loads(row["metadata_json"]) or {},
    )


class VoiceProfileRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def upsert(
        self,
        *,
        profile_id: str,
        name: str,
        version: int,
        engine: str,
        language: str,
        source_path: str,
        raw: dict[str, Any],
        valid: bool,
        validation_error: dict[str, Any] | None = None,
        clear_active: bool = False,
    ) -> VoiceProfileRecord:
        now = utc_now()
        existing = await self.get(profile_id)
        active = existing.active if existing is not None else False
        if clear_active and existing is not None and existing.active:
            active = False
        await self.db.execute(
            """
            INSERT INTO voice_profiles (
                id, name, version, engine, language, active, source_path,
                raw_json, valid, validation_error_json, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                name = excluded.name,
                version = excluded.version,
                engine = excluded.engine,
                language = excluded.language,
                active = ?,
                source_path = excluded.source_path,
                raw_json = excluded.raw_json,
                valid = excluded.valid,
                validation_error_json = excluded.validation_error_json,
                updated_at = excluded.updated_at
            """,
            (
                profile_id,
                name,
                version,
                engine,
                language,
                1 if active else 0,
                source_path,
                json.dumps(raw, ensure_ascii=False),
                1 if valid else 0,
                json.dumps(validation_error, ensure_ascii=False) if validation_error else None,
                now,
                now,
                1 if active else 0,
            ),
        )
        record = await self.get(profile_id)
        assert record is not None
        return record

    async def get(self, profile_id: str) -> VoiceProfileRecord | None:
        row = await self.db.fetchone(
            "SELECT * FROM voice_profiles WHERE id = ?", (profile_id,)
        )
        return _profile_from_row(row) if row else None

    async def list(self) -> list[VoiceProfileRecord]:
        rows = await self.db.fetchall(
            "SELECT * FROM voice_profiles ORDER BY active DESC, name COLLATE NOCASE ASC, id ASC"
        )
        return [_profile_from_row(row) for row in rows]

    async def active(self) -> VoiceProfileRecord | None:
        row = await self.db.fetchone(
            "SELECT * FROM voice_profiles WHERE active = 1 LIMIT 1"
        )
        return _profile_from_row(row) if row else None

    async def delete(self, profile_id: str) -> None:
        await self.db.execute("DELETE FROM voice_profiles WHERE id = ?", (profile_id,))

    async def set_active(self, profile_id: str | None) -> None:
        now = utc_now()
        async with self.db.transaction() as conn:
            await conn.execute("UPDATE voice_profiles SET active = 0, updated_at = ? WHERE active = 1", (now,))
            if profile_id is not None:
                await conn.execute(
                    "UPDATE voice_profiles SET active = 1, updated_at = ? WHERE id = ?",
                    (now, profile_id),
                )


class VoiceSettingsRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def load(self) -> dict[str, Any]:
        rows = await self.db.fetchall("SELECT key, value_json FROM voice_settings")
        values: dict[str, Any] = {}
        for row in rows:
            values[row["key"]] = _loads(row["value_json"])
        return values

    async def save(self, key: str, value: Any) -> None:
        await self.db.execute(
            """
            INSERT INTO voice_settings (key, value_json, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at
            """,
            (key, json.dumps(value, ensure_ascii=False), utc_now()),
        )


class VoiceSessionRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def create(
        self,
        session_id: str,
        *,
        conversation_id: str | None,
        profile_id: str | None,
        activation: str = "manual",
        ptt_active: bool = False,
    ) -> VoiceSessionRecord:
        now = utc_now()
        await self.db.execute(
            """
            INSERT INTO voice_sessions (
                id, conversation_id, profile_id, state, activation, ptt_active,
                started_at, ended_at, metadata_json
            )
            VALUES (?, ?, ?, 'active', ?, ?, ?, NULL, ?)
            """,
            (
                session_id,
                conversation_id,
                profile_id,
                activation,
                1 if ptt_active else 0,
                now,
                json.dumps({}, ensure_ascii=False),
            ),
        )
        record = await self.get(session_id)
        assert record is not None
        return record

    async def get(self, session_id: str) -> VoiceSessionRecord | None:
        row = await self.db.fetchone(
            "SELECT * FROM voice_sessions WHERE id = ?", (session_id,)
        )
        return _session_from_row(row) if row else None

    async def bind_conversation(self, session_id: str, conversation_id: str) -> None:
        await self.db.execute(
            "UPDATE voice_sessions SET conversation_id = ? WHERE id = ?",
            (conversation_id, session_id),
        )

    async def set_activation(self, session_id: str, activation: str, ptt_active: bool) -> None:
        await self.db.execute(
            "UPDATE voice_sessions SET activation = ?, ptt_active = ? WHERE id = ?",
            (activation, 1 if ptt_active else 0, session_id),
        )

    async def end(self, session_id: str, state: str = "ended") -> None:
        await self.db.execute(
            "UPDATE voice_sessions SET state = ?, ended_at = ? WHERE id = ? AND ended_at IS NULL",
            (state, utc_now(), session_id),
        )

    async def list_recent(self, limit: int = 20) -> list[VoiceSessionRecord]:
        rows = await self.db.fetchall(
            "SELECT * FROM voice_sessions ORDER BY started_at DESC, rowid DESC LIMIT ?",
            (limit,),
        )
        return [_session_from_row(row) for row in rows]
