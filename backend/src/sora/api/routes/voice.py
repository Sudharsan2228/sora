from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, Request
from pydantic import BaseModel, StrictBool

from sora.api.deps import get_services, require_auth
from sora.api.schemas import (
    VoiceDeviceSelectRequest,
    VoicePushToTalkRequest,
    VoiceSessionStartRequest,
)
from sora.core.errors import NotFoundError, SoraError
from sora.schemas import VoiceProfileOut, VoiceStatusOut
from sora.voice.profiles import VoiceProfileError

router = APIRouter(prefix="/voice", tags=["voice"], dependencies=[Depends(require_auth)])


class MicrophonePreference(BaseModel):
    allowed: StrictBool


@router.get("/microphone", response_model=MicrophonePreference)
async def microphone_preference(request: Request) -> MicrophonePreference:
    voice = get_services(request).voice
    return MicrophonePreference(allowed=voice.microphone_allowed)


@router.put("/microphone", response_model=MicrophonePreference)
async def set_microphone(request: Request, body: MicrophonePreference) -> MicrophonePreference:
    await get_services(request).voice.set_microphone_allowed(body.allowed)
    return body


def _profile_error(error: VoiceProfileError) -> SoraError:
    return SoraError(
        error.code,
        error.message,
        status_code=error.status_code,
        details={"profile_error": error.to_dict()},
    )


# --------------------------------------------------------------------------- #
# Status / worker
# --------------------------------------------------------------------------- #


@router.get("/status", response_model=VoiceStatusOut)
async def voice_status(request: Request) -> VoiceStatusOut:
    return await get_services(request).voice.snapshot()


@router.post("/ping")
async def voice_ping(request: Request) -> dict[str, Any]:
    return await get_services(request).voice.ping_worker()


@router.get("/metrics")
async def voice_metrics(request: Request) -> dict[str, Any]:
    return await get_services(request).voice.metrics()


# --------------------------------------------------------------------------- #
# Profiles (external JSON files + SQLite index)
# --------------------------------------------------------------------------- #


@router.get("/profiles", response_model=list[VoiceProfileOut])
async def list_voice_profiles(request: Request) -> list[VoiceProfileOut]:
    services = get_services(request)
    return await services.voice.refresh_profiles()


@router.get("/profiles/{profile_id}", response_model=VoiceProfileOut)
async def get_voice_profile(request: Request, profile_id: str) -> VoiceProfileOut:
    services = get_services(request)
    # Refresh from disk so the index never hides an externally edited file.
    await services.voice.refresh_profiles()
    profile = await services.voice.profiles.get(profile_id)
    if profile is None:
        raise NotFoundError("Voice profile not found.")
    return profile


@router.post("/profiles", response_model=VoiceProfileOut, status_code=201)
async def create_voice_profile(
    request: Request, body: dict[str, Any] = Body(...)
) -> VoiceProfileOut:
    services = get_services(request)
    try:
        return await services.voice.profiles.create(body)
    except VoiceProfileError as error:
        raise _profile_error(error) from error


@router.patch("/profiles/{profile_id}", response_model=VoiceProfileOut)
async def update_voice_profile(
    request: Request, profile_id: str, body: dict[str, Any] = Body(...)
) -> VoiceProfileOut:
    services = get_services(request)
    try:
        return await services.voice.profiles.update(profile_id, body)
    except VoiceProfileError as error:
        raise _profile_error(error) from error


@router.post("/profiles/{profile_id}/activate", response_model=VoiceProfileOut)
async def activate_voice_profile(request: Request, profile_id: str) -> VoiceProfileOut:
    services = get_services(request)
    try:
        return await services.voice.activate_profile(profile_id)
    except VoiceProfileError as error:
        raise _profile_error(error) from error


@router.post("/profiles/deactivate", response_model=VoiceStatusOut)
async def deactivate_voice_profile(request: Request) -> VoiceStatusOut:
    voice = get_services(request).voice
    await voice.deactivate_profile()
    return await voice.snapshot()


# --------------------------------------------------------------------------- #
# Audio devices
# --------------------------------------------------------------------------- #


@router.get("/devices")
async def list_voice_devices(request: Request) -> dict[str, Any]:
    return await get_services(request).voice.list_devices()


@router.post("/devices/select")
async def select_voice_devices(
    request: Request, body: VoiceDeviceSelectRequest
) -> dict[str, Any]:
    voice = get_services(request).voice
    fields = body.model_fields_set
    kwargs: dict[str, Any] = {}
    if "input" in fields:
        kwargs["input_device"] = body.input
    if "output" in fields:
        kwargs["output_device"] = body.output
    return await voice.select_devices(**kwargs)


# --------------------------------------------------------------------------- #
# Session / push-to-talk / barge-in / settings
# --------------------------------------------------------------------------- #


@router.post("/session/start", response_model=VoiceStatusOut)
async def start_voice_session(
    request: Request, body: VoiceSessionStartRequest | None = None
) -> VoiceStatusOut:
    options = body or VoiceSessionStartRequest()
    return await get_services(request).voice.start_session(
        conversation_id=options.conversation_id,
        activation=options.activation,
        ptt_active=options.activation == "push_to_talk",
    )


@router.post("/session/stop", response_model=VoiceStatusOut)
async def stop_voice_session(request: Request) -> VoiceStatusOut:
    return await get_services(request).voice.stop_session(reason="user")


@router.post("/push-to-talk", response_model=VoiceStatusOut)
async def voice_push_to_talk(
    request: Request, body: VoicePushToTalkRequest | None = None
) -> VoiceStatusOut:
    options = body or VoicePushToTalkRequest()
    return await get_services(request).voice.push_to_talk(conversation_id=options.conversation_id)


class OwnedVoiceSession(BaseModel):
    session_id: str


@router.post("/microphone/test")
async def test_microphone(request: Request) -> dict[str, Any]:
    return await get_services(request).voice.test_microphone()


@router.post("/settings/reset")
async def reset_voice_settings(request: Request) -> dict[str, Any]:
    from sora.voice.service import DEFAULT_VOICE_SETTINGS

    return await get_services(request).voice.update_settings(DEFAULT_VOICE_SETTINGS)


@router.post("/capture/finish", response_model=VoiceStatusOut)
async def finish_capture(request: Request, body: OwnedVoiceSession) -> VoiceStatusOut:
    return await get_services(request).voice.finish_capture(body.session_id)


@router.post("/processing/cancel")
async def cancel_processing(request: Request, body: OwnedVoiceSession) -> dict[str, bool]:
    return {"requested": await get_services(request).voice.cancel_processing(body.session_id)}


@router.post("/interrupt")
async def interrupt_voice_speech(request: Request) -> dict[str, Any]:
    """Barge-in / explicit stop: stops playback only, never running tasks."""

    return await get_services(request).voice.interrupt_speech(reason="user_stop")


@router.get("/settings")
async def get_voice_settings(request: Request) -> dict[str, Any]:
    voice = get_services(request).voice
    await voice.ensure_loaded()
    return voice.settings_snapshot()


@router.patch("/settings")
async def update_voice_settings(
    request: Request, body: dict[str, Any] = Body(...)
) -> dict[str, Any]:
    # The service performs strict validation itself so every rejected field
    # uses a stable ``VOICE_SETTING_*`` error code instead of a generic 422.
    if not body:
        raise SoraError(
            "VOICE_SETTING_EMPTY",
            "Provide at least one voice setting to change.",
            status_code=422,
        )
    return await get_services(request).voice.update_settings(body)
