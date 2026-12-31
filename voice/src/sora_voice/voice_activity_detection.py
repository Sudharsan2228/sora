"""Silero VAD adapter (CPU, 16 kHz, batch mode for the V0 spike).

The model ships inside the ``silero-vad`` wheel (no network fetch at runtime).
Batch detection is what V0 benchmarks; streaming VAD with the same model and
thresholds is wired into the Voice Worker service in Phase 3.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from sora_voice.audio_capture import resample_linear

SILERO_SAMPLE_RATE = 16000


@dataclass(frozen=True)
class SpeechSegment:
    start_seconds: float
    end_seconds: float
    start_sample: int
    end_sample: int

    @property
    def duration_seconds(self) -> float:
        return self.end_seconds - self.start_seconds


class VoiceActivityDetector:
    """Thin, testable wrapper around Silero VAD's batch timestamps API."""

    def __init__(
        self,
        *,
        threshold: float = 0.5,
        min_speech_ms: int = 250,
        min_silence_ms: int = 300,
        speech_pad_ms: int = 80,
    ) -> None:
        if not 0.0 < threshold < 1.0:
            raise ValueError("threshold must be between 0 and 1")
        self.threshold = threshold
        self.min_speech_ms = int(min_speech_ms)
        self.min_silence_ms = int(min_silence_ms)
        self.speech_pad_ms = int(speech_pad_ms)
        self._model = None

    @property
    def loaded(self) -> bool:
        return self._model is not None

    def load(self) -> None:
        if self._model is not None:
            return
        from silero_vad import load_silero_vad

        self._model = load_silero_vad(onnx=False)

    def unload(self) -> None:
        self._model = None

    def detect(self, audio: np.ndarray, sample_rate: int = SILERO_SAMPLE_RATE) -> list[SpeechSegment]:
        """Return speech regions for mono float32 audio.

        Audio at any sample rate is linearly resampled to 16 kHz first; the
        returned sample indices are always at 16 kHz.
        """

        samples = np.asarray(audio, dtype=np.float32).reshape(-1)
        if samples.size == 0:
            return []
        if sample_rate != SILERO_SAMPLE_RATE:
            samples = resample_linear(samples, int(sample_rate), SILERO_SAMPLE_RATE)
        self.load()

        import torch
        from silero_vad import get_speech_timestamps

        tensor = torch.from_numpy(samples.copy())
        with torch.no_grad():
            timestamps = get_speech_timestamps(
                tensor,
                self._model,
                threshold=self.threshold,
                sampling_rate=SILERO_SAMPLE_RATE,
                min_speech_duration_ms=self.min_speech_ms,
                min_silence_duration_ms=self.min_silence_ms,
                speech_pad_ms=self.speech_pad_ms,
                return_seconds=False,
            )
        try:
            self._model.reset_states()
        except Exception:  # pragma: no cover - ONNX/JIT models differ
            pass

        limit = samples.size
        segments: list[SpeechSegment] = []
        for stamp in timestamps:
            start = max(0, int(stamp["start"]))
            end = min(limit, int(stamp["end"]))
            if end <= start:
                continue
            segments.append(
                SpeechSegment(
                    start_seconds=start / SILERO_SAMPLE_RATE,
                    end_seconds=end / SILERO_SAMPLE_RATE,
                    start_sample=start,
                    end_sample=end,
                )
            )
        return segments

    def speech_duration(self, audio: np.ndarray, sample_rate: int = SILERO_SAMPLE_RATE) -> float:
        return sum(segment.duration_seconds for segment in self.detect(audio, sample_rate))
