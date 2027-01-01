from __future__ import annotations

import json

from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from sora.engines.planning.planner import (
    PlanDraft,
    PlanValidationError,
    Planner,
    build_plan_messages,
    validate_plan_draft,
)
from sora.engines.skills.registry import SkillRegistry
from sora.persistence.database import Database
from sora.schemas import TaskBudgets

import sys

sys.path.insert(0, str(Path(__file__).parent.parent))
from helpers import plan, plan_step, write_step  # noqa: E402


async def _registry(tmp_path: Path) -> tuple[Database, SkillRegistry]:
    db = Database(tmp_path / "planner.db")
    await db.connect()
    registry = SkillRegistry(db)
    await registry.register_builtins()
    return db, registry


def _validate(registry: SkillRegistry, draft: dict[str, Any], budgets: TaskBudgets | None = None):
    return validate_plan_draft(
        PlanDraft.model_validate(draft),
        registry=registry,
        budgets=budgets or TaskBudgets(),
    )


async def test_builtin_catalog_and_valid_dag_is_converted_to_trusted_steps(tmp_path: Path) -> None:
    db, registry = await _registry(tmp_path)
    try:
        catalog = {item["slug"]: item for item in registry.catalog()}
        assert {
            "fs.create_directory",
            "fs.delete_path",
            "fs.list_directory",
            "fs.read_text",
            "fs.write_text",
        } <= set(catalog)
        assert catalog["windows.launch_app"]["capabilities"] == ["app.launch"]
        assert catalog["fs.delete_path"]["idempotent"] is False
        assert catalog["fs.write_text"]["idempotent"] is True

        proposal = _validate(
            registry,
            plan(
                plan_step(
                    "make_dir",
                    "fs.create_directory",
                    {"path": "docs"},
                    {"type": "directory_listed", "path": "docs"},
                ),
                plan_step(
                    "write_file",
                    "fs.write_text",
                    {"path": "docs/readme.txt", "content": "hello world"},
                    {"type": "file_contains", "path": "docs/readme.txt", "text": "hello"},
                    depends_on=["make_dir"],
                    max_attempts=5,
                    timeout_seconds=600,
                ),
                rationale="  Create   docs and a readme. ",
            ),
            budgets=TaskBudgets(max_attempts_per_step=2, step_timeout_seconds=5),
        )
        assert proposal.rationale == "Create docs and a readme."
        assert proposal.clarification_question is None
        assert [step.step_key for step in proposal.steps] == ["make_dir", "write_file"]
        first, second = proposal.steps
        assert first.skill_slug == "fs.create_directory"
        assert first.skill_version == "1.0.0"
        assert first.idempotent is True
        assert first.max_attempts == 2
        assert first.timeout_seconds == 5.0
        assert second.depends_on == ["make_dir"]
        # Model-requested attempts and timeouts are clamped to manifest/budget.
        assert second.max_attempts == 2
        assert second.timeout_seconds == 5.0
    finally:
        await db.close()


async def test_trusted_step_uses_manifest_version_not_model_supplied_fields(tmp_path: Path) -> None:
    db, registry = await _registry(tmp_path)
    try:
        with pytest.raises(ValidationError):
            PlanDraft.model_validate(
                {
                    **plan(write_step("write", "a.txt", "x")),
                    "approved": True,
                }
            )
        raw = write_step("write", "a.txt", "x")
        raw["skill"] = "fs.write_text"
        raw["arguments"] = {"path": "a.txt", "content": "x", "extra": "rejected"}
        with pytest.raises(PlanValidationError) as exc_info:
            _validate(registry, plan(raw))
        assert exc_info.value.code == "PLAN_INVALID_ARGUMENTS"
    finally:
        await db.close()


@pytest.mark.parametrize(
    ("draft", "code"),
    [
        ({"rationale": "empty", "steps": []}, "PLAN_EMPTY"),
        (
            {
                "rationale": "too many",
                "steps": [
                    write_step("a", "a.txt", "a"),
                    write_step("b", "b.txt", "b"),
                ],
            },
            "PLAN_TOO_LARGE",
        ),
        (
            {
                "clarification_question": "Which folder?",
                "steps": [write_step("a", "a.txt", "a")],
            },
            "PLAN_AMBIGUOUS_DRAFT",
        ),
        (
            {
                "steps": [
                    write_step("a", "a.txt", "a"),
                    write_step("a", "b.txt", "b"),
                ]
            },
            "PLAN_DUPLICATE_KEY",
        ),
        (
            {"steps": [write_step("a", "a.txt", "a", depends_on=["missing"])]},
            "PLAN_UNKNOWN_DEPENDENCY",
        ),
        (
            {"steps": [write_step("a", "a.txt", "a", depends_on=["a"])]},
            "PLAN_CYCLE",
        ),
        (
            {
                "steps": [
                    write_step("a", "a.txt", "a", depends_on=["b"]),
                    write_step("b", "b.txt", "b", depends_on=["a"]),
                ]
            },
            "PLAN_CYCLE",
        ),
        (
            {
                "steps": [
                    plan_step(
                        "a",
                        "app.launch",
                        {"name": "notepad"},
                        {"type": "path_exists", "path": "x"},
                    )
                ]
            },
            "PLAN_UNKNOWN_SKILL",
        ),
        (
            {
                "steps": [
                    plan_step(
                        "a",
                        "fs.write_text",
                        {"path": "a.txt"},
                        {"type": "path_exists", "path": "a.txt"},
                    )
                ]
            },
            "PLAN_INVALID_ARGUMENTS",
        ),
        (
            {
                "steps": [
                    plan_step(
                        "a",
                        "fs.write_text",
                        {"path": "a.txt", "content": "x"},
                        {"type": "file_contains", "path": "a.txt"},
                    )
                ]
            },
            "PLAN_INVALID_OUTCOME",
        ),
        (
            {
                "steps": [
                    plan_step(
                        "a",
                        "fs.write_text",
                        {"path": "a.txt", "content": "x"},
                        {"type": "directory_listed", "path": "a.txt"},
                    )
                ]
            },
            "PLAN_UNSUPPORTED_OUTCOME",
        ),
        (
            {
                "steps": [
                    plan_step(
                        "a",
                        "fs.write_text",
                        {"path": "a.txt", "content": "x"},
                        {"type": "path_exists"},
                    )
                ]
            },
            "PLAN_INVALID_OUTCOME",
        ),
    ],
)
async def test_invalid_plan_drafts_are_rejected_with_structured_codes(
    tmp_path: Path, draft: dict[str, Any], code: str
) -> None:
    db, registry = await _registry(tmp_path)
    try:
        budgets = TaskBudgets(max_plan_steps=1) if code == "PLAN_TOO_LARGE" else TaskBudgets()
        with pytest.raises(PlanValidationError) as exc_info:
            _validate(registry, draft, budgets)
        json.dumps(exc_info.value.details)
        assert exc_info.value.code == code, exc_info.value.message
        assert exc_info.value.message
    finally:
        await db.close()


async def test_unknown_skill_is_rejected_even_for_safe_sounding_names(tmp_path: Path) -> None:
    db, registry = await _registry(tmp_path)
    try:
        draft = plan(
            plan_step(
                "launch",
                "app.launch",
                {"name": "chrome"},
                {"type": "path_exists", "path": "x"},
            )
        )
        with pytest.raises(PlanValidationError) as exc_info:
            _validate(registry, draft)
        assert exc_info.value.code == "PLAN_UNKNOWN_SKILL"
        assert exc_info.value.details["skill"] == "app.launch"
    finally:
        await db.close()


async def test_clarification_only_draft_is_accepted_without_steps(tmp_path: Path) -> None:
    db, registry = await _registry(tmp_path)
    try:
        proposal = _validate(
            registry,
            {"rationale": "missing detail", "clarification_question": "  Which   folder?  "},
        )
        assert proposal.steps == []
        assert proposal.clarification_question == "Which folder?"
    finally:
        await db.close()


async def test_plan_messages_describe_skills_and_feedback(tmp_path: Path) -> None:
    db, registry = await _registry(tmp_path)
    try:
        budgets = TaskBudgets(max_plan_steps=4, max_attempts_per_step=2)
        messages = build_plan_messages(
            objective="Create a file",
            registry=registry,
            budgets=budgets,
            feedback={"failed_step": {"code": "VERIFICATION_FAILED"}},
        )
        assert [message.role for message in messages] == ["system", "user"]
        for slug in (
            "fs.list_directory",
            "fs.read_text",
            "fs.write_text",
            "fs.create_directory",
            "fs.delete_path",
        ):
            assert slug in messages[0].content
        assert "At most 4 steps" in messages[0].content
        assert "Create a file" in messages[1].content
        assert "VERIFICATION_FAILED" in messages[1].content
        # The prompt spells out the exact outcome object and strict argument
        # rules; a small local model otherwise omits required fields.
        system = messages[0].content
        assert '"expected_outcome" is an object' in system
        assert '"path"' in system
        assert "terminal_probe" in system
        assert "must NOT contain any property that is not in the schema" in system
    finally:
        await db.close()


def test_plan_schema_describes_arguments_and_expected_outcome() -> None:
    schema = PlanDraft.model_json_schema()
    step_properties = schema["$defs"]["PlanStepDraft"]["properties"]
    assert "input_schema" in step_properties["arguments"]["description"]
    assert "process_name" in step_properties["expected_outcome"]["description"]
    assert "file_contains" in step_properties["expected_outcome"]["description"]


async def test_planner_passes_schema_and_invokes_budget_hook(tmp_path: Path) -> None:
    db, registry = await _registry(tmp_path)
    try:
        calls: list[dict[str, Any]] = []
        hook_calls: list[str] = []

        class StubStructured:
            async def generate(self, messages, schema, **kwargs):
                calls.append({"messages": messages, "schema": schema, **kwargs})
                await kwargs["before_request"]()
                return PlanDraft.model_validate(plan(write_step("a", "a.txt", "x")))

        planner = Planner(StubStructured(), temperature=0.25)  # type: ignore[arg-type]

        async def hook() -> None:
            hook_calls.append("reserve")

        draft = await planner.propose(
            objective="Write a.txt",
            registry=registry,
            budgets=TaskBudgets(),
            feedback={"note": "previous attempt failed"},
            before_request=hook,
        )
        assert draft.steps[0].skill == "fs.write_text"
        assert hook_calls == ["reserve"]
        assert calls[0]["schema"] is PlanDraft
        assert calls[0]["schema_name"] == "task_plan"
        assert calls[0]["temperature"] == 0.25
        assert "previous attempt failed" in calls[0]["messages"][1].content
    finally:
        await db.close()
