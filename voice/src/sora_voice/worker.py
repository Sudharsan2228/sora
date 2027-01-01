"""SORA Voice Worker process.

Run with ``python -m sora_voice.worker --port <port>``. The Core picks a free
loopback port and a random per-launch token, passes the token only through the
``SORA_VOICE_TOKEN`` environment variable, then connects and authenticates
with a ``hello`` frame. Real audio devices, Silero VAD, whisper.cpp and
F5-TTS are created lazily on first use so the worker starts even when a model
or device is missing; failures are reported as explicit RPC error codes.

This module imports no SORA Core modules (separate environment boundary).
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import math
import os
import signal
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np

from sora_voice import __version__, rpc
from sora_voice.audio_capture import (
    AudioCaptureError,
    MicrophoneCapture,
    list_input_devices,
    rms_level,
)
from sora_voice.audio_playback import AudioOutputError, SoundDeviceOutput
from sora_voice.voice_configuration import default_data_root
from sora_voice.voice_service import VoiceService, WorkerConfig

logger = logging.getLogger("sora_voice.worker")


# --------------------------------------------------------------------------- #
# Real adapters
# --------------------------------------------------------------------------- #


class MicSource:
    """``AudioSource`` over :class:`MicrophoneCapture` with timeout-as-None reads."""

    def __init__(self, config: WorkerConfig) -> None:
        self.samplerate = 16000
        self._capture = MicrophoneCapture(
            samplerate=16000,
            block_ms=32,
            device=config.input_device,
            preroll_ms=0,
        )

    def start(self) -> None:
        self._capture.start()

    def read(self, timeout: float) -> np.ndarray | None:
        try:
            return self._capture.read(timeout=timeout)
        except AudioCaptureError as error:
            if "No microphone audio arrived" in str(error):
                return None
            raise

    def stop(self) -> None:
        self._capture.stop()


def list_audio_devices() -> dict[str, Any]:
    inputs = [
        {
            "index": device.index,
            "name": device.name,
            "hostapi": device.hostapi,
            "max_channels": device.max_input_channels,
            "default_samplerate": device.default_samplerate,
        }
        for device in list_input_devices()
    ]
    outputs: list[dict[str, Any]] = []
    try:
        import sounddevice as sd

        hostapis = sd.query_hostapis()
        default_output = sd.default.device[1] if isinstance(sd.default.device, (list, tuple)) else None
        for index, info in enumerate(sd.query_devices()):
            if int(info.get("max_output_channels", 0)) < 1:
                continue
            api_index = int(info.get("hostapi", 0))
            outputs.append(
                {
                    "index": index,
                    "name": str(info.get("name", f"device-{index}")),
                    "hostapi": str(hostapis[api_index]["name"]) if 0 <= api_index < len(hostapis) else "unknown",
                    "max_channels": int(info.get("max_output_channels", 0)),
                    "default_samplerate": float(info.get("default_samplerate", 0.0)),
                }
            )
    except Exception:  # pragma: no cover - no output backend
        default_output = None
    try:
        import sounddevice as sd

        default_input = sd.default.device[0] if isinstance(sd.default.device, (list, tuple)) else None
    except Exception:  # pragma: no cover
        default_input = None
    return {
        "inputs": inputs,
        "outputs": outputs,
        "default_input": int(default_input) if default_input is not None and int(default_input) >= 0 else None,
        "default_output": int(default_output) if default_output is not None and int(default_output) >= 0 else None,
    }


def whisper_model_path(data_root: Path, name: str) -> Path:
    return data_root / "models" / "whisper" / f"ggml-{name}.bin"


# --------------------------------------------------------------------------- #
# Environment configuration
# --------------------------------------------------------------------------- #


def _env_bool(env: dict[str, str], key: str, default: bool) -> bool:
    value = env.get(key)
    if value is None:
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def _env_number(env: dict[str, str], key: str, default: float, kind: type = float) -> Any:
    value = env.get(key)
    if value is None or not value.strip():
        return default
    try:
        number = float(value)
    except ValueError:
        return default
    if not math.isfinite(number):
        return default
    return kind(number)


def config_from_env(env: dict[str, str] | None = None) -> WorkerConfig:
    source = dict(os.environ if env is None else env)
    device_input = source.get("SORA_VOICE_INPUT_DEVICE") or None
    if device_input is not None:
        device_input = int(device_input) if device_input.lstrip("-").isdigit() else device_input
    device_output = source.get("SORA_VOICE_OUTPUT_DEVICE") or None
    if device_output is not None:
        device_output = int(device_output) if device_output.lstrip("-").isdigit() else device_output
    echo_mode = source.get("SORA_VOICE_ECHO_MODE", "headset").strip().lower()
    defaults = WorkerConfig()
    vad_threshold = min(0.99, max(0.01, _env_number(source, "SORA_VOICE_VAD_THRESHOLD", defaults.vad_threshold, float)))
    neg_threshold = min(0.99, max(0.01, _env_number(source, "SORA_VOICE_NEG_THRESHOLD", defaults.neg_threshold, float)))
    if neg_threshold > vad_threshold:
        vad_threshold, neg_threshold = defaults.vad_threshold, defaults.neg_threshold
    return WorkerConfig(
        barge_in_enabled=_env_bool(source, "SORA_VOICE_BARGE_IN_ENABLED", True),
        echo_mode=echo_mode if echo_mode in ("headset", "speaker") else "headset",
        echo_guard_ms=max(0, _env_number(source, "SORA_VOICE_ECHO_GUARD_MS", defaults.echo_guard_ms, int)),
        vad_threshold=vad_threshold,
        neg_threshold=neg_threshold,
        min_speech_ms=max(0, _env_number(source, "SORA_VOICE_MIN_SPEECH_MS", defaults.min_speech_ms, int)),
        confirm_ms=max(0, _env_number(source, "SORA_VOICE_CONFIRM_MS", defaults.confirm_ms, int)),
        endpoint_silence_ms=max(0, _env_number(source, "SORA_VOICE_ENDPOINT_SILENCE_MS", defaults.endpoint_silence_ms, int)),
        preroll_ms=max(0, _env_number(source, "SORA_VOICE_PREROLL_MS", defaults.preroll_ms, int)),
        max_utterance_seconds=min(
            600.0, max(1.0, _env_number(source, "SORA_VOICE_MAX_UTTERANCE_SECONDS", defaults.max_utterance_seconds, float))
        ),
        partial_transcripts=_env_bool(source, "SORA_VOICE_PARTIAL_TRANSCRIPTS", True),
        partial_interval_seconds=max(
            0.0,
            _env_number(source, "SORA_VOICE_PARTIAL_INTERVAL_SECONDS", defaults.partial_interval_seconds, float),
        ),
        output_volume=min(
            1.5, max(0.0, _env_number(source, "SORA_VOICE_OUTPUT_VOLUME", defaults.output_volume, float))
        ),
        input_device=device_input,
        output_device=device_output,
    )


def build_real_service(config: WorkerConfig | None = None, *, data_root: Path | None = None) -> VoiceService:
    env = os.environ
    root = data_root if data_root is not None else default_data_root()
    cfg = config or config_from_env(dict(env))
    whisper_name = env.get("SORA_VOICE_WHISPER_MODEL", "base.en")
    whisper_threads = int(env.get("SORA_VOICE_WHISPER_THREADS", "4"))
    language = env.get("SORA_VOICE_LANGUAGE", "en")
    tts_device = env.get("SORA_VOICE_TORCH_DEVICE", "cuda")
    tts_model = env.get("SORA_VOICE_TTS_MODEL", "F5TTS_v1_Base")

    def make_transcriber():
        from sora_voice.speech_recognition import WhisperCppTranscriber

        return WhisperCppTranscriber(
            whisper_model_path(root, whisper_name), n_threads=whisper_threads, language=language
        )

    def make_synthesizer(profile):
        if profile.engine == "kokoro":
            from sora_voice.speech_synthesis.kokoro import KokoroSynthesizer

            return KokoroSynthesizer(root / "models" / "kokoro", profile.preset or "af_heart")
        from sora_voice.speech_synthesis.f5_tts import F5TTSSynthesizer

        return F5TTSSynthesizer(device=tts_device, model=tts_model)

    def make_vad():
        from sora_voice.streaming_vad import SileroFrameVad

        return SileroFrameVad(threshold=cfg.vad_threshold)

    def make_source(c: WorkerConfig):
        return MicSource(c)

    def make_output(c: WorkerConfig):
        try:
            return SoundDeviceOutput(device=c.output_device)
        except AudioOutputError:
            raise

    return VoiceService(
        source_factory=make_source,
        vad_factory=make_vad,
        transcriber_factory=make_transcriber,
        synthesizer_factory=make_synthesizer,
        output_factory=make_output,
        data_root=root,
        device_lister=list_audio_devices,
        config=cfg,
    )


# --------------------------------------------------------------------------- #
# Authenticated JSON-lines RPC server
# --------------------------------------------------------------------------- #


class WorkerRpcServer:
    def __init__(
        self,
        service: VoiceService,
        token: str,
        *,
        host: str = "127.0.0.1",
        port: int = 0,
        version: str = __version__,
    ) -> None:
        if not token:
            raise ValueError("Voice Worker requires a non-empty token")
        self.service = service
        self.token = token
        self.host = host
        self.requested_port = port
        self.version = version
        self._server: asyncio.AbstractServer | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._write_lock = asyncio.Lock()
        self._shutdown = asyncio.Event()
        self._client_connected = asyncio.Event()

    @property
    def port(self) -> int:
        if self._server is None or not self._server.sockets:
            return 0
        return int(self._server.sockets[0].getsockname()[1])

    async def start(self) -> int:
        self._server = await asyncio.start_server(self._handle_client, self.host, self.requested_port)
        return self.port

    async def _write(self, writer: asyncio.StreamWriter, message: dict[str, Any]) -> None:
        async with self._write_lock:
            await rpc.write_message(writer, message)

    async def _emit(self, event: str, payload: dict[str, Any]) -> None:
        writer = self._writer
        if writer is None or writer.is_closing():
            return
        try:
            await self._write(writer, rpc.event_message(event, payload))
        except Exception:
            logger.debug("voice event %s dropped: client unavailable", event, exc_info=True)

    async def _handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            if self._writer is not None:
                await self._write(
                    writer,
                    {"type": "error", "error": {"code": "RPC_BUSY", "message": "The voice worker already has a client.", "retryable": True}},
                )
                return
            try:
                hello = await rpc.read_message(reader, timeout=10.0)
            except rpc.RpcError as error:
                await self._write(writer, {"type": "error", "error": error.to_dict()})
                return
            if hello is None:
                return
            if hello.get("type") != rpc.CMD_HELLO or not rpc.tokens_match(self.token, hello.get("token")):
                await self._write(
                    writer,
                    {"type": "error", "error": {"code": "RPC_AUTH_FAILED", "message": "Voice Worker authentication failed.", "retryable": False}},
                )
                return
            if int(hello.get("protocol", 0)) != rpc.PROTOCOL_VERSION:
                await self._write(
                    writer,
                    {"type": "error", "error": {"code": "RPC_PROTOCOL_MISMATCH", "message": "Voice Worker protocol version mismatch.", "retryable": False}},
                )
                return
            self._writer = writer
            self.service.set_emitter(self._emit)
            self._client_connected.set()
            await self._write(
                writer,
                rpc.hello_ack(
                    self.version,
                    {
                        "streaming_tts": True,
                        "barge_in": {"headset": True, "speaker": False},
                        "wake_word": False,
                        "push_to_talk": True,
                        "devices": True,
                        "partial_transcripts": True,
                        "echo_cancellation": False,
                    },
                ),
            )
            while True:
                try:
                    message = await rpc.read_message(reader)
                except rpc.RpcError as error:
                    await self._write(writer, {"type": "error", "error": error.to_dict()})
                    continue
                if message is None:
                    break
                command_id = message.get("id")
                command = message.get("type")
                payload = message.get("payload")
                if not isinstance(command, str):
                    await self._write(writer, rpc.error_reply(command_id, rpc.RpcError("RPC_INVALID_FRAME", "Command frame needs a string 'type'.")))
                    continue
                try:
                    result = await self.service.handle_command(command, payload)
                    reply = rpc.command_reply(command_id, result)
                except rpc.RpcError as error:
                    reply = rpc.error_reply(command_id, error)
                except Exception as error:  # pragma: no cover - unexpected backend bug
                    logger.exception("voice command %s failed", command)
                    reply = rpc.error_reply(command_id, rpc.RpcError("RPC_INTERNAL_ERROR", f"Voice Worker error: {error}", retryable=True))
                await self._write(writer, reply)
                if command == rpc.CMD_SHUTDOWN:
                    self._shutdown.set()
                    break
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        except Exception:  # pragma: no cover - defensive around the connection
            logger.exception("voice RPC connection failed")
        finally:
            if self._writer is writer:
                self._writer = None
                self.service.set_emitter(None)
                # Losing the Core connection must release the microphone and
                # stop any speech: a disconnected worker never keeps listening.
                try:
                    await self.service.handle_command(rpc.CMD_SESSION_STOP, {})
                except Exception:
                    logger.debug("voice session stop after client disconnect failed", exc_info=True)
            try:
                await writer.drain()
            except Exception:
                pass
            try:
                writer.close()
            except Exception:
                pass

    async def wait_shutdown(self) -> None:
        await self._shutdown.wait()

    async def wait_for_client(self, timeout: float | None = None) -> bool:
        try:
            await asyncio.wait_for(self._client_connected.wait(), timeout=timeout)
            return True
        except asyncio.TimeoutError:
            return False

    async def close(self) -> None:
        self._writer = None
        self.service.set_emitter(None)
        if self._server is not None:
            self._server.close()
            try:
                await self._server.wait_closed()
            except Exception:
                pass
            self._server = None


async def serve(port: int, token: str, *, service: VoiceService | None = None, host: str = "127.0.0.1", print_ready: bool = True) -> None:
    service = service or build_real_service()
    server = WorkerRpcServer(service, token, host=host, port=port)
    actual_port = await server.start()
    if print_ready:
        print(f"SORA_VOICE_LISTENING host={host} port={actual_port}", flush=True)
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signal_name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, signal_name, None)
        if sig is not None:
            try:
                loop.add_signal_handler(sig, stop_event.set)
            except (NotImplementedError, RuntimeError):  # pragma: no cover - Windows
                pass
    shutdown_task = asyncio.create_task(server.wait_shutdown(), name="sora-voice-shutdown")
    stop_task = asyncio.create_task(stop_event.wait(), name="sora-voice-signal")
    done, pending = await asyncio.wait({shutdown_task, stop_task}, return_when=asyncio.FIRST_COMPLETED)
    for task in pending:
        task.cancel()
    await asyncio.gather(*pending, return_exceptions=True)
    await server.close()
    await service.shutdown()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="sora-voice-worker", description="SORA local Voice Worker (loopback JSON-lines RPC).")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--log-level", default=os.environ.get("SORA_VOICE_LOG_LEVEL", "INFO"))
    args = parser.parse_args(argv)
    logging.basicConfig(level=getattr(logging, str(args.log_level).upper(), logging.INFO), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    token = os.environ.get("SORA_VOICE_TOKEN", "")
    if not token:
        print("SORA_VOICE_TOKEN is required (passed by SORA Core through the environment).", file=sys.stderr)
        return 2
    if not 0 <= args.port <= 65535:
        print("Port must be between 0 and 65535.", file=sys.stderr)
        return 2
    try:
        asyncio.run(serve(args.port, token, host=args.host))
    except KeyboardInterrupt:  # pragma: no cover
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
