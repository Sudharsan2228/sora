"""Adapter tests using injected fakes.

These exercise the VAD / STT / TTS wrappers without loading real models or
touching hardware. Real-model coverage lives in test_pipeline_integration.py
(guarded by SORA_VOICE_HEAVY_TESTS=1).
"""

from __future__ import annotations

import importlib.util
import sys
import threading
import time
import types
from pathlib import Path

import numpy as np
import pytest

from sora_voice.speech_recognition import (
    SpeechRecognitionError,
    WhisperCppTranscriber,
)
from sora_voice.speech_synthesis.base import SpeechSynthesisError
from sora_voice.speech_synthesis.f5_tts import F5TTSSynthesizer
from sora_voice.voice_activity_detection import SpeechSegment, VoiceActivityDetector


# --------------------------------------------------------------------------- #
# Silero VAD adapter
# --------------------------------------------------------------------------- #


class _FakeNoGrad:
    def __enter__(self):
        return None

    def __exit__(self, *exc):
        return False


class _FakeTorch(types.ModuleType):
    def __init__(self) -> None:
        super().__init__("torch")
        self.seen_audio = None

    def from_numpy(self, array):
        self.seen_audio = array
        return array

    def no_grad(self):
        return _FakeNoGrad()


class _FakeSileroModel:
    def __init__(self) -> None:
        self.reset_calls = 0

    def reset_states(self) -> None:
        self.reset_calls += 1


def _install_fake_vad(monkeypatch: pytest.MonkeyPatch, stamps: list[dict]):
    fake_torch = _FakeTorch()
    fake_module = types.ModuleType("silero_vad")
    calls: dict = {}

    def load_silero_vad(onnx=False):
        calls["onnx"] = onnx
        return _FakeSileroModel()

    def get_speech_timestamps(tensor, model, **kwargs):
        calls["tensor_len"] = len(tensor)
        calls["kwargs"] = kwargs
        return stamps

    fake_module.load_silero_vad = load_silero_vad
    fake_module.get_speech_timestamps = get_speech_timestamps
    monkeypatch.setitem(sys.modules, "torch", fake_torch)
    monkeypatch.setitem(sys.modules, "silero_vad", fake_module)
    return calls


def test_vad_rejects_invalid_threshold() -> None:
    with pytest.raises(ValueError):
        VoiceActivityDetector(threshold=0.0)
    with pytest.raises(ValueError):
        VoiceActivityDetector(threshold=1.0)


def test_vad_empty_audio_returns_no_segments() -> None:
    detector = VoiceActivityDetector()
    assert detector.detect(np.zeros(0, dtype=np.float32)) == []
    assert detector.loaded is False


def test_vad_maps_timestamps_and_passes_thresholds(monkeypatch: pytest.MonkeyPatch) -> None:
    stamps = [{"start": 8000, "end": 24000}, {"start": 24000, "end": 24000}]
    calls = _install_fake_vad(monkeypatch, stamps)
    detector = VoiceActivityDetector(
        threshold=0.6, min_speech_ms=200, min_silence_ms=250, speech_pad_ms=60
    )
    segments = detector.detect(np.zeros(32000, dtype=np.float32), sample_rate=16000)
    assert detector.loaded is True
    assert calls["onnx"] is False
    assert calls["kwargs"]["threshold"] == 0.6
    assert calls["kwargs"]["min_speech_duration_ms"] == 200
    assert calls["kwargs"]["min_silence_duration_ms"] == 250
    assert calls["kwargs"]["speech_pad_ms"] == 60
    assert calls["kwargs"]["sampling_rate"] == 16000
    # Zero-length or out-of-range segments are dropped.
    assert len(segments) == 1
    segment = segments[0]
    assert isinstance(segment, SpeechSegment)
    assert (segment.start_sample, segment.end_sample) == (8000, 24000)
    assert segment.start_seconds == pytest.approx(0.5)
    assert segment.end_seconds == pytest.approx(1.5)
    assert segment.duration_seconds == pytest.approx(1.0)


def test_vad_resamples_input_and_clamps_end(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _install_fake_vad(monkeypatch, [{"start": 0, "end": 999999}])
    detector = VoiceActivityDetector()
    segments = detector.detect(np.zeros(48000, dtype=np.float32), sample_rate=48000)
    # 48 kHz input is resampled to 16 kHz before detection.
    assert calls["tensor_len"] == 16000
    assert len(segments) == 1
    assert segments[0].end_sample == 16000
    assert detector.speech_duration(np.zeros(16000, dtype=np.float32)) == pytest.approx(1.0)
    detector.unload()
    assert detector.loaded is False


# --------------------------------------------------------------------------- #
# whisper.cpp adapter
# --------------------------------------------------------------------------- #


class _FakeSegment:
    def __init__(self, t0: float, t1: float, text: str) -> None:
        self.t0 = t0
        self.t1 = t1
        self.text = text


class _FakeWhisperModel:
    def __init__(self, segments) -> None:
        self.segments = segments
        self.calls: list[dict] = []

    def transcribe(self, audio, **kwargs):
        self.calls.append({"audio": audio, "kwargs": kwargs})
        return self.segments


def test_whisper_rejects_missing_model_file(tmp_path: Path) -> None:
    with pytest.raises(SpeechRecognitionError):
        WhisperCppTranscriber(tmp_path / "missing.bin")


def test_whisper_transcribe_maps_segments(tmp_path: Path) -> None:
    model_path = tmp_path / "ggml-base.en.bin"
    model_path.write_bytes(b"placeholder")
    transcriber = WhisperCppTranscriber(model_path, n_threads=2, language="en")
    fake = _FakeWhisperModel(
        [_FakeSegment(0, 120, " Hello there "), _FakeSegment(120, 250, "General Kenobi.")]
    )
    transcriber._model = fake  # bypass the native loader

    audio = np.zeros(24000, dtype=np.float32)  # 1.5 s at 16 kHz
    transcript = transcriber.transcribe(audio, sample_rate=16000)
    assert fake.calls[0]["kwargs"]["language"] == "en"
    assert fake.calls[0]["kwargs"]["no_context"] is True
    assert transcript.text == "Hello there General Kenobi."
    assert len(transcript.segments) == 2
    assert transcript.segments[0].start_seconds == pytest.approx(0.0)
    assert transcript.segments[0].end_seconds == pytest.approx(1.2)
    assert transcript.segments[1].start_seconds == pytest.approx(1.2)
    assert transcript.segments[1].end_seconds == pytest.approx(2.5)
    assert transcript.audio_seconds == pytest.approx(1.5)
    assert transcript.real_time_factor == pytest.approx(transcript.elapsed_seconds / 1.5)


def test_whisper_resamples_audio_and_rejects_empty(tmp_path: Path) -> None:
    model_path = tmp_path / "ggml-base.en.bin"
    model_path.write_bytes(b"placeholder")
    transcriber = WhisperCppTranscriber(model_path)
    fake = _FakeWhisperModel([_FakeSegment(0, 100, "ok")])
    transcriber._model = fake
    transcriber.transcribe(np.zeros(48000, dtype=np.float32), sample_rate=48000)
    assert fake.calls[0]["audio"].size == 16000
    with pytest.raises(SpeechRecognitionError):
        transcriber.transcribe(np.zeros(0, dtype=np.float32))


def test_whisper_wraps_backend_errors(tmp_path: Path) -> None:
    model_path = tmp_path / "ggml-base.en.bin"
    model_path.write_bytes(b"placeholder")
    transcriber = WhisperCppTranscriber(model_path)

    class _Broken:
        def transcribe(self, audio, **kwargs):
            raise RuntimeError("native failure")

    transcriber._model = _Broken()
    with pytest.raises(SpeechRecognitionError) as caught:
        transcriber.transcribe(np.ones(1600, dtype=np.float32))
    assert "native failure" in str(caught.value)


def test_whisper_serializes_concurrent_transcriptions(tmp_path: Path) -> None:
    """whisper.cpp is not thread-safe: concurrent calls aborted the worker."""

    model_path = tmp_path / "ggml-base.en.bin"
    model_path.write_bytes(b"placeholder")
    transcriber = WhisperCppTranscriber(model_path)

    state_lock = threading.Lock()
    first_entered = threading.Event()
    release_first = threading.Event()
    active = 0
    max_active = 0
    calls: list[int] = []

    class _SlowModel:
        def transcribe(self, audio, **kwargs):
            nonlocal active, max_active
            with state_lock:
                active += 1
                max_active = max(max_active, active)
                calls.append(int(audio.size))
                call_number = len(calls)
            try:
                if call_number == 1:
                    first_entered.set()
                    release_first.wait(timeout=2.0)
                return [_FakeSegment(0, 100, f"call {call_number}")]
            finally:
                with state_lock:
                    active -= 1

    transcriber._model = _SlowModel()
    audio = np.zeros(1600, dtype=np.float32)
    results: list[str] = []

    def run_call() -> None:
        results.append(transcriber.transcribe(audio).text)

    first = threading.Thread(target=run_call)
    first.start()
    assert first_entered.wait(timeout=2.0)
    second = threading.Thread(target=run_call)
    second.start()
    # The second call must block on the transcriber lock rather than enter the
    # native model while the first transcription is still running.
    time.sleep(0.2)
    assert len(calls) == 1
    assert max_active == 1
    release_first.set()
    first.join(timeout=3.0)
    second.join(timeout=3.0)
    assert not first.is_alive() and not second.is_alive()
    assert len(calls) == 2
    assert max_active == 1
    assert sorted(results) == ["call 1", "call 2"]


# --------------------------------------------------------------------------- #
# F5-TTS adapter
# --------------------------------------------------------------------------- #


class _FakeF5Engine:
    def __init__(self, wav, sample_rate: int = 24000) -> None:
        self.wav = wav
        self.sample_rate = sample_rate
        self.calls: list[dict] = []

    def infer(self, **kwargs):
        self.calls.append(kwargs)
        return self.wav, self.sample_rate, None


def _synthesizer_with(engine) -> F5TTSSynthesizer:
    synthesizer = F5TTSSynthesizer(device="cuda", nfe_step=16, cfg_strength=1.5)
    synthesizer._engine = engine
    return synthesizer


def test_f5_validates_text_and_reference(tmp_path: Path) -> None:
    engine = _FakeF5Engine(np.zeros(24000, dtype=np.float32))
    synthesizer = _synthesizer_with(engine)
    with pytest.raises(SpeechSynthesisError) as caught:
        synthesizer.synthesize("   ", reference_audio=tmp_path / "a.wav", reference_text="x")
    assert caught.value.code == "TTS_EMPTY_TEXT"

    with pytest.raises(SpeechSynthesisError) as caught:
        synthesizer.synthesize("hello", reference_audio=tmp_path / "missing.wav", reference_text="x")
    assert caught.value.code == "TTS_REFERENCE_MISSING"

    reference = tmp_path / "ref.wav"
    reference.write_bytes(b"placeholder")
    with pytest.raises(SpeechSynthesisError) as caught:
        synthesizer.synthesize("hello", reference_audio=reference, reference_text="  ")
    assert caught.value.code == "TTS_REFERENCE_TEXT"
    assert engine.calls == []


def test_f5_synthesize_passes_settings_and_normalises_output(tmp_path: Path) -> None:
    reference = tmp_path / "ref.wav"
    reference.write_bytes(b"placeholder")
    reference_text = "Exact reference transcript."
    engine = _FakeF5Engine(np.ones(24000, dtype=np.float32))
    synthesizer = _synthesizer_with(engine)
    output = tmp_path / "out.wav"

    synthesis = synthesizer.synthesize(
        "  Hello   SORA. ",
        reference_audio=reference,
        reference_text=reference_text,
        output_path=output,
        speed=1.1,
        seed=42,
    )
    call = engine.calls[0]
    assert call["ref_file"] == str(reference)
    assert call["ref_text"] == reference_text
    assert call["gen_text"] == "Hello SORA."
    assert call["nfe_step"] == 16  # adapter default
    assert call["cfg_strength"] == 1.5
    assert call["speed"] == 1.1
    assert call["seed"] == 42
    assert call["file_wave"] == str(output)
    assert synthesis.sample_rate == 24000
    assert synthesis.audio_seconds == pytest.approx(1.0)
    assert synthesis.output_path == str(output)
    assert synthesis.real_time_factor == pytest.approx(synthesis.generation_seconds)


def test_f5_per_call_settings_override_defaults(tmp_path: Path) -> None:
    reference = tmp_path / "ref.wav"
    reference.write_bytes(b"placeholder")
    engine = _FakeF5Engine(np.ones(12000, dtype=np.float32))
    synthesizer = _synthesizer_with(engine)
    synthesizer.synthesize(
        "hello",
        reference_audio=reference,
        reference_text="x",
        nfe_step=8,
        cfg_strength=2.5,
    )
    assert engine.calls[0]["nfe_step"] == 8
    assert engine.calls[0]["cfg_strength"] == 2.5
    assert engine.calls[0]["seed"] is None


def test_f5_wraps_engine_failure_and_unloads(tmp_path: Path) -> None:
    reference = tmp_path / "ref.wav"
    reference.write_bytes(b"placeholder")

    class _Failing:
        def infer(self, **kwargs):
            raise RuntimeError("CUDA out of memory")

    synthesizer = _synthesizer_with(_Failing())
    with pytest.raises(SpeechSynthesisError) as caught:
        synthesizer.synthesize("hello", reference_audio=reference, reference_text="x")
    assert caught.value.code == "TTS_SYNTHESIS_FAILED"
    assert "CUDA out of memory" in caught.value.message
    synthesizer.unload()
    assert synthesizer.loaded is False
    synthesizer.unload()  # idempotent


def test_f5_rejects_empty_engine_output(tmp_path: Path) -> None:
    reference = tmp_path / "ref.wav"
    reference.write_bytes(b"placeholder")
    synthesizer = _synthesizer_with(_FakeF5Engine(np.zeros(0, dtype=np.float32)))
    with pytest.raises(SpeechSynthesisError) as caught:
        synthesizer.synthesize("hello", reference_audio=reference, reference_text="x")
    assert caught.value.code == "TTS_SYNTHESIS_FAILED"


def test_f5_load_checks_local_model_files(tmp_path: Path) -> None:
    missing_checkpoint = tmp_path / "model.safetensors"
    synthesizer = F5TTSSynthesizer(
        device="cpu", checkpoint_path=missing_checkpoint, vocoder_path=tmp_path / "vocoder"
    )
    with pytest.raises(SpeechSynthesisError) as caught:
        synthesizer.load()
    assert caught.value.code == "TTS_CHECKPOINT_MISSING"

    missing_checkpoint.write_bytes(b"weights")
    with pytest.raises(SpeechSynthesisError) as caught:
        synthesizer.load()
    assert caught.value.code == "TTS_VOCODER_MISSING"


def test_f5_defaults_to_local_sora_models_and_never_uses_hub(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SORA_DATA_DIR", str(tmp_path))
    synthesizer = F5TTSSynthesizer(device="cpu")
    assert synthesizer.checkpoint_path == (
        tmp_path / "models" / "f5tts" / "F5TTS_v1_Base" / "model_1250000.safetensors"
    )
    assert synthesizer.vocoder_path == tmp_path / "models" / "f5tts" / "vocos-mel-24khz"
    with pytest.raises(SpeechSynthesisError) as caught:
        synthesizer.load()
    assert caught.value.code == "TTS_CHECKPOINT_MISSING"

    unpinned = F5TTSSynthesizer(device="cpu", model="F5TTS_Base")
    assert unpinned.checkpoint_path is None
    with pytest.raises(SpeechSynthesisError) as caught:
        unpinned.load()
    assert caught.value.code == "TTS_CHECKPOINT_MISSING"


def test_f5_load_passes_local_paths_to_upstream_api(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    checkpoint = tmp_path / "model.safetensors"
    checkpoint.write_bytes(b"weights")
    vocoder = tmp_path / "vocoder"
    vocoder.mkdir()
    (vocoder / "config.yaml").write_text("config", encoding="utf-8")
    (vocoder / "pytorch_model.bin").write_bytes(b"weights")

    calls: list[dict] = []
    fake_package = types.ModuleType("f5_tts")
    fake_api = types.ModuleType("f5_tts.api")

    class _FakeF5TTS:
        def __init__(self, **kwargs) -> None:
            calls.append(kwargs)

    fake_api.F5TTS = _FakeF5TTS
    fake_package.api = fake_api
    monkeypatch.setitem(sys.modules, "f5_tts", fake_package)
    monkeypatch.setitem(sys.modules, "f5_tts.api", fake_api)

    synthesizer = F5TTSSynthesizer(
        device="cpu",
        model="F5TTS_v1_Base",
        checkpoint_path=checkpoint,
        vocoder_path=vocoder,
    )
    synthesizer.load()
    assert synthesizer.loaded is True
    assert calls == [
        {
            "model": "F5TTS_v1_Base",
            "device": "cpu",
            "use_ema": True,
            "ckpt_file": str(checkpoint),
            "vocoder_local_path": str(vocoder),
        }
    ]


# --------------------------------------------------------------------------- #
# Benchmark helpers (pure functions)
# --------------------------------------------------------------------------- #


def _load_bench_module():
    path = Path(__file__).resolve().parents[1] / "benchmarks" / "bench_voice.py"
    name = "bench_voice_under_test"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def test_bench_word_error_rate() -> None:
    bench = _load_bench_module()
    wer, edits, words = bench._word_wer("the quick brown fox", "the quick brown fox")
    assert (wer, edits, words) == (0.0, 0, 4)
    wer, edits, words = bench._word_wer("the quick brown fox", "the quick fox")
    assert edits == 1 and words == 4 and wer == pytest.approx(0.25)
    wer, edits, words = bench._word_wer("hello world", "Hello, World!")
    assert (wer, edits, words) == (0.0, 0, 2)


def test_bench_projected_chunk_gaps() -> None:
    bench = _load_bench_module()
    chunks = [
        {"generation_seconds": 2.0, "audio_seconds": 5.0},
        {"generation_seconds": 1.0, "audio_seconds": 3.0},
        {"generation_seconds": 2.0, "audio_seconds": 2.0},
    ]
    pipeline = bench._chunk_gaps(chunks)
    assert pipeline["first_chunk_latency_seconds"] == 2.0
    # chunk 1: synth 1.0 s vs 5.0 s buffered -> no gap; chunk 2: 3.0 s total
    # synth vs 8.0 s buffered -> no gap.
    assert pipeline["projected_gaps_seconds"] == [0.0, 0.0]
    assert pipeline["projected_underruns"] == 0

    slow = [
        {"generation_seconds": 1.0, "audio_seconds": 1.0},
        {"generation_seconds": 1.5, "audio_seconds": 1.0},
    ]
    pipeline = bench._chunk_gaps(slow)
    assert pipeline["projected_gaps_seconds"] == [0.5]
    assert pipeline["projected_underruns"] == 1
    assert bench._chunk_gaps([])["first_chunk_latency_seconds"] is None
