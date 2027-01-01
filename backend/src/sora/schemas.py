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
    workflow_ref: str | None = None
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


# --------------------------------------------------------------------------- #
# Phase 3: Voice MVP & Real-Time Personality
# --------------------------------------------------------------------------- #

VoiceState = Literal[
    "idle",
    "listening",
    "transcribing",
    "thinking",
    "speaking",
    "interrupted",
    "error",
]


class VoiceProfileRecord(BaseModel):
    """SQLite index row for an external voice profile JSON file."""

    id: str
    name: str
    version: int
    engine: str
    language: str
    active: bool = False
    source_path: str
    raw: dict[str, Any] = Field(default_factory=dict)
    valid: bool = True
    validation_error: dict[str, Any] | None = None
    created_at: str
    updated_at: str


class VoiceProfileOut(BaseModel):
    id: str
    name: str
    version: int
    engine: str
    checkpoint: str
    language: str
    description: str = ""
    reference_audio_path: str
    reference_audio_sha256: str
    reference_text: str
    preset: str | None = None
    speed: float = 1.0
    generation_settings: dict[str, Any] = Field(default_factory=dict)
    style_variants: dict[str, Any] = Field(default_factory=dict)
    license_note: str = ""
    consent_recorded: bool = False
    active: bool = False
    valid: bool = True
    error: dict[str, Any] | None = None
    source_path: str
    created_at: str
    updated_at: str


class VoiceSessionRecord(BaseModel):
    id: str
    conversation_id: str | None = None
    profile_id: str | None = None
    state: str
    activation: str = "manual"
    ptt_active: bool = False
    started_at: str
    ended_at: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class VoiceErrorOut(BaseModel):
    code: str
    message: str
    source: str = "worker"
    retryable: bool = False


class VoiceSettingsOut(BaseModel):
    input_device: int | str | None = None
    output_device: int | str | None = None
    echo_mode: Literal["headset", "speaker"] = "headset"
    barge_in_enabled: bool = True
    output_volume: float = 1.0
    wake_word_enabled: bool = False
    push_to_talk_enabled: bool = True
    partial_transcripts: bool = True
    endpoint_silence_ms: int = 1000
    vad_threshold: float = 0.65
    noise_suppression: bool = True
    interruption_sensitivity: float = 0.65
    pause_tolerance_ms: int = 1000
    language: str = "en"
    speed: float = 1.0


class VoiceCapabilitiesOut(BaseModel):
    connected: bool = False
    version: str | None = None
    capabilities: dict[str, Any] | None = None
    last_error: str | None = None


class VoiceSessionOut(BaseModel):
    active: bool = False
    id: str | None = None
    conversation_id: str | None = None
    profile_id: str | None = None
    activation: str | None = None
    ptt_active: bool = False
    started_at: str | None = None


class VoiceLevelOut(BaseModel):
    source: Literal["input", "output"] = "input"
    level: float = 0.0


class VoiceTranscriptOut(BaseModel):
    kind: Literal["partial", "final"] = "partial"
    text: str = ""
    utterance_id: str | None = None
    turn_id: str | None = None
    conversation_id: str | None = None
    speech_ms: int | None = None


class VoiceWakeWordOut(BaseModel):
    enabled: bool = False
    available: bool = False
    code: str | None = None


class VoiceStatusOut(BaseModel):
    enabled: bool
    state: VoiceState = "idle"
    worker: VoiceCapabilitiesOut = Field(default_factory=VoiceCapabilitiesOut)
    session: VoiceSessionOut = Field(default_factory=VoiceSessionOut)
    active_profile_id: str | None = None
    conversation_id: str | None = None
    active_turn_id: str | None = None
    partial_transcript: str = ""
    last_transcript: VoiceTranscriptOut | None = None
    audio_level: VoiceLevelOut = Field(default_factory=VoiceLevelOut)
    wake_word: VoiceWakeWordOut = Field(default_factory=VoiceWakeWordOut)
    settings: VoiceSettingsOut = Field(default_factory=VoiceSettingsOut)
    last_error: VoiceErrorOut | None = None
