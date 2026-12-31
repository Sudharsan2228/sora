from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

Mode = Literal["casual", "focus", "supportive", "excited", "explanation"]
Route = Literal["converse", "task"]
MessageStatus = Literal["complete", "error"]
MessageRole = Literal["user", "assistant"]

# Public activity state of SORA, used to drive the desktop island.
# Phase 1 emits dormant, activated, thinking, speaking, completed and error.
# listening, executing and approval_required are reserved for the voice worker
# and the task engine and are part of the contract from day one.
AgentState = Literal[
    "dormant",
    "activated",
    "listening",
    "thinking",
    "speaking",
    "executing",
    "approval_required",
    "completed",
    "error",
]


class MessageOut(BaseModel):
    id: str
    conversation_id: str
    turn_id: str
    role: MessageRole
    content: str
    status: MessageStatus = "complete"
    route: Route | None = None
    mode: Mode | None = None
    delivery: dict[str, Any] | None = None
    client_message_id: str | None = None
    error: dict[str, Any] | None = None
    created_at: str


class ConversationSummary(BaseModel):
    id: str
    title: str
    mode_override: Mode | None = None
    created_at: str
    updated_at: str


class ConversationDetail(ConversationSummary):
    messages: list[MessageOut] = Field(default_factory=list)
    last_event_seq: int = 0


# --------------------------------------------------------------------------- #
# Phase 2: Agent Intelligence & Safety Kernel
# --------------------------------------------------------------------------- #

TaskStatus = Literal[
    "queued",
    "planning",
    "running",
    "awaiting_approval",
    "paused",
    "replanning",
    "recovering",
    "completed",
    "failed",
    "blocked",
    "cancelled",
]
TerminalTaskStatus = Literal["completed", "failed", "blocked", "cancelled"]
PlanStatus = Literal["active", "superseded", "completed", "failed"]
StepStatus = Literal[
    "pending",
    "ready",
    "running",
    "verifying",
    "verified",
    "awaiting_approval",
    "failed",
    "blocked",
    "skipped",
    "cancelled",
    "uncertain",
]
ApprovalStatus = Literal["pending", "approved", "rejected", "expired", "cancelled"]
Verdict = Literal["verified", "failed", "uncertain"]
RiskTier = Literal["R0", "R1", "R2", "R3"]
FailureClass = Literal[
    "transient",
    "precondition",
    "permission",
    "invalid_arguments",
    "verification_mismatch",
    "external_dependency",
    "internal",
]


class TaskBudgets(BaseModel):
    max_attempts_per_step: int = Field(default=2, ge=1, le=5)
    max_replans: int = Field(default=2, ge=0, le=5)
    step_timeout_seconds: float = Field(default=30.0, gt=0, le=3600)
    task_timeout_seconds: float = Field(default=180.0, gt=0, le=86400)
    max_tool_calls: int = Field(default=20, ge=1, le=200)
    max_model_calls: int = Field(default=8, ge=1, le=100)
    approval_wait_timeout_seconds: float = Field(default=300.0, gt=0, le=86400)
    retry_backoff_seconds: float = Field(default=0.2, ge=0, le=30)
    max_plan_steps: int = Field(default=12, ge=1, le=50)


class StepOut(BaseModel):
    id: str
    plan_id: str
    task_id: str
    position: int
    step_key: str
    title: str
    skill_slug: str
    skill_version: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    expected_outcome: dict[str, Any] = Field(default_factory=dict)
    depends_on: list[str] = Field(default_factory=list)
    status: StepStatus
    attempt_count: int = 0
    max_attempts: int = 2
    timeout_seconds: float = 30.0
    idempotency_key: str
    idempotent: bool = True
    failure_class: FailureClass | None = None
    last_error: dict[str, Any] | None = None
    created_at: str
    updated_at: str


class PlanOut(BaseModel):
    id: str
    task_id: str
    version: int
    status: PlanStatus
    rationale: str | None = None
    supersedes_plan_id: str | None = None
    created_at: str
    steps: list[StepOut] = Field(default_factory=list)


class TaskOut(BaseModel):
    id: str
    conversation_id: str
    turn_id: str
    objective: str
    status: TaskStatus
    mode: Mode | None = None
    budgets: TaskBudgets
    model_calls_used: int = 0
    tool_calls_used: int = 0
    replans_used: int = 0
    paused_reason: str | None = None
    error_code: str | None = None
    error_message: str | None = None
    created_at: str
    updated_at: str
    completed_at: str | None = None


class ApprovalOut(BaseModel):
    id: str
    task_id: str
    step_id: str
    action_hash: str
    capability: str
    risk: RiskTier
    request: dict[str, Any]
    status: ApprovalStatus
    expires_at: str
    decided_at: str | None = None
    decision_channel: str | None = None
    decided_by: str | None = None
    created_at: str


class TaskDetail(TaskOut):
    plan: PlanOut | None = None
    approvals: list[ApprovalOut] = Field(default_factory=list)
    last_checkpoint_sequence: int = 0


class TimelineEventOut(BaseModel):
    seq: int
    type: str
    ts: str
    payload: dict[str, Any] = Field(default_factory=dict)


class TimelineOut(BaseModel):
    task_id: str
    events: list[TimelineEventOut] = Field(default_factory=list)


class ApprovalDecisionOut(BaseModel):
    approval: ApprovalOut
    task: TaskOut


class SkillOut(BaseModel):
    slug: str
    version: str
    name: str
    description: str
    capabilities: list[str]
    input_schema: dict[str, Any]
    output_schema: dict[str, Any]
    supported_outcomes: list[str]
    idempotent: bool
    timeout_seconds: float
    source: str
    status: str
    manifest_hash: str
    registered_at: str


class AuditRecordOut(BaseModel):
    id: int
    created_at: str
    actor: str
    action: str
    task_id: str | None = None
    step_id: str | None = None
    skill_slug: str | None = None
    capability: str | None = None
    arguments_hash: str | None = None
    policy_decision: str | None = None
    approval_id: str | None = None
    result: str | None = None
    details: dict[str, Any] = Field(default_factory=dict)
    prev_hash: str
    record_hash: str
