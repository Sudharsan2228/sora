"""Bounded Windows adapters used by generic built-in skills.

Shell invocation and desktop input are intentionally absent. Terminal commands
use a fixed executable allowlist and still require Security approval.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Protocol


def _external_environment() -> dict[str, str]:
    return {
        key: value for key, value in os.environ.items()
        if not key.upper().startswith(("SORA_", "_PYI_")) and key.upper() != "PYTHONPATH"
    }


class WindowsActionError(RuntimeError):
    def __init__(self, code: str, message: str, *, failure_class: str = "precondition") -> None:
        super().__init__(message)
        self.code = code
        self.failure_class = failure_class


@dataclass(frozen=True, slots=True)
class ProtocolPath:
    value: str

    def as_posix(self) -> str:
        return self.value


@dataclass(frozen=True, slots=True)
class LaunchedApplication:
    app_id: str
    process_id: int
    process_name: str


class ApplicationLaunchApi(Protocol):
    def launch(self, app_id: str, target: Path | None = None) -> LaunchedApplication: ...


class WindowsApplicationLauncher:
    """Launch a fixed set of Windows applications without a shell."""

    _APP_EXECUTABLES = {
        "notepad": "notepad.exe",
        "calculator": "calc.exe",
        "explorer": "explorer.exe",
        "task_manager": "Taskmgr.exe",
        "taskmanager": "Taskmgr.exe",
        "settings": "ms-settings:",
        "browser": "https://www.google.com",
        "chrome": "chrome.exe",
        "edge": "msedge.exe",
        "powershell": "powershell.exe",
        "terminal": "wt.exe",
        "claude": "claude.exe",
        "steam": "steam.exe",
    }

    def __init__(
        self,
        *,
        system_root: Path | None = None,
        local_app_data: Path | None = None,
        program_files: Path | None = None,
        popen: Callable[..., Any] | None = None,
    ) -> None:
        self.system_root = system_root or Path(os.environ.get("SystemRoot", r"C:\Windows"))
        self.local_app_data = local_app_data or Path(os.environ.get("LOCALAPPDATA", ""))
        self.program_files = program_files or Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
        self._popen = popen or subprocess.Popen

    def _resolve_executable(self, app_id: str) -> Path | ProtocolPath:
        app_id = app_id.lower().replace("-", "_").replace(" ", "_")
        aliases = {
            "task_manager": "taskmanager",
            "taskmgr": "taskmanager",
            "google_chrome": "chrome",
            "microsoft_edge": "edge",
            "visual_studio_code": "vscode",
            "file_explorer": "explorer",
            "windows_terminal": "terminal",
        }
        app_id = aliases.get(app_id, app_id)

        if app_id in ("taskmanager", "task_manager"):
            candidates = [
                self.system_root / "System32" / "Taskmgr.exe",
                self.system_root / "SysWOW64" / "Taskmgr.exe",
            ]
            return next((path for path in candidates if path.is_file()), candidates[0])

        if app_id in ("settings", "browser"):
            protocol_value = self._APP_EXECUTABLES[app_id]
            return ProtocolPath(protocol_value)

        if app_id in self._APP_EXECUTABLES:
            value = self._APP_EXECUTABLES[app_id]
            if app_id in ("chrome", "edge"):
                candidates = [
                    Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / ("Google/Chrome/Application/chrome.exe" if app_id == "chrome" else "Microsoft/Edge/Application/msedge.exe"),
                    Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / ("Google/Chrome/Application/chrome.exe" if app_id == "chrome" else "Microsoft/Edge/Application/msedge.exe"),
                    self.local_app_data / "Google/Chrome/Application/chrome.exe" if app_id == "chrome" else self.local_app_data / "Microsoft/Edge/Application/msedge.exe",
                ]
                return next((path for path in candidates if path.is_file()), candidates[0])
            if app_id in ("powershell", "terminal"):
                candidates = [
                    self.system_root / "System32" / ("WindowsPowerShell/v1.0/powershell.exe" if app_id == "powershell" else "conhost.exe"),
                    self.local_app_data / "Microsoft/WindowsApps" / value,
                ]
                if app_id == "terminal":
                    return candidates[1]
                return next((path for path in candidates if path.is_file()), candidates[0])
            if app_id in ("notepad", "calculator", "explorer"):
                return self.system_root / value if app_id == "explorer" else self.system_root / "System32" / value
            if app_id == "claude":
                candidates = [
                    self.local_app_data / "AnthropicClaude" / value,
                    self.local_app_data / "Programs" / "Claude" / value,
                    self.local_app_data / "Microsoft" / "WindowsApps" / value,
                ]
                return next((path for path in candidates if path.is_file()), candidates[0])
            if app_id == "steam":
                candidates = [
                    Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Steam" / value,
                    self.program_files / "Steam" / value,
                ]
                return next((path for path in candidates if path.is_file()), candidates[0])

        if app_id == "vscode":
            candidates = [
                self.local_app_data / "Programs" / "Microsoft VS Code" / "Code.exe",
                self.program_files / "Microsoft VS Code" / "Code.exe",
            ]
            return next((path for path in candidates if path.is_file()), candidates[0])
        raise WindowsActionError(
            "APP_NOT_ALLOWLISTED", "That application is not in SORA's launch allowlist."
        )

    def launch(self, app_id: str, target: Path | None = None) -> LaunchedApplication:
        if os.name != "nt":
            raise WindowsActionError(
                "WINDOWS_REQUIRED", "Application launch requires Windows."
            )
        executable = self._resolve_executable(app_id)
        protocol_text = executable.as_posix().lower() if isinstance(executable, ProtocolPath) else str(executable).lower()
        protocol = isinstance(executable, ProtocolPath) or protocol_text.startswith(("ms-", "http:", "https:"))
        if protocol:
            command = ["explorer.exe", protocol_text]
        elif not executable.is_file():
            raise WindowsActionError(
                "APP_NOT_INSTALLED",
                f"The allowlisted application '{app_id}' is not available on this Windows installation.",
            )
        else:
            command = [str(executable)]
        if target is not None and app_id not in ("vscode", "explorer"):
            raise WindowsActionError(
                "APP_TARGET_NOT_SUPPORTED",
                f"The allowlisted application '{app_id}' does not accept a folder target.",
            )
        if target is not None:
            if app_id == "vscode":
                command.append("--new-window")
            command.append(str(target))
        try:
            process = self._popen(
                command,
                cwd=str(executable.parent if isinstance(executable, Path) else Path(self.system_root)),
                shell=False,
                env=_external_environment(),
                close_fds=True,
                creationflags=0x00000200,
            )
        except OSError as error:
            raise WindowsActionError(
                "APP_LAUNCH_FAILED",
                f"Windows could not launch the allowlisted application '{app_id}'.",
                failure_class="transient",
            ) from error
        process_name = (executable.name if isinstance(executable, Path) else "explorer.exe")
        return LaunchedApplication(app_id, int(process.pid), process_name)


class AsyncWindowsApplicationLauncher:
    def __init__(self, api: ApplicationLaunchApi | None = None) -> None:
        self._api = api or WindowsApplicationLauncher()

    async def launch(self, app_id: str, target: Path | None = None) -> LaunchedApplication:
        return await asyncio.to_thread(self._api.launch, app_id, target)


class WindowsWindowController:
    def apply(self, process_name: str, operation: str) -> dict[str, Any]:
        if os.name != "nt":
            raise WindowsActionError("WINDOWS_REQUIRED", "Window controls require Windows.")
        import psutil
        import win32con
        import win32gui
        import win32process
        from pywintypes import error as Win32Error

        matches: dict[int, int] = {}

        def inspect_window(handle: int, _context: Any) -> bool:
            if (not win32gui.IsWindowVisible(handle) or not win32gui.GetWindowText(handle)
                    or win32gui.GetWindow(handle, win32con.GW_OWNER)):
                return True
            _, pid = win32process.GetWindowThreadProcessId(handle)
            try:
                name = psutil.Process(pid).name()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                return True
            if name.casefold() == process_name.casefold():
                matches[handle] = pid
            return True

        deadline = time.monotonic() + 4.0
        while not matches:
            win32gui.EnumWindows(inspect_window, None)
            if matches or time.monotonic() >= deadline:
                break
            time.sleep(0.1)
        foreground = win32gui.GetForegroundWindow()
        if not matches:
            raise WindowsActionError("WINDOW_NOT_FOUND", f"No visible window for {process_name}.")
        if foreground in matches:
            handle = foreground
        elif len(matches) == 1:
            handle = next(iter(matches))
        else:
            raise WindowsActionError("WINDOW_AMBIGUOUS", "More than one window matches. Bring the intended window to the front.")
        pid = matches[handle]
        try:
            if win32process.GetWindowThreadProcessId(handle)[1] != pid:
                raise WindowsActionError("WINDOW_CHANGED", "The target window changed.")
            if operation == "minimize":
                win32gui.ShowWindow(handle, win32con.SW_MINIMIZE)
                verified = win32gui.IsIconic(handle)
            elif operation == "maximize":
                win32gui.ShowWindow(handle, win32con.SW_MAXIMIZE)
                verified = win32gui.GetWindowPlacement(handle)[1] == win32con.SW_SHOWMAXIMIZED
            else:
                if win32gui.IsIconic(handle):
                    win32gui.ShowWindow(handle, win32con.SW_RESTORE)
                win32gui.SetForegroundWindow(handle)
                verified = win32gui.GetForegroundWindow() == handle
        except Win32Error as error:
            raise WindowsActionError("WINDOW_CONTROL_FAILED", "Windows did not allow this window change.") from error
        if not verified:
            raise WindowsActionError("WINDOW_CONTROL_UNVERIFIED", "The target window did not reach the requested state.")
        return {"process_name": process_name, "process_id": pid, "operation": operation}


@dataclass(frozen=True, slots=True)
class TerminalResult:
    executable: str
    return_code: int
    stdout: str
    stderr: str
    duration_ms: int
    timed_out: bool = False


class WindowsTerminalRunner:
    """Run fixed, read-only terminal probes without shell parsing."""

    _PROBES = {
        "git_version": ("git", ["--version"]),
        "git_status": ("git", ["status", "--short"]),
        "python_version": ("python", ["--version"]),
        "node_version": ("node", ["--version"]),
        "dotnet_version": ("dotnet", ["--version"]),
    }
    _OUTPUT_LIMIT = 16_000

    def __init__(self, executables: dict[str, Path] | None = None) -> None:
        self._executables = executables or self._trusted_executables()

    @staticmethod
    def _trusted_executables() -> dict[str, Path]:
        program_files = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
        local_app_data = Path(os.environ.get("LOCALAPPDATA", ""))
        python = Path(sys.executable)
        if getattr(sys, "frozen", False):
            candidates = [
                directory / "python.exe"
                for base in (local_app_data / "Programs" / "Python", program_files)
                for directory in sorted(base.glob("Python3*"), reverse=True)
            ]
            python = next((candidate for candidate in candidates if candidate.is_file()),
                          local_app_data / "Microsoft" / "WindowsApps" / "python.exe")
        return {
            "git": program_files / "Git" / "cmd" / "git.exe",
            "python": python,
            "node": program_files / "nodejs" / "node.exe",
            "node_user": local_app_data / "Programs" / "nodejs" / "node.exe",
            "dotnet": program_files / "dotnet" / "dotnet.exe",
        }

    def run(
        self,
        probe_id: str,
        working_directory: Path,
        timeout_seconds: int,
    ) -> TerminalResult:
        probe = self._PROBES.get(probe_id)
        if probe is None:
            raise WindowsActionError(
                "TERMINAL_PROBE_NOT_ALLOWLISTED",
                "That terminal probe is not in SORA's allowlist.",
            )
        runtime, arguments = probe
        if not working_directory.is_dir():
            raise WindowsActionError(
                "TERMINAL_DIRECTORY_NOT_FOUND", "The requested working directory does not exist."
            )
        executable = self._executables.get(runtime)
        if runtime == "node" and (
            executable is None or not executable.is_file()
        ):
            executable = self._executables.get("node_user")
        if executable is None or not executable.is_file():
            raise WindowsActionError(
                "TERMINAL_EXECUTABLE_NOT_FOUND",
                f"The executable for '{probe_id}' is not installed.",
            )
        started = time.monotonic()
        try:
            completed = subprocess.run(
                [str(executable), *arguments],
                cwd=str(working_directory),
                shell=False,
                env=_external_environment(),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=max(1, min(timeout_seconds, 60)),
                check=False,
                creationflags=0x08000000 if os.name == "nt" else 0,
            )
            return TerminalResult(
                executable=executable.name,
                return_code=completed.returncode,
                stdout=completed.stdout[: self._OUTPUT_LIMIT],
                stderr=completed.stderr[: self._OUTPUT_LIMIT],
                duration_ms=int((time.monotonic() - started) * 1000),
            )
        except subprocess.TimeoutExpired as error:
            stdout = error.stdout.decode("utf-8", "replace") if isinstance(error.stdout, bytes) else (error.stdout or "")
            stderr = error.stderr.decode("utf-8", "replace") if isinstance(error.stderr, bytes) else (error.stderr or "")
            return TerminalResult(
                executable=executable.name,
                return_code=-1,
                stdout=stdout[: self._OUTPUT_LIMIT],
                stderr=stderr[: self._OUTPUT_LIMIT],
                duration_ms=int((time.monotonic() - started) * 1000),
                timed_out=True,
            )


class WindowsClipboard:
    def read_text(self, max_chars: int = 20_000) -> str:
        if os.name != "nt":
            raise WindowsActionError("WINDOWS_REQUIRED", "Clipboard access requires Windows.")
        try:
            import win32clipboard
        except ImportError as error:
            raise WindowsActionError(
                "WINDOWS_DEPENDENCY_MISSING", "Clipboard support is unavailable."
            ) from error
        win32clipboard.OpenClipboard()
        try:
            if not win32clipboard.IsClipboardFormatAvailable(win32clipboard.CF_UNICODETEXT):
                return ""
            return str(win32clipboard.GetClipboardData(win32clipboard.CF_UNICODETEXT))[
                : max(1, min(max_chars, 20_000))
            ]
        finally:
            win32clipboard.CloseClipboard()

    def write_text(self, text: str) -> int:
        if os.name != "nt":
            raise WindowsActionError("WINDOWS_REQUIRED", "Clipboard access requires Windows.")
        try:
            import win32clipboard
        except ImportError as error:
            raise WindowsActionError(
                "WINDOWS_DEPENDENCY_MISSING", "Clipboard support is unavailable."
            ) from error
        win32clipboard.OpenClipboard()
        try:
            win32clipboard.EmptyClipboard()
            win32clipboard.SetClipboardText(text, win32clipboard.CF_UNICODETEXT)
        finally:
            win32clipboard.CloseClipboard()
        return len(text)


@dataclass(frozen=True, slots=True)
class ScreenshotArtifact:
    artifact_id: str
    path: Path
    sha256: str
    size_bytes: int


class WindowsScreenCapture:
    """Capture a PNG under the private SORA data directory."""

    def capture(self, data_dir: Path, *, task_id: str, step_id: str) -> ScreenshotArtifact:
        if os.name != "nt":
            raise WindowsActionError("WINDOWS_REQUIRED", "Screen capture requires Windows.")
        try:
            import mss
            import mss.tools
        except ImportError as error:
            raise WindowsActionError(
                "WINDOWS_DEPENDENCY_MISSING", "Screen capture support is unavailable."
            ) from error
        target_dir = data_dir / "artifacts" / "screenshots"
        target_dir.mkdir(parents=True, exist_ok=True)
        artifact_id = hashlib.sha256(f"{task_id}:{step_id}".encode("utf-8")).hexdigest()[:32]
        target = target_dir / f"{artifact_id}.png"
        with mss.mss() as screenshot:
            raw = screenshot.grab(screenshot.monitors[0])
            image = mss.tools.to_png(raw.rgb, raw.size)
        if len(image) > 25_000_000:
            raise WindowsActionError(
                "SCREENSHOT_TOO_LARGE",
                "The captured screen exceeds SORA's 25 MB artifact limit.",
            )
        target.write_bytes(image)
        expiry = time.time() - 86_400
        for old in target_dir.glob("*.png"):
            if old != target:
                try:
                    if old.stat().st_mtime < expiry:
                        old.unlink(missing_ok=True)
                except OSError:
                    continue
        return ScreenshotArtifact(
            artifact_id=artifact_id,
            path=target,
            sha256=hashlib.sha256(image).hexdigest(),
            size_bytes=len(image),
        )


class WindowsProcessManager:
    """Terminate a process only after matching the approved PID and basename."""

    def terminate(self, process_id: int, process_name: str) -> bool:
        if os.name != "nt":
            raise WindowsActionError("WINDOWS_REQUIRED", "Process management requires Windows.")
        try:
            import psutil
        except ImportError as error:
            raise WindowsActionError(
                "WINDOWS_DEPENDENCY_MISSING", "Process management is unavailable."
            ) from error
        try:
            process = psutil.Process(process_id)
            if process.name().casefold() != process_name.casefold():
                raise WindowsActionError(
                    "PROCESS_IDENTITY_CHANGED",
                    "The process name no longer matches the approved process identity.",
                )
            process.terminate()
            try:
                process.wait(timeout=3)
            except psutil.TimeoutExpired:
                return False
            return True
        except psutil.NoSuchProcess:
            return True
        except psutil.AccessDenied as error:
            raise WindowsActionError(
                "PROCESS_ACCESS_DENIED", "Windows denied permission to stop that process."
            ) from error


class WindowsProcessStarter:
    """Start a workspace-contained program using a structured argv and no shell."""

    _RUNTIME_EXTENSIONS = {
        "python": {".py"},
        "node": {".js", ".mjs", ".cjs"},
        "dotnet": {".dll"},
    }

    def __init__(self, executables: dict[str, Path] | None = None) -> None:
        self._executables = executables or WindowsTerminalRunner._trusted_executables()

    def start(
        self,
        runtime: str,
        target: Path,
        arguments: list[str],
    ) -> LaunchedApplication:
        if os.name != "nt":
            raise WindowsActionError(
                "WINDOWS_REQUIRED", "Workspace process start requires Windows."
            )
        extensions = self._RUNTIME_EXTENSIONS.get(runtime)
        if extensions is None:
            raise WindowsActionError(
                "PROCESS_RUNTIME_NOT_ALLOWLISTED",
                "That process runtime is not in SORA's allowlist.",
            )
        if not target.is_file():
            raise WindowsActionError(
                "PROCESS_TARGET_NOT_FOUND",
                "The requested workspace program does not exist or is not a file.",
            )
        if target.suffix.casefold() not in extensions:
            raise WindowsActionError(
                "PROCESS_TARGET_TYPE_MISMATCH", "The workspace program does not match the approved runtime.",
            )
        executable = self._executables.get(runtime)
        if runtime == "node" and (
            executable is None or not executable.is_file()
        ):
            executable = self._executables.get("node_user")
        if executable is None or not executable.is_file():
            raise WindowsActionError(
                "PROCESS_RUNTIME_NOT_FOUND",
                f"The allowlisted runtime '{runtime}' is not installed.",
            )
        command = [str(executable), str(target), *arguments]
        try:
            process = subprocess.Popen(
                command,
                cwd=str(target.parent),
                shell=False,
                env=_external_environment(),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
                creationflags=0x00000200 if os.name == "nt" else 0,
            )
        except OSError as error:
            raise WindowsActionError(
                "PROCESS_START_FAILED",
                f"Windows could not start the allowlisted '{runtime}' process.",
                failure_class="transient",
            ) from error
        return LaunchedApplication(runtime, int(process.pid), executable.name)


class WindowsUiAutomationObserver:
    """Read a bounded UI Automation tree from the current foreground window."""

    def observe_foreground(self, limit: int = 100) -> dict[str, Any]:
        if os.name != "nt":
            raise WindowsActionError("WINDOWS_REQUIRED", "UI Automation requires Windows.")
        try:
            import pythoncom
            import win32gui
        except ImportError as error:
            raise WindowsActionError(
                "WINDOWS_DEPENDENCY_MISSING", "UI Automation support is unavailable."
            ) from error
        handle = int(win32gui.GetForegroundWindow() or 0)
        if not handle:
            return {"accessible": False, "error_code": "UIA_NO_FOREGROUND"}
        title = str(win32gui.GetWindowText(handle) or "")[:512]
        initialized = False
        try:
            pythoncom.CoInitializeEx(pythoncom.COINIT_MULTITHREADED)
            initialized = True
            from pywinauto.uia_defines import IUIA
            from pywinauto.uia_element_info import UIAElementInfo

            automation = IUIA().iuia
            walker = automation.ControlViewWalker
            root = automation.ElementFromHandle(handle)
            element = walker.GetFirstChildElement(root)
            parents = []
            elements = []
            inspected = 0
            while element and inspected < max(1, min(limit, 200)):
                if int(win32gui.GetForegroundWindow() or 0) != handle:
                    return {"accessible": False, "error_code": "UIA_FOREGROUND_CHANGED"}
                inspected += 1
                child = None
                try:
                    info = UIAElementInfo(element)
                    is_password = bool(element.CurrentIsPassword)
                    elements.append(
                        {
                            "name": "[redacted]" if is_password else str(info.name or "")[:256],
                            "control_type": str(info.control_type or "")[:64],
                            "automation_id": "" if is_password else str(info.automation_id or "")[:128],
                            "enabled": bool(info.enabled),
                            "is_password": is_password,
                        }
                    )
                    if not is_password and len(parents) < 12:
                        child = walker.GetFirstChildElement(element)
                except Exception:
                    # Failed property reads must not fall back to copying a label or value.
                    pass
                if child:
                    parents.append(element)
                    element = child
                else:
                    element = walker.GetNextSiblingElement(element)
                    while not element and parents:
                        element = walker.GetNextSiblingElement(parents.pop())
            if int(win32gui.GetForegroundWindow() or 0) != handle:
                return {"accessible": False, "error_code": "UIA_FOREGROUND_CHANGED"}
            return {"accessible": True, "title": title, "elements": elements}
        except Exception as error:
            return {
                "accessible": False,
                "title": title,
                "error_code": "UIA_UNAVAILABLE",
                "error_type": type(error).__name__,
            }
        finally:
            if initialized:
                pythoncom.CoUninitialize()
