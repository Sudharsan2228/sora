"""Execution gateway: the only place a trusted skill handler is invoked.

The gateway never decides whether an action is allowed. It re-validates
arguments, enforces the step timeout, classifies failures and returns the
handler's structured output. Security has already approved the exact action.
"""

from __future__ import annotations

import asyncio
from typing import Any

from sora.engines.execution.errors import InvalidArgumentsSkillError, SkillExecutionError
from sora.engines.skills.manifest import SkillContext
from sora.engines.skills.registry import RegisteredSkill
from sora.engines.skills.schema_validation import validate_instance


class ExecutionGateway:
    async def invoke(
        self,
        skill: RegisteredSkill,
        arguments: dict[str, Any],
        context: SkillContext,
        *,
        timeout_seconds: float,
    ) -> dict[str, Any]:
        manifest = skill.manifest
        errors = validate_instance(arguments, manifest.input_schema)
        if errors:
            raise InvalidArgumentsSkillError(
                "ARGUMENT_SCHEMA_INVALID",
                f"Arguments for '{manifest.slug}' failed schema validation.",
                details={"errors": errors[:8]},
            )
        try:
            result = await asyncio.wait_for(
                skill.handler(dict(arguments), context), timeout=timeout_seconds
            )
        except asyncio.TimeoutError as exc:
            raise SkillExecutionError(
                "SKILL_TIMEOUT",
                f"Skill '{manifest.slug}' exceeded its {timeout_seconds:g}s timeout.",
                failure_class="transient",
                details={"timeout_seconds": timeout_seconds},
            ) from exc
        except SkillExecutionError:
            raise
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise SkillExecutionError(
                "SKILL_CRASHED",
                f"Skill '{manifest.slug}' raised an unexpected error.",
                failure_class="internal",
                details={"exception": type(exc).__name__},
            ) from exc
        if not isinstance(result, dict):
            raise SkillExecutionError(
                "SKILL_BAD_OUTPUT",
                f"Skill '{manifest.slug}' did not return a structured object.",
                failure_class="internal",
            )
        output_errors = validate_instance(result, manifest.output_schema)
        if output_errors:
            raise SkillExecutionError(
                "SKILL_BAD_OUTPUT",
                f"Skill '{manifest.slug}' output did not satisfy its manifest.",
                failure_class="internal",
                details={"errors": output_errors[:8]},
            )
        return result
