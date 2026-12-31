from __future__ import annotations

import hashlib
import json
import math
import struct
import wave
from pathlib import Path

import pytest

from sora_voice.voice_configuration import VoiceProfileError, load_profile


def _write_tone(path: Path, seconds: float = 0.5) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    rate = 16000
    frames = int(rate * seconds)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        samples = b"".join(
            struct.pack("<h", int(12000 * math.sin(2 * math.pi * 220 * i / rate)))
            for i in range(frames)
        )
        handle.writeframes(samples)
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _profile(root: Path, **overrides) -> tuple[dict, Path]:
    wav = root / "voices" / "voice_spike" / "reference.wav"
    digest = _write_tone(wav)
    data = {
        "id": "voice_spike",
        "name": "Spike Voice",
        "version": 1,
        "engine": "f5_tts",
        "checkpoint": "F5TTS_v1_Base",
        "language": "en",
        "reference_audio_path": "voices/voice_spike/reference.wav",
        "reference_audio_sha256": digest,
        "reference_text": "A short exact transcript.",
        "license_note": "Synthetic test tone; no human voice.",
        "consent_recorded": True,
    }
    data.update(overrides)
    path = root / "voices" / "voice_spike" / "profile.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return data, path


def test_loads_valid_profile_and_resolves_relative_audio(tmp_path: Path) -> None:
    data, path = _profile(tmp_path)
    profile = load_profile(path, data_root=tmp_path)
    assert profile.id == "voice_spike"
    assert profile.engine == "f5_tts"
    assert profile.reference_text == "A short exact transcript."
    assert profile.reference_file == (tmp_path / "voices" / "voice_spike" / "reference.wav").resolve()
    assert profile.reference_audio_sha256 == data["reference_audio_sha256"]
    assert profile.consent_recorded is True
    assert profile.speed == 1.0


def test_loads_profile_with_utf8_bom(tmp_path: Path) -> None:
    data, path = _profile(tmp_path)
    path.write_text(json.dumps(data), encoding="utf-8-sig")
    profile = load_profile(path, data_root=tmp_path)
    assert profile.id == "voice_spike"


def test_rejects_missing_consent(tmp_path: Path) -> None:
    _, path = _profile(tmp_path, consent_recorded=False)
    with pytest.raises(VoiceProfileError) as caught:
        load_profile(path, data_root=tmp_path)
    assert caught.value.code == "VOICE_PROFILE_CONSENT"


def test_rejects_audio_hash_mismatch(tmp_path: Path) -> None:
    _, path = _profile(tmp_path, reference_audio_sha256="0" * 64)
    with pytest.raises(VoiceProfileError) as caught:
        load_profile(path, data_root=tmp_path)
    assert caught.value.code == "VOICE_PROFILE_AUDIO_HASH"


def test_rejects_missing_audio(tmp_path: Path) -> None:
    data, path = _profile(tmp_path)
    (tmp_path / "voices" / "voice_spike" / "reference.wav").unlink()
    with pytest.raises(VoiceProfileError) as caught:
        load_profile(path, data_root=tmp_path)
    assert caught.value.code == "VOICE_PROFILE_AUDIO_MISSING"


def test_rejects_unknown_engine(tmp_path: Path) -> None:
    _, path = _profile(tmp_path, engine="cloud_tts")
    with pytest.raises(VoiceProfileError) as caught:
        load_profile(path, data_root=tmp_path)
    assert caught.value.code == "VOICE_PROFILE_ENGINE"


def test_rejects_bad_speed_and_bad_id(tmp_path: Path) -> None:
    _, path = _profile(tmp_path, speed=5.0)
    with pytest.raises(VoiceProfileError) as caught:
        load_profile(path, data_root=tmp_path)
    assert caught.value.code == "VOICE_PROFILE_SPEED"

    _, path = _profile(tmp_path, id="Bad Id!")
    with pytest.raises(VoiceProfileError) as caught:
        load_profile(path, data_root=tmp_path)
    assert caught.value.code == "VOICE_PROFILE_ID"


def test_rejects_missing_required_field_and_bad_json(tmp_path: Path) -> None:
    data, path = _profile(tmp_path)
    data.pop("reference_text")
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(VoiceProfileError) as caught:
        load_profile(path, data_root=tmp_path)
    assert caught.value.code == "VOICE_PROFILE_FIELD"

    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(VoiceProfileError) as caught:
        load_profile(path, data_root=tmp_path)
    assert caught.value.code == "VOICE_PROFILE_UNREADABLE"


def test_verify_audio_can_be_skipped(tmp_path: Path) -> None:
    _, path = _profile(tmp_path, reference_audio_sha256="0" * 64)
    profile = load_profile(path, data_root=tmp_path, verify_audio=False)
    assert profile.reference_audio_sha256 == "0" * 64
