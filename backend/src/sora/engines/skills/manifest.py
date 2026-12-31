from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable, Literal

from pydantic import BaseModel, ConfigDict, Field

OutcomeType = Literal["path_exists", "path_missing", "file_contains", "directory_listed"]


@dataclass(frozen=True, slots=True)
class SkillContext:
    workspace_root: Path
    data_dir: Path
    task_id: str
    step_id: str
    attempt: int


SkillHandler = Callable[[dict[str, Any], SkillContext], Awaitable[dict[str, Any]]]


class SkillManifest(BaseModel):
    """A trusted skill declaration. Handlers are resolved from a fixed mapping."""

    model_config = ConfigDict(extra="forbid")

    slug: str = Field(pattern=r"^[a-z][a-z0-9_.-]{1,63}$")
    version: str = Field(pattern=r"^[0-9]+\.[0-9]+\.[0-9]+$")
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(min_length=1, max_length=600)
    capabilities: list[str] = Field(min_length=1)
    input_schema: dict[str, Any] = Field(default_factory=dict)
    output_schema: dict[str, Any] = Field(default_factory=dict)
    supported_outcomes: list[OutcomeType] = Field(min_length=1)
    idempotent: bool = True
    timeout_seconds: float = Field(default=30.0, gt=0, le=600)
    handler: str = Field(min_length=1, max_length=120)

    def canonical_json(self) -> str:
        return json.dumps(self.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))

    def manifest_hash(self) -> str:
        return hashlib.sha256(self.canonical_json().encode("utf-8")).hexdigest()


class ExpectedOutcome(BaseModel):
    """Structured expected outcome checked by the Verification Engine."""

    model_config = ConfigDict(extra="forbid")

    type: OutcomeType
    path: str = Field(min_length=1, max_length=512)
    text: str | None = Field(default=None, max_length=100_000)
