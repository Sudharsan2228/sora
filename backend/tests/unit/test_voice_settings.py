from __future__ import annotations

import pytest

from sora.core.errors import SoraError
from sora.voice.service import DEFAULT_VOICE_SETTINGS, validate_voice_settings_changes


def test_valid_settings_patch_is_applied_as_a_whole() -> None:
    updated = validate_voice_settings_changes(
        DEFAULT_VOICE_SETTINGS,
        {
            "echo_mode": "speaker",
            "barge_in_enabled": False,
            "output_volume": 0.7,
            "speed": 1.25,
            "vad_threshold": 0.6,
            "endpoint_silence_ms": 800,
            "input_device": None,
            "output_device": "Speakers (USB)",
            "partial_transcripts": False,
        },
    )
    assert updated["echo_mode"] == "speaker"
    assert updated["barge_in_enabled"] is False
    assert updated["output_volume"] == 0.7
    assert updated["speed"] == 1.25
    assert updated["input_device"] is None
    assert updated["output_device"] == "Speakers (USB)"
    assert updated["partial_transcripts"] is False


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"unknown": 1}, "VOICE_SETTING_UNKNOWN"),
        ({"echo_mode": "laptop"}, "VOICE_SETTING_INVALID"),
        ({"barge_in_enabled": "yes"}, "VOICE_SETTING_INVALID"),
        ({"barge_in_enabled": 1}, "VOICE_SETTING_INVALID"),
        ({"output_volume": 2.0}, "VOICE_SETTING_INVALID"),
        ({"output_volume": True}, "VOICE_SETTING_INVALID"),
        ({"speed": 0.2}, "VOICE_SETTING_INVALID"),
        ({"speed": 2.5}, "VOICE_SETTING_INVALID"),
        ({"vad_threshold": 0.0}, "VOICE_SETTING_INVALID"),
        ({"endpoint_silence_ms": 50}, "VOICE_SETTING_INVALID"),
        ({"endpoint_silence_ms": 1.5}, "VOICE_SETTING_INVALID"),
        ({"language": "fr"}, "VOICE_SETTING_INVALID"),
        ({"input_device": 1.5}, "VOICE_SETTING_INVALID"),
        ({"input_device": True}, "VOICE_SETTING_INVALID"),
        ({"wake_word_enabled": "on"}, "VOICE_SETTING_INVALID"),
        ({"push_to_talk_enabled": 0}, "VOICE_SETTING_INVALID"),
        ({"partial_transcripts": "no"}, "VOICE_SETTING_INVALID"),
    ],
)
def test_invalid_settings_are_rejected_without_partial_application(
    changes: dict[str, object], code: str
) -> None:
    original = dict(DEFAULT_VOICE_SETTINGS)
    with pytest.raises(SoraError) as caught:
        validate_voice_settings_changes(original, {"speed": 1.5, **changes})
    assert caught.value.code == code
    assert caught.value.status_code == 422
    assert original == DEFAULT_VOICE_SETTINGS


def test_settings_payload_must_be_an_object() -> None:
    with pytest.raises(SoraError) as caught:
        validate_voice_settings_changes(DEFAULT_VOICE_SETTINGS, [])  # type: ignore[arg-type]
    assert caught.value.code == "VOICE_SETTING_INVALID"
