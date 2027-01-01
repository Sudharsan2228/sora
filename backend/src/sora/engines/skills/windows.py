"""Generic Windows skills composed from narrowly-scoped adapters."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sora.engines.execution.windows import (
    AsyncWindowsApplicationLauncher,
    WindowsActionError,
    WindowsClipboard,
    WindowsProcessManager,
    WindowsProcessStarter,
    WindowsScreenCapture,
    WindowsTerminalRunner,
    WindowsUiAutomationObserver,
    WindowsWindowController,
)
from sora.engines.execution.errors import PreconditionSkillError, SkillExecutionError
from sora.engines.perception.windows import WindowsForegroundObserver, WindowsProcessObserver
from sora.engines.skills.manifest import SkillContext, SkillHandler, SkillManifest
from sora.engines.skills.workspace import (
    WorkspacePathError,
    is_internal_path,
    resolve_inside_workspace,
)


@dataclass(slots=True)
class WindowsSkillAdapters:
    foreground: WindowsForegroundObserver = field(default_factory=WindowsForegroundObserver)
    processes: WindowsProcessObserver = field(default_factory=WindowsProcessObserver)
    applications: AsyncWindowsApplicationLauncher = field(default_factory=AsyncWindowsApplicationLauncher)
    terminal: WindowsTerminalRunner = field(default_factory=WindowsTerminalRunner)
    clipboard: WindowsClipboard = field(default_factory=WindowsClipboard)
    screen: WindowsScreenCapture = field(default_factory=WindowsScreenCapture)
    process_manager: WindowsProcessManager = field(default_factory=WindowsProcessManager)
    process_starter: WindowsProcessStarter = field(default_factory=WindowsProcessStarter)
    ui_automation: WindowsUiAutomationObserver = field(default_factory=WindowsUiAutomationObserver)
    window_controller: WindowsWindowController = field(default_factory=WindowsWindowController)


def _path(ctx: SkillContext, raw: str) -> Path:
    try:
        target = resolve_inside_workspace(ctx.workspace_root, raw)
    except WorkspacePathError as error:
        raise SkillExecutionError(
            error.code, error.message, failure_class="permission"
        ) from error
    if is_internal_path(ctx.workspace_root, target):
        raise SkillExecutionError(
            "INTERNAL_PATH_PROTECTED",
            "SORA's internal workspace data is protected from Windows skills.",
            failure_class="permission",
        )
    return target


def windows_skills(
    adapters: WindowsSkillAdapters | None = None,
) -> list[tuple[SkillManifest, SkillHandler]]:
    windows = adapters or WindowsSkillAdapters()

    async def observe_foreground(_args: dict[str, Any], _ctx: SkillContext) -> dict[str, Any]:
        value = await windows.foreground.observe()
        return {
            "title": value.title,
            "process_id": value.process_id,
            "process_name": value.process_name,
        }

    async def list_processes(args: dict[str, Any], _ctx: SkillContext) -> dict[str, Any]:
        values = await windows.processes.observe(limit=int(args.get("limit", 150)))
        return {"processes": values, "count": len(values)}

    async def launch_app(args: dict[str, Any], ctx: SkillContext) -> dict[str, Any]:
        target = _path(ctx, args["workspace_path"]) if args.get("workspace_path") else None
        if target is not None and not target.is_dir():
            raise PreconditionSkillError(
                "APP_TARGET_NOT_DIRECTORY", "The requested application target is not a directory."
            )
        try:
            launched = await windows.applications.launch(args["app_id"], target)
        except WindowsActionError as error:
            raise SkillExecutionError(
                error.code, str(error), failure_class=error.failure_class  # type: ignore[arg-type]
            ) from error
        return {
            "app_id": launched.app_id,
            "process_id": launched.process_id,
            "process_name": launched.process_name,
        }

    async def run_command(args: dict[str, Any], ctx: SkillContext) -> dict[str, Any]:
        working_directory = _path(ctx, args.get("working_directory", "."))
        try:
            result = await asyncio.to_thread(
                windows.terminal.run,
                args["probe"],
                working_directory,
                int(args.get("timeout_seconds", 30)),
            )
        except WindowsActionError as error:
            raise SkillExecutionError(
                error.code, str(error), failure_class=error.failure_class  # type: ignore[arg-type]
            ) from error
        return {
            "executable": result.executable,
            "return_code": result.return_code,
            "stdout": result.stdout,
            "stderr": result.stderr,
            "duration_ms": result.duration_ms,
            "timed_out": result.timed_out,
        }

    async def show_window(args: dict[str, Any], _ctx: SkillContext) -> dict[str, Any]:
        try:
            return await asyncio.to_thread(
                windows.window_controller.apply, args["process_name"], args["operation"],
            )
        except WindowsActionError as error:
            raise PreconditionSkillError(error.code, str(error)) from error

    async def read_clipboard(args: dict[str, Any], _ctx: SkillContext) -> dict[str, Any]:
        try:
            text = await asyncio.to_thread(
                windows.clipboard.read_text, int(args.get("max_chars", 20_000))
            )
        except WindowsActionError as error:
            raise SkillExecutionError(error.code, str(error)) from error
        return {"clipboard_text": text, "length": len(text)}

    async def write_clipboard(args: dict[str, Any], _ctx: SkillContext) -> dict[str, Any]:
        try:
            length = await asyncio.to_thread(windows.clipboard.write_text, args["text"])
        except WindowsActionError as error:
            raise SkillExecutionError(error.code, str(error)) from error
        return {"length": length, "written": True}

    async def capture_screen(_args: dict[str, Any], ctx: SkillContext) -> dict[str, Any]:
        try:
            artifact = await asyncio.to_thread(
                windows.screen.capture,
                ctx.data_dir,
                task_id=ctx.task_id,
                step_id=ctx.step_id,
            )
        except WindowsActionError as error:
            raise SkillExecutionError(error.code, str(error)) from error
        return {
            "artifact_id": artifact.artifact_id,
            "sha256": artifact.sha256,
            "size_bytes": artifact.size_bytes,
        }

    async def inspect_controls(args: dict[str, Any], _ctx: SkillContext) -> dict[str, Any]:
        try:
            return await asyncio.to_thread(
                windows.ui_automation.observe_foreground,
                int(args.get("limit", 100)),
            )
        except WindowsActionError as error:
            raise SkillExecutionError(error.code, str(error)) from error

    async def terminate_process(args: dict[str, Any], _ctx: SkillContext) -> dict[str, Any]:
        try:
            stopped = await asyncio.to_thread(
                windows.process_manager.terminate,
                int(args["process_id"]),
                args["process_name"],
            )
        except WindowsActionError as error:
            raise SkillExecutionError(
                error.code, str(error), failure_class=error.failure_class  # type: ignore[arg-type]
            ) from error
        return {
            "process_id": args["process_id"],
            "process_name": args["process_name"],
            "stopped": stopped,
        }

    async def start_process(args: dict[str, Any], ctx: SkillContext) -> dict[str, Any]:
        target = _path(ctx, args["workspace_path"])
        try:
            launched = await asyncio.to_thread(
                windows.process_starter.start,
                args["runtime"],
                target,
                list(args.get("arguments", [])),
            )
        except WindowsActionError as error:
            raise SkillExecutionError(
                error.code, str(error), failure_class=error.failure_class  # type: ignore[arg-type]
            ) from error
        return {
            "runtime": args["runtime"],
            "process_id": launched.process_id,
            "process_name": launched.process_name,
            "workspace_path": args["workspace_path"],
        }

    string = {"type": "string", "minLength": 1, "maxLength": 512}
    object_schema = {"type": "object"}
    specs: list[tuple[SkillManifest, SkillHandler]] = [
        (
            SkillManifest(
                slug="windows.observe_foreground",
                version="1.0.0",
                name="Observe foreground window",
                description="Read the active window title and process identity.",
                capabilities=["window.inspect"],
                input_schema={"type": "object", "properties": {}, "additionalProperties": False},
                output_schema=object_schema,
                supported_outcomes=["foreground_window_observed"],
                handler="windows.observe_foreground",
            ),
            observe_foreground,
        ),
        (
            SkillManifest(
                slug="windows.list_processes",
                version="1.0.0",
                name="List running processes",
                description="List a bounded set of process IDs and basenames without command lines.",
                capabilities=["process.inspect"],
                input_schema={
                    "type": "object",
                    "properties": {"limit": {"type": "integer", "minimum": 1, "maximum": 300}},
                    "additionalProperties": False,
                },
                output_schema=object_schema,
                supported_outcomes=["process_list_observed", "process_running"],
                handler="windows.list_processes",
            ),
            list_processes,
        ),
        (
            SkillManifest(
                slug="windows.launch_app",
                version="1.0.0",
                name="Launch an allowlisted application",
                description="Open an allowlisted Windows application. VS Code and Explorer can also open a workspace folder.",
                capabilities=["app.launch"],
                input_schema={
                    "type": "object",
                    "properties": {
                        "app_id": {"type": "string", "enum": ["notepad", "calculator", "explorer", "vscode", "taskmanager", "settings", "browser", "chrome", "edge", "powershell", "terminal", "claude", "steam"]},
                        "workspace_path": string,
                    },
                    "required": ["app_id"],
                    "additionalProperties": False,
                },
                output_schema=object_schema,
                supported_outcomes=["process_running", "foreground_window_observed"],
                idempotent=False,
                handler="windows.launch_app",
            ),
            launch_app,
        ),
        (
            SkillManifest(
                slug="windows.show_window",
                version="1.0.0",
                name="Change a visible application window",
                description="Minimize, maximize, or switch to a named allowlisted app window. Does not close windows.",
                capabilities=["window.control"],
                input_schema={
                    "type": "object",
                    "properties": {
                        "process_name": {"type": "string", "enum": [
                            "Code.exe", "Taskmgr.exe", "chrome.exe", "msedge.exe", "explorer.exe",
                            "SystemSettings.exe", "Claude.exe", "steam.exe", "CalculatorApp.exe",
                            "notepad.exe", "WindowsTerminal.exe", "powershell.exe",
                        ]},
                        "operation": {"type": "string", "enum": ["minimize", "maximize", "switch to"]},
                    },
                    "required": ["process_name", "operation"],
                    "additionalProperties": False,
                },
                output_schema=object_schema,
                supported_outcomes=["process_running"],
                idempotent=True,
                handler="windows.show_window",
            ),
            show_window,
        ),
        (
            SkillManifest(
                slug="windows.run_command",
                version="1.0.0",
                name="Run an approved terminal command",
                description="Run one fixed read-only environment probe; arbitrary commands and shell parsing are disabled.",
                capabilities=["terminal.exec"],
                input_schema={
                    "type": "object",
                    "properties": {
                        "probe": {"type": "string", "enum": ["git_version", "git_status", "python_version", "node_version", "dotnet_version"]},
                        "working_directory": string,
                        "timeout_seconds": {"type": "integer", "minimum": 1, "maximum": 60},
                    },
                    "required": ["probe"],
                    "additionalProperties": False,
                },
                output_schema=object_schema,
                supported_outcomes=["terminal_exit_code"],
                idempotent=False,
                timeout_seconds=65,
                handler="windows.run_command",
            ),
            run_command,
        ),
        (
            SkillManifest(
                slug="windows.read_clipboard",
                version="1.0.0",
                name="Read clipboard text",
                description="Read a bounded amount of clipboard text; requires explicit approval.",
                capabilities=["clipboard.read"],
                input_schema={
                    "type": "object",
                    "properties": {"max_chars": {"type": "integer", "minimum": 1, "maximum": 20_000}},
                    "additionalProperties": False,
                },
                output_schema=object_schema,
                supported_outcomes=["clipboard_observed"],
                handler="windows.read_clipboard",
            ),
            read_clipboard,
        ),
        (
            SkillManifest(
                slug="windows.write_clipboard",
                version="1.0.0",
                name="Write clipboard text",
                description="Replace clipboard text; requires explicit approval.",
                capabilities=["clipboard.write"],
                input_schema={
                    "type": "object",
                    "properties": {"text": {"type": "string", "maxLength": 20_000}},
                    "required": ["text"],
                    "additionalProperties": False,
                },
                output_schema=object_schema,
                supported_outcomes=["clipboard_matches"],
                handler="windows.write_clipboard",
            ),
            write_clipboard,
        ),
        (
            SkillManifest(
                slug="windows.capture_screen",
                version="1.0.0",
                name="Capture screen",
                description="Capture the current virtual desktop to a private PNG artifact; requires explicit approval.",
                capabilities=["screen.capture"],
                input_schema={"type": "object", "properties": {}, "additionalProperties": False},
                output_schema=object_schema,
                supported_outcomes=["screenshot_captured"],
                handler="windows.capture_screen",
            ),
            capture_screen,
        ),
        (
            SkillManifest(
                slug="windows.inspect_controls",
                version="1.0.0",
                name="Inspect foreground controls",
                description="Read a bounded UI Automation tree from the current foreground window; never clicks or types.",
                capabilities=["window.inspect"],
                input_schema={
                    "type": "object",
                    "properties": {"limit": {"type": "integer", "minimum": 1, "maximum": 200}},
                    "additionalProperties": False,
                },
                output_schema=object_schema,
                supported_outcomes=["ui_controls_observed"],
                handler="windows.inspect_controls",
            ),
            inspect_controls,
        ),
        (
            SkillManifest(
                slug="windows.terminate_process",
                version="1.0.0",
                name="Stop a named process",
                description="Terminate only the process whose PID and basename both match; requires explicit approval.",
                capabilities=["process.manage"],
                input_schema={
                    "type": "object",
                    "properties": {
                        "process_id": {"type": "integer", "minimum": 1},
                        "process_name": {"type": "string", "minLength": 1, "maxLength": 260},
                    },
                    "required": ["process_id", "process_name"],
                    "additionalProperties": False,
                },
                output_schema=object_schema,
                supported_outcomes=["process_stopped"],
                idempotent=False,
                handler="windows.terminate_process",
            ),
            terminate_process,
        ),
        (
            SkillManifest(
                slug="windows.start_process",
                version="1.0.0",
                name="Start a workspace process",
                description="Start a specific Python, Node, or .NET file inside the SORA workspace without a shell; requires explicit approval.",
                capabilities=["process.manage"],
                input_schema={
                    "type": "object",
                    "properties": {
                        "runtime": {"type": "string", "enum": ["python", "node", "dotnet"]},
                        "workspace_path": string,
                        "arguments": {
                            "type": "array",
                            "items": {"type": "string", "maxLength": 1000},
                            "maxItems": 16,
                        },
                    },
                    "required": ["runtime", "workspace_path"],
                    "additionalProperties": False,
                },
                output_schema=object_schema,
                supported_outcomes=["process_running"],
                idempotent=False,
                handler="windows.start_process",
            ),
            start_process,
        ),
    ]
    return specs
