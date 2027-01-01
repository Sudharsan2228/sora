from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from sora.engines.execution import windows as windows_execution
from sora.engines.execution.windows import (
    WindowsApplicationLauncher,
    WindowsProcessStarter,
    WindowsTerminalRunner,
)
from sora.engines.perception.service import PerceptionService
from sora.engines.perception.windows import (
    ForegroundWindow,
    WindowsForegroundObserver,
    WindowsProcessObserver,
)
from sora.engines.skills.manifest import ExpectedOutcome
from sora.engines.verification.service import VerificationService


def test_allowlisted_launcher_never_invokes_a_shell(tmp_path: Path) -> None:
    executable = tmp_path / "System32" / "notepad.exe"
    executable.parent.mkdir()
    executable.write_bytes(b"test")
    calls: list[tuple[list[str], dict[str, object]]] = []

    def fake_popen(command: list[str], **kwargs: object) -> SimpleNamespace:
        calls.append((command, kwargs))
        return SimpleNamespace(pid=987)

    launcher = WindowsApplicationLauncher(
        system_root=tmp_path,
        popen=fake_popen,
    )
    result = launcher.launch("notepad")

    assert result.process_id == 987
    assert result.process_name == "notepad.exe"
    assert calls[0][0] == [str(executable)]
    assert calls[0][1]["shell"] is False


def test_task_manager_is_allowlisted_without_a_shell(tmp_path: Path) -> None:
    taskmgr = tmp_path / "System32" / "Taskmgr.exe"
    taskmgr.parent.mkdir(parents=True)
    taskmgr.write_bytes(b"test")
    calls: list[list[str]] = []

    def fake_popen(command: list[str], **kwargs: object) -> SimpleNamespace:
        calls.append(command)
        return SimpleNamespace(pid=4321)

    launcher = WindowsApplicationLauncher(system_root=tmp_path, popen=fake_popen)
    result = launcher.launch("taskmanager")
    assert result.process_name == "Taskmgr.exe"
    assert calls == [[str(taskmgr)]]


def test_settings_and_browser_use_native_protocols(tmp_path: Path) -> None:
    calls: list[list[str]] = []

    def fake_popen(command: list[str], **kwargs: object) -> SimpleNamespace:
        calls.append(command)
        return SimpleNamespace(pid=4322)

    launcher = WindowsApplicationLauncher(system_root=tmp_path, popen=fake_popen)
    launcher.launch("settings")
    launcher.launch("browser")
    assert calls[0][0:2] == ["explorer.exe", "ms-settings:"]
    assert calls[1][0:2] == ["explorer.exe", "https://www.google.com"]


def test_terminal_adapter_uses_only_fixed_probe_argv(tmp_path: Path, monkeypatch) -> None:
    working_directory = tmp_path / "workspace"
    working_directory.mkdir()
    calls: list[tuple[list[str], dict[str, object]]] = []

    executable = tmp_path / "git.exe"
    executable.write_bytes(b"test")

    def fake_run(command: list[str], **kwargs: object) -> SimpleNamespace:
        calls.append((command, kwargs))
        return SimpleNamespace(returncode=0, stdout="clean\n", stderr="")

    monkeypatch.setattr(windows_execution.subprocess, "run", fake_run)
    result = WindowsTerminalRunner({"git": executable}).run(
        "git_status", working_directory, 15
    )

    assert calls[0][0] == [str(executable), "status", "--short"]
    assert calls[0][1]["shell"] is False
    assert calls[0][1]["cwd"] == str(working_directory)
    assert result.return_code == 0
    assert result.stdout == "clean\n"


class _FakeWindowApi:
    def foreground_window(self) -> int:
        return 10

    def window_title(self, _handle: int) -> str:
        return "Editor"

    def process_id(self, _handle: int) -> int:
        return 4

    def process_name(self, _process_id: int) -> str:
        return "editor.exe"


class _FakeProcessApi:
    def list_processes(self, _limit: int) -> list[dict[str, int | str | None]]:
        return [{"process_id": 4, "process_name": "editor.exe"}]


class _FakeTerminal:
    def __init__(self) -> None:
        self.calls = 0

    def run(self, probe: str, _cwd: Path, _timeout: int):
        self.calls += 1
        return SimpleNamespace(
            executable="git.exe",
            return_code=0,
            stdout="git version test",
            stderr="",
            duration_ms=1,
            timed_out=False,
        )


class _FakeClipboard:
    def read_text(self, _max_chars: int = 20_000) -> str:
        return "safe clipboard fixture"


class _FakeUiAutomation:
    def observe_foreground(self, _limit: int = 100) -> dict[str, object]:
        return {"accessible": True, "elements": [{"name": "Editor", "control_type": "Window"}]}


async def test_perception_and_verification_cover_windows_observations(tmp_path: Path) -> None:
    terminal = _FakeTerminal()
    service = PerceptionService(
        tmp_path,
        windows=WindowsForegroundObserver(_FakeWindowApi()),
        processes=WindowsProcessObserver(_FakeProcessApi()),
        data_dir=tmp_path,
        terminal=terminal,  # type: ignore[arg-type]
        clipboard=_FakeClipboard(),  # type: ignore[arg-type]
        ui_automation=_FakeUiAutomation(),  # type: ignore[arg-type]
    )
    verifier = VerificationService()

    checks = [
        (ExpectedOutcome(type="foreground_window_observed"), "foreground_window"),
        (ExpectedOutcome(type="process_list_observed"), "process_list"),
        (
            ExpectedOutcome(type="process_running", process_name="editor.exe"),
            "process_state",
        ),
        (
            ExpectedOutcome(
                type="terminal_exit_code",
                terminal_probe="git_version",
                return_code=0,
            ),
            "terminal_probe",
        ),
        (ExpectedOutcome(type="clipboard_observed"), "clipboard"),
        (
            ExpectedOutcome(type="clipboard_matches", text="safe clipboard fixture"),
            "clipboard",
        ),
        (ExpectedOutcome(type="ui_controls_observed"), "ui_controls"),
    ]
    for expected, observation_type in checks:
        observation = await service.observe_path(expected)
        assert observation.observation_type == observation_type
        assert verifier.verify(expected, observation).verdict == "verified"
    assert terminal.calls == 1


async def test_screenshot_verification_uses_private_step_scoped_artifact(tmp_path: Path) -> None:
    task_id, step_id = "tsk_phase4", "stp_capture"
    import hashlib

    artifact_id = hashlib.sha256(f"{task_id}:{step_id}".encode("utf-8")).hexdigest()[:32]
    artifact = tmp_path / "artifacts" / "screenshots" / f"{artifact_id}.png"
    artifact.parent.mkdir(parents=True)
    artifact.write_bytes(b"\x89PNG\r\n\x1a\nfixture")
    service = PerceptionService(tmp_path, data_dir=tmp_path)
    expected = ExpectedOutcome(type="screenshot_captured")

    observation = await service.observe_path(expected, task_id=task_id, step_id=step_id)

    assert observation.artifact_ref == f"screenshots/{artifact_id}"
    assert VerificationService().verify(expected, observation).verdict == "verified"


def test_terminal_probe_cannot_become_an_arbitrary_command(tmp_path: Path) -> None:
    with pytest.raises(windows_execution.WindowsActionError, match="not in SORA's allowlist"):
        WindowsTerminalRunner().run("powershell", tmp_path, 1)


def test_process_starter_uses_explicit_argv_without_a_shell(tmp_path: Path, monkeypatch) -> None:
    target = tmp_path / "server.py"
    target.write_text("pass\n", encoding="utf-8")
    calls: list[tuple[list[str], dict[str, object]]] = []
    executable = tmp_path / "python.exe"
    executable.write_bytes(b"test")

    def fake_popen(command: list[str], **kwargs: object) -> SimpleNamespace:
        calls.append((command, kwargs))
        return SimpleNamespace(pid=123)

    monkeypatch.setattr(windows_execution.subprocess, "Popen", fake_popen)
    launched = WindowsProcessStarter({"python": executable}).start(
        "python", target, ["--port", "8000"]
    )

    assert launched.process_id == 123
    assert launched.process_name == "python.exe"
    assert calls[0][0] == [str(executable), str(target), "--port", "8000"]
    assert calls[0][1]["shell"] is False
