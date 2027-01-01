from __future__ import annotations

import asyncio
import platform
import re
import stat
import sys
import time
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel

from sora.api.deps import get_services, require_auth
from sora.api.schemas import ForegroundWindowOut, HealthOut, ModelsOut, SystemInfoOut
from sora.core.errors import SoraError
from sora.core.ids import utc_now
from sora.engines.perception.windows import WindowsPerceptionUnavailable
from sora.inference.base import ProbeResult
from sora.presence.power import PowerRequest, PowerStatus

public_router = APIRouter(tags=["system"])
protected_router = APIRouter(tags=["system"], dependencies=[Depends(require_auth)])


class SetupStatus(BaseModel):
    ollama_reachable: bool
    model_installed: bool
    model: str
    voice_status: Literal["disabled", "missing_runtime", "configured", "connected"]
    voice_profile_active: bool


@protected_router.get("/system/setup", response_model=SetupStatus)
async def setup_status(request: Request) -> SetupStatus:
    services = get_services(request)
    health = await services.provider.health()
    worker = services.voice.worker
    if not services.settings.voice_enabled:
        voice = "disabled"
    elif worker is not None and worker.connected:
        voice = "connected"
    elif services.voice.runtime_configured():
        voice = "configured"
    else:
        voice = "missing_runtime"
    profile = await services.voice.profiles.active_record()
    return SetupStatus(
        ollama_reachable=health.runtime_reachable, model_installed=health.available,
        model=health.configured_model, voice_status=voice, voice_profile_active=profile is not None,
    )


@public_router.get("/health", response_model=HealthOut)
async def health(request: Request) -> HealthOut:
    services = get_services(request)
    await services.db.fetchone("SELECT 1 AS ok")
    model_health = await services.provider.health()
    return HealthOut(
        version=services.settings.version,
        model=model_health,
    )


@protected_router.get("/system/info", response_model=SystemInfoOut)
async def system_info(request: Request) -> SystemInfoOut:
    services = get_services(request)
    settings = services.settings
    return SystemInfoOut(
        app=settings.app_name,
        version=settings.version,
        platform=platform.platform(),
        python_version=sys.version.split()[0],
        phase="windows_control_in_progress",
        model=settings.model,
        ollama_base_url=settings.ollama_base_url,
        task_execution_enabled=True,
        voice_enabled=bool(settings.voice_enabled),
        workspace_root=str(settings.workspace_path),
        max_user_message_chars=settings.max_user_message_chars,
    )


@protected_router.get("/system/foreground-window", response_model=ForegroundWindowOut)
async def foreground_window(request: Request) -> ForegroundWindowOut:
    """Observe the active window without screenshot, input, or persistence."""
    services = get_services(request)
    try:
        observed = await services.windows.observe()
    except WindowsPerceptionUnavailable as error:
        raise SoraError(
            "WINDOW_OBSERVATION_UNAVAILABLE",
            str(error),
            status_code=503,
            retryable=False,
        ) from error
    return ForegroundWindowOut(
        title=observed.title,
        process_id=observed.process_id,
        process_name=observed.process_name,
        observed_at=utc_now(),
    )


@protected_router.get("/artifacts/screenshots/{artifact_id}")
async def get_screenshot_artifact(request: Request, artifact_id: str) -> FileResponse:
    """Serve only a recent SORA-generated PNG by opaque artifact ID."""
    if re.fullmatch(r"[a-f0-9]{32}", artifact_id) is None:
        raise SoraError("ARTIFACT_NOT_FOUND", "Screenshot artifact not found.", status_code=404)
    services = get_services(request)
    path = services.settings.data_dir / "artifacts" / "screenshots" / f"{artifact_id}.png"

    def read_signature() -> bytes:
        with path.open("rb") as handle:
            return handle.read(8)

    try:
        metadata = await asyncio.to_thread(path.lstat)
        signature = await asyncio.to_thread(read_signature)
    except OSError as error:
        raise SoraError(
            "ARTIFACT_NOT_FOUND", "Screenshot artifact not found.", status_code=404
        ) from error
    if (
        not stat.S_ISREG(metadata.st_mode)
        or metadata.st_size > 25_000_000
        or metadata.st_mtime < time.time() - 86_400
        or signature != b"\x89PNG\r\n\x1a\n"
    ):
        raise SoraError(
            "ARTIFACT_NOT_FOUND", "Screenshot artifact is unavailable or expired.", status_code=404
        )
    return FileResponse(path, media_type="image/png", filename=f"sora-{artifact_id}.png")


@protected_router.get("/models", response_model=ModelsOut)
async def list_models(request: Request) -> ModelsOut:
    services = get_services(request)
    health = await services.provider.health()
    return ModelsOut(
        configured_model=health.configured_model,
        runtime_reachable=health.runtime_reachable,
        runtime_version=health.runtime_version,
        model_available=health.available,
        installed_models=health.installed_models,
        error=health.error,
    )


@protected_router.post("/models/probe", response_model=ProbeResult)
async def probe_model(request: Request) -> ProbeResult:
    services = get_services(request)
    services.power.require_interaction_allowed()
    return await services.provider.probe()


@protected_router.get("/system/power", response_model=PowerStatus)
async def power_status(request: Request) -> PowerStatus:
    return get_services(request).power.status


@protected_router.put("/system/power", response_model=PowerStatus)
async def set_power(request: Request, body: PowerRequest) -> PowerStatus:
    return await get_services(request).power.set_mode(body.mode)
