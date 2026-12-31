from __future__ import annotations

from typing import Any


class SoraError(Exception):
    """A domain error that maps cleanly onto the public HTTP error envelope."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        status_code: int = 400,
        details: dict[str, Any] | None = None,
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.details = details or {}
        self.retryable = retryable

    def to_error_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "details": self.details,
            "retryable": self.retryable,
        }


class ModelError(SoraError):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        status_code: int = 502,
        details: dict[str, Any] | None = None,
        retryable: bool = True,
    ) -> None:
        super().__init__(
            code,
            message,
            status_code=status_code,
            details=details,
            retryable=retryable,
        )


class ModelUnavailableError(ModelError):
    def __init__(self, message: str = "The local model runtime is not reachable.", **kwargs: Any) -> None:
        super().__init__("MODEL_UNAVAILABLE", message, **kwargs)


class StructuredOutputError(ModelError):
    def __init__(
        self,
        message: str = "The local model did not return a valid structured response.",
        *,
        raw: str | None = None,
        details: dict[str, Any] | None = None,
        retryable: bool = True,
    ) -> None:
        merged = dict(details or {})
        if raw is not None:
            merged.setdefault("raw", raw[:1000])
        super().__init__(
            "STRUCTURED_OUTPUT_INVALID",
            message,
            status_code=502,
            details=merged,
            retryable=retryable,
        )
        self.raw = raw


class NotFoundError(SoraError):
    def __init__(self, message: str = "Resource not found.") -> None:
        super().__init__("NOT_FOUND", message, status_code=404, retryable=False)
