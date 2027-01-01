from __future__ import annotations

import asyncio
import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sora.engines.skills.manifest import ExpectedOutcome
from sora.engines.skills.workspace import WorkspacePathError, resolve_inside_workspace
from sora.engines.perception.windows import (
    WindowsForegroundObserver,
    WindowsPerceptionUnavailable,
    WindowsProcessObserver,
)
from sora.engines.execution.windows import (
    WindowsActionError,
    WindowsClipboard,
    WindowsTerminalRunner,
    WindowsUiAutomationObserver,
)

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

    def __init__(
        self,
        workspace_root: Path,
        *,
        windows: WindowsForegroundObserver | None = None,
        processes: WindowsProcessObserver | None = None,
        data_dir: Path | None = None,
        terminal: WindowsTerminalRunner | None = None,
        clipboard: WindowsClipboard | None = None,
        ui_automation: WindowsUiAutomationObserver | None = None,
    ) -> None:
        self.workspace_root = Path(workspace_root)
        self.windows = windows
        self.processes = processes
        self.data_dir = Path(data_dir) if data_dir is not None else self.workspace_root
        self.terminal = terminal
        self.clipboard = clipboard
        self.ui_automation = ui_automation

    def _result(
        self,
        *,
        source: str,
        observation_type: str,
        payload: dict[str, Any],
        summary: str,
        artifact_ref: str | None = None,
    ) -> Observation:
        return Observation(
            source=source,
            observation_type=observation_type,
            payload=payload,
            summary=summary,
            payload_hash=_hash_payload(payload),
            artifact_ref=artifact_ref,
        )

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

    async def observe_path(
        self,
        expected_outcome: ExpectedOutcome,
        *,
        task_id: str | None = None,
        step_id: str | None = None,
        execution_output: dict[str, Any] | None = None,
        recovery: bool = False,
    ) -> Observation:
        if expected_outcome.type in ("foreground_window_observed", "process_list_observed"):
            if expected_outcome.type == "foreground_window_observed":
                if self.windows is None:
                    return self._result(
                        source="perception.windows.foreground",
                        observation_type="foreground_window",
                        payload={"accessible": False, "error_code": "WINDOW_ADAPTER_UNAVAILABLE"},
                        summary="foreground-window observation unavailable",
                    )
                try:
                    window = await self.windows.observe()
                except WindowsPerceptionUnavailable as error:
                    return self._result(
                        source="perception.windows.foreground",
                        observation_type="foreground_window",
                        payload={"accessible": False, "error_code": "WINDOW_OBSERVATION_UNAVAILABLE"},
                        summary=f"foreground-window observation unavailable: {error}",
                    )
                payload = {
                    "accessible": True,
                    "title": window.title,
                    "process_id": window.process_id,
                    "process_name": window.process_name,
                }
                return self._result(
                    source="perception.windows.foreground",
                    observation_type="foreground_window",
                    payload=payload,
                    summary=(
                        f"foreground window observed: {window.process_name or 'unknown process'}"
                    ),
                )

            if self.processes is None:
                return self._result(
                    source="perception.windows.processes",
                    observation_type="process_list",
                    payload={"accessible": False, "error_code": "PROCESS_ADAPTER_UNAVAILABLE"},
                    summary="process observation unavailable",
                )
            try:
                process_list = await self.processes.observe()
            except WindowsPerceptionUnavailable as error:
                return self._result(
                    source="perception.windows.processes",
                    observation_type="process_list",
                    payload={"accessible": False, "error_code": "PROCESS_OBSERVATION_UNAVAILABLE"},
                    summary=f"process observation unavailable: {error}",
                )
            return self._result(
                source="perception.windows.processes",
                observation_type="process_list",
                payload={"accessible": True, "processes": process_list},
                summary=f"observed {len(process_list)} running processes",
            )

        if expected_outcome.type == "process_running":
            if self.processes is None or expected_outcome.process_name is None:
                return self._result(
                    source="perception.windows.processes",
                    observation_type="process_state",
                    payload={"accessible": False, "error_code": "PROCESS_ADAPTER_UNAVAILABLE"},
                    summary="process state unavailable",
                )
            try:
                process_id = expected_outcome.process_id
                output_name = (
                    execution_output.get("process_name")
                    if isinstance(execution_output, dict)
                    else None
                )
                output_pid = (
                    execution_output.get("process_id")
                    if isinstance(execution_output, dict)
                    else None
                )
                if (
                    recovery
                    and process_id is None
                    and not (
                        isinstance(output_name, str)
                        and isinstance(output_pid, int)
                        and not isinstance(output_pid, bool)
                    )
                ):
                    return self._result(
                        source="perception.windows.processes",
                        observation_type="process_state",
                        payload={
                            "accessible": False,
                            "error_code": "PROCESS_IDENTITY_UNAVAILABLE",
                        },
                        summary="exact process identity unavailable after restart",
                    )
                if (
                    isinstance(output_name, str)
                    and isinstance(output_pid, int)
                    and not isinstance(output_pid, bool)
                ):
                    if output_name.casefold() != expected_outcome.process_name.casefold():
                        running = False
                    else:
                        process_id = output_pid
                        running = await self.processes.wait_until_running(
                            expected_outcome.process_name,
                            process_id,
                            timeout_seconds=5,
                        )
                else:
                    running = await self.processes.is_running(
                        expected_outcome.process_name, process_id
                    )
            except WindowsPerceptionUnavailable:
                return self._result(
                    source="perception.windows.processes",
                    observation_type="process_state",
                    payload={"accessible": False, "error_code": "PROCESS_OBSERVATION_UNAVAILABLE"},
                    summary="process state unavailable",
                )
            payload = {
                "accessible": True,
                "process_name": expected_outcome.process_name,
                "process_id": process_id,
                "running": running,
            }
            return self._result(
                source="perception.windows.processes",
                observation_type="process_state",
                payload=payload,
                summary=(
                    f"process {expected_outcome.process_name} is running"
                    if running
                    else f"process {expected_outcome.process_name} is not running"
                ),
            )

        if expected_outcome.type == "process_stopped":
            if self.processes is None:
                return self._result(
                    source="perception.windows.processes",
                    observation_type="process_state",
                    payload={"accessible": False, "error_code": "PROCESS_ADAPTER_UNAVAILABLE"},
                    summary="process state unavailable",
                )
            try:
                still_running = await self.processes.is_running(
                    str(expected_outcome.process_name), expected_outcome.process_id
                )
            except WindowsPerceptionUnavailable:
                return self._result(
                    source="perception.windows.processes",
                    observation_type="process_state",
                    payload={"accessible": False, "error_code": "PROCESS_OBSERVATION_UNAVAILABLE"},
                    summary="process state unavailable",
                )
            payload = {
                "accessible": True,
                "process_name": expected_outcome.process_name,
                "process_id": expected_outcome.process_id,
                "running": still_running,
            }
            return self._result(
                source="perception.windows.processes",
                observation_type="process_state",
                payload=payload,
                summary=(
                    f"process {expected_outcome.process_name} is still running"
                    if still_running
                    else f"process {expected_outcome.process_name} is stopped"
                ),
            )

        if expected_outcome.type == "python_exit":
            result = execution_output or {}
            return self._result(
                source="execution.editor.python",
                observation_type="python_exit",
                payload={key: result.get(key) for key in ("return_code", "stdout", "stderr")},
                summary=f"Reviewed Python process returned {result.get('return_code')}",
            )

        if expected_outcome.type == "terminal_exit_code":
            if self.terminal is None or expected_outcome.terminal_probe is None:
                return self._result(
                    source="perception.windows.terminal",
                    observation_type="terminal_probe",
                    payload={"accessible": False, "error_code": "TERMINAL_ADAPTER_UNAVAILABLE"},
                    summary="terminal probe unavailable",
                )
            try:
                cwd = resolve_inside_workspace(
                    self.workspace_root, expected_outcome.path or "."
                )
                result = await asyncio.to_thread(
                    self.terminal.run,
                    expected_outcome.terminal_probe,
                    cwd,
                    10,
                )
            except (WorkspacePathError, WindowsActionError) as error:
                return self._result(
                    source="perception.windows.terminal",
                    observation_type="terminal_probe",
                    payload={"accessible": False, "error_code": getattr(error, "code", "PATH_INVALID")},
                    summary="terminal probe unavailable",
                )
            payload = {
                "accessible": True,
                "probe": expected_outcome.terminal_probe,
                "return_code": result.return_code,
                "stdout": result.stdout[:2000],
                "stderr": result.stderr[:2000],
                "timed_out": result.timed_out,
            }
            return self._result(
                source="perception.windows.terminal",
                observation_type="terminal_probe",
                payload=payload,
                summary=f"terminal probe returned {result.return_code}",
            )

        if expected_outcome.type in ("clipboard_observed", "clipboard_matches"):
            if self.clipboard is None:
                return self._result(
                    source="perception.windows.clipboard",
                    observation_type="clipboard",
                    payload={"accessible": False, "error_code": "CLIPBOARD_ADAPTER_UNAVAILABLE"},
                    summary="clipboard observation unavailable",
                )
            try:
                text = await asyncio.to_thread(self.clipboard.read_text, 20_000)
            except WindowsActionError as error:
                return self._result(
                    source="perception.windows.clipboard",
                    observation_type="clipboard",
                    payload={"accessible": False, "error_code": error.code},
                    summary="clipboard observation unavailable",
                )
            payload = {
                "accessible": True,
                "length": len(text),
                "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
            }
            return self._result(
                source="perception.windows.clipboard",
                observation_type="clipboard",
                payload=payload,
                summary="clipboard text observed",
            )

        if expected_outcome.type == "screenshot_captured":
            if task_id is None or step_id is None:
                return self._result(
                    source="perception.windows.screenshot",
                    observation_type="screenshot",
                    payload={"accessible": False, "error_code": "SCREENSHOT_CONTEXT_REQUIRED"},
                    summary="screenshot verification context unavailable",
                )
            artifact_id = hashlib.sha256(f"{task_id}:{step_id}".encode("utf-8")).hexdigest()[:32]
            screenshot_path = (
                self.data_dir / "artifacts" / "screenshots" / f"{artifact_id}.png"
            )
            try:
                stat_result = await asyncio.to_thread(screenshot_path.stat)
                data = (
                    await asyncio.to_thread(screenshot_path.read_bytes)
                    if stat_result.st_size <= 25_000_000
                    else b""
                )
            except OSError:
                data = b""
            payload = {
                "accessible": True,
                "artifact_id": artifact_id,
                "exists": bool(data),
                "png_valid": data.startswith(b"\x89PNG\r\n\x1a\n"),
                "size_bytes": len(data),
                "sha256": hashlib.sha256(data).hexdigest() if data else None,
            }
            return self._result(
                source="perception.windows.screenshot",
                observation_type="screenshot",
                payload=payload,
                summary="screenshot artifact verified" if payload["png_valid"] else "screenshot artifact missing or invalid",
                artifact_ref=f"screenshots/{artifact_id}" if payload["png_valid"] else None,
            )

        if expected_outcome.type == "ui_controls_observed":
            if self.ui_automation is None:
                return self._result(
                    source="perception.windows.uia",
                    observation_type="ui_controls",
                    payload={"accessible": False, "error_code": "UIA_ADAPTER_UNAVAILABLE"},
                    summary="UI Automation observation unavailable",
                )
            observed = await asyncio.to_thread(
                self.ui_automation.observe_foreground, 200
            )
            return self._result(
                source="perception.windows.uia",
                observation_type="ui_controls",
                payload=observed,
                summary=f"observed {len(observed.get('elements', []))} foreground controls",
            )

        if expected_outcome.path is None:
            return self._result(
                source="perception.filesystem",
                observation_type="path_state",
                payload={"accessible": False, "error_code": "PATH_REQUIRED"},
                summary="filesystem observation requires a path",
            )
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
