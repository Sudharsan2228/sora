from __future__ import annotations

import json

import pytest

from fixtures.fake_ollama import (
    FakeOllama,
    json_action,
    raw_action,
)
from helpers import decision

from sora.core.errors import StructuredOutputError
from sora.engines.cognitive.schemas import TurnDecision
from sora.engines.cognitive.structured import StructuredGenerator
from sora.inference.base import ChatMessage
from sora.inference.ollama import OllamaProvider

MESSAGES = [
    ChatMessage(role="system", content="route the message"),
    ChatMessage(role="user", content="open vs code"),
]


async def _provider(fake: FakeOllama) -> OllamaProvider:
    return OllamaProvider(fake.base_url, fake.model, connect_timeout=1.0, read_timeout=5.0)


async def test_valid_structured_response_needs_no_repair(fake_ollama: FakeOllama) -> None:
    provider = await _provider(fake_ollama)
    try:
        fake_ollama.queue(json_action(decision("task", "focus", "Open VS Code")))
        generator = StructuredGenerator(provider, max_repairs=1)
        result = await generator.generate(MESSAGES, TurnDecision, schema_name="turn_decision")
        assert isinstance(result, TurnDecision)
        assert result.route == "task"
        assert result.objective == "Open VS Code"
        assert len(fake_ollama.requests) == 1

        sent = fake_ollama.requests[0]["payload"]
        assert sent["stream"] is False
        assert sent["format"]["additionalProperties"] is False
        assert "mode" in sent["format"]["properties"]
        assert [m["role"] for m in sent["messages"]] == ["system", "user"]
    finally:
        await provider.close()


async def test_schema_validation_failure_is_repaired_once(fake_ollama: FakeOllama) -> None:
    provider = await _provider(fake_ollama)
    try:
        fake_ollama.queue(
            json_action(decision("task", "focus", None)),
            json_action(decision("task", "focus", "Open VS Code")),
        )
        generator = StructuredGenerator(provider, max_repairs=1)
        result = await generator.generate(MESSAGES, TurnDecision, schema_name="turn_decision")
        assert result.objective == "Open VS Code"
        assert len(fake_ollama.requests) == 2

        repair_messages = fake_ollama.requests[1]["payload"]["messages"]
        assert len(repair_messages) == len(MESSAGES) + 2
        assert repair_messages[-2]["role"] == "assistant"
        assert json.loads(repair_messages[-2]["content"])["objective"] is None
        assert repair_messages[-1]["role"] == "user"
        assert "objective is required" in repair_messages[-1]["content"].lower() or "did not satisfy" in repair_messages[-1]["content"]
    finally:
        await provider.close()


async def test_invalid_json_is_repaired_once(fake_ollama: FakeOllama) -> None:
    provider = await _provider(fake_ollama)
    try:
        fake_ollama.queue(
            raw_action("this is not json"),
            json_action(decision("converse", "supportive")),
        )
        generator = StructuredGenerator(provider, max_repairs=1)
        result = await generator.generate(MESSAGES, TurnDecision, schema_name="turn_decision")
        assert result.mode == "supportive"
        assert len(fake_ollama.requests) == 2
        repair_messages = fake_ollama.requests[1]["payload"]["messages"]
        assert repair_messages[-2] == {"role": "assistant", "content": "this is not json"}
        assert "not a valid JSON object" in repair_messages[-1]["content"]
    finally:
        await provider.close()


async def test_repair_budget_is_bounded(fake_ollama: FakeOllama) -> None:
    provider = await _provider(fake_ollama)
    try:
        fake_ollama.queue(
            json_action(decision("task", "focus", None)),
            json_action(decision("task", "focus", None)),
        )
        generator = StructuredGenerator(provider, max_repairs=1)
        with pytest.raises(StructuredOutputError) as excinfo:
            await generator.generate(MESSAGES, TurnDecision, schema_name="turn_decision")
        assert len(fake_ollama.requests) == 2
        assert excinfo.value.code == "STRUCTURED_OUTPUT_INVALID"
        assert excinfo.value.details["schema"] == "turn_decision"
        assert excinfo.value.details["errors"]
    finally:
        await provider.close()


async def test_zero_repairs_makes_single_attempt(fake_ollama: FakeOllama) -> None:
    provider = await _provider(fake_ollama)
    try:
        fake_ollama.queue(raw_action("not json"))
        generator = StructuredGenerator(provider, max_repairs=0)
        with pytest.raises(StructuredOutputError):
            await generator.generate(MESSAGES, TurnDecision, schema_name="turn_decision")
        assert len(fake_ollama.requests) == 1
    finally:
        await provider.close()
