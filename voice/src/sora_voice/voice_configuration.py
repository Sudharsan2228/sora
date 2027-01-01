"""Versioned, external voice profile configuration.

A profile is data, not code: reference audio, its exact transcript, language,
engine checkpoint and consent/license metadata all live outside Core. Loading
validates every field and the reference recording hash before anything is
synthesized.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

SUPPORTED_ENGINES = ("f5_tts", "kokoro")
_ID_PATTERN = re.compile(r"^[a-z][a-z0-9_\-]{1,63}$")
_REQUIRED_FIELDS = (
    "id",
    "name",
    "version",
    "engine",
    "checkpoint",
    "language",
    "license_note",
)


class VoiceProfileError(ValueError):
    """A voice profile is missing data or fails validation."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def default_data_root() -> Path:
    """Return SORA's per-user data directory (mirrors the Core default)."""

    override = os.environ.get("SORA_DATA_DIR")
    if override:
        return Path(override)
    local = os.environ.get("LOCALAPPDATA")
    if local:
        return Path(local) / "SORA"
    return Path.home() / ".local" / "share" / "SORA"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


@dataclass(frozen=True)
class VoiceProfile:
    id: str
    name: str
    version: int
    engine: str
    checkpoint: str
    language: str
    description: str
    reference_audio_path: str
    reference_audio_sha256: str
    reference_text: str
    preset: str | None = None
    speed: float = 1.0
    generation_settings: dict[str, Any] = field(default_factory=dict)
    style_variants: dict[str, str | None] = field(default_factory=dict)
    license_note: str = ""
    consent_recorded: bool = False
    # Absolute path resolved from the SORA data root; not stored in JSON.
    reference_file: Path | None = field(default=None, compare=False)


def _require_string(data: dict[str, Any], key: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise VoiceProfileError(
            "VOICE_PROFILE_FIELD", f"Profile field '{key}' must be a non-empty string."
        )
    return value.strip()


def load_profile(
    path: str | Path,
    *,
    data_root: str | Path | None = None,
    verify_audio: bool = True,
) -> VoiceProfile:
    """Load and validate a profile JSON file.

    Relative ``reference_audio_path`` values resolve against ``data_root``
    (default ``%LOCALAPPDATA%\\SORA``), matching the master plan's layout.
    Raises :class:`VoiceProfileError` with a machine-readable code for every
    validation failure.
    """

    profile_path = Path(path)
    try:
        raw = json.loads(profile_path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError as error:
        raise VoiceProfileError(
            "VOICE_PROFILE_MISSING", f"Voice profile not found: {profile_path}"
        ) from error
    except (OSError, ValueError) as error:
        raise VoiceProfileError(
            "VOICE_PROFILE_UNREADABLE",
            f"Voice profile is not valid JSON: {profile_path}: {error}",
        ) from error
    return parse_profile(raw, data_root=data_root, verify_audio=verify_audio)


def parse_profile(
    raw: Any,
    *,
    data_root: str | Path | None = None,
    verify_audio: bool = True,
) -> VoiceProfile:
    """Validate an already-parsed profile mapping (used by the loader and RPC)."""

    if not isinstance(raw, dict):
        raise VoiceProfileError(
            "VOICE_PROFILE_SHAPE", "Voice profile root must be a JSON object."
        )
    raw = dict(raw)
    for key in _REQUIRED_FIELDS:
        if key not in raw:
            raise VoiceProfileError(
                "VOICE_PROFILE_FIELD", f"Profile is missing required field '{key}'."
            )
    # Optional fields are validated explicitly so booleans/numbers cannot slip in.
    for key in ("threshold", "speed", "generation_settings", "style_variants"):
        if key in raw and raw[key] is None:
            raw.pop(key)

    profile_id = _require_string(raw, "id")
    if not _ID_PATTERN.match(profile_id):
        raise VoiceProfileError(
            "VOICE_PROFILE_ID",
            "Profile id must match ^[a-z][a-z0-9_-]{1,63}$ (lowercase letters, digits, '_' or '-').",
        )
    engine = _require_string(raw, "engine")
    if engine not in SUPPORTED_ENGINES:
        raise VoiceProfileError(
            "VOICE_PROFILE_ENGINE",
            f"Unsupported voice engine '{engine}'. Supported: {', '.join(SUPPORTED_ENGINES)}.",
        )
    version = raw.get("version")
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        raise VoiceProfileError(
            "VOICE_PROFILE_VERSION", "Profile field 'version' must be an integer >= 1."
        )

    name = _require_string(raw, "name")
    checkpoint = _require_string(raw, "checkpoint")
    language = _require_string(raw, "language")
    preset = None
    reference_audio_path = expected_sha = reference_text = ""
    if engine == "f5_tts":
        reference_audio_path = _require_string(raw, "reference_audio_path")
        expected_sha = _require_string(raw, "reference_audio_sha256").lower()
        if not re.fullmatch(r"[0-9a-f]{64}", expected_sha):
            raise VoiceProfileError(
                "VOICE_PROFILE_HASH",
                "Profile field 'reference_audio_sha256' must be a 64-character hex SHA-256.",
            )
        reference_text = _require_string(raw, "reference_text")
    else:
        preset = _require_string(raw, "preset")
        if checkpoint != "kokoro-v1.0-int8" or preset != "af_heart" or language.casefold() != "en":
            raise VoiceProfileError("VOICE_PROFILE_PRESET", "Choose the supported Kokoro English stock voice and checkpoint.")
    license_note = _require_string(raw, "license_note")
    consent = raw.get("consent_recorded", False)
    if consent is not True:
        raise VoiceProfileError(
            "VOICE_PROFILE_CONSENT",
            "Profile requires consent_recorded=true: only user-owned or authorized reference voices may be used.",
        )

    description = raw.get("description", "")
    if not isinstance(description, str):
        raise VoiceProfileError(
            "VOICE_PROFILE_FIELD", "Profile field 'description' must be a string."
        )
    speed = raw.get("speed", 1.0)
    if isinstance(speed, bool) or not isinstance(speed, (int, float)) or not 0.5 <= float(speed) <= 2.0:
        raise VoiceProfileError(
            "VOICE_PROFILE_SPEED", "Profile field 'speed' must be a number between 0.5 and 2.0."
        )
    generation_settings = raw.get("generation_settings", {})
    if not isinstance(generation_settings, dict):
        raise VoiceProfileError(
            "VOICE_PROFILE_FIELD", "Profile field 'generation_settings' must be an object."
        )
    style_variants = raw.get("style_variants", {})
    if not isinstance(style_variants, dict):
        raise VoiceProfileError(
            "VOICE_PROFILE_FIELD", "Profile field 'style_variants' must be an object."
        )

    root = Path(data_root) if data_root is not None else default_data_root()
    if engine == "kokoro" and verify_audio:
        model_dir = root / "models" / "kokoro"
        if not all((model_dir / name).is_file() for name in ("kokoro-v1.0.int8.onnx", "voices-v1.0.bin")):
            raise VoiceProfileError("VOICE_MODEL_MISSING", "Install the local Kokoro voice assets first.")
    reference = (root / reference_audio_path).resolve() if reference_audio_path else None
    if verify_audio and reference is not None:
        if not reference.is_file():
            raise VoiceProfileError(
                "VOICE_PROFILE_AUDIO_MISSING",
                f"Reference audio not found: {reference}",
            )
        actual_sha = sha256_file(reference)
        if actual_sha != expected_sha:
            raise VoiceProfileError(
                "VOICE_PROFILE_AUDIO_HASH",
                "Reference audio SHA-256 does not match the profile; refusing a mismatched voice reference.",
            )

    return VoiceProfile(
        id=profile_id,
        name=name,
        version=version,
        engine=engine,
        checkpoint=checkpoint,
        language=language,
        description=description,
        reference_audio_path=reference_audio_path,
        reference_audio_sha256=expected_sha,
        reference_text=reference_text,
        preset=preset,
        speed=float(speed),
        generation_settings=dict(generation_settings),
        style_variants=dict(style_variants),
        license_note=license_note,
        consent_recorded=bool(consent),
        reference_file=reference,
    )
