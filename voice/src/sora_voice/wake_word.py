"""Optional openWakeWord adapter.

Wake-word detection is an *optional* gate in front of a voice session. The
``openwakeword`` package is not installed in the Phase 3 environment (see
``docs/DEVELOPMENT_STATUS.md``), so :func:`wake_word_status` reports it as
unavailable and the worker advertises ``wake_word: false``. Push-to-talk and
an explicit ``session.start`` are the working wake paths.

The adapter below is real code: when openWakeWord and a local model file are
present it evaluates 80 ms 16 kHz frames and reports a detection when the
score clears the configured threshold.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np

WAKE_FRAME_SAMPLES = 1280  # 80 ms at 16 kHz


class WakeWordError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def wake_word_status() -> dict[str, Any]:
    try:
        import openwakeword  # noqa: F401
    except Exception as error:
        return {"available": False, "code": "WAKE_WORD_UNAVAILABLE", "reason": f"openwakeword is not installed: {error}"}
    return {"available": True, "code": None, "reason": None}


class OpenWakeWordDetector:
    """Streaming wake-word detector over 1280-sample float32 frames."""

    def __init__(
        self,
        *,
        model_path: str | Path | None = None,
        model_name: str = "hey_jarvis",
        threshold: float = 0.5,
        model: Any | None = None,
    ) -> None:
        self.model_path = Path(model_path) if model_path is not None else None
        self.model_name = model_name
        self.threshold = float(threshold)
        self._model = model
        self._score = 0.0

    @property
    def loaded(self) -> bool:
        return self._model is not None

    def load(self) -> None:
        if self._model is not None:
            return
        try:
            from openwakeword.model import Model
        except Exception as error:
            raise WakeWordError(
                "WAKE_WORD_UNAVAILABLE",
                f"openwakeword is not installed in this environment: {error}",
            ) from error
        options: dict[str, Any] = {"inference_framework": "onnx"}
        local_path = self.model_path
        if local_path is None:
            # Only look for model files bundled inside the installed package.
            # Passing a bare model name lets openWakeWord download it, which
            # would violate SORA's no-silent-download rule.
            import openwakeword

            base = Path(openwakeword.__file__).resolve().parent / "resources" / "models"
            for suffix in (".onnx", ".tflite"):
                candidate = base / f"{self.model_name}{suffix}"
                if candidate.is_file():
                    local_path = candidate
                    break
        if local_path is None or not local_path.is_file():
            raise WakeWordError(
                "WAKE_WORD_MODEL_MISSING",
                f"Wake-word model file not found locally: {self.model_path or self.model_name}. "
                "Place the openWakeWord model under the model path; SORA never downloads wake-word weights at runtime.",
            )
        options["wakeword_models"] = [str(local_path)]
        try:
            self._model = Model(**options)
        except Exception as error:
            raise WakeWordError("WAKE_WORD_LOAD_FAILED", f"Could not load the wake-word model: {error}") from error

    def predict(self, frame: np.ndarray) -> float:
        """Return the latest detection score for one 80 ms 16 kHz frame."""

        if self._model is None:
            self.load()
        samples = np.asarray(frame, dtype=np.float32).reshape(-1)
        if samples.size != WAKE_FRAME_SAMPLES:
            raise WakeWordError("WAKE_WORD_FRAME", f"Expected {WAKE_FRAME_SAMPLES}-sample frames, got {samples.size}.")
        pcm = np.clip(samples * 32767.0, -32768, 32767).astype(np.int16)
        try:
            prediction = self._model.predict(pcm)
        except Exception as error:
            raise WakeWordError("WAKE_WORD_FAILED", f"Wake-word prediction failed: {error}") from error
        if isinstance(prediction, dict):
            scores = [float(value) for value in prediction.values()]
            self._score = max(scores) if scores else 0.0
        else:
            self._score = float(prediction)
        return self._score

    def detected(self, frame: np.ndarray) -> bool:
        return self.predict(frame) >= self.threshold

    def reset(self) -> None:
        if self._model is not None and hasattr(self._model, "reset"):
            try:
                self._model.reset()
            except Exception:
                pass
        self._score = 0.0
