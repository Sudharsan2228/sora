# Runs only where no existing SORA installation or Tauri process is present.
# The test app, Core data, and WebView profile use a unique temporary directory.
[CmdletBinding()]
param([string]$Installer = (Join-Path (Split-Path -Parent $PSScriptRoot) "dist\SORA_Setup.exe"))

$ErrorActionPreference = "Stop"
$existing = Get-ItemProperty -ErrorAction SilentlyContinue -Path @(
    "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*",
    "HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*",
    "HKLM:\Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*"
) | Where-Object { $_.DisplayName -eq "SORA" }
if ($existing -or (Get-Process -Name "SORA" -ErrorAction SilentlyContinue)) {
    throw "Use an account or VM without an installed or running Tauri SORA."
}

$tempBase = Join-Path $env:LOCALAPPDATA "Temp\opencode"
if (-not (Test-Path $tempBase)) { $tempBase = [System.IO.Path]::GetTempPath() }
$staging = Join-Path $tempBase ("sora-installer-smoke-" + [guid]::NewGuid().ToString("N"))
$install = Join-Path $staging "package"
$sidecar = Join-Path $install "backend\sora-core.exe"
$uninstaller = Join-Path $install "uninstall.exe"
$app = $null
$listener = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, 0)
$listener.Start()
$port = $listener.LocalEndpoint.Port
$listener.Stop()

Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
using System.Text;

public static class SoraInstallerTest {
    private delegate bool Visitor(IntPtr window, IntPtr data);
    [DllImport("user32.dll")] private static extern bool EnumWindows(Visitor visitor, IntPtr data);
    [DllImport("user32.dll")] private static extern int GetWindowThreadProcessId(IntPtr window, out int pid);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    private static extern int GetWindowText(IntPtr window, StringBuilder text, int length);
    [DllImport("user32.dll")] private static extern bool PostMessage(IntPtr window, uint message, IntPtr w, IntPtr l);

    public static bool Close(int processId) {
        bool posted = false;
        EnumWindows((window, data) => {
            int owner;
            GetWindowThreadProcessId(window, out owner);
            if (owner != processId) return true;
            var title = new StringBuilder(80);
            GetWindowText(window, title, title.Capacity);
            if (title.ToString() != "SORA") return true;
            posted = PostMessage(window, 0x10, IntPtr.Zero, IntPtr.Zero);
            return false;
        }, IntPtr.Zero);
        return posted;
    }
}
'@

function Find-TestSidecars {
    Get-CimInstance Win32_Process -Filter "Name = 'sora-core.exe'" |
        Where-Object { $_.ExecutablePath -eq $sidecar }
}

try {
    New-Item -ItemType Directory -Path $staging | Out-Null
    $setup = Start-Process -FilePath (Resolve-Path $Installer) -ArgumentList "/S", "/D=$install" -Wait -PassThru
    if ($setup.ExitCode -ne 0 -or -not (Test-Path $sidecar)) {
        throw "Silent install failed (exit $($setup.ExitCode)). Test directory: $staging"
    }
    New-Item -ItemType Directory -Path (Join-Path $staging "data") | Out-Null
    $start = [System.Diagnostics.ProcessStartInfo]::new((Join-Path $install "SORA.exe"))
    $start.UseShellExecute = $false
    $start.EnvironmentVariables.Remove("SORA_API_BASE")
    $start.EnvironmentVariables.Remove("SORA_API_TOKEN")
    $start.EnvironmentVariables["LOCALAPPDATA"] = $staging
    $start.EnvironmentVariables["SORA_DATA_DIR"] = Join-Path $staging "data"
    $start.EnvironmentVariables["SORA_PORT"] = "$port"
    $start.EnvironmentVariables["WEBVIEW2_USER_DATA_FOLDER"] = Join-Path $staging "webview"
    $app = [System.Diagnostics.Process]::Start($start)
    $health = $null
    for ($attempt = 0; $attempt -lt 50; $attempt++) {
        if ($app.HasExited) { throw "Installed app exited before Core startup (exit $($app.ExitCode))." }
        try {
            $health = Invoke-RestMethod -Uri "http://127.0.0.1:$port/api/v1/health" -TimeoutSec 1
            break
        } catch { Start-Sleep -Milliseconds 250 }
    }
    $running = @(Find-TestSidecars)
    if (-not $health -or $running.Count -eq 0) { throw "The installed sidecar did not become healthy." }
    if (-not [SoraInstallerTest]::Close($app.Id) -or -not $app.WaitForExit(12000)) {
        throw "The installed shell did not close normally."
    }
    if (@(Find-TestSidecars).Count -ne 0) { throw "The installed sidecar did not exit with the shell." }
    Write-Host "[smoke] Installed Tauri launched its bundled Core; model available: $($health.model.available)"
    Write-Host "[smoke] Shell and sidecar exited."
} finally {
    if ($app -and -not $app.HasExited) {
        Stop-Process -Id $app.Id
        $app.WaitForExit()
    }
    Find-TestSidecars | ForEach-Object { Stop-Process -Id $_.ProcessId -ErrorAction SilentlyContinue }
    if (Test-Path $uninstaller) {
        $result = Start-Process -FilePath $uninstaller -ArgumentList "/S" -Wait -PassThru
        if ($result.ExitCode -ne 0 -or (Test-Path (Join-Path $install "SORA.exe"))) {
            throw "Silent uninstall failed. Test directory: $staging"
        }
        Write-Host "[smoke] Silent uninstall passed."
    }
    Write-Host "[smoke] Isolated logs and state: $staging"
}
