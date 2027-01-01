from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from sora.inference.base import ModelHealth
from sora.schemas import AgentState, MessageOut

ModeChoice = Literal["auto", "casual", "focus", "supportive", "excited", "explanation"]


class PresenceOut(BaseModel):
    """Public activity state shared with the desktop island."""

    state: AgentState
    since: str
    detail: dict[str, Any] = Field(default_factory=dict)
    conversation_id: str | None = None
    turn_id: str | None = None


class ConversationCreateRequest(BaseModel):
    title: str | None = Field(default=None, max_length=120)


class ConversationUpdateRequest(BaseModel):
    mode_override: ModeChoice


class MessageCreateRequest(BaseModel):
    content: str = Field(min_length=1, max_length=100_000)
    client_message_id: str = Field(min_length=1, max_length=100)


class MessageAccepted(BaseModel):
    conversation_id: str
    turn_id: str
    user_message: MessageOut
    duplicate: bool = False


class HealthOut(BaseModel):
    status: Literal["ok"] = "ok"
    version: str
    database: Literal["ok"] = "ok"
    model: ModelHealth


class SystemInfoOut(BaseModel):
    app: str
    version: str
    platform: str
    python_version: str
    phase: str = "agent_kernel"
    model: str
    ollama_base_url: str
    task_execution_enabled: bool = True
    voice_enabled: bool = False
    workspace_root: str | None = None
    max_user_message_chars: int


class ForegroundWindowOut(BaseModel):
    """Short-lived, authenticated observation; never persisted by this route."""

    title: str = Field(max_length=512)
    process_id: int | None = None
    process_name: str | None = Field(default=None, max_length=260)
    observed_at: str


class ApprovalDecisionRequest(BaseModel):
    decision: Literal["approved", "rejected"]


class AuditVerifyOut(BaseModel):
    ok: bool
    records: int
    broken_at: int | None = None
    reason: str | None = None
    head: str | None = None


class ModelsOut(BaseModel):
    configured_model: str
    runtime_reachable: bool
    runtime_version: str | None = None
    model_available: bool
    installed_models: list[str] = Field(default_factory=list)
    error: str | None = None


# --------------------------------------------------------------------------- #
# Phase 3: Voice
# --------------------------------------------------------------------------- #


class VoiceSessionStartRequest(BaseModel):
    conversation_id: str | None = None
    activation: Literal["manual", "push_to_talk", "wake_word"] = "manual"


class VoicePushToTalkRequest(BaseModel):
    conversation_id: str | None = None


class VoiceDeviceSelectRequest(BaseModel):
    input: int | str | None = None
    output: int | str | None = None
