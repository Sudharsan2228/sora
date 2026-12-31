"""Microphone capture with pre-roll buffer.

Uses PortAudio via ``sounddevice``. All public functions are synchronous; the
future Voice Worker RPC layer runs them outside the asyncio loop. Audio is
float32 mono in the range [-1, 1] at ``samplerate`` (default 16 kHz, the rate
Silero VAD and whisper.cpp expect).
"""

from __future__ import annotations

import queue
import threading
import time
from collections import deque
from dataclasses import dataclass

import numpy as np


class AudioCaptureError(RuntimeError):
    """No input device is available or the stream could not be opened."""


@dataclass(frozen=True)
class AudioDevice:
    index: int
    name: str
    max_input_channels: int
    default_samplerate: float
    hostapi: str


@dataclass
class CaptureStatus:
    overflowed: bool = False
    underflowed: bool = False


def _sounddevice():
    try:
        import sounddevice as sd
    except Exception as error:  # pragma: no cover - environment specific
        raise AudioCaptureError(f"Audio backend unavailable: {error}") from error
    return sd


def resample_linear(audio: np.ndarray, source_rate: int, target_rate: int) -> np.ndarray:
    """Linear resampling for small rate conversions (e.g. 48 kHz -> 16 kHz)."""

    if source_rate == target_rate:
        return np.asarray(audio, dtype=np.float32)
    samples = np.asarray(audio, dtype=np.float32).reshape(-1)
    if samples.size == 0:
        return samples
    duration = samples.size / float(source_rate)
    target_count = max(1, int(round(duration * target_rate)))
    source_positions = np.arange(samples.size, dtype=np.float64)
    target_positions = np.linspace(0.0, samples.size - 1, target_count, dtype=np.float64)
    return np.interp(target_positions, source_positions, samples).astype(np.float32)


def list_input_devices() -> list[AudioDevice]:
    """Return every device that exposes at least one input channel."""

    sd = _sounddevice()
    devices: list[AudioDevice] = []
    hostapis = sd.query_hostapis()
    for index, info in enumerate(sd.query_devices()):
        if int(info.get("max_input_channels", 0)) < 1:
            continue
        api_index = int(info.get("hostapi", 0))
        api_name = hostapis[api_index]["name"] if 0 <= api_index < len(hostapis) else "unknown"
        devices.append(
            AudioDevice(
                index=index,
                name=str(info.get("name", f"device-{index}")),
                max_input_channels=int(info.get("max_input_channels", 0)),
                default_samplerate=float(info.get("default_samplerate", 0.0)),
                hostapi=str(api_name),
            )
        )
    return devices


def default_input_device() -> int | None:
    """Return the default input device index, or ``None`` when there is none."""

    sd = _sounddevice()
    try:
        default = sd.default.device
        candidate = default[0] if isinstance(default, (list, tuple)) else default
        if candidate is not None and int(candidate) >= 0:
            return int(candidate)
    except Exception:  # pragma: no cover - defensive around PortAudio state
        pass
    inputs = list_input_devices()
    return inputs[0].index if inputs else None


class MicrophoneCapture:
    """A live mono microphone stream with a small pre-roll ring buffer.

    ``samplerate`` is the rate callers receive. If the device cannot open that
    rate directly, capture falls back to the device default and resamples.
    """

    def __init__(
        self,
        *,
        samplerate: int = 16000,
        block_ms: int = 32,
        device: int | str | None = None,
        preroll_ms: int = 500,
    ) -> None:
        if samplerate <= 0 or block_ms <= 0 or preroll_ms < 0:
            raise ValueError("samplerate, block_ms and preroll_ms must be positive")
        self.samplerate = int(samplerate)
        self.block_ms = int(block_ms)
        self.device = device
        self.preroll_ms = int(preroll_ms)
        self.capture_samplerate = int(samplerate)
        self.status = CaptureStatus()
        self._queue: queue.Queue[np.ndarray] = queue.Queue()
        self._preroll: deque[np.ndarray] = deque(maxlen=max(1, int(np.ceil(preroll_ms / block_ms))))
        self._lock = threading.Lock()
        self._stream = None

    @property
    def block_size(self) -> int:
        return max(1, int(round(self.capture_samplerate * self.block_ms / 1000.0)))

    def _callback(self, indata, frames, time_info, status) -> None:  # noqa: ANN001
        if status:
            if getattr(status, "overflow", False):
                self.status.overflowed = True
            if getattr(status, "underflow", False):
                self.status.underflowed = True
        chunk = np.array(indata[:, 0], dtype=np.float32, copy=True)
        if self.capture_samplerate != self.samplerate:
            chunk = resample_linear(chunk, self.capture_samplerate, self.samplerate)
        with self._lock:
            self._preroll.append(chunk)
        self._queue.put(chunk)

    def start(self) -> None:
        """Open the input stream. Raises :class:`AudioCaptureError` on failure."""

        if self._stream is not None:
            return
        sd = _sounddevice()
        attempts = [self.samplerate]
        try:
            info = sd.query_devices(self.device, "input")
            device_default = int(round(float(info.get("default_samplerate", self.samplerate))))
        except Exception:
            device_default = self.samplerate
        if device_default not in attempts:
            attempts.append(device_default)

        last_error: Exception | None = None
        for rate in attempts:
            try:
                self.capture_samplerate = int(rate)
                stream = sd.InputStream(
                    samplerate=self.capture_samplerate,
                    channels=1,
                    dtype="float32",
                    blocksize=self.block_size,
                    device=self.device,
                    callback=self._callback,
                )
                stream.start()
                self._stream = stream
                self.status = CaptureStatus()
                return
            except Exception as error:  # PortAudioError and friends
                last_error = error
        raise AudioCaptureError(
            f"Could not open microphone stream at {attempts} Hz: {last_error}"
        )

    def read(self, timeout: float = 1.0) -> np.ndarray:
        """Return the next block of mono float32 audio at ``self.samplerate``."""

        if self._stream is None:
            raise AudioCaptureError("Microphone capture is not started.")
        try:
            return self._queue.get(timeout=timeout)
        except queue.Empty as error:
            raise AudioCaptureError(
                f"No microphone audio arrived within {timeout:.2f}s."
            ) from error

    def preroll(self) -> np.ndarray:
        """Return the buffered audio immediately preceding the latest block."""

        with self._lock:
            if not self._preroll:
                return np.zeros(0, dtype=np.float32)
            return np.concatenate(list(self._preroll))

    def capture(self, seconds: float) -> np.ndarray:
        """Capture ``seconds`` of audio and return it as one float32 array."""

        if seconds <= 0:
            raise ValueError("seconds must be positive")
        if self._stream is None:
            self.start()
        target = int(round(seconds * self.samplerate))
        chunks: list[np.ndarray] = []
        collected = 0
        while collected < target:
            chunk = self.read(timeout=max(1.0, seconds))
            chunks.append(chunk)
            collected += chunk.size
        return np.concatenate(chunks)[:target].astype(np.float32)

    def stop(self) -> None:
        stream = self._stream
        self._stream = None
        if stream is not None:
            try:
                stream.stop()
            finally:
                stream.close()
        while not self._queue.empty():
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break

    def close(self) -> None:
        self.stop()

    def __enter__(self) -> "MicrophoneCapture":
        self.start()
        return self

    def __exit__(self, *exc_info) -> None:  # noqa: ANN002
        self.close()


def capture_for(seconds: float, **kwargs) -> np.ndarray:  # noqa: ANN003
    """Convenience helper: capture a fixed duration and close the device."""

    with MicrophoneCapture(**kwargs) as microphone:
        return microphone.capture(seconds)


def rms_level(audio: np.ndarray) -> float:
    if audio.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(np.square(audio, dtype=np.float64))))


def wait_until(predicate, timeout: float, interval: float = 0.02) -> bool:  # noqa: ANN001
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return bool(predicate())
