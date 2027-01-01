"""Natural stock-voice tests without downloading models or using a microphone."""

from __future__ import annotations

import asyncio
import sys
import types
from pathlib import Path

import numpy as np
import pytest

from fakes import FakeSynthesizer, Harness
from sora_voice import rpc
from sora_voice.speech_synthesis.base import SpeechSynthesisError
from sora_voice.speech_synthesis.kokoro import KokoroSynthesizer
from sora_voice.voice_configuration import VoiceProfileError, parse_profile


def _assets(root: Path) -> Path:
    directory = root / "models" / "kokoro"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "kokoro-v1.0.int8.onnx").write_bytes(b"local-model")
    (directory / "voices-v1.0.bin").write_bytes(b"local-voices")
    return directory


def _stock_profile(root: Path, **overrides):
    raw = {
        "id": "sora_heart",
        "name": "SORA Heart",
        "version": 1,
        "engine": "kokoro",
        "checkpoint": "kokoro-v1.0-int8",
        "language": "en",
        "preset": "af_heart",
        "license_note": "Kokoro-82M stock voice, Apache-2.0",
        "consent_recorded": True,
        "speed": 1.0,
    }
    raw.update(overrides)
    return parse_profile(raw, data_root=root)


def test_stock_profile_needs_no_reference_recording_but_requires_local_assets(tmp_path: Path) -> None:
    with pytest.raises(VoiceProfileError) as missing:
        _stock_profile(tmp_path)
    assert missing.value.code == "VOICE_MODEL_MISSING"
    _assets(tmp_path)
    profile = _stock_profile(tmp_path)
    assert profile.engine == "kokoro" and profile.preset == "af_heart"
    assert profile.reference_file is None
    with pytest.raises(VoiceProfileError) as preset:
        _stock_profile(tmp_path, preset="am_adam")
    assert preset.value.code == "VOICE_PROFILE_PRESET"


def test_kokoro_adapter_loads_cpu_only_and_returns_audible_audio(tmp_path: Path, monkeypatch) -> None:
    directory = _assets(tmp_path)
    calls: dict[str, object] = {}

    class FakeKokoro:
        @classmethod
        def from_session(cls, session, voices):
            calls["session"] = session
            calls["voices"] = voices
            return cls()

        def get_voices(self):
            return ["af_heart"]

        def create(self, text, **kwargs):
            calls["create"] = (text, kwargs)
            return np.full(2400, 0.25, dtype=np.float32), 24000

    fake_kokoro = types.ModuleType("kokoro_onnx")
    fake_kokoro.Kokoro = FakeKokoro
    class FakeSession:
        def __init__(self, path, sess_options, providers):
            calls["path"] = path
            calls["threads"] = sess_options.intra_op_num_threads
            calls["providers"] = providers
    fake_ort = types.ModuleType("onnxruntime")
    fake_ort.InferenceSession = FakeSession
    fake_ort.SessionOptions = type("SessionOptions", (), {"intra_op_num_threads": 0, "inter_op_num_threads": 0})
    monkeypatch.setitem(sys.modules, "kokoro_onnx", fake_kokoro)
    monkeypatch.setitem(sys.modules, "onnxruntime", fake_ort)

    synth = KokoroSynthesizer(directory, "af_heart")
    result = synth.synthesize("Hello from SORA.")
    assert result.sample_rate == 24000
    assert result.audio.size == 2400 + 2400 and np.isfinite(result.audio).all() and float(np.abs(result.audio).max()) > 0
    assert calls["providers"] == ["CPUExecutionProvider"]
    assert calls["threads"] == 2
    assert calls["voices"] == str(directory / "voices-v1.0.bin")
    assert calls["create"][1] == {"voice": "af_heart", "speed": 1.0, "lang": "en-us"}

    FakeKokoro.create = lambda self, text, **kw: (np.zeros(2400, dtype=np.float32), 24000)
    with pytest.raises(SpeechSynthesisError) as silent:
        synth.synthesize("Silence.")
    assert silent.value.code == "VOICE_SYNTHESIS_EMPTY"


def test_kokoro_missing_assets_reports_stable_error(tmp_path: Path) -> None:
    with pytest.raises(SpeechSynthesisError) as missing:
        KokoroSynthesizer(tmp_path / "models" / "kokoro", "af_heart").load()
    assert missing.value.code == "VOICE_MODEL_MISSING"


def test_voice_service_switches_synthesizers_when_profile_engine_changes(tmp_path: Path) -> None:
    async def scenario() -> None:
        h = Harness(tmp_path)
        created: list[tuple[str, str | None, FakeSynthesizer]] = []

        def factory(profile):
            fake = FakeSynthesizer()
            created.append((profile.engine, profile.preset, fake))
            return fake

        h.service._synthesizer_factory = factory
        k_profile = {
            "id": "sora_heart", "name": "SORA Heart", "version": 1, "engine": "kokoro",
            "checkpoint": "kokoro-v1.0-int8", "language": "en", "preset": "af_heart",
            "license_note": "Kokoro-82M stock voice, Apache-2.0", "consent_recorded": True,
        }
        try:
            _assets(tmp_path)
            from fakes import make_profile

            f_profile = make_profile(tmp_path)

            await h.service.handle_command(rpc.CMD_SESSION_START, {})
            await h.wait_for("state.changed", state="listening")
            for profile in (k_profile, f_profile, k_profile):
                await h.service.handle_command(rpc.CMD_PROFILE_ACTIVATE, {"profile": profile})
                await h.service._cmd_speak({"epoch": len(created) + 1, "text": "hello"})
                await asyncio.sleep(0.15)
            assert [(engine, preset) for engine, preset, _ in created] == [
                ("kokoro", "af_heart"), ("f5_tts", None), ("kokoro", "af_heart")
            ]
        finally:
            await h.stop()

    asyncio.run(scenario())
