from __future__ import annotations

from sora.engines.cognitive.personality import MODE_ORDER, PersonalityController
from sora.schemas import Mode


def test_override_always_wins() -> None:
    controller = PersonalityController()
    assert controller.resolve("excited", "focus") == "focus"


def test_model_proposal_is_used_without_override() -> None:
    controller = PersonalityController()
    assert controller.resolve("explanation", None) == "explanation"


def test_every_mode_has_prompt_material() -> None:
    controller = PersonalityController()
    text = controller.mode_list_for_prompt()
    for mode in MODE_ORDER:
        assert f"- {mode}:" in text
        directive = controller.directive(mode)
        assert isinstance(directive, str) and len(directive) > 20


def test_mode_override_type_accepts_all_modes() -> None:
    modes: list[Mode] = list(MODE_ORDER)
    assert len(modes) == 5
