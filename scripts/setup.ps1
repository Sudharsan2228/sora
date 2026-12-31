# SORA Phase 01 setup: backend virtual environment + desktop dependencies.
# Prerequisites: uv (https://docs.astral.sh/uv/), Node.js 24+, npm.
[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$backend = Join-Path $root "backend"
$desktop = Join-Path $root "desktop"

Write-Host "[sora] Preparing the backend virtual environment..."
Push-Location $backend
try {
    if (-not (Test-Path ".venv\Scripts\python.exe")) {
        uv venv .venv
        if ($LASTEXITCODE -ne 0) { throw "uv venv failed." }
    }
    uv pip install -e ".[dev,windows]" --python ".venv\Scripts\python.exe"
    if ($LASTEXITCODE -ne 0) { throw "Backend dependency install failed." }
} finally {
    Pop-Location
}

Write-Host "[sora] Installing desktop dependencies..."
Push-Location $desktop
try {
    npm install --no-audit --no-fund
    if ($LASTEXITCODE -ne 0) { throw "npm install failed." }
} finally {
    Pop-Location
}

Write-Host "[sora] Setup complete."
Write-Host "[sora] Verify with scripts\check.ps1, then run the interface with scripts\dev.ps1."
