from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from importlib import resources
from pathlib import Path
from typing import Any, Iterable

import aiosqlite
import sqlite_vec

logger = logging.getLogger(__name__)


class Database:
    """Small async wrapper around one SQLite connection.

    A single connection keeps ordering deterministic for a local desktop app.
    All operations are serialized by one asyncio lock.
    """

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._conn: aiosqlite.Connection | None = None
        self._lock = asyncio.Lock()
        self.vector_search_available = False

    @property
    def connection(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Database is not connected")
        return self._conn

    async def connect(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(self.path)
        self._conn.row_factory = aiosqlite.Row
        async with self._lock:
            self.vector_search_available = False
            try:
                await self._conn.enable_load_extension(True)
                try:
                    await self._conn.load_extension(sqlite_vec.loadable_path())
                    self.vector_search_available = True
                finally:
                    await self._conn.enable_load_extension(False)
            except (AttributeError, OSError, aiosqlite.Error) as error:
                logger.warning("SQLite vector search unavailable; using keyword retrieval: %s", error)
            await self._conn.execute("PRAGMA foreign_keys = ON")
            await self._conn.execute("PRAGMA journal_mode = WAL")
            await self._conn.execute("PRAGMA synchronous = NORMAL")
            await self._conn.execute("PRAGMA busy_timeout = 5000")
        await self._migrate()

    async def close(self) -> None:
        async with self._lock:
            if self._conn is not None:
                await self._conn.close()
                self._conn = None

    async def _migrate(self) -> None:
        assert self._conn is not None
        async with self._lock:
            await self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version TEXT PRIMARY KEY,
                    applied_at TEXT NOT NULL
                )
                """
            )
            await self._conn.commit()
            rows = await self._fetchall_unlocked("SELECT version FROM schema_migrations")
            applied = {row["version"] for row in rows}

            migration_dir = resources.files("sora.persistence").joinpath("migrations")
            migrations = sorted(
                (entry for entry in migration_dir.iterdir() if entry.name.endswith(".sql")),
                key=lambda entry: entry.name,
            )
            for entry in migrations:
                version = entry.name.removesuffix(".sql")
                if version in applied:
                    continue
                sql = entry.read_text(encoding="utf-8")
                await self._conn.executescript(sql)
                await self._conn.execute(
                    "INSERT INTO schema_migrations (version, applied_at) VALUES (?, datetime('now'))",
                    (version,),
                )
                await self._conn.commit()
                logger.info("Applied migration %s", version)

    async def execute(self, sql: str, params: Iterable[Any] = ()) -> int:
        async with self._lock:
            cursor = await self._conn.execute(sql, tuple(params))
            await self._conn.commit()
            return cursor.lastrowid if cursor.lastrowid is not None else 0

    async def execute_script(self, sql: str) -> None:
        async with self._lock:
            await self._conn.executescript(sql)

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[aiosqlite.Connection]:
        """Run several statements atomically on the single connection.

        Callers must use the yielded connection directly and must not call
        back into Database methods while the transaction is open (the lock is
        not re-entrant).
        """
        async with self._lock:
            if self._conn is None:
                raise RuntimeError("Database is not connected")
            try:
                yield self._conn
            except BaseException:
                await self._conn.rollback()
                raise
            else:
                await self._conn.commit()

    async def fetchone(self, sql: str, params: Iterable[Any] = ()) -> aiosqlite.Row | None:
        async with self._lock:
            return await self._fetchone_unlocked(sql, params)

    async def fetchall(self, sql: str, params: Iterable[Any] = ()) -> list[aiosqlite.Row]:
        async with self._lock:
            return await self._fetchall_unlocked(sql, params)

    async def _fetchone_unlocked(self, sql: str, params: Iterable[Any] = ()) -> aiosqlite.Row | None:
        cursor = await self._conn.execute(sql, tuple(params))
        try:
            return await cursor.fetchone()
        finally:
            await cursor.close()

    async def _fetchall_unlocked(self, sql: str, params: Iterable[Any] = ()) -> list[aiosqlite.Row]:
        cursor = await self._conn.execute(sql, tuple(params))
        try:
            return list(await cursor.fetchall())
        finally:
            await cursor.close()
