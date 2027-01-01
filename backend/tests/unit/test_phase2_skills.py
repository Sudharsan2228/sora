from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from sora.engines.execution.errors import (
    InvalidArgumentsSkillError,
    PreconditionSkillError,
    SkillExecutionError,
    TransientSkillError,
)
from sora.engines.execution.gateway import ExecutionGateway
from sora.engines.skills.builtin import builtin_skills
from sora.engines.skills.manifest import SkillContext, SkillManifest
from sora.engines.skills.registry import RegisteredSkill, SkillRegistry
from sora.persistence.database import Database


def _context(tmp_path: Path, slug: str = "task") -> SkillContext:
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    return SkillContext(
        workspace_root=workspace,
        data_dir=tmp_path / "data",
        task_id=f"tsk_{slug}",
        step_id="stp_1",
        attempt=1,
    )


def _handler(slug: str):
    return next(handler for manifest, handler in builtin_skills() if manifest.slug == slug)


def _manifest(slug: str) -> SkillManifest:
    return next(manifest for manifest, _ in builtin_skills() if manifest.slug == slug)


async def test_registry_persists_manifests_and_exposes_safe_api(tmp_path: Path) -> None:
    db = Database(tmp_path / "skills.db")
    await db.connect()
    try:
        registry = SkillRegistry(db)
        await registry.register_builtins()
        assert len(registry.list_registered()) == 16
        stored = await registry.list_from_db()
        slugs = {row["slug"] for row in stored}
        assert {
            "fs.list_directory",
            "fs.read_text",
            "fs.write_text",
            "fs.create_directory",
            "fs.delete_path",
        } <= slugs
        assert {
            "windows.observe_foreground",
            "windows.list_processes",
            "windows.launch_app",
            "windows.show_window",
            "windows.run_command",
            "windows.read_clipboard",
            "windows.write_clipboard",
            "windows.capture_screen",
            "windows.inspect_controls",
            "windows.terminate_process",
            "windows.start_process",
        } <= slugs
        api = registry.get_for_api("fs.write_text")
        assert api is not None
        assert api["slug"] == "fs.write_text"
        assert api["version"] == "1.0.0"
        assert api["status"] == "enabled"
        assert len(api["manifest_hash"]) == 64
        # Builtin handlers are resolved from a fixed in-process mapping, never
        # from the name declared by a manifest.
        assert registry.get_for_api("missing.skill") is None
    finally:
        await db.close()


async def test_builtin_skills_operate_only_inside_workspace(tmp_path: Path) -> None:
    ctx = _context(tmp_path)
    gateway = ExecutionGateway()
    workspace = ctx.workspace_root.resolve()

    async def invoke(slug: str, arguments: dict[str, Any], context: SkillContext | None = None):
        manifest, handler = next(
            (m, h) for m, h in builtin_skills() if m.slug == slug
        )
        skill = RegisteredSkill(manifest=manifest, handler=handler)
        return await gateway.invoke(skill, arguments, context or ctx, timeout_seconds=manifest.timeout_seconds)

    created = await invoke("fs.create_directory", {"path": "projects/demo"})
    assert created == {"path": "projects/demo", "created": True}
    again = await invoke("fs.create_directory", {"path": "projects/demo"})
    assert again["created"] is False

    written = await invoke(
        "fs.write_text", {"path": "projects/demo/readme.txt", "content": "first version"}
    )
    assert written["created"] is True
    assert written["bytes_written"] == len("first version")
    assert (workspace / "projects" / "demo" / "readme.txt").read_text(encoding="utf-8") == "first version"

    overwritten = await invoke(
        "fs.write_text", {"path": "projects/demo/readme.txt", "content": "second version"}
    )
    assert overwritten["created"] is False
    backup_display = overwritten["backup"]
    assert backup_display.startswith(".sora/backups/")
    backup_path = workspace / backup_display
    assert backup_path.read_text(encoding="utf-8") == "first version"

    read = await invoke("fs.read_text", {"path": "projects/demo/readme.txt"})
    assert read["text"] == "second version"
    assert read["truncated"] is False
    limited = await invoke("fs.read_text", {"path": "projects/demo/readme.txt", "max_chars": 6})
    assert limited["text"] == "second"
    assert limited["truncated"] is True

    listing = await invoke("fs.list_directory", {"path": "projects"})
    assert listing["path"] == "projects"
    assert listing["entries"] == [{"name": "demo", "type": "directory"}]
    root_listing = await invoke("fs.list_directory", {})
    assert [entry["name"] for entry in root_listing["entries"]] == ["projects"]

    trashed = await invoke("fs.delete_path", {"path": "projects/demo/readme.txt"})
    assert trashed["trashed"] is True
    assert not (workspace / "projects" / "demo" / "readme.txt").exists()
    trash_file = workspace / trashed["trash_path"]
    assert trash_file.exists()

    with pytest.raises(PreconditionSkillError) as exc_info:
        await invoke("fs.delete_path", {"path": "projects/demo/readme.txt"})
    assert exc_info.value.code == "PATH_NOT_FOUND"

    # Recursive delete requires the explicit flag.
    (workspace / "projects" / "demo" / "nested").mkdir()
    (workspace / "projects" / "demo" / "nested" / "file.txt").write_text("x", encoding="utf-8")
    with pytest.raises(PreconditionSkillError) as exc_info:
        await invoke("fs.delete_path", {"path": "projects/demo"})
    assert exc_info.value.code == "DIRECTORY_NOT_EMPTY"
    removed = await invoke("fs.delete_path", {"path": "projects/demo", "recursive": True})
    assert removed["trashed"] is True
    assert not (workspace / "projects" / "demo").exists()


async def test_builtin_skills_refuse_escapes_and_protected_paths(tmp_path: Path) -> None:
    ctx = _context(tmp_path)
    async def call(slug: str, arguments: dict[str, Any]):
        registered = RegisteredSkill(manifest=_manifest(slug), handler=_handler(slug))
        return await ExecutionGateway().invoke(registered, arguments, ctx, timeout_seconds=5)

    outside = tmp_path / "outside.txt"
    outside.write_text("keep", encoding="utf-8")
    for slug, args, expected_code in [
        ("fs.write_text", {"path": "..\\outside.txt", "content": "bad"}, "PATH_TRAVERSAL"),
        ("fs.write_text", {"path": str(outside), "content": "bad"}, "PATH_DRIVE"),
        ("fs.write_text", {"path": "/outside.txt", "content": "bad"}, "PATH_ABSOLUTE"),
        ("fs.write_text", {"path": "C:/Windows/evil.txt", "content": "bad"}, "PATH_DRIVE"),
        ("fs.write_text", {"path": ".sora/config.json", "content": "bad"}, "INTERNAL_PATH_PROTECTED"),
        ("fs.write_text", {"path": ".", "content": "bad"}, "WORKSPACE_ROOT_PROTECTED"),
        ("fs.create_directory", {"path": ".sora/sub"}, "INTERNAL_PATH_PROTECTED"),
        ("fs.delete_path", {"path": ".sora"}, "INTERNAL_PATH_PROTECTED"),
        ("fs.delete_path", {"path": "."}, "WORKSPACE_ROOT_PROTECTED"),
        ("fs.read_text", {"path": "../outside.txt"}, "PATH_TRAVERSAL"),
        ("fs.list_directory", {"path": "C:\\"}, "PATH_DRIVE"),
    ]:
        with pytest.raises(SkillExecutionError) as exc_info:
            await call(slug, args)
        assert exc_info.value.code == expected_code, (slug, args, exc_info.value.code)
    assert outside.read_text(encoding="utf-8") == "keep"


async def test_gateway_rejects_bad_arguments_output_timeout_and_crash(tmp_path: Path) -> None:
    ctx = _context(tmp_path)
    gateway = ExecutionGateway()

    manifest = _manifest("fs.write_text")
    handler = _handler("fs.write_text")
    skill = RegisteredSkill(manifest=manifest, handler=handler)
    with pytest.raises(InvalidArgumentsSkillError) as exc_info:
        await gateway.invoke(skill, {"path": "a.txt"}, ctx, timeout_seconds=1)
    assert exc_info.value.code == "ARGUMENT_SCHEMA_INVALID"
    assert exc_info.value.failure_class == "invalid_arguments"

    slow_manifest = SkillManifest(
        slug="test.slow",
        version="1.0.0",
        name="Slow",
        description="Slow test skill.",
        capabilities=["fs.write"],
        input_schema={"type": "object", "properties": {}, "additionalProperties": False},
        output_schema={"type": "object"},
        supported_outcomes=["path_exists"],
        handler="test.slow",
    )

    async def slow(_args: dict[str, Any], _ctx: SkillContext) -> dict[str, Any]:
        await asyncio.sleep(5)
        return {}

    slow_skill = RegisteredSkill(manifest=slow_manifest, handler=slow)
    with pytest.raises(SkillExecutionError) as exc_info:
        await gateway.invoke(slow_skill, {}, ctx, timeout_seconds=0.01)
    assert exc_info.value.code == "SKILL_TIMEOUT"
    assert exc_info.value.failure_class == "transient"

    async def crash(_args: dict[str, Any], _ctx: SkillContext) -> dict[str, Any]:
        raise RuntimeError("boom")

    crash_skill = RegisteredSkill(manifest=slow_manifest, handler=crash)
    with pytest.raises(SkillExecutionError) as exc_info:
        await gateway.invoke(crash_skill, {}, ctx, timeout_seconds=1)
    assert exc_info.value.code == "SKILL_CRASHED"
    assert exc_info.value.failure_class == "internal"

    async def bad_output(_args: dict[str, Any], _ctx: SkillContext) -> dict[str, Any]:
        return {"unexpected": True}

    schema_manifest = slow_manifest.model_copy(
        update={
            "output_schema": {
                "type": "object",
                "properties": {"ok": {"type": "boolean"}},
                "required": ["ok"],
                "additionalProperties": False,
            }
        }
    )
    bad_skill = RegisteredSkill(manifest=schema_manifest, handler=bad_output)
    with pytest.raises(SkillExecutionError) as exc_info:
        await gateway.invoke(bad_skill, {}, ctx, timeout_seconds=1)
    assert exc_info.value.code == "SKILL_BAD_OUTPUT"
    assert exc_info.value.failure_class == "internal"

    async def transient(_args: dict[str, Any], _ctx: SkillContext) -> dict[str, Any]:
        raise TransientSkillError("TEMP", "try again later")

    transient_skill = RegisteredSkill(manifest=slow_manifest, handler=transient)
    with pytest.raises(SkillExecutionError) as exc_info:
        await gateway.invoke(transient_skill, {}, ctx, timeout_seconds=1)
    assert exc_info.value.code == "TEMP"
    assert exc_info.value.failure_class == "transient"
