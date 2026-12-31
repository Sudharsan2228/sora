"""Speech synthesis interface shared by TTS engines."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path

import numpy as np


class SpeechSynthesisError(RuntimeError):
    """Synthesis failed or the engine could not be loaded."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class Synthesis:
    audio: np.ndarray
    sample_rate: int
    generation_seconds: float
    output_path: str | None = None

    @property
    def audio_seconds(self) -> float:
        return float(self.audio.size) / float(self.sample_rate) if self.sample_rate else 0.0

    @property
    def real_time_factor(self) -> float:
        return self.generation_seconds / self.audio_seconds if self.audio_seconds > 0 else 0.0


class SpeechSynthesizer(ABC):
    """A local TTS engine. Implementations load lazily and synthesize text."""

    @abstractmethod
    def load(self) -> None:
        """Load model weights onto the configured device."""

    @abstractmethod
    def synthesize(
        self,
        text: str,
        *,
        reference_audio: str | Path,
        reference_text: str,
        output_path: str | Path | None = None,
        **settings,
    ) -> Synthesis:
        """Generate speech for ``text`` conditioned on an authorized reference."""

    @abstractmethod
    def unload(self) -> None:
        """Release model memory, including GPU cache where applicable."""
