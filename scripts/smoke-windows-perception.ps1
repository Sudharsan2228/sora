param([switch]$Fixture)
$ErrorActionPreference = "Stop"

if ($Fixture) {
    Add-Type -AssemblyName PresentationFramework
    $window = [Windows.Window]::new()
    $window.Title = "SORA Phase 4 privacy fixture"
    $window.Topmost = $true
    $window.WindowState = "Maximized"
    $panel = [Windows.Controls.StackPanel]::new()
    $panel.Margin = [Windows.Thickness]::new(20)
    $label = [Windows.Controls.TextBlock]::new()
    $label.Text = "Visible fixture label"
    $password = [Windows.Controls.PasswordBox]::new()
    [Windows.Automation.AutomationProperties]::SetName($password, "Privacy fixture field")
    $password.Password = $env:SORA_TEST_UIA_SENTINEL
    $panel.Children.Add($label) | Out-Null
    $panel.Children.Add($password) | Out-Null
    $window.Content = $panel
    $window.Add_Loaded({ $window.Activate() | Out-Null })
    $window.ShowDialog() | Out-Null
    return
}

$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root "backend\.venv\Scripts\python.exe"
$temp = Join-Path $env:LOCALAPPDATA ("Temp\opencode\sora-phase4-perception-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $temp -Force | Out-Null
$fixtureErrors = Join-Path $temp "fixture.err.log"
$env:SORA_TEST_UIA_SENTINEL = [guid]::NewGuid().ToString("N")
$fixtureProcess = Start-Process powershell.exe -WindowStyle Hidden -PassThru -RedirectStandardError $fixtureErrors -ArgumentList @(
    "-NoProfile", "-STA", "-ExecutionPolicy", "Bypass", "-File", "`"$PSCommandPath`"", "-Fixture"
)
$env:SORA_TEST_PERCEPTION_DIR = $temp
$env:SORA_TEST_PERCEPTION_PID = "$($fixtureProcess.Id)"
try {
    $activator = New-Object -ComObject WScript.Shell
    $timer = [Diagnostics.Stopwatch]::StartNew()
    while (-not $fixtureProcess.HasExited -and $timer.Elapsed.TotalSeconds -lt 8) {
        if ($activator.AppActivate("SORA Phase 4 privacy fixture")) { break }
        Start-Sleep -Milliseconds 200
    }
    @'
import json
import os
import secrets
import time
from pathlib import Path

from fastapi.testclient import TestClient
import win32api
import win32gui
import win32process
from sora.api.app import create_app
from sora.config import Settings
from sora.engines.execution.windows import WindowsScreenCapture, WindowsUiAutomationObserver

base = Path(os.environ["SORA_TEST_PERCEPTION_DIR"])
observer = WindowsUiAutomationObserver()
fixture_pid = int(os.environ["SORA_TEST_PERCEPTION_PID"])
fixture_title = "SORA Phase 4 privacy fixture"
fixture_windows = []
def collect(handle, _):
    if win32process.GetWindowThreadProcessId(handle)[1] == fixture_pid and win32gui.GetWindowText(handle) == fixture_title:
        fixture_windows.append(handle)
    return True
win32gui.EnumWindows(collect, None)
if len(fixture_windows) != 1:
    raise RuntimeError("The owned WPF fixture did not create its window.")
try:
    win32gui.SetForegroundWindow(fixture_windows[0])
except Exception:
    pass
if win32gui.GetForegroundWindow() != fixture_windows[0]:
    # Windows may deny programmatic focus; click only inside the owned test
    # window after checking the window currently at that screen position.
    left, top, right, bottom = win32gui.GetWindowRect(fixture_windows[0])
    center = ((left + right) // 2, (top + bottom) // 2)
    old_pointer = win32api.GetCursorPos()
    if win32gui.GetAncestor(win32gui.WindowFromPoint(center), 2) == fixture_windows[0]:
        try:
            win32api.SetCursorPos(center)
            if win32gui.GetAncestor(win32gui.WindowFromPoint(center), 2) == fixture_windows[0]:
                win32api.mouse_event(0x0002, 0, 0)
                win32api.mouse_event(0x0004, 0, 0)
        finally:
            win32api.SetCursorPos(old_pointer)
deadline = time.monotonic() + 12
while time.monotonic() < deadline:
    observed = observer.observe_foreground(40)
    if observed.get("title") == fixture_title:
        break
    time.sleep(0.25)
else:
    raise RuntimeError(f"The owned privacy fixture did not get foreground focus (foreground PID "
                       f"{win32process.GetWindowThreadProcessId(win32gui.GetForegroundWindow())[1]}).")

assert observed["accessible"], observed
elements = observed["elements"]
assert any(item["name"] == "Visible fixture label" for item in elements), observed
assert any(item["is_password"] and item["name"] == "[redacted]" and not item["automation_id"]
           for item in elements), observed
serialized = json.dumps(observed)
assert os.environ["SORA_TEST_UIA_SENTINEL"] not in serialized and "Privacy fixture field" not in serialized

artifact = WindowsScreenCapture().capture(base, task_id="phase4", step_id="privacy_fixture")
assert artifact.path.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
token = secrets.token_hex(24)
endpoint = f"/api/v1/artifacts/screenshots/{artifact.artifact_id}"
with TestClient(create_app(Settings(api_token=token, data_dir=base))) as client:
    headers = {"Authorization": f"Bearer {token}"}
    assert client.get(endpoint).status_code == 401
    response = client.get(endpoint, headers=headers)
    assert response.status_code == 200 and response.content == artifact.path.read_bytes()
    expired = time.time() - 86_401
    os.utime(artifact.path, (expired, expired))
    assert client.get(endpoint, headers=headers).status_code == 404
(base / "evidence.json").write_text(json.dumps({
    "uia": observed,
    "screenshot": {"artifact_id": artifact.artifact_id, "sha256": artifact.sha256, "bytes": artifact.size_bytes},
}, indent=2), encoding="utf-8")
print("[smoke] Real UI Automation redacted the password control; PNG access and expiration passed.")
'@ | & $python -
    if ($LASTEXITCODE -ne 0) {
        Get-Content $fixtureErrors -ErrorAction SilentlyContinue
        throw "Windows perception fixture failed."
    }
} finally {
    if ($fixtureProcess -and -not $fixtureProcess.HasExited) {
        if (-not $fixtureProcess.CloseMainWindow() -or -not $fixtureProcess.WaitForExit(3000)) {
            Stop-Process -Id $fixtureProcess.Id
        }
    }
    Write-Host "[smoke] Isolated perception evidence: $temp"
}
