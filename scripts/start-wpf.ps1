[CmdletBinding()]
param(
    [string]$DataDirectory = (Join-Path $env:LOCALAPPDATA "SORA"),
    [string]$DotNet = "dotnet"
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$backend = Join-Path $root "backend"
$python = Join-Path $backend ".venv\Scripts\python.exe"
$voice = Join-Path $root "voice\.venv\Scripts\python.exe"
$source = Join-Path $root "voice\src"
$project = Join-Path $root "windows\Sora.Desktop\Sora.Desktop.csproj"
$wpf = Join-Path $root "windows\Sora.Desktop\bin\Debug\net8.0-windows\Sora.Desktop.exe"

if (Get-Process -Name "Sora.Desktop" -ErrorAction SilentlyContinue) {
    throw "Exit the previous WPF SORA window from its tray before starting the connected one."
}
if ((Get-Process -Name "SORA" -ErrorAction SilentlyContinue) -and
    [IO.Path]::GetFullPath($DataDirectory) -eq (Join-Path $env:LOCALAPPDATA "SORA")) {
    throw "Exit the existing Tauri instance to avoid opening the same data with two Core processes."
}
if (-not (Test-Path $python)) { throw "Core's Python environment is missing. Run scripts\setup.ps1 first." }

& $DotNet build $project -c Debug
if ($LASTEXITCODE -ne 0) { throw "The WPF build failed." }

$listener = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, 0)
$listener.Start()
$port = $listener.LocalEndpoint.Port
$listener.Stop()
$token = [guid]::NewGuid().ToString("N") + [guid]::NewGuid().ToString("N")
$baseUrl = "http://127.0.0.1:$port"
$environment = @{
    SORA_API_BASE = $baseUrl
    SORA_API_TOKEN = $token
    SORA_HOST = "127.0.0.1"
    SORA_PORT = "$port"
    SORA_DATA_DIR = [IO.Path]::GetFullPath($DataDirectory)
}
if (Test-Path $voice) {
    $environment.SORA_VOICE_PYTHON = $voice
    $environment.SORA_VOICE_SOURCE_DIR = $source
}

function Start-SoraChild($Executable, $Directory, $Arguments) {
    $start = [Diagnostics.ProcessStartInfo]::new($Executable, $Arguments)
    $start.WorkingDirectory = $Directory
    $start.UseShellExecute = $false
    foreach ($key in $environment.Keys) { $start.EnvironmentVariables[$key] = $environment[$key] }
    return [Diagnostics.Process]::Start($start)
}

$core = $null
$desktopProcess = $null
try {
    $core = Start-SoraChild $python $backend "-m sora"
    $ready = $false
    for ($attempt = 0; $attempt -lt 60; $attempt++) {
        if ($core.HasExited) { throw "Core exited before becoming ready." }
        try {
            Invoke-RestMethod "$baseUrl/api/v1/system/info" -Headers @{
                Authorization = "Bearer $token"
            } -TimeoutSec 1 | Out-Null
            $ready = $true
            break
        } catch { Start-Sleep -Milliseconds 200 }
    }
    if (-not $ready) { throw "The authenticated Core endpoint did not become ready." }
    $desktopProcess = Start-SoraChild $wpf (Split-Path -Parent $wpf) "--conversation"
    Write-Host "Connected WPF SORA started. Ctrl+Alt+Space opens the assistant; Start voice explicitly enables listening and spoken replies."
    $desktopProcess.WaitForExit()
} finally {
    if ($core -and -not $core.HasExited) {
        # Scope cleanup to the Core started by this invocation and its Voice Worker.
        & taskkill.exe /PID "$($core.Id)" /T /F | Out-Null
    }
}
