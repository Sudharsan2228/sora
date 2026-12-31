"""Shared fakes for Phase 3 Core voice tests."""

from __future__ import annotations

import asyncio
import copy
import hashlib
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from sora.voice.worker_client import VoiceWorkerError


def make_profile_payload(
    data_dir: Path,
    *,
    profile_id: str = "voice_primary",
    name: str | None = None,
    audio: bytes = b"RIFF-fake-reference-audio",
    **overrides: Any,
) -> dict[str, Any]:
    relative = f"voices/{profile_id}/reference.wav"
    target = data_dir / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(audio)
    payload: dict[str, Any] = {
        "id": profile_id,
        "name": name or profile_id.replace("_", " ").title(),
        "version": 1,
        "engine": "f5_tts",
        "checkpoint": "local-f5",
        "language": "en",
        "description": "Test voice",
        "reference_audio_path": relative,
        "reference_audio_sha256": hashlib.sha256(audio).hexdigest(),
        "reference_text": "This is the exact reference transcript.",
        "speed": 1.0,
        "generation_settings": {},
        "style_variants": {},
        "license_note": "User-owned test recording",
        "consent_recorded": True,
    }
    payload.update(overrides)
    return payload


Hook = Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]] | dict[str, Any] | None]


class FakeVoiceWorker:
    def __init__(
        self,
        on_event: Callable[[str, dict[str, Any]], Awaitable[None] | None],
        on_disconnect: Callable[[], Awaitable[None] | None],
        *,
        capabilities: dict[str, Any] | None = None,
        version: str = "0.2.0-test",
        fail_connect: VoiceWorkerError | None = None,
        fail_commands: dict[str, VoiceWorkerError] | None = None,
        on_request: Hook | None = None,
        connect_delay: float = 0.0,
    ) -> None:
        self.on_event = on_event
        self.on_disconnect = on_disconnect
        self.version = version
        self.capabilities = (
            dict(capabilities)
            if capabilities is not None
            else {
                "streaming_tts": True,
                "barge_in": {"headset": True, "speaker": False},
                "wake_word": False,
                "push_to_talk": True,
                "devices": True,
                "partial_transcripts": True,
                "echo_cancellation": False,
            }
        )
        self.fail_connect = fail_connect
        self.fail_commands = dict(fail_commands or {})
        self.on_request = on_request
        self.connect_delay = connect_delay
        self.connected = False
        self.closed = False
        self.close_calls: list[bool] = []
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.connect_count = 0

    async def connect(self) -> None:
        self.connect_count += 1
        if self.connect_delay:
            await asyncio.sleep(self.connect_delay)
        if self.fail_connect is not None:
            raise self.fail_connect
        self.connected = True
        self.closed = False

    async def request(
        self,
        command: str,
        payload: dict[str, Any] | None = None,
        *,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        if not self.connected:
            raise VoiceWorkerError("VOICE_WORKER_UNAVAILABLE", "fake worker is offline", retryable=True)
        data = copy.deepcopy(payload or {})
        self.calls.append((command, data))
        if command in self.fail_commands:
            raise self.fail_commands[command]
        if self.on_request is not None:
            override = self.on_request(command, data)
            if asyncio.iscoroutine(override):
                override = await override
            if override is not None:
                return override
        if command == "profile.validate":
            return {"valid": True, "profile": {"id": data.get("profile", {}).get("id")}}
        if command == "profile.activate":
            profile = data.get("profile", {})
            return {"active": True, "profile": {"id": profile.get("id"), "name": profile.get("name")}}
        if command == "session.start":
            return {"state": "listening", "already_active": False, "samplerate": 16000}
        if command == "session.stop":
            return {"state": "idle", "already_stopped": False}
        if command == "speak":
            return {
                "accepted": True,
                "epoch": data.get("epoch"),
                "chunk_id": data.get("chunk_id"),
                "queued": 1,
            }
        if command == "speak.finish":
            return {"finished": True, "epoch": data.get("epoch"), "pending": 0}
        if command == "speech.cancel":
            return {"cancelled": True, "epoch": data.get("epoch"), "reason": data.get("reason")}
        if command == "devices.list":
            # Mirrors worker.list_audio_devices(): the real worker uses the
            # plural keys.
            return {
                "inputs": [{"index": 0, "name": "Fake Microphone"}],
                "outputs": [{"index": 1, "name": "Fake Headphones"}],
                "default_input": 0,
                "default_output": 1,
            }
        if command == "devices.select":
            return {"selected": data, "applies_to": "next_session"}
        if command == "config.update":
            return {
                "changed": sorted((data.get("changes") or {}).keys()),
                "applies_now": [],
                "applies_next_session": ["input_device", "output_device"],
            }
        if command == "metrics.snapshot":
            return {"state": "listening", "session_active": True, "metrics": {"sessions_started": 1}}
        if command == "ping":
            return {"ok": True, "protocol": 1, "version": self.version, "state": "idle"}
        if command == "shutdown":
            return {"shutdown": True, "state": "idle"}
        return {"ok": True}

    async def close(self, *, graceful: bool = True) -> None:
        self.close_calls.append(graceful)
        self.closed = True
        self.connected = False

    # -- test helpers --------------------------------------------------------

    def commands(self, name: str | None = None) -> list[dict[str, Any]]:
        return [payload for command, payload in self.calls if name is None or command == name]

    async def emit(self, event: str, payload: dict[str, Any]) -> None:
        result = self.on_event(event, payload)
        if asyncio.iscoroutine(result):
            await result

    async def disconnect(self) -> None:
        if not self.connected:
            return
        self.connected = False
        result = self.on_disconnect()
        if asyncio.iscoroutine(result):
            await result


class FakeWorkerFactory:
    def __init__(self, **worker_kwargs: Any) -> None:
        self.worker_kwargs = worker_kwargs
        self.workers: list[FakeVoiceWorker] = []

    def __call__(
        self,
        on_event: Callable[[str, dict[str, Any]], Awaitable[None] | None],
        on_disconnect: Callable[[], Awaitable[None] | None],
    ) -> FakeVoiceWorker:
        worker = FakeVoiceWorker(on_event, on_disconnect, **self.worker_kwargs)
        self.workers.append(worker)
        return worker

    @property
    def current(self) -> FakeVoiceWorker:
        assert self.workers, "no fake voice worker was created"
        return self.workers[-1]
