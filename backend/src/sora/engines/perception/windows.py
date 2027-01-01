"""Read-only Windows foreground-window observation.

This adapter deliberately exposes only the foreground title, PID, and process
basename. It does not capture screenshots, inspect controls, or send input.
"""

from __future__ import annotations

import asyncio
import ctypes
import os
from dataclasses import dataclass
from typing import Protocol


class WindowsPerceptionUnavailable(RuntimeError):
    """Raised when Windows foreground-window APIs cannot be used."""


@dataclass(frozen=True, slots=True)
class ForegroundWindow:
    title: str
    process_id: int | None
    process_name: str | None


class ForegroundWindowApi(Protocol):
    def foreground_window(self) -> int: ...
    def window_title(self, handle: int) -> str: ...
    def process_id(self, handle: int) -> int | None: ...
    def process_name(self, process_id: int) -> str | None: ...


class ProcessListApi(Protocol):
    def list_processes(self, limit: int) -> list[dict[str, int | str | None]]: ...
    def is_running(self, process_name: str, process_id: int | None = None) -> bool: ...


class _CtypesWindowsApi:
    """Minimal Win32 adapter; avoids making pywin32 a Core runtime dependency."""

    def __init__(self) -> None:
        if os.name != "nt":
            raise WindowsPerceptionUnavailable("Foreground-window inspection requires Windows.")

        from ctypes import wintypes

        self._wintypes = wintypes
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        self._user32.GetForegroundWindow.argtypes = ()
        self._user32.GetForegroundWindow.restype = wintypes.HWND
        self._user32.GetWindowTextLengthW.argtypes = (wintypes.HWND,)
        self._user32.GetWindowTextLengthW.restype = ctypes.c_int
        self._user32.GetWindowTextW.argtypes = (
            wintypes.HWND,
            wintypes.LPWSTR,
            ctypes.c_int,
        )
        self._user32.GetWindowTextW.restype = ctypes.c_int
        self._user32.GetWindowThreadProcessId.argtypes = (
            wintypes.HWND,
            ctypes.POINTER(wintypes.DWORD),
        )
        self._user32.GetWindowThreadProcessId.restype = wintypes.DWORD

        self._kernel32.OpenProcess.argtypes = (
            wintypes.DWORD,
            wintypes.BOOL,
            wintypes.DWORD,
        )
        self._kernel32.OpenProcess.restype = wintypes.HANDLE
        self._kernel32.QueryFullProcessImageNameW.argtypes = (
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        )
        self._kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        self._kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        self._kernel32.CloseHandle.restype = wintypes.BOOL

    def foreground_window(self) -> int:
        return int(self._user32.GetForegroundWindow() or 0)

    def window_title(self, handle: int) -> str:
        hwnd = self._wintypes.HWND(handle)
        length = min(max(int(self._user32.GetWindowTextLengthW(hwnd)), 0), 2048)
        if length == 0:
            return ""
        buffer = ctypes.create_unicode_buffer(length + 1)
        copied = self._user32.GetWindowTextW(hwnd, buffer, len(buffer))
        return buffer.value[:copied]

    def process_id(self, handle: int) -> int | None:
        process_id = self._wintypes.DWORD()
        self._user32.GetWindowThreadProcessId(
            self._wintypes.HWND(handle), ctypes.byref(process_id)
        )
        return int(process_id.value) or None

    def process_name(self, process_id: int) -> str | None:
        # PROCESS_QUERY_LIMITED_INFORMATION. Never request VM_READ or a handle
        # capable of changing the observed process.
        handle = self._kernel32.OpenProcess(0x1000, False, process_id)
        if not handle:
            return None
        try:
            capacity = self._wintypes.DWORD(32768)
            buffer = ctypes.create_unicode_buffer(capacity.value)
            if not self._kernel32.QueryFullProcessImageNameW(
                handle, 0, buffer, ctypes.byref(capacity)
            ):
                return None
            return os.path.basename(buffer.value) or None
        finally:
            self._kernel32.CloseHandle(handle)


class WindowsForegroundObserver:
    def __init__(self, api: ForegroundWindowApi | None = None) -> None:
        self._api = api

    def _observe_sync(self) -> ForegroundWindow:
        api = self._api or _CtypesWindowsApi()
        handle = api.foreground_window()
        if not handle:
            return ForegroundWindow(title="", process_id=None, process_name=None)

        process_id = api.process_id(handle)
        process_name = api.process_name(process_id) if process_id is not None else None
        return ForegroundWindow(
            title=api.window_title(handle)[:512],
            process_id=process_id,
            process_name=process_name,
        )

    async def observe(self) -> ForegroundWindow:
        return await asyncio.to_thread(self._observe_sync)


class _PsutilProcessListApi:
    def list_processes(self, limit: int) -> list[dict[str, int | str | None]]:
        if os.name != "nt":
            raise WindowsPerceptionUnavailable("Process inspection requires Windows.")
        try:
            import psutil
        except ImportError as error:
            raise WindowsPerceptionUnavailable(
                "Process inspection requires the SORA Windows runtime dependencies."
            ) from error

        processes: list[dict[str, int | str | None]] = []
        for process in psutil.process_iter(attrs=["pid", "name"]):
            try:
                info = process.info
                name = str(info.get("name") or "").strip()
                pid = int(info.get("pid") or 0)
                if name and pid > 0:
                    processes.append({"process_id": pid, "process_name": name})
            except (psutil.AccessDenied, psutil.NoSuchProcess, psutil.ZombieProcess):
                continue
        processes.sort(key=lambda item: (str(item["process_name"]).casefold(), int(item["process_id"])))
        return processes[:limit]

    def is_running(self, process_name: str, process_id: int | None = None) -> bool:
        if os.name != "nt":
            raise WindowsPerceptionUnavailable("Process inspection requires Windows.")
        try:
            import psutil
        except ImportError as error:
            raise WindowsPerceptionUnavailable(
                "Process inspection requires the SORA Windows runtime dependencies."
            ) from error

        expected = process_name.casefold()
        for process in psutil.process_iter(attrs=["pid", "name"]):
            try:
                info = process.info
                if str(info.get("name") or "").casefold() != expected:
                    continue
                if process_id is None or int(info.get("pid") or 0) == process_id:
                    return True
            except (psutil.AccessDenied, psutil.NoSuchProcess, psutil.ZombieProcess):
                continue
        return False


class WindowsProcessObserver:
    """Bounded process-name observation; never reads command lines or owners."""

    def __init__(self, api: ProcessListApi | None = None) -> None:
        self._api = api or _PsutilProcessListApi()

    def _observe_sync(self, limit: int) -> list[dict[str, int | str | None]]:
        return self._api.list_processes(limit)

    async def observe(self, limit: int = 150) -> list[dict[str, int | str | None]]:
        return await asyncio.to_thread(self._observe_sync, max(1, min(limit, 300)))

    async def is_running(
        self, process_name: str, process_id: int | None = None
    ) -> bool:
        checker = getattr(self._api, "is_running", None)
        if checker is not None:
            return await asyncio.to_thread(checker, process_name, process_id)
        expected = process_name.casefold()
        processes = await self.observe(limit=300)
        return any(
            str(item["process_name"]).casefold() == expected
            and (process_id is None or item["process_id"] == process_id)
            for item in processes
        )

    async def wait_until_running(
        self,
        process_name: str,
        process_id: int | None = None,
        *,
        timeout_seconds: float = 5,
    ) -> bool:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(0, min(timeout_seconds, 10))
        while True:
            if await self.is_running(process_name, process_id):
                return True
            if loop.time() >= deadline:
                return False
            await asyncio.sleep(0.1)
