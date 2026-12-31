from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from sora.schemas import Mode


class TurnDecision(BaseModel):
    """The small structured decision made before any response is generated."""

    model_config = ConfigDict(extra="forbid")

    route: Literal["converse", "task"]
    mode: Mode
    objective: str | None = Field(default=None, max_length=600)
    confidence: float = Field(ge=0.0, le=1.0)

    @model_validator(mode="after")
    def normalise_objective(self) -> "TurnDecision":
        if self.route == "task":
            cleaned = " ".join((self.objective or "").split())
            if not cleaned:
                raise ValueError("objective is required when route is 'task'")
            self.objective = cleaned[:600]
        else:
            self.objective = None
        return self
