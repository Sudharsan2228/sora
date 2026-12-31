from __future__ import annotations

import platform
import sys
from typing import Annotated

from fastapi import APIRouter, Depends, Request

from sora.api.deps import get_services, require_auth
from sora.api.schemas import HealthOut, ModelsOut, SystemInfoOut
from sora.inference.base import ProbeResult

public_router = APIRouter(tags=["system"])
protected_router = APIRouter(tags=["system"], dependencies=[Depends(require_auth)])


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
        phase="voice_mvp",
        model=settings.model,
        ollama_base_url=settings.ollama_base_url,
        task_execution_enabled=True,
        voice_enabled=bool(settings.voice_enabled),
        workspace_root=str(settings.workspace_path),
        max_user_message_chars=settings.max_user_message_chars,
    )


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
    return await services.provider.probe()
