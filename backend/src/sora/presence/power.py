"""Coordinate power transitions without taking ownership of shared runtimes."""
from __future__ import annotations

import asyncio
from typing import Literal

from pydantic import BaseModel

from sora.core.errors import SoraError
from sora.conversation.service import TurnService
from sora.engines.orchestration.orchestrator import Orchestrator
from sora.inference.ollama import OllamaProvider
from sora.voice.service import VoiceService

PowerMode = Literal["normal", "light_sleep", "deep_sleep", "gaming"]


class PowerRequest(BaseModel):
    mode: PowerMode


class PowerStatus(BaseModel):
    mode: PowerMode = "normal"
    settled: bool = True
    model_release: str = "not_requested"
    detail: str = "On demand"


class PowerCoordinator:
    def __init__(
        self, provider: OllamaProvider, voice: VoiceService, turns: TurnService, tasks: Orchestrator
    ) -> None:
        self.provider = provider
        self.voice = voice
        self.turns = turns
        self.tasks = tasks
        self.status = PowerStatus()
        self._lock = asyncio.Lock()

    def require_interaction_allowed(self) -> None:
        if self.status.mode == "gaming" or self.provider.inference_suspended:
            raise SoraError("POWER_SUSPENDED", "Wake SORA before sending a message.", status_code=409)

    async def set_mode(self, mode: PowerMode) -> PowerStatus:
        async with self._lock:
            if self.status.mode == mode and self.status.settled:
                return self.status
            if mode in ("normal", "light_sleep"):
                self.provider.inference_suspended = False
                self.voice.power_suspended = False
                self.tasks.set_power_suspended(False)
                self.status = PowerStatus(mode=mode)
                if mode == "light_sleep" and not self.turns.active:
                    try:
                        await self.voice.release_idle_worker()
                    except Exception:
                        self.status = PowerStatus(mode=mode, settled=False, detail="Idle voice worker release could not be confirmed")
                return self.status

            voice_suspended = False
            if mode == "gaming":
                self.status = PowerStatus(mode=mode, settled=False, detail="Suspending")
                self.tasks.set_power_suspended(True)
                try:
                    await self.voice.suspend_for_power()
                    voice_suspended = True
                except Exception:
                    self.status = PowerStatus(mode=mode, settled=False, detail="Voice shutdown could not be confirmed")
                    return self.status
            elif self.turns.active or self.voice.session_active:
                self.status = PowerStatus(mode=mode, settled=False, detail="Waiting for active interaction")
                return self.status

            if self.tasks.busy_for_power or self.provider.active_requests:
                self.status = PowerStatus(mode=mode, settled=False, detail="Waiting for a safe task or inference boundary")
                return self.status

            self.provider.inference_suspended = True
            try:
                if not voice_suspended:
                    await self.voice.suspend_for_power()
            except Exception:
                self.status = PowerStatus(mode=mode, settled=False, detail="Voice shutdown could not be confirmed")
                return self.status
            # Deep Sleep may follow Gaming. Keep the inference gate closed until an explicit wake.
            released = await self.provider.release_managed_model()
            self.status = PowerStatus(
                mode=mode,
                settled=released not in {"still_resident", "unverified"},
                model_release=released,
                detail={
                    "not_resident": "Managed model absent from Ollama",
                    "shared_not_unloaded": "Shared Ollama model left alone",
                    "still_resident": "Managed model is still resident",
                    "unverified": "Model residency could not be verified",
                }[released],
            )
            return self.status
