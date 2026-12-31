"""Pure state-machine tests for streaming endpointing and frame slicing."""

from __future__ import annotations

import numpy as np
import pytest

from sora_voice.streaming_vad import (
    FRAME_SAMPLES_16K,
    Endpointer,
    FrameSlicer,
    SileroFrameVad,
    SpeechStarted,
    UtteranceDiscarded,
    UtteranceReady,
    resample_block,
)

SILENT = np.zeros(FRAME_SAMPLES_16K, dtype=np.float32)
LOUD = np.full(FRAME_SAMPLES_16K, 0.5, dtype=np.float32)
FRAME_MS = 32


def _run(endpointer: Endpointer, probabilities: list[float]) -> list[object]:
    signals: list[object] = []
    for probability in probabilities:
        signals.extend(endpointer.feed(probability, LOUD if probability >= 0.5 else SILENT))
    return signals


def test_requires_confirmation_before_announcing_speech() -> None:
    endpointer = Endpointer()
    # 4 loud frames = 128 ms < 160 ms confirmation.
    assert _run(endpointer, [0.9] * 4) == []
    assert not endpointer.speaking
    signals = _run(endpointer, [0.9])
    assert len(signals) == 1 and isinstance(signals[0], SpeechStarted)
    assert endpointer.speaking


def test_onset_with_one_dip_still_confirms_within_preroll() -> None:
    endpointer = Endpointer()
    signals = _run(endpointer, [0.9, 0.9, 0.1, 0.9, 0.9, 0.9, 0.9, 0.9])
    assert sum(isinstance(signal, SpeechStarted) for signal in signals) == 1


def test_preroll_preserves_audio_before_confirmation() -> None:
    endpointer = Endpointer(preroll_ms=400, tail_pad_ms=64, min_silence_ms=500)
    signals = _run(endpointer, [0.0] * 10 + [0.9] * 5)
    assert sum(isinstance(signal, SpeechStarted) for signal in signals) == 1
    # Continue speech then go silent long enough to endpoint.
    signals.extend(_run(endpointer, [0.9] * 10 + [0.0] * 16))
    ready = [signal for signal in signals if isinstance(signal, UtteranceReady)]
    assert len(ready) == 1
    assert isinstance(ready[0], UtteranceReady)
    # pre-roll cap 14 frames + 10 more spoken frames + 2 tail-pad frames.
    assert 15 <= ready[0].audio.size / FRAME_SAMPLES_16K <= 26
    assert ready[0].audio.dtype == np.float32
    assert ready[0].speech_ms == 15 * FRAME_MS
    assert not endpointer.speaking


def test_short_utterance_is_discarded_not_returned() -> None:
    endpointer = Endpointer(min_speech_ms=250)
    signals = _run(endpointer, [0.9] * 5 + [0.0] * 16)
    # Onset is announced once confirmed, but an utterance shorter than the
    # minimum speech duration is discarded instead of being transcribed.
    assert sum(isinstance(signal, SpeechStarted) for signal in signals) == 1
    assert not any(isinstance(signal, UtteranceReady) for signal in signals)
    discarded = [signal for signal in signals if isinstance(signal, UtteranceDiscarded)]
    assert len(discarded) == 1
    assert discarded[0].speech_ms == 5 * FRAME_MS
    assert not endpointer.speaking


def test_blip_shorter_than_confirmation_is_ignored() -> None:
    endpointer = Endpointer()
    signals = _run(endpointer, [0.9] * 3 + [0.0] * 20)
    assert signals == []


def test_hysteresis_keeps_low_confidence_frames_in_utterance() -> None:
    # Between neg_threshold (0.35) and threshold (0.5) silence does not accumulate.
    endpointer = Endpointer()
    _run(endpointer, [0.9] * 10)
    signals = _run(endpointer, [0.40] * 20)
    assert signals == []
    assert endpointer.speaking
    signals = _run(endpointer, [0.0] * 16)
    assert any(isinstance(signal, UtteranceReady) for signal in signals)


def test_start_of_speech_resets_silence_and_max_utterance_forces_end() -> None:
    endpointer = Endpointer(max_utterance_seconds=0.64, min_silence_ms=5000)
    # 20 frames = 640 ms is the configured ceiling; the utterance is forced
    # out on the 20th loud frame instead of waiting 5 s for silence.
    signals = _run(endpointer, [0.9] * 20)
    ready = [signal for signal in signals if isinstance(signal, UtteranceReady)]
    assert len(ready) == 1
    assert ready[0].audio.size == 20 * FRAME_SAMPLES_16K
    assert ready[0].speech_ms == 20 * FRAME_MS
    assert not endpointer.speaking


def test_flush_returns_in_progress_speech_and_is_idempotent() -> None:
    endpointer = Endpointer()
    _run(endpointer, [0.9] * 22)
    snapshot = endpointer.snapshot_audio()
    assert snapshot is not None and snapshot.size == 22 * FRAME_SAMPLES_16K
    ready = endpointer.flush()
    assert ready is not None and ready.speech_ms == 22 * FRAME_MS
    assert endpointer.flush() is None
    assert endpointer.snapshot_audio() is None
    assert not endpointer.speaking


def test_flush_discards_short_speech() -> None:
    endpointer = Endpointer()
    _run(endpointer, [0.9] * 5)
    assert endpointer.flush() is None
    assert not endpointer.speaking


@pytest.mark.parametrize("kwargs", [
    {"frame_samples": 0},
    {"sample_rate": 0},
    {"threshold": 0.3, "neg_threshold": 0.4},
    {"threshold": 1.0},
])
def test_invalid_configuration_is_rejected(kwargs: dict) -> None:
    with pytest.raises(ValueError):
        Endpointer(**kwargs)


def test_feed_rejects_wrong_frame_size() -> None:
    endpointer = Endpointer()
    with pytest.raises(ValueError):
        endpointer.feed(0.9, np.zeros(100, dtype=np.float32))


def test_frame_slicer_preserves_samples_and_order() -> None:
    slicer = FrameSlicer(512)
    block = np.arange(1200, dtype=np.float32)
    frames = slicer.push(block)
    assert [frame.size for frame in frames] == [512, 512]
    assert np.array_equal(np.concatenate(frames), block[:1024])
    tail = slicer.push(np.arange(1200, 1500, dtype=np.float32))
    # remaining 176 + 300 = 476 < 512
    assert tail == []
    more = slicer.push(np.arange(36, dtype=np.float32))
    assert [frame.size for frame in more] == [512]
    assert np.array_equal(more[0], np.concatenate([block[1024:], np.arange(1200, 1500, dtype=np.float32), np.arange(36, dtype=np.float32)]))


def test_frame_slicer_reset_drops_pending() -> None:
    slicer = FrameSlicer(512)
    slicer.push(np.ones(300, dtype=np.float32))
    slicer.reset()
    assert slicer.push(np.ones(10, dtype=np.float32)) == []


def test_resample_block_keeps_duration_and_handles_empty() -> None:
    block = np.linspace(-1, 1, 4800, dtype=np.float32)
    out = resample_block(block, 48000, 16000)
    assert out.size == 1600 and out.dtype == np.float32
    assert resample_block(np.zeros(0, dtype=np.float32), 48000).size == 0


def test_silero_frame_vad_uses_model_and_resets(monkeypatch: pytest.MonkeyPatch) -> None:
    import silero_vad

    calls: list[tuple[tuple[int, ...], int]] = []

    class FakeModel:
        def __init__(self) -> None:
            self.reset_calls = 0

        def __call__(self, tensor, rate):
            calls.append((tuple(tensor.shape), rate))
            return 0.77

        def reset_states(self) -> None:
            self.reset_calls += 1

    model = FakeModel()
    monkeypatch.setattr(silero_vad, "load_silero_vad", lambda onnx=False: model)
    vad = SileroFrameVad(threshold=0.5)
    assert not vad.loaded
    vad.load()
    assert vad.loaded
    value = vad.probability(np.zeros(FRAME_SAMPLES_16K, dtype=np.float32))
    assert value == pytest.approx(0.77)
    assert calls == [((FRAME_SAMPLES_16K,), 16000)]
    vad.reset()
    assert model.reset_calls == 1
    vad.unload()
    assert not vad.loaded
    with pytest.raises(ValueError):
        vad.probability(np.zeros(10, dtype=np.float32))


def test_silero_frame_vad_validates_arguments() -> None:
    with pytest.raises(ValueError):
        SileroFrameVad(threshold=1.5)
    with pytest.raises(ValueError):
        SileroFrameVad(sample_rate=8000)
