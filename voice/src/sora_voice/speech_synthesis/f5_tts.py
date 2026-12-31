"""F5-TTS adapter.

F5-TTS conditions on a reference recording + its exact transcript. Weights are
loaded from explicit local files (``checkpoint_path`` and ``vocoder_path``)
downloaded at setup time by ``voice/benchmarks/setup_voice_models.py``.
When no paths are given, the adapter resolves the pinned spike files under
``%LOCALAPPDATA%\\SORA\\models\\f5tts`` (or ``SORA_DATA_DIR``). Upstream F5-TTS
would silently download from Hugging Face when ``ckpt_file``/local vocoder
paths are absent, so this adapter never constructs it without local paths.
"""

from __future__ import annotations

import gc
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

import numpy as np

from sora_voice.speech_synthesis.base import (
    SpeechSynthesisError,
    SpeechSynthesizer,
    Synthesis,
)
from sora_voice.voice_configuration import default_data_root

# Only the checkpoint pinned by setup_voice_models.py has a default location.
_DEFAULT_CHECKPOINTS = {
    "F5TTS_v1_Base": Path("F5TTS_v1_Base") / "model_1250000.safetensors",
}
_DEFAULT_VOCODER = Path("vocos-mel-24khz")


def _f5_model_root() -> Path:
    return default_data_root() / "models" / "f5tts"


_WAV_LOADER_LOCK = threading.Lock()


class _WavTorchAudioProxy:
    """Expose torchaudio to upstream F5-TTS with a WAV-only ``load``.

    torchaudio 2.9 on Windows decodes through TorchCodec, whose DLLs require
    FFmpeg shared libraries. The V0 stack is WAV-only (F5's own reference
    preprocessing uses pydub, which reads WAV without FFmpeg), so the one
    ``torchaudio.load`` call upstream makes can be served by soundfile.
    Everything else (e.g. ``transforms.Resample``) delegates unchanged.
    """

    def __init__(self, module: Any) -> None:
        self._module = module

    def load(self, path: Any, *_args: Any, **_kwargs: Any) -> tuple[Any, int]:
        import soundfile as sf
        import torch

        data, sample_rate = sf.read(str(path), dtype="float32", always_2d=True)
        return torch.from_numpy(data.T.copy()), int(sample_rate)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._module, name)


@contextmanager
def _wav_reference_loader() -> Iterator[None]:
    utils_infer = sys.modules.get("f5_tts.infer.utils_infer")
    if utils_infer is None or not hasattr(utils_infer, "torchaudio"):
        yield
        return
    with _WAV_LOADER_LOCK:
        original = utils_infer.torchaudio
        utils_infer.torchaudio = _WavTorchAudioProxy(original)
        try:
            yield
        finally:
            utils_infer.torchaudio = original


class F5TTSSynthesizer(SpeechSynthesizer):
    """Local F5-TTS inference through the upstream ``f5_tts.api.F5TTS``."""

    def __init__(
        self,
        *,
        device: str = "cuda",
        model: str = "F5TTS_v1_Base",
        nfe_step: int = 32,
        cfg_strength: float = 2.0,
        speed: float = 1.0,
        use_ema: bool = True,
        checkpoint_path: str | Path | None = None,
        vocoder_path: str | Path | None = None,
    ) -> None:
        self.device = device
        self.model_name = model
        self.nfe_step = int(nfe_step)
        self.cfg_strength = float(cfg_strength)
        self.speed = float(speed)
        self.use_ema = bool(use_ema)
        model_root = _f5_model_root()
        if checkpoint_path is not None:
            self.checkpoint_path: Path | None = Path(checkpoint_path)
        elif model in _DEFAULT_CHECKPOINTS:
            self.checkpoint_path = model_root / _DEFAULT_CHECKPOINTS[model]
        else:
            self.checkpoint_path = None
        self.vocoder_path = Path(vocoder_path) if vocoder_path is not None else model_root / _DEFAULT_VOCODER
        self.load_seconds = 0.0
        self._engine: Any | None = None

    @property
    def loaded(self) -> bool:
        return self._engine is not None

    def load(self) -> None:
        if self._engine is not None:
            return
        if self.checkpoint_path is None:
            raise SpeechSynthesisError(
                "TTS_CHECKPOINT_MISSING",
                f"No local checkpoint is configured for model {self.model_name!r}; "
                "pass checkpoint_path explicitly. SORA never lets F5-TTS download weights.",
            )
        if not self.checkpoint_path.is_file():
            raise SpeechSynthesisError(
                "TTS_CHECKPOINT_MISSING",
                f"F5-TTS checkpoint not found: {self.checkpoint_path}. "
                "Run voice/benchmarks/setup_voice_models.py during setup.",
            )
        if not (
            (self.vocoder_path / "config.yaml").is_file()
            and (self.vocoder_path / "pytorch_model.bin").is_file()
        ):
            raise SpeechSynthesisError(
                "TTS_VOCODER_MISSING",
                f"Vocos vocoder files not found in: {self.vocoder_path}. "
                "Run voice/benchmarks/setup_voice_models.py during setup.",
            )
        try:
            import torch

            from f5_tts.api import F5TTS
        except Exception as error:  # pragma: no cover - environment specific
            raise SpeechSynthesisError(
                "TTS_IMPORT_FAILED", f"F5-TTS dependencies are unavailable: {error}"
            ) from error
        if self.device.startswith("cuda") and not torch.cuda.is_available():
            raise SpeechSynthesisError(
                "TTS_CUDA_UNAVAILABLE",
                "CUDA was requested for F5-TTS but torch.cuda.is_available() is false.",
            )
        started = time.perf_counter()
        try:
            options: dict[str, Any] = {
                "model": self.model_name,
                "device": self.device,
                "use_ema": self.use_ema,
                "ckpt_file": str(self.checkpoint_path),
                "vocoder_local_path": str(self.vocoder_path),
            }
            self._engine = F5TTS(**options)
        except Exception as error:
            raise SpeechSynthesisError(
                "TTS_LOAD_FAILED",
                f"F5-TTS ({self.model_name}) failed to load on {self.device}: {error}",
            ) from error
        try:
            torch.cuda.synchronize(self.device) if self.device.startswith("cuda") else None
        except Exception:  # pragma: no cover - synchronize is best effort
            pass
        self.load_seconds = time.perf_counter() - started

    def synthesize(
        self,
        text: str,
        *,
        reference_audio: str | Path,
        reference_text: str,
        output_path: str | Path | None = None,
        **settings: Any,
    ) -> Synthesis:
        self.load()
        cleaned = " ".join(str(text).split()).strip()
        if not cleaned:
            raise SpeechSynthesisError("TTS_EMPTY_TEXT", "Cannot synthesize empty text.")
        reference = Path(reference_audio)
        if not reference.is_file():
            raise SpeechSynthesisError(
                "TTS_REFERENCE_MISSING", f"Reference audio not found: {reference}"
            )
        if not reference_text.strip():
            raise SpeechSynthesisError(
                "TTS_REFERENCE_TEXT", "Reference transcript must not be empty."
            )
        output = str(output_path) if output_path is not None else None
        speed = float(settings.get("speed", self.speed))
        nfe_step = int(settings.get("nfe_step", self.nfe_step))
        cfg_strength = float(settings.get("cfg_strength", self.cfg_strength))
        seed = settings.get("seed")
        nfe_step = max(1, nfe_step)
        started = time.perf_counter()
        try:
            with _wav_reference_loader():
                wav, sample_rate, _spectrogram = self._engine.infer(
                    ref_file=str(reference),
                    ref_text=reference_text,
                    gen_text=cleaned,
                    show_info=lambda *_args, **_kwargs: None,
                    progress=None,
                    target_rms=0.1,
                    cross_fade_duration=0.15,
                    sway_sampling_coef=-1.0,
                    cfg_strength=cfg_strength,
                    nfe_step=nfe_step,
                    speed=speed,
                    file_wave=output,
                    seed=seed,
                )
        except Exception as error:
            raise SpeechSynthesisError(
                "TTS_SYNTHESIS_FAILED", f"F5-TTS synthesis failed: {error}"
            ) from error
        elapsed = time.perf_counter() - started
        if wav is None:
            raise SpeechSynthesisError("TTS_SYNTHESIS_FAILED", "F5-TTS returned no audio.")
        if hasattr(wav, "detach"):
            wav = wav.detach().cpu().numpy()
        audio = np.asarray(wav, dtype=np.float32).reshape(-1)
        if audio.size == 0:
            raise SpeechSynthesisError("TTS_SYNTHESIS_FAILED", "F5-TTS returned empty audio.")
        return Synthesis(
            audio=audio,
            sample_rate=int(sample_rate),
            generation_seconds=elapsed,
            output_path=output,
        )

    def unload(self) -> None:
        if self._engine is None:
            return
        self._engine = None
        gc.collect()
        try:
            import torch

            if torch.cuda.is_available():
                torch.cuda.empty_cache()
                torch.cuda.ipc_collect()
        except Exception:  # pragma: no cover - cache cleanup is best effort
            pass
