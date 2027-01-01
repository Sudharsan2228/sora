from __future__ import annotations

import os
from ipaddress import ip_address
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_CORS_ORIGINS = (
    "http://localhost:1420",
    "http://127.0.0.1:1420",
    "http://tauri.localhost",
    "https://tauri.localhost",
    "tauri://localhost",
)


def default_data_dir() -> Path:
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA")
        if base:
            return Path(base) / "SORA"
    return Path.home() / ".local" / "share" / "sora"


class Settings(BaseSettings):
    """Runtime configuration. Every field can be set with a SORA_ environment variable."""

    model_config = SettingsConfigDict(
        env_prefix="SORA_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "SORA"
    version: str = "0.1.0"
    host: str = "127.0.0.1"
    port: int = 8765

    data_dir: Path = Field(default_factory=default_data_dir)

    # Required. The desktop host generates a fresh token per launch.
    api_token: str = Field(min_length=8)

    ollama_base_url: str = "http://127.0.0.1:11434"
    model: str = "qwen3.5:4b"
    model_connect_timeout_seconds: float = Field(default=3.0, gt=0)
    model_read_timeout_seconds: float = Field(default=120.0, gt=0)
    # Qwen3.5 models reason before answering when this is on; a single short
    # reply then takes tens of seconds. Off by default for conversation.
    model_thinking: bool = False
    # Optional Ollama load options. On a 6 GB GPU, qwen3.5:9b is placed only
    # ~55% in VRAM by Ollama's conservative default (~11 tok/s). Setting
    # model_num_gpu to about 30-32 (of 33 layers) lifts it to ~17-19 tok/s at
    # the cost of VRAM headroom. None keeps Ollama's own placement.
    model_num_ctx: int | None = Field(default=None, ge=512, le=262144)
    model_num_gpu: int | None = Field(default=None, ge=0, le=999)
    # Opt in only when no other client uses the configured Ollama model.
    model_exclusive: bool = False
    memory_embedding_model: str | None = None

    @field_validator("ollama_base_url")
    @classmethod
    def only_local_ollama(cls, value: str) -> str:
        address = urlsplit(value)
        host = address.hostname or ""
        try:
            local = host == "localhost" or ip_address(host).is_loopback
        except ValueError:
            local = False
        if (address.scheme not in {"http", "https"} or not local or address.username is not None
                or address.path not in {"", "/"} or address.query or address.fragment):
            raise ValueError("Ollama must use an HTTP(S) loopback address such as http://127.0.0.1:11434.")
        return value

    structured_repair_attempts: int = Field(default=1, ge=0, le=3)
    decision_temperature: float = Field(default=0.1, ge=0, le=2)
    converse_temperature: float = Field(default=0.7, ge=0, le=2)

    context_max_messages: int = Field(default=20, ge=2, le=100)
    context_max_chars: int = Field(default=24_000, ge=1_000, le=200_000)
    decision_context_messages: int = Field(default=8, ge=2, le=50)
    max_user_message_chars: int = Field(default=8_000, ge=1, le=100_000)

    # How long the island stays visible on completed/error before it returns
    # to dormant. 0 disables the automatic return.
    presence_completed_dwell_seconds: float = Field(default=5.0, ge=0, le=120)
    presence_error_dwell_seconds: float = Field(default=12.0, ge=0, le=120)

    # Phase 2: agent kernel. The workspace is the only filesystem root that
    # safe skills may touch. Defaults to <data_dir>/workspace.
    workspace_dir: Path | None = None
    planner_temperature: float = Field(default=0.1, ge=0, le=2)

    # Default budgets stored with each new task (MASTER_PLAN section 6.5).
    task_max_attempts_per_step: int = Field(default=2, ge=1, le=5)
    task_max_replans: int = Field(default=2, ge=0, le=5)
    task_step_timeout_seconds: float = Field(default=30.0, gt=0, le=3600)
    task_timeout_seconds: float = Field(default=180.0, gt=0, le=86400)
    task_max_tool_calls: int = Field(default=20, ge=1, le=200)
    task_max_model_calls: int = Field(default=8, ge=1, le=100)
    task_approval_wait_timeout_seconds: float = Field(default=300.0, gt=0, le=86400)
    task_retry_backoff_seconds: float = Field(default=0.2, ge=0, le=30)
    task_max_plan_steps: int = Field(default=12, ge=1, le=50)

    # Phase 3: voice. The Voice Worker runs in its own Python environment and
    # is spawned lazily; nothing is downloaded or started until voice is used.
    voice_enabled: bool = True
    voice_python: Path | None = None
    voice_source_dir: Path | None = None
    # Optional explicit worker command (advanced/testing); overrides voice_python.
    voice_worker_command: list[str] | None = None
    voice_worker_start_timeout_seconds: float = Field(default=45.0, gt=0, le=300)
    voice_worker_request_timeout_seconds: float = Field(default=20.0, gt=0, le=300)
    voice_mode_stability_turns: int = Field(default=2, ge=1, le=5)
    voice_chunk_max_chars: int = Field(default=220, ge=40, le=600)
    voice_chunk_min_chars: int = Field(default=24, ge=0, le=200)

    cors_origins: list[str] = Field(default_factory=lambda: list(DEFAULT_CORS_ORIGINS))

    @property
    def db_path(self) -> Path:
        return self.data_dir / "sora.db"

    @property
    def workspace_path(self) -> Path:
        return self.workspace_dir if self.workspace_dir is not None else self.data_dir / "workspace"

    def task_budgets(self) -> "TaskBudgets":
        from sora.schemas import TaskBudgets

        return TaskBudgets(
            max_attempts_per_step=self.task_max_attempts_per_step,
            max_replans=self.task_max_replans,
            step_timeout_seconds=self.task_step_timeout_seconds,
            task_timeout_seconds=self.task_timeout_seconds,
            max_tool_calls=self.task_max_tool_calls,
            max_model_calls=self.task_max_model_calls,
            approval_wait_timeout_seconds=self.task_approval_wait_timeout_seconds,
            retry_backoff_seconds=self.task_retry_backoff_seconds,
            max_plan_steps=self.task_max_plan_steps,
        )
