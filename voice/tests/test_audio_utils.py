from __future__ import annotations

import os

import numpy as np
import pytest

from sora_voice.audio_capture import (
    AudioCaptureError,
    MicrophoneCapture,
    default_input_device,
    list_input_devices,
    resample_linear,
    rms_level,
)
from sora_voice.speech_synthesis.base import Synthesis


def test_resample_linear_preserves_duration_and_range() -> None:
    rate = 24000
    t = np.arange(rate, dtype=np.float32) / rate
    tone = np.sin(2 * np.pi * 440 * t).astype(np.float32)
    resampled = resample_linear(tone, rate, 16000)
    assert resampled.dtype == np.float32
    assert resampled.size == 16000
    assert abs(resampled[0] - tone[0]) < 1e-5
    assert abs(resampled[-1] - tone[-1]) < 1e-4
    assert float(np.max(np.abs(resampled))) <= 1.0
    assert resample_linear(tone, rate, rate) is not None
    assert resample_linear(np.zeros(0, dtype=np.float32), rate, 16000).size == 0


def test_rms_level_handles_silence_and_signal() -> None:
    assert rms_level(np.zeros(100, dtype=np.float32)) == 0.0
    assert rms_level(np.ones(100, dtype=np.float32)) == pytest.approx(1.0)
    assert rms_level(np.zeros(0, dtype=np.float32)) == 0.0


def test_capture_argument_validation() -> None:
    with pytest.raises(ValueError):
        MicrophoneCapture(samplerate=0)
    with pytest.raises(ValueError):
        MicrophoneCapture(block_ms=-1)
    with pytest.raises(AudioCaptureError):
        MicrophoneCapture().read(timeout=0.01)


def test_synthesis_reports_duration_and_rtf() -> None:
    synthesis = Synthesis(
        audio=np.zeros(24000, dtype=np.float32),
        sample_rate=24000,
        generation_seconds=0.5,
    )
    assert synthesis.audio_seconds == 1.0
    assert synthesis.real_time_factor == 0.5


def test_audio_devices_are_enumerated_when_available() -> None:
    try:
        devices = list_input_devices()
        default_input_device()
    except AudioCaptureError as error:
        pytest.skip(f"audio backend unavailable: {error}")
    # An enumeration may legitimately be empty on a machine with no inputs.
    assert all(device.max_input_channels >= 1 for device in devices)


@pytest.mark.skipif(
    os.environ.get("SORA_VOICE_HW_TESTS") != "1",
    reason="set SORA_VOICE_HW_TESTS=1 to open the real microphone",
)
def test_microphone_capture_hardware_smoke() -> None:
    with MicrophoneCapture() as microphone:
        audio = microphone.capture(0.25)
        assert audio.dtype == np.float32
        assert audio.size == pytest.approx(4000, abs=64)
        assert np.isfinite(audio).all()
        assert 0.0 <= rms_level(audio) <= 1.0
