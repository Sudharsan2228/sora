"""Core-side Voice orchestration.

Deterministic responsibilities live here, never in the language model:

- spawn/connect the Voice Worker and authenticate the loopback RPC;
- own the live session, profile activation and persisted voice settings;
- turn authoritative final transcripts into ordinary Core turns;
- stream finalized assistant text chunks to the worker (``speak`` /
  ``speak.finish``) tagged with a monotonically increasing turn epoch;
- react to barge-in (``interrupted``), speech errors and device failures;
- drive presence (``listening`` / ``speaking``) from real worker state.

Barge-in always stops speech, never a running automation task.
"""

from __future__ import annotations

import asyncio
import logging
import os
import secrets
import sys
import time
from collections import deque
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, Protocol

from sora.config import Settings
from sora.core.errors import NotFoundError, SoraError
from sora.core.events import EventBus
from sora.core.ids import new_id, utc_now
from sora.persistence.conversations import ConversationRepository
from sora.persistence.voice import (
    VoiceProfileRepository,
    VoiceSessionRepository,
    VoiceSettingsRepository,
)
from sora.presence.service import PresenceService
from sora.schemas import (
    VoiceCapabilitiesOut,
    VoiceErrorOut,
    VoiceLevelOut,
    VoiceProfileOut,
    VoiceSessionOut,
    VoiceSettingsOut,
    VoiceStatusOut,
    VoiceTranscriptOut,
    VoiceWakeWordOut,
)
from sora.voice.chunking import SpeechChunker
from sora.voice.profiles import VoiceProfileError, VoiceProfileService
from sora.voice.worker_client import (
    CMD_CAPTURE_FINISH,
    CMD_CONFIG_UPDATE,
    CMD_DEVICES_LIST,
    CMD_DEVICES_SELECT,
    CMD_METRICS_SNAPSHOT,
    CMD_PING,
    CMD_PROFILE_ACTIVATE,
    CMD_PROFILE_VALIDATE,
    CMD_SESSION_START,
    CMD_SESSION_STOP,
    CMD_SHUTDOWN,
    CMD_SPEAK,
    CMD_SPEAK_FINISH,
    CMD_SPEECH_CANCEL,
    EVT_AUDIO_LEVEL,
    EVT_DEVICE_ERROR,
    EVT_INTERRUPTED,
    EVT_SPEECH_ENDED,
    EVT_SPEECH_ERROR,
    EVT_SPEECH_STARTED,
    EVT_STATE_CHANGED,
    EVT_TRANSCRIPT_ERROR,
    EVT_TRANSCRIPT_FINAL,
    EVT_TRANSCRIPT_PARTIAL,
    VoiceWorkerClient,
    VoiceWorkerError,
)

logger = logging.getLogger(__name__)

DEFAULT_VOICE_SETTINGS: dict[str, Any] = {
    "input_device": None,
    "output_device": None,
    "echo_mode": "headset",
    "barge_in_enabled": True,
    "output_volume": 1.0,
    "wake_word_enabled": False,
    "push_to_talk_enabled": True,
    "partial_transcripts": True,
    "endpoint_silence_ms": 1000,
    "vad_threshold": 0.65,
    "noise_suppression": True,
    "interruption_sensitivity": 0.65,
    "pause_tolerance_ms": 1000,
    "language": "en",
    "speed": 1.0,
}

_WORKER_SETTING_KEYS = (
    "input_device",
    "output_device",
    "echo_mode",
    "barge_in_enabled",
    "output_volume",
    "partial_transcripts",
    "endpoint_silence_ms",
    "vad_threshold",
    "noise_suppression",
    "interruption_sensitivity",
    "pause_tolerance_ms",
)

_LEVEL_PUBLISH_INTERVAL = 0.1

# Voice presence must never hide an automation task that is actively running
# or waiting for an approval decision. Speech still plays; the island just
# keeps showing the more important task state.
_PROTECTED_PRESENCE = frozenset({"executing", "approval_required"})


class WorkerLike(Protocol):
    version: str | None
    capabilities: dict[str, Any] | None

    @property
    def connected(self) -> bool: ...

    async def connect(self) -> None: ...

    async def request(
        self, command: str, payload: dict[str, Any] | None = None, *, timeout: float | None = None
    ) -> dict[str, Any]: ...

    async def close(self, *, graceful: bool = True) -> None: ...


WorkerFactory = Callable[
    [Callable[[str, dict[str, Any]], Awaitable[None]], Callable[[], Awaitable[None]]], WorkerLike
]


def validate_voice_settings_changes(current: dict[str, Any], changes: dict[str, Any]) -> dict[str, Any]:
    """Validate a settings patch without partially applying it."""

    if not isinstance(changes, dict):
        raise SoraError("VOICE_SETTING_INVALID", "Voice settings payload must be an object.", status_code=422)
    unknown = sorted(set(changes) - set(DEFAULT_VOICE_SETTINGS))
    if unknown:
        raise SoraError(
            "VOICE_SETTING_UNKNOWN",
            f"Unknown voice setting(s): {', '.join(unknown)}.",
            status_code=422,
            details={"unknown": unknown},
        )
    updated = dict(current)
    for key, value in changes.items():
        if key == "echo_mode":
            if value not in ("headset", "speaker"):
                raise SoraError("VOICE_SETTING_INVALID", "echo_mode must be 'headset' or 'speaker'.", status_code=422)
        elif key in ("barge_in_enabled", "wake_word_enabled", "push_to_talk_enabled", "partial_transcripts"):
            if not isinstance(value, bool):
                raise SoraError("VOICE_SETTING_INVALID", f"'{key}' must be a boolean.", status_code=422)
        elif key == "output_volume":
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0.0 <= float(value) <= 1.5:
                raise SoraError("VOICE_SETTING_INVALID", "output_volume must be between 0 and 1.5.", status_code=422)
            value = float(value)
        elif key == "speed":
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0.5 <= float(value) <= 2.0:
                raise SoraError("VOICE_SETTING_INVALID", "speed must be between 0.5 and 2.0.", status_code=422)
            value = float(value)
        elif key == "vad_threshold":
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0.05 <= float(value) <= 0.99:
                raise SoraError("VOICE_SETTING_INVALID", "vad_threshold must be between 0.05 and 0.99.", status_code=422)
            value = float(value)
        elif key == "endpoint_silence_ms":
            if isinstance(value, bool) or not isinstance(value, int) or not 100 <= value <= 5000:
                raise SoraError("VOICE_SETTING_INVALID", "endpoint_silence_ms must be an integer between 100 and 5000.", status_code=422)
        elif key == "pause_tolerance_ms":
            if isinstance(value, bool) or not isinstance(value, int) or not 500 <= value <= 3000:
                raise SoraError("VOICE_SETTING_INVALID", "pause_tolerance_ms must be an integer between 500 and 3000.", status_code=422)
        elif key == "interruption_sensitivity":
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0.05 <= float(value) <= 0.99:
                raise SoraError("VOICE_SETTING_INVALID", "interruption_sensitivity must be between 0.05 and 0.99.", status_code=422)
            value = float(value)
        elif key == "noise_suppression":
            if not isinstance(value, bool):
                raise SoraError("VOICE_SETTING_INVALID", "noise_suppression must be a boolean.", status_code=422)
        elif key == "language":
            if value not in ("en",):
                raise SoraError("VOICE_SETTING_INVALID", "Only language 'en' is supported by the configured voice engine.", status_code=422)
        elif key in ("input_device", "output_device"):
            if value is not None and (isinstance(value, bool) or not isinstance(value, (int, str))):
                raise SoraError("VOICE_SETTING_INVALID", f"'{key}' must be a device index, device name or null.", status_code=422)
        updated[key] = value
    return updated


class VoiceTurn:
    """Per-turn speech pipeline handle used by :class:`TurnService`.

    Assistant text deltas are chunked deterministically and sent as ``speak``
    RPCs for this turn's epoch. Once the epoch is interrupted or superseded,
    further text is never sent to TTS while the text turn itself continues.
    """

    def __init__(self, service: "VoiceService", *, turn_id: str, conversation_id: str, epoch: int) -> None:
        self.service = service
        self.turn_id = turn_id
        self.conversation_id = conversation_id
        self.epoch = epoch
        self.mode: str | None = None
        self.profile_id: str | None = None
        self.chunks_sent = 0
        self.interrupted = False
        self.interrupted_reason: str | None = None
        self.finished = False
        self.speech_disabled = False
        self.speech_ended = False
        self.chunker = service.new_chunker()
        self._reported: set[str] = set()

    @property
    def active(self) -> bool:
        return not self.finished and not self.interrupted and not self.speech_disabled

    @property
    def spoken_pending(self) -> bool:
        """True when queued speech has not yet been interrupted or failed."""

        return self.chunks_sent > 0 and not self.interrupted and not self.speech_disabled

    def mark_interrupted(self, reason: str = "interrupted") -> None:
        if self.interrupted:
            return
        self.interrupted = True
        self.interrupted_reason = reason

    async def feed(self, delta: str) -> None:
        if self.finished or not self.active:
            return
        for chunk in self.chunker.feed(delta):
            await self._speak(chunk)

    async def speak_text(self, text: str) -> None:
        await self.feed(text)

    async def finish(self) -> None:
        if self.finished:
            return
        if self.active:
            for chunk in self.chunker.flush():
                await self._speak(chunk)
        self.finished = True
        if (
            self.chunks_sent > 0
            and not self.interrupted
            and not self.speech_disabled
            and self.epoch == self.service.epoch
        ):
            try:
                await self.service.worker_request(CMD_SPEAK_FINISH, {"epoch": self.epoch})
            except VoiceWorkerError as error:
                await self.service._record_error(error.code, error.message, source="worker", turn_id=self.turn_id)
        await self.service._on_voice_turn_finished(self)

    async def abort(self, reason: str = "turn_failed") -> None:
        """The turn failed or was cancelled; stop any queued speech for it."""

        if self.finished:
            return
        self.finished = True
        if self.chunks_sent > 0 and not self.interrupted:
            self.mark_interrupted(reason)
            self.service._interrupted_epochs.add(self.epoch)
            await self.service.cancel_epoch(self.epoch, reason)
        await self.service._on_voice_turn_finished(self, failed=True)

    async def _speak(self, chunk: str) -> None:
        if self.finished or not self.active:
            return
        if self.epoch != self.service.epoch or self.epoch in self.service._interrupted_epochs:
            self.mark_interrupted("superseded")
            return
        await self.service._speak_chunk(self, chunk)

    def delivery(self) -> dict[str, Any]:
        return {
            "voice_profile_id": self.profile_id,
            "spoken": bool(self.chunks_sent > 0 and not self.interrupted and not self.speech_disabled),
            "interrupted": self.interrupted,
            "interrupted_reason": self.interrupted_reason,
            "voice_epoch": self.epoch,
            "chunks_spoken": self.chunks_sent,
        }


class VoiceService:
    def __init__(
        self,
        *,
        settings: Settings,
        events: EventBus,
        repository: ConversationRepository,
        presence: PresenceService,
        profiles: VoiceProfileService,
        sessions: VoiceSessionRepository,
        settings_repo: VoiceSettingsRepository,
        worker_factory: WorkerFactory | None = None,
        profile_repository: VoiceProfileRepository | None = None,
    ) -> None:
        self.settings = settings
        self.events = events
        self.repository = repository
        self.presence = presence
        self.profiles = profiles
        self.sessions = sessions
        self.settings_repo = settings_repo
        self._worker_factory = worker_factory or self._default_worker_factory

        self._worker: WorkerLike | None = None
        self._worker_last_error: dict[str, Any] | None = None
        self._closing = False
        self._shutting_down = False
        self._lock = asyncio.Lock()
        self.power_suspended = False
        self.microphone_allowed = True
        self._transcript_lock = asyncio.Lock()

        self._voice_settings: dict[str, Any] = dict(DEFAULT_VOICE_SETTINGS)
        self._settings_loaded = False

        self._session_active = False
        self._session_id: str | None = None
        self._session_started_at: str | None = None
        self._session_activation = "manual"
        self._ptt_active = False
        self._conversation_id: str | None = None
        self._turns_service: Any | None = None

        self._worker_state = "idle"
        self._epoch = 0
        self._speaking_epoch: int | None = None
        self._interrupted_epochs: set[int] = set()
        self._turns: dict[str, VoiceTurn] = {}
        self._turn_order: deque[str] = deque()
        self._active_turn_id: str | None = None
        self._transcribing_id: str | None = None
        self._discard_transcript: str | None = None
        self._processed_utterances: deque[str] = deque(maxlen=200)
        self._processed_set: set[str] = set()

        self._partial_text = ""
        self._last_transcript: VoiceTranscriptOut | None = None
        self._audio_level = VoiceLevelOut()
        self._last_level_publish = 0.0
        self._last_error: VoiceErrorOut | None = None
        self._ui_interrupted = False
        self._ui_error = False
        self._background: set[asyncio.Task[Any]] = set()

    # ------------------------------------------------------------------ #
    # Wiring / lifecycle
    # ------------------------------------------------------------------ #

    def set_worker_factory(self, factory: WorkerFactory) -> None:
        """Replace the worker factory (dependency injection for tests)."""

        self._worker_factory = factory

    def attach_turns(self, turns: Any) -> None:
        self._turns_service = turns

    @property
    def epoch(self) -> int:
        return self._epoch

    @property
    def session_active(self) -> bool:
        return self._session_active

    @property
    def conversation_id(self) -> str | None:
        return self._conversation_id

    @property
    def worker(self) -> WorkerLike | None:
        return self._worker

    def _voice_root(self) -> Path:
        # backend/src/sora/voice/service.py -> four parents to the repository root
        return Path(__file__).resolve().parents[4]

    def _resolve_worker_command(self) -> tuple[list[str], dict[str, str]]:
        if self.settings.voice_worker_command:
            return list(self.settings.voice_worker_command), {}
        root = self._voice_root()
        source_dir = self.settings.voice_source_dir or (root / "voice" / "src")
        python = self.settings.voice_python
        if python is None:
            candidate = root / "voice" / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
            python = candidate
        command = [str(python), "-m", "sora_voice.worker", "--host", "127.0.0.1", "--port", "0"]
        env = {
            "PYTHONPATH": str(source_dir) + (os.pathsep + os.environ["PYTHONPATH"] if os.environ.get("PYTHONPATH") else ""),
            "SORA_DATA_DIR": str(self.settings.data_dir),
        }
        return command, env

    def runtime_configured(self) -> bool:
        import shutil

        command, _ = self._resolve_worker_command()
        executable = Path(command[0])
        if not (executable.is_file() or shutil.which(command[0])):
            return False
        if self.settings.voice_worker_command:
            return True
        source = self.settings.voice_source_dir or (self._voice_root() / "voice" / "src")
        return (source / "sora_voice" / "worker.py").is_file()

    def _default_worker_factory(
        self,
        on_event: Callable[[str, dict[str, Any]], Awaitable[None]],
        on_disconnect: Callable[[], Awaitable[None]],
    ) -> WorkerLike:
        command, extra_env = self._resolve_worker_command()
        token = secrets.token_urlsafe(32)
        return VoiceWorkerClient(
            token,
            command=command,
            env=extra_env,
            cwd=str(self.settings.data_dir),
            ready_timeout=self.settings.voice_worker_start_timeout_seconds,
            request_timeout=self.settings.voice_worker_request_timeout_seconds,
            on_event=on_event,
            on_disconnect=on_disconnect,
        )

    def new_chunker(self) -> SpeechChunker:
        return SpeechChunker(
            max_chars=self.settings.voice_chunk_max_chars,
            min_chars=self.settings.voice_chunk_min_chars,
        )

    async def load(self) -> None:
        if not self._settings_loaded:
            stored = await self.settings_repo.load()
            self.microphone_allowed = stored.get("microphone_allowed") is not False
            for key, value in stored.items():
                if key in DEFAULT_VOICE_SETTINGS:
                    self._voice_settings[key] = value
            self._settings_loaded = True

    async def ensure_loaded(self) -> None:
        await self.load()

    async def shutdown(self) -> None:
        self._shutting_down = True
        self._closing = True
        try:
            await self._stop_session_locked(reason="shutdown", presence_settle=False)
        except Exception:
            logger.debug("voice session stop during shutdown failed", exc_info=True)
        worker, self._worker = self._worker, None
        if worker is not None:
            try:
                await worker.close(graceful=True)
            except Exception:
                logger.debug("voice worker close failed", exc_info=True)
        for task in list(self._background):
            if not task.done():
                task.cancel()
        if self._background:
            await asyncio.gather(*list(self._background), return_exceptions=True)
        self._background.clear()

    @property
    def session_active(self) -> bool:
        return self._session_active

    async def suspend_for_power(self) -> None:
        self.power_suspended = True
        async with self._lock:
            await self._close_voice_locked("power_suspended")

    async def release_idle_worker(self) -> None:
        async with self._lock:
            if not self._session_active and not self._speaking_epoch:
                await self._close_voice_locked("light_sleep")

    async def set_microphone_allowed(self, allowed: bool) -> None:
        await self.ensure_loaded()
        async with self._lock:
            await self.settings_repo.save("microphone_allowed", allowed)
            self.microphone_allowed = allowed
            if not allowed:
                await self._close_voice_locked("microphone_disabled")

    async def _close_voice_locked(self, reason: str) -> None:
        await self._stop_session_locked(reason=reason, presence_settle=False)
        if self._worker is not None:
            self._closing = True
            await self._worker.close(graceful=True)
            self._worker = None

    def _spawn_background(self, coro: Awaitable[Any], name: str) -> None:
        task = asyncio.create_task(coro, name=name)
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    # ------------------------------------------------------------------ #
    # Settings
    # ------------------------------------------------------------------ #

    def settings_snapshot(self) -> dict[str, Any]:
        return {key: self._voice_settings.get(key, default) for key, default in DEFAULT_VOICE_SETTINGS.items()}

    async def update_settings(self, changes: dict[str, Any]) -> dict[str, Any]:
        await self.ensure_loaded()
        async with self._lock:
            updated = validate_voice_settings_changes(self._voice_settings, changes)
            changed = [key for key in changes if updated.get(key) != self._voice_settings.get(key)]
            self._voice_settings = updated
            for key in changed:
                await self.settings_repo.save(key, updated[key])
        applied_to_worker = False
        if changed and self.settings.voice_enabled and self._worker is not None and self._worker.connected:
            payload = self._worker_settings_payload(updated)
            try:
                await self._worker.request(CMD_CONFIG_UPDATE, {"changes": payload})
                applied_to_worker = True
            except VoiceWorkerError as error:
                await self._record_error(error.code, error.message, source="worker", retryable=error.retryable)
        if changed:
            await self._publish("voice.settings_updated", {"changed": changed, "settings": self.settings_snapshot()})
        return {"changed": changed, "applied_to_worker": applied_to_worker, "settings": self.settings_snapshot()}

    def _worker_settings_payload(self, settings: dict[str, Any]) -> dict[str, Any]:
        payload = {key: settings[key] for key in _WORKER_SETTING_KEYS}
        threshold = float(settings["vad_threshold"])
        payload["neg_threshold"] = round(min(0.35, threshold * 0.54), 3)
        payload["min_speech_ms"] = 300
        payload["confirm_ms"] = 300
        payload["preroll_ms"] = 300
        return payload

    async def _apply_worker_settings_locked(self, worker: WorkerLike) -> None:
        payload = self._worker_settings_payload(self._voice_settings)
        try:
            response = await worker.request(CMD_CONFIG_UPDATE, {"changes": payload})
            if isinstance(response, dict) and response.get("changed"):
                logger.debug("applied voice settings to worker: %s", response.get("changed"))
        except VoiceWorkerError as error:
            logger.warning("could not apply voice settings to worker: %s", error.message)

    # ------------------------------------------------------------------ #
    # Worker commands / events plumbing
    # ------------------------------------------------------------------ #

    async def worker_request(
        self, command: str, payload: dict[str, Any] | None = None, *, timeout: float | None = None
    ) -> dict[str, Any]:
        worker = self._worker
        if worker is None or not worker.connected:
            raise VoiceWorkerError("VOICE_WORKER_UNAVAILABLE", "The Voice Worker is not connected.", retryable=True)
        return await worker.request(command, payload, timeout=timeout)

    async def _publish(
        self,
        event_type: str,
        payload: dict[str, Any],
        *,
        conversation_id: str | None = None,
        turn_id: str | None = None,
    ) -> None:
        try:
            await self.events.publish(
                event_type,
                payload,
                conversation_id=conversation_id if conversation_id is not None else self._conversation_id,
                turn_id=turn_id,
            )
        except Exception:
            logger.exception("Could not publish %s event", event_type)

    async def _record_error(
        self,
        code: str,
        message: str,
        *,
        source: str = "worker",
        retryable: bool = False,
        turn_id: str | None = None,
        conversation_id: str | None = None,
    ) -> None:
        error = VoiceErrorOut(code=code, message=message, source=source, retryable=retryable)
        self._last_error = error
        try:
            await self._publish(
                "voice.error",
                error.model_dump(mode="json"),
                turn_id=turn_id,
                conversation_id=conversation_id,
            )
        except Exception:
            logger.exception("Could not publish voice.error")

    async def _ensure_worker_locked(self) -> WorkerLike:
        if self.power_suspended:
            raise SoraError("VOICE_SUSPENDED", "Wake SORA before using voice.", status_code=409)
        if self._worker is not None and self._worker.connected:
            return self._worker
        old = self._worker
        if old is not None:
            try:
                await old.close(graceful=False)
            except Exception:
                logger.debug("closing stale voice worker failed", exc_info=True)
            self._worker = None
        self._closing = False
        try:
            worker = self._worker_factory(self._handle_worker_event, self._handle_worker_disconnect)
            await worker.connect()
        except VoiceWorkerError as error:
            await self._record_error(error.code, error.message, source="worker", retryable=error.retryable)
            self._worker_last_error = {"code": error.code, "message": error.message}
            raise SoraError(
                "VOICE_WORKER_UNAVAILABLE",
                f"The SORA Voice Worker could not be started: {error.message}",
                status_code=503,
                details={"worker_code": error.code},
                retryable=True,
            ) from error
        except Exception as error:
            await self._record_error("VOICE_WORKER_UNAVAILABLE", str(error), source="worker", retryable=True)
            self._worker_last_error = {"code": "VOICE_WORKER_UNAVAILABLE", "message": str(error)}
            raise SoraError(
                "VOICE_WORKER_UNAVAILABLE",
                f"The SORA Voice Worker could not be started: {error}",
                status_code=503,
                retryable=True,
            ) from error
        self._worker = worker
        self._worker_last_error = None
        self._last_error = None
        await self._apply_worker_settings_locked(worker)
        record = await self.profiles.active_record()
        if record is not None:
            try:
                raw = self.profiles.validate_record(record)
            except VoiceProfileError as error:
                await self._discard_failed_worker(worker, error.code, error.message, source="profile")
                raise SoraError(
                    "VOICE_PROFILE_ACTIVATION_FAILED",
                    error.message,
                    status_code=409,
                    details={"profile_error": error.to_dict()},
                ) from error
            try:
                await worker.request(CMD_PROFILE_ACTIVATE, {"profile": raw})
            except VoiceWorkerError as error:
                await self._discard_failed_worker(worker, error.code, error.message, source="worker")
                raise SoraError(
                    "VOICE_PROFILE_ACTIVATION_FAILED",
                    error.message,
                    status_code=409,
                    details={"worker_error": error.to_dict()},
                ) from error
        return worker

    async def _discard_failed_worker(
        self, worker: WorkerLike, code: str, message: str, *, source: str
    ) -> None:
        self._worker = None
        self._worker_last_error = {"code": code, "message": message}
        await self._record_error(code, message, source=source)
        try:
            await worker.close(graceful=False)
        except Exception:
            logger.debug("closing worker after failed activation failed", exc_info=True)

    # ------------------------------------------------------------------ #
    # Profiles / devices
    # ------------------------------------------------------------------ #

    async def activate_profile(self, profile_id: str) -> VoiceProfileOut:
        if not self.settings.voice_enabled:
            raise SoraError("VOICE_DISABLED", "Voice is disabled in this SORA configuration.", status_code=409)
        record = await self.profiles.repository.get(profile_id)
        if record is None:
            raise NotFoundError("Voice profile not found.")
        try:
            raw = self.profiles.validate_record(record)
        except VoiceProfileError as error:
            raise SoraError(error.code, error.message, status_code=error.status_code) from error
        async with self._lock:
            worker = await self._ensure_worker_locked()
            try:
                await worker.request(CMD_PROFILE_VALIDATE, {"profile": raw})
                await worker.request(CMD_PROFILE_ACTIVATE, {"profile": raw})
            except VoiceWorkerError as error:
                await self._record_error(error.code, error.message, source="worker")
                raise SoraError(
                    "VOICE_PROFILE_ACTIVATION_FAILED",
                    f"The Voice Worker rejected the profile: {error.message}",
                    status_code=409,
                    details={"worker_error": error.to_dict()},
                ) from error
        return await self.profiles.activate(profile_id)

    async def deactivate_profile(self) -> None:
        await self.profiles.deactivate()
        await self._publish("voice.profile_deactivated", {})

    async def list_devices(self) -> dict[str, Any]:
        if not self.settings.voice_enabled:
            raise SoraError("VOICE_DISABLED", "Voice is disabled in this SORA configuration.", status_code=409)
        async with self._lock:
            worker = await self._ensure_worker_locked()
            try:
                listed = await worker.request(CMD_DEVICES_LIST, {})
            except VoiceWorkerError as error:
                await self._record_error(error.code, error.message, source="worker")
                raise SoraError("VOICE_DEVICE_LIST_FAILED", error.message, status_code=503, details={"worker_code": error.code}) from error
        result = dict(listed or {})
        result["selected_input"] = self._voice_settings["input_device"]
        result["selected_output"] = self._voice_settings["output_device"]
        result["settings"] = self.settings_snapshot()
        return result

    async def select_devices(self, *, input_device: Any = ..., output_device: Any = ...) -> dict[str, Any]:
        changes: dict[str, Any] = {}
        if input_device is not ...:
            changes["input_device"] = input_device
        if output_device is not ...:
            changes["output_device"] = output_device
        if not changes:
            raise SoraError("VOICE_DEVICE_SELECT_EMPTY", "Provide input and/or output (device index, name or null).", status_code=422)
        old = dict(self._voice_settings)
        updated = validate_voice_settings_changes(old, changes)
        await self.update_settings(changes)
        applied = False
        if self._worker is not None and self._worker.connected:
            payload: dict[str, Any] = {}
            if "input_device" in changes:
                payload["input"] = updated["input_device"]
            if "output_device" in changes:
                payload["output"] = updated["output_device"]
            try:
                await self._worker.request(CMD_DEVICES_SELECT, payload)
                applied = True
            except VoiceWorkerError as error:
                await self._record_error(error.code, error.message, source="worker")
        return {
            "selected_input": updated["input_device"],
            "selected_output": updated["output_device"],
            "changed": list(changes),
            "applied_to_worker": applied,
            "applies_to": "next_session",
            "settings": self.settings_snapshot(),
        }

    async def metrics(self) -> dict[str, Any]:
        worker = self._worker
        connected = bool(worker is not None and worker.connected)
        worker_metrics: dict[str, Any] | None = None
        error: dict[str, Any] | None = None
        if worker is not None and connected:
            try:
                worker_metrics = dict(await worker.request(CMD_METRICS_SNAPSHOT, {}))
            except VoiceWorkerError as exc:
                await self._record_error(exc.code, exc.message, source="worker")
                error = exc.to_dict()
                connected = bool(worker.connected)
        return {
            "connected": connected,
            "worker": worker_metrics,
            "error": error,
            "core": {
                "enabled": bool(self.settings.voice_enabled),
                "session_active": self._session_active,
                "epoch": self._epoch,
                "bridge_turns": len([t for t in self._turns.values() if not t.finished]),
                "interrupted_epochs": len(self._interrupted_epochs),
                "last_error": self._last_error.model_dump(mode="json") if self._last_error else None,
            },
        }

    # ------------------------------------------------------------------ #
    # Sessions
    # ------------------------------------------------------------------ #

    async def start_session(
        self,
        *,
        conversation_id: str | None = None,
        activation: str = "manual",
        ptt_active: bool = False,
    ) -> VoiceStatusOut:
        await self.ensure_loaded()
        if not self.settings.voice_enabled:
            raise SoraError("VOICE_DISABLED", "Voice is disabled in this SORA configuration.", status_code=409)
        async with self._lock:
            if not self.microphone_allowed:
                raise SoraError("MICROPHONE_DISABLED", "The microphone is disabled in SORA.", status_code=409)
            if self.power_suspended:
                raise SoraError("VOICE_SUSPENDED", "Wake SORA before using voice.", status_code=409)
            if self._session_active:
                return await self.snapshot()
            if conversation_id is not None:
                summary = await self.repository.get_summary(conversation_id)
                if summary is None:
                    raise NotFoundError("Conversation not found.")
                self._conversation_id = conversation_id
            worker = await self._ensure_worker_locked()
            try:
                await worker.request(
                    CMD_SESSION_START,
                    {},
                    timeout=max(self.settings.voice_worker_request_timeout_seconds, 60.0),
                )
            except VoiceWorkerError as error:
                await self._record_error(error.code, error.message, source="worker", retryable=error.retryable)
                status = 409 if error.code == "VOICE_WORKER_CLOSED" else 503
                raise SoraError(
                    error.code if error.code.startswith("VOICE_") else "VOICE_SESSION_START_FAILED",
                    f"The voice session could not start: {error.message}",
                    status_code=status,
                    details={"worker_code": error.code},
                    retryable=error.retryable,
                ) from error
            now = utc_now()
            session_id = new_id("vsn")
            profile_record = await self.profiles.active_record()
            record = await self.sessions.create(
                session_id,
                conversation_id=self._conversation_id,
                profile_id=profile_record.id if profile_record else None,
                activation=activation,
                ptt_active=ptt_active,
            )
            self._session_active = True
            self._session_id = session_id
            self._session_started_at = record.started_at or now
            self._session_activation = activation
            self._ptt_active = ptt_active
            self._worker_state = "listening"
            self._ui_interrupted = False
            self._ui_error = False
            self._last_error = None
            await self._publish("voice.session_started", {
                "session_id": session_id,
                "conversation_id": self._conversation_id,
                "activation": activation,
                "profile_id": profile_record.id if profile_record else None,
            })
            await self._presence_listening({"reason": "session_started"})
            return await self.snapshot()

    async def stop_session(self, *, reason: str = "user") -> VoiceStatusOut:
        async with self._lock:
            await self._stop_session_locked(reason=reason, presence_settle=True)
            return await self.snapshot()

    async def _stop_session_locked(self, *, reason: str, presence_settle: bool) -> None:
        if not self._session_active and self._worker_state == "idle":
            return
        worker = self._worker
        if worker is not None and worker.connected:
            try:
                await worker.request(CMD_SESSION_STOP, {})
            except VoiceWorkerError as error:
                logger.debug("worker session.stop failed: %s", error.message)
        self._session_active = False
        self._ptt_active = False
        self._worker_state = "idle"
        self._speaking_epoch = None
        self._ui_interrupted = False
        for turn in self._turns.values():
            if not turn.finished:
                turn.mark_interrupted("session_stopped")
        self._active_turn_id = None
        session_id, self._session_id = self._session_id, None
        self._transcribing_id = self._discard_transcript = None
        self._session_started_at = None
        if session_id is not None:
            try:
                await self.sessions.end(session_id, "ended" if reason in ("user", "shutdown") else reason)
            except Exception:
                logger.debug("could not persist voice session end", exc_info=True)
        if not self._shutting_down:
            await self._publish("voice.session_stopped", {"reason": reason, "conversation_id": self._conversation_id})
            active_turn = any(not turn.finished for turn in self._turns.values())
            if presence_settle and reason == "user" and not active_turn:
                try:
                    await self.presence.show_result("completed", detail={"voice": True, "reason": "session_stopped"})
                except Exception:
                    logger.debug("presence update on session stop failed", exc_info=True)

    async def push_to_talk(self, *, conversation_id: str | None = None) -> VoiceStatusOut:
        if not self.settings.voice_enabled:
            raise SoraError("VOICE_DISABLED", "Voice is disabled in this SORA configuration.", status_code=409)
        if self._session_active:
            return await self.stop_session(reason="user")
        return await self.start_session(conversation_id=conversation_id, activation="push_to_talk", ptt_active=True)

    async def test_microphone(self) -> dict[str, Any]:
        await self.ensure_loaded()
        async with self._lock:
            if not self.microphone_allowed or self.power_suspended:
                raise SoraError("MICROPHONE_DISABLED", "Enable the microphone and wake SORA before testing.", status_code=409)
            if self._session_active:
                raise SoraError("VOICE_SESSION_ACTIVE", "Stop the conversation microphone before testing.", status_code=409)
            worker = await self._ensure_worker_locked()
            try:
                await worker.request(CMD_SESSION_START, {"microphone_test": True})
                await asyncio.sleep(5)
                result = await worker.request(CMD_METRICS_SNAPSHOT, {})
                return result["microphone_test"]
            except (VoiceWorkerError, KeyError) as error:
                raise SoraError("VOICE_MIC_TEST_FAILED", f"The microphone test failed: {error}", status_code=503) from error
            finally:
                try:
                    await worker.request(CMD_SESSION_STOP, {})
                except VoiceWorkerError:
                    logger.warning("Could not confirm that the microphone test stopped")

    async def finish_capture(self, session_id: str) -> VoiceStatusOut:
        async with self._lock:
            if self._session_active and self._session_id == session_id and self._derive_state() in ("listening", "interrupted"):
                try:
                    result = await self.worker_request(CMD_CAPTURE_FINISH, {})
                except VoiceWorkerError as error:
                    raise SoraError(error.code, error.message, status_code=503) from error
                if result.get("result") == "stopped":
                    await self._stop_session_locked(reason="user", presence_settle=True)
                elif result.get("result") == "submitted":
                    self._worker_state = "transcribing"
                    self._ui_interrupted = False
            return await self.snapshot()

    async def cancel_processing(self, session_id: str) -> bool:
        if not self._session_active or session_id != self._session_id:
            return False
        if self._worker_state == "transcribing" and self._transcribing_id is not None:
            self._discard_transcript = self._transcribing_id
            return True
        if self._active_turn_id and self._turns_service is not None:
            return await self._turns_service.request_cancel(self._active_turn_id)
        return False

    async def interrupt_speech(self, *, reason: str = "user_stop") -> dict[str, Any]:
        """Stop current speech immediately. Running tasks keep running."""

        turn = self._turns.get(self._active_turn_id) if self._active_turn_id else None
        if turn is None or not turn.active:
            # Speech might still be playing after its turn finished.
            epoch = self._speaking_epoch
            turn_id = next((t.turn_id for t in self._turns.values() if t.epoch == epoch), None) if epoch is not None else None
        else:
            epoch = turn.epoch
            turn_id = turn.turn_id
        if epoch is None:
            return {"interrupted": False, "reason": "nothing_playing"}
        self._interrupted_epochs.add(epoch)
        self._ui_interrupted = True
        self._speaking_epoch = None
        self._worker_state = "listening" if self._session_active else "idle"
        target = self._turns.get(turn_id) if turn_id else None
        if target is not None:
            target.mark_interrupted(reason)
        if self._active_turn_id == turn_id:
            self._active_turn_id = None
        await self.cancel_epoch(epoch, reason)
        payload = {"turn_id": turn_id, "epoch": epoch, "utterance_id": None, "reason": reason, "conversation_id": self._conversation_id}
        await self._publish("voice.interrupted", payload, turn_id=turn_id)
        await self._publish("voice.state_changed", {"state": "listening", "previous": "speaking", "detail": {"reason": reason}})
        if self._session_active:
            await self._presence_listening({"reason": reason})
        return {"interrupted": True, "epoch": epoch, "turn_id": turn_id, "reason": reason}

    async def cancel_epoch(self, epoch: int, reason: str) -> None:
        self._interrupted_epochs.add(epoch)
        worker = self._worker
        if worker is None or not worker.connected:
            return
        try:
            await worker.request(CMD_SPEECH_CANCEL, {"epoch": epoch, "reason": reason})
        except VoiceWorkerError as error:
            logger.debug("speech.cancel failed for epoch %s: %s", epoch, error.message)

    async def ping_worker(self) -> dict[str, Any]:
        if not self.settings.voice_enabled:
            raise SoraError("VOICE_DISABLED", "Voice is disabled in this SORA configuration.", status_code=409)
        async with self._lock:
            worker = await self._ensure_worker_locked()
            try:
                return await worker.request(CMD_PING, {})
            except VoiceWorkerError as error:
                raise SoraError("VOICE_WORKER_UNAVAILABLE", error.message, status_code=503, retryable=True) from error

    # ------------------------------------------------------------------ #
    # Turn bridge (called by TurnService)
    # ------------------------------------------------------------------ #

    def turn_for(self, turn_id: str) -> VoiceTurn | None:
        return self._turns.get(turn_id)

    def _next_epoch(self) -> int:
        self._epoch += 1
        return self._epoch

    async def _on_voice_turn_finished(self, turn: VoiceTurn, *, failed: bool = False) -> None:
        if self._active_turn_id == turn.turn_id:
            self._active_turn_id = None
        cutoff = len(self._turn_order) - 60
        while cutoff > 0 and self._turn_order:
            oldest = self._turn_order.popleft()
            old = self._turns.get(oldest)
            if old is not None and old.finished:
                self._turns.pop(oldest, None)
            cutoff -= 1
        if failed:
            # TurnService owns the public error state for failed turns.
            return
        try:
            await self.presence.release_turn(turn_id=turn.turn_id)
        except Exception:
            logger.debug("could not release presence turn after voice turn", exc_info=True)
        if self._session_active:
            audio_still_playing = (
                bool(turn.spoken_pending)
                and not turn.speech_ended
                and self._speaking_epoch == turn.epoch
            )
            if not audio_still_playing:
                await self._presence_listening({"reason": "turn_finished"})
            return
        if self._ui_error:
            if self._last_error is not None:
                try:
                    await self.presence.show_result(
                        "error",
                        detail={"error": self._last_error.model_dump(mode="json"), "voice": True},
                    )
                except Exception:
                    logger.debug("could not show error presence after voice turn", exc_info=True)
            return
        try:
            await self.presence.turn_completed(
                conversation_id=turn.conversation_id, turn_id=turn.turn_id
            )
        except Exception:
            logger.debug("could not complete presence after voice turn", exc_info=True)

    async def _speak_chunk(self, turn: VoiceTurn, chunk: str) -> None:
        text = chunk.strip()
        if not text:
            return
        if turn.chunks_sent == 0 and turn.speech_disabled:
            return
        if not self._session_active or self._worker is None or not self._worker.connected:
            await self._record_turn_error(turn, "VOICE_SESSION_INACTIVE", "The voice session ended before the reply could be spoken.")
            return
        record = await self.profiles.active_record()
        if record is None:
            await self._record_turn_error(turn, "VOICE_PROFILE_NOT_ACTIVE", "No voice profile is active; the reply is text only.")
            return
        raw = record.raw
        profile_speed = raw.get("speed", 1.0)
        if not isinstance(profile_speed, (int, float)):
            profile_speed = 1.0
        speed = min(2.0, max(0.5, float(self._voice_settings["speed"]) * float(profile_speed)))
        payload = {
            "epoch": turn.epoch,
            "turn_id": turn.turn_id,
            "chunk_id": f"c{turn.chunks_sent + 1}",
            "text": text,
            "delivery": {
                "speed": speed,
                "language": raw.get("language") or self._voice_settings["language"],
                "mode": turn.mode,
            },
        }
        try:
            result = await self._worker.request(CMD_SPEAK, payload)
        except VoiceWorkerError as error:
            await self._record_turn_error(turn, error.code, error.message)
            return
        if not result.get("accepted", False):
            reason = str(result.get("reason") or "refused")
            if reason in ("stale_epoch", "superseded"):
                turn.mark_interrupted(reason)
            else:
                await self._record_turn_error(turn, "VOICE_SPEAK_REFUSED", f"The Voice Worker refused the reply ({reason}).")
            return
        if turn.chunks_sent == 0:
            turn.profile_id = record.id
            self._speaking_epoch = turn.epoch
            self._ui_interrupted = False
            await self._presence_speaking(turn)
        turn.chunks_sent += 1

    async def _record_turn_error(self, turn: VoiceTurn, code: str, message: str) -> None:
        turn.speech_disabled = True
        if code in turn._reported:
            return
        turn._reported.add(code)
        await self._record_error(code, message, source="worker", turn_id=turn.turn_id, conversation_id=turn.conversation_id)

    # ------------------------------------------------------------------ #
    # Presence helpers
    # ------------------------------------------------------------------ #

    async def _presence_listening(self, detail: dict[str, Any] | None = None) -> None:
        if not self._session_active or self._shutting_down:
            return
        if self.presence.state in _PROTECTED_PRESENCE:
            return
        try:
            await self.presence.set_busy_state(
                "listening",
                detail={"voice": True, **(detail or {})},
                conversation_id=self._conversation_id,
                turn_id=None,
            )
        except Exception:
            logger.debug("could not set listening presence", exc_info=True)

    async def _presence_speaking(self, turn: VoiceTurn) -> None:
        if self._shutting_down:
            return
        if self.presence.state in _PROTECTED_PRESENCE:
            return
        try:
            await self.presence.set_busy_state(
                "speaking",
                detail={
                    "voice": True,
                    "turn_id": turn.turn_id,
                    "epoch": turn.epoch,
                    "mode": turn.mode,
                    "voice_profile_id": turn.profile_id,
                },
                conversation_id=turn.conversation_id,
                turn_id=turn.turn_id,
            )
        except Exception:
            logger.debug("could not set speaking presence", exc_info=True)

    # ------------------------------------------------------------------ #
    # Worker events
    # ------------------------------------------------------------------ #

    async def _handle_worker_disconnect(self) -> None:
        if self._shutting_down or self._closing:
            return
        worker = self._worker
        exit_code = getattr(worker, "exit_code", None)
        detail = str(getattr(worker, "stderr_tail", "") or "").strip()
        if exit_code is not None:
            exit_text = f"exit={exit_code} (0x{exit_code & 0xFFFFFFFF:08X})"
        else:
            exit_text = "exit=unknown"
        logger.warning(
            "voice worker disconnected (%s)%s",
            exit_text,
            f"; worker stderr tail: {detail}" if detail else "; no worker stderr captured",
        )
        async with self._lock:
            had_session = self._session_active
            if had_session:
                self._session_active = False
                self._ptt_active = False
                self._worker_state = "idle"
                self._speaking_epoch = None
                session_id, self._session_id = self._session_id, None
                if session_id is not None:
                    try:
                        await self.sessions.end(session_id, "worker_disconnected")
                    except Exception:
                        logger.debug("could not end voice session after disconnect", exc_info=True)
            self._ui_error = True
            for turn in self._turns.values():
                if not turn.finished:
                    turn.mark_interrupted("worker_disconnected")
            self._active_turn_id = None
        await self._record_error(
            "VOICE_WORKER_DISCONNECTED",
            "The SORA Voice Worker stopped unexpectedly.",
            source="worker",
            retryable=True,
        )
        if had_session:
            await self._publish("voice.session_stopped", {"reason": "worker_disconnected", "conversation_id": self._conversation_id})
        active_turn = any(not turn.finished for turn in self._turns.values())
        if not active_turn and not self._shutting_down:
            try:
                await self.presence.show_result(
                    "error",
                    detail={"error": {"code": "VOICE_WORKER_DISCONNECTED", "message": "The SORA Voice Worker stopped unexpectedly.", "retryable": True}, "voice": True},
                )
            except Exception:
                logger.debug("presence update after worker disconnect failed", exc_info=True)

    async def _handle_worker_event(self, event: str, payload: dict[str, Any]) -> None:
        if self._shutting_down:
            return
        data = payload if isinstance(payload, dict) else {}
        try:
            if event == EVT_STATE_CHANGED:
                await self._on_state_changed(data)
            elif event == EVT_AUDIO_LEVEL:
                await self._on_audio_level(data)
            elif event == EVT_TRANSCRIPT_PARTIAL:
                await self._on_transcript_partial(data)
            elif event == EVT_TRANSCRIPT_FINAL:
                await self._on_transcript_final(data)
            elif event == EVT_TRANSCRIPT_ERROR:
                await self._record_error(
                    str(data.get("code") or "VOICE_TRANSCRIPTION_FAILED"),
                    str(data.get("message") or "Speech recognition failed."),
                    source="worker",
                )
            elif event == EVT_SPEECH_STARTED:
                await self._on_speech_started(data)
            elif event == EVT_SPEECH_ENDED:
                await self._on_speech_ended(data)
            elif event == EVT_INTERRUPTED:
                await self._on_interrupted(data)
            elif event == EVT_SPEECH_ERROR:
                await self._on_speech_error(data)
            elif event == EVT_DEVICE_ERROR:
                await self._on_device_error(data)
            else:
                logger.debug("ignoring unknown voice worker event %s", event)
        except Exception:
            logger.exception("failed to handle voice worker event %s", event)

    async def _on_state_changed(self, data: dict[str, Any]) -> None:
        worker_state = str(data.get("state") or "idle")
        previous = str(data.get("previous") or self._worker_state)
        detail = data.get("detail") if isinstance(data.get("detail"), dict) else {}
        self._worker_state = worker_state
        if worker_state == "transcribing":
            self._transcribing_id = detail.get("utterance_id")
            self._discard_transcript = None
        await self._publish("voice.state_changed", {"state": worker_state, "previous": previous, "detail": detail})
        if worker_state == "listening" and self._session_active and self._active_turn_id is None:
            await self._presence_listening({"reason": "listening"})

    async def _on_audio_level(self, data: dict[str, Any]) -> None:
        try:
            level = float(data.get("level", 0.0))
        except (TypeError, ValueError):
            level = 0.0
        level = max(0.0, min(1.0, level))
        source = "output" if data.get("source") == "output" else "input"
        self._audio_level = VoiceLevelOut(source=source, level=round(level, 4))  # type: ignore[arg-type]
        now = time.monotonic()
        if now - self._last_level_publish < _LEVEL_PUBLISH_INTERVAL and level > 0.0:
            return
        self._last_level_publish = now
        await self._publish("voice.level", {"source": source, "level": round(level, 4)})

    async def _on_transcript_partial(self, data: dict[str, Any]) -> None:
        text = str(data.get("text") or "").strip()
        utterance_id = data.get("utterance_id")
        self._partial_text = text
        self._ui_interrupted = False
        transcript = VoiceTranscriptOut(
            kind="partial",
            text=text,
            utterance_id=str(utterance_id) if utterance_id is not None else None,
            conversation_id=self._conversation_id,
        )
        self._last_transcript = transcript
        await self._publish("voice.transcript", transcript.model_dump(mode="json"))

    async def _on_transcript_final(self, data: dict[str, Any]) -> None:
        text = " ".join(str(data.get("text") or "").split())
        utterance_id = str(data.get("utterance_id") or new_id("utt"))
        if utterance_id == self._discard_transcript:
            self._discard_transcript = None
            self._partial_text = ""
            return
        self._partial_text = ""
        self._ui_interrupted = False
        transcript = VoiceTranscriptOut(
            kind="final",
            text=text,
            utterance_id=utterance_id,
            conversation_id=self._conversation_id,
            speech_ms=data.get("speech_ms") if isinstance(data.get("speech_ms"), int) else None,
        )
        self._last_transcript = transcript
        if not text or (text.startswith("[") and text.endswith("]")):
            return
        await self._submit_transcript_turn(text, utterance_id, data)

    async def _submit_transcript_turn(self, text: str, utterance_id: str, data: dict[str, Any]) -> None:
        # Worker utterance ids ("utt_1", ...) restart with every worker session.
        # Scope both the in-memory dedupe set and the persisted client message
        # id to the Core session so a new session speaking into the same
        # conversation is never mistaken for an earlier session's redelivery.
        utterance_key = f"{self._session_id or 'inactive'}:{utterance_id}"
        async with self._transcript_lock:
            live_turn = self._turns.get(self._active_turn_id) if self._active_turn_id else None
            if live_turn is not None and not live_turn.finished and not live_turn.interrupted:
                return
            if utterance_key in self._processed_set:
                return
            if len(text) > self.settings.max_user_message_chars:
                text = text[: self.settings.max_user_message_chars].rstrip()
            try:
                if self._conversation_id is None:
                    conversation = await self.repository.create()
                    self._conversation_id = conversation.id
                    if self._session_id is not None:
                        await self.sessions.bind_conversation(self._session_id, conversation.id)
                else:
                    existing_summary = await self.repository.get_summary(self._conversation_id)
                    if existing_summary is None:
                        conversation = await self.repository.create()
                        self._conversation_id = conversation.id
                        if self._session_id is not None:
                            await self.sessions.bind_conversation(self._session_id, conversation.id)
                conversation_id = self._conversation_id
                assert conversation_id is not None
                conversation = await self.repository.get_summary(conversation_id)
                if conversation is None:
                    raise SoraError("NOT_FOUND", "Conversation not found.", status_code=404)
                client_message_id = f"voice:{utterance_key}"
                existing = await self.repository.get_user_message_by_client_id(conversation_id, client_message_id)
                if existing is not None:
                    self._remember_utterance(utterance_key)
                    return
                # A new authoritative utterance supersedes any speech still queued
                # for the previous turn (barge-in without VAD, e.g. push-to-talk).
                previous = self._turns.get(self._active_turn_id) if self._active_turn_id else None
                if previous is None and self._speaking_epoch is not None:
                    previous = next(
                        (t for t in self._turns.values() if t.epoch == self._speaking_epoch),
                        None,
                    )
                if previous is not None and (not previous.finished or previous.spoken_pending):
                    previous.mark_interrupted("superseded")
                    self._interrupted_epochs.add(previous.epoch)
                    if self._speaking_epoch == previous.epoch:
                        self._speaking_epoch = None
                    self._spawn_background(
                        self.cancel_epoch(previous.epoch, "superseded"),
                        name="sora-voice-cancel-superseded",
                    )
                turn_id = new_id("trn")
                epoch = self._next_epoch()
                user_message = await self.repository.add_user_message(conversation_id, turn_id, text, client_message_id)
                turn = VoiceTurn(self, turn_id=turn_id, conversation_id=conversation_id, epoch=epoch)
                self._turns[turn_id] = turn
                self._turn_order.append(turn_id)
                self._active_turn_id = turn_id
                self._remember_utterance(utterance_key)
                transcript = VoiceTranscriptOut(
                    kind="final",
                    text=text,
                    utterance_id=utterance_id,
                    turn_id=turn_id,
                    conversation_id=conversation_id,
                    speech_ms=data.get("speech_ms") if isinstance(data.get("speech_ms"), int) else None,
                )
                self._last_transcript = transcript
                await self._publish("voice.transcript", transcript.model_dump(mode="json"), conversation_id=conversation_id, turn_id=turn_id)
                await self.events.publish(
                    "message.created",
                    {"message": user_message.model_dump(mode="json"), "source": "voice"},
                    conversation_id=conversation_id,
                    turn_id=turn_id,
                )
                if self._turns_service is None:
                    raise RuntimeError("TurnService is not attached to VoiceService")
                refreshed = await self.repository.get_summary(conversation_id)
                assert refreshed is not None
                self._turns_service.submit(refreshed, user_message)
            except SoraError as error:
                await self._record_error(error.code, error.message, source="core")
            except Exception as error:  # pragma: no cover - defensive
                logger.exception("could not submit voice transcript turn")
                await self._record_error("VOICE_TURN_SUBMISSION_FAILED", f"The transcript could not be submitted: {error}", source="core", retryable=True)

    def _remember_utterance(self, utterance_key: str) -> None:
        if utterance_key in self._processed_set:
            return
        if len(self._processed_utterances) == self._processed_utterances.maxlen:
            oldest = self._processed_utterances[0]
            self._processed_set.discard(oldest)
        self._processed_utterances.append(utterance_key)
        self._processed_set.add(utterance_key)

    async def _on_speech_started(self, data: dict[str, Any]) -> None:
        epoch = data.get("epoch") if isinstance(data.get("epoch"), int) else None
        if epoch is not None and epoch < self._epoch:
            # Late audio/speech event from a superseded turn epoch.
            return
        turn_id = data.get("turn_id") if isinstance(data.get("turn_id"), str) else None
        self._worker_state = "speaking"
        self._ui_interrupted = False
        if epoch is not None:
            self._speaking_epoch = epoch
        self._last_level_publish = 0.0
        turn = self._turns.get(turn_id) if turn_id else None
        if turn is None and epoch is not None:
            turn = next((item for item in self._turns.values() if item.epoch == epoch), None)
        if turn is not None and epoch == turn.epoch:
            turn.speech_ended = False
        await self._publish("voice.speech_started", {
            "epoch": epoch,
            "turn_id": turn.turn_id if turn is not None else turn_id,
            "chunk_id": data.get("chunk_id"),
        })
        if turn is not None and epoch == turn.epoch and not turn.interrupted and epoch == self._epoch:
            await self._presence_speaking(turn)

    async def _on_speech_ended(self, data: dict[str, Any]) -> None:
        epoch = data.get("epoch") if isinstance(data.get("epoch"), int) else None
        if epoch is not None and epoch < self._epoch:
            return
        reason = str(data.get("reason") or "completed")
        turn_id = data.get("turn_id") if isinstance(data.get("turn_id"), str) else None
        if epoch is not None and epoch == self._speaking_epoch:
            self._speaking_epoch = None
        self._worker_state = "listening" if self._session_active else "idle"
        turn = self._turns.get(turn_id) if turn_id else None
        if turn is None and epoch is not None:
            turn = next((item for item in self._turns.values() if item.epoch == epoch), None)
        if turn is not None and (epoch is None or epoch == turn.epoch):
            turn.speech_ended = True
            turn_id = turn.turn_id
        await self._publish("voice.speech_ended", {
            "epoch": epoch,
            "turn_id": turn_id,
            "reason": reason,
            "chunks_spoken": data.get("chunks_spoken", 0),
        }, turn_id=turn_id)
        if self._session_active and self._active_turn_id is None:
            await self._presence_listening({"reason": "speech_ended"})

    async def _on_interrupted(self, data: dict[str, Any]) -> None:
        epoch = data.get("epoch") if isinstance(data.get("epoch"), int) else self._speaking_epoch
        turn_id = data.get("turn_id") if isinstance(data.get("turn_id"), str) else None
        utterance_id = data.get("utterance_id")
        if epoch is None:
            return
        if epoch < self._epoch:
            # Late interruption notice for an obsolete speech epoch.
            return
        self._interrupted_epochs.add(epoch)
        self._ui_interrupted = True
        self._speaking_epoch = None
        self._worker_state = "listening" if self._session_active else "idle"
        turn = self._turns.get(turn_id) if turn_id else None
        if turn is None:
            turn = next((item for item in self._turns.values() if item.epoch == epoch), None)
        if turn is not None:
            turn.mark_interrupted("barge_in")
            if self._active_turn_id == turn.turn_id:
                self._active_turn_id = None
        payload = {
            "turn_id": turn.turn_id if turn is not None else turn_id,
            "epoch": epoch,
            "utterance_id": utterance_id,
            "reason": str(data.get("reason") or "barge_in"),
            "conversation_id": self._conversation_id,
        }
        await self._publish("voice.interrupted", payload, turn_id=payload["turn_id"])
        await self._presence_listening({"reason": "interrupted"})

    async def _on_speech_error(self, data: dict[str, Any]) -> None:
        epoch = data.get("epoch") if isinstance(data.get("epoch"), int) else None
        if epoch is not None and epoch < self._epoch:
            return
        turn_id = data.get("turn_id") if isinstance(data.get("turn_id"), str) else None
        if epoch is not None and epoch == self._speaking_epoch:
            self._speaking_epoch = None
        turn = self._turns.get(turn_id) if turn_id else None
        if turn is None and epoch is not None:
            turn = next((item for item in self._turns.values() if item.epoch == epoch), None)
        if turn is not None:
            turn.speech_disabled = True
            turn.speech_ended = True
            turn_id = turn.turn_id
        await self._record_error(
            str(data.get("code") or "VOICE_SYNTHESIS_FAILED"),
            str(data.get("message") or "Speech synthesis failed."),
            source="worker",
            turn_id=turn_id,
            retryable=False,
        )
        if self._session_active and self._active_turn_id is None:
            await self._presence_listening({"reason": "speech_error"})

    async def _on_device_error(self, data: dict[str, Any]) -> None:
        code = str(data.get("code") or "VOICE_DEVICE_ERROR")
        message = str(data.get("message") or "An audio device failed.")
        self._ui_error = True
        await self._record_error(code, message, source="device", retryable=True)
        if self._session_active:
            async with self._lock:
                if self._session_active:
                    self._session_active = False
                    self._ptt_active = False
                    self._worker_state = "idle"
                    self._speaking_epoch = None
                    self._active_turn_id = None
                    session_id, self._session_id = self._session_id, None
                    if session_id is not None:
                        await self.sessions.end(session_id, "device_error")
                    for turn in self._turns.values():
                        if not turn.finished:
                            turn.mark_interrupted("device_error")
            await self._publish("voice.session_stopped", {"reason": "device_error", "conversation_id": self._conversation_id})
            active_turn = any(not turn.finished for turn in self._turns.values())
            if not active_turn:
                try:
                    await self.presence.show_result(
                        "error",
                        detail={"error": {"code": code, "message": message, "retryable": True}, "voice": True},
                    )
                except Exception:
                    logger.debug("presence update after device error failed", exc_info=True)

    # ------------------------------------------------------------------ #
    # Snapshots
    # ------------------------------------------------------------------ #

    def _derive_state(self) -> str:
        if not self.settings.voice_enabled:
            return "idle"
        if self._session_active:
            turn = self._turns.get(self._active_turn_id) if self._active_turn_id else None
            if turn is not None and not turn.finished and not turn.interrupted:
                if self._worker_state == "speaking":
                    return "speaking"
                return "thinking"
            # After barge-in / manual stop the UI must show `interrupted`
            # immediately, before any late worker state event arrives.
            if self._ui_interrupted:
                return "interrupted"
            if self._worker_state == "transcribing":
                return "transcribing"
            if self._worker_state == "speaking":
                return "speaking"
            return "listening"
        return "error" if self._ui_error else "idle"

    async def snapshot(self) -> VoiceStatusOut:
        await self.ensure_loaded()
        worker = self._worker
        connected = bool(worker is not None and worker.connected)
        capabilities = dict(worker.capabilities or {}) if connected and worker is not None else None
        profile = await self.profiles.active_record()
        state = self._derive_state()
        wake_available = bool(capabilities and capabilities.get("wake_word"))
        settings_out = VoiceSettingsOut(**self.settings_snapshot())
        return VoiceStatusOut(
            enabled=bool(self.settings.voice_enabled),
            state=state,  # type: ignore[arg-type]
            worker=VoiceCapabilitiesOut(
                connected=connected,
                version=worker.version if connected and worker is not None else None,
                capabilities=capabilities,
                last_error=(self._worker_last_error or {}).get("message") if self._worker_last_error else None,
            ),
            session=VoiceSessionOut(
                active=self._session_active,
                id=self._session_id,
                conversation_id=self._conversation_id,
                profile_id=profile.id if profile else None,
                activation=self._session_activation if self._session_active else None,
                ptt_active=self._ptt_active,
                started_at=self._session_started_at,
            ),
            active_profile_id=profile.id if profile else None,
            conversation_id=self._conversation_id,
            active_turn_id=self._active_turn_id,
            partial_transcript=self._partial_text,
            last_transcript=self._last_transcript,
            audio_level=self._audio_level,
            wake_word=VoiceWakeWordOut(
                enabled=bool(self._voice_settings["wake_word_enabled"]),
                available=wake_available,
                code=None if wake_available else "WAKE_WORD_UNAVAILABLE",
            ),
            settings=settings_out,
            last_error=self._last_error,
        )

    async def refresh_profiles(self) -> list[VoiceProfileOut]:
        """Re-index all external profile JSON files under ``<data_dir>/voices``."""

        return await self.profiles.refresh()

    async def list_profiles(self) -> list[VoiceProfileOut]:
        return await self.profiles.list_profiles()

    async def refresh_profile_snapshot(self) -> None:
        """Called after profile CRUD so the active profile in snapshots is current."""

        return None


__all__ = [
    "DEFAULT_VOICE_SETTINGS",
    "VoiceService",
    "VoiceTurn",
    "validate_voice_settings_changes",
]
