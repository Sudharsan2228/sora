from __future__ import annotations

from types import SimpleNamespace

import pytest

from sora.engines.perception.windows import (
    ForegroundWindow,
    WindowsForegroundObserver,
    WindowsPerceptionUnavailable,
)


class FakeForegroundApi:
    def __init__(
        self,
        *,
        handle: int = 7,
        title: str = "Project - Editor",
        process_id: int | None = 42,
        process_name: str | None = "editor.exe",
    ) -> None:
        self.handle = handle
        self.title = title
        self.pid = process_id
        self.name = process_name

    def foreground_window(self) -> int:
        return self.handle

    def window_title(self, handle: int) -> str:
        assert handle == self.handle
        return self.title

    def process_id(self, handle: int) -> int | None:
        assert handle == self.handle
        return self.pid

    def process_name(self, process_id: int) -> str | None:
        assert process_id == self.pid
        return self.name


async def test_foreground_observer_returns_only_window_identity() -> None:
    observer = WindowsForegroundObserver(FakeForegroundApi())

    observed = await observer.observe()

    assert observed == ForegroundWindow(
        title="Project - Editor",
        process_id=42,
        process_name="editor.exe",
    )


async def test_foreground_observer_handles_missing_window_and_process_access() -> None:
    no_window = await WindowsForegroundObserver(FakeForegroundApi(handle=0)).observe()
    no_process_access = await WindowsForegroundObserver(
        FakeForegroundApi(process_name=None)
    ).observe()

    assert no_window == ForegroundWindow(title="", process_id=None, process_name=None)
    assert no_process_access.process_id == 42
    assert no_process_access.process_name is None


async def test_foreground_observer_bounds_window_title() -> None:
    observer = WindowsForegroundObserver(FakeForegroundApi(title="x" * 900))

    observed = await observer.observe()

    assert len(observed.title) == 512


def test_windows_api_unavailable_error_is_explicit(monkeypatch) -> None:
    # The injected API is omitted so constructing the native implementation
    # reaches the platform guard before attempting to load Win32 DLLs.
    import sora.engines.perception.windows as windows

    monkeypatch.setattr(windows, "os", SimpleNamespace(name="posix"))
    with pytest.raises(WindowsPerceptionUnavailable, match="requires Windows"):
        windows._CtypesWindowsApi()
