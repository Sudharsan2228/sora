"""Deterministic task orchestrator: the only component that advances task state.

The LLM proposes a plan. The orchestrator validates it, drives the DAG through
Security -> Execution -> Perception -> Verification, records evidence and
checkpoints, and owns every state transition, retry, replan, approval and
recovery decision.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal

from sora.core.errors import NotFoundError, SoraError, StructuredOutputError
from sora.core.events import EventBus
from sora.core.ids import new_id, utc_now
from sora.engines.execution.errors import SkillExecutionError
from sora.engines.execution.gateway import ExecutionGateway
from sora.engines.memory import MemoryStore
from sora.engines.perception.service import Observation, PerceptionService
from sora.engines.planning.planner import (
    PlanProposal,
    PlanValidationError,
    Planner,
    validate_plan_draft,
)
from sora.engines.security.audit import AuditLogger
from sora.engines.security.policy import PolicyDecision, SecurityEngine
from sora.engines.security.redaction import hash_value, redact_value, truncate_text
from sora.engines.skills.manifest import ExpectedOutcome, SkillContext
from sora.engines.skills.registry import SkillRegistry
from sora.engines.verification.service import VerificationResult, VerificationService
from sora.persistence.conversations import ConversationRepository
from sora.persistence.tasks import TaskRepository
from sora.presence.service import PresenceService
from sora.schemas import (
    ApprovalDecisionOut,
    ApprovalOut,
    FailureClass,
    PlanOut,
    StepOut,
    TaskBudgets,
    TaskDetail,
    TaskOut,
    TimelineOut,
)

logger = logging.getLogger(__name__)

TERMINAL_TASK_STATUSES: frozenset[str] = frozenset(
    {"completed", "failed", "blocked", "cancelled"}
)
INTERRUPTED_TASK_STATUSES: tuple[str, ...] = ("planning", "running", "replanning", "recovering")

_STEP_PUBLIC_STATUS: dict[str, str] = {
    "pending": "pending",
    "ready": "pending",
    "running": "active",
    "verifying": "active",
    "awaiting_approval": "active",
    "verified": "done",
    "skipped": "skipped",
    "failed": "failed",
    "blocked": "failed",
    "uncertain": "failed",
    "cancelled": "failed",
}


def _parse_ts(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _expires_at(seconds: float) -> str:
    moment = datetime.now(timezone.utc) + timedelta(seconds=seconds)
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def action_hash_for_step(step: StepOut) -> str:
    """Bind an approval to the exact task, step, attempt, skill and arguments."""
    return hash_value(
        {
            "task_id": step.task_id,
            "step_id": step.id,
            "attempt": step.attempt_count,
            "skill_slug": step.skill_slug,
            "skill_version": step.skill_version,
            "arguments": step.arguments,
            "expected_outcome": step.expected_outcome,
        }
    )


@dataclass(slots=True)
class _Control:
    wake: asyncio.Event = field(default_factory=asyncio.Event)
    pause_requested: bool = False
    cancel_requested: bool = False
    pause_settled: asyncio.Event = field(default_factory=asyncio.Event)
    finished: asyncio.Event = field(default_factory=asyncio.Event)
    yields_slot: bool = False
    yielded_slot: bool = False


@dataclass(slots=True)
class _RunContext:
    task_id: str
    control: _Control
    drive_presence: bool
    background: bool
    deadline: float

    def remaining(self) -> float:
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise _BudgetExceeded(
                "TASK_TIMEOUT",
                "The task exceeded its overall time budget.",
                terminal_status="failed",
            )
        return remaining


class _BudgetExceeded(Exception):
    def __init__(self, code: str, message: str, *, terminal_status: str = "blocked") -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.terminal_status = terminal_status


class _StopDrive(Exception):
    """Internal unwind when a task is cancelled or reaches a terminal state."""


class Orchestrator:
    def __init__(
        self,
        *,
        tasks: TaskRepository,
        conversations: ConversationRepository,
        skills: SkillRegistry,
        security: SecurityEngine,
        audit: AuditLogger,
        perception: PerceptionService,
        verification: VerificationService,
        executor: ExecutionGateway,
        planner: Planner,
        events: EventBus,
        presence: PresenceService,
        workspace_root: Path,
        data_dir: Path | None = None,
        memory: MemoryStore | None = None,
        workflow_check: Callable[[str, StepOut], Awaitable[None]] | None = None,
    ) -> None:
        self.tasks = tasks
        self.conversations = conversations
        self.skills = skills
        self.security = security
        self.audit = audit
        self.perception = perception
        self.verification = verification
        self.executor = executor
        self.planner = planner
        self.events = events
        self.presence = presence
        self.workspace_root = Path(workspace_root)
        self.data_dir = Path(data_dir) if data_dir is not None else self.workspace_root.parent
        self._controls: dict[str, _Control] = {}
        self._control_locks = [asyncio.Lock() for _ in range(64)]
        self._background: set[asyncio.Task[Any]] = set()
        self._queued: dict[str, bool] = {}
        self._scheduled: set[str] = set()
        self._priority_streak = 0
        self._stopping = False
        self.memory = memory
        self._workflow_check = workflow_check
        self.power_suspended = False

    def set_power_suspended(self, suspended: bool) -> None:
        self.power_suspended = suspended
        for control in self._controls.values():
            control.wake.set()
        if not suspended:
            self._pump_background()

    @property
    def busy_for_power(self) -> bool:
        return any(not control.pause_settled.is_set() for control in self._controls.values())

    # ------------------------------------------------------------------ #
    # Lifecycle
    # ------------------------------------------------------------------ #

    def _control_lock(self, task_id: str) -> asyncio.Lock:
        return self._control_locks[hash(task_id) % len(self._control_locks)]

    async def run_task(
        self,
        task_id: str,
        *,
        drive_presence: bool = False,
        background: bool = False,
    ) -> TaskOut:
        async with self._control_lock(task_id):
            task = await self.get_task(task_id)
            if task.status in TERMINAL_TASK_STATUSES or task.status in ("paused", "recovering"):
                return task
            if task_id in self._controls:
                return task
            control = _Control(yields_slot=background)
            seconds = await self.tasks.open_execution_budget(
                task_id, time.time(), task.budgets.task_timeout_seconds,
            )
            self._controls[task_id] = control
        ctx = _RunContext(
            task_id=task_id,
            control=control,
            drive_presence=drive_presence,
            background=background,
            deadline=time.monotonic() + seconds,
        )
        try:
            try:
                await self._drive(ctx)
            except _BudgetExceeded as exc:
                current = await self.tasks.get_task(task_id)
                if current is not None and current.status not in TERMINAL_TASK_STATUSES and current.status != "paused":
                    if exc.terminal_status == "blocked":
                        await self._block_task(current, exc.code, exc.message)
                    else:
                        await self._finish_task(
                            current,
                            exc.terminal_status,
                            error_code=exc.code,
                            error_message=exc.message,
                        )
            except _StopDrive:
                pass
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.exception("Task %s crashed", task_id)
                try:
                    current = await self.tasks.get_task(task_id)
                    if current is not None and current.status not in TERMINAL_TASK_STATUSES:
                        if isinstance(exc, SoraError):
                            code, message = exc.code, exc.message
                        else:
                            code = "INTERNAL_ERROR"
                            message = "SORA hit an internal error while running this task."
                        await self._finish_task(
                            current,
                            "failed",
                            error_code=code,
                            error_message=message,
                        )
                except Exception:  # noqa: BLE001
                    logger.exception("Could not mark crashed task %s as failed", task_id)
            result = await self.tasks.get_task(task_id)
            assert result is not None
            if background and result.status in TERMINAL_TASK_STATUSES:
                await self._report_background(result)
            return result
        finally:
            try:
                await self.tasks.close_execution_budget(
                    task_id, time.time(), remaining=ctx.deadline - time.monotonic(),
                )
            finally:
                self._controls.pop(task_id, None)
                control.finished.set()
                self._pump_background()

    def submit_background(self, task_id: str, *, continuation: bool = True) -> None:
        if self._stopping or (task_id in self._controls and not continuation):
            return
        self._queued[task_id] = self._queued.get(task_id, False) or continuation
        self._pump_background()

    def _pump_background(self) -> None:
        if self.power_suspended or self._stopping:
            return
        while self._queued and len(self._background) < 2:
            eligible = [key for key in self._queued if key not in self._scheduled and key not in self._controls]
            if not eligible:
                return
            prefer_continuation = self._priority_streak < 3
            task_id = next((key for key in eligible if self._queued[key] == prefer_continuation), eligible[0])
            continuation = self._queued.pop(task_id)
            self._priority_streak = min(3, self._priority_streak + 1) if continuation else 0
            self._scheduled.add(task_id)
            task = asyncio.create_task(
                self.run_task(task_id, drive_presence=False, background=True),
                name=f"sora-task-{task_id}",
            )
            self._background.add(task)
            task.add_done_callback(lambda done, key=task_id: self._background_done(key, done))

    def _background_done(self, task_id: str, task: asyncio.Task[Any]) -> None:
        self._background.discard(task)
        self._scheduled.discard(task_id)
        self._pump_background()
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            logger.error("Background task runner crashed", exc_info=exc)

    async def shutdown(self) -> None:
        self._stopping = True
        tasks = list(self._background)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _drive(self, ctx: _RunContext) -> None:
        while True:
            if not await self._honor_control(ctx):
                return
            ctx.remaining()
            task = await self.tasks.get_task(ctx.task_id)
            assert task is not None
            if task.status in TERMINAL_TASK_STATUSES or task.status == "paused":
                return
            plan = await self.tasks.get_active_plan(task.id)
            if plan is None:
                if task.workflow_ref is not None:
                    await self._block_task(task, "WORKFLOW_PLAN_MISSING", "The reviewed workflow plan is unavailable.")
                    return
                plan = await self._plan_phase(ctx, task)
                if plan is None:
                    return
                task = await self.tasks.get_task(ctx.task_id)
                assert task is not None
                if task.status in TERMINAL_TASK_STATUSES:
                    return
            elif task.status == "queued":
                task = await self._transition_task(task, "running", reason="plan_ready")
            steps = plan.steps
            uncertain = next((step for step in steps if step.status == "uncertain"), None)
            if uncertain is not None:
                await self._block_task(
                    task,
                    "UNCERTAIN_STEP_REQUIRES_REVIEW",
                    "A step has an uncertain outcome and needs review before the task can continue.",
                )
                return
            awaiting = next((step for step in steps if step.status == "awaiting_approval"), None)
            if awaiting is not None:
                keep_going = await self._resume_awaiting_step(ctx, task, plan, awaiting)
                if not keep_going:
                    return
                continue
            runnable = self._next_runnable_step(plan.steps)
            if runnable is None:
                unfinished = [
                    step for step in steps if step.status not in ("verified", "skipped", "cancelled")
                ]
                if unfinished:
                    await self._block_task(
                        task,
                        "PLAN_DEADLOCK",
                        "No remaining step can run because its dependencies were not satisfied.",
                    )
                else:
                    await self._complete_task(ctx, task, plan)
                return
            await self._run_step(ctx, task, plan, runnable)

    def _next_runnable_step(self, steps: list[StepOut]) -> StepOut | None:
        by_key = {step.step_key: step for step in steps}
        for step in sorted(steps, key=lambda item: item.position):
            if step.status not in ("pending", "ready"):
                continue
            if all(
                by_key.get(dep) is not None and by_key[dep].status in ("verified", "skipped")
                for dep in step.depends_on
            ):
                return step
        return None

    async def get_task_detail(self, task_id: str) -> TaskDetail | None:
        task = await self.tasks.get_task(task_id)
        if task is None:
            return None
        plan = await self.tasks.get_latest_plan(task_id)
        approvals = await self.tasks.list_approvals(task_id=task_id, limit=100)
        sequence = await self.tasks.last_checkpoint_sequence(task_id)
        return TaskDetail(
            **task.model_dump(),
            plan=plan,
            approvals=approvals,
            last_checkpoint_sequence=sequence,
        )

    async def timeline(self, task_id: str) -> TimelineOut:
        return TimelineOut(task_id=task_id, events=await self.tasks.timeline(task_id))

    async def _event(self, task: TaskOut, event_type: str, payload: dict[str, Any]) -> None:
        await self.events.publish(
            event_type,
            payload,
            conversation_id=task.conversation_id,
            turn_id=task.turn_id,
            task_id=task.id,
        )

    async def _checkpoint(self, task_id: str, reason: str) -> int:
        task = await self.tasks.get_task(task_id)
        plan = await self.tasks.get_latest_plan(task_id)
        steps = await self.tasks.list_steps_for_task(task_id)
        pending_approvals = [
            approval.id
            for approval in await self.tasks.list_approvals(task_id=task_id, status="pending", limit=50)
        ]
        state = {
            "task": task.model_dump(mode="json") if task else None,
            "plan_id": plan.id if plan else None,
            "plan_version": plan.version if plan else None,
            "steps": [
                {
                    "id": step.id,
                    "step_key": step.step_key,
                    "status": step.status,
                    "attempt_count": step.attempt_count,
                }
                for step in steps
            ],
            "pending_approval_ids": pending_approvals,
        }
        return await self.tasks.add_checkpoint(task_id, state, reason=reason)

    # ------------------------------------------------------------------ #
    # Control: pause, resume, cancel, background reporting
    # ------------------------------------------------------------------ #

    async def _honor_control(self, ctx: _RunContext) -> bool:
        if ctx.control.cancel_requested:
            task = await self.tasks.get_task(ctx.task_id)
            if task is not None and task.status not in TERMINAL_TASK_STATUSES:
                await self._cancel_active_task(task)
            return False
        if ctx.control.pause_requested or self.power_suspended:
            await self._pause_until_resumed(ctx)
            if ctx.control.cancel_requested:
                task = await self.tasks.get_task(ctx.task_id)
                if task is not None and task.status not in TERMINAL_TASK_STATUSES:
                    await self._cancel_active_task(task)
                return False
            if ctx.control.yielded_slot:
                return False
        return True

    async def _pause_until_resumed(self, ctx: _RunContext) -> None:
        task = await self.tasks.get_task(ctx.task_id)
        if task is None:
            return
        if task.status != "paused":
            previous = task.status
            reason = "user_paused" if ctx.control.pause_requested else "power_suspended"
            task = await self.tasks.update_task(
                task.id, {"status": "paused", "paused_reason": reason}
            )
            assert task is not None
            await self._event(
                task,
                "task.state_changed",
                {"task_id": task.id, "status": "paused", "previous": previous, "reason": reason},
            )
            await self.audit.append(
                actor="user" if reason == "user_paused" else "system",
                action="task.paused",
                task_id=task.id,
                result="paused",
                details={"previous_status": previous},
            )
            await self._checkpoint(task.id, "task_paused")
        await self.tasks.close_execution_budget(task.id, time.time(), remaining=ctx.deadline - time.monotonic())
        ctx.control.yielded_slot = ctx.control.yields_slot and ctx.control.pause_requested
        ctx.control.pause_settled.set()
        if ctx.control.yielded_slot:
            return
        while (ctx.control.pause_requested or self.power_suspended) and not ctx.control.cancel_requested:
            ctx.control.wake.clear()
            await ctx.control.wake.wait()
        ctx.control.pause_settled.clear()
        if ctx.control.cancel_requested:
            return
        seconds = await self.tasks.open_execution_budget(task.id, time.time(), task.budgets.task_timeout_seconds)
        ctx.deadline = time.monotonic() + seconds
        task = await self.tasks.get_task(ctx.task_id)
        if task is not None and task.status == "paused":
            task = await self.tasks.update_task(
                task.id, {"status": "running", "paused_reason": None}
            )
            assert task is not None
            await self._event(
                task,
                "task.state_changed",
                {"task_id": task.id, "status": "running", "previous": "paused", "reason": "resumed"},
            )
            await self.audit.append(
                actor="user",
                action="task.resumed",
                task_id=task.id,
                result="running",
                details={"previous_status": "paused"},
            )
            await self._checkpoint(task.id, "task_resumed")

    async def _cancel_active_task(self, task: TaskOut) -> None:
        plan = await self.tasks.get_active_plan(task.id)
        steps = plan.steps if plan is not None else []
        for step in steps:
            if step.status in ("pending", "ready", "running", "verifying", "awaiting_approval"):
                await self.tasks.update_step(step.id, {"status": "cancelled"})
                await self._event(
                    task,
                    "step.state_changed",
                    {"task_id": task.id, "step_id": step.id, "step_key": step.step_key, "status": "cancelled"},
                )
        for approval in await self.tasks.list_approvals(task_id=task.id, status="pending", limit=100):
            await self.tasks.update_approval(approval.id, {"status": "cancelled", "decided_at": utc_now(), "decision_channel": "system"})
        if plan is not None and plan.status == "active":
            await self.tasks.update_plan(plan.id, {"status": "failed"})
        finished = await self.tasks.update_task(
            task.id,
            {
                "status": "cancelled",
                "paused_reason": None,
                "error_code": "CANCELLED",
                "error_message": "The task was cancelled by the user.",
                "completed_at": utc_now(),
            },
        )
        assert finished is not None
        await self.audit.append(
            actor="user",
            action="task.cancelled",
            task_id=task.id,
            result="cancelled",
            details={"objective": task.objective},
        )
        await self._event(
            task,
            "task.state_changed",
            {"task_id": task.id, "status": "cancelled", "previous": task.status, "reason": "cancelled"},
        )
        await self._event(task, "task.cancelled", {"task_id": task.id, "reason": "cancelled"})
        await self._checkpoint(task.id, "task_cancelled")

    async def _report_background(self, task: TaskOut) -> None:
        existing = await self.conversations.get_assistant_message(task.conversation_id, task.turn_id)
        if (
            existing is not None
            and isinstance(existing.delivery, dict)
            and existing.delivery.get("task_final") is True
        ):
            return
        content = await self.build_summary(task)
        delivery = {
            "mode": task.mode,
            "route": "task",
            "objective": task.objective,
            "task_id": task.id,
            "task_status": task.status,
            "task_execution_enabled": True,
            "task_final": True,
            "voice_profile_id": None,
            "spoken": False,
        }
        message = await self.conversations.add_assistant_message(
            task.conversation_id,
            task.turn_id,
            content,
            route="task",
            mode=task.mode,
            delivery=delivery,
        )
        await self.events.publish(
            "assistant.delta",
            {"delta": content},
            conversation_id=task.conversation_id,
            turn_id=task.turn_id,
            task_id=task.id,
        )
        await self.events.publish(
            "assistant.completed",
            {"message": message.model_dump(mode="json")},
            conversation_id=task.conversation_id,
            turn_id=task.turn_id,
            task_id=task.id,
        )
        if task.status == "completed":
            await self.presence.show_result(
                "completed",
                detail={"task": (await self._task_presence_detail(task.id)).get("task", {})},
            )
        else:
            await self.presence.show_result(
                "error",
                detail={
                    "error": {
                        "code": task.error_code or f"TASK_{task.status.upper()}",
                        "message": task.error_message or f"The task ended as {task.status}.",
                        "retryable": False,
                    }
                },
            )

    # ------------------------------------------------------------------ #
    # Task creation and state helpers
    # ------------------------------------------------------------------ #

    async def create_task(
        self,
        *,
        conversation_id: str,
        turn_id: str,
        objective: str,
        mode: str | None,
        budgets: TaskBudgets | None = None,
        workflow_ref: str | None = None,
        proposal: PlanProposal | None = None,
    ) -> TaskOut:
        task = await self.tasks.create_task(
            conversation_id=conversation_id,
            turn_id=turn_id,
            objective=objective,
            mode=mode,
            budgets=budgets or TaskBudgets(),
            workflow_ref=workflow_ref,
        )
        await self.audit.append(
            actor="user",
            action="task.created",
            task_id=task.id,
            result="queued",
            details={
                "objective": task.objective,
                "budgets": task.budgets.model_dump(mode="json"),
            },
        )
        await self._event(
            task,
            "task.created",
            {
                "task_id": task.id,
                "objective": task.objective,
                "status": task.status,
                "budgets": task.budgets.model_dump(mode="json"),
            },
        )
        if proposal is not None:
            await self._persist_plan(task, proposal, supersedes_plan_id=None)
            return await self.get_task(task.id)
        return task

    async def get_task(self, task_id: str) -> TaskOut:
        task = await self.tasks.get_task(task_id)
        if task is None:
            raise NotFoundError("Task not found.")
        return task

    async def queue_workflow(
        self, *, conversation_id: str, turn_id: str, objective: str,
        workflow_ref: str, budgets: TaskBudgets, proposal: PlanProposal,
    ) -> TaskOut:
        task = await self.create_task(
            conversation_id=conversation_id, turn_id=turn_id, objective=objective,
            mode="focus", budgets=budgets, workflow_ref=workflow_ref,
        )
        await self._persist_plan(task, proposal, supersedes_plan_id=None)
        self.submit_background(task.id, continuation=False)
        return await self.get_task(task.id)

    async def _transition_task(
        self, task: TaskOut, status: str, *, reason: str, extra: dict[str, Any] | None = None
    ) -> TaskOut:
        previous = task.status
        fields: dict[str, Any] = {"status": status, **(extra or {})}
        updated = await self.tasks.update_task(task.id, fields)
        assert updated is not None
        if previous != status:
            await self._event(
                updated,
                "task.state_changed",
                {
                    "task_id": updated.id,
                    "status": status,
                    "previous": previous,
                    "reason": reason,
                },
            )
        return updated

    async def _finish_task(
        self,
        task: TaskOut,
        status: str,
        *,
        error_code: str | None = None,
        error_message: str | None = None,
        reason: str | None = None,
    ) -> TaskOut:
        fresh = await self.tasks.get_task(task.id)
        if fresh is None:
            raise NotFoundError("Task not found.")
        if fresh.status in TERMINAL_TASK_STATUSES:
            return fresh
        previous = fresh.status
        plan = await self.tasks.get_active_plan(fresh.id)
        if plan is not None:
            await self.tasks.update_plan(
                plan.id, {"status": "completed" if status == "completed" else "failed"}
            )
        updated = await self.tasks.update_task(
            fresh.id,
            {
                "status": status,
                "paused_reason": None,
                "error_code": error_code,
                "error_message": error_message,
                "completed_at": utc_now(),
            },
        )
        assert updated is not None
        await self.audit.append(
            actor="orchestrator",
            action=f"task.{status}",
            task_id=updated.id,
            result=status,
            details={
                "objective": updated.objective,
                "error_code": error_code,
                "error_message": error_message,
                "replans_used": updated.replans_used,
                "tool_calls_used": updated.tool_calls_used,
                "model_calls_used": updated.model_calls_used,
            },
        )
        await self._event(
            updated,
            "task.state_changed",
            {
                "task_id": updated.id,
                "status": status,
                "previous": previous,
                "reason": reason or status,
                "error_code": error_code,
                "error_message": error_message,
            },
        )
        await self._event(
            updated,
            f"task.{status}",
            {
                "task_id": updated.id,
                "status": status,
                "error_code": error_code,
                "error_message": error_message,
            },
        )
        await self._checkpoint(updated.id, f"task_{status}")
        if self.memory is not None:
            try:
                await self.memory.record_task(
                    updated.id, updated.conversation_id, updated.objective, status, error_code,
                )
            except Exception:
                logger.exception("Could not index task memory for %s", updated.id)
        return updated

    async def _complete_task(self, _ctx: _RunContext, task: TaskOut, plan: PlanOut) -> None:
        fresh = await self.tasks.get_task(task.id)
        assert fresh is not None
        if fresh.status in TERMINAL_TASK_STATUSES:
            return
        await self._event(
            fresh,
            "task.summary_ready",
            {
                "task_id": fresh.id,
                "plan_id": plan.id,
                "verified_steps": len([s for s in plan.steps if s.status == "verified"]),
                "total_steps": len(plan.steps),
            },
        )
        await self._finish_task(fresh, "completed", reason="all_steps_verified")

    async def _block_task(
        self,
        task: TaskOut,
        code: str,
        message: str,
        *,
        failure_class: FailureClass | None = None,
    ) -> TaskOut:
        fresh = await self.tasks.get_task(task.id)
        if fresh is None:
            raise NotFoundError("Task not found.")
        if fresh.status in TERMINAL_TASK_STATUSES:
            return fresh
        plan = await self.tasks.get_active_plan(fresh.id)
        if plan is not None:
            for step in plan.steps:
                if step.status in ("pending", "ready", "running", "verifying", "awaiting_approval"):
                    await self.tasks.update_step(
                        step.id,
                        {
                            "status": "blocked",
                            "failure_class": failure_class,
                            "last_error": {"code": code, "message": message},
                        },
                    )
                    await self._event(
                        fresh,
                        "step.state_changed",
                        {
                            "task_id": fresh.id,
                            "step_id": step.id,
                            "step_key": step.step_key,
                            "status": "blocked",
                        },
                    )
            for approval in await self.tasks.list_approvals(
                task_id=fresh.id, status="pending", limit=100
            ):
                await self.tasks.update_approval(
                    approval.id,
                    {
                        "status": "cancelled",
                        "decided_at": utc_now(),
                        "decision_channel": "system",
                        "decided_by": "system",
                    },
                )
        return await self._finish_task(
            fresh,
            "blocked",
            error_code=code,
            error_message=message,
            reason=code.lower(),
        )

    # ------------------------------------------------------------------ #
    # Planning (bounded)
    # ------------------------------------------------------------------ #

    async def _reserve_model_call(self, ctx: _RunContext) -> None:
        ctx.remaining()
        task = await self.tasks.get_task(ctx.task_id)
        assert task is not None
        if task.model_calls_used >= task.budgets.max_model_calls:
            raise _BudgetExceeded(
                "MODEL_CALL_BUDGET_EXHAUSTED",
                "The task reached its model-call budget.",
                terminal_status="blocked",
            )
        await self.tasks.update_task(task.id, {"model_calls_used": task.model_calls_used + 1})

    async def _plan_phase(
        self,
        ctx: _RunContext,
        task: TaskOut,
        *,
        feedback: dict[str, Any] | None = None,
        previous_plan: PlanOut | None = None,
    ) -> PlanOut | None:
        existing_plans = await self.tasks.list_plans(task.id)
        target_status = "replanning" if (existing_plans or previous_plan is not None) else "planning"
        if task.status != target_status:
            task = await self._transition_task(task, target_status, reason=target_status)
        await self._checkpoint(task.id, f"{target_status}_started")
        await self._event(
            task,
            "planning.started",
            {
                "task_id": task.id,
                "status": target_status,
                "replans_used": task.replans_used,
                "max_replans": task.budgets.max_replans,
            },
        )
        if previous_plan is not None and previous_plan.status == "active":
            await self.tasks.update_plan(previous_plan.id, {"status": "superseded"})

        attempt_feedback = feedback
        proposal: PlanProposal | None = None
        memory_context = None
        if self.memory is not None:
            try:
                memories = await self.memory.retrieve(task.objective, task.conversation_id)
                if memories:
                    memory_context = json.dumps(
                        [{"label": item.label, "value": item.value} for item in memories],
                        ensure_ascii=False,
                    )
                    await self._event(task, "planning.memory_retrieved", {
                        "sources": [item.reference() for item in memories],
                    })
            except Exception:
                logger.exception("Could not retrieve task memory for %s", task.id)
        while True:
            ctx.remaining()

            async def _before() -> None:
                await self._reserve_model_call(ctx)

            try:
                timeout = asyncio.timeout(ctx.remaining())
                try:
                    async with timeout:
                        draft = await self.planner.propose(
                            objective=task.objective,
                            registry=self.skills,
                            budgets=task.budgets,
                            feedback=attempt_feedback,
                            memory_context=memory_context,
                            before_request=_before,
                        )
                except TimeoutError:
                    if timeout.expired():
                        ctx.remaining()
                    raise
                proposal = validate_plan_draft(draft, registry=self.skills, budgets=task.budgets)
            except StructuredOutputError as exc:
                problem: dict[str, Any] = {
                    "code": "PLAN_UNPARSEABLE",
                    "message": "The planner did not return a valid JSON plan.",
                    "details": {"error": truncate_text(exc.message, 300)},
                }
            except PlanValidationError as exc:
                problem = {
                    "code": exc.code,
                    "message": exc.message,
                    "details": redact_value(exc.details),
                }
            else:
                break

            fresh = await self.tasks.get_task(task.id)
            assert fresh is not None
            await self.audit.append(
                actor="planner",
                action="plan.rejected",
                task_id=fresh.id,
                result="rejected",
                details=problem,
            )
            await self._event(
                fresh,
                "plan.rejected",
                {
                    "task_id": fresh.id,
                    "reason": problem,
                    "replans_used": fresh.replans_used,
                    "max_replans": fresh.budgets.max_replans,
                },
            )
            if fresh.replans_used >= fresh.budgets.max_replans:
                await self._finish_task(
                    fresh,
                    "failed",
                    error_code=problem["code"],
                    error_message=(
                        "The planner could not produce a valid plan: "
                        f"{problem['message']}"
                    ),
                )
                return None
            fresh = await self.tasks.update_task(
                fresh.id, {"replans_used": fresh.replans_used + 1}
            )
            assert fresh is not None
            await self._checkpoint(fresh.id, "plan_rejected")
            attempt_feedback = {**(feedback or {}), "previous_plan_error": problem}
            task = fresh

        assert proposal is not None
        if proposal.clarification_question:
            fresh = await self.tasks.get_task(task.id)
            assert fresh is not None
            await self.audit.append(
                actor="planner",
                action="task.clarification_requested",
                task_id=fresh.id,
                result="blocked",
                details={"question": proposal.clarification_question},
            )
            await self._finish_task(
                fresh,
                "blocked",
                error_code="CLARIFICATION_REQUIRED",
                error_message=proposal.clarification_question,
                reason="clarification_required",
            )
            return None

        superseded_by = (
            previous_plan.id
            if previous_plan is not None
            else (existing_plans[-1].id if existing_plans else None)
        )
        return await self._persist_plan(task, proposal, supersedes_plan_id=superseded_by)

    async def _persist_plan(
        self, task: TaskOut, proposal: PlanProposal, *, supersedes_plan_id: str | None
    ) -> PlanOut:
        version = await self.tasks.next_plan_version(task.id)
        plan = await self.tasks.create_plan(
            task_id=task.id,
            version=version,
            rationale=proposal.rationale or None,
            steps=proposal.steps,
            supersedes_plan_id=supersedes_plan_id,
            status="active",
        )
        await self.audit.append(
            actor="user" if task.workflow_ref else "planner",
            action="plan.created",
            task_id=task.id,
            result="accepted",
            details={
                "plan_id": plan.id,
                "version": plan.version,
                "step_count": len(plan.steps),
                "rationale": plan.rationale,
            },
        )
        await self._event(
            task,
            "plan.created",
            {
                "task_id": task.id,
                "plan_id": plan.id,
                "version": plan.version,
                "step_count": len(plan.steps),
                "rationale": plan.rationale,
                "supersedes_plan_id": plan.supersedes_plan_id,
                "steps": [
                    {
                        "step_key": step.step_key,
                        "title": step.title,
                        "skill": step.skill_slug,
                        "status": step.status,
                        "depends_on": step.depends_on,
                    }
                    for step in plan.steps
                ],
            },
        )
        fresh = await self.tasks.get_task(task.id)
        assert fresh is not None
        if not task.workflow_ref and fresh.status in ("planning", "replanning", "recovering", "queued"):
            fresh = await self._transition_task(fresh, "running", reason="plan_ready")
        await self._checkpoint(fresh.id, "plan_created")
        return plan

    # ------------------------------------------------------------------ #
    # Step execution: Security -> Approval -> Execution -> Perception -> Verification
    # ------------------------------------------------------------------ #

    async def _run_step(self, ctx: _RunContext, task: TaskOut, plan: PlanOut, step: StepOut) -> None:
        if not await self._honor_control(ctx):
            raise _StopDrive()
        ctx.remaining()
        fresh_task = await self.tasks.get_task(task.id)
        assert fresh_task is not None
        if fresh_task.status in TERMINAL_TASK_STATUSES:
            return
        fresh_step = await self.tasks.get_step(step.id)
        assert fresh_step is not None

        skill = self.skills.get(fresh_step.skill_slug)
        if (
            skill is None
            or skill.status != "enabled"
            or skill.manifest.version != fresh_step.skill_version
        ):
            error = {
                "code": "SKILL_UNAVAILABLE",
                "message": (
                    f"Skill '{fresh_step.skill_slug}' is not available at version "
                    f"{fresh_step.skill_version}."
                ),
            }
            await self.tasks.update_step(
                fresh_step.id,
                {"status": "failed", "failure_class": "precondition", "last_error": error},
            )
            await self._event(
                fresh_task,
                "step.state_changed",
                {
                    "task_id": fresh_task.id,
                    "step_id": fresh_step.id,
                    "step_key": fresh_step.step_key,
                    "status": "failed",
                },
            )
            await self._replan(
                ctx,
                fresh_task,
                plan,
                step=fresh_step,
                failure_class="precondition",
                error=error,
            )
            return

        if fresh_step.attempt_count >= fresh_step.max_attempts:
            await self.tasks.update_step(
                fresh_step.id,
                {
                    "status": "failed",
                    "failure_class": "precondition",
                    "last_error": {
                        "code": "STEP_ATTEMPTS_EXHAUSTED",
                        "message": "The step used all of its attempts.",
                    },
                },
            )
            await self._event(
                fresh_task,
                "step.state_changed",
                {
                    "task_id": fresh_task.id,
                    "step_id": fresh_step.id,
                    "step_key": fresh_step.step_key,
                    "status": "failed",
                },
            )
            await self._block_task(
                fresh_task,
                "STEP_ATTEMPTS_EXHAUSTED",
                "A step used all of its attempts and cannot be retried safely.",
            )
            return

        try:
            expected = ExpectedOutcome.model_validate(fresh_step.expected_outcome)
        except Exception:  # noqa: BLE001
            await self._block_task(
                fresh_task,
                "INVALID_STEP_OUTCOME",
                "The step's expected outcome is not valid.",
            )
            return

        decision = self.security.evaluate(
            skill.manifest, fresh_step.arguments, expected_outcome=expected
        )
        args_hash = hash_value(fresh_step.arguments)
        await self.audit.append(
            actor="security",
            action="policy.evaluated",
            task_id=fresh_task.id,
            step_id=fresh_step.id,
            skill_slug=fresh_step.skill_slug,
            capability=decision.capability,
            arguments_hash=args_hash,
            policy_decision=decision.outcome,
            result=decision.code or decision.outcome,
            details={
                "risk": decision.risk,
                "reason": decision.reason,
                "attempt": fresh_step.attempt_count + 1,
            },
        )
        await self._event(
            fresh_task,
            "security.evaluated",
            {
                "task_id": fresh_task.id,
                "step_id": fresh_step.id,
                "step_key": fresh_step.step_key,
                "outcome": decision.outcome,
                "capability": decision.capability,
                "risk": decision.risk,
                "code": decision.code,
                "reason": decision.reason,
            },
        )

        if decision.outcome == "deny":
            error = {
                "code": decision.code or "POLICY_DENIED",
                "message": decision.reason,
                "failure_class": "permission",
                "details": {"capability": decision.capability, "risk": decision.risk},
            }
            await self.tasks.update_step(
                fresh_step.id,
                {"status": "blocked", "failure_class": "permission", "last_error": error},
            )
            await self._event(
                fresh_task,
                "step.state_changed",
                {
                    "task_id": fresh_task.id,
                    "step_id": fresh_step.id,
                    "step_key": fresh_step.step_key,
                    "status": "blocked",
                },
            )
            await self.audit.append(
                actor="security",
                action="policy.denied",
                task_id=fresh_task.id,
                step_id=fresh_step.id,
                skill_slug=fresh_step.skill_slug,
                capability=decision.capability,
                arguments_hash=args_hash,
                policy_decision="deny",
                result="denied",
                details={"reason": decision.reason, "risk": decision.risk},
            )
            await self._event(
                fresh_task,
                "security.denied",
                {
                    "task_id": fresh_task.id,
                    "step_id": fresh_step.id,
                    "step_key": fresh_step.step_key,
                    "code": decision.code,
                    "reason": decision.reason,
                    "capability": decision.capability,
                    "risk": decision.risk,
                },
            )
            await self._block_task(
                fresh_task,
                decision.code or "POLICY_DENIED",
                f"SORA refused to run this step: {decision.reason}",
                failure_class="permission",
            )
            return

        if decision.outcome == "approval_required":
            await self._request_approval(ctx, fresh_task, fresh_step, decision, args_hash)
            return

        await self._execute_attempt(ctx, fresh_task, fresh_step, approval=None)

    async def _request_approval(
        self,
        ctx: _RunContext,
        task: TaskOut,
        step: StepOut,
        decision: PolicyDecision,
        args_hash: str,
    ) -> None:
        current_hash = action_hash_for_step(step)
        pending = await self.tasks.list_approvals(step_id=step.id, status="pending", limit=10)
        approval = next(
            (item for item in pending if hmac.compare_digest(item.action_hash, current_hash)),
            None,
        )
        if approval is None:
            request = {
                "task_id": task.id,
                "objective": task.objective,
                "step_key": step.step_key,
                "title": step.title,
                "skill_slug": step.skill_slug,
                "skill_version": step.skill_version,
                "arguments": redact_value(step.arguments),
                "expected_outcome": step.expected_outcome,
                "capability": decision.capability,
                "risk": decision.risk,
                "reason": decision.reason,
                "attempt": step.attempt_count + 1,
            }
            approval = await self.tasks.create_approval(
                task_id=task.id,
                step_id=step.id,
                action_hash=current_hash,
                capability=decision.capability,
                risk=decision.risk,
                request=request,
                expires_at=_expires_at(task.budgets.approval_wait_timeout_seconds),
            )
            await self.audit.append(
                actor="security",
                action="approval.requested",
                task_id=task.id,
                step_id=step.id,
                skill_slug=step.skill_slug,
                capability=decision.capability,
                arguments_hash=args_hash,
                policy_decision="approval_required",
                approval_id=approval.id,
                result="pending",
                details={
                    "risk": decision.risk,
                    "reason": decision.reason,
                    "attempt": step.attempt_count + 1,
                    "expires_at": approval.expires_at,
                },
            )
            await self._event(
                task,
                "approval.requested",
                {"task_id": task.id, "approval": approval.model_dump(mode="json")},
            )
        await self.tasks.update_step(
            step.id,
            {
                "status": "awaiting_approval",
                "failure_class": None,
                "last_error": {"code": "APPROVAL_REQUIRED", "message": decision.reason},
            },
        )
        await self._event(
            task,
            "step.state_changed",
            {
                "task_id": task.id,
                "step_id": step.id,
                "step_key": step.step_key,
                "status": "awaiting_approval",
                "approval_id": approval.id,
            },
        )
        fresh_task = await self._transition_task(task, "awaiting_approval", reason="approval_required")
        await self._checkpoint(fresh_task.id, "approval_requested")
        await self._publish_task_presence("approval_required", fresh_task, approval=approval)

    async def _resume_awaiting_step(
        self, ctx: _RunContext, task: TaskOut, plan: PlanOut, step: StepOut
    ) -> bool:
        fresh_task = await self.tasks.get_task(task.id)
        assert fresh_task is not None
        fresh_step = await self.tasks.get_step(step.id)
        assert fresh_step is not None
        try:
            expected = ExpectedOutcome.model_validate(fresh_step.expected_outcome)
        except Exception:  # noqa: BLE001
            await self._block_task(fresh_task, "INVALID_STEP_OUTCOME", "The step's expected outcome is not valid.")
            return False
        current_hash = action_hash_for_step(fresh_step)
        approvals = await self.tasks.list_approvals(step_id=fresh_step.id, limit=50)
        latest = approvals[0] if approvals else None
        if latest is None or latest.status in ("rejected", "expired", "cancelled"):
            if latest is not None and hmac.compare_digest(latest.action_hash, current_hash):
                code = f"APPROVAL_{latest.status.upper()}"
                message = (
                    "The user rejected this action. Nothing was executed."
                    if latest.status == "rejected"
                    else "The approval request expired or was cancelled before execution. Nothing was executed."
                )
            else:
                code = "APPROVAL_STATE_INVALID"
                message = (
                    "The approval for this step could not be matched to the exact requested "
                    "action. Nothing was executed."
                )
            await self._block_task(fresh_task, code, message, failure_class="permission")
            return False
        approval = next(
            (
                item
                for item in approvals
                if item.status in ("pending", "approved")
                and hmac.compare_digest(item.action_hash, current_hash)
            ),
            None,
        )
        if approval is None:
            # A live approval exists, but the step changed after it was
            # requested: reject the mismatched approval and execute nothing.
            await self._invalidate_approval(latest, fresh_task, fresh_step)
            return False
        if self._is_expired(approval):
            await self._expire_approval(approval, fresh_task, fresh_step)
            return False
        if approval.status == "pending":
            if fresh_task.status != "awaiting_approval":
                fresh_task = await self._transition_task(
                    fresh_task, "awaiting_approval", reason="approval_pending"
                )
            return False
        if not hmac.compare_digest(approval.action_hash, current_hash):
            await self._invalidate_approval(approval, fresh_task, fresh_step)
            return False
        skill = self.skills.get(fresh_step.skill_slug)
        if skill is None or skill.status != "enabled":
            await self._block_task(
                fresh_task,
                "SKILL_UNAVAILABLE",
                "The approved skill is no longer available.",
                failure_class="precondition",
            )
            return False
        decision = self.security.evaluate(
            skill.manifest, fresh_step.arguments, expected_outcome=expected
        )
        if decision.outcome == "deny":
            await self._block_task(
                fresh_task,
                decision.code or "POLICY_DENIED",
                f"SORA refused to run this step: {decision.reason}",
                failure_class="permission",
            )
            return False
        if fresh_step.attempt_count >= fresh_step.max_attempts:
            await self._block_task(
                fresh_task,
                "STEP_ATTEMPTS_EXHAUSTED",
                "A step used all of its attempts and cannot be retried safely.",
            )
            return False
        if fresh_task.status != "running":
            fresh_task = await self._transition_task(
                fresh_task, "running", reason="approval_granted"
            )
        await self._execute_attempt(ctx, fresh_task, fresh_step, approval=approval)
        return True

    async def _execute_attempt(
        self,
        ctx: _RunContext,
        task: TaskOut,
        step: StepOut,
        *,
        approval: ApprovalOut | None,
    ) -> None:
        if not await self._honor_control(ctx):
            raise _StopDrive()
        ctx.remaining()
        fresh_task = await self.tasks.get_task(task.id)
        assert fresh_task is not None
        if fresh_task.status in TERMINAL_TASK_STATUSES:
            return
        if fresh_task.tool_calls_used >= fresh_task.budgets.max_tool_calls:
            raise _BudgetExceeded(
                "TOOL_CALL_BUDGET_EXHAUSTED",
                "The task reached its tool-call budget.",
                terminal_status="blocked",
            )
        fresh_step = await self.tasks.get_step(step.id)
        assert fresh_step is not None
        if fresh_step.attempt_count >= fresh_step.max_attempts:
            await self._block_task(
                fresh_task,
                "STEP_ATTEMPTS_EXHAUSTED",
                "A step used all of its attempts and cannot be retried safely.",
            )
            return
        skill = self.skills.get(fresh_step.skill_slug)
        if skill is None or skill.status != "enabled":
            await self._block_task(
                fresh_task, "SKILL_UNAVAILABLE", "The skill is no longer available.", failure_class="precondition"
            )
            return

        # This boundary can wait through a sleep or gaming session. Recheck
        # the current path policy and decision before recording a side effect.
        decision = self.security.evaluate(
            skill.manifest,
            fresh_step.arguments,
            expected_outcome=ExpectedOutcome.model_validate(fresh_step.expected_outcome),
        )
        if decision.outcome == "deny":
            await self._block_task(
                fresh_task, decision.code or "POLICY_DENIED", decision.reason, failure_class="permission"
            )
            return
        if approval is not None:
            current = await self.tasks.get_approval(approval.id)
            if current is None or current.status != "approved":
                await self._block_task(
                    fresh_task, "APPROVAL_STATE_INVALID", "The action no longer has a valid approval.",
                    failure_class="permission",
                )
                return
            if self._is_expired(current):
                await self._expire_approval(current, fresh_task, fresh_step)
                return
            if not hmac.compare_digest(current.action_hash, action_hash_for_step(fresh_step)):
                await self._invalidate_approval(current, fresh_task, fresh_step)
                return
            approval = current
        elif decision.outcome == "approval_required":
            await self._block_task(
                fresh_task, "APPROVAL_REQUIRED", decision.reason, failure_class="permission"
            )
            return

        if fresh_task.workflow_ref and self._workflow_check is not None:
            try:
                await self._workflow_check(fresh_task.workflow_ref, fresh_step)
            except SoraError as error:
                await self._block_task(fresh_task, error.code, error.message, failure_class="precondition")
                return

        attempt = fresh_step.attempt_count + 1
        fresh_step = await self.tasks.update_step(
            fresh_step.id,
            {
                "status": "running",
                "attempt_count": attempt,
                "failure_class": None,
                "last_error": None,
            },
        )
        assert fresh_step is not None
        fresh_task = await self.tasks.update_task(
            fresh_task.id, {"tool_calls_used": fresh_task.tool_calls_used + 1}
        )
        assert fresh_task is not None
        tool_call_id = await self.tasks.create_tool_call(
            task_id=fresh_task.id,
            step_id=fresh_step.id,
            attempt=attempt,
            skill_slug=fresh_step.skill_slug,
            skill_version=fresh_step.skill_version,
            arguments=fresh_step.arguments,
            policy_decision=decision.outcome,
            status="running",
        )
        args_hash = hash_value(fresh_step.arguments)
        approval_id = approval.id if approval is not None else None
        await self.audit.append(
            actor="orchestrator",
            action="tool_call.started",
            task_id=fresh_task.id,
            step_id=fresh_step.id,
            skill_slug=fresh_step.skill_slug,
            capability=decision.capability,
            arguments_hash=args_hash,
            policy_decision=decision.outcome,
            approval_id=approval_id,
            result="running",
            details={"tool_call_id": tool_call_id, "attempt": attempt},
        )
        await self._event(
            fresh_task,
            "step.state_changed",
            {
                "task_id": fresh_task.id,
                "step_id": fresh_step.id,
                "step_key": fresh_step.step_key,
                "status": "running",
                "attempt": attempt,
                "approval_id": approval_id,
            },
        )
        await self._event(
            fresh_task,
            "tool_call.started",
            {
                "task_id": fresh_task.id,
                "step_id": fresh_step.id,
                "step_key": fresh_step.step_key,
                "tool_call_id": tool_call_id,
                "attempt": attempt,
                "skill": fresh_step.skill_slug,
                "policy_decision": decision.outcome,
                "risk": decision.risk,
                "approval_id": approval_id,
            },
        )
        await self._checkpoint(fresh_task.id, "before_side_effect")
        await self._publish_task_presence("executing", fresh_task)

        context = SkillContext(
            workspace_root=self.workspace_root,
            data_dir=self.data_dir,
            task_id=fresh_task.id,
            step_id=fresh_step.id,
            attempt=attempt,
        )
        started = time.monotonic()
        try:
            output = await self.executor.invoke(
                skill, fresh_step.arguments, context,
                timeout_seconds=min(fresh_step.timeout_seconds, max(0.0, ctx.deadline - started)),
            )
        except SkillExecutionError as exc:
            duration_ms = int((time.monotonic() - started) * 1000)
            error = exc.to_dict()
            await self.tasks.update_tool_call(
                tool_call_id,
                {
                    "status": "failed",
                    "error": error,
                    "completed_at": utc_now(),
                    "duration_ms": duration_ms,
                },
            )
            await self.audit.append(
                actor="execution",
                action="tool_call.failed",
                task_id=fresh_task.id,
                step_id=fresh_step.id,
                skill_slug=fresh_step.skill_slug,
                capability=decision.capability,
                arguments_hash=args_hash,
                policy_decision=decision.outcome,
                approval_id=approval_id,
                result="failed",
                details={
                    "tool_call_id": tool_call_id,
                    "attempt": attempt,
                    "duration_ms": duration_ms,
                    "error": error,
                },
            )
            await self._event(
                fresh_task,
                "tool_call.failed",
                {
                    "task_id": fresh_task.id,
                    "step_id": fresh_step.id,
                    "step_key": fresh_step.step_key,
                    "tool_call_id": tool_call_id,
                    "attempt": attempt,
                    "error": {
                        "code": exc.code,
                        "message": exc.message,
                        "failure_class": exc.failure_class,
                    },
                    "duration_ms": duration_ms,
                },
            )
            if not fresh_step.idempotent and exc.failure_class in ("transient", "internal"):
                result, _, verification_id = await self._collect_and_verify(
                    fresh_task, fresh_step, tool_call_id=tool_call_id, recovery=False,
                )
                await self._apply_verification(ctx, fresh_task, fresh_step, result, verification_id=verification_id)
                return
            await self._handle_step_failure(
                ctx,
                fresh_task,
                fresh_step,
                failure_class=exc.failure_class,
                error=error,
            )
            return

        duration_ms = int((time.monotonic() - started) * 1000)
        safe_output = redact_value(output)
        await self.tasks.update_tool_call(
            tool_call_id,
            {"status": "executed", "completed_at": utc_now(), "duration_ms": duration_ms},
        )
        await self.audit.append(
            actor="execution",
            action="tool_call.executed",
            task_id=fresh_task.id,
            step_id=fresh_step.id,
            skill_slug=fresh_step.skill_slug,
            capability=decision.capability,
            arguments_hash=args_hash,
            policy_decision=decision.outcome,
            approval_id=approval_id,
            result="executed",
            details={
                "tool_call_id": tool_call_id,
                "attempt": attempt,
                "duration_ms": duration_ms,
                "output_summary": truncate_text(
                    json.dumps(safe_output, ensure_ascii=False, sort_keys=True), 500
                ),
            },
        )
        await self._event(
            fresh_task,
            "tool_call.completed",
            {
                "task_id": fresh_task.id,
                "step_id": fresh_step.id,
                "step_key": fresh_step.step_key,
                "tool_call_id": tool_call_id,
                "attempt": attempt,
                "duration_ms": duration_ms,
                "output": safe_output,
            },
        )
        await self._checkpoint(fresh_task.id, "after_side_effect")

        fresh_step = await self.tasks.update_step(fresh_step.id, {"status": "verifying"})
        assert fresh_step is not None
        await self._event(
            fresh_task,
            "step.state_changed",
            {
                "task_id": fresh_task.id,
                "step_id": fresh_step.id,
                "step_key": fresh_step.step_key,
                "status": "verifying",
            },
        )
        result, _observation_id, verification_id = await self._collect_and_verify(
            fresh_task,
            fresh_step,
            tool_call_id=tool_call_id,
            recovery=False,
            execution_output=output,
        )
        await self._apply_verification(
            ctx, fresh_task, fresh_step, result, verification_id=verification_id
        )

    async def _collect_and_verify(
        self,
        task: TaskOut,
        step: StepOut,
        *,
        tool_call_id: str | None,
        recovery: bool,
        execution_output: dict[str, Any] | None = None,
    ) -> tuple[VerificationResult, str, str]:
        expected = ExpectedOutcome.model_validate(step.expected_outcome)
        observation: Observation = await self.perception.observe_path(
            expected,
            task_id=task.id,
            step_id=step.id,
            execution_output=execution_output,
            recovery=recovery,
        )
        observation_id = await self.tasks.add_observation(
            task_id=task.id,
            step_id=step.id,
            tool_call_id=tool_call_id,
            source=observation.source,
            observation_type=observation.observation_type,
            payload=observation.payload,
            summary=observation.summary,
            artifact_ref=observation.artifact_ref,
            payload_hash=observation.payload_hash,
        )
        result = self.verification.verify(expected, observation)
        evidence = dict(result.evidence)
        if recovery:
            evidence["recovery"] = True
        verification_id = await self.tasks.add_verification(
            task_id=task.id,
            step_id=step.id,
            tool_call_id=tool_call_id,
            verdict=result.verdict,
            evidence=evidence,
            verifier=result.verifier,
            verifier_version=result.verifier_version,
        )
        await self._event(
            task,
            "observation.recorded",
            {
                "task_id": task.id,
                "step_id": step.id,
                "step_key": step.step_key,
                "observation_id": observation_id,
                "source": observation.source,
                "summary": observation.summary,
                "payload_hash": observation.payload_hash,
                "recovery": recovery,
            },
        )
        await self._event(
            task,
            "verification.completed",
            {
                "task_id": task.id,
                "step_id": step.id,
                "step_key": step.step_key,
                "verification_id": verification_id,
                "verdict": result.verdict,
                "checks": evidence.get("checks", []),
                "observation_hash": observation.payload_hash,
                "recovery": recovery,
            },
        )
        return result, observation_id, verification_id

    async def _apply_verification(
        self,
        ctx: _RunContext,
        task: TaskOut,
        step: StepOut,
        result: VerificationResult,
        *,
        verification_id: str,
    ) -> None:
        fresh_task = await self.tasks.get_task(task.id)
        assert fresh_task is not None
        fresh_step = await self.tasks.get_step(step.id)
        assert fresh_step is not None
        if result.verdict == "verified":
            await self.tasks.update_step(
                fresh_step.id, {"status": "verified", "failure_class": None, "last_error": None}
            )
            await self._event(
                fresh_task,
                "step.state_changed",
                {
                    "task_id": fresh_task.id,
                    "step_id": fresh_step.id,
                    "step_key": fresh_step.step_key,
                    "status": "verified",
                },
            )
            await self._event(
                fresh_task,
                "step.completed",
                {
                    "task_id": fresh_task.id,
                    "step_id": fresh_step.id,
                    "step_key": fresh_step.step_key,
                    "status": "verified",
                    "verification_id": verification_id,
                    "attempt": fresh_step.attempt_count,
                },
            )
            await self.audit.append(
                actor="verifier",
                action="verification.passed",
                task_id=fresh_task.id,
                step_id=fresh_step.id,
                skill_slug=fresh_step.skill_slug,
                result="verified",
                details={
                    "verification_id": verification_id,
                    "attempt": fresh_step.attempt_count,
                },
            )
            await self._checkpoint(fresh_task.id, "step_verified")
            return
        if result.verdict == "uncertain" or not fresh_step.idempotent:
            error = {
                "code": "VERIFICATION_UNCERTAIN",
                "message": "SORA could not determine whether the expected outcome was met.",
                "failure_class": "verification_mismatch",
                "details": {
                    "verification_id": verification_id,
                    "checks": result.evidence.get("checks", []),
                },
            }
            await self.tasks.update_step(
                fresh_step.id,
                {"status": "uncertain", "failure_class": "verification_mismatch", "last_error": error},
            )
            await self._event(
                fresh_task,
                "step.state_changed",
                {
                    "task_id": fresh_task.id,
                    "step_id": fresh_step.id,
                    "step_key": fresh_step.step_key,
                    "status": "uncertain",
                },
            )
            await self.audit.append(
                actor="verifier",
                action="verification.uncertain",
                task_id=fresh_task.id,
                step_id=fresh_step.id,
                skill_slug=fresh_step.skill_slug,
                result="uncertain",
                details={
                    "verification_id": verification_id,
                    "checks": result.evidence.get("checks", []),
                },
            )
            await self._block_task(
                fresh_task,
                "UNCERTAIN_STEP_REQUIRES_REVIEW",
                "A step produced an uncertain outcome. SORA stopped instead of guessing.",
                failure_class="verification_mismatch",
            )
            return
        error = {
            "code": "VERIFICATION_FAILED",
            "message": "Fresh observation did not match the expected outcome.",
            "failure_class": "verification_mismatch",
            "details": {
                "verification_id": verification_id,
                "checks": result.evidence.get("checks", []),
            },
        }
        await self.audit.append(
            actor="verifier",
            action="verification.failed",
            task_id=fresh_task.id,
            step_id=fresh_step.id,
            skill_slug=fresh_step.skill_slug,
            result="failed",
            details={
                "verification_id": verification_id,
                "checks": result.evidence.get("checks", []),
                "attempt": fresh_step.attempt_count,
            },
        )
        await self._handle_step_failure(
            ctx,
            fresh_task,
            fresh_step,
            failure_class="verification_mismatch",
            error=error,
        )

    async def _handle_step_failure(
        self,
        ctx: _RunContext,
        task: TaskOut,
        step: StepOut,
        *,
        failure_class: FailureClass,
        error: dict[str, Any],
    ) -> None:
        fresh_task = await self.tasks.get_task(task.id)
        assert fresh_task is not None
        if fresh_task.status in TERMINAL_TASK_STATUSES:
            return
        fresh_step = await self.tasks.get_step(step.id)
        assert fresh_step is not None

        if failure_class == "transient" and fresh_step.attempt_count < fresh_step.max_attempts:
            backoff = min(fresh_task.budgets.retry_backoff_seconds * fresh_step.attempt_count, 5.0)
            await self.tasks.update_step(
                fresh_step.id,
                {"status": "pending", "failure_class": "transient", "last_error": error},
            )
            await self._event(
                fresh_task,
                "step.state_changed",
                {
                    "task_id": fresh_task.id,
                    "step_id": fresh_step.id,
                    "step_key": fresh_step.step_key,
                    "status": "pending",
                    "reason": "retry_scheduled",
                },
            )
            await self.audit.append(
                actor="orchestrator",
                action="step.retry_scheduled",
                task_id=fresh_task.id,
                step_id=fresh_step.id,
                skill_slug=fresh_step.skill_slug,
                result="retry_scheduled",
                details={
                    "code": error.get("code"),
                    "attempt": fresh_step.attempt_count,
                    "max_attempts": fresh_step.max_attempts,
                    "backoff_seconds": backoff,
                },
            )
            await self._event(
                fresh_task,
                "step.retry_scheduled",
                {
                    "task_id": fresh_task.id,
                    "step_id": fresh_step.id,
                    "step_key": fresh_step.step_key,
                    "attempt": fresh_step.attempt_count,
                    "max_attempts": fresh_step.max_attempts,
                    "backoff_seconds": backoff,
                    "error": error,
                },
            )
            await self._checkpoint(fresh_task.id, "step_retry_scheduled")
            if backoff > 0:
                await self._sleep_with_control(ctx, backoff)
            return

        await self.tasks.update_step(
            fresh_step.id,
            {"status": "failed", "failure_class": failure_class, "last_error": error},
        )
        await self._event(
            fresh_task,
            "step.state_changed",
            {
                "task_id": fresh_task.id,
                "step_id": fresh_step.id,
                "step_key": fresh_step.step_key,
                "status": "failed",
                "failure_class": failure_class,
            },
        )
        await self._event(
            fresh_task,
            "step.failed",
            {
                "task_id": fresh_task.id,
                "step_id": fresh_step.id,
                "step_key": fresh_step.step_key,
                "failure_class": failure_class,
                "error": {
                    "code": error.get("code"),
                    "message": error.get("message"),
                    "failure_class": failure_class,
                },
                "attempts": fresh_step.attempt_count,
            },
        )
        await self.audit.append(
            actor="orchestrator",
            action="step.failed",
            task_id=fresh_task.id,
            step_id=fresh_step.id,
            skill_slug=fresh_step.skill_slug,
            result="failed",
            details={
                "code": error.get("code"),
                "failure_class": failure_class,
                "attempt": fresh_step.attempt_count,
            },
        )

        if failure_class in ("transient", "precondition", "invalid_arguments", "verification_mismatch"):
            plan = await self.tasks.get_active_plan(fresh_task.id)
            if plan is None:
                await self._block_task(
                    fresh_task,
                    error.get("code") or "STEP_FAILED",
                    str(error.get("message") or "The step failed."),
                    failure_class=failure_class,
                )
                return
            await self._replan(
                ctx,
                fresh_task,
                plan,
                step=fresh_step,
                failure_class=failure_class,
                error=error,
            )
            return
        if failure_class == "external_dependency":
            await self._block_task(
                fresh_task,
                str(error.get("code") or "EXTERNAL_DEPENDENCY"),
                str(error.get("message") or "The action needs something that is not available right now."),
                failure_class="external_dependency",
            )
            return
        if failure_class == "permission":
            await self._block_task(
                fresh_task,
                str(error.get("code") or "PERMISSION_DENIED"),
                str(error.get("message") or "The action was not permitted."),
                failure_class="permission",
            )
            return
        await self._block_task(
            fresh_task,
            str(error.get("code") or "SKILL_INTERNAL_ERROR"),
            str(error.get("message") or "The skill hit an internal error. SORA stopped safely."),
            failure_class="internal",
        )

    async def _sleep_with_control(self, ctx: _RunContext, seconds: float) -> None:
        deadline = time.monotonic() + seconds
        while True:
            if ctx.control.cancel_requested or ctx.control.pause_requested or self.power_suspended:
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            await asyncio.sleep(min(remaining, 0.05))

    async def _replan_feedback(
        self,
        task: TaskOut,
        plan: PlanOut | None,
        *,
        step: StepOut,
        failure_class: str,
        error: dict[str, Any],
    ) -> dict[str, Any]:
        steps = plan.steps if plan is not None else await self.tasks.list_steps_for_task(task.id)
        return {
            "objective": task.objective,
            "failed_step": {
                "step_key": step.step_key,
                "title": step.title,
                "skill": step.skill_slug,
                "attempts": step.attempt_count,
                "failure_class": failure_class,
                "error": {
                    "code": error.get("code"),
                    "message": truncate_text(str(error.get("message", "")), 400),
                    "details": redact_value(error.get("details") or {}),
                },
            },
            "previous_plan": [
                {
                    "step_key": item.step_key,
                    "title": item.title,
                    "skill": item.skill_slug,
                    "status": item.status,
                }
                for item in steps
            ],
            "already_verified": [
                {
                    "step_key": item.step_key,
                    "title": item.title,
                    "skill": item.skill_slug,
                    "expected_outcome": item.expected_outcome,
                }
                for item in steps
                if item.status == "verified"
            ],
            "instructions": (
                "The previous plan did not succeed. Propose a different, smaller plan that "
                "still achieves the objective and does not repeat the failed approach "
                "unchanged. Steps listed in already_verified remain completed as evidence; "
                "do not redo them unless the objective requires it."
            ),
        }

    async def _replan(
        self,
        ctx: _RunContext,
        task: TaskOut,
        plan: PlanOut | None,
        *,
        step: StepOut,
        failure_class: str,
        error: dict[str, Any],
    ) -> PlanOut | None:
        fresh = await self.tasks.get_task(task.id)
        assert fresh is not None
        if fresh.status in TERMINAL_TASK_STATUSES:
            return None
        if fresh.replans_used >= fresh.budgets.max_replans:
            await self._block_task(
                fresh,
                "REPLAN_BUDGET_EXHAUSTED",
                (
                    "The plan could not be completed within its replan budget "
                    f"({fresh.budgets.max_replans}). Last failure: "
                    f"{error.get('message', 'unknown failure')}"
                ),
                failure_class=failure_class if failure_class in ("transient", "precondition", "invalid_arguments", "verification_mismatch") else "internal",
            )
            return None
        fresh = await self.tasks.update_task(fresh.id, {"replans_used": fresh.replans_used + 1})
        assert fresh is not None
        feedback = await self._replan_feedback(
            fresh, plan, step=step, failure_class=failure_class, error=error
        )
        await self.audit.append(
            actor="orchestrator",
            action="step.replan_requested",
            task_id=fresh.id,
            step_id=step.id,
            skill_slug=step.skill_slug,
            result="replanning",
            details={
                "reason": error.get("code"),
                "failure_class": failure_class,
                "replans_used": fresh.replans_used,
                "max_replans": fresh.budgets.max_replans,
            },
        )
        await self._event(
            fresh,
            "step.replan_requested",
            {
                "task_id": fresh.id,
                "step_id": step.id,
                "step_key": step.step_key,
                "reason": error.get("code"),
                "failure_class": failure_class,
                "replans_used": fresh.replans_used,
                "max_replans": fresh.budgets.max_replans,
            },
        )
        return await self._plan_phase(ctx, fresh, feedback=feedback, previous_plan=plan)

    # ------------------------------------------------------------------ #
    # User controls: pause, resume, cancel
    # ------------------------------------------------------------------ #

    async def pause_task(self, task_id: str) -> TaskOut:
        async with self._control_lock(task_id):
            return await self._pause_task(task_id)

    async def _pause_task(self, task_id: str) -> TaskOut:
        task = await self.get_task(task_id)
        if task.status in TERMINAL_TASK_STATUSES:
            raise SoraError("TASK_NOT_RUNNABLE", "A finished task cannot be paused.", status_code=409)
        if task.status == "paused":
            return task
        control = self._controls.get(task_id)
        if control is not None:
            if not control.pause_requested:
                control.pause_settled.clear()
                control.pause_requested = True
            control.wake.set()
            deadline = time.monotonic() + 3.0
            refreshed = task
            while time.monotonic() < deadline:
                refreshed = await self.get_task(task_id)
                if (
                    refreshed.status in TERMINAL_TASK_STATUSES
                    or (refreshed.status == "paused" and control.pause_settled.is_set())
                ):
                    return refreshed
                if control.finished.is_set():
                    break
                await asyncio.sleep(0.01)
            if not control.finished.is_set():
                return refreshed
            task = refreshed
        previous = task.status
        updated = await self.tasks.update_task(
            task.id, {"status": "paused", "paused_reason": "user_paused"}
        )
        assert updated is not None
        await self.audit.append(
            actor="user",
            action="task.paused",
            task_id=task.id,
            result="paused",
            details={"previous_status": previous},
        )
        await self._event(
            updated,
            "task.state_changed",
            {
                "task_id": task.id,
                "status": "paused",
                "previous": previous,
                "reason": "user_paused",
            },
        )
        await self._checkpoint(task.id, "task_paused")
        return updated

    async def resume_task(self, task_id: str, *, background: bool = True) -> TaskOut:
        async with self._control_lock(task_id):
            return await self._resume_task(task_id, background=background)

    async def _resume_task(self, task_id: str, *, background: bool) -> TaskOut:
        task = await self.get_task(task_id)
        if task.status in TERMINAL_TASK_STATUSES:
            raise SoraError(
                "TASK_NOT_RESUMABLE", "A finished task cannot be resumed.", status_code=409
            )
        control = self._controls.get(task_id)
        if control is not None and control.yielded_slot:
            await control.finished.wait()
            control = None
        if control is not None:
            if control.pause_requested or task.status == "paused":
                control.pause_requested = False
                control.wake.set()
                deadline = time.monotonic() + 3.0
                while time.monotonic() < deadline:
                    refreshed = await self.get_task(task_id)
                    if refreshed.status != "paused":
                        return refreshed
                    await asyncio.sleep(0.01)
            return task
        if task.status in ("paused", "recovering"):
            previous = task.status
            refreshed = await self.tasks.update_task(
                task.id, {"status": "queued", "paused_reason": None}
            )
            assert refreshed is not None
            await self.audit.append(
                actor="user",
                action="recovery.resumed" if previous == "recovering" else "task.resumed",
                task_id=task.id,
                result="queued",
                details={"previous_status": previous},
            )
            await self._event(
                refreshed,
                "task.state_changed",
                {
                    "task_id": task.id,
                    "status": "queued",
                    "previous": previous,
                    "reason": "resumed",
                },
            )
            await self._checkpoint(task.id, "task_resumed")
            if background:
                self.submit_background(task_id)
            return refreshed
        if task.status == "awaiting_approval":
            plan = await self.tasks.get_active_plan(task.id)
            awaiting = next(
                (step for step in (plan.steps if plan else []) if step.status == "awaiting_approval"),
                None,
            )
            if awaiting is None:
                raise SoraError(
                    "TASK_NOT_RESUMABLE",
                    "The task has no approval request to resume.",
                    status_code=409,
                )
            current_hash = action_hash_for_step(awaiting)
            approvals = await self.tasks.list_approvals(step_id=awaiting.id, limit=50)
            approved = next(
                (
                    item
                    for item in approvals
                    if item.status == "approved"
                    and hmac.compare_digest(item.action_hash, current_hash)
                ),
                None,
            )
            if approved is None:
                raise SoraError(
                    "APPROVAL_REQUIRED",
                    "This task is waiting for an approval decision.",
                    status_code=409,
                )
            if background:
                self.submit_background(task_id)
            return task
        if task.status in ("queued", "planning", "running", "replanning"):
            if background:
                self.submit_background(task_id)
            return task
        raise SoraError(
            "TASK_NOT_RESUMABLE",
            f"A task in state '{task.status}' cannot be resumed.",
            status_code=409,
        )

    async def cancel_task(self, task_id: str) -> TaskOut:
        async with self._control_lock(task_id):
            return await self._cancel_task(task_id)

    async def _cancel_task(self, task_id: str) -> TaskOut:
        task = await self.get_task(task_id)
        if task.status in TERMINAL_TASK_STATUSES:
            return task
        control = self._controls.get(task_id)
        if control is not None:
            control.cancel_requested = True
            control.wake.set()
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                refreshed = await self.get_task(task_id)
                if refreshed.status in TERMINAL_TASK_STATUSES:
                    return refreshed
                if control.finished.is_set():
                    await self._cancel_active_task(refreshed)
                    return await self.get_task(task_id)
                await asyncio.sleep(0.01)
            return await self.get_task(task_id)
        await self._cancel_active_task(task)
        return await self.get_task(task_id)

    async def retry_task(self, task_id: str) -> TaskOut:
        task = await self.get_task(task_id)
        if task.status in TERMINAL_TASK_STATUSES:
            raise SoraError(
                "TASK_NOT_RETRYABLE",
                "Finished tasks cannot be retried in place. Send a new request to start a fresh task.",
                status_code=409,
            )
        return await self.resume_task(task_id)

    # ------------------------------------------------------------------ #
    # Approvals
    # ------------------------------------------------------------------ #

    @staticmethod
    def _is_expired(approval: ApprovalOut) -> bool:
        try:
            return datetime.now(timezone.utc) >= _parse_ts(approval.expires_at)
        except ValueError:
            return True

    async def _expire_approval(
        self, approval: ApprovalOut, task: TaskOut, step: StepOut
    ) -> ApprovalOut:
        updated = await self.tasks.update_approval(
            approval.id,
            {
                "status": "expired",
                "decided_at": utc_now(),
                "decision_channel": "system",
                "decided_by": "system",
            },
        )
        await self.audit.append(
            actor="system",
            action="approval.expired",
            task_id=task.id,
            step_id=step.id,
            skill_slug=step.skill_slug,
            capability=approval.capability,
            approval_id=approval.id,
            policy_decision="approval_required",
            result="expired",
            details={"expires_at": approval.expires_at},
        )
        await self._event(
            task,
            "approval.expired",
            {
                "task_id": task.id,
                "approval_id": approval.id,
                "step_id": step.id,
                "expires_at": approval.expires_at,
            },
        )
        fresh_task = await self.tasks.get_task(task.id)
        if fresh_task is not None and fresh_task.status not in TERMINAL_TASK_STATUSES:
            await self._block_task(
                fresh_task,
                "APPROVAL_EXPIRED",
                "The approval request expired before SORA could run the action. Nothing was executed.",
                failure_class="permission",
            )
        assert updated is not None
        return updated

    async def _invalidate_approval(
        self, approval: ApprovalOut, task: TaskOut, step: StepOut
    ) -> ApprovalOut:
        current_hash = action_hash_for_step(step)
        updated = await self.tasks.update_approval(
            approval.id,
            {
                "status": "expired",
                "decided_at": utc_now(),
                "decision_channel": "system",
                "decided_by": "system",
            },
        )
        await self.audit.append(
            actor="security",
            action="approval.invalidated",
            task_id=task.id,
            step_id=step.id,
            skill_slug=step.skill_slug,
            capability=approval.capability,
            approval_id=approval.id,
            policy_decision="approval_required",
            result="invalidated",
            details={
                "reason": "action_hash_mismatch",
                "requested_hash": approval.action_hash,
                "current_hash": current_hash,
            },
        )
        await self._event(
            task,
            "approval.invalidated",
            {
                "task_id": task.id,
                "approval_id": approval.id,
                "step_id": step.id,
                "reason": "action_hash_mismatch",
            },
        )
        fresh_task = await self.tasks.get_task(task.id)
        if fresh_task is not None and fresh_task.status not in TERMINAL_TASK_STATUSES:
            await self._block_task(
                fresh_task,
                "APPROVAL_ACTION_MISMATCH",
                "The approved action no longer matches the stored request. SORA rejected it and executed nothing.",
                failure_class="permission",
            )
        assert updated is not None
        return updated

    async def decide_approval(
        self,
        approval_id: str,
        *,
        decision: str,
        decided_by: str = "local-user",
        channel: str = "ui",
        resume_in_turn: bool = False,
    ) -> ApprovalDecisionOut:
        if decision not in ("approved", "rejected"):
            raise SoraError(
                "INVALID_DECISION",
                "The approval decision must be 'approved' or 'rejected'.",
                status_code=422,
            )
        approval = await self.tasks.get_approval(approval_id)
        if approval is None:
            raise NotFoundError("Approval not found.")
        async with self._control_lock(approval.task_id):
            return await self._decide_approval(
                approval_id, decision, decided_by, channel, resume_in_turn=resume_in_turn
            )

    async def _decide_approval(
        self, approval_id: str, decision: str, decided_by: str, channel: str,
        *, resume_in_turn: bool = False,
    ) -> ApprovalDecisionOut:
        approval = await self.tasks.get_approval(approval_id)
        if approval is None:
            raise NotFoundError("Approval not found.")
        if approval.status != "pending":
            raise SoraError(
                "APPROVAL_ALREADY_DECIDED",
                f"This approval is already {approval.status}.",
                status_code=409,
                details={"status": approval.status},
            )
        task = await self.get_task(approval.task_id)
        step = await self.tasks.get_step(approval.step_id)
        if step is None or task.status in TERMINAL_TASK_STATUSES or step.status != "awaiting_approval":
            raise SoraError(
                "APPROVAL_STALE", "The approval request is no longer active.", status_code=409
            )
        if self._is_expired(approval):
            await self._expire_approval(approval, task, step)
            await self._report_background(await self.get_task(task.id))
            raise SoraError(
                "APPROVAL_EXPIRED",
                "The approval request expired before a decision was made. Nothing was executed.",
                status_code=409,
                details={"approval_id": approval.id, "task_id": task.id},
            )
        current_hash = action_hash_for_step(step)
        if not hmac.compare_digest(current_hash, approval.action_hash):
            await self._invalidate_approval(approval, task, step)
            await self._report_background(await self.get_task(task.id))
            raise SoraError(
                "APPROVAL_ACTION_MISMATCH",
                "The requested action changed after approval was requested. The approval was rejected and nothing was executed.",
                status_code=409,
                details={"approval_id": approval.id, "task_id": task.id},
            )
        if channel in ("voice", "text") and decision == "approved" and approval.risk != "R2":
            raise SoraError(
                "APPROVAL_UI_REQUIRED", "Review and approve this action in SORA.", status_code=409
            )
        updated = await self.tasks.update_approval(
            approval.id,
            {"status": decision, "decided_at": utc_now(), "decision_channel": channel, "decided_by": decided_by},
            require_pending=True,
        )
        if updated is None:
            raise SoraError("APPROVAL_ALREADY_DECIDED", "This approval is no longer pending.", status_code=409)
        if decision == "rejected":
            await self.audit.append(
                actor=decided_by,
                action="approval.rejected",
                task_id=task.id,
                step_id=step.id,
                skill_slug=step.skill_slug,
                capability=approval.capability,
                approval_id=approval.id,
                policy_decision="approval_required",
                result="rejected",
                details={"risk": approval.risk, "channel": channel},
            )
            await self._event(
                task,
                "approval.decided",
                {
                    "task_id": task.id,
                    "approval_id": approval.id,
                    "step_id": step.id,
                    "status": "rejected",
                    "decided_by": decided_by,
                    "channel": channel,
                },
            )
            await self._block_task(
                task,
                "APPROVAL_REJECTED",
                "The user rejected this action. Nothing was executed.",
                failure_class="permission",
            )
            refreshed_task = await self.get_task(task.id)
            if not resume_in_turn:
                await self._report_background(refreshed_task)
            return ApprovalDecisionOut(approval=updated, task=refreshed_task)

        await self.audit.append(
            actor=decided_by,
            action="approval.approved",
            task_id=task.id,
            step_id=step.id,
            skill_slug=step.skill_slug,
            capability=approval.capability,
            approval_id=approval.id,
            policy_decision="approval_required",
            result="approved",
            details={
                "risk": approval.risk,
                "channel": channel,
                "action_hash": approval.action_hash,
            },
        )
        await self._event(
            task,
            "approval.decided",
            {
                "task_id": task.id,
                "approval_id": approval.id,
                "step_id": step.id,
                "status": "approved",
                "decided_by": decided_by,
                "channel": channel,
            },
        )
        await self._checkpoint(task.id, "approval_granted")
        await self.presence.set_busy_state(
            "executing",
            detail=await self._task_presence_detail(task.id),
            conversation_id=task.conversation_id,
            turn_id=task.turn_id,
        )
        if not resume_in_turn:
            self.submit_background(task.id)
        refreshed_task = await self.get_task(task.id)
        return ApprovalDecisionOut(approval=updated, task=refreshed_task)

    # ------------------------------------------------------------------ #
    # Startup recovery
    # ------------------------------------------------------------------ #

    async def recover_interrupted_tasks(self) -> list[str]:
        """Move tasks interrupted by a crash/restart into a safe recovering state.

        Recovery never blindly repeats a side effect. For a step that was
        running or being verified, a fresh observation is verified first:
        verified -> complete the step; idempotent and unverified -> schedule a
        retry for after an explicit resume; otherwise -> mark uncertain and
        block the task for review.
        """
        recovered: list[str] = []
        statuses = [*INTERRUPTED_TASK_STATUSES, "queued"]
        for task in await self.tasks.list_tasks_with_statuses(statuses):
            await self.tasks.close_execution_budget(task.id, time.time())
            previous = task.status
            updated = await self.tasks.update_task(
                task.id, {"status": "recovering", "paused_reason": None}
            )
            assert updated is not None
            await self.audit.append(
                actor="system",
                action="recovery.detected",
                task_id=task.id,
                result="recovering",
                details={"previous_status": previous},
            )
            if previous != "recovering":
                await self._event(
                    updated,
                    "task.state_changed",
                    {
                        "task_id": task.id,
                        "status": "recovering",
                        "previous": previous,
                        "reason": "startup_recovery",
                    },
                )
            await self._event(
                updated,
                "task.recovering",
                {
                    "task_id": task.id,
                    "previous_status": previous,
                    "message": "SORA restarted while this task was in progress. It will not continue on its own.",
                },
            )
            await self._checkpoint(task.id, "recovery_detected")
            plan = await self.tasks.get_active_plan(task.id)
            if plan is not None:
                for step in plan.steps:
                    if step.status in ("running", "verifying"):
                        await self._recover_step_outcome(updated, step)
            fresh = await self.get_task(task.id)
            if fresh.status == "recovering":
                await self._checkpoint(task.id, "recovery_ready_to_resume")
                await self._report_recovery_offer(fresh)
            elif fresh.status in TERMINAL_TASK_STATUSES:
                await self._report_background(fresh)
            recovered.append(task.id)

        for task in await self.tasks.list_tasks_with_statuses(["awaiting_approval"]):
            await self.tasks.close_execution_budget(task.id, time.time())
            await self._revalidate_waiting_task(task)
            recovered.append(task.id)
        for task in await self.tasks.list_tasks_with_statuses(["paused"]):
            await self.tasks.close_execution_budget(task.id, time.time())
        return recovered

    async def _recover_step_outcome(self, task: TaskOut, step: StepOut) -> bool:
        tool_calls = await self.tasks.list_tool_calls(step_id=step.id)
        interrupted_ids: list[str] = []
        for call in tool_calls:
            if call["status"] == "running":
                await self.tasks.update_tool_call(
                    call["id"],
                    {
                        "status": "interrupted",
                        "completed_at": utc_now(),
                        "error": {
                            "code": "PROCESS_INTERRUPTED",
                            "message": "SORA stopped before recording the result of this call.",
                            "failure_class": "transient",
                        },
                    },
                )
                interrupted_ids.append(call["id"])
        last_call_id = (
            interrupted_ids[-1]
            if interrupted_ids
            else (tool_calls[-1]["id"] if tool_calls else None)
        )
        result, observation_id, verification_id = await self._collect_and_verify(
            task, step, tool_call_id=last_call_id, recovery=True
        )
        fresh_task = await self.get_task(task.id)
        fresh_step = await self.tasks.get_step(step.id)
        assert fresh_step is not None
        if result.verdict == "verified":
            await self.tasks.update_step(
                fresh_step.id, {"status": "verified", "failure_class": None, "last_error": None}
            )
            await self._event(
                fresh_task,
                "step.state_changed",
                {
                    "task_id": fresh_task.id,
                    "step_id": fresh_step.id,
                    "step_key": fresh_step.step_key,
                    "status": "verified",
                    "recovery": True,
                    "verification_id": verification_id,
                },
            )
            await self.audit.append(
                actor="recovery",
                action="recovery.step_verified",
                task_id=fresh_task.id,
                step_id=fresh_step.id,
                skill_slug=fresh_step.skill_slug,
                result="verified",
                details={
                    "verification_id": verification_id,
                    "observation_id": observation_id,
                    "interrupted_tool_calls": interrupted_ids,
                },
            )
            await self._checkpoint(fresh_task.id, "recovery_step_verified")
            return False
        error = {
            "code": "RECOVERY_OUTCOME_UNKNOWN",
            "message": "SORA restarted while this step was running and could not verify that its side effect happened.",
            "details": {
                "verification_id": verification_id,
                "verdict": result.verdict,
                "checks": result.evidence.get("checks", []),
            },
        }
        if fresh_step.idempotent and fresh_step.attempt_count < fresh_step.max_attempts:
            await self.tasks.update_step(
                fresh_step.id,
                {"status": "pending", "failure_class": "transient", "last_error": error},
            )
            await self._event(
                fresh_task,
                "step.state_changed",
                {
                    "task_id": fresh_task.id,
                    "step_id": fresh_step.id,
                    "step_key": fresh_step.step_key,
                    "status": "pending",
                    "recovery": True,
                    "reason": "idempotent_step_must_be_retried_after_resume",
                },
            )
            await self.audit.append(
                actor="recovery",
                action="recovery.step_retry_required",
                task_id=fresh_task.id,
                step_id=fresh_step.id,
                skill_slug=fresh_step.skill_slug,
                result="pending",
                details={
                    "verification_id": verification_id,
                    "verdict": result.verdict,
                    "attempt": fresh_step.attempt_count,
                    "max_attempts": fresh_step.max_attempts,
                },
            )
            await self._checkpoint(fresh_task.id, "recovery_step_retry_required")
            return False

        await self.tasks.update_step(
            fresh_step.id,
            {
                "status": "uncertain",
                "failure_class": "verification_mismatch",
                "last_error": {**error, "code": "UNCERTAIN_STEP_REQUIRES_REVIEW"},
            },
        )
        await self._event(
            fresh_task,
            "step.state_changed",
            {
                "task_id": fresh_task.id,
                "step_id": fresh_step.id,
                "step_key": fresh_step.step_key,
                "status": "uncertain",
                "recovery": True,
            },
        )
        await self.audit.append(
            actor="recovery",
            action="recovery.step_uncertain",
            task_id=fresh_task.id,
            step_id=fresh_step.id,
            skill_slug=fresh_step.skill_slug,
            result="uncertain",
            details={
                "verification_id": verification_id,
                "verdict": result.verdict,
                "idempotent": fresh_step.idempotent,
                "attempts": fresh_step.attempt_count,
            },
        )
        await self._block_task(
            fresh_task,
            "UNCERTAIN_STEP_REQUIRES_REVIEW",
            (
                f"SORA restarted while '{fresh_step.title}' was running and could not verify "
                "its outcome. Because this step is not safe to repeat automatically, it was "
                "not retried."
            ),
            failure_class="verification_mismatch",
        )
        return True

    async def _revalidate_waiting_task(self, task: TaskOut) -> None:
        plan = await self.tasks.get_active_plan(task.id)
        awaiting = next(
            (step for step in (plan.steps if plan else []) if step.status == "awaiting_approval"),
            None,
        )
        if plan is None or awaiting is None:
            await self._block_task(
                task,
                "APPROVAL_STATE_INVALID",
                "SORA restarted and could not match the pending approval to its plan. Nothing was executed.",
                failure_class="permission",
            )
            await self._report_background(await self.get_task(task.id))
            return
        approvals = await self.tasks.list_approvals(step_id=awaiting.id, limit=50)
        current_hash = action_hash_for_step(awaiting)
        active = next(
            (
                item
                for item in approvals
                if item.status in ("pending", "approved")
                and hmac.compare_digest(item.action_hash, current_hash)
            ),
            None,
        )
        if active is None:
            await self._block_task(
                task,
                "APPROVAL_STATE_INVALID",
                "SORA restarted and the pending approval no longer matches the requested action. Nothing was executed.",
                failure_class="permission",
            )
            await self._report_background(await self.get_task(task.id))
            return
        if self._is_expired(active):
            await self._expire_approval(active, task, awaiting)
            await self._report_background(await self.get_task(task.id))
            return
        await self.audit.append(
            actor="system",
            action="recovery.approval_revalidated",
            task_id=task.id,
            step_id=awaiting.id,
            skill_slug=awaiting.skill_slug,
            capability=active.capability,
            approval_id=active.id,
            result=active.status,
            details={"expires_at": active.expires_at},
        )
        await self._checkpoint(task.id, "recovery_approval_validated")
        await self._event(
            task,
            "approval.revalidated",
            {
                "task_id": task.id,
                "approval_id": active.id,
                "status": active.status,
                "expires_at": active.expires_at,
            },
        )
        if active.status == "approved":
            # The user already approved this exact action before the restart;
            # resuming it is safe because the hash still matches.
            self.submit_background(task.id)
        else:
            await self._publish_task_presence("approval_required", task, approval=active)

    async def _report_recovery_offer(self, task: TaskOut) -> None:
        content = (
            "SORA restarted while this task was in progress. It has been moved to a safe "
            "recovery state and will not continue on its own. Any interrupted step will be "
            "checked against a fresh observation before it is retried. Resume the task to continue."
        )
        delivery = {
            "mode": task.mode,
            "route": "task",
            "objective": task.objective,
            "task_id": task.id,
            "task_status": task.status,
            "task_execution_enabled": True,
            "task_final": False,
            "voice_profile_id": None,
            "spoken": False,
        }
        message = await self.conversations.add_assistant_message(
            task.conversation_id,
            task.turn_id,
            content,
            route="task",
            mode=task.mode,
            delivery=delivery,
        )
        await self.events.publish(
            "assistant.completed",
            {"message": message.model_dump(mode="json")},
            conversation_id=task.conversation_id,
            turn_id=task.turn_id,
            task_id=task.id,
        )

    # ------------------------------------------------------------------ #
    # Presence detail and evidence-based summaries
    # ------------------------------------------------------------------ #

    async def _task_presence_detail(
        self, task_id: str, *, approval: ApprovalOut | None = None
    ) -> dict[str, Any]:
        task = await self.tasks.get_task(task_id)
        if task is None:
            return {}
        plan = await self.tasks.get_latest_plan(task_id)
        steps = plan.steps if plan is not None else []
        public_steps = [
            {"title": step.title, "status": _STEP_PUBLIC_STATUS.get(step.status, "pending")}
            for step in steps
        ]
        completed = sum(1 for step in steps if step.status in ("verified", "skipped"))
        current = next(
            (
                step
                for step in steps
                if step.status in ("running", "verifying", "awaiting_approval", "ready")
            ),
            None,
        )
        detail: dict[str, Any] = {
            "task": {
                "id": task.id,
                "objective": task.objective,
                "skill": current.skill_slug
                if current is not None
                else (steps[-1].skill_slug if steps else None),
                "steps": public_steps,
                "progress": {"completed": completed, "total": len(steps)},
            }
        }
        if approval is not None:
            detail["approval"] = self._public_approval_detail(approval, task)
        return detail

    @staticmethod
    def _public_approval_detail(approval: ApprovalOut, task: TaskOut) -> dict[str, Any]:
        request = approval.request or {}
        title = str(request.get("title") or request.get("skill_slug") or "Requested action")
        skill = str(request.get("skill_slug") or approval.capability)
        reason = str(request.get("reason") or "")
        summary = f"{skill}. {reason}".strip()
        return {
            "id": approval.id,
            "task_id": task.id,
            "title": title,
            "summary": summary,
            "risk": approval.risk,
            "capability": approval.capability,
            "arguments": request.get("arguments")
            if isinstance(request.get("arguments"), dict)
            else {},
            "expires_at": approval.expires_at,
        }

    async def _publish_task_presence(
        self, state: str, task: TaskOut, *, approval: ApprovalOut | None = None
    ) -> None:
        detail = await self._task_presence_detail(task.id, approval=approval)
        await self.presence.set_busy_state(
            state,  # type: ignore[arg-type]
            detail=detail,
            conversation_id=task.conversation_id,
            turn_id=task.turn_id,
        )

    async def pending_step_approval(self, task: TaskOut) -> ApprovalOut | None:
        plan = await self.tasks.get_active_plan(task.id)
        awaiting = next(
            (step for step in (plan.steps if plan else []) if step.status == "awaiting_approval"),
            None,
        )
        if awaiting is not None:
            current_hash = action_hash_for_step(awaiting)
            for candidate in await self.tasks.list_approvals(step_id=awaiting.id, limit=20):
                if candidate.status == "pending" and hmac.compare_digest(
                    candidate.action_hash, current_hash
                ):
                    return candidate
        return None

    async def show_approval_presence(self, task_id: str) -> None:
        task = await self.get_task(task_id)
        approval = await self.pending_step_approval(task)
        await self._publish_task_presence("approval_required", task, approval=approval)

    async def build_summary(self, task: TaskOut) -> str:
        plan = await self.tasks.get_latest_plan(task.id)
        steps = plan.steps if plan is not None else []
        verified = [step for step in steps if step.status == "verified"]
        lines: list[str] = []
        if task.status == "completed":
            lines.append(f"Done. I completed the objective: {task.objective}")
            lines.append("")
            lines.append(f"Verified steps ({len(verified)} of {len(steps)}):")
            for step in steps:
                if step.status in ("verified", "skipped"):
                    expected = step.expected_outcome or {}
                    outcome = expected.get("type", "outcome")
                    path = expected.get("path", "")
                    lines.append(f"- {step.title} [{step.skill_slug}] - {outcome}: {path}".rstrip())
            lines.append("")
            lines.append(
                "Every step was checked against a fresh observation. "
                f"Tool calls used: {task.tool_calls_used} of {task.budgets.max_tool_calls}."
            )
        elif task.status == "awaiting_approval":
            approval = next(
                iter(await self.tasks.list_approvals(task_id=task.id, status="pending", limit=20)),
                None,
            )
            if approval is not None:
                request = approval.request or {}
                lines.append(f"I planned {len(steps)} step(s) for: {task.objective}")
                lines.append(
                    f"Before I continue I need your approval ({approval.risk}) for: "
                    f"{request.get('title') or request.get('skill_slug') or 'this action'} - "
                    f"{approval.capability}. {request.get('reason', '')}".rstrip()
                )
                lines.append(
                    "Approve or reject it in the SORA approval panel. "
                    f"The request expires at {approval.expires_at}."
                )
            else:
                lines.append(f"The task is waiting for approval: {task.objective}")
        elif task.status == "blocked":
            lines.append(f"I stopped without finishing: {task.objective}")
            if task.error_code == "CLARIFICATION_REQUIRED" and task.error_message:
                lines.append("")
                lines.append(task.error_message)
            else:
                lines.append(
                    f"Reason ({task.error_code}): {task.error_message or 'The task is blocked.'}"
                )
            failed = [step for step in steps if step.status in ("failed", "blocked", "uncertain")]
            if failed:
                lines.append("")
                lines.append("What happened:")
                for step in failed:
                    err = step.last_error or {}
                    lines.append(
                        f"- {step.title} [{step.skill_slug}]: {err.get('code', step.status)} - "
                        f"{err.get('message', 'did not complete')}"
                    )
            done = [step for step in steps if step.status == "verified"]
            if done:
                lines.append("")
                lines.append("Verified completed steps: " + ", ".join(step.title for step in done) + ".")
            lines.append("No further action was taken.")
        elif task.status == "failed":
            lines.append(f"I couldn't finish: {task.objective}")
            lines.append(f"Reason ({task.error_code}): {task.error_message or 'The task failed.'}")
            lines.append("No further action was taken.")
        elif task.status == "cancelled":
            lines.append(f"The task was cancelled: {task.objective}. No further steps were run.")
        elif task.status == "recovering":
            lines.append(
                f"SORA restarted while this task was in progress: {task.objective}. "
                "The task is in a safe recovery state and will not continue on its own."
            )
        else:
            lines.append(f"Task status: {task.status} - {task.objective}")
        for step in steps:
            if step.skill_slug != "editor.run_python":
                continue
            verification = await self.tasks.get_latest_verification(step.id)
            if verification:
                observation = json.loads(verification["evidence_json"]).get("observation") or {}
                for key, label in (("stdout", "Program output"), ("stderr", "Program errors")):
                    output = observation.get(key)
                    if isinstance(output, str) and output.strip():
                        lines.extend(["", f"{label}:", *("    " + line for line in output.rstrip().splitlines())])
        return "\n".join(lines).strip()
