# SORA verification gate: backend tests, voice unit tests (when the separate
# voice environment is set up), desktop typecheck, desktop tests and
# production web build. Fails fast on the first error.
[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$backend = Join-Path $root "backend"
$desktop = Join-Path $root "desktop"
$voice = Join-Path $root "voice"
$python = Join-Path $backend ".venv\Scripts\python.exe"
$voicePython = Join-Path $voice ".venv\Scripts\python.exe"

if (-not (Test-Path $python)) {
    throw "Backend virtual environment not found. Run scripts\setup.ps1 first."
}

Push-Location $backend
try {
    Write-Host "[sora] Running backend tests..."
    & $python -m pytest -q
    if ($LASTEXITCODE -ne 0) { throw "Backend tests failed." }
} finally {
    Pop-Location
}

if ((Test-Path $voicePython) -and (Test-Path (Join-Path $voice "tests"))) {
    Push-Location $voice
    try {
        Write-Host "[sora] Running voice unit tests..."
        & $voicePython -m pytest -q
        if ($LASTEXITCODE -ne 0) { throw "Voice tests failed." }
    } finally {
        Pop-Location
    }
} else {
    Write-Host "[sora] Skipping voice tests (voice\.venv is not set up)."
}

Push-Location $desktop
try {
    Write-Host "[sora] Typechecking the desktop app..."
    & npm run typecheck
    if ($LASTEXITCODE -ne 0) { throw "Desktop typecheck failed." }

    Write-Host "[sora] Running desktop tests..."
    & npm test
    if ($LASTEXITCODE -ne 0) { throw "Desktop tests failed." }

    Write-Host "[sora] Building the desktop web bundle..."
    & npm run build
    if ($LASTEXITCODE -ne 0) { throw "Desktop build failed." }
} finally {
    Pop-Location
}

Write-Host "[sora] All Phase 01 checks passed."
