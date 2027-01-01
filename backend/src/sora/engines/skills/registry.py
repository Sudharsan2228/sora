from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from sora.core.ids import utc_now
from sora.engines.skills.builtin import builtin_skills
from sora.engines.skills.manifest import SkillHandler, SkillManifest
from sora.engines.skills.windows import WindowsSkillAdapters
from sora.persistence.database import Database
from sora.schemas import SkillOut


@dataclass(frozen=True, slots=True)
class RegisteredSkill:
    manifest: SkillManifest
    handler: SkillHandler
    source: str = "builtin"
    status: str = "enabled"


class SkillRegistry:
    """Trusted skill registry: manifests plus in-process handler references."""

    def __init__(self, db: Database) -> None:
        self.db = db
        self._skills: dict[str, RegisteredSkill] = {}

    async def register_builtins(self, windows: WindowsSkillAdapters | None = None) -> None:
        for manifest, handler in builtin_skills(windows):
            await self.register(manifest, handler, source="builtin")

    async def register(
        self,
        manifest: SkillManifest,
        handler: SkillHandler,
        *,
        source: str = "builtin",
    ) -> RegisteredSkill:
        existing = self._skills.get(manifest.slug)
        if existing is not None and existing.manifest.version != manifest.version:
            # Phase 2 supports one active version per slug. Versioned multi-
            # version resolution is intentionally left to the dynamic skills
            # phase (Phase 7).
            self._skills.pop(manifest.slug, None)
        registered = RegisteredSkill(manifest=manifest, handler=handler, source=source)
        self._skills[manifest.slug] = registered
        now = utc_now()
        await self.db.execute(
            """
            INSERT INTO skills (
                slug, version, manifest_json, manifest_hash, source, status,
                approval_metadata_json, registered_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, 'enabled', NULL, ?, ?)
            ON CONFLICT (slug, version) DO UPDATE SET
                manifest_json = excluded.manifest_json,
                manifest_hash = excluded.manifest_hash,
                source = excluded.source,
                status = excluded.status,
                updated_at = excluded.updated_at
            """,
            (
                manifest.slug,
                manifest.version,
                manifest.canonical_json(),
                manifest.manifest_hash(),
                source,
                now,
                now,
            ),
        )
        return registered

    def get(self, slug: str) -> RegisteredSkill | None:
        return self._skills.get(slug)

    def require(self, slug: str) -> RegisteredSkill:
        skill = self._skills.get(slug)
        if skill is None:
            raise KeyError(slug)
        return skill

    def catalog(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for slug in sorted(self._skills):
            skill = self._skills[slug]
            manifest = skill.manifest
            items.append(
                {
                    "slug": manifest.slug,
                    "version": manifest.version,
                    "name": manifest.name,
                    "description": manifest.description,
                    "capabilities": manifest.capabilities,
                    "input_schema": manifest.input_schema,
                    "supported_outcomes": manifest.supported_outcomes,
                    "idempotent": manifest.idempotent,
                }
            )
        return items

    def list_registered(self) -> list[RegisteredSkill]:
        return [self._skills[slug] for slug in sorted(self._skills)]

    def get_for_api(self, slug: str) -> dict[str, Any] | None:
        skill = self._skills.get(slug)
        if skill is None:
            return None
        manifest = skill.manifest
        return SkillOut(
            slug=manifest.slug,
            version=manifest.version,
            name=manifest.name,
            description=manifest.description,
            capabilities=manifest.capabilities,
            input_schema=manifest.input_schema,
            output_schema=manifest.output_schema,
            supported_outcomes=manifest.supported_outcomes,
            idempotent=manifest.idempotent,
            timeout_seconds=manifest.timeout_seconds,
            source=skill.source,
            status=skill.status,
            manifest_hash=manifest.manifest_hash(),
            registered_at=utc_now(),
        ).model_dump(mode="json")

    async def list_from_db(self) -> list[dict[str, Any]]:
        rows = await self.db.fetchall(
            "SELECT * FROM skills ORDER BY slug ASC, version DESC"
        )
        result: list[dict[str, Any]] = []
        for row in rows:
            try:
                manifest = json.loads(row["manifest_json"])
            except json.JSONDecodeError:
                continue
            result.append(
                {
                    "slug": row["slug"],
                    "version": row["version"],
                    "name": manifest.get("name", row["slug"]),
                    "description": manifest.get("description", ""),
                    "capabilities": manifest.get("capabilities", []),
                    "input_schema": manifest.get("input_schema", {}),
                    "output_schema": manifest.get("output_schema", {}),
                    "supported_outcomes": manifest.get("supported_outcomes", []),
                    "idempotent": bool(manifest.get("idempotent", True)),
                    "timeout_seconds": manifest.get("timeout_seconds", 30.0),
                    "source": row["source"],
                    "status": row["status"],
                    "manifest_hash": row["manifest_hash"],
                    "registered_at": row["registered_at"],
                }
            )
        return result
