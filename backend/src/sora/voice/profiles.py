"""External, versioned voice profiles and their SQLite index.

Profiles are data, not code. The JSON file on disk under
``<data_dir>/voices/<id>/profile.json`` is the source of truth; SQLite only
indexes the files for fast listing. Validation mirrors the Voice Worker's
``voice_configuration.py`` so Core can reject bad profiles before any RPC.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from sora.core.events import EventBus
from sora.core.ids import utc_now
from sora.persistence.voice import VoiceProfileRepository
from sora.schemas import VoiceProfileOut, VoiceProfileRecord

SUPPORTED_ENGINES = ("f5_tts", "kokoro")
SUPPORTED_LANGUAGES = ("en",)
_ID_PATTERN = re.compile(r"^[a-z][a-z0-9_\-]{1,63}$")
_SHA_PATTERN = re.compile(r"^[0-9a-f]{64}$")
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
    def __init__(self, code: str, message: str, *, status_code: int = 422) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code

    def to_dict(self) -> dict[str, str]:
        return {"code": self.code, "message": self.message}


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _require_string(raw: dict[str, Any], key: str) -> str:
    value = raw.get(key)
    if not isinstance(value, str) or not value.strip():
        raise VoiceProfileError(
            "VOICE_PROFILE_FIELD", f"Profile field '{key}' must be a non-empty string."
        )
    return value.strip()


def validate_profile(
    raw: Any,
    *,
    data_dir: Path,
    verify_audio: bool = True,
) -> dict[str, Any]:
    """Return a normalised copy of ``raw`` or raise :class:`VoiceProfileError`."""

    if not isinstance(raw, dict):
        raise VoiceProfileError("VOICE_PROFILE_SHAPE", "Voice profile root must be a JSON object.")
    data = dict(raw)
    for key in _REQUIRED_FIELDS:
        if key not in data:
            raise VoiceProfileError(
                "VOICE_PROFILE_FIELD", f"Profile is missing required field '{key}'."
            )
    for key in ("speed", "generation_settings", "style_variants"):
        if key in data and data[key] is None:
            data.pop(key)

    profile_id = _require_string(data, "id")
    if not _ID_PATTERN.match(profile_id):
        raise VoiceProfileError(
            "VOICE_PROFILE_ID",
            "Profile id must match ^[a-z][a-z0-9_-]{1,63}$ (lowercase letters, digits, '_' or '-').",
        )
    engine = _require_string(data, "engine")
    if engine not in SUPPORTED_ENGINES:
        raise VoiceProfileError(
            "VOICE_PROFILE_ENGINE",
            f"Unsupported voice engine '{engine}'. Supported: {', '.join(SUPPORTED_ENGINES)}.",
        )
    version = data.get("version")
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        raise VoiceProfileError(
            "VOICE_PROFILE_VERSION", "Profile field 'version' must be an integer >= 1."
        )
    name = _require_string(data, "name")
    checkpoint = _require_string(data, "checkpoint")
    language = _require_string(data, "language")
    if language.lower() not in SUPPORTED_LANGUAGES:
        raise VoiceProfileError(
            "VOICE_PROFILE_LANGUAGE",
            f"Unsupported profile language '{language}'. Supported: {', '.join(SUPPORTED_LANGUAGES)}.",
        )
    preset = None
    reference_audio_path = expected_sha = reference_text = ""
    if engine == "f5_tts":
        reference_audio_path = _require_string(data, "reference_audio_path")
        expected_sha = _require_string(data, "reference_audio_sha256").lower()
        if not _SHA_PATTERN.fullmatch(expected_sha):
            raise VoiceProfileError(
                "VOICE_PROFILE_HASH",
                "Profile field 'reference_audio_sha256' must be a 64-character hex SHA-256.",
            )
        reference_text = _require_string(data, "reference_text")
    else:
        preset = _require_string(data, "preset")
        if checkpoint != "kokoro-v1.0-int8" or preset != "af_heart":
            raise VoiceProfileError("VOICE_PROFILE_PRESET", "Choose the supported Kokoro stock voice and checkpoint.")
        model_dir = data_dir / "models" / "kokoro"
        if verify_audio and not all((model_dir / name).is_file() for name in
                                    ("kokoro-v1.0.int8.onnx", "voices-v1.0.bin")):
            raise VoiceProfileError("VOICE_MODEL_MISSING", "Install the local Kokoro voice assets first.")
    license_note = _require_string(data, "license_note")
    consent = data.get("consent_recorded", False)
    if consent is not True:
        raise VoiceProfileError(
            "VOICE_PROFILE_CONSENT",
            "Profile requires consent_recorded=true: only user-owned or authorized reference voices may be used.",
        )

    description = data.get("description", "")
    if not isinstance(description, str):
        raise VoiceProfileError("VOICE_PROFILE_FIELD", "Profile field 'description' must be a string.")
    speed = data.get("speed", 1.0)
    if isinstance(speed, bool) or not isinstance(speed, (int, float)) or not 0.5 <= float(speed) <= 2.0:
        raise VoiceProfileError(
            "VOICE_PROFILE_SPEED", "Profile field 'speed' must be a number between 0.5 and 2.0."
        )
    generation_settings = data.get("generation_settings", {})
    if not isinstance(generation_settings, dict):
        raise VoiceProfileError(
            "VOICE_PROFILE_FIELD", "Profile field 'generation_settings' must be an object."
        )
    style_variants = data.get("style_variants", {})
    if not isinstance(style_variants, dict):
        raise VoiceProfileError(
            "VOICE_PROFILE_FIELD", "Profile field 'style_variants' must be an object."
        )

    root = data_dir.resolve()
    if engine == "f5_tts":
        reference = Path(reference_audio_path)
        if reference.is_absolute() or reference.drive or reference.root:
            raise VoiceProfileError(
                "VOICE_PROFILE_REFERENCE_PATH",
                "reference_audio_path must be relative to the SORA data directory.",
            )
        resolved = (root / reference).resolve()
        try:
            resolved.relative_to(root)
        except ValueError as error:
            raise VoiceProfileError(
                "VOICE_PROFILE_REFERENCE_PATH",
                "reference_audio_path escapes the SORA data directory.",
            ) from error
        if verify_audio:
            if not resolved.is_file():
                raise VoiceProfileError(
                    "VOICE_PROFILE_AUDIO_MISSING", f"Reference audio not found: {resolved}"
                )
            if sha256_file(resolved) != expected_sha:
                raise VoiceProfileError(
                    "VOICE_PROFILE_AUDIO_HASH",
                    "Reference audio SHA-256 does not match the profile; refusing a mismatched voice reference.",
                )

    normalised = dict(data)
    normalised.update(
        {
            "id": profile_id,
            "name": name,
            "version": version,
            "engine": engine,
            "checkpoint": checkpoint,
            "language": language,
            "description": description,
            "reference_audio_path": reference_audio_path,
            "reference_audio_sha256": expected_sha,
            "reference_text": reference_text,
            "preset": preset,
            "speed": float(speed),
            "generation_settings": generation_settings,
            "style_variants": style_variants,
            "license_note": license_note,
            "consent_recorded": True,
        }
    )
    return normalised


def _dump_profile(raw: dict[str, Any]) -> str:
    return json.dumps(raw, ensure_ascii=False, indent=2) + "\n"


class VoiceProfileService:
    def __init__(self, *, data_dir: Path, repository: VoiceProfileRepository, events: EventBus) -> None:
        self.data_dir = Path(data_dir)
        self.voices_dir = self.data_dir / "voices"
        self.repository = repository
        self.events = events

    # -- paths ---------------------------------------------------------------

    def profile_path(self, profile_id: str) -> Path:
        return self.voices_dir / profile_id / "profile.json"

    def _profile_files(self) -> list[Path]:
        if not self.voices_dir.is_dir():
            return []
        found: list[Path] = []
        for path in sorted(self.voices_dir.rglob("*.json")):
            if path.name.startswith("profile"):
                found.append(path)
        return found

    # -- validation ----------------------------------------------------------

    def validate(self, raw: Any, *, verify_audio: bool = True) -> dict[str, Any]:
        return validate_profile(raw, data_dir=self.data_dir, verify_audio=verify_audio)

    def validate_record(self, record: VoiceProfileRecord) -> dict[str, Any]:
        """Validate the profile from its source file (the file is authoritative)."""

        path = Path(record.source_path)
        try:
            raw = json.loads(path.read_text(encoding="utf-8-sig"))
        except FileNotFoundError as error:
            raise VoiceProfileError(
                "VOICE_PROFILE_MISSING",
                f"Voice profile file is missing: {path}",
                status_code=404,
            ) from error
        except (OSError, ValueError) as error:
            raise VoiceProfileError(
                "VOICE_PROFILE_UNREADABLE",
                f"Voice profile is not valid JSON: {path}: {error}",
            ) from error
        normalised = self.validate(raw, verify_audio=True)
        if normalised["id"] != record.id:
            raise VoiceProfileError(
                "VOICE_PROFILE_ID",
                f"Profile file id '{normalised['id']}' does not match index id '{record.id}'.",
            )
        return normalised

    # -- index / CRUD --------------------------------------------------------

    async def refresh(self) -> list[VoiceProfileOut]:
        """Scan ``<data_dir>/voices`` and re-index every profile file."""

        seen: set[str] = set()
        for path in self._profile_files():
            try:
                raw = json.loads(path.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                continue
            if not isinstance(raw, dict):
                continue
            raw_id = raw.get("id")
            if not isinstance(raw_id, str) or not _ID_PATTERN.match(raw_id):
                continue
            profile_id = raw_id
            seen.add(profile_id)
            error: dict[str, Any] | None = None
            normalised: dict[str, Any] | None = None
            try:
                normalised = self.validate(raw, verify_audio=True)
            except VoiceProfileError as exc:
                error = exc.to_dict()
                try:
                    normalised = self.validate(raw, verify_audio=False)
                except VoiceProfileError:
                    normalised = None
            effective = normalised or raw
            await self.repository.upsert(
                profile_id=profile_id,
                name=str(effective.get("name") or profile_id),
                version=effective.get("version") if isinstance(effective.get("version"), int) else 1,
                engine=str(effective.get("engine") or "unknown"),
                language=str(effective.get("language") or "en"),
                source_path=str(path.resolve()),
                raw=effective,
                valid=error is None,
                validation_error=error,
                clear_active=error is not None,
            )
        for record in await self.repository.list():
            if record.id not in seen:
                await self.repository.delete(record.id)
        records = await self.repository.list()
        return [self.out_from_record(record) for record in records]

    async def list_profiles(self) -> list[VoiceProfileOut]:
        records = await self.repository.list()
        return [self.out_from_record(record) for record in records]

    async def get(self, profile_id: str) -> VoiceProfileOut | None:
        record = await self.repository.get(profile_id)
        return self.out_from_record(record) if record else None

    async def create(self, raw: dict[str, Any]) -> VoiceProfileOut:
        normalised = self.validate(raw, verify_audio=True)
        profile_id = normalised["id"]
        existing = await self.repository.get(profile_id)
        if existing is not None or self.profile_path(profile_id).exists():
            raise VoiceProfileError(
                "VOICE_PROFILE_EXISTS",
                f"Voice profile '{profile_id}' already exists.",
                status_code=409,
            )
        path = self.profile_path(profile_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_dump_profile(normalised), encoding="utf-8")
        record = await self.repository.upsert(
            profile_id=profile_id,
            name=normalised["name"],
            version=normalised["version"],
            engine=normalised["engine"],
            language=normalised["language"],
            source_path=str(path.resolve()),
            raw=normalised,
            valid=True,
        )
        await self.events.publish("voice.profile_created", {"profile": self.out_from_record(record).model_dump(mode="json")})
        return self.out_from_record(record)

    async def update(self, profile_id: str, patch: dict[str, Any]) -> VoiceProfileOut:
        record = await self.repository.get(profile_id)
        if record is None:
            raise VoiceProfileError("VOICE_PROFILE_MISSING", f"Voice profile '{profile_id}' not found.", status_code=404)
        if not isinstance(patch, dict):
            raise VoiceProfileError("VOICE_PROFILE_SHAPE", "Profile patch must be a JSON object.")
        path = Path(record.source_path)
        base = dict(record.raw)
        if path.is_file():
            try:
                on_disk = json.loads(path.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                on_disk = None
            if isinstance(on_disk, dict):
                base = dict(on_disk)
        merged = dict(base)
        merged.update(patch)
        if "id" in patch and patch["id"] != profile_id:
            raise VoiceProfileError("VOICE_PROFILE_ID", "A profile's id cannot be changed.")
        merged["id"] = profile_id
        normalised = self.validate(merged, verify_audio=True)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_dump_profile(normalised), encoding="utf-8")
        updated = await self.repository.upsert(
            profile_id=profile_id,
            name=normalised["name"],
            version=normalised["version"],
            engine=normalised["engine"],
            language=normalised["language"],
            source_path=str(path.resolve()),
            raw=normalised,
            valid=True,
            clear_active=True,
        )
        await self.events.publish("voice.profile_updated", {"profile": self.out_from_record(updated).model_dump(mode="json")})
        return self.out_from_record(updated)

    async def mark_active(self, profile_id: str | None) -> None:
        await self.repository.set_active(profile_id)

    async def active_record(self) -> VoiceProfileRecord | None:
        return await self.repository.active()

    async def activate(self, profile_id: str) -> VoiceProfileOut:
        """Validate the external file again and mark the profile active in the index."""

        record = await self.repository.get(profile_id)
        if record is None:
            raise VoiceProfileError("VOICE_PROFILE_MISSING", f"Voice profile '{profile_id}' not found.", status_code=404)
        try:
            self.validate_record(record)
        except VoiceProfileError as exc:
            await self.repository.upsert(
                profile_id=record.id,
                name=record.name,
                version=record.version,
                engine=record.engine,
                language=record.language,
                source_path=record.source_path,
                raw=record.raw,
                valid=False,
                validation_error=exc.to_dict(),
                clear_active=True,
            )
            raise
        await self.repository.set_active(profile_id)
        refreshed = await self.repository.get(profile_id)
        assert refreshed is not None
        out = self.out_from_record(refreshed)
        await self.events.publish("voice.profile_activated", {"profile_id": profile_id, "profile": out.model_dump(mode="json")})
        return out

    async def deactivate(self) -> None:
        await self.repository.set_active(None)

    # -- serialisation -------------------------------------------------------

    def out_from_record(self, record: VoiceProfileRecord) -> VoiceProfileOut:
        raw = record.raw or {}
        return VoiceProfileOut(
            id=record.id,
            name=record.name,
            version=record.version,
            engine=record.engine,
            checkpoint=str(raw.get("checkpoint") or ""),
            language=record.language,
            description=str(raw.get("description") or ""),
            reference_audio_path=str(raw.get("reference_audio_path") or ""),
            reference_audio_sha256=str(raw.get("reference_audio_sha256") or ""),
            reference_text=str(raw.get("reference_text") or ""),
            preset=raw.get("preset") if isinstance(raw.get("preset"), str) else None,
            speed=float(raw.get("speed") or 1.0) if isinstance(raw.get("speed", 1.0), (int, float)) else 1.0,
            generation_settings=raw.get("generation_settings") if isinstance(raw.get("generation_settings"), dict) else {},
            style_variants=raw.get("style_variants") if isinstance(raw.get("style_variants"), dict) else {},
            license_note=str(raw.get("license_note") or ""),
            consent_recorded=raw.get("consent_recorded") is True,
            active=record.active,
            valid=record.valid,
            error=record.validation_error,
            source_path=record.source_path,
            created_at=record.created_at,
            updated_at=record.updated_at,
        )


__all__ = [
    "SUPPORTED_ENGINES",
    "SUPPORTED_LANGUAGES",
    "VoiceProfileError",
    "VoiceProfileService",
    "sha256_file",
    "validate_profile",
    "utc_now",
]
