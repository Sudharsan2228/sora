from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from sora.core.events import EventBus
from sora.persistence.database import Database
from sora.persistence.voice import VoiceProfileRepository
from sora.voice.profiles import VoiceProfileError, VoiceProfileService, validate_profile


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def profile_payload(
    data_dir: Path,
    *,
    profile_id: str = "voice_primary",
    audio: bytes = b"RIFF-valid-reference-audio",
    **overrides: Any,
) -> dict[str, Any]:
    relative = f"voices/{profile_id}/reference.wav"
    target = data_dir / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(audio)
    payload: dict[str, Any] = {
        "id": profile_id,
        "name": "Primary Voice",
        "version": 1,
        "engine": "f5_tts",
        "checkpoint": "local-f5",
        "language": "en",
        "description": "Warm, clear, moderate pace",
        "reference_audio_path": relative,
        "reference_audio_sha256": sha256(audio),
        "reference_text": "This is the exact reference transcript.",
        "speed": 1.0,
        "generation_settings": {},
        "style_variants": {"casual": None, "focus": None},
        "license_note": "User-owned recording",
        "consent_recorded": True,
    }
    payload.update(overrides)
    return payload


def error_code(raw: Any, data_dir: Path, **kwargs: Any) -> str:
    with pytest.raises(VoiceProfileError) as caught:
        validate_profile(raw, data_dir=data_dir, **kwargs)
    return caught.value.code


def test_valid_profile_is_normalised(tmp_path: Path) -> None:
    raw = profile_payload(tmp_path)
    normalised = validate_profile(raw, data_dir=tmp_path)
    assert normalised["id"] == "voice_primary"
    assert normalised["consent_recorded"] is True
    assert normalised["reference_audio_path"] == "voices/voice_primary/reference.wav"


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"id": "Bad ID"}, "VOICE_PROFILE_ID"),
        ({"engine": "cloud_tts"}, "VOICE_PROFILE_ENGINE"),
        ({"version": 0}, "VOICE_PROFILE_VERSION"),
        ({"version": True}, "VOICE_PROFILE_VERSION"),
        ({"language": "fr"}, "VOICE_PROFILE_LANGUAGE"),
        ({"reference_audio_sha256": "not-a-hash"}, "VOICE_PROFILE_HASH"),
        ({"consent_recorded": False}, "VOICE_PROFILE_CONSENT"),
        ({"speed": 5.0}, "VOICE_PROFILE_SPEED"),
        ({"speed": True}, "VOICE_PROFILE_SPEED"),
        ({"generation_settings": []}, "VOICE_PROFILE_FIELD"),
        ({"style_variants": "warm"}, "VOICE_PROFILE_FIELD"),
        ({"reference_text": "   "}, "VOICE_PROFILE_FIELD"),
        ({"reference_audio_path": "../outside.wav"}, "VOICE_PROFILE_REFERENCE_PATH"),
    ],
)
def test_profile_field_validation(tmp_path: Path, overrides: dict[str, Any], code: str) -> None:
    raw = profile_payload(tmp_path, **overrides)
    assert error_code(raw, tmp_path) == code


def test_profile_missing_fields_and_shapes(tmp_path: Path) -> None:
    assert error_code([], tmp_path) == "VOICE_PROFILE_SHAPE"
    raw = profile_payload(tmp_path)
    del raw["reference_text"]
    assert error_code(raw, tmp_path) == "VOICE_PROFILE_FIELD"


def test_profile_audio_missing_and_hash_mismatch(tmp_path: Path) -> None:
    raw = profile_payload(tmp_path)
    (tmp_path / raw["reference_audio_path"]).unlink()
    assert error_code(raw, tmp_path) == "VOICE_PROFILE_AUDIO_MISSING"
    # Metadata-only validation can still normalise a broken-audio profile so it
    # can be listed as invalid without hiding it.
    normalised = validate_profile(raw, data_dir=tmp_path, verify_audio=False)
    assert normalised["id"] == raw["id"]

    raw = profile_payload(tmp_path)
    (tmp_path / raw["reference_audio_path"]).write_bytes(b"tampered")
    assert error_code(raw, tmp_path) == "VOICE_PROFILE_AUDIO_HASH"


def test_stock_natural_voice_profile_requires_assets_and_accepts_no_reference(tmp_path: Path) -> None:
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
    }
    assert error_code(raw, tmp_path) == "VOICE_MODEL_MISSING"
    model_dir = tmp_path / "models" / "kokoro"
    model_dir.mkdir(parents=True)
    (model_dir / "kokoro-v1.0.int8.onnx").write_bytes(b"model")
    (model_dir / "voices-v1.0.bin").write_bytes(b"voices")
    normalised = validate_profile(raw, data_dir=tmp_path)
    assert normalised["engine"] == "kokoro"
    assert normalised["preset"] == "af_heart"
    assert normalised["reference_audio_path"] == ""
    assert error_code({**raw, "preset": "am_adam"}, tmp_path) == "VOICE_PROFILE_PRESET"
    assert error_code({**raw, "checkpoint": "other"}, tmp_path) == "VOICE_PROFILE_PRESET"
    assert error_code({**raw, "language": "fr"}, tmp_path) == "VOICE_PROFILE_LANGUAGE"


async def _service(tmp_path: Path) -> tuple[Database, VoiceProfileService, EventBus]:
    db = Database(tmp_path / "sora.db")
    await db.connect()
    events = EventBus(db)
    service = VoiceProfileService(
        data_dir=tmp_path,
        repository=VoiceProfileRepository(db),
        events=events,
    )
    return db, service, events


async def test_profile_service_crud_activation_and_events(tmp_path: Path) -> None:
    db, service, events = await _service(tmp_path)
    try:
        created = await service.create(profile_payload(tmp_path))
        assert created.id == "voice_primary"
        assert created.active is False
        assert created.valid is True
        assert (tmp_path / "voices" / "voice_primary" / "profile.json").is_file()

        listed = await service.list_profiles()
        assert [p.id for p in listed] == ["voice_primary"]

        with pytest.raises(VoiceProfileError) as duplicate:
            await service.create(profile_payload(tmp_path))
        assert duplicate.value.code == "VOICE_PROFILE_EXISTS"
        assert duplicate.value.status_code == 409

        activated = await service.activate("voice_primary")
        assert activated.active is True
        (await service.active_record()).id == "voice_primary"
        rows = await db.fetchall("SELECT type FROM events WHERE type = 'voice.profile_activated'")
        assert len(rows) == 1

        updated = await service.update("voice_primary", {"name": "Updated Voice", "version": 2})
        assert updated.name == "Updated Voice"
        assert updated.version == 2
        # Editing an active profile deactivates it until it is explicitly re-activated.
        assert updated.active is False
        assert (await service.active_record()) is None
        on_disk = json.loads((tmp_path / "voices" / "voice_primary" / "profile.json").read_text("utf-8"))
        assert on_disk["version"] == 2

        with pytest.raises(VoiceProfileError) as missing:
            await service.update("unknown", {"name": "x"})
        assert missing.value.code == "VOICE_PROFILE_MISSING"

        with pytest.raises(VoiceProfileError) as changed_id:
            await service.update("voice_primary", {"id": "other_voice"})
        assert changed_id.value.code == "VOICE_PROFILE_ID"

        with pytest.raises(VoiceProfileError) as bad_update:
            await service.update("voice_primary", {"speed": 9.0})
        assert bad_update.value.code == "VOICE_PROFILE_SPEED"
        # A rejected update leaves the file untouched.
        assert json.loads((tmp_path / "voices" / "voice_primary" / "profile.json").read_text("utf-8"))["speed"] == 1.0

        await service.deactivate()
        assert rows is not None
    finally:
        await db.close()


async def test_profile_refresh_indexes_external_files_and_invalidates_bad_audio(tmp_path: Path) -> None:
    db, service, _ = await _service(tmp_path)
    try:
        await service.create(profile_payload(tmp_path, profile_id="voice_primary"))
        await service.activate("voice_primary")

        # Add a second profile directly on disk (external data is the source of truth).
        external = profile_payload(tmp_path, profile_id="voice_guest", audio=b"guest-audio")
        external_path = tmp_path / "voices" / "voice_guest" / "profile.json"
        external_path.write_text(json.dumps(external), "utf-8")

        refreshed = await service.refresh()
        assert {p.id for p in refreshed} == {"voice_primary", "voice_guest"}
        assert all(p.valid for p in refreshed)
        assert refreshed[0].id == "voice_primary" and refreshed[0].active is True

        # Corrupt the active profile's reference audio: refresh must flag it and
        # drop it from the active slot instead of trusting the old index row.
        (tmp_path / "voices" / "voice_primary" / "reference.wav").write_bytes(b"changed-audio")
        refreshed = await service.refresh()
        primary = next(p for p in refreshed if p.id == "voice_primary")
        assert primary.valid is False
        assert primary.error is not None and primary.error["code"] == "VOICE_PROFILE_AUDIO_HASH"
        assert primary.active is False
        assert await service.active_record() is None

        # Activating the broken profile fails validation and keeps the error visible.
        with pytest.raises(VoiceProfileError) as caught:
            await service.activate("voice_primary")
        assert caught.value.code == "VOICE_PROFILE_AUDIO_HASH"

        # Removing the external file drops it from the SQLite index on refresh.
        external_path.unlink()
        refreshed = await service.refresh()
        assert "voice_guest" not in [p.id for p in refreshed]
    finally:
        await db.close()


async def test_profile_index_survives_database_reopen(tmp_path: Path) -> None:
    db, service, _ = await _service(tmp_path)
    try:
        await service.create(profile_payload(tmp_path))
    finally:
        await db.close()

    db2 = Database(tmp_path / "sora.db")
    await db2.connect()
    try:
        service2 = VoiceProfileService(
            data_dir=tmp_path,
            repository=VoiceProfileRepository(db2),
            events=EventBus(db2),
        )
        profiles = await service2.list_profiles()
        assert [p.id for p in profiles] == ["voice_primary"]
        assert profiles[0].name == "Primary Voice"
    finally:
        await db2.close()
