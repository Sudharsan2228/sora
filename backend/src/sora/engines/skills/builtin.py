"""Safe test-workspace skills for Phase 2.

These are generic filesystem capabilities restricted to the configured SORA
workspace. They are deliberately small and composable; no high-level task
workflow lives here. All side effects are executed by these handlers only
after the Security Engine has evaluated the exact skill and arguments.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from sora.engines.execution.errors import (
    InvalidArgumentsSkillError,
    PreconditionSkillError,
    SkillExecutionError,
)
from sora.engines.skills.manifest import SkillContext, SkillHandler, SkillManifest
from sora.engines.skills.windows import WindowsSkillAdapters, windows_skills
from sora.engines.skills.workspace import (
    INTERNAL_DIR,
    WorkspacePathError,
    is_internal_path,
    relative_display,
    resolve_inside_workspace,
)

_STRING_PATH = {"type": "string", "minLength": 1, "maxLength": 512}
_OBJECT_SCHEMA = {"type": "object"}


def _resolve(ctx: SkillContext, raw: str) -> Path:
    try:
        return resolve_inside_workspace(ctx.workspace_root, raw)
    except WorkspacePathError as error:
        failure_class = (
            "permission"
            if error.code in ("PATH_OUTSIDE_WORKSPACE", "PATH_REPARSE_POINT")
            else "invalid_arguments"
        )
        raise SkillExecutionError(
            error.code, error.message, failure_class=failure_class
        ) from error


def _reject_internal(ctx: SkillContext, target: Path) -> None:
    if target == ctx.workspace_root.resolve():
        raise InvalidArgumentsSkillError(
            "WORKSPACE_ROOT_PROTECTED", "The workspace root itself cannot be modified."
        )
    if is_internal_path(ctx.workspace_root, target):
        raise InvalidArgumentsSkillError(
            "INTERNAL_PATH_PROTECTED", "SORA's internal workspace data is protected."
        )


def _list_directory_sync(args: dict[str, Any], ctx: SkillContext) -> dict[str, Any]:
    raw = args.get("path", ".")
    target = _resolve(ctx, raw)
    if not target.exists():
        raise PreconditionSkillError("PATH_NOT_FOUND", f"Directory not found: {raw}")
    if not target.is_dir():
        raise PreconditionSkillError("NOT_A_DIRECTORY", f"Not a directory: {raw}")
    entries: list[dict[str, Any]] = []
    try:
        children = sorted(target.iterdir(), key=lambda item: item.name.lower())
    except OSError as error:
        raise PreconditionSkillError("DIRECTORY_UNREADABLE", str(error)) from error
    for child in children[:200]:
        if child.parent == ctx.workspace_root.resolve() and child.name == INTERNAL_DIR:
            continue
        try:
            if child.is_dir():
                entries.append({"name": child.name, "type": "directory"})
            else:
                entries.append(
                    {
                        "name": child.name,
                        "type": "file",
                        "size_bytes": child.stat().st_size,
                    }
                )
        except OSError:
            entries.append({"name": child.name, "type": "unknown"})
    return {
        "path": relative_display(ctx.workspace_root, target),
        "entries": entries,
        "truncated": len(children) > 200,
    }


async def list_directory(args: dict[str, Any], ctx: SkillContext) -> dict[str, Any]:
    return await asyncio.to_thread(_list_directory_sync, args, ctx)


def _read_text_sync(args: dict[str, Any], ctx: SkillContext) -> dict[str, Any]:
    raw = args["path"]
    target = _resolve(ctx, raw)
    if not target.exists():
        raise PreconditionSkillError("PATH_NOT_FOUND", f"File not found: {raw}")
    if not target.is_file():
        raise PreconditionSkillError("NOT_A_FILE", f"Not a file: {raw}")
    max_chars = int(args.get("max_chars", 20_000))
    try:
        with target.open("rb") as stream:
            size = os.fstat(stream.fileno()).st_size
            data = stream.read(max_chars * 4 + 4)
    except OSError as error:
        raise PreconditionSkillError("FILE_UNREADABLE", str(error)) from error
    text = data.decode("utf-8", errors="replace")
    truncated = len(text) > max_chars or size > len(data)
    return {
        "path": relative_display(ctx.workspace_root, target),
        "text": text[:max_chars],
        "size_bytes": size,
        "truncated": truncated,
    }


async def read_text(args: dict[str, Any], ctx: SkillContext) -> dict[str, Any]:
    return await asyncio.to_thread(_read_text_sync, args, ctx)


def _write_text_sync(args: dict[str, Any], ctx: SkillContext) -> dict[str, Any]:
    raw = args["path"]
    target = _resolve(ctx, raw)
    _reject_internal(ctx, target)
    content: str = args["content"]
    parent = target.parent
    if not parent.exists():
        if args.get("create_parents"):
            try:
                parent.mkdir(parents=True, exist_ok=True)
            except OSError as error:
                raise PreconditionSkillError("PARENT_NOT_CREATED", str(error)) from error
        else:
            raise PreconditionSkillError(
                "PARENT_NOT_FOUND", f"Parent directory does not exist for: {raw}"
            )
    if not parent.is_dir():
        raise PreconditionSkillError("PARENT_NOT_DIRECTORY", "Parent path is not a directory.")
    existed = target.exists()
    if existed and target.is_dir():
        raise PreconditionSkillError("TARGET_IS_DIRECTORY", f"Target is a directory: {raw}")

    backup_display: str | None = None
    if existed:
        backup_dir = (
            ctx.workspace_root
            / INTERNAL_DIR
            / "backups"
            / ctx.task_id
            / f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')}-{uuid4().hex[:8]}"
        )
        backup_dir.mkdir(parents=True, exist_ok=True)
        backup_path = backup_dir / target.name
        shutil.copy2(target, backup_path)
        backup_display = relative_display(ctx.workspace_root, backup_path)

    temp_path: Path | None = None
    encoded = content.encode("utf-8")
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", dir=parent, prefix=".sora-tmp-", suffix=".tmp", delete=False
        ) as handle:
            temp_path = Path(handle.name)
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, target)
        temp_path = None
    except OSError as error:
        raise PreconditionSkillError("WRITE_FAILED", str(error)) from error
    finally:
        if temp_path is not None:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass
    return {
        "path": relative_display(ctx.workspace_root, target),
        "bytes_written": len(encoded),
        "created": not existed,
        "backup": backup_display,
    }


async def write_text(args: dict[str, Any], ctx: SkillContext) -> dict[str, Any]:
    return await asyncio.to_thread(_write_text_sync, args, ctx)


def _create_directory_sync(args: dict[str, Any], ctx: SkillContext) -> dict[str, Any]:
    raw = args["path"]
    target = _resolve(ctx, raw)
    _reject_internal(ctx, target)
    if target.exists():
        if not target.is_dir():
            raise PreconditionSkillError("NOT_A_DIRECTORY", f"Path is not a directory: {raw}")
        return {"path": relative_display(ctx.workspace_root, target), "created": False}
    try:
        if args.get("parents", True):
            target.mkdir(parents=True, exist_ok=True)
        else:
            target.mkdir()
    except OSError as error:
        raise PreconditionSkillError("DIRECTORY_NOT_CREATED", str(error)) from error
    return {"path": relative_display(ctx.workspace_root, target), "created": True}


async def create_directory(args: dict[str, Any], ctx: SkillContext) -> dict[str, Any]:
    return await asyncio.to_thread(_create_directory_sync, args, ctx)


def _delete_path_sync(args: dict[str, Any], ctx: SkillContext) -> dict[str, Any]:
    raw = args["path"]
    target = _resolve(ctx, raw)
    _reject_internal(ctx, target)
    if not os.path.lexists(target):
        raise PreconditionSkillError("PATH_NOT_FOUND", f"Path not found: {raw}")
    if target.is_dir():
        if any(target.iterdir()) and not args.get("recursive", False):
            raise PreconditionSkillError(
                "DIRECTORY_NOT_EMPTY",
                "Directory is not empty; recursive deletion requires recursive=true.",
            )
    trash_dir = ctx.workspace_root / INTERNAL_DIR / "trash" / uuid4().hex
    try:
        trash_dir.mkdir(parents=True, exist_ok=False)
        destination = trash_dir / target.name
        shutil.move(str(target), str(destination))
    except OSError as error:
        raise PreconditionSkillError("DELETE_FAILED", str(error)) from error
    return {
        "path": relative_display(ctx.workspace_root, target),
        "trashed": True,
        "trash_path": relative_display(ctx.workspace_root, destination),
    }


async def delete_path(args: dict[str, Any], ctx: SkillContext) -> dict[str, Any]:
    return await asyncio.to_thread(_delete_path_sync, args, ctx)


_BUILTINS: list[tuple[SkillManifest, SkillHandler]] = [
    (
        SkillManifest(
            slug="fs.list_directory",
            version="1.0.0",
            name="List directory",
            description=(
                "List files and folders inside the SORA workspace. Paths are relative "
                "to the workspace root; '.' lists the root."
            ),
            capabilities=["fs.read"],
            input_schema={
                "type": "object",
                "properties": {"path": {**_STRING_PATH, "default": "."}},
                "additionalProperties": False,
            },
            output_schema=_OBJECT_SCHEMA,
            supported_outcomes=["directory_listed"],
            idempotent=True,
            timeout_seconds=15,
            handler="builtin.fs.list_directory",
        ),
        list_directory,
    ),
    (
        SkillManifest(
            slug="fs.read_text",
            version="1.0.0",
            name="Read text file",
            description="Read a UTF-8 text file inside the SORA workspace.",
            capabilities=["fs.read"],
            input_schema={
                "type": "object",
                "properties": {
                    "path": _STRING_PATH,
                    "max_chars": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 100_000,
                        "default": 20_000,
                    },
                },
                "required": ["path"],
                "additionalProperties": False,
            },
            output_schema=_OBJECT_SCHEMA,
            supported_outcomes=["path_exists"],
            idempotent=True,
            timeout_seconds=15,
            handler="builtin.fs.read_text",
        ),
        read_text,
    ),
    (
        SkillManifest(
            slug="fs.write_text",
            version="1.0.0",
            name="Write text file",
            description=(
                "Create or replace a UTF-8 text file inside the SORA workspace. "
                "Existing files are backed up and writes are atomic."
            ),
            capabilities=["fs.write"],
            input_schema={
                "type": "object",
                "properties": {
                    "path": _STRING_PATH,
                    "content": {"type": "string", "maxLength": 200_000},
                    "create_parents": {"type": "boolean", "default": False},
                },
                "required": ["path", "content"],
                "additionalProperties": False,
            },
            output_schema=_OBJECT_SCHEMA,
            supported_outcomes=["path_exists", "file_contains"],
            idempotent=True,
            timeout_seconds=30,
            handler="builtin.fs.write_text",
        ),
        write_text,
    ),
    (
        SkillManifest(
            slug="fs.create_directory",
            version="1.0.0",
            name="Create directory",
            description="Create a directory inside the SORA workspace.",
            capabilities=["fs.write"],
            input_schema={
                "type": "object",
                "properties": {
                    "path": _STRING_PATH,
                    "parents": {"type": "boolean", "default": True},
                },
                "required": ["path"],
                "additionalProperties": False,
            },
            output_schema=_OBJECT_SCHEMA,
            supported_outcomes=["directory_listed", "path_exists"],
            idempotent=True,
            timeout_seconds=15,
            handler="builtin.fs.create_directory",
        ),
        create_directory,
    ),
    (
        SkillManifest(
            slug="fs.delete_path",
            version="1.0.0",
            name="Delete workspace path",
            description=(
                "Move a file or directory inside the SORA workspace to SORA's "
                "recoverable trash folder. High risk: always requires individual approval."
            ),
            capabilities=["fs.delete"],
            input_schema={
                "type": "object",
                "properties": {
                    "path": _STRING_PATH,
                    "recursive": {"type": "boolean", "default": False},
                },
                "required": ["path"],
                "additionalProperties": False,
            },
            output_schema=_OBJECT_SCHEMA,
            supported_outcomes=["path_missing"],
            # Moving a path to trash is not idempotent: after a crash SORA must
            # observe and verify before retrying, never blindly repeat it.
            idempotent=False,
            timeout_seconds=30,
            handler="builtin.fs.delete_path",
        ),
        delete_path,
    ),
]


def builtin_skills(
    windows: WindowsSkillAdapters | None = None,
) -> list[tuple[SkillManifest, SkillHandler]]:
    return [*_BUILTINS, *windows_skills(windows)]
