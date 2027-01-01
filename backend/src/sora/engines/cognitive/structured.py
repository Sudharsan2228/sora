from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from sora.core.errors import StructuredOutputError
from sora.inference.base import ChatMessage, ModelProvider

T = TypeVar("T", bound=BaseModel)


def _summarise_validation_errors(exc: ValidationError) -> list[dict[str, str]]:
    summary: list[dict[str, str]] = []
    for error in exc.errors(include_url=False):
        summary.append(
            {
                "loc": ".".join(str(part) for part in error.get("loc", ())),
                "msg": str(error.get("msg", "Invalid value")),
                "type": str(error.get("type", "value_error")),
            }
        )
    return summary


class StructuredGenerator:
    """Schema-constrained generation with a bounded validation repair loop."""

    def __init__(self, provider: ModelProvider, *, max_repairs: int = 1) -> None:
        self.provider = provider
        self.max_repairs = max(0, max_repairs)

    async def generate(
        self,
        messages: list[ChatMessage],
        schema_model: type[T],
        *,
        schema_name: str,
        temperature: float = 0.1,
        before_request: Callable[[], Awaitable[None]] | None = None,
        schema_override: dict[str, Any] | None = None,
    ) -> T:
        schema = schema_override if schema_override is not None else schema_model.model_json_schema()
        extra_messages: list[ChatMessage] = []

        for attempt in range(self.max_repairs + 1):
            try:
                if before_request is not None:
                    await before_request()
                data = await self.provider.generate_structured(
                    messages + extra_messages,
                    schema,
                    schema_name=schema_name,
                    temperature=temperature,
                )
            except StructuredOutputError as exc:
                if attempt >= self.max_repairs:
                    raise
                raw = exc.raw or ""
                if raw:
                    extra_messages.append(ChatMessage(role="assistant", content=raw))
                extra_messages.append(
                    ChatMessage(
                        role="user",
                        content=(
                            "Your previous output was not a valid JSON object. "
                            "Return only a corrected JSON object that matches the schema."
                        ),
                    )
                )
                continue

            try:
                return schema_model.model_validate(data)
            except ValidationError as exc:
                summary = _summarise_validation_errors(exc)
                raw = json.dumps(data, ensure_ascii=False)
                if attempt >= self.max_repairs:
                    raise StructuredOutputError(
                        "The local model returned JSON that did not match the required schema.",
                        raw=raw,
                        details={"schema": schema_name, "errors": summary},
                    ) from exc

                extra_messages.append(ChatMessage(role="assistant", content=raw))
                error_text = "; ".join(
                    f"{item['loc'] or '<root>'}: {item['msg']}" for item in summary
                )
                extra_messages.append(
                    ChatMessage(
                        role="user",
                        content=(
                            "Your JSON did not satisfy the schema. "
                            f"Errors: {error_text}. "
                            "Return only the corrected JSON object."
                        ),
                    )
                )

        raise StructuredOutputError(
            "The local model did not produce a valid structured response.",
            details={"schema": schema_name},
        )
