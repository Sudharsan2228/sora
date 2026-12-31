"""Heavy integration tests that need real models/hardware.

Enable with SORA_VOICE_HEAVY_TESTS=1 after running
scripts\\prepare-voice-spike.ps1 and voice\\benchmarks\\setup_voice_models.py.
"""

from __future__ import annotations

import os
from pathlib import Path

import numpy as np
import pytest

HEAVY = os.environ.get("SORA_VOICE_HEAVY_TESTS") == "1"
PROFILE = Path(
    os.environ.get(
        "SORA_VOICE_PROFILE",
        str(Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "SORA" / "voices" / "voice_spike" / "profile.json"),
    )
)
WHISPER_MODEL = Path(
    os.environ.get(
        "SORA_WHISPER_MODEL",
        str(Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "SORA" / "models" / "whisper" / "ggml-base.en.bin"),
    )
)

requires_heavy = pytest.mark.skipif(not HEAVY, reason="set SORA_VOICE_HEAVY_TESTS=1 to run model/hardware tests")
requires_profile = pytest.mark.skipif(not PROFILE.is_file(), reason=f"voice profile not found: {PROFILE}")


@requires_heavy
@requires_profile
def test_silero_vad_detects_reference_speech() -> None:
    import soundfile as sf

    from sora_voice.voice_activity_detection import VoiceActivityDetector
    from sora_voice.voice_configuration import load_profile

    profile = load_profile(PROFILE)
    speech, rate = sf.read(str(profile.reference_file), dtype="float32", always_2d=False)
    padded = np.concatenate(
        [np.zeros(int(0.5 * rate), dtype=np.float32), speech, np.zeros(int(0.5 * rate), dtype=np.float32)]
    )
    detector = VoiceActivityDetector()
    segments = detector.detect(padded, rate)
    assert segments, "Silero VAD detected no speech in the reference recording"
    assert sum(segment.duration_seconds for segment in segments) >= 5.0
    assert detector.detect(np.zeros(rate, dtype=np.float32), rate) == []


@requires_heavy
@requires_profile
@pytest.mark.skipif(not WHISPER_MODEL.is_file(), reason=f"whisper.cpp model not found: {WHISPER_MODEL}")
def test_whisper_cpp_transcribes_reference() -> None:
    from sora_voice.speech_recognition import WhisperCppTranscriber
    from sora_voice.voice_configuration import load_profile

    profile = load_profile(PROFILE)
    transcriber = WhisperCppTranscriber(WHISPER_MODEL, n_threads=6, language="en")
    transcript = transcriber.transcribe_file(profile.reference_file)
    assert transcript.text
    assert "quick brown fox" in transcript.text.lower()
    assert transcript.elapsed_seconds < transcript.audio_seconds


@requires_heavy
@requires_profile
def test_f5_tts_synthesizes_short_phrase(tmp_path: Path) -> None:
    from sora_voice.speech_synthesis.f5_tts import F5TTSSynthesizer
    from sora_voice.voice_configuration import load_profile

    profile = load_profile(PROFILE)
    synthesizer = F5TTSSynthesizer(device="cuda", nfe_step=8)
    try:
        output = tmp_path / "f5_test.wav"
        synthesis = synthesizer.synthesize(
            "Testing one, two, three. SORA voice output is working.",
            reference_audio=profile.reference_file,
            reference_text=profile.reference_text,
            output_path=output,
            seed=7,
        )
        assert output.is_file() and output.stat().st_size > 1000
        assert synthesis.sample_rate == 24000
        assert synthesis.audio_seconds > 1.0
        assert np.isfinite(synthesis.audio).all()
        rms = float(np.sqrt(np.mean(np.square(synthesis.audio, dtype=np.float64))))
        assert rms > 0.01, f"F5-TTS output is nearly silent (RMS {rms})"
    finally:
        synthesizer.unload()
