from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from sora import __version__
from sora.api.routes import agent, conversations, events, memory, presence, system, voice, workflows
from sora.config import Settings
from sora.conversation.editor import EditorService, VSCodeBridge
from sora.conversation.service import TurnService
from sora.core.errors import SoraError
from sora.core.events import EventBus
from sora.core.ids import new_id
from sora.engines.cognitive.personality import PersonalityController
from sora.engines.cognitive.structured import StructuredGenerator
from sora.engines.execution.editor_python import EDITOR_PYTHON, execute_editor_python
from sora.engines.execution.gateway import ExecutionGateway
from sora.engines.memory import MemoryStore
from sora.engines.orchestration.orchestrator import Orchestrator
from sora.engines.perception.service import PerceptionService
from sora.engines.skills.windows import WindowsSkillAdapters
from sora.engines.skills.workflows import WorkflowStore
from sora.presence.power import PowerCoordinator
from sora.engines.planning.planner import Planner
from sora.engines.security.audit import AuditLogger
from sora.engines.security.policy import SecurityEngine
from sora.engines.skills.registry import SkillRegistry
from sora.engines.verification.service import VerificationService
from sora.inference.ollama import OllamaProvider
from sora.persistence.conversations import ConversationRepository
from sora.persistence.database import Database
from sora.persistence.tasks import TaskRepository
from sora.persistence.voice import (
    VoiceProfileRepository,
    VoiceSessionRepository,
    VoiceSettingsRepository,
)
from sora.presence.service import PresenceService
from sora.services import Services
from sora.voice.profiles import VoiceProfileService
from sora.voice.service import VoiceService

logger = logging.getLogger(__name__)


def _error_response(
    status_code: int,
    code: str,
    message: str,
    *,
    details: dict[str, Any] | None = None,
    retryable: bool = False,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    payload = {
        "error": {
            "code": code,
            "message": message,
            "details": details or {},
            "retryable": retryable,
            "trace_id": new_id("err"),
        }
    }
    return JSONResponse(status_code=status_code, content=payload, headers=headers)


def _validation_errors(exc: RequestValidationError) -> list[dict[str, Any]]:
    errors: list[dict[str, Any]] = []
    for error in exc.errors():
        errors.append(
            {
                "loc": [str(part) for part in error.get("loc", ())],
                "msg": str(error.get("msg", "Invalid value")),
                "type": str(error.get("type", "value_error")),
            }
        )
    return errors


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings: Settings = app.state.settings

    db = Database(settings.db_path)
    await db.connect()
    provider = OllamaProvider(
        settings.ollama_base_url,
        settings.model,
        connect_timeout=settings.model_connect_timeout_seconds,
        read_timeout=settings.model_read_timeout_seconds,
        think=settings.model_thinking,
        num_ctx=settings.model_num_ctx,
        num_gpu=settings.model_num_gpu,
        exclusive=settings.model_exclusive,
    )
    try:
        events = EventBus(db)
        repository = ConversationRepository(db)
        structured = StructuredGenerator(
            provider, max_repairs=settings.structured_repair_attempts
        )
        personality = PersonalityController(
            stability_turns=settings.voice_mode_stability_turns
        )
        presence_service = PresenceService(
            events,
            completed_dwell_seconds=settings.presence_completed_dwell_seconds,
            error_dwell_seconds=settings.presence_error_dwell_seconds,
        )
        workspace_root = settings.workspace_path
        workspace_root.mkdir(parents=True, exist_ok=True)
        tasks_repository = TaskRepository(db)
        windows_adapters = WindowsSkillAdapters()
        skills = SkillRegistry(db)
        await skills.register_builtins(windows_adapters)
        await skills.register(EDITOR_PYTHON, execute_editor_python)
        security = SecurityEngine(workspace_root)
        audit = AuditLogger(db)
        windows = windows_adapters.foreground
        perception = PerceptionService(
            workspace_root,
            windows=windows_adapters.foreground,
            processes=windows_adapters.processes,
            data_dir=settings.data_dir,
            terminal=windows_adapters.terminal,
            clipboard=windows_adapters.clipboard,
            ui_automation=windows_adapters.ui_automation,
        )
        verification = VerificationService()
        executor = ExecutionGateway()
        planner = Planner(structured, temperature=settings.planner_temperature)
        memory_store = MemoryStore(db, model=settings.memory_embedding_model, embed=provider.embed_memory)
        workflow_store = WorkflowStore(db, skills, security, structured, workspace_root)
        orchestrator = Orchestrator(
            tasks=tasks_repository,
            conversations=repository,
            skills=skills,
            security=security,
            audit=audit,
            perception=perception,
            verification=verification,
            executor=executor,
            planner=planner,
            events=events,
            presence=presence_service,
            workspace_root=workspace_root,
            data_dir=settings.data_dir,
            memory=memory_store,
            workflow_check=workflow_store.check_step,
        )
        # Phase 3: voice worker is spawned lazily on first voice command.
        voice_profile_repository = VoiceProfileRepository(db)
        voice_profiles = VoiceProfileService(
            data_dir=settings.data_dir,
            repository=voice_profile_repository,
            events=events,
        )
        voice_sessions = VoiceSessionRepository(db)
        voice_settings = VoiceSettingsRepository(db)
        voice_service = VoiceService(
            settings=settings,
            events=events,
            repository=repository,
            presence=presence_service,
            profiles=voice_profiles,
            sessions=voice_sessions,
            settings_repo=voice_settings,
        )
        turns = TurnService(
            settings=settings,
            repository=repository,
            events=events,
            provider=provider,
            structured=structured,
            personality=personality,
            presence=presence_service,
            orchestrator=orchestrator,
            memory=memory_store,
            voice=voice_service,
            editor=EditorService(
                db, VSCodeBridge(windows), structured, workspace_root,
                settings.data_dir, tasks_repository, windows_adapters.applications,
            ),
        )
        voice_service.attach_turns(turns)
        app.state.services = Services(
            settings=settings,
            db=db,
            events=events,
            repository=repository,
            provider=provider,
            structured=structured,
            personality=personality,
            presence=presence_service,
            turns=turns,
            tasks=tasks_repository,
            skills=skills,
            security=security,
            audit=audit,
            perception=perception,
            windows=windows,
            verification=verification,
            executor=executor,
            planner=planner,
            orchestrator=orchestrator,
            voice_profiles=voice_profiles,
            voice_profile_repository=voice_profile_repository,
            voice_sessions=voice_sessions,
            voice_settings=voice_settings,
            voice=voice_service,
            power=PowerCoordinator(provider, voice_service, turns, orchestrator),
            memory=memory_store,
            workflows=workflow_store,
        )
        # Phase 2: tasks interrupted by a crash/restart enter `recovering`.
        await orchestrator.recover_interrupted_tasks()
        # Phase 3: load persisted voice settings and index external profiles.
        await voice_service.load()
        await voice_service.profiles.refresh()
        try:
            yield
        finally:
            # Turns first so in-flight voice speech is cancelled while the
            # worker connection is still alive; then stop the worker.
            await turns.shutdown()
            await voice_service.shutdown()
            await orchestrator.shutdown()
            await presence_service.shutdown()
    finally:
        await provider.close()
        await db.close()


def create_app(settings: Settings | None = None) -> FastAPI:
    resolved_settings = settings or Settings()
    app = FastAPI(
        title="SORA Core API",
        description="Local, offline agent backend. Agent Intelligence & Safety Kernel.",
        version=__version__,
        lifespan=lifespan,
    )
    app.state.settings = resolved_settings

    app.add_middleware(
        CORSMiddleware,
        allow_origins=resolved_settings.cors_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type"],
    )

    @app.exception_handler(SoraError)
    async def handle_sora_error(_request: Request, exc: SoraError) -> JSONResponse:
        headers = {"WWW-Authenticate": "Bearer"} if exc.status_code == 401 else None
        return _error_response(
            exc.status_code,
            exc.code,
            exc.message,
            details=exc.details,
            retryable=exc.retryable,
            headers=headers,
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        return _error_response(
            422,
            "VALIDATION_ERROR",
            "The request did not pass validation.",
            details={"errors": _validation_errors(exc)},
            retryable=False,
        )

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_error(
        _request: Request, exc: StarletteHTTPException
    ) -> JSONResponse:
        if exc.status_code == 404:
            return _error_response(404, "NOT_FOUND", "Resource not found.")
        return _error_response(
            exc.status_code,
            "HTTP_ERROR",
            str(exc.detail) if exc.detail else "Request failed.",
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled error on %s %s", request.method, request.url.path, exc_info=exc)
        return _error_response(
            500,
            "INTERNAL_ERROR",
            "SORA hit an internal error.",
            retryable=True,
        )

    app.include_router(system.public_router, prefix="/api/v1")
    app.include_router(system.protected_router, prefix="/api/v1")
    app.include_router(conversations.router, prefix="/api/v1")
    app.include_router(presence.router, prefix="/api/v1")
    app.include_router(events.router, prefix="/api/v1")
    app.include_router(agent.router, prefix="/api/v1")
    app.include_router(memory.router, prefix="/api/v1")
    app.include_router(workflows.router, prefix="/api/v1")
    app.include_router(voice.router, prefix="/api/v1")

    return app
