from __future__ import annotations

import numpy as np

from sora_voice.streaming_vad import AdaptiveNoiseGate, Endpointer, SpeechStarted


def test_adaptive_noise_gate_learns_floor_and_suppresses_fan_noise() -> None:
    gate = AdaptiveNoiseGate(floor_alpha=0.2)
    fan = np.full(512, 0.02, dtype=np.float32)
    filtered = gate.process(fan)
    assert float(np.sqrt(np.mean(np.square(filtered, dtype=np.float64)))) < float(
        np.sqrt(np.mean(np.square(fan, dtype=np.float64)))
    )

    speech = np.full(512, 0.25, dtype=np.float32)
    filtered_speech = gate.process(speech)
    assert float(np.max(np.abs(filtered_speech))) > 0.1


def test_endpointer_uses_strict_onset_and_pause_defaults() -> None:
    endpointer = Endpointer(threshold=0.65, neg_threshold=0.35,
                            confirm_ms=300, min_speech_ms=300,
                            min_silence_ms=1000, preroll_ms=300)

    frames = []
    probabilities = [0.1] * 2 + [0.7] * 12
    for probability in probabilities:
        signals = endpointer.feed(probability, np.zeros(512, dtype=np.float32))
        frames.extend(signals)

    assert any(isinstance(signal, SpeechStarted) for signal in frames)


def test_default_worker_noise_settings_are_strict() -> None:
    from sora_voice.voice_service import WorkerConfig

    config = WorkerConfig()
    assert config.vad_threshold == 0.65
    assert config.neg_threshold == 0.35
    assert config.min_speech_ms == 300
    assert config.confirm_ms == 300
    assert config.endpoint_silence_ms == 1000
    assert config.pause_tolerance_ms == 1000
    assert config.noise_suppression is True
