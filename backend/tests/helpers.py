from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, AsyncIterator

import httpx
from asgi_lifespan import LifespanManager

from sora.api.app import create_app
from sora.config import Settings

TEST_TOKEN = "test-token-123"
AUTH = {"Authorization": f"Bearer {TEST_TOKEN}"}


def decision(
    route: str = "converse",
    mode: str = "casual",
    objective: str | None = None,
    confidence: float = 0.95,
) -> dict[str, Any]:
    return {"route": route, "mode": mode, "objective": objective, "confidence": confidence}


def task_decision(objective: str, mode: str = "focus") -> dict[str, Any]:
    return decision("task", mode, objective, 0.97)


def plan_step(
    key: str,
    skill: str,
    arguments: dict[str, Any],
    expected_outcome: dict[str, Any],
    *,
    title: str | None = None,
    depends_on: list[str] | None = None,
    max_attempts: int | None = None,
    timeout_seconds: float | None = None,
) -> dict[str, Any]:
    step: dict[str, Any] = {
        "key": key,
        "title": title or key.replace("_", " ").capitalize(),
        "skill": skill,
        "arguments": arguments,
        "expected_outcome": expected_outcome,
        "depends_on": depends_on or [],
    }
    if max_attempts is not None:
        step["max_attempts"] = max_attempts
    if timeout_seconds is not None:
        step["timeout_seconds"] = timeout_seconds
    return step


def plan(*steps: dict[str, Any], rationale: str = "Test plan") -> dict[str, Any]:
    return {"rationale": rationale, "steps": list(steps)}


def write_step(
    key: str,
    path: str,
    content: str,
    *,
    expect_text: str | None = None,
    expect_exists: bool = True,
    title: str | None = None,
    depends_on: list[str] | None = None,
) -> dict[str, Any]:
    outcome = (
        {"type": "file_contains", "path": path, "text": expect_text}
        if expect_text is not None
        else {"type": "path_exists" if expect_exists else "path_missing", "path": path}
    )
    return plan_step(
        key,
        "fs.write_text",
        {"path": path, "content": content},
        outcome,
        title=title,
        depends_on=depends_on,
    )


@dataclass
class AppHandle:
    app: Any
    client: httpx.AsyncClient
    settings: Settings

    async def create_conversation(self) -> dict[str, Any]:
        response = await self.client.post("/api/v1/conversations", headers=AUTH)
        assert response.status_code == 201, response.text
        return response.json()

    async def post_message(
        self,
        conversation_id: str,
        content: str,
        client_message_id: str = "client-msg-1",
    ) -> dict[str, Any]:
        response = await self.client.post(
            f"/api/v1/conversations/{conversation_id}/messages",
            headers=AUTH,
            json={"content": content, "client_message_id": client_message_id},
        )
        assert response.status_code == 202, response.text
        return response.json()

    async def wait_for_turn(
        self, conversation_id: str, turn_id: str, *, timeout: float = 5.0
    ) -> dict[str, Any]:
        deadline = asyncio.get_running_loop().time() + timeout
        while True:
            response = await self.client.get(
                f"/api/v1/conversations/{conversation_id}", headers=AUTH
            )
            assert response.status_code == 200
            detail = response.json()
            for message in detail["messages"]:
                if message["role"] == "assistant" and message["turn_id"] == turn_id:
                    return detail
            if asyncio.get_running_loop().time() > deadline:
                raise AssertionError(f"Turn {turn_id} did not finish; detail={detail}")
            await asyncio.sleep(0.02)


@asynccontextmanager
async def run_app(settings: Settings) -> AsyncIterator[AppHandle]:
    app = create_app(settings)
    async with LifespanManager(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            yield AppHandle(app=app, client=client, settings=settings)
