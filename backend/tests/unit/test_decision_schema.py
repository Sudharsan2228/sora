from __future__ import annotations

import pytest
from pydantic import ValidationError

from sora.engines.cognitive.schemas import TurnDecision


def test_converse_decision_forces_objective_to_none() -> None:
    decision = TurnDecision(route="converse", mode="casual", objective="ignored", confidence=0.9)
    assert decision.objective is None


def test_task_decision_normalises_objective_whitespace() -> None:
    decision = TurnDecision(
        route="task", mode="focus", objective="  Open   VS Code\n in C:\\project ", confidence=0.8
    )
    assert decision.objective == "Open VS Code in C:\\project"


@pytest.mark.parametrize("objective", [None, "", "   "])
def test_task_decision_requires_objective(objective: str | None) -> None:
    with pytest.raises(ValidationError):
        TurnDecision(route="task", mode="focus", objective=objective, confidence=0.8)


def test_decision_rejects_unknown_fields_and_bad_values() -> None:
    with pytest.raises(ValidationError):
        TurnDecision(route="converse", mode="casual", confidence=0.5, extra="nope")  # type: ignore[call-arg]
    with pytest.raises(ValidationError):
        TurnDecision(route="converse", mode="casual", confidence=1.5)
    with pytest.raises(ValidationError):
        TurnDecision(route="unknown", mode="casual", confidence=0.5)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        TurnDecision(route="converse", mode="angry", confidence=0.5)  # type: ignore[arg-type]


def test_decision_json_schema_is_closed_and_has_mode_enum() -> None:
    schema = TurnDecision.model_json_schema()
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == {"route", "mode", "confidence"}
    assert schema["properties"]["mode"]["enum"] == [
        "casual",
        "focus",
        "supportive",
        "excited",
        "explanation",
    ]
