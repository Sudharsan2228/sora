from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from typing import Any, Literal

from pydantic import BaseModel, Field

ChatRole = Literal["system", "user", "assistant"]


class ChatMessage(BaseModel):
    role: ChatRole
    content: str


class ModelHealth(BaseModel):
    configured_model: str
    runtime_reachable: bool
    runtime_version: str | None = None
    available: bool
    installed_models: list[str] = Field(default_factory=list)
    error: str | None = None


class ProbeResult(BaseModel):
    ok: bool
    model: str
    runtime_version: str | None = None
    installed: bool
    structured_output_ok: bool
    latency_ms: int | None = None
    error: str | None = None


class ModelProvider(ABC):
    """The only interface Core uses to talk to a local LLM runtime."""

    @abstractmethod
    async def list_models(self) -> list[str]:
        raise NotImplementedError

    @abstractmethod
    async def health(self) -> ModelHealth:
        raise NotImplementedError

    @abstractmethod
    async def probe(self) -> ProbeResult:
        raise NotImplementedError

    @abstractmethod
    def stream_text(
        self,
        messages: list[ChatMessage],
        *,
        temperature: float = 0.7,
        max_tokens: int | None = None,
    ) -> AsyncIterator[str]:
        """Yield plain text deltas. Only used for the side-effect-free conversation path."""
        raise NotImplementedError

    @abstractmethod
    async def generate_structured(
        self,
        messages: list[ChatMessage],
        schema: dict[str, Any],
        *,
        schema_name: str,
        temperature: float = 0.1,
    ) -> dict[str, Any]:
        """Return a JSON object constrained by a JSON Schema."""
        raise NotImplementedError

    @abstractmethod
    async def close(self) -> None:
        raise NotImplementedError
