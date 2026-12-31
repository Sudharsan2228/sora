# SORA browser development: starts the local core and the Vite dev server
# with a shared, freshly generated API token. Ctrl+C stops both processes.
# Ollama is expected to be running separately (default http://127.0.0.1:11434).
[CmdletBinding()]
param(
    [string]$Token = "",
    [int]$Port = 8765
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$backend = Join-Path $root "backend"
$desktop = Join-Path $root "desktop"
$python = Join-Path $backend ".venv\Scripts\python.exe"

if (-not (Test-Path $python)) {
    throw "Backend virtual environment not found. Run scripts\setup.ps1 first."
}
if (-not (Test-Path (Join-Path $desktop "node_modules"))) {
    throw "Desktop dependencies not installed. Run scripts\setup.ps1 first."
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

    Write-Host ""
    Write-Host "[sora] Core is live at $baseUrl"
    Write-Host "[sora] Browser dev token: $Token"
    Write-Host "[sora] Open http://127.0.0.1:1420 once Vite is ready. Press Ctrl+C to stop."
    Write-Host ""

    $env:VITE_SORA_API_BASE = $baseUrl
    $env:VITE_SORA_API_TOKEN = $Token
    Push-Location $desktop
    try {
        & npm run dev -- --host 127.0.0.1
    } finally {
        Pop-Location
    }
} finally {
    if ($backendProcess -and -not $backendProcess.HasExited) {
        Stop-Process -Id $backendProcess.Id -Force -ErrorAction SilentlyContinue
    }
}
