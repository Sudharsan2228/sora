"""Streaming voice-activity detection and endpointing for live sessions.

``SileroFrameVad`` wraps the Silero model frame-by-frame (512 samples at
16 kHz, the frame size Silero v5 expects). ``Endpointer`` is pure, deterministic
state logic around per-frame speech probabilities: it keeps a pre-roll ring so
the start of an utterance is never clipped, confirms speech before announcing
it (the same confirmation acts as barge-in detection while SORA speaks), and
ends an utterance after enough trailing silence.

The V0 ``VoiceActivityDetector`` (batch timestamps) is unchanged for the
benchmark; both use the same model and thresholds.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass
from typing import Any

import numpy as np

from sora_voice.audio_capture import resample_linear

SAMPLE_RATE_16K = 16000
FRAME_SAMPLES_16K = 512  # 32 ms at 16 kHz


@dataclass(frozen=True)
class SpeechStarted:
    """Confirmed speech onset (in listening: user began a turn; in speaking: barge-in)."""


@dataclass(frozen=True)
class UtteranceReady:
    audio: np.ndarray
    speech_ms: int


@dataclass(frozen=True)
class UtteranceDiscarded:
    speech_ms: int


EndpointSignal = SpeechStarted | UtteranceReady | UtteranceDiscarded


class SileroFrameVad:
    """Silero VAD evaluated one 512-sample frame at a time on CPU."""

    def __init__(self, *, threshold: float = 0.5, sample_rate: int = SAMPLE_RATE_16K) -> None:
        if sample_rate != SAMPLE_RATE_16K:
            raise ValueError("SileroFrameVad expects 16 kHz audio")
        if not 0.0 < threshold < 1.0:
            raise ValueError("threshold must be between 0 and 1")
        self.threshold = float(threshold)
        self._model: Any = None

    @property
    def loaded(self) -> bool:
        return self._model is not None

    def load(self) -> None:
        if self._model is not None:
            return
        from silero_vad import load_silero_vad

        self._model = load_silero_vad(onnx=False)

    def reset(self) -> None:
        if self._model is not None:
            try:
                self._model.reset_states()
            except Exception:  # pragma: no cover - model variants differ
                pass

    def probability(self, frame: np.ndarray) -> float:
        """Speech probability for one 512-sample float32 frame."""

        samples = np.asarray(frame, dtype=np.float32).reshape(-1)
        if samples.size != FRAME_SAMPLES_16K:
            raise ValueError(f"SileroFrameVad needs {FRAME_SAMPLES_16K}-sample frames, got {samples.size}")
        self.load()
        import torch

        with torch.no_grad():
            value = self._model(torch.from_numpy(samples.copy()), SAMPLE_RATE_16K)
        return float(value.item() if hasattr(value, "item") else value)

    def unload(self) -> None:
        self._model = None


class Endpointer:
    """Turn speech probabilities into speech-start and utterance-ready signals."""

    def __init__(
        self,
        *,
        sample_rate: int = SAMPLE_RATE_16K,
        frame_samples: int = FRAME_SAMPLES_16K,
        threshold: float = 0.5,
        neg_threshold: float = 0.35,
        min_speech_ms: int = 250,
        confirm_ms: int = 160,
        min_silence_ms: int = 500,
        preroll_ms: int = 400,
        tail_pad_ms: int = 64,
        max_utterance_seconds: float = 30.0,
    ) -> None:
        if frame_samples <= 0 or sample_rate <= 0:
            raise ValueError("sample_rate and frame_samples must be positive")
        if not 0.0 < neg_threshold <= threshold < 1.0:
            raise ValueError("thresholds must satisfy 0 < neg_threshold <= threshold < 1")
        self.sample_rate = int(sample_rate)
        self.frame_samples = int(frame_samples)
        self.frame_ms = 1000.0 * self.frame_samples / self.sample_rate
        self.threshold = float(threshold)
        self.neg_threshold = float(neg_threshold)
        self.min_speech_ms = int(min_speech_ms)
        self.confirm_ms = int(confirm_ms)
        self.min_silence_ms = int(min_silence_ms)
        self.preroll_ms = int(preroll_ms)
        self.tail_pad_ms = int(tail_pad_ms)
        self.max_utterance_seconds = float(max_utterance_seconds)

        self._confirm_frames = self._ms_to_frames(self.confirm_ms)
        self._min_speech_frames = self._ms_to_frames(self.min_speech_ms)
        self._silence_frames = self._ms_to_frames(self.min_silence_ms)
        self._pad_frames = self._ms_to_frames(self.tail_pad_ms) if self.tail_pad_ms > 0 else 0
        self._preroll_capacity = max(self._ms_to_frames(self.preroll_ms), self._confirm_frames) + 1
        self._max_frames = max(1, int(round(self.max_utterance_seconds * self.sample_rate / self.frame_samples)))

        self._preroll: deque[np.ndarray] = deque(maxlen=self._preroll_capacity)
        self._frames: list[np.ndarray] = []
        self._state = "idle"
        self._onset_run = 0
        self._speech_frames = 0
        self._silence_run = 0
        self.frames_seen = 0

    def _ms_to_frames(self, milliseconds: float) -> int:
        return max(1, int(math.ceil(float(milliseconds) / self.frame_ms)))

    @property
    def speaking(self) -> bool:
        return self._state == "speaking"

    @property
    def frames_in_utterance(self) -> int:
        return len(self._frames)

    def reset(self) -> None:
        self._preroll.clear()
        self._frames = []
        self._state = "idle"
        self._onset_run = 0
        self._speech_frames = 0
        self._silence_run = 0

    def _reset_to_idle(self) -> None:
        self._preroll.clear()
        self._frames = []
        self._state = "idle"
        self._onset_run = 0
        self._speech_frames = 0
        self._silence_run = 0

    def feed(self, probability: float, frame: np.ndarray) -> list[EndpointSignal]:
        """Consume one frame and return zero or more signals, in order."""

        self.frames_seen += 1
        sample = np.asarray(frame, dtype=np.float32).reshape(-1)
        if sample.size != self.frame_samples:
            raise ValueError(f"Endpointer expects {self.frame_samples}-sample frames, got {sample.size}")
        signals: list[EndpointSignal] = []

        if self._state == "idle":
            self._preroll.append(sample)
            if probability >= self.threshold:
                self._onset_run += 1
                if self._onset_run >= self._confirm_frames:
                    signals.append(SpeechStarted())
                    self._state = "speaking"
                    self._frames = list(self._preroll)
                    self._speech_frames = self._onset_run
                    self._silence_run = 0
                    self._onset_run = 0
                    self._preroll.clear()
            else:
                self._onset_run = 0
            return signals

        # speaking
        self._frames.append(sample)
        if probability >= self.threshold:
            self._speech_frames += 1
        if probability < self.neg_threshold:
            self._silence_run += 1
        else:
            self._silence_run = 0

        if self._silence_run >= self._silence_frames:
            if self._speech_frames >= self._min_speech_frames:
                signals.append(self._finish_utterance())
            else:
                ms = int(round(self._speech_frames * self.frame_ms))
                self._reset_to_idle()
                signals.append(UtteranceDiscarded(speech_ms=ms))
        elif len(self._frames) >= self._max_frames:
            signals.append(self._finish_utterance())
        return signals

    def snapshot_audio(self) -> np.ndarray | None:
        """Copy of the in-progress utterance audio (for partial transcripts)."""

        if self._state != "speaking" or not self._frames:
            return None
        return np.concatenate(self._frames).astype(np.float32)

    def _finish_utterance(self) -> UtteranceReady:
        trailing = min(self._silence_run, len(self._frames))
        voiced_end = len(self._frames) - trailing
        pad = min(trailing, self._pad_frames)
        kept = self._frames[: voiced_end + pad]
        audio = np.concatenate(kept).astype(np.float32) if kept else np.zeros(0, dtype=np.float32)
        ms = int(round(self._speech_frames * self.frame_ms))
        self._reset_to_idle()
        return UtteranceReady(audio=audio, speech_ms=ms)

    def flush(self) -> UtteranceReady | None:
        """Force-finish an in-progress utterance (e.g. when a session stops)."""

        if self._state != "speaking":
            return None
        if self._speech_frames < self._min_speech_frames:
            self._reset_to_idle()
            return None
        frames = list(self._frames)
        ms = int(round(self._speech_frames * self.frame_ms))
        self._reset_to_idle()
        audio = np.concatenate(frames).astype(np.float32) if frames else np.zeros(0, dtype=np.float32)
        return UtteranceReady(audio=audio, speech_ms=ms)


class AdaptiveNoiseGate:
    """Track the environmental noise floor and suppress continuous low-level noise.

    The floor adapts only from low-confidence audio. Speech frames are never used
    to raise the floor, and suppression is bounded so quiet speech is preserved.
    """

    def __init__(self, floor_alpha: float = 0.02, max_suppress_db: float = 18.0) -> None:
        self.floor_alpha = float(floor_alpha)
        self.max_suppress_db = float(max_suppress_db)
        self.noise_rms = 0.018

    def process(self, frame: np.ndarray, *, speech_probability: float = 0.0) -> np.ndarray:
        samples = np.asarray(frame, dtype=np.float32).reshape(-1)
        if samples.size == 0:
            return samples
        rms = float(np.sqrt(np.mean(np.square(samples, dtype=np.float64))))

        if speech_probability >= 0.35 or rms >= 0.12:
            return samples

        # Learn from low-confidence audio without adapting to sudden peaks.
        if rms < max(self.noise_rms * 2.0, 0.006):
            self.noise_rms = (1.0 - self.floor_alpha) * self.noise_rms + self.floor_alpha * rms
        ratio = rms / max(self.noise_rms, 1e-6)
        strength = min(1.0, max(0.0, 2.5 - ratio))
        return samples * (10.0 ** (-self.max_suppress_db * strength / 20.0))


class FrameSlicer:
    """Slice arbitrary-length 16 kHz blocks into fixed frames (chunks kept in order)."""

    def __init__(self, frame_samples: int = FRAME_SAMPLES_16K) -> None:
        self.frame_samples = int(frame_samples)
        self._pending = np.zeros(0, dtype=np.float32)

    def push(self, block: np.ndarray) -> list[np.ndarray]:
        samples = np.asarray(block, dtype=np.float32).reshape(-1)
        if samples.size:
            self._pending = np.concatenate([self._pending, samples])
        frames: list[np.ndarray] = []
        while self._pending.size >= self.frame_samples:
            frames.append(self._pending[: self.frame_samples].copy())
            self._pending = self._pending[self.frame_samples :]
        return frames

    def reset(self) -> None:
        self._pending = np.zeros(0, dtype=np.float32)


def resample_block(block: np.ndarray, source_rate: int, target_rate: int = SAMPLE_RATE_16K) -> np.ndarray:
    return resample_linear(block, source_rate, target_rate)
