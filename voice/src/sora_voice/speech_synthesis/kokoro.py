"""Local, CPU-only Kokoro stock voice. It does not use a reference recording."""

from __future__ import annotations

import time
from pathlib import Path

import numpy as np

from sora_voice.speech_synthesis.base import SpeechSynthesisError, SpeechSynthesizer, Synthesis


class KokoroSynthesizer(SpeechSynthesizer):
    def __init__(self, model_directory: Path, preset: str) -> None:
        self._directory = model_directory
        self._preset = preset
        self._engine = None

    def load(self) -> None:
        if self._engine is not None:
            return
        model = self._directory / "kokoro-v1.0.int8.onnx"
        voices = self._directory / "voices-v1.0.bin"
        if not model.is_file() or not voices.is_file():
            raise SpeechSynthesisError("VOICE_MODEL_MISSING", "Install the local Kokoro voice assets first.")
        from kokoro_onnx import Kokoro
        from onnxruntime import InferenceSession, SessionOptions

        options = SessionOptions()
        options.intra_op_num_threads = 2
        options.inter_op_num_threads = 1
        session = InferenceSession(str(model), sess_options=options, providers=["CPUExecutionProvider"])
        engine = Kokoro.from_session(session, str(voices))
        if self._preset not in engine.get_voices():
            raise SpeechSynthesisError("VOICE_PROFILE_PRESET", "The configured Kokoro voice preset is missing.")
        self._engine = engine

    def synthesize(
        self, text: str, *, reference_audio: str | Path | None = None, reference_text: str = "",
        output_path: str | Path | None = None, speed: float = 1.0, **_settings: object,
    ) -> Synthesis:
        start = time.perf_counter()
        self.load()
        assert self._engine is not None
        audio, rate = self._engine.create(text, voice=self._preset, speed=speed, lang="en-us")
        audio = np.asarray(audio, dtype=np.float32).reshape(-1)
        if audio.size == 0 or not np.isfinite(audio).all() or not np.any(audio):
            raise SpeechSynthesisError("VOICE_SYNTHESIS_EMPTY", "The natural voice did not produce audible speech.")
        if text.rstrip().endswith((".", "!", "?")):
            audio = np.pad(audio, (0, int(rate * 0.10)))
        if output_path is not None:
            import soundfile

            soundfile.write(str(output_path), audio, rate)
        return Synthesis(audio, rate, time.perf_counter() - start, str(output_path) if output_path else None)

    def unload(self) -> None:
        self._engine = None
