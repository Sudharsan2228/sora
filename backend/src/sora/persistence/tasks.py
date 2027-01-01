from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from sora.core.ids import new_id, utc_now
from sora.persistence.database import Database
from sora.schemas import (
    ApprovalOut,
    PlanOut,
    StepOut,
    TaskBudgets,
    TaskOut,
    TimelineEventOut,
)


def _loads(value: str | None, default: Any) -> Any:
    if value is None:
        return default
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return default


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _task_from_row(row: Any) -> TaskOut:
    return TaskOut(
        id=row["id"],
        conversation_id=row["conversation_id"],
        turn_id=row["turn_id"],
        objective=row["objective"],
        status=row["status"],
        mode=row["mode"],
        budgets=TaskBudgets.model_validate_json(row["budgets_json"]),
        model_calls_used=row["model_calls_used"],
        tool_calls_used=row["tool_calls_used"],
        replans_used=row["replans_used"],
        paused_reason=row["paused_reason"],
        workflow_ref=row["workflow_ref"],
        error_code=row["error_code"],
        error_message=row["error_message"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        completed_at=row["completed_at"],
    )


def _step_from_row(row: Any, depends_on: list[str]) -> StepOut:
    return StepOut(
        id=row["id"],
        plan_id=row["plan_id"],
        task_id=row["task_id"],
        position=row["position"],
        step_key=row["step_key"],
        title=row["title"],
        skill_slug=row["skill_slug"],
        skill_version=row["skill_version"],
        arguments=_loads(row["arguments_json"], {}),
        expected_outcome=_loads(row["expected_outcome_json"], {}),
        depends_on=depends_on,
        status=row["status"],
        attempt_count=row["attempt_count"],
        max_attempts=row["max_attempts"],
        timeout_seconds=row["timeout_seconds"],
        idempotency_key=row["idempotency_key"],
        idempotent=bool(row["idempotent"]),
        failure_class=row["failure_class"],
        last_error=_loads(row["last_error_json"], None),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _approval_from_row(row: Any) -> ApprovalOut:
    return ApprovalOut(
        id=row["id"],
        task_id=row["task_id"],
        step_id=row["step_id"],
        action_hash=row["action_hash"],
        capability=row["capability"],
        risk=row["risk"],
        request=_loads(row["request_json"], {}),
        status=row["status"],
        expires_at=row["expires_at"],
        decided_at=row["decided_at"],
        decision_channel=row["decision_channel"],
        decided_by=row["decided_by"],
        created_at=row["created_at"],
    )


@dataclass(slots=True)
class StepCreate:
    step_key: str
    title: str
    skill_slug: str
    skill_version: str
    arguments: dict[str, Any]
    expected_outcome: dict[str, Any]
    depends_on: list[str] = field(default_factory=list)
    max_attempts: int = 2
    timeout_seconds: float = 30.0
    idempotent: bool = True


_TASK_UPDATE_COLUMNS = frozenset(
    {
        "status",
        "mode",
        "budgets_json",
        "model_calls_used",
        "tool_calls_used",
        "replans_used",
        "paused_reason",
        "error_code",
        "error_message",
        "updated_at",
        "completed_at",
    }
)
_STEP_UPDATE_COLUMNS = frozenset(
    {
        "status",
        "attempt_count",
        "max_attempts",
        "timeout_seconds",
        "idempotency_key",
        "idempotent",
        "failure_class",
        "last_error_json",
        "updated_at",
    }
)
_TOOL_CALL_UPDATE_COLUMNS = frozenset(
    {
        "policy_decision",
        "status",
        "exit_code",
        "output_summary",
        "error_json",
        "completed_at",
        "duration_ms",
    }
)
_APPROVAL_UPDATE_COLUMNS = frozenset(
    {"status", "expires_at", "decided_at", "decision_channel", "decided_by", "request_json", "action_hash"}
)
_PLAN_UPDATE_COLUMNS = frozenset({"status", "rationale"})


class TaskRepository:
    """Persistence for Phase 2 tasks, plans, executions and approvals."""

    def __init__(self, db: Database) -> None:
        self.db = db

    # -- tasks ---------------------------------------------------------------

    async def create_task(
        self,
        *,
        conversation_id: str,
        turn_id: str,
        objective: str,
        mode: str | None,
        budgets: TaskBudgets,
        status: str = "queued",
        workflow_ref: str | None = None,
    ) -> TaskOut:
        task_id = new_id("tsk")
        now = utc_now()
        await self.db.execute(
            """
            INSERT INTO tasks (
                id, conversation_id, turn_id, objective, status, mode,
                budgets_json, created_at, updated_at, workflow_ref
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                task_id,
                conversation_id,
                turn_id,
                objective,
                status,
                mode,
                budgets.model_dump_json(),
                now,
                now,
                workflow_ref,
            ),
        )
        task = await self.get_task(task_id)
        assert task is not None
        return task

    async def get_task(self, task_id: str) -> TaskOut | None:
        row = await self.db.fetchone("SELECT * FROM tasks WHERE id = ?", (task_id,))
        return _task_from_row(row) if row is not None else None

    async def list_tasks(
        self, *, conversation_id: str | None = None, limit: int = 100
    ) -> list[TaskOut]:
        if conversation_id is None:
            rows = await self.db.fetchall(
                "SELECT * FROM tasks ORDER BY created_at DESC, rowid DESC LIMIT ?", (limit,)
            )
        else:
            rows = await self.db.fetchall(
                """
                SELECT * FROM tasks
                WHERE conversation_id = ?
                ORDER BY created_at DESC, rowid DESC
                LIMIT ?
                """,
                (conversation_id, limit),
            )
        return [_task_from_row(row) for row in rows]

    async def list_tasks_with_statuses(self, statuses: list[str]) -> list[TaskOut]:
        if not statuses:
            return []
        placeholders = ",".join("?" for _ in statuses)
        rows = await self.db.fetchall(
            f"SELECT * FROM tasks WHERE status IN ({placeholders}) ORDER BY created_at ASC, rowid ASC",
            tuple(statuses),
        )
        return [_task_from_row(row) for row in rows]

    async def update_task(self, task_id: str, fields: dict[str, Any]) -> TaskOut | None:
        if not fields:
            return await self.get_task(task_id)
        cleaned = dict(fields)
        if "budgets" in cleaned:
            cleaned["budgets_json"] = cleaned.pop("budgets").model_dump_json()
        if "updated_at" not in cleaned:
            cleaned["updated_at"] = utc_now()
        unknown = set(cleaned) - _TASK_UPDATE_COLUMNS
        if unknown:
            raise ValueError(f"Unsupported task columns: {sorted(unknown)}")
        assignments = ", ".join(f"{column} = ?" for column in cleaned)
        values = list(cleaned.values()) + [task_id]
        await self.db.execute(f"UPDATE tasks SET {assignments} WHERE id = ?", values)
        return await self.get_task(task_id)

    async def open_execution_budget(self, task_id: str, now: float, initial_seconds: float) -> float:
        async with self.db.transaction() as conn:
            async with conn.execute(
                """UPDATE tasks SET execution_deadline_unix = COALESCE(
                       execution_deadline_unix, ? + COALESCE(execution_seconds_left, ?)
                   ) WHERE id = ? RETURNING execution_deadline_unix""",
                (now, initial_seconds, task_id),
            ) as cursor:
                row = await cursor.fetchone()
                if row is None:
                    raise LookupError("Task disappeared while opening its execution budget.")
                return max(0.0, row["execution_deadline_unix"] - now)

    async def close_execution_budget(
        self, task_id: str, now: float, *, remaining: float | None = None,
    ) -> None:
        await self.db.execute(
            """UPDATE tasks SET execution_seconds_left = MAX(
                   0, COALESCE(?, execution_deadline_unix - ?)
               ), execution_deadline_unix = NULL WHERE id = ? AND execution_deadline_unix IS NOT NULL""",
            (remaining, now, task_id),
        )

    # -- plans and steps -----------------------------------------------------

    async def next_plan_version(self, task_id: str) -> int:
        row = await self.db.fetchone(
            "SELECT COALESCE(MAX(version), 0) AS version FROM plans WHERE task_id = ?",
            (task_id,),
        )
        return int(row["version"]) + 1 if row is not None else 1

    async def create_plan(
        self,
        *,
        task_id: str,
        version: int,
        rationale: str | None,
        steps: list[StepCreate],
        supersedes_plan_id: str | None = None,
        status: str = "active",
    ) -> PlanOut:
        plan_id = new_id("pln")
        now = utc_now()
        step_ids: dict[str, str] = {}
        async with self.db.transaction() as conn:
            await conn.execute(
                """
                INSERT INTO plans (
                    id, task_id, version, status, rationale,
                    supersedes_plan_id, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (plan_id, task_id, version, status, rationale, supersedes_plan_id, now),
            )
            for position, step in enumerate(steps):
                step_id = new_id("stp")
                step_ids[step.step_key] = step_id
                await conn.execute(
                    """
                    INSERT INTO steps (
                        id, plan_id, task_id, position, step_key, title,
                        skill_slug, skill_version, arguments_json,
                        expected_outcome_json, status, attempt_count,
                        max_attempts, timeout_seconds, idempotency_key,
                        idempotent, created_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', 0, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        step_id,
                        plan_id,
                        task_id,
                        position,
                        step.step_key,
                        step.title,
                        step.skill_slug,
                        step.skill_version,
                        _dumps(step.arguments),
                        _dumps(step.expected_outcome),
                        step.max_attempts,
                        step.timeout_seconds,
                        f"{task_id}:{plan_id}:{step.step_key}",
                        1 if step.idempotent else 0,
                        now,
                        now,
                    ),
                )
            for step in steps:
                step_id = step_ids[step.step_key]
                for dependency_key in step.depends_on:
                    await conn.execute(
                        "INSERT INTO step_dependencies (step_id, depends_on_step_id) VALUES (?, ?)",
                        (step_id, step_ids[dependency_key]),
                    )
        plan = await self.get_plan(plan_id)
        assert plan is not None
        return plan

    async def get_plan(self, plan_id: str) -> PlanOut | None:
        row = await self.db.fetchone("SELECT * FROM plans WHERE id = ?", (plan_id,))
        if row is None:
            return None
        return await self._build_plan(row)

    async def get_active_plan(self, task_id: str) -> PlanOut | None:
        row = await self.db.fetchone(
            """
            SELECT * FROM plans
            WHERE task_id = ? AND status = 'active'
            ORDER BY version DESC
            LIMIT 1
            """,
            (task_id,),
        )
        return await self._build_plan(row) if row is not None else None

    async def get_latest_plan(self, task_id: str) -> PlanOut | None:
        row = await self.db.fetchone(
            "SELECT * FROM plans WHERE task_id = ? ORDER BY version DESC LIMIT 1",
            (task_id,),
        )
        return await self._build_plan(row) if row is not None else None

    async def list_plans(self, task_id: str) -> list[PlanOut]:
        rows = await self.db.fetchall(
            "SELECT * FROM plans WHERE task_id = ? ORDER BY version ASC", (task_id,)
        )
        return [await self._build_plan(row) for row in rows]

    async def _build_plan(self, row: Any) -> PlanOut:
        step_rows = await self.db.fetchall(
            "SELECT * FROM steps WHERE plan_id = ? ORDER BY position ASC", (row["id"],)
        )
        steps: list[StepOut] = []
        for step_row in step_rows:
            dep_rows = await self.db.fetchall(
                """
                SELECT dependency.step_key AS step_key
                FROM step_dependencies sd
                JOIN steps dependency ON dependency.id = sd.depends_on_step_id
                WHERE sd.step_id = ?
                ORDER BY dependency.position ASC
                """,
                (step_row["id"],),
            )
            steps.append(_step_from_row(step_row, [dep["step_key"] for dep in dep_rows]))
        return PlanOut(
            id=row["id"],
            task_id=row["task_id"],
            version=row["version"],
            status=row["status"],
            rationale=row["rationale"],
            supersedes_plan_id=row["supersedes_plan_id"],
            created_at=row["created_at"],
            steps=steps,
        )

    async def update_plan(self, plan_id: str, fields: dict[str, Any]) -> PlanOut | None:
        if not fields:
            return await self.get_plan(plan_id)
        unknown = set(fields) - _PLAN_UPDATE_COLUMNS
        if unknown:
            raise ValueError(f"Unsupported plan columns: {sorted(unknown)}")
        assignments = ", ".join(f"{column} = ?" for column in fields)
        await self.db.execute(
            f"UPDATE plans SET {assignments} WHERE id = ?", [*fields.values(), plan_id]
        )
        return await self.get_plan(plan_id)

    async def get_step(self, step_id: str) -> StepOut | None:
        row = await self.db.fetchone("SELECT * FROM steps WHERE id = ?", (step_id,))
        if row is None:
            return None
        dep_rows = await self.db.fetchall(
            """
            SELECT dependency.step_key AS step_key
            FROM step_dependencies sd
            JOIN steps dependency ON dependency.id = sd.depends_on_step_id
            WHERE sd.step_id = ?
            ORDER BY dependency.position ASC
            """,
            (step_id,),
        )
        return _step_from_row(row, [dep["step_key"] for dep in dep_rows])

    async def list_steps_for_plan(self, plan_id: str) -> list[StepOut]:
        plan = await self.get_plan(plan_id)
        return plan.steps if plan is not None else []

    async def list_steps_for_task(self, task_id: str) -> list[StepOut]:
        rows = await self.db.fetchall(
            "SELECT * FROM steps WHERE task_id = ? ORDER BY created_at ASC, rowid ASC",
            (task_id,),
        )
        steps: list[StepOut] = []
        for row in rows:
            step = await self.get_step(row["id"])
            if step is not None:
                steps.append(step)
        return steps

    async def update_step(self, step_id: str, fields: dict[str, Any]) -> StepOut | None:
        if not fields:
            return await self.get_step(step_id)
        cleaned = dict(fields)
        if "last_error" in cleaned:
            last_error = cleaned.pop("last_error")
            cleaned["last_error_json"] = _dumps(last_error) if last_error is not None else None
        if "failure_class" in cleaned and cleaned["failure_class"] is None:
            cleaned["failure_class"] = None
        if "updated_at" not in cleaned:
            cleaned["updated_at"] = utc_now()
        unknown = set(cleaned) - _STEP_UPDATE_COLUMNS
        if unknown:
            raise ValueError(f"Unsupported step columns: {sorted(unknown)}")
        assignments = ", ".join(f"{column} = ?" for column in cleaned)
        await self.db.execute(
            f"UPDATE steps SET {assignments} WHERE id = ?", [*cleaned.values(), step_id]
        )
        return await self.get_step(step_id)

    # -- tool calls, observations, verifications -----------------------------

    async def create_tool_call(
        self,
        *,
        task_id: str,
        step_id: str,
        attempt: int,
        skill_slug: str,
        skill_version: str,
        arguments: dict[str, Any],
        policy_decision: str,
        status: str = "running",
    ) -> str:
        tool_call_id = new_id("tcl")
        await self.db.execute(
            """
            INSERT INTO tool_calls (
                id, task_id, step_id, attempt, skill_slug, skill_version,
                arguments_json, policy_decision, status, started_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                tool_call_id,
                task_id,
                step_id,
                attempt,
                skill_slug,
                skill_version,
                _dumps(arguments),
                policy_decision,
                status,
                utc_now(),
            ),
        )
        return tool_call_id

    async def get_tool_call(self, tool_call_id: str) -> dict[str, Any] | None:
        row = await self.db.fetchone("SELECT * FROM tool_calls WHERE id = ?", (tool_call_id,))
        return dict(row) if row is not None else None

    async def list_tool_calls(self, *, task_id: str | None = None, step_id: str | None = None) -> list[dict[str, Any]]:
        if step_id is not None:
            rows = await self.db.fetchall(
                "SELECT * FROM tool_calls WHERE step_id = ? ORDER BY started_at ASC, rowid ASC",
                (step_id,),
            )
        elif task_id is not None:
            rows = await self.db.fetchall(
                "SELECT * FROM tool_calls WHERE task_id = ? ORDER BY started_at ASC, rowid ASC",
                (task_id,),
            )
        else:
            rows = await self.db.fetchall(
                "SELECT * FROM tool_calls ORDER BY started_at ASC, rowid ASC LIMIT 500"
            )
        return [dict(row) for row in rows]

    async def update_tool_call(self, tool_call_id: str, fields: dict[str, Any]) -> None:
        cleaned = dict(fields)
        if "error" in cleaned:
            error = cleaned.pop("error")
            cleaned["error_json"] = _dumps(error) if error is not None else None
        unknown = set(cleaned) - _TOOL_CALL_UPDATE_COLUMNS
        if unknown:
            raise ValueError(f"Unsupported tool_call columns: {sorted(unknown)}")
        if not cleaned:
            return
        assignments = ", ".join(f"{column} = ?" for column in cleaned)
        await self.db.execute(
            f"UPDATE tool_calls SET {assignments} WHERE id = ?", [*cleaned.values(), tool_call_id]
        )

    async def add_observation(
        self,
        *,
        task_id: str,
        step_id: str | None,
        tool_call_id: str | None,
        source: str,
        observation_type: str,
        payload: dict[str, Any],
        summary: str | None,
        artifact_ref: str | None,
        payload_hash: str,
    ) -> str:
        observation_id = new_id("obs")
        await self.db.execute(
            """
            INSERT INTO observations (
                id, task_id, step_id, tool_call_id, source, observation_type,
                payload_json, summary, artifact_ref, payload_hash, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                observation_id,
                task_id,
                step_id,
                tool_call_id,
                source,
                observation_type,
                _dumps(payload),
                summary,
                artifact_ref,
                payload_hash,
                utc_now(),
            ),
        )
        return observation_id

    async def list_observations(self, step_id: str) -> list[dict[str, Any]]:
        rows = await self.db.fetchall(
            "SELECT * FROM observations WHERE step_id = ? ORDER BY created_at ASC, rowid ASC",
            (step_id,),
        )
        return [dict(row) for row in rows]

    async def add_verification(
        self,
        *,
        task_id: str,
        step_id: str,
        tool_call_id: str | None,
        verdict: str,
        evidence: dict[str, Any],
        verifier: str,
        verifier_version: str,
    ) -> str:
        verification_id = new_id("ver")
        await self.db.execute(
            """
            INSERT INTO verifications (
                id, task_id, step_id, tool_call_id, verdict, evidence_json,
                verifier, verifier_version, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                verification_id,
                task_id,
                step_id,
                tool_call_id,
                verdict,
                _dumps(evidence),
                verifier,
                verifier_version,
                utc_now(),
            ),
        )
        return verification_id

    async def list_verifications(self, step_id: str) -> list[dict[str, Any]]:
        rows = await self.db.fetchall(
            "SELECT * FROM verifications WHERE step_id = ? ORDER BY created_at ASC, rowid ASC",
            (step_id,),
        )
        return [dict(row) for row in rows]

    async def get_latest_verification(self, step_id: str) -> dict[str, Any] | None:
        row = await self.db.fetchone(
            """
            SELECT * FROM verifications
            WHERE step_id = ?
            ORDER BY created_at DESC, rowid DESC
            LIMIT 1
            """,
            (step_id,),
        )
        return dict(row) if row is not None else None

    # -- checkpoints ---------------------------------------------------------

    async def add_checkpoint(self, task_id: str, state: dict[str, Any], *, reason: str) -> int:
        now = utc_now()
        async with self.db.transaction() as conn:
            cursor = await conn.execute(
                "SELECT COALESCE(MAX(sequence), 0) + 1 AS next FROM checkpoints WHERE task_id = ?",
                (task_id,),
            )
            row = await cursor.fetchone()
            await cursor.close()
            sequence = int(row["next"])
            payload = {"reason": reason, **state}
            await conn.execute(
                """
                INSERT INTO checkpoints (task_id, sequence, state_json, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (task_id, sequence, _dumps(payload), now),
            )
        return sequence

    async def list_checkpoints(self, task_id: str) -> list[dict[str, Any]]:
        rows = await self.db.fetchall(
            "SELECT * FROM checkpoints WHERE task_id = ? ORDER BY sequence ASC", (task_id,)
        )
        return [
            {
                "sequence": row["sequence"],
                "reason": _loads(row["state_json"], {}).get("reason"),
                "state": _loads(row["state_json"], {}),
                "created_at": row["created_at"],
            }
            for row in rows
        ]

    async def get_last_checkpoint(self, task_id: str) -> dict[str, Any] | None:
        row = await self.db.fetchone(
            "SELECT * FROM checkpoints WHERE task_id = ? ORDER BY sequence DESC LIMIT 1",
            (task_id,),
        )
        if row is None:
            return None
        return {
            "sequence": row["sequence"],
            "state": _loads(row["state_json"], {}),
            "created_at": row["created_at"],
        }

    async def last_checkpoint_sequence(self, task_id: str) -> int:
        row = await self.db.fetchone(
            "SELECT COALESCE(MAX(sequence), 0) AS sequence FROM checkpoints WHERE task_id = ?",
            (task_id,),
        )
        return int(row["sequence"]) if row is not None else 0

    # -- approvals -----------------------------------------------------------

    async def create_approval(
        self,
        *,
        task_id: str,
        step_id: str,
        action_hash: str,
        capability: str,
        risk: str,
        request: dict[str, Any],
        expires_at: str,
        status: str = "pending",
    ) -> ApprovalOut:
        approval_id = new_id("apr")
        await self.db.execute(
            """
            INSERT INTO approvals (
                id, task_id, step_id, action_hash, capability, risk,
                request_json, status, expires_at, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                approval_id,
                task_id,
                step_id,
                action_hash,
                capability,
                risk,
                _dumps(request),
                status,
                expires_at,
                utc_now(),
            ),
        )
        approval = await self.get_approval(approval_id)
        assert approval is not None
        return approval

    async def get_approval(self, approval_id: str) -> ApprovalOut | None:
        row = await self.db.fetchone("SELECT * FROM approvals WHERE id = ?", (approval_id,))
        return _approval_from_row(row) if row is not None else None

    async def list_approvals(
        self,
        *,
        task_id: str | None = None,
        conversation_id: str | None = None,
        step_id: str | None = None,
        status: str | None = None,
        limit: int = 200,
    ) -> list[ApprovalOut]:
        clauses: list[str] = []
        params: list[Any] = []
        if task_id is not None:
            clauses.append("task_id = ?")
            params.append(task_id)
        if conversation_id is not None:
            clauses.append("task_id IN (SELECT id FROM tasks WHERE conversation_id = ?)")
            params.append(conversation_id)
        if step_id is not None:
            clauses.append("step_id = ?")
            params.append(step_id)
        if status is not None:
            clauses.append("status = ?")
            params.append(status)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = await self.db.fetchall(
            f"SELECT * FROM approvals {where} ORDER BY created_at DESC, rowid DESC LIMIT ?",
            [*params, limit],
        )
        return [_approval_from_row(row) for row in rows]

    async def list_pending_approvals(self) -> list[ApprovalOut]:
        rows = await self.db.fetchall(
            "SELECT * FROM approvals WHERE status = 'pending' ORDER BY created_at ASC, rowid ASC"
        )
        return [_approval_from_row(row) for row in rows]

    async def list_approvals_for_step(self, step_id: str) -> list[ApprovalOut]:
        return await self.list_approvals(step_id=step_id, limit=100)

    async def update_approval(
        self, approval_id: str, fields: dict[str, Any], *, require_pending: bool = False,
    ) -> ApprovalOut | None:
        if not fields:
            return await self.get_approval(approval_id)
        cleaned = dict(fields)
        if "request" in cleaned:
            cleaned["request_json"] = _dumps(cleaned.pop("request"))
        unknown = set(cleaned) - _APPROVAL_UPDATE_COLUMNS
        if unknown:
            raise ValueError(f"Unsupported approval columns: {sorted(unknown)}")
        assignments = ", ".join(f"{column} = ?" for column in cleaned)
        status_guard = " AND status = 'pending'" if require_pending else ""
        async with self.db.transaction() as conn:
            async with conn.execute(
                f"UPDATE approvals SET {assignments} WHERE id = ?{status_guard} RETURNING *",
                [*cleaned.values(), approval_id],
            ) as cursor:
                row = await cursor.fetchone()
        return _approval_from_row(row) if row is not None else None

    # -- timeline ------------------------------------------------------------

    async def timeline(self, task_id: str) -> list[TimelineEventOut]:
        rows = await self.db.fetchall(
            """
            SELECT e.seq, e.type, e.payload_json, e.created_at
            FROM task_events te
            JOIN events e ON e.seq = te.event_seq
            WHERE te.task_id = ?
            ORDER BY e.seq ASC
            """,
            (task_id,),
        )
        events: list[TimelineEventOut] = []
        for row in rows:
            events.append(
                TimelineEventOut(
                    seq=row["seq"],
                    type=row["type"],
                    ts=row["created_at"],
                    payload=_loads(row["payload_json"], {}),
                )
            )
        return events
