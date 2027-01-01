from __future__ import annotations

import json
import logging
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx

from sora.core.errors import (
    ModelError,
    ModelUnavailableError,
    SoraError,
    StructuredOutputError,
)
from sora.inference.base import ChatMessage, ModelHealth, ModelProvider, ProbeResult

logger = logging.getLogger(__name__)

_PROBE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"status": {"const": "ready"}},
    "required": ["status"],
    "additionalProperties": False,
}


class OllamaProvider(ModelProvider):
    """Ollama HTTP adapter.

    Only talks to the configured localhost runtime. No cloud fallback exists.
    """

    def __init__(
        self,
        base_url: str,
        model: str,
        *,
        connect_timeout: float = 3.0,
        read_timeout: float = 120.0,
        think: bool = False,
        num_ctx: int | None = None,
        num_gpu: int | None = None,
        exclusive: bool = False,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        # Qwen3.5 is a thinking model: left on, even "what is two plus two"
        # streams ~200 hidden reasoning tokens first (tens of seconds on a
        # 6 GB laptop GPU). Off by default; can be enabled per settings.
        self.think = think
        self.num_ctx = num_ctx
        self.num_gpu = num_gpu
        self.exclusive = exclusive
        self.inference_suspended = False
        self.active_requests = 0
        timeout = httpx.Timeout(
            connect=connect_timeout,
            read=read_timeout,
            write=30.0,
            pool=5.0,
        )
        self._client = httpx.AsyncClient(
            base_url=self.base_url,
            timeout=timeout,
            transport=transport,
            trust_env=False,
        )

    async def close(self) -> None:
        await self._client.aclose()

    async def embed_memory(self, model: str, text: str) -> list[float] | None:
        if self.inference_suspended:
            return None
        try:
            async with self._inference_request():
                response = await self._client.post(
                    "/api/embed", json={"model": model, "input": text, "keep_alive": 0}, timeout=4.0
                )
                response.raise_for_status()
                vector = response.json()["embeddings"][0]
                if isinstance(vector, list) and 0 < len(vector) <= 8192:
                    return [float(value) for value in vector]
        except (httpx.HTTPError, IndexError, KeyError, ValueError, TypeError, ModelError):
            logger.debug("Optional memory embedding was unavailable")
        return None

    @asynccontextmanager
    async def _inference_request(self):
        if self.inference_suspended:
            raise ModelError("MODEL_SUSPENDED", "Wake SORA before starting inference.", retryable=True)
        self.active_requests += 1
        try:
            yield
        finally:
            self.active_requests -= 1

    async def release_managed_model(self) -> str:
        if not self.exclusive:
            return "shared_not_unloaded"
        try:
            if await self._resident():
                response = await self._client.post(
                    "/api/generate",
                    json={"model": self.model, "keep_alive": 0, "stream": False},
                    timeout=10,
                )
                response.raise_for_status()
            return "still_resident" if await self._resident() else "not_resident"
        except (httpx.HTTPError, ValueError):
            return "unverified"

    async def _resident(self) -> bool:
        response = await self._client.get("/api/ps", timeout=5)
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict) or not isinstance(payload.get("models"), list):
            raise ValueError("Invalid Ollama residency response")
        names = []
        for entry in payload["models"]:
            name = (entry.get("model") or entry.get("name")) if isinstance(entry, dict) else None
            if not isinstance(name, str) or not name:
                raise ValueError("Missing model identity in Ollama residency response")
            names.append(name)
        return self._is_installed(names)

    def _is_installed(self, installed: list[str]) -> bool:
        configured = self.model
        candidates = {configured}
        if ":" not in configured:
            candidates.add(f"{configured}:latest")
        for name in installed:
            if name in candidates:
                return True
            if name.endswith(":latest") and name[: -len(":latest")] == configured:
                return True
        return False

    @staticmethod
    def _model_names(tags_payload: dict[str, Any]) -> list[str]:
        models = tags_payload.get("models") or []
        names: list[str] = []
        if isinstance(models, list):
            for item in models:
                if isinstance(item, dict) and isinstance(item.get("name"), str):
                    names.append(item["name"])
        return names

    @staticmethod
    def _upstream_message(response: httpx.Response) -> str:
        try:
            payload = response.json()
            if isinstance(payload, dict) and payload.get("error"):
                return str(payload["error"])[:500]
        except Exception:
            pass
        return f"Ollama returned HTTP {response.status_code}."

    def _unavailable_from_exception(self, exc: Exception) -> ModelUnavailableError:
        return ModelUnavailableError(
            f"Could not reach Ollama at {self.base_url}. Is it running?",
            details={"reason": type(exc).__name__},
        )

    def _timeout_from_exception(self, exc: Exception) -> ModelError:
        return ModelError(
            "MODEL_TIMEOUT",
            "The local model did not respond in time.",
            details={"model": self.model, "reason": type(exc).__name__},
            retryable=True,
        )

    async def list_models(self) -> list[str]:
        try:
            response = await self._client.get("/api/tags", timeout=5.0)
        except httpx.ConnectTimeout as exc:
            raise self._unavailable_from_exception(exc) from exc
        except httpx.TimeoutException as exc:
            raise self._timeout_from_exception(exc) from exc
        except httpx.HTTPError as exc:
            raise self._unavailable_from_exception(exc) from exc
        if response.status_code >= 400:
            raise ModelError(
                "MODEL_REQUEST_FAILED",
                self._upstream_message(response),
                details={"status": response.status_code},
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise ModelError("MODEL_BAD_RESPONSE", "Ollama returned an invalid response.") from exc
        if not isinstance(payload, dict):
            raise ModelError("MODEL_BAD_RESPONSE", "Ollama returned an invalid response.")
        return self._model_names(payload)

    async def health(self) -> ModelHealth:
        try:
            version_response = await self._client.get("/api/version", timeout=5.0)
            version_response.raise_for_status()
            version_payload = version_response.json()
            runtime_version = (
                str(version_payload.get("version"))
                if isinstance(version_payload, dict) and version_payload.get("version")
                else None
            )
            tags_response = await self._client.get("/api/tags", timeout=5.0)
            tags_response.raise_for_status()
            tags_payload = tags_response.json()
            if not isinstance(tags_payload, dict):
                raise ValueError("tags payload is not an object")
            installed = self._model_names(tags_payload)
        except httpx.TimeoutException:
            return ModelHealth(
                configured_model=self.model,
                runtime_reachable=False,
                available=False,
                error="Timed out contacting Ollama.",
            )
        except (httpx.HTTPError, ValueError) as exc:
            logger.debug("Ollama health check failed: %s", exc)
            return ModelHealth(
                configured_model=self.model,
                runtime_reachable=False,
                available=False,
                error=f"Ollama is not reachable at {self.base_url}.",
            )

        available = self._is_installed(installed)
        error = None
        if not available:
            error = (
                f"Model '{self.model}' is not installed. "
                "Install it once while online; SORA will not download it automatically."
            )
        return ModelHealth(
            configured_model=self.model,
            runtime_reachable=True,
            runtime_version=runtime_version,
            available=available,
            installed_models=installed,
            error=error,
        )

    async def probe(self) -> ProbeResult:
        started = time.perf_counter()
        health = await self.health()
        if not health.runtime_reachable:
            return ProbeResult(
                ok=False,
                model=self.model,
                runtime_version=None,
                installed=False,
                structured_output_ok=False,
                error=health.error,
            )
        if not health.available:
            return ProbeResult(
                ok=False,
                model=self.model,
                runtime_version=health.runtime_version,
                installed=False,
                structured_output_ok=False,
                error=health.error,
            )

        try:
            result = await self.generate_structured(
                [
                    ChatMessage(
                        role="system",
                        content="You are a local runtime probe. Reply with JSON only.",
                    ),
                    ChatMessage(role="user", content='Return {"status":"ready"}.'),
                ],
                _PROBE_SCHEMA,
                schema_name="sora_probe",
                temperature=0.0,
            )
        except SoraError as exc:
            latency_ms = int((time.perf_counter() - started) * 1000)
            return ProbeResult(
                ok=False,
                model=self.model,
                runtime_version=health.runtime_version,
                installed=True,
                structured_output_ok=False,
                latency_ms=latency_ms,
                error=exc.message,
            )

        structured_ok = result == {"status": "ready"}
        latency_ms = int((time.perf_counter() - started) * 1000)
        return ProbeResult(
            ok=structured_ok,
            model=self.model,
            runtime_version=health.runtime_version,
            installed=True,
            structured_output_ok=structured_ok,
            latency_ms=latency_ms,
            error=None if structured_ok else "The model returned an unexpected probe response.",
        )

    def _base_options(self, temperature: float) -> dict[str, Any]:
        options: dict[str, Any] = {"temperature": temperature}
        if self.num_ctx is not None:
            options["num_ctx"] = self.num_ctx
        if self.num_gpu is not None:
            options["num_gpu"] = self.num_gpu
        return options

    async def stream_text(
        self,
        messages: list[ChatMessage],
        *,
        temperature: float = 0.7,
        max_tokens: int | None = None,
    ) -> AsyncIterator[str]:
        options = self._base_options(temperature)
        if max_tokens is not None:
            options["num_predict"] = max_tokens
        payload = {
            "model": self.model,
            "messages": [message.model_dump() for message in messages],
            "stream": True,
            "think": self.think,
            "options": options,
        }
        if self.exclusive:
            payload["keep_alive"] = "2m"
        try:
            async with (
                self._inference_request(),
                self._client.stream("POST", "/api/chat", json=payload) as response,
            ):
                if response.status_code >= 400:
                    await response.aread()
                    raise ModelError(
                        "MODEL_REQUEST_FAILED",
                        self._upstream_message(response),
                        details={"status": response.status_code},
                    )
                async for line in response.aiter_lines():
                    if not line.strip():
                        continue
                    try:
                        data = json.loads(line)
                    except json.JSONDecodeError as exc:
                        raise ModelError(
                            "MODEL_BAD_RESPONSE",
                            "Ollama returned a malformed streaming response.",
                        ) from exc
                    if not isinstance(data, dict):
                        continue
                    if data.get("error"):
                        raise ModelError(
                            "MODEL_REQUEST_FAILED",
                            str(data["error"])[:500],
                        )
                    message = data.get("message")
                    if isinstance(message, dict):
                        content = message.get("content")
                        if isinstance(content, str) and content:
                            yield content
                    if data.get("done") is True:
                        break
        except ModelError:
            raise
        except httpx.ConnectTimeout as exc:
            raise self._unavailable_from_exception(exc) from exc
        except httpx.TimeoutException as exc:
            raise self._timeout_from_exception(exc) from exc
        except httpx.HTTPError as exc:
            raise self._unavailable_from_exception(exc) from exc

    async def generate_structured(
        self,
        messages: list[ChatMessage],
        schema: dict[str, Any],
        *,
        schema_name: str,
        temperature: float = 0.1,
    ) -> dict[str, Any]:
        payload = {
            "model": self.model,
            "messages": [message.model_dump() for message in messages],
            "stream": False,
            "format": schema,
            "think": self.think,
            "options": self._base_options(temperature),
        }
        if self.exclusive:
            payload["keep_alive"] = "2m"
        try:
            async with self._inference_request():
                response = await self._client.post("/api/chat", json=payload)
        except httpx.ConnectTimeout as exc:
            raise self._unavailable_from_exception(exc) from exc
        except httpx.TimeoutException as exc:
            raise self._timeout_from_exception(exc) from exc
        except httpx.HTTPError as exc:
            raise self._unavailable_from_exception(exc) from exc

        if response.status_code >= 400:
            raise ModelError(
                "MODEL_REQUEST_FAILED",
                self._upstream_message(response),
                details={"status": response.status_code, "schema": schema_name},
            )
        try:
            envelope = response.json()
        except ValueError as exc:
            raise ModelError(
                "MODEL_BAD_RESPONSE",
                "Ollama returned an invalid JSON envelope.",
            ) from exc
        if not isinstance(envelope, dict):
            raise ModelError("MODEL_BAD_RESPONSE", "Ollama returned an invalid JSON envelope.")
        if envelope.get("error"):
            raise ModelError(
                "MODEL_REQUEST_FAILED",
                str(envelope["error"])[:500],
                details={"schema": schema_name},
            )
        message = envelope.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str):
            raise ModelError(
                "MODEL_BAD_RESPONSE",
                "Ollama response did not contain assistant content.",
            )
        try:
            parsed = json.loads(content)
        except json.JSONDecodeError as exc:
            raise StructuredOutputError(
                "The local model returned invalid JSON for a structured response.",
                raw=content,
                details={"schema": schema_name},
            ) from exc
        if not isinstance(parsed, dict):
            raise StructuredOutputError(
                "The local model returned JSON that is not an object.",
                raw=content,
                details={"schema": schema_name},
            )
        return parsed
