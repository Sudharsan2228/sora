"""Approved, bounded execution of a specific reviewed Python document."""

from __future__ import annotations

import asyncio
import hashlib
import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

from sora.engines.execution.errors import PreconditionSkillError, SkillExecutionError
from sora.engines.skills.manifest import SkillContext, SkillManifest
from sora.engines.skills.workspace import WorkspacePathError, is_internal_path, resolve_inside_workspace

EDITOR_PYTHON = SkillManifest(
    slug="editor.run_python",
    version="1.0.0",
    name="Run the reviewed Python document",
    description="Runs a saved workspace Python document bound to the reviewed contents and input.",
    capabilities=["terminal.exec"],
    input_schema={
        "type": "object",
        "properties": {
            "workspace_path": {"type": "string", "maxLength": 512},
            "source_sha256": {"type": "string", "pattern": "^[a-f0-9]{64}$"},
            "stdin": {"type": "string", "maxLength": 241},
        },
        "required": ["workspace_path", "source_sha256", "stdin"],
        "additionalProperties": False,
    },
    output_schema={"type": "object"},
    supported_outcomes=["python_exit"],
    idempotent=False,
    timeout_seconds=16,
    handler="editor.run_python",
)


async def _read_output(reader: asyncio.StreamReader) -> str:
    kept = bytearray()
    truncated = False
    while block := await reader.read(4096):
        remaining = 4096 - len(kept)
        kept.extend(block[:remaining])
        truncated |= len(block) > remaining
    text = kept.decode("utf-8", errors="replace")
    return text + ("\n[output truncated]" if truncated else "")


async def execute_editor_python(args: dict[str, Any], context: SkillContext) -> dict[str, Any]:
    try:
        target = resolve_inside_workspace(context.workspace_root, args["workspace_path"])
        if target.suffix.casefold() != ".py" or is_internal_path(context.workspace_root, target):
            raise PreconditionSkillError("EDITOR_PYTHON_PATH", "Select a Python file in the workspace.")
        with target.open("rb") as file:
            source = file.read(65537)
    except (WorkspacePathError, OSError) as error:
        raise PreconditionSkillError("EDITOR_PYTHON_PATH", "The saved Python file is unavailable.") from error
    if len(source) > 65536 or hashlib.sha256(source).hexdigest() != args["source_sha256"]:
        raise PreconditionSkillError("EDITOR_PYTHON_CHANGED", "The file changed after review. Request a new run.")

    executable = shutil.which("python.exe" if os.name == "nt" else "python3") if getattr(
        sys, "frozen", False,
    ) else sys.executable
    if not executable:
        raise PreconditionSkillError("EDITOR_PYTHON_MISSING", "Python is not installed or on PATH.")
    env = {key: value for key, value in os.environ.items()
           if not key.upper().startswith(("SORA_", "_PYI_", "PYTHON"))}
    with tempfile.TemporaryDirectory(prefix="sora-python-") as directory:
        reviewed = Path(directory) / target.name
        reviewed.write_bytes(source)
        try:
            process = await asyncio.create_subprocess_exec(
                executable, "-I", "-B", "-X", "utf8", str(reviewed), cwd=target.parent,
                env=env, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except OSError as error:
            raise PreconditionSkillError("EDITOR_PYTHON_START", "Could not start the Python interpreter.") from error
        assert process.stdin and process.stdout and process.stderr
        outputs = asyncio.gather(_read_output(process.stdout), _read_output(process.stderr))
        try:
            async with asyncio.timeout(10):
                process.stdin.write(args["stdin"].encode("utf-8"))
                process.stdin.close()
                stdout, stderr = await outputs
                await process.wait()
        except TimeoutError as error:
            raise SkillExecutionError("EDITOR_PYTHON_TIMEOUT", "The Python run exceeded ten seconds.") from error
        finally:
            if process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
                await process.wait()
            if not outputs.done():
                outputs.cancel()
                await asyncio.gather(outputs, return_exceptions=True)
    return {"return_code": process.returncode, "stdout": stdout, "stderr": stderr}
