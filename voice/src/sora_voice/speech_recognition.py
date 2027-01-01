"""whisper.cpp speech recognition adapter.

Models are explicit local files (ggml format); nothing is downloaded at
runtime unless the caller invokes :func:`ensure_whisper_model` during setup.
The transcriber accepts float32 mono audio and resamples to whisper.cpp's
16 kHz input; audio decoding uses soundfile so no ffmpeg binary is required for
WAV input.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from sora_voice.audio_capture import resample_linear

WHISPER_SAMPLE_RATE = 16000


class SpeechRecognitionError(RuntimeError):
    """The whisper.cpp model could not be loaded or transcription failed."""


@dataclass(frozen=True)
class TranscriptSegment:
    start_seconds: float
    end_seconds: float
    text: str


@dataclass(frozen=True)
class Transcript:
    text: str
    segments: tuple[TranscriptSegment, ...]
    audio_seconds: float
    elapsed_seconds: float
    model_path: str

    @property
    def real_time_factor(self) -> float:
        return self.elapsed_seconds / self.audio_seconds if self.audio_seconds > 0 else 0.0


def load_audio_16k(path: str | Path) -> tuple[np.ndarray, int]:
    """Read an audio file with soundfile and return mono 16 kHz float32 audio."""

    import soundfile as sf

    data, samplerate = sf.read(str(path), dtype="float32", always_2d=True)
    mono = data.mean(axis=1).astype(np.float32) if data.shape[1] > 1 else data[:, 0].astype(np.float32)
    if samplerate != WHISPER_SAMPLE_RATE:
        mono = resample_linear(mono, int(samplerate), WHISPER_SAMPLE_RATE)
    return mono, WHISPER_SAMPLE_RATE


def ensure_whisper_model(name: str, models_dir: str | Path) -> Path:
    """Download a whisper.cpp ggml model into ``models_dir`` during setup.

    Returns the model path. Existing files are reused without network access.
    """

    directory = Path(models_dir)
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f"ggml-{name}.bin"
    if target.is_file() and target.stat().st_size > 0:
        return target
    from pywhispercpp.constants import AVAILABLE_MODELS

    if name not in AVAILABLE_MODELS:
        raise SpeechRecognitionError(
            f"Unknown whisper.cpp model '{name}'. Available: {', '.join(AVAILABLE_MODELS)}"
        )
    from pywhispercpp.utils import download_model

    downloaded = download_model(name, download_dir=str(directory))
    if not downloaded:
        raise SpeechRecognitionError(f"Failed to download whisper.cpp model '{name}'.")
    path = Path(downloaded)
    if not path.is_file():
        raise SpeechRecognitionError(f"whisper.cpp download did not create {path}.")
    return path


class WhisperCppTranscriber:
    """CPU transcription through pywhispercpp (whisper.cpp bindings)."""

    def __init__(
        self,
        model_path: str | Path,
        *,
        n_threads: int = 4,
        language: str = "en",
        load_timeout: float | None = None,  # reserved for future worker supervision
    ) -> None:
        self.model_path = Path(model_path)
        if not self.model_path.is_file():
            raise SpeechRecognitionError(
                f"whisper.cpp model file not found: {self.model_path}. "
                "Run ensure_whisper_model() during setup."
            )
        self.n_threads = int(n_threads)
        self.language = language
        self._model = None
        self.load_seconds = 0.0
        # whisper.cpp contexts and their ggml backend schedulers are not
        # thread-safe. A partial transcript running concurrently with the final
        # transcript used to abort the worker with GGML_ASSERT(!sched->is_alloc)
        # / access violation, so every native load/transcribe/close is
        # serialized through this re-entrant lock.
        self._lock = threading.RLock()

    @property
    def loaded(self) -> bool:
        return self._model is not None

    def load(self) -> None:
        with self._lock:
            if self._model is not None:
                return
            try:
                from pywhispercpp.model import Model
            except Exception as error:  # pragma: no cover - environment specific
                raise SpeechRecognitionError(
                    f"pywhispercpp is not available: {error}"
                ) from error
            started = time.perf_counter()
            try:
                self._model = Model(
                    str(self.model_path),
                    n_threads=self.n_threads,
                    print_progress=False,
                    print_realtime=False,
                    print_timestamps=False,
                    redirect_whispercpp_logs_to=None,
                )
            except Exception as error:
                raise SpeechRecognitionError(
                    f"Could not load whisper.cpp model {self.model_path}: {error}"
                ) from error
            self.load_seconds = time.perf_counter() - started

    def transcribe_file(self, path: str | Path) -> Transcript:
        audio, _ = load_audio_16k(path)
        return self.transcribe(audio, sample_rate=WHISPER_SAMPLE_RATE)

    def transcribe(self, audio: np.ndarray, sample_rate: int = WHISPER_SAMPLE_RATE) -> Transcript:
        with self._lock:
            self.load()
            samples = np.asarray(audio, dtype=np.float32).reshape(-1)
            if samples.size == 0:
                raise SpeechRecognitionError("Cannot transcribe empty audio.")
            if sample_rate != WHISPER_SAMPLE_RATE:
                samples = resample_linear(samples, int(sample_rate), WHISPER_SAMPLE_RATE)
            audio_seconds = samples.size / float(WHISPER_SAMPLE_RATE)
            started = time.perf_counter()
            try:
                raw_segments = self._model.transcribe(
                    np.ascontiguousarray(samples),
                    language=self.language,
                    no_context=True,
                    single_segment=False,
                )
            except Exception as error:
                raise SpeechRecognitionError(f"whisper.cpp transcription failed: {error}") from error
            elapsed = time.perf_counter() - started
            segments: list[TranscriptSegment] = []
            for segment in raw_segments:
                # pywhispercpp timestamps are in 10 ms units.
                segments.append(
                    TranscriptSegment(
                        start_seconds=float(segment.t0) / 100.0,
                        end_seconds=float(segment.t1) / 100.0,
                        text=str(segment.text).strip(),
                    )
                )
            text = " ".join(segment.text for segment in segments if segment.text).strip()
            return Transcript(
                text=text,
                segments=tuple(segments),
                audio_seconds=audio_seconds,
                elapsed_seconds=elapsed,
                model_path=str(self.model_path),
            )

    def close(self) -> None:
        with self._lock:
            self._model = None
