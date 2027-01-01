from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

OutcomeType = Literal[
    "path_exists",
    "path_missing",
    "file_contains",
    "directory_listed",
    "foreground_window_observed",
    "process_list_observed",
    "process_running",
    "process_stopped",
    "terminal_exit_code",
    "python_exit",
    "clipboard_observed",
    "clipboard_matches",
    "screenshot_captured",
    "ui_controls_observed",
]
TerminalProbe = Literal[
    "git_version", "git_status", "python_version", "node_version", "dotnet_version"
]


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
    path: str | None = Field(default=None, min_length=1, max_length=512)
    text: str | None = Field(default=None, max_length=100_000)
    process_name: str | None = Field(default=None, min_length=1, max_length=260)
    process_id: int | None = Field(default=None, ge=1)
    return_code: int | None = Field(default=None, ge=-255, le=255)
    artifact_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    terminal_probe: TerminalProbe | None = None

    @model_validator(mode="after")
    def _validate_fields_for_type(self) -> "ExpectedOutcome":
        path_types = {"path_exists", "path_missing", "file_contains", "directory_listed"}
        if self.type in path_types and self.path is None:
            raise ValueError(f"{self.type} requires a workspace-relative path.")
        if self.type == "file_contains" and not self.text:
            raise ValueError("file_contains requires non-empty expected text.")
        if self.type in {"file_contains", "clipboard_matches"} and self.text is None:
            raise ValueError(f"{self.type} requires expected text.")
        if self.type in {"process_running", "process_stopped"} and self.process_name is None:
            raise ValueError(f"{self.type} requires a process_name.")
        if self.type == "terminal_exit_code" and (
            self.return_code is None or self.terminal_probe is None
        ):
            raise ValueError("terminal_exit_code requires a return_code and terminal_probe.")
        if self.type == "python_exit" and self.return_code is None:
            raise ValueError("python_exit requires a return_code.")
        if self.type not in {"file_contains", "clipboard_matches"} and self.text is not None:
            raise ValueError(f"{self.type} does not accept text.")
        if self.type not in {"process_running", "process_stopped"} and self.process_name is not None:
            raise ValueError(f"{self.type} does not accept process_name.")
        if self.type not in {"process_running", "process_stopped"} and self.process_id is not None:
            raise ValueError(f"{self.type} does not accept process_id.")
        if self.type not in ("terminal_exit_code", "python_exit") and self.return_code is not None:
            raise ValueError(f"{self.type} does not accept return_code.")
        if self.type != "terminal_exit_code" and self.terminal_probe is not None:
            raise ValueError(f"{self.type} does not accept terminal_probe.")
        if self.type != "screenshot_captured" and self.artifact_id is not None:
            raise ValueError(f"{self.type} does not accept artifact_id.")
        return self
