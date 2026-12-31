from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sora.engines.skills.manifest import ExpectedOutcome
from sora.engines.skills.workspace import WorkspacePathError, resolve_inside_workspace

_READ_LIMIT_BYTES = 1_000_000
_EXCERPT_CHARS = 20_000


@dataclass(frozen=True, slots=True)
class Observation:
    source: str
    observation_type: str
    payload: dict[str, Any]
    summary: str
    payload_hash: str
    artifact_ref: str | None = None


def _hash_payload(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class PerceptionService:
    """Collects fresh, read-only observations from the workspace filesystem.

    Verification consumes these observations; it never treats an executor's
    output as proof that a side effect happened.
    """

    def __init__(self, workspace_root: Path) -> None:
        self.workspace_root = Path(workspace_root)

    def _observe_sync(self, raw_path: str) -> dict[str, Any]:
        target = resolve_inside_workspace(self.workspace_root, raw_path)
        payload: dict[str, Any] = {
            "path": raw_path,
            "exists": False,
            "is_file": False,
            "is_dir": False,
            "size_bytes": None,
            "sha256": None,
            "text_excerpt": None,
            "text_truncated": False,
            "entries": [],
        }
        if not target.exists():
            return payload
        payload["exists"] = True
        if target.is_dir():
            payload["is_dir"] = True
            try:
                payload["entries"] = sorted(child.name for child in target.iterdir())[:100]
            except OSError:
                payload["entries"] = []
            return payload
        if target.is_file():
            payload["is_file"] = True
            try:
                size = target.stat().st_size
                payload["size_bytes"] = size
                with target.open("rb") as handle:
                    data = handle.read(_READ_LIMIT_BYTES + 1)
                truncated_bytes = len(data) > _READ_LIMIT_BYTES
                data = data[: _READ_LIMIT_BYTES]
                # Hash the bytes actually observed. For files larger than the
                # read limit the hash covers the prefix and the truncation is
                # recorded explicitly in the evidence.
                payload["sha256"] = hashlib.sha256(data).hexdigest()
                text = data.decode("utf-8", errors="replace")
                payload["text_excerpt"] = text[:_EXCERPT_CHARS]
                payload["text_truncated"] = truncated_bytes or len(text) > _EXCERPT_CHARS
            except OSError as error:
                payload["read_error"] = str(error)
        return payload

    async def observe_path(self, expected_outcome: ExpectedOutcome) -> Observation:
        try:
            payload = await asyncio.to_thread(self._observe_sync, expected_outcome.path)
        except WorkspacePathError as error:
            payload = {
                "path": expected_outcome.path,
                "exists": False,
                "is_file": False,
                "is_dir": False,
                "accessible": False,
                "error_code": error.code,
                "error": error.message,
            }
        payload_hash = _hash_payload(payload)
        if payload.get("accessible") is False:
            summary = f"path observation rejected: {payload.get('error_code')}"
        elif payload.get("exists"):
            kind = "directory" if payload.get("is_dir") else "file"
            summary = f"{expected_outcome.path}: {kind} exists"
        else:
            summary = f"{expected_outcome.path}: does not exist"
        return Observation(
            source="perception.filesystem",
            observation_type="path_state",
            payload=payload,
            summary=summary,
            payload_hash=payload_hash,
        )
