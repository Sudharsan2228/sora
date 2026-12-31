from __future__ import annotations

from typing import Any

from sora.schemas import FailureClass


class SkillExecutionError(Exception):
    """A classified failure raised by a trusted skill handler."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        failure_class: FailureClass = "internal",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.failure_class = failure_class
        self.details = details or {}

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "failure_class": self.failure_class,
            "details": self.details,
        }


class TransientSkillError(SkillExecutionError):
    def __init__(self, code: str, message: str, **details: Any) -> None:
        super().__init__(
            code, message, failure_class="transient", details=details or None
        )


class PreconditionSkillError(SkillExecutionError):
    def __init__(self, code: str, message: str, **details: Any) -> None:
        super().__init__(
            code, message, failure_class="precondition", details=details or None
        )


class InvalidArgumentsSkillError(SkillExecutionError):
    def __init__(self, code: str, message: str, **details: Any) -> None:
        super().__init__(
            code, message, failure_class="invalid_arguments", details=details or None
        )


class ExternalDependencySkillError(SkillExecutionError):
    def __init__(self, code: str, message: str, **details: Any) -> None:
        super().__init__(
            code, message, failure_class="external_dependency", details=details or None
        )
