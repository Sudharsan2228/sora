"""Voice Worker engine: the deterministic session / speech pipeline.

Transport-free on purpose: :class:`VoiceService` implements the worker half
of the JSON-lines RPC (``handle_command``) and pushes events through an
injected emitter. ``worker.py`` hosts it on a loopback TCP socket; tests drive
it directly over the real socket or in-process with fake audio components.

Responsibilities
----------------
- live session: microphone blocks -> frame VAD -> :class:`Endpointer` ->
  optional partial transcripts -> whisper.cpp final transcript (``transcript.final``)
- speech production: Core sends finalized text chunks (``speak`` /
  ``speak.finish``). A single synthesis loop runs F5-TTS in a worker thread
  while the output device plays earlier chunks, so playback starts as soon as
  the first chunk is ready and later chunks pipeline behind it.
- barge-in: while SORA speaks in headset mode, confirmed user speech
  increments nothing in Core but marks the spoken epoch interrupted, clears the
  output queue immediately, drops queued synthesis jobs, and lets the
  interrupting utterance be transcribed and emitted normally. An in-flight
  synthesis job is discarded when it returns.
- epochs: every ``speak`` is tagged with the Core-assigned epoch. Speaks for
  older/interrupted epochs are refused as stale; late synthesis results are
  dropped.

Echo handling is honest: headset use is the clean baseline for barge-in. In
``speaker`` echo mode SORA's own playback is gated out of the VAD and voice
barge-in is disabled (no software AEC is claimed).
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any, Awaitable, Callable, Protocol

import numpy as np

from sora_voice import __version__, rpc
from sora_voice.streaming_vad import (
    SAMPLE_RATE_16K,
    AdaptiveNoiseGate,
    Endpointer,
    FrameSlicer,
    SpeechStarted,
    UtteranceDiscarded,
    UtteranceReady,
)
from sora_voice.voice_configuration import VoiceProfile, VoiceProfileError, parse_profile

logger = logging.getLogger("sora_voice.service")

EmitFn = Callable[[str, dict[str, Any]], Awaitable[None]]


# --------------------------------------------------------------------------- #
# Component protocols (real adapters in worker.py / audio_*.py, fakes in tests)
# --------------------------------------------------------------------------- #


class AudioSource(Protocol):
    samplerate: int

    def start(self) -> None: ...
    def read(self, timeout: float) -> np.ndarray | None: ...
    def stop(self) -> None: ...


class VadModel(Protocol):
    def load(self) -> None: ...
    def reset(self) -> None: ...
    def probability(self, frame: np.ndarray) -> float: ...


class Transcriber(Protocol):
    def transcribe(self, audio: np.ndarray, sample_rate: int) -> Any: ...


class Synthesizer(Protocol):
    def synthesize(self, text: str, *, reference_audio: str | Path, reference_text: str, speed: float = 1.0, **settings: Any) -> Any: ...


class AudioOutput(Protocol):
    def enqueue(self, audio: np.ndarray, samplerate: int, token: int = 0) -> None: ...
    def clear(self) -> None: ...
    def has_pending(self, token: int | None = None) -> bool: ...
    def set_drained_callback(self, callback: Callable[[], None] | None) -> None: ...
    def close(self) -> None: ...


# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #


@dataclass
class WorkerConfig:
    barge_in_enabled: bool = True
    echo_mode: str = "headset"  # "headset" (barge-in baseline) or "speaker" (echo-gated, no voice barge-in)
    echo_guard_ms: int = 180
    vad_threshold: float = 0.65
    neg_threshold: float = 0.35
    min_speech_ms: int = 300
    confirm_ms: int = 300
    endpoint_silence_ms: int = 1000
    preroll_ms: int = 400
    max_utterance_seconds: float = 30.0
    noise_suppression: bool = True
    interruption_sensitivity: float = 0.65
    pause_tolerance_ms: int = 1000
    partial_transcripts: bool = True
    partial_interval_seconds: float = 0.9
    level_interval_seconds: float = 0.08
    output_volume: float = 1.0
    input_device: int | str | None = None
    output_device: int | str | None = None
    capture_read_timeout_seconds: float = 0.08

    def updated(self, changes: dict[str, Any]) -> tuple["WorkerConfig", list[str]]:
        """Return a validated copy plus the list of changed field names."""

        allowed = {f.name for f in fields(self)}
        values = {f.name: getattr(self, f.name) for f in fields(self)}
        changed: list[str] = []
        for key, value in changes.items():
            if key not in allowed:
                raise rpc.RpcError("VOICE_CONFIG_UNKNOWN_FIELD", f"Unknown voice setting '{key}'.")
            if key in ("echo_mode",):
                if value not in ("headset", "speaker"):
                    raise rpc.RpcError("VOICE_CONFIG_INVALID", "echo_mode must be 'headset' or 'speaker'.")
            elif key in ("barge_in_enabled", "partial_transcripts", "noise_suppression"):
                if not isinstance(value, bool):
                    raise rpc.RpcError("VOICE_CONFIG_INVALID", f"'{key}' must be a boolean.")
            elif key == "output_volume":
                if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0.0 <= float(value) <= 1.5:
                    raise rpc.RpcError("VOICE_CONFIG_INVALID", "output_volume must be a number between 0 and 1.5.")
                value = float(value)
            elif key in ("vad_threshold", "neg_threshold", "interruption_sensitivity"):
                if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0.0 < float(value) < 1.0:
                    raise rpc.RpcError("VOICE_CONFIG_INVALID", f"'{key}' must be between 0 and 1.")
                value = float(value)
            elif key in (
                "echo_guard_ms", "min_speech_ms", "confirm_ms", "endpoint_silence_ms",
                "pause_tolerance_ms", "preroll_ms", "partial_interval_seconds", "level_interval_seconds",
                "capture_read_timeout_seconds",
            ):
                if isinstance(value, bool) or not isinstance(value, (int, float)) or float(value) < 0:
                    raise rpc.RpcError("VOICE_CONFIG_INVALID", f"'{key}' must be a non-negative number.")
                if key.endswith("_ms"):
                    value = int(value)
                else:
                    value = float(value)
            elif key == "max_utterance_seconds":
                if isinstance(value, bool) or not isinstance(value, (int, float)) or not 1.0 <= float(value) <= 600.0:
                    raise rpc.RpcError("VOICE_CONFIG_INVALID", "max_utterance_seconds must be 1..600.")
                value = float(value)
            elif key in ("input_device", "output_device"):
                if value is not None and not isinstance(value, (int, str)):
                    raise rpc.RpcError("VOICE_CONFIG_INVALID", f"'{key}' must be a device index, name or null.")
            if values[key] != value:
                values[key] = value
                changed.append(key)
        result = WorkerConfig(**values)
        if not 0.0 < result.neg_threshold <= result.vad_threshold < 1.0:
            raise rpc.RpcError("VOICE_CONFIG_INVALID", "Thresholds must satisfy 0 < neg_threshold <= vad_threshold < 1.")
        return result, changed


@dataclass
class _SpeechJob:
    epoch: int
    turn_id: str
    chunk_id: str
    text: str
    speed: float
    settings: dict[str, Any]


def profile_summary(profile: VoiceProfile) -> dict[str, Any]:
    return {
        "id": profile.id,
        "name": profile.name,
        "version": profile.version,
        "engine": profile.engine,
        "language": profile.language,
        "speed": profile.speed,
        "reference_audio_path": profile.reference_audio_path,
        "reference_audio_sha256": profile.reference_audio_sha256,
        "consent_recorded": profile.consent_recorded,
    }


# --------------------------------------------------------------------------- #
# The service
# --------------------------------------------------------------------------- #


class VoiceService:
    def __init__(
        self,
        *,
        source_factory: Callable[[WorkerConfig], AudioSource],
        vad_factory: Callable[[], VadModel],
        transcriber_factory: Callable[[], Transcriber],
        synthesizer_factory: Callable[[VoiceProfile], Synthesizer],
        output_factory: Callable[[WorkerConfig], AudioOutput],
        data_root: str | Path | None = None,
        device_lister: Callable[[], dict[str, Any]] | None = None,
        config: WorkerConfig | None = None,
        emit: EmitFn | None = None,
    ) -> None:
        self._source_factory = source_factory
        self._vad_factory = vad_factory
        self._transcriber_factory = transcriber_factory
        self._synthesizer_factory = synthesizer_factory
        self._output_factory = output_factory
        self._data_root = Path(data_root) if data_root is not None else None
        self._device_lister = device_lister
        self._config = config or WorkerConfig()
        self._emit = emit

        self._state = "idle"
        self._session_active = False
        self._session_started = 0.0
        self._source: AudioSource | None = None
        self._output: AudioOutput | None = None
        self._vad: VadModel | None = None
        self._transcriber: Transcriber | None = None
        self._synthesizer: Synthesizer | None = None
        self._synthesizer_engine: tuple[str, str, str | None] | None = None
        self._profile: VoiceProfile | None = None

        self._endpointer = self._new_endpointer()
        self._slicer = FrameSlicer()
        self._noise_gate = AdaptiveNoiseGate()
        self._barge_epoch: int | None = None
        self._barge_samples = 0
        self._capture_task: asyncio.Task[None] | None = None
        self._manual_capture: UtteranceReady | None = None
        self._testing_capture = False
        self._test_speech_detected = False
        self._test_peak = 0.0
        self._synth_task: asyncio.Task[None] | None = None
        self._synth_queue: asyncio.Queue[_SpeechJob] | None = None

        self._current_epoch: int | None = None
        self._speaking_epoch: int | None = None
        self._cancelled_epochs: set[int] = set()
        self._ended: set[int] = set()
        self._finish_sent: set[int] = set()
        self._started: set[int] = set()
        self._pending_synth: dict[int, int] = {}
        self._epoch_turn: dict[int, str] = {}
        self._chunks_spoken: dict[int, int] = {}

        self._utterance_count = 0
        self._last_partial_at = 0.0
        self._partial_busy = False
        self._partial_task: asyncio.Task[None] | None = None
        self._partial_gen = 0
        self._last_level_at = 0.0
        self._mic_guard_until = 0.0
        self._drained_scheduled = False
        self._closed = False
        self._loop: asyncio.AbstractEventLoop | None = None
        self._metrics: dict[str, Any] = {
            "sessions_started": 0,
            "utterances_finalized": 0,
            "utterances_discarded": 0,
            "transcription_errors": 0,
            "partials_emitted": 0,
            "speech_responses_started": 0,
            "chunks_synthesized": 0,
            "chunks_enqueued": 0,
            "chunks_dropped": 0,
            "chunks_spoken": 0,
            "barge_ins": 0,
            "cancellations": 0,
            "speech_errors": 0,
            "synthesis_seconds_total": 0.0,
            "transcription_seconds_total": 0.0,
        }

    # -- public helpers ---------------------------------------------------------

    def set_emitter(self, emit: EmitFn | None) -> None:
        self._emit = emit

    @property
    def state(self) -> str:
        return self._state

    @property
    def session_active(self) -> bool:
        return self._session_active

    @property
    def profile(self) -> VoiceProfile | None:
        return self._profile

    def _new_endpointer(self) -> Endpointer:
        c = self._config
        return Endpointer(
            sample_rate=SAMPLE_RATE_16K,
            threshold=c.vad_threshold,
            neg_threshold=c.neg_threshold,
            min_speech_ms=c.min_speech_ms,
            confirm_ms=c.confirm_ms,
            min_silence_ms=max(c.endpoint_silence_ms, c.pause_tolerance_ms),
            preroll_ms=c.preroll_ms,
            max_utterance_seconds=c.max_utterance_seconds,
        )

    async def _publish(self, event: str, payload: dict[str, Any]) -> None:
        emit = self._emit
        if emit is None:
            return
        try:
            await emit(event, payload)
        except Exception:  # pragma: no cover - socket failures are logged, not fatal
            logger.debug("voice event %s not delivered", event, exc_info=True)

    async def _set_state(self, state: str, detail: dict[str, Any] | None = None) -> None:
        if state == self._state:
            return
        previous = self._state
        self._state = state
        await self._publish(
            rpc.EVT_STATE_CHANGED,
            {"state": state, "previous": previous, "detail": detail or {}},
        )

    # -- RPC command dispatch ---------------------------------------------------

    async def handle_command(self, command: str, payload: dict[str, Any] | None) -> dict[str, Any]:
        payload = payload or {}
        if not isinstance(payload, dict):
            raise rpc.RpcError("RPC_INVALID_PAYLOAD", "Command payload must be an object.")
        handlers: dict[str, Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]] = {
            rpc.CMD_PING: self._cmd_ping,
            rpc.CMD_SESSION_START: self._cmd_session_start,
            rpc.CMD_SESSION_STOP: self._cmd_session_stop,
            rpc.CMD_CAPTURE_FINISH: self._cmd_capture_finish,
            rpc.CMD_SPEAK: self._cmd_speak,
            rpc.CMD_SPEAK_FINISH: self._cmd_speak_finish,
            rpc.CMD_SPEECH_CANCEL: self._cmd_speech_cancel,
            rpc.CMD_PROFILE_VALIDATE: self._cmd_profile_validate,
            rpc.CMD_PROFILE_ACTIVATE: self._cmd_profile_activate,
            rpc.CMD_DEVICES_LIST: self._cmd_devices_list,
            rpc.CMD_DEVICES_SELECT: self._cmd_devices_select,
            rpc.CMD_CONFIG_UPDATE: self._cmd_config_update,
            rpc.CMD_METRICS_SNAPSHOT: self._cmd_metrics_snapshot,
            rpc.CMD_SHUTDOWN: self._cmd_shutdown,
        }
        handler = handlers.get(command)
        if handler is None:
            raise rpc.RpcError("RPC_UNKNOWN_COMMAND", f"Unknown voice command '{command}'.")
        return await handler(payload)

    async def _cmd_ping(self, _payload: dict[str, Any]) -> dict[str, Any]:
        return {"ok": True, "protocol": rpc.PROTOCOL_VERSION, "version": __version__, "state": self._state}

    async def _cmd_shutdown(self, _payload: dict[str, Any]) -> dict[str, Any]:
        return {"shutdown": True, "state": self._state}

    async def _cmd_profile_validate(self, payload: dict[str, Any]) -> dict[str, Any]:
        profile = self._validate_profile(payload)
        return {"valid": True, "profile": profile_summary(profile)}

    async def _cmd_profile_activate(self, payload: dict[str, Any]) -> dict[str, Any]:
        profile = self._validate_profile(payload)
        self._profile = profile
        await self._publish(
            "profile.activated",
            {"profile_id": profile.id, "name": profile.name, "engine": profile.engine, "language": profile.language},
        )
        return {"active": True, "profile": profile_summary(profile)}

    def _validate_profile(self, payload: dict[str, Any]) -> VoiceProfile:
        raw = payload.get("profile")
        if not isinstance(raw, dict):
            raise rpc.RpcError("VOICE_PROFILE_SHAPE", "Command requires a 'profile' object.")
        try:
            return parse_profile(raw, data_root=self._data_root, verify_audio=True)
        except VoiceProfileError as error:
            raise rpc.RpcError(error.code, error.message) from error

    async def _cmd_session_start(self, _payload: dict[str, Any]) -> dict[str, Any]:
        if self._closed:
            raise rpc.RpcError("VOICE_WORKER_CLOSED", "The voice worker is shutting down.")
        if self._session_active:
            return {"state": self._state, "already_active": True, "profile_id": self._profile.id if self._profile else None}
        testing = _payload.get("microphone_test") is True
        loop = asyncio.get_running_loop()
        if self._vad is None:
            vad = self._vad_factory()
            try:
                await loop.run_in_executor(None, vad.load)
            except Exception as error:
                await self._publish(rpc.EVT_DEVICE_ERROR, {"code": "VOICE_VAD_UNAVAILABLE", "message": str(error)})
                raise rpc.RpcError("VOICE_VAD_UNAVAILABLE", f"Voice activity detection could not load: {error}") from error
            self._vad = vad
        if self._transcriber is None and not testing:
            try:
                transcriber = self._transcriber_factory()
                await loop.run_in_executor(None, getattr(transcriber, "load", lambda: None))
            except Exception as error:
                await self._publish(rpc.EVT_DEVICE_ERROR, {"code": "VOICE_STT_UNAVAILABLE", "message": str(error)})
                raise rpc.RpcError("VOICE_STT_UNAVAILABLE", f"Speech recognition could not start: {error}") from error
            self._transcriber = transcriber
        try:
            source = self._source_factory(self._config)
            await loop.run_in_executor(None, source.start)
        except Exception as error:
            await self._publish(rpc.EVT_DEVICE_ERROR, {"code": "VOICE_MIC_UNAVAILABLE", "message": str(error)})
            raise rpc.RpcError("VOICE_MIC_UNAVAILABLE", f"Microphone capture could not start: {error}") from error
        try:
            output = None if testing else self._output_factory(self._config)
            if output is not None:
                output.set_drained_callback(self._on_output_drained)
        except Exception as error:
            try:
                await loop.run_in_executor(None, source.stop)
            except Exception:
                pass
            await self._publish(rpc.EVT_DEVICE_ERROR, {"code": "VOICE_OUTPUT_UNAVAILABLE", "message": str(error)})
            raise rpc.RpcError("VOICE_OUTPUT_UNAVAILABLE", f"Audio output could not be opened: {error}") from error

        self._source = source
        self._output = output
        self._testing_capture = testing
        self._test_speech_detected = False
        self._test_peak = 0.0
        self._endpointer = self._new_endpointer()
        self._slicer.reset()
        try:
            await loop.run_in_executor(None, self._vad.reset)
        except Exception:
            pass
        self._utterance_count = 0
        self._loop = asyncio.get_running_loop()
        self._partial_gen += 1
        self._partial_busy = False
        self._session_active = True
        self._session_started = time.monotonic()
        self._metrics["sessions_started"] += 1
        if not testing:
            self._synth_queue = asyncio.Queue()
            self._synth_task = asyncio.create_task(self._synth_loop(), name="sora-voice-synth")
        self._state = "idle"
        await self._set_state("listening", {"session": True})
        self._capture_task = asyncio.create_task(self._capture_loop(), name="sora-voice-capture")
        return {
            "state": self._state,
            "already_active": False,
            "samplerate": int(getattr(source, "samplerate", SAMPLE_RATE_16K)),
            "profile_id": self._profile.id if self._profile else None,
        }

    async def _cmd_session_stop(self, _payload: dict[str, Any]) -> dict[str, Any]:
        if not self._session_active and self._state == "idle":
            return {"state": "idle", "already_stopped": True}
        await self._stop_session()
        return {"state": self._state, "already_stopped": False}

    async def _cmd_capture_finish(self, _payload: dict[str, Any]) -> dict[str, Any]:
        if not self._session_active or self._state != "listening" or self._manual_capture is not None:
            return {"result": "busy"}
        self._manual_capture = self._endpointer.flush()
        if self._manual_capture is None:
            await self._stop_session()
            return {"result": "stopped"}
        return {"result": "submitted"}

    async def _stop_session(self) -> None:
        self._session_active = False
        self._manual_capture = None
        self._testing_capture = False
        loop = asyncio.get_running_loop()
        capture = self._capture_task
        self._capture_task = None
        if capture is not None and capture is not asyncio.current_task():
            capture.cancel()
            await asyncio.gather(capture, return_exceptions=True)
        source = self._source
        self._source = None
        if source is not None:
            try:
                await loop.run_in_executor(None, source.stop)
            except Exception:
                logger.debug("voice source stop failed", exc_info=True)
        synth = self._synth_task
        self._synth_task = None
        if synth is not None and synth is not asyncio.current_task():
            synth.cancel()
            await asyncio.gather(synth, return_exceptions=True)
        self._synth_queue = None
        await self._clear_speech(reason="session_stopped")
        output = self._output
        self._output = None
        if output is not None:
            try:
                output.set_drained_callback(None)
            except Exception:
                pass
            try:
                await loop.run_in_executor(None, output.close)
            except Exception:
                logger.debug("voice output close failed", exc_info=True)
        self._endpointer.reset()
        self._slicer.reset()
        self._noise_gate = AdaptiveNoiseGate()
        self._barge_epoch = None
        self._barge_samples = 0
        if self._vad is not None:
            try:
                await loop.run_in_executor(None, self._vad.reset)
            except Exception:
                pass
        self._partial_gen += 1
        self._speaking_epoch = None
        self._current_epoch = None
        # A new session starts with fresh epoch bookkeeping so long-lived
        # workers do not accumulate epoch ids forever.
        self._ended.clear()
        self._cancelled_epochs.clear()
        self._finish_sent.clear()
        self._started.clear()
        self._pending_synth.clear()
        self._epoch_turn.clear()
        self._chunks_spoken.clear()
        await self._set_state("idle", {"session": False})

    async def _clear_speech(self, *, reason: str) -> None:
        """Immediately stop playback and drop every queued/in-flight speech job."""

        loop = asyncio.get_running_loop()
        output = self._output
        if output is not None:
            try:
                await loop.run_in_executor(None, output.clear)
            except Exception:
                logger.debug("voice output clear failed", exc_info=True)
        self._drop_queued_jobs(epoch=None)
        for epoch in sorted(set(self._pending_synth) | ({self._speaking_epoch} - {None})):
            if epoch in self._ended:
                continue
            await self._finalize_epoch(epoch, reason, state_after=False)

    # -- devices / config / metrics --------------------------------------------

    async def _cmd_devices_list(self, _payload: dict[str, Any]) -> dict[str, Any]:
        if self._device_lister is None:
            return {"inputs": [], "outputs": [], "selected_input": self._config.input_device, "selected_output": self._config.output_device}
        loop = asyncio.get_running_loop()
        try:
            listed = await loop.run_in_executor(None, self._device_lister)
        except Exception as error:
            raise rpc.RpcError("VOICE_DEVICE_LIST_FAILED", f"Could not list audio devices: {error}") from error
        listed = dict(listed)
        listed.setdefault("inputs", [])
        listed.setdefault("outputs", [])
        listed["selected_input"] = self._config.input_device
        listed["selected_output"] = self._config.output_device
        return listed

    async def _cmd_devices_select(self, payload: dict[str, Any]) -> dict[str, Any]:
        changes: dict[str, Any] = {}
        if "input" in payload:
            changes["input_device"] = payload["input"]
        if "output" in payload:
            changes["output_device"] = payload["output"]
        if not changes:
            raise rpc.RpcError("VOICE_DEVICE_SELECT_EMPTY", "Provide 'input' and/or 'output' (device index, name or null).")
        self._config, changed = self._config.updated(changes)
        return {
            "selected_input": self._config.input_device,
            "selected_output": self._config.output_device,
            "changed": changed,
            "applies_to": "active_session_needs_restart" if self._session_active else "next_session",
        }

    async def _cmd_config_update(self, payload: dict[str, Any]) -> dict[str, Any]:
        changes = payload.get("changes") if isinstance(payload.get("changes"), dict) else payload
        if not isinstance(changes, dict):
            raise rpc.RpcError("VOICE_CONFIG_INVALID", "Provide a 'changes' object.")
        old = self._config
        new, changed = old.updated(changes)
        self._config = new
        endpointer_changed = any(
            key in changed
            for key in (
                "vad_threshold", "neg_threshold", "min_speech_ms", "confirm_ms",
                "endpoint_silence_ms", "pause_tolerance_ms", "preroll_ms", "max_utterance_seconds",
            )
        )
        if endpointer_changed:
            was_speaking = self._endpointer.speaking
            self._endpointer = self._new_endpointer()
            self._barge_samples = 0
            if was_speaking:
                self._endpointer.reset()
        applies_now = [key for key in changed if key not in ("input_device", "output_device")]
        deferred = [key for key in changed if key in ("input_device", "output_device")]
        return {"changed": changed, "applies_now": applies_now, "applies_next_session": deferred, "config": self.config_snapshot()}

    def config_snapshot(self) -> dict[str, Any]:
        c = self._config
        return {
            "barge_in_enabled": c.barge_in_enabled,
            "echo_mode": c.echo_mode,
            "echo_guard_ms": c.echo_guard_ms,
            "vad_threshold": c.vad_threshold,
            "neg_threshold": c.neg_threshold,
            "min_speech_ms": c.min_speech_ms,
            "confirm_ms": c.confirm_ms,
            "endpoint_silence_ms": c.endpoint_silence_ms,
            "pause_tolerance_ms": c.pause_tolerance_ms,
            "interruption_sensitivity": c.interruption_sensitivity,
            "noise_suppression": c.noise_suppression,
            "preroll_ms": c.preroll_ms,
            "max_utterance_seconds": c.max_utterance_seconds,
            "partial_transcripts": c.partial_transcripts,
            "partial_interval_seconds": c.partial_interval_seconds,
            "output_volume": c.output_volume,
            "input_device": c.input_device,
            "output_device": c.output_device,
        }

    async def _cmd_metrics_snapshot(self, _payload: dict[str, Any]) -> dict[str, Any]:
        return {
            "state": self._state,
            "session_active": self._session_active,
            "session_uptime_seconds": round(time.monotonic() - self._session_started, 3) if self._session_active else 0.0,
            "profile_id": self._profile.id if self._profile else None,
            "config": self.config_snapshot(),
            "metrics": dict(self._metrics),
            "microphone_test": {"speech_detected": self._test_speech_detected, "peak_level": self._test_peak},
        }

    # -- capture loop -----------------------------------------------------------

    async def _capture_loop(self) -> None:
        loop = asyncio.get_running_loop()
        source = self._source
        if source is None:
            return
        timeout = self._config.capture_read_timeout_seconds
        try:
            while self._session_active:
                try:
                    block = await loop.run_in_executor(None, source.read, timeout)
                except asyncio.CancelledError:
                    raise
                except Exception as error:
                    if not self._session_active:
                        return
                    await self._publish(
                        rpc.EVT_DEVICE_ERROR,
                        {"code": "VOICE_CAPTURE_FAILED", "message": f"Microphone capture stopped: {error}"},
                    )
                    await self._fail_session()
                    return
                if self._manual_capture is not None:
                    captured, self._manual_capture = self._manual_capture, None
                    self._slicer.reset()
                    await self._handle_utterance(captured.audio, captured.speech_ms)
                    continue
                if block is None or len(block) == 0:
                    continue
                await self.process_audio(block)
        except asyncio.CancelledError:
            raise
        except Exception as error:  # pragma: no cover - defensive around the loop
            logger.exception("Voice capture loop failed")
            if self._session_active:
                await self._publish(
                    rpc.EVT_DEVICE_ERROR,
                    {"code": "VOICE_CAPTURE_FAILED", "message": f"Voice capture loop failed: {error}"},
                )
                await self._fail_session()

    async def _fail_session(self) -> None:
        if self._session_active:
            await self._stop_session()

    async def process_audio(self, block: np.ndarray) -> None:
        """Feed one 16 kHz mono block through the frame slicer and VAD."""

        for frame in self._slicer.push(np.asarray(block, dtype=np.float32)):
            await self.process_frame(frame)

    async def process_frame(self, frame: np.ndarray) -> None:
        if not self._session_active or self._vad is None or self._manual_capture is not None:
            return
        loop = asyncio.get_running_loop()
        now = time.monotonic()
        output = self._output
        playback_epoch = self._playback_epoch()
        gate_mic = False
        if self._config.echo_mode != "headset" or not self._config.barge_in_enabled:
            # Speaker mode / barge-in off: gate SORA's own playback out of the
            # VAD and keep ignoring the mic briefly after it ends. No software
            # echo cancellation is claimed.
            if output is not None and output.has_pending():
                self._mic_guard_until = now + self._config.echo_guard_ms / 1000.0
                gate_mic = True
            elif now < self._mic_guard_until:
                gate_mic = True
        if gate_mic:
            if self._barge_epoch is not None or self._endpointer.speaking:
                self._endpointer.reset()
                self._barge_epoch = None
                self._barge_samples = 0
            self._vad.reset()
            return

        if now - self._last_level_at >= self._config.level_interval_seconds:
            self._last_level_at = now
            rms = float(np.sqrt(np.mean(np.square(frame, dtype=np.float64))))
            level = round(min(1.0, rms * 4.0), 4)
            if self._testing_capture:
                self._test_peak = max(self._test_peak, level)
            else:
                await self._publish(rpc.EVT_AUDIO_LEVEL, {"source": "input", "level": level})

        try:
            probability = await loop.run_in_executor(None, self._vad.probability, frame)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            if not self._session_active:
                return
            await self._publish(
                rpc.EVT_DEVICE_ERROR,
                {"code": "VOICE_VAD_FAILED", "message": f"Voice activity detection failed: {error}"},
            )
            await self._fail_session()
            return

        if not self._session_active or self._manual_capture is not None or playback_epoch != self._playback_epoch():
            return
        if self._barge_epoch != playback_epoch:
            self._endpointer.reset()
            self._barge_epoch = playback_epoch
            self._barge_samples = 0
        if playback_epoch is not None:
            threshold = max(self._config.vad_threshold, 1.0 - 0.45 * self._config.interruption_sensitivity)
            if probability < threshold:
                self._endpointer.reset()
                self._barge_samples = 0
                return
            self._barge_samples += frame.size

        filtered = (
            self._noise_gate.process(frame, speech_probability=probability)
            if self._config.noise_suppression else frame
        )
        signals = self._endpointer.feed(probability, filtered)
        if self._testing_capture:
            self._test_speech_detected |= any(isinstance(signal, (SpeechStarted, UtteranceReady)) for signal in signals)
            return
        if playback_epoch is not None:
            if self._barge_samples >= SAMPLE_RATE_16K // 2 and self._endpointer.speaking:
                self._barge_epoch = None
                self._barge_samples = 0
                self._handle_speech_started()
                await self._handle_barge_in(playback_epoch)
            return

        for signal in signals:
            if isinstance(signal, SpeechStarted):
                self._handle_speech_started()
            elif isinstance(signal, UtteranceReady):
                await self._handle_utterance(signal.audio, signal.speech_ms)
            elif isinstance(signal, UtteranceDiscarded):
                self._metrics["utterances_discarded"] += 1

        await self._maybe_partial()

    # -- listening / transcription ----------------------------------------------

    def _handle_speech_started(self) -> None:
        self._partial_gen += 1
        # Delay the first partial until there is enough speech to be useful.
        self._last_partial_at = (
            time.monotonic() - max(0.0, self._config.partial_interval_seconds) + 0.35
        )

    def _active_speech_epoch(self) -> int | None:
        epoch = self._speaking_epoch
        if epoch is None or epoch in self._ended:
            return None
        return epoch

    def _playback_epoch(self) -> int | None:
        epoch = self._active_speech_epoch()
        if epoch is not None and self._output is not None and self._output.has_pending(epoch):
            return epoch
        return None

    async def _handle_barge_in(self, epoch: int) -> None:
        if epoch != self._active_speech_epoch():
            return
        loop = asyncio.get_running_loop()
        self._metrics["barge_ins"] += 1
        output = self._output
        if output is not None:
            try:
                await loop.run_in_executor(None, output.clear)
            except Exception:
                logger.debug("output clear failed during barge-in", exc_info=True)
        # The endpointer keeps collecting the interrupting utterance; only the
        # spoken response is cancelled.
        self._drop_queued_jobs(epoch=epoch)
        await self._set_state("listening", {"reason": "interrupted"})
        await self._finalize_epoch(epoch, "interrupted", state_after=False)
        await self._publish(rpc.EVT_AUDIO_LEVEL, {"source": "output", "level": 0.0})
        await self._publish(
            rpc.EVT_INTERRUPTED,
            {
                "turn_id": self._epoch_turn.get(epoch),
                "epoch": epoch,
                "utterance_id": f"utt_{self._utterance_count + 1}",
            },
        )

    async def _handle_utterance(self, audio: np.ndarray, speech_ms: int) -> None:
        if not self._session_active:
            return
        self._partial_gen += 1
        self._utterance_count += 1
        utterance_id = f"utt_{self._utterance_count}"
        loop = asyncio.get_running_loop()
        await self._set_state("transcribing", {"utterance_id": utterance_id, "speech_ms": speech_ms})
        # Never let the final transcript overlap an in-flight partial: the
        # partial is invalidated by the generation bump above, and whisper.cpp
        # must not run two transcriptions on the same model concurrently.
        pending_partial = self._partial_task
        if pending_partial is not None and not pending_partial.done():
            await asyncio.gather(pending_partial, return_exceptions=True)
        if not self._session_active:
            return
        if self._transcriber is None:
            try:
                self._transcriber = self._transcriber_factory()
            except Exception as error:
                self._metrics["transcription_errors"] += 1
                await self._publish(
                    rpc.EVT_TRANSCRIPT_ERROR,
                    {"utterance_id": utterance_id, "code": "VOICE_STT_UNAVAILABLE", "message": str(error)},
                )
                await self._set_state("listening")
                return
        try:
            transcript = await loop.run_in_executor(None, self._transcriber.transcribe, audio, SAMPLE_RATE_16K)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            self._metrics["transcription_errors"] += 1
            await self._publish(
                rpc.EVT_TRANSCRIPT_ERROR,
                {"utterance_id": utterance_id, "code": "VOICE_TRANSCRIPTION_FAILED", "message": str(error)},
            )
            if self._session_active:
                await self._set_state("listening")
            return
        if not self._session_active:
            return
        self._metrics["utterances_finalized"] += 1
        self._metrics["transcription_seconds_total"] += float(getattr(transcript, "elapsed_seconds", 0.0))
        text = " ".join(str(getattr(transcript, "text", "")).split())
        await self._set_state("listening")
        if not text or (text.startswith("[") and text.endswith("]")):
            return
        await self._publish(
            rpc.EVT_TRANSCRIPT_FINAL,
            {
                "utterance_id": utterance_id,
                "text": text,
                "audio_seconds": round(float(getattr(transcript, "audio_seconds", len(audio) / SAMPLE_RATE_16K)), 3),
                "elapsed_seconds": round(float(getattr(transcript, "elapsed_seconds", 0.0)), 3),
                "speech_ms": speech_ms,
            },
        )

    # -- partial transcripts ----------------------------------------------------

    async def _maybe_partial(self) -> None:
        c = self._config
        if not c.partial_transcripts or c.partial_interval_seconds <= 0:
            return
        if self._partial_busy or not self._session_active or self._transcriber is None:
            return
        if self._active_speech_epoch() is not None:
            return
        if not self._endpointer.speaking:
            return
        now = time.monotonic()
        if now - self._last_partial_at < c.partial_interval_seconds:
            return
        audio = self._endpointer.snapshot_audio()
        if audio is None or audio.size < int(1.0 * SAMPLE_RATE_16K):
            return
        self._last_partial_at = now
        self._partial_busy = True
        gen = self._partial_gen
        utterance_id = f"utt_{self._utterance_count + 1}"
        self._partial_task = asyncio.create_task(
            self._emit_partial(audio, utterance_id, gen), name="sora-voice-partial"
        )

    async def _emit_partial(self, audio: np.ndarray, utterance_id: str, gen: int) -> None:
        loop = asyncio.get_running_loop()
        try:
            transcriber = self._transcriber
            if transcriber is None:
                return
            transcript = await loop.run_in_executor(None, transcriber.transcribe, audio, SAMPLE_RATE_16K)
            if gen != self._partial_gen or not self._session_active:
                return
            text = " ".join(str(getattr(transcript, "text", "")).split())
            if not text:
                return
            self._metrics["partials_emitted"] += 1
            await self._publish(
                rpc.EVT_TRANSCRIPT_PARTIAL,
                {"utterance_id": utterance_id, "text": text, "audio_seconds": round(audio.size / SAMPLE_RATE_16K, 3)},
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.debug("partial transcript failed", exc_info=True)
        finally:
            self._partial_busy = False
            if self._partial_task is asyncio.current_task():
                self._partial_task = None

    # -- speech production ------------------------------------------------------

    def _create_synthesizer(self, profile: VoiceProfile) -> Synthesizer:
        engine = (profile.engine, profile.checkpoint, profile.preset)
        if self._synthesizer is None or self._synthesizer_engine != engine:
            previous = self._synthesizer
            self._synthesizer = None
            self._synthesizer_engine = None
            unload = getattr(previous, "unload", None)
            if callable(unload):
                try:
                    unload()
                except Exception:
                    logger.debug("previous synthesizer unload failed", exc_info=True)
            self._synthesizer = self._synthesizer_factory(profile)
            self._synthesizer_engine = engine
        return self._synthesizer

    async def _cmd_speak(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not self._session_active or self._output is None or self._synth_queue is None:
            raise rpc.RpcError("VOICE_SESSION_INACTIVE", "Start a voice session before speaking.")
        if self._profile is None:
            raise rpc.RpcError("VOICE_PROFILE_MISSING", "No voice profile is active in the voice worker.")
        epoch = payload.get("epoch")
        if isinstance(epoch, bool) or not isinstance(epoch, int) or epoch < 0:
            raise rpc.RpcError("VOICE_INVALID_EPOCH", "speak requires a non-negative integer 'epoch'.")
        text = payload.get("text")
        if not isinstance(text, str):
            raise rpc.RpcError("VOICE_SPEAK_INVALID", "speak requires a 'text' string.")
        text = " ".join(text.split())
        turn_id = str(payload.get("turn_id") or "")
        chunk_id = str(payload.get("chunk_id") or "")
        delivery = payload.get("delivery") if isinstance(payload.get("delivery"), dict) else {}

        if epoch in self._cancelled_epochs or (self._current_epoch is not None and epoch < self._current_epoch):
            return {"accepted": False, "reason": "stale_epoch", "epoch": epoch}
        if self._current_epoch is not None and epoch > self._current_epoch:
            await self._supersede_current_epoch()
        if not text:
            return {"accepted": False, "reason": "empty", "epoch": epoch}

        self._current_epoch = epoch
        if self._speaking_epoch is None:
            self._speaking_epoch = epoch
        self._epoch_turn.setdefault(epoch, turn_id)
        try:
            speed = float(delivery.get("speed", self._profile.speed))
        except (TypeError, ValueError):
            speed = self._profile.speed
        speed = min(2.0, max(0.5, speed))
        settings = dict(self._profile.generation_settings)
        for key in ("nfe_step", "cfg_strength", "seed"):
            if key in delivery and delivery[key] is not None:
                settings[key] = delivery[key]
        job = _SpeechJob(epoch=epoch, turn_id=turn_id, chunk_id=chunk_id, text=text, speed=speed, settings=settings)
        self._pending_synth[epoch] = self._pending_synth.get(epoch, 0) + 1
        await self._synth_queue.put(job)
        return {"accepted": True, "epoch": epoch, "chunk_id": chunk_id, "queued": self._pending_synth[epoch]}

    async def _cmd_speak_finish(self, payload: dict[str, Any]) -> dict[str, Any]:
        epoch = payload.get("epoch")
        if isinstance(epoch, bool) or not isinstance(epoch, int) or epoch < 0:
            raise rpc.RpcError("VOICE_INVALID_EPOCH", "speak.finish requires a non-negative integer 'epoch'.")
        if epoch in self._ended or epoch in self._cancelled_epochs:
            return {"finished": False, "reason": "epoch_not_active", "epoch": epoch}
        if self._current_epoch is not None and epoch < self._current_epoch:
            return {"finished": False, "reason": "stale_epoch", "epoch": epoch}
        self._finish_sent.add(epoch)
        await self._maybe_finish(epoch)
        return {"finished": True, "epoch": epoch, "pending": self._pending_synth.get(epoch, 0)}

    async def _cmd_speech_cancel(self, payload: dict[str, Any]) -> dict[str, Any]:
        epoch = payload.get("epoch")
        if epoch is None:
            epoch = self._speaking_epoch if self._speaking_epoch is not None else self._current_epoch
        if isinstance(epoch, bool) or not isinstance(epoch, int):
            raise rpc.RpcError("VOICE_INVALID_EPOCH", "speech.cancel requires an integer 'epoch' or an active speech.")
        if epoch in self._ended:
            return {"cancelled": False, "reason": "already_ended", "epoch": epoch}
        reason = str(payload.get("reason") or "cancelled")
        loop = asyncio.get_running_loop()
        output = self._output
        if output is not None and output.has_pending(epoch):
            try:
                await loop.run_in_executor(None, output.clear)
            except Exception:
                logger.debug("output clear failed during cancel", exc_info=True)
        self._drop_queued_jobs(epoch=epoch)
        self._cancelled_epochs.add(epoch)
        self._metrics["cancellations"] += 1
        was_visible = self._state == "speaking"
        if self._session_active and (was_visible or self._speaking_epoch == epoch):
            await self._set_state("listening", {"reason": reason})
        await self._finalize_epoch(epoch, reason, state_after=False)
        if output is not None and self._active_speech_epoch() is None:
            await self._publish(rpc.EVT_AUDIO_LEVEL, {"source": "output", "level": 0.0})
        return {"cancelled": True, "epoch": epoch, "reason": reason}

    async def _supersede_current_epoch(self) -> None:
        epoch = self._speaking_epoch
        if epoch is None or epoch in self._ended:
            return
        loop = asyncio.get_running_loop()
        output = self._output
        if output is not None:
            try:
                await loop.run_in_executor(None, output.clear)
            except Exception:
                logger.debug("output clear failed while superseding", exc_info=True)
        self._drop_queued_jobs(epoch=epoch)
        self._cancelled_epochs.add(epoch)
        await self._finalize_epoch(epoch, "superseded", state_after=False)

    def _drop_queued_jobs(self, *, epoch: int | None) -> None:
        queue = self._synth_queue
        if queue is None:
            return
        kept: list[_SpeechJob] = []
        while True:
            try:
                job = queue.get_nowait()
            except asyncio.QueueEmpty:
                break
            if epoch is None or job.epoch == epoch:
                self._pending_synth[job.epoch] = max(0, self._pending_synth.get(job.epoch, 1) - 1)
                self._metrics["chunks_dropped"] += 1
            else:
                kept.append(job)
        for job in kept:
            queue.put_nowait(job)

    async def _synth_loop(self) -> None:
        loop = asyncio.get_running_loop()
        queue = self._synth_queue
        assert queue is not None
        while True:
            job = await queue.get()
            epoch = job.epoch
            try:
                if epoch in self._ended or epoch in self._cancelled_epochs or (self._current_epoch is not None and epoch < self._current_epoch):
                    self._dec_pending(epoch)
                    self._metrics["chunks_dropped"] += 1
                    continue
                profile = self._profile
                if profile is None:
                    raise _SpeechFailure("VOICE_PROFILE_MISSING", "No voice profile is active.")
                try:
                    synthesizer = self._create_synthesizer(profile)
                except Exception as error:
                    raise _SpeechFailure("VOICE_SYNTHESIS_UNAVAILABLE", f"Speech synthesis could not start: {error}") from error
                synth = await loop.run_in_executor(
                    None,
                    _synthesize_call,
                    synthesizer,
                    job,
                    profile.reference_file,
                    profile.reference_text,
                )
                self._metrics["chunks_synthesized"] += 1
                self._metrics["synthesis_seconds_total"] += float(getattr(synth, "generation_seconds", 0.0))
                if epoch in self._ended or epoch in self._cancelled_epochs or (self._current_epoch is not None and epoch < self._current_epoch):
                    self._metrics["chunks_dropped"] += 1
                    self._dec_pending(epoch)
                    continue
                audio = np.asarray(getattr(synth, "audio"), dtype=np.float32).reshape(-1)
                sample_rate = int(getattr(synth, "sample_rate", 24000))
                volume = float(self._config.output_volume)
                if volume != 1.0:
                    audio = np.clip(audio * volume, -1.0, 1.0).astype(np.float32)
                output = self._output
                if output is None or not self._session_active:
                    self._dec_pending(epoch)
                    continue
                first = epoch not in self._started
                self._started.add(epoch)
                await loop.run_in_executor(None, output.enqueue, audio, sample_rate, epoch)
                if first:
                    self._metrics["speech_responses_started"] += 1
                self._chunks_spoken[epoch] = self._chunks_spoken.get(epoch, 0) + 1
                self._metrics["chunks_enqueued"] += 1
                self._dec_pending(epoch)
                if first:
                    await self._set_state("speaking", {"turn_id": job.turn_id, "epoch": epoch, "chunk_id": job.chunk_id})
                    await self._publish(
                        rpc.EVT_SPEECH_STARTED,
                        {
                            "turn_id": job.turn_id,
                            "epoch": epoch,
                            "chunk_id": job.chunk_id,
                            "audio_seconds": round(float(getattr(synth, "audio_seconds", audio.size / sample_rate)), 3),
                            "generation_seconds": round(float(getattr(synth, "generation_seconds", 0.0)), 3),
                            "sample_rate": sample_rate,
                        },
                    )
                await self._publish(
                    rpc.EVT_AUDIO_LEVEL,
                    {"source": "output", "level": round(min(1.0, float(np.sqrt(np.mean(np.square(audio, dtype=np.float64)))) * 2.0), 4)},
                )
                await self._maybe_finish(epoch)
            except asyncio.CancelledError:
                raise
            except _SpeechFailure as failure:
                self._dec_pending(epoch)
                self._metrics["speech_errors"] += 1
                await self._publish(
                    rpc.EVT_SPEECH_ERROR,
                    {"turn_id": job.turn_id, "epoch": epoch, "chunk_id": job.chunk_id, "code": failure.code, "message": failure.message},
                )
                await self._abort_epoch_after_error(epoch)
            except Exception as exc:  # synthesis backend error (SpeechSynthesisError etc.)
                self._dec_pending(epoch)
                self._metrics["speech_errors"] += 1
                code = str(getattr(exc, "code", "VOICE_SYNTHESIS_FAILED"))
                message = str(getattr(exc, "message", str(exc)))
                await self._publish(
                    rpc.EVT_SPEECH_ERROR,
                    {"turn_id": job.turn_id, "epoch": epoch, "chunk_id": job.chunk_id, "code": code, "message": message},
                )
                await self._abort_epoch_after_error(epoch)

    def _dec_pending(self, epoch: int) -> None:
        self._pending_synth[epoch] = max(0, self._pending_synth.get(epoch, 1) - 1)

    async def _abort_epoch_after_error(self, epoch: int) -> None:
        if epoch in self._ended:
            return
        loop = asyncio.get_running_loop()
        output = self._output
        if output is not None:
            try:
                await loop.run_in_executor(None, output.clear)
            except Exception:
                pass
        self._drop_queued_jobs(epoch=epoch)
        self._cancelled_epochs.add(epoch)
        if self._session_active and self._state == "speaking":
            await self._set_state("listening", {"reason": "speech_error"})
        await self._finalize_epoch(epoch, "error", state_after=False)

    async def _maybe_finish(self, epoch: int) -> None:
        if epoch in self._ended or epoch in self._cancelled_epochs:
            return
        if epoch not in self._finish_sent or epoch not in self._started:
            # Nothing has been spoken for this epoch yet. A finish with no
            # speech is harmless and must not fabricate a speech.ended event.
            return
        if self._pending_synth.get(epoch, 0) > 0:
            return
        output = self._output
        if output is not None and output.has_pending(epoch):
            return
        await self._finalize_epoch(epoch, "completed", state_after=True)

    async def _finalize_epoch(self, epoch: int, reason: str, *, state_after: bool) -> None:
        if epoch in self._ended:
            return
        self._ended.add(epoch)
        if reason in ("interrupted", "cancelled", "superseded", "error", "session_stopped"):
            self._cancelled_epochs.add(epoch)
        self._pending_synth.pop(epoch, None)
        self._finish_sent.discard(epoch)
        if self._speaking_epoch == epoch:
            self._speaking_epoch = None
        if state_after and self._session_active and self._state == "speaking":
            await self._set_state("listening", {"reason": reason})
        turn_id = self._epoch_turn.get(epoch)
        chunks = int(self._chunks_spoken.get(epoch, 0))
        if reason == "completed":
            self._metrics["chunks_spoken"] += chunks
        if reason != "session_stopped":
            await self._publish(
                rpc.EVT_SPEECH_ENDED,
                {"turn_id": turn_id, "epoch": epoch, "reason": reason, "chunks_spoken": chunks},
            )

    # -- output drain notification ---------------------------------------------

    def _on_output_drained(self) -> None:
        """Called from the audio thread when the output queue runs dry."""

        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(self._schedule_drained)
        except RuntimeError:  # pragma: no cover - loop closing during teardown
            pass

    def _schedule_drained(self) -> None:
        if self._drained_scheduled or not self._session_active:
            return
        self._drained_scheduled = True
        asyncio.create_task(self._handle_drained(), name="sora-voice-drained")

    async def _handle_drained(self) -> None:
        self._drained_scheduled = False
        try:
            epoch = self._active_speech_epoch()
            if epoch is None:
                return
            if self._output is not None and self._output.has_pending(epoch):
                return
            await self._maybe_finish(epoch)
        except Exception:  # pragma: no cover - defensive
            logger.exception("voice drain handling failed")

    # -- shutdown ---------------------------------------------------------------

    async def shutdown(self) -> None:
        self._closed = True
        if self._session_active or self._state != "idle":
            try:
                await self._stop_session()
            except Exception:
                logger.debug("voice session stop during shutdown failed", exc_info=True)
        loop = asyncio.get_running_loop()
        for closer in (self._source, self._output):
            if closer is not None:
                try:
                    await loop.run_in_executor(None, closer.stop if hasattr(closer, "stop") else closer.close)
                except Exception:
                    pass


class _SpeechFailure(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _synthesize_call(synthesizer: Synthesizer, job: _SpeechJob, reference_audio: Any, reference_text: str) -> Any:
    return synthesizer.synthesize(
        job.text,
        reference_audio=reference_audio,
        reference_text=reference_text,
        speed=job.speed,
        **job.settings,
    )
