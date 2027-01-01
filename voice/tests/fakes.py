"""Deterministic fakes for the voice worker tests (no audio hardware/models)."""

from __future__ import annotations

import hashlib
import json
import math
import queue
import struct
import threading
import time
import wave
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np


def write_wav(path: Path, seconds: float = 0.12, rate: int = 16000) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    frames = int(rate * seconds)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        samples = b"".join(
            struct.pack("<h", int(4000 * math.sin(2 * math.pi * 220 * i / rate)))
            for i in range(frames)
        )
        handle.writeframes(samples)
    return hashlib.sha256(path.read_bytes()).hexdigest()


def make_profile(data_root: Path, profile_id: str = "voice_test", **overrides: Any) -> dict[str, Any]:
    wav = data_root / "voices" / profile_id / "reference.wav"
    if not wav.is_file():
        write_wav(wav)
    digest = hashlib.sha256(wav.read_bytes()).hexdigest()
    raw: dict[str, Any] = {
        "id": profile_id,
        "name": "Test Voice",
        "version": 1,
        "engine": "f5_tts",
        "checkpoint": "F5TTS_v1_Base",
        "language": "en",
        "reference_audio_path": f"voices/{profile_id}/reference.wav",
        "reference_audio_sha256": digest,
        "reference_text": "A short exact transcript.",
        "license_note": "Synthetic test tone; no human voice.",
        "consent_recorded": True,
        "speed": 1.0,
        "generation_settings": {},
    }
    raw.update(overrides)
    return raw


class FakeSource:
    """Blocking, thread-safe audio source: tests push blocks or leave it silent."""

    samplerate = 16000

    def __init__(self, config: Any = None) -> None:
        self._queue: queue.Queue[np.ndarray | None] = queue.Queue()
        self.started = False
        self.stopped = False
        self.fail_with: Exception | None = None
        self.reads = 0

    def start(self) -> None:
        self.started = True

    def push(self, block: np.ndarray | None) -> None:
        self._queue.put(block)

    def read(self, timeout: float) -> np.ndarray | None:
        self.reads += 1
        if self.fail_with is not None:
            raise self.fail_with
        try:
            return self._queue.get(timeout=min(timeout, 0.02))
        except queue.Empty:
            return None

    def stop(self) -> None:
        self.stopped = True


class FakeEndpointerVad:
    """Probability comes from frame energy: loud frames are speech."""

    def __init__(self) -> None:
        self.loaded = False
        self.resets = 0
        self.calls = 0

    def load(self) -> None:
        self.loaded = True

    def reset(self) -> None:
        self.resets += 1

    def probability(self, frame: np.ndarray) -> float:
        self.calls += 1
        energy = float(np.sqrt(np.mean(np.square(frame, dtype=np.float64))))
        return 0.93 if energy > 0.2 else 0.04


class FakeTranscriber:
    def __init__(self, text: str = "hello sora", elapsed: float = 0.02) -> None:
        self.text = text
        self.elapsed = elapsed
        self.loaded = False
        self.calls: list[tuple[int, int]] = []

    def load(self) -> None:
        self.loaded = True

    def transcribe(self, audio: np.ndarray, sample_rate: int) -> Any:
        self.calls.append((int(audio.size), int(sample_rate)))
        return SimpleNamespace(
            text=self.text,
            segments=[],
            audio_seconds=float(audio.size) / float(sample_rate),
            elapsed_seconds=self.elapsed,
            model_path="fake",
        )


class FakeSynthesizer:
    def __init__(self, *, sample_rate: int = 24000, seconds: float = 0.4) -> None:
        self.sample_rate = sample_rate
        self.seconds = seconds
        self.calls: list[dict[str, Any]] = []
        self.gate: threading.Event | None = None
        self.started = threading.Event()
        self.fail_with: Exception | None = None

    def synthesize(self, text: str, *, reference_audio: Any, reference_text: str, speed: float = 1.0, **settings: Any) -> Any:
        self.calls.append(
            {
                "text": text,
                "reference_audio": str(reference_audio),
                "reference_text": reference_text,
                "speed": speed,
                "settings": dict(settings),
            }
        )
        self.started.set()
        if self.gate is not None:
            self.gate.wait(timeout=5.0)
        if self.fail_with is not None:
            raise self.fail_with
        samples = int(self.sample_rate * self.seconds)
        audio = np.full(samples, 0.25, dtype=np.float32)
        return SimpleNamespace(
            audio=audio,
            sample_rate=self.sample_rate,
            generation_seconds=0.01,
            audio_seconds=self.seconds,
        )

    def unload(self) -> None:
        pass


class FakeOutput:
    """In-memory playback device: queued chunks only play when the test drains."""

    def __init__(self, config: Any = None) -> None:
        self.lock = threading.Lock()
        self.pending: list[tuple[int, np.ndarray, int]] = []
        self.enqueued: list[tuple[int, int]] = []
        self.clears = 0
        self.closed = False
        self.drained = threading.Event()
        self._on_drained: Any = None
        self.played_tokens: list[int] = []

    def set_drained_callback(self, callback: Any) -> None:
        self._on_drained = callback

    def enqueue(self, audio: np.ndarray, samplerate: int, token: int = 0) -> None:
        with self.lock:
            self.pending.append((int(token), np.asarray(audio, dtype=np.float32).copy(), int(samplerate)))
            self.enqueued.append((int(token), int(samplerate)))

    def clear(self) -> None:
        with self.lock:
            self.clears += 1
            self.pending.clear()

    def has_pending(self, token: int | None = None) -> bool:
        with self.lock:
            if token is None:
                return bool(self.pending)
            return any(item[0] == token for item in self.pending)

    def pending_count(self, token: int | None = None) -> int:
        with self.lock:
            if token is None:
                return len(self.pending)
            return sum(1 for item in self.pending if item[0] == token)

    def drain_all(self) -> None:
        """Simulate the audio callback finishing everything queued."""

        with self.lock:
            self.played_tokens.extend(item[0] for item in self.pending)
            self.pending.clear()
        callback = self._on_drained
        if callback is not None:
            callback()

    def drain_in_thread(self) -> threading.Thread:
        thread = threading.Thread(target=self.drain_all, name="fake-output-drain")
        thread.start()
        return thread

    def close(self) -> None:
        self.closed = True
        with self.lock:
            self.pending.clear()


def speech_block(frames: int = 5, amplitude: float = 0.6, frame_samples: int = 512) -> np.ndarray:
    return np.full(frames * frame_samples, amplitude, dtype=np.float32)


def silence_block(frames: int = 5, frame_samples: int = 512) -> np.ndarray:
    return np.zeros(frames * frame_samples, dtype=np.float32)


class Harness:
    """Collects emitted events and wires VoiceService with fakes."""

    def __init__(self, tmp_path: Path, **config_overrides: Any) -> None:
        from sora_voice.voice_service import VoiceService, WorkerConfig

        self.tmp_path = tmp_path
        self.events: list[tuple[str, dict[str, Any]]] = []
        self._waiters: list[tuple[Any, Any]] = []
        self.source = FakeSource()
        self.vad = FakeEndpointerVad()
        self.transcriber = FakeTranscriber()
        self.synthesizer = FakeSynthesizer()
        self.output = FakeOutput()
        values: dict[str, Any] = {
            "partial_transcripts": False,
            "vad_threshold": 0.5,
            "neg_threshold": 0.35,
            "min_speech_ms": 250,
            "confirm_ms": 160,
            "endpoint_silence_ms": 500,
            "pause_tolerance_ms": 500,
            "noise_suppression": False,
            "interruption_sensitivity": 0.65,
        }
        values.update(config_overrides)
        config = WorkerConfig(**values)
        self.service = VoiceService(
            source_factory=lambda _c: self.source,
            vad_factory=lambda: self.vad,
            transcriber_factory=lambda: self.transcriber,
            synthesizer_factory=lambda _profile: self.synthesizer,
            output_factory=lambda _c: self.output,
            data_root=tmp_path,
            device_lister=lambda: {
                "inputs": [{"index": 1, "name": "Test Mic", "hostapi": "test", "max_channels": 1, "default_samplerate": 16000.0}],
                "outputs": [{"index": 2, "name": "Test Speakers", "hostapi": "test", "max_channels": 2, "default_samplerate": 48000.0}],
                "default_input": 1,
                "default_output": 2,
            },
            config=config,
            emit=self._emit,
        )

    async def _emit(self, event: str, payload: dict[str, Any]) -> None:
        self.events.append((event, payload))
        for predicate, waiter in list(self._waiters):
            if predicate(event, payload):
                waiter.set()

    def mark(self) -> int:
        return len(self.events)

    def named(self, event: str, since: int = 0, **match: Any) -> list[dict[str, Any]]:
        found = []
        for name, payload in self.events[since:]:
            if name != event:
                continue
            if all(payload.get(key) == value for key, value in match.items()):
                found.append(payload)
        return found

    async def wait_for(self, event: str, timeout: float = 3.0, since: int = 0, **match: Any) -> dict[str, Any]:
        import asyncio

        for name, payload in self.events[since:]:
            if name == event and all(payload.get(key) == value for key, value in match.items()):
                return payload
        waiter = asyncio.Event()
        entry = (
            lambda name, payload: name == event and all(payload.get(key) == value for key, value in match.items()),
            waiter,
        )
        self._waiters.append(entry)
        try:
            await asyncio.wait_for(waiter.wait(), timeout=timeout)
        finally:
            self._waiters.remove(entry)
        for name, payload in reversed(self.events):
            if name == event and all(payload.get(key) == value for key, value in match.items()):
                return payload
        raise AssertionError(f"event {event} was not captured")

    async def start(self, activate_profile: bool = True) -> None:
        from sora_voice import rpc

        await self.service.handle_command(rpc.CMD_SESSION_START, {})
        await self.wait_for("state.changed", state="listening")
        if activate_profile:
            await self.service.handle_command(rpc.CMD_PROFILE_ACTIVATE, {"profile": make_profile(self.tmp_path)})

    async def feed(self, block: np.ndarray) -> None:
        await self.service.process_audio(block)

    async def stop(self) -> None:
        from sora_voice import rpc

        await self.service.handle_command(rpc.CMD_SESSION_STOP, {})
        await self.service.shutdown()


async def wait_until(predicate: Any, timeout: float = 3.0, interval: float = 0.01) -> None:
    import asyncio

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        await asyncio.sleep(interval)
    if not predicate():
        raise AssertionError("condition was not reached before timeout")
