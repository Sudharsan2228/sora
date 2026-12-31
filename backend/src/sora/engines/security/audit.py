from __future__ import annotations

import asyncio
import hashlib
import json
from typing import Any

from sora.core.ids import utc_now
from sora.engines.security.redaction import canonical_json, redact_value
from sora.persistence.database import Database
from sora.schemas import AuditRecordOut

GENESIS_HASH = "0" * 64


def _record_hash(
    *,
    prev_hash: str,
    created_at: str,
    actor: str,
    action: str,
    task_id: str | None,
    step_id: str | None,
    skill_slug: str | None,
    capability: str | None,
    arguments_hash: str | None,
    policy_decision: str | None,
    approval_id: str | None,
    result: str | None,
    details_json: str,
) -> str:
    payload = [
        prev_hash,
        created_at,
        actor,
        action,
        task_id or "",
        step_id or "",
        skill_slug or "",
        capability or "",
        arguments_hash or "",
        policy_decision or "",
        approval_id or "",
        result or "",
        details_json,
    ]
    return hashlib.sha256("\x1f".join(payload).encode("utf-8")).hexdigest()


class AuditLogger:
    """Append-only audit log with a SHA-256 hash chain.

    Each record commits to the previous record's hash, so editing or removing
    an earlier record is detectable by ``verify_chain``. Details are redacted
    before persistence; raw secrets never enter the audit table.
    """

    def __init__(self, db: Database) -> None:
        self.db = db
        self._lock = asyncio.Lock()

    async def append(
        self,
        *,
        actor: str,
        action: str,
        task_id: str | None = None,
        step_id: str | None = None,
        skill_slug: str | None = None,
        capability: str | None = None,
        arguments_hash: str | None = None,
        policy_decision: str | None = None,
        approval_id: str | None = None,
        result: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        created_at = utc_now()
        safe_details = redact_value(details or {})
        details_json = canonical_json(safe_details)
        async with self._lock:
            last = await self.db.fetchone(
                "SELECT record_hash FROM audit_log ORDER BY id DESC LIMIT 1"
            )
            prev_hash = last["record_hash"] if last is not None else GENESIS_HASH
            record_hash = _record_hash(
                prev_hash=prev_hash,
                created_at=created_at,
                actor=actor,
                action=action,
                task_id=task_id,
                step_id=step_id,
                skill_slug=skill_slug,
                capability=capability,
                arguments_hash=arguments_hash,
                policy_decision=policy_decision,
                approval_id=approval_id,
                result=result,
                details_json=details_json,
            )
            record_id = await self.db.execute(
                """
                INSERT INTO audit_log (
                    created_at, actor, action, task_id, step_id, skill_slug,
                    capability, arguments_hash, policy_decision, approval_id,
                    result, details_json, prev_hash, record_hash
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    created_at,
                    actor,
                    action,
                    task_id,
                    step_id,
                    skill_slug,
                    capability,
                    arguments_hash,
                    policy_decision,
                    approval_id,
                    result,
                    details_json,
                    prev_hash,
                    record_hash,
                ),
            )
            return {
                "id": record_id,
                "created_at": created_at,
                "actor": actor,
                "action": action,
                "task_id": task_id,
                "step_id": step_id,
                "skill_slug": skill_slug,
                "capability": capability,
                "arguments_hash": arguments_hash,
                "policy_decision": policy_decision,
                "approval_id": approval_id,
                "result": result,
                "details": safe_details,
                "prev_hash": prev_hash,
                "record_hash": record_hash,
            }

    async def list_recent(self, limit: int = 100) -> list[AuditRecordOut]:
        rows = await self.db.fetchall(
            "SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (limit,)
        )
        records: list[AuditRecordOut] = []
        for row in reversed(rows):
            try:
                details = json.loads(row["details_json"])
            except json.JSONDecodeError:
                details = {}
            records.append(
                AuditRecordOut(
                    id=row["id"],
                    created_at=row["created_at"],
                    actor=row["actor"],
                    action=row["action"],
                    task_id=row["task_id"],
                    step_id=row["step_id"],
                    skill_slug=row["skill_slug"],
                    capability=row["capability"],
                    arguments_hash=row["arguments_hash"],
                    policy_decision=row["policy_decision"],
                    approval_id=row["approval_id"],
                    result=row["result"],
                    details=details if isinstance(details, dict) else {},
                    prev_hash=row["prev_hash"],
                    record_hash=row["record_hash"],
                )
            )
        return records

    async def verify_chain(self) -> dict[str, Any]:
        rows = await self.db.fetchall("SELECT * FROM audit_log ORDER BY id ASC")
        expected_prev = GENESIS_HASH
        for row in rows:
            if row["prev_hash"] != expected_prev:
                return {"ok": False, "records": len(rows), "broken_at": row["id"], "reason": "prev_hash"}
            recomputed = _record_hash(
                prev_hash=row["prev_hash"],
                created_at=row["created_at"],
                actor=row["actor"],
                action=row["action"],
                task_id=row["task_id"],
                step_id=row["step_id"],
                skill_slug=row["skill_slug"],
                capability=row["capability"],
                arguments_hash=row["arguments_hash"],
                policy_decision=row["policy_decision"],
                approval_id=row["approval_id"],
                result=row["result"],
                details_json=row["details_json"],
            )
            if recomputed != row["record_hash"]:
                return {"ok": False, "records": len(rows), "broken_at": row["id"], "reason": "record_hash"}
            expected_prev = row["record_hash"]
        return {"ok": True, "records": len(rows), "head": expected_prev}
