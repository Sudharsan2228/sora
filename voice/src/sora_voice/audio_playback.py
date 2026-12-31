"""Queued PCM playback with immediate stop, fade and level reporting.

``SoundDeviceOutput`` owns one PortAudio output stream. Speech chunks are
enqueued as float32 mono arrays tagged with the turn epoch; a PortAudio
callback thread drains them in order and reports when the queue runs dry.
``clear()`` empties the queue and silences the stream immediately, which is
what barge-in and ``speech.cancel`` need.

The output never decides *what* to say: the Core supplies finalized text and
the worker's synthesizer turns it into audio chunks.
"""

from __future__ import annotations

import threading
from collections import deque
from typing import Callable, Protocol

import numpy as np

from sora_voice.audio_capture import resample_linear


class AudioOutputError(RuntimeError):
    """Playback device unavailable or the stream could not be opened."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class AudioOutput(Protocol):
    def enqueue(self, audio: np.ndarray, samplerate: int, token: int = 0) -> None: ...
    def clear(self) -> None: ...
    def has_pending(self, token: int | None = None) -> bool: ...
    def set_drained_callback(self, callback: Callable[[], None] | None) -> None: ...
    def close(self) -> None: ...


def _sounddevice():
    try:
        import sounddevice as sd
    except Exception as error:  # pragma: no cover - environment specific
        raise AudioOutputError("AUDIO_BACKEND_UNAVAILABLE", f"Audio output backend unavailable: {error}") from error
    return sd


class SoundDeviceOutput:
    """Real-time output stream backed by ``sounddevice``.

    Chunks are resampled to the output stream's rate when enqueued, so the
    audio callback only copies samples. A short fade-in is applied to each
    chunk that starts playback; ``clear()`` drops queued audio and silences
    the stream at once.
    """

    def __init__(self, *, device: int | str | None = None, fade_ms: int = 12) -> None:
        self.device = device
        self.fade_ms = max(0, int(fade_ms))
        self._lock = threading.Lock()
        self._chunks: deque[tuple[int, np.ndarray]] = deque()
        self._current: np.ndarray | None = None
        self._position = 0
        self._current_token: int | None = None
        self._was_busy = False
        self._stream = None
        self._stream_rate = 0
        self._on_drained: Callable[[], None] | None = None
        self._last_level = 0.0
        self.played_seconds = 0.0

    # -- API used by the pipeline ----------------------------------------------

    def set_drained_callback(self, callback: Callable[[], None] | None) -> None:
        self._on_drained = callback

    @property
    def last_level(self) -> float:
        return self._last_level

    def enqueue(self, audio: np.ndarray, samplerate: int, token: int = 0) -> None:
        samples = np.asarray(audio, dtype=np.float32).reshape(-1)
        if samples.size == 0:
            return
        self._ensure_stream(int(samplerate))
        if int(samplerate) != self._stream_rate:
            samples = resample_linear(samples, int(samplerate), self._stream_rate)
        with self._lock:
            self._chunks.append((int(token), samples.copy()))
            self._was_busy = True

    def clear(self) -> None:
        """Drop everything queued and silence the output immediately."""

        with self._lock:
            self._chunks.clear()
            self._current = None
            self._position = 0
            self._current_token = None
            self._was_busy = False
            self._last_level = 0.0

    def has_pending(self, token: int | None = None) -> bool:
        with self._lock:
            if token is None:
                return bool(self._chunks) or self._current is not None
            if self._current is not None and self._current_token == token:
                return True
            return any(chunk_token == token for chunk_token, _ in self._chunks)

    def close(self) -> None:
        with self._lock:
            self._chunks.clear()
            self._current = None
            self._was_busy = False
        stream = self._stream
        self._stream = None
        self._stream_rate = 0
        if stream is not None:
            try:
                stream.stop()
            finally:
                stream.close()

    # -- internals --------------------------------------------------------------

    def _ensure_stream(self, samplerate: int) -> None:
        if samplerate <= 0:
            raise AudioOutputError("AUDIO_RATE_INVALID", "Output sample rate must be positive.")
        if self._stream is not None and self._stream_rate == samplerate:
            return
        sd = _sounddevice()
        old = self._stream
        self._stream = None
        if old is not None:
            try:
                old.stop()
                old.close()
            except Exception:  # pragma: no cover - device change race
                pass
        try:
            stream = sd.OutputStream(
                samplerate=samplerate,
                channels=1,
                dtype="float32",
                blocksize=0,
                device=self.device,
                callback=self._callback,
            )
            stream.start()
        except Exception as error:
            raise AudioOutputError(
                "AUDIO_OUTPUT_OPEN_FAILED", f"Could not open the audio output device: {error}"
            ) from error
        self._stream = stream
        self._stream_rate = int(samplerate)

    def _apply_fade(self, chunk: np.ndarray) -> np.ndarray:
        if self.fade_ms <= 0 or chunk.size == 0:
            return chunk
        fade = min(chunk.size, int(self._stream_rate * self.fade_ms / 1000))
        if fade <= 0:
            return chunk
        faded = chunk.copy()
        faded[:fade] *= np.linspace(0.0, 1.0, fade, dtype=np.float32)
        return faded

    def _callback(self, outdata, frames, time_info, status) -> None:  # noqa: ANN001
        drained = False
        with self._lock:
            out = outdata[:, 0]
            out.fill(0.0)
            written = 0
            while written < frames:
                if self._current is None:
                    if not self._chunks:
                        break
                    token, chunk = self._chunks.popleft()
                    self._current_token = token
                    self._current = self._apply_fade(chunk)
                    self._position = 0
                take = min(self._current.size - self._position, frames - written)
                piece = self._current[self._position : self._position + take]
                out[written : written + take] = piece
                if piece.size:
                    self._last_level = float(np.sqrt(np.mean(np.square(piece, dtype=np.float64))))
                    self.played_seconds += piece.size / float(self._stream_rate)
                written += take
                self._position += take
                if self._position >= self._current.size:
                    self._current = None
                    self._position = 0
                    self._current_token = None
            if self._current is None and not self._chunks and self._was_busy:
                self._was_busy = False
                self._last_level = 0.0
                drained = True
        if drained and self._on_drained is not None:
            try:
                self._on_drained()
            except Exception:  # pragma: no cover - never raise inside the audio callback
                pass
