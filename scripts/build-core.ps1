# Builds the standalone SORA Core sidecar (sora-core.exe) with PyInstaller and
# places it where the Tauri shell expects its bundled runtime:
#   desktop/src-tauri/resources/backend/sora-core.exe
#
# The sidecar still needs Ollama running locally for model inference. Models
# are never bundled: they can be several GB and are fetched by the user.
[CmdletBinding()]
param(
    [switch]$SkipInstall,
    [string]$OutputDirectory
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$backend = Join-Path $root "backend"
$python = Join-Path $backend ".venv\Scripts\python.exe"
$buildDir = Join-Path $root "build\core"
$distDir = if ($OutputDirectory) { [IO.Path]::GetFullPath($OutputDirectory) }
    else { Join-Path $root "desktop\src-tauri\resources\backend" }

if (-not (Test-Path $python)) {
    throw "Backend virtual environment not found. Run scripts\setup.ps1 first."
}

if (-not $SkipInstall) {
    & uv pip install --python $python "pyinstaller>=6.10,<7"
    if ($LASTEXITCODE -ne 0) { throw "Could not install PyInstaller." }
}

New-Item -ItemType Directory -Force -Path $buildDir | Out-Null
New-Item -ItemType Directory -Force -Path $distDir | Out-Null

Push-Location $backend
try {
    & $python -m PyInstaller `
        --noconfirm `
        --clean `
        --onefile `
        --name "sora-core" `
        --distpath $distDir `
        --workpath (Join-Path $buildDir "work") `
        --specpath $buildDir `
        --paths (Join-Path $backend "src") `
        --collect-all sora `
        --collect-submodules uvicorn `
        --collect-submodules fastapi `
        --collect-submodules pydantic `
        --collect-submodules pydantic_settings `
        --hidden-import aiosqlite `
        --collect-all sqlite_vec `
        --hidden-import sqlite3 `
        --hidden-import httpx `
        (Join-Path $backend "packaging\core_entry.py")
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller build failed." }
} finally {
    Pop-Location
}

$exe = Join-Path $distDir "sora-core.exe"
if (-not (Test-Path $exe)) { throw "sora-core.exe was not produced." }
$size = [math]::Round((Get-Item $exe).Length / 1MB, 1)
Write-Host "[sora] Built $exe ($size MB)"
