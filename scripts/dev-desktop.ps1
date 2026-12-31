# SORA desktop development: launches the native Tauri shell, which starts,
# token-protects and supervises SORA Core itself (see src-tauri/src/backend.rs).
# The core runs from backend\.venv with `python -m sora`.
#
# Use -ExternalBackend if you want to keep running the core from this script
# instead (the shell then adopts SORA_API_BASE + SORA_API_TOKEN).
[CmdletBinding()]
param(
    [switch]$ExternalBackend,
    [string]$Token = "",
    [int]$Port = 8765
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$backend = Join-Path $root "backend"
$desktop = Join-Path $root "desktop"
$python = Join-Path $backend ".venv\Scripts\python.exe"

# cargo is installed per-user by rustup; make sure this session can see it.
$cargoBin = Join-Path $HOME ".cargo\bin"
if (Test-Path $cargoBin) { $env:Path = "$cargoBin;$env:Path" }

if (-not (Get-Command cargo -ErrorAction SilentlyContinue)) {
    throw "cargo was not found. Install Rust (https://rustup.rs) and the Visual Studio C++ Build Tools, then retry."
}
if (-not (Test-Path $python)) {
    throw "Backend virtual environment not found. Run scripts\setup.ps1 first."
}
if (-not (Test-Path (Join-Path $desktop "node_modules"))) {
    throw "Desktop dependencies not installed. Run scripts\setup.ps1 first."
}

if (-not $ExternalBackend) {
    # The shell owns the core: do not leak a parent environment's external config.
    Remove-Item Env:SORA_API_BASE -ErrorAction SilentlyContinue
    Remove-Item Env:SORA_API_TOKEN -ErrorAction SilentlyContinue
    Remove-Item Env:VITE_SORA_API_BASE -ErrorAction SilentlyContinue
    Remove-Item Env:VITE_SORA_API_TOKEN -ErrorAction SilentlyContinue
    Write-Host "[sora] Launching the Tauri shell (it starts and supervises SORA Core)..."
    Push-Location $desktop
    try {
        & npm run tauri -- dev
    } finally {
        Pop-Location
    }
    exit $LASTEXITCODE
}

if ([string]::IsNullOrWhiteSpace($Token)) {
    $Token = [guid]::NewGuid().ToString("N") + [guid]::NewGuid().ToString("N")
}

$baseUrl = "http://127.0.0.1:$Port"
$healthUrl = "$baseUrl/api/v1/health"

$env:SORA_API_TOKEN = $Token
$env:SORA_HOST = "127.0.0.1"
$env:SORA_PORT = "$Port"

Write-Host "[sora] Starting SORA Core on $baseUrl ..."
$backendProcess = Start-Process -FilePath $python -ArgumentList "-m", "sora" `
    -WorkingDirectory $backend -PassThru -NoNewWindow

try {
    $ready = $false
    for ($attempt = 0; $attempt -lt 100; $attempt++) {
        if ($backendProcess.HasExited) {
            throw "SORA Core exited early with code $($backendProcess.ExitCode). Is port $Port already in use?"
        }
        try {
            Invoke-RestMethod -Uri $healthUrl -TimeoutSec 1 | Out-Null
            $ready = $true
            break
        } catch {
            Start-Sleep -Milliseconds 200
        }
    }
    if (-not $ready) {
        throw "SORA Core did not become healthy at $healthUrl."
    }

    # The shell adopts this already-running, token-protected core.
    $env:SORA_API_BASE = $baseUrl
    $env:VITE_SORA_API_BASE = $baseUrl
    $env:VITE_SORA_API_TOKEN = $Token

    Write-Host "[sora] Launching the Tauri shell (Ctrl+C stops everything)..."
    Push-Location $desktop
    try {
        & npm run tauri -- dev
    } finally {
        Pop-Location
    }
} finally {
    if ($backendProcess -and -not $backendProcess.HasExited) {
        Stop-Process -Id $backendProcess.Id -Force -ErrorAction SilentlyContinue
    }
}
