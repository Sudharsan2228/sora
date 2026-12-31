from __future__ import annotations

import pytest

from fixtures.fake_ollama import (
    FakeOllama,
    error_action,
    json_action,
    raw_action,
    stream_action,
    stream_error_action,
)

from sora.core.errors import ModelError, StructuredOutputError
from sora.inference.base import ChatMessage
from sora.inference.ollama import OllamaProvider

MESSAGES = [ChatMessage(role="user", content="hello")]


def _provider(fake: FakeOllama, model: str | None = None) -> OllamaProvider:
    return OllamaProvider(
        fake.base_url,
        model or fake.model,
        connect_timeout=1.0,
        read_timeout=5.0,
    )


async def test_list_models_and_health(fake_ollama: FakeOllama) -> None:
    provider = _provider(fake_ollama)
    try:
        assert await provider.list_models() == ["qwen3.5:4b"]
        health = await provider.health()
        assert health.runtime_reachable is True
        assert health.runtime_version == "0.0.0-fake"
        assert health.available is True
        assert health.installed_models == ["qwen3.5:4b"]
        assert health.error is None
    finally:
        await provider.close()


async def test_health_reports_missing_configured_model(fake_ollama: FakeOllama) -> None:
    provider = _provider(fake_ollama, model="not-installed:7b")
    try:
        health = await provider.health()
        assert health.runtime_reachable is True
        assert health.available is False
        assert health.installed_models == ["qwen3.5:4b"]
        assert "not installed" in (health.error or "").lower()
    finally:
        await provider.close()


async def test_health_is_graceful_when_runtime_is_unreachable() -> None:
    provider = OllamaProvider("http://127.0.0.1:9", "qwen3.5:4b", connect_timeout=0.3, read_timeout=1.0)
    try:
        health = await provider.health()
        assert health.runtime_reachable is False
        assert health.available is False
        assert health.error
    finally:
        await provider.close()


async def test_stream_text_yields_deltas_and_sends_options(fake_ollama: FakeOllama) -> None:
    provider = _provider(fake_ollama)
    try:
        fake_ollama.queue(stream_action("Hello", ", ", "world."))
        chunks = [chunk async for chunk in provider.stream_text(MESSAGES, temperature=0.3, max_tokens=50)]
        assert chunks == ["Hello", ", ", "world."]
        payload = fake_ollama.requests[0]["payload"]
        assert payload["stream"] is True
        assert payload["think"] is False
        assert payload["options"]["temperature"] == 0.3
        assert payload["options"]["num_predict"] == 50
        assert payload["messages"] == [{"role": "user", "content": "hello"}]
    finally:
        await provider.close()


async def test_thinking_can_be_enabled_and_is_forwarded(fake_ollama: FakeOllama) -> None:
    provider = OllamaProvider(
        fake_ollama.base_url,
        fake_ollama.model,
        connect_timeout=1.0,
        read_timeout=5.0,
        think=True,
    )
    try:
        fake_ollama.queue(stream_action("ok"))
        _ = [chunk async for chunk in provider.stream_text(MESSAGES)]
        fake_ollama.queue(json_action({"status": "ready"}))
        await provider.generate_structured(MESSAGES, {"type": "object"}, schema_name="test")
        assert [request["payload"]["think"] for request in fake_ollama.requests] == [True, True]
    finally:
        await provider.close()


async def test_load_options_are_forwarded_only_when_configured(fake_ollama: FakeOllama) -> None:
    provider = OllamaProvider(
        fake_ollama.base_url,
        fake_ollama.model,
        connect_timeout=1.0,
        read_timeout=5.0,
        num_ctx=8192,
        num_gpu=30,
    )
    try:
        fake_ollama.queue(stream_action("ok"))
        _ = [chunk async for chunk in provider.stream_text(MESSAGES)]
        fake_ollama.queue(json_action({"status": "ready"}))
        await provider.generate_structured(MESSAGES, {"type": "object"}, schema_name="test")
        for request in fake_ollama.requests:
            assert request["payload"]["options"]["num_ctx"] == 8192
            assert request["payload"]["options"]["num_gpu"] == 30
    finally:
        await provider.close()

    plain = _provider(fake_ollama)
    try:
        fake_ollama.requests.clear()
        fake_ollama.queue(stream_action("ok"))
        _ = [chunk async for chunk in plain.stream_text(MESSAGES)]
        options = fake_ollama.requests[0]["payload"]["options"]
        assert "num_ctx" not in options
        assert "num_gpu" not in options
    finally:
        await plain.close()


async def test_structured_generation_sends_thinking_off_by_default(fake_ollama: FakeOllama) -> None:
    provider = _provider(fake_ollama)
    try:
        fake_ollama.queue(json_action({"status": "ready"}))
        await provider.generate_structured(MESSAGES, {"type": "object"}, schema_name="test")
        payload = fake_ollama.requests[0]["payload"]
        assert payload["think"] is False
        assert payload["stream"] is False
    finally:
        await provider.close()


async def test_stream_error_midway_is_raised_after_partial_deltas(fake_ollama: FakeOllama) -> None:
    provider = _provider(fake_ollama)
    try:
        fake_ollama.queue(stream_error_action(["Partial ", "answer"], "connection lost"))
        seen: list[str] = []
        with pytest.raises(ModelError) as excinfo:
            async for chunk in provider.stream_text(MESSAGES):
                seen.append(chunk)
        assert seen == ["Partial ", "answer"]
        assert excinfo.value.code == "MODEL_REQUEST_FAILED"
        assert "connection lost" in excinfo.value.message
    finally:
        await provider.close()


async def test_http_error_maps_to_retryable_model_error(fake_ollama: FakeOllama) -> None:
    provider = _provider(fake_ollama)
    try:
        fake_ollama.queue(error_action("model exploded", status=500))
        with pytest.raises(ModelError) as excinfo:
            await provider.generate_structured(
                MESSAGES, {"type": "object"}, schema_name="test"
            )
        assert excinfo.value.code == "MODEL_REQUEST_FAILED"
        assert excinfo.value.retryable is True
        assert "model exploded" in excinfo.value.message
    finally:
        await provider.close()


async def test_invalid_json_and_non_object_json_raise_structured_errors(fake_ollama: FakeOllama) -> None:
    provider = _provider(fake_ollama)
    try:
        fake_ollama.queue(raw_action("not json"), raw_action("[1, 2, 3]"))
        with pytest.raises(StructuredOutputError) as excinfo:
            await provider.generate_structured(MESSAGES, {"type": "object"}, schema_name="test")
        assert excinfo.value.raw == "not json"
        with pytest.raises(StructuredOutputError) as excinfo2:
            await provider.generate_structured(MESSAGES, {"type": "object"}, schema_name="test")
        assert excinfo2.value.raw == "[1, 2, 3]"
    finally:
        await provider.close()


async def test_probe_success(fake_ollama: FakeOllama) -> None:
    provider = _provider(fake_ollama)
    try:
        fake_ollama.queue(json_action({"status": "ready"}))
        result = await provider.probe()
        assert result.ok is True
        assert result.installed is True
        assert result.structured_output_ok is True
        assert result.runtime_version == "0.0.0-fake"
        assert result.latency_ms is not None and result.latency_ms >= 0
        assert result.error is None
    finally:
        await provider.close()


async def test_probe_reports_invalid_structured_output(fake_ollama: FakeOllama) -> None:
    provider = _provider(fake_ollama)
    try:
        fake_ollama.queue(raw_action("not-json"))
        result = await provider.probe()
        assert result.ok is False
        assert result.installed is True
        assert result.structured_output_ok is False
        assert result.error
    finally:
        await provider.close()


async def test_probe_does_not_call_model_when_not_installed(fake_ollama: FakeOllama) -> None:
    provider = _provider(fake_ollama, model="missing:1b")
    try:
        result = await provider.probe()
        assert result.ok is False
        assert result.installed is False
        assert result.structured_output_ok is False
        assert fake_ollama.requests == []
    finally:
        await provider.close()
