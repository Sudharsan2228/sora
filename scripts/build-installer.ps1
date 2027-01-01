# Builds the Windows distribution:
#   1. freezes SORA Core into src-tauri\resources\backend\sora-core.exe
#   2. runs the verification gate (unless -SkipTests)
#   3. builds SORA.exe + the NSIS installer through Tauri
#   4. collects dist\SORA.exe and dist\SORA_Setup.exe (plus the sidecar for a
#      portable layout: dist\backend\sora-core.exe)
#
# Requires: Rust + MSVC Build Tools, Node.js, uv, network access on the first
# run so Tauri can download NSIS. Ollama and AI models are NOT bundled.
[CmdletBinding()]
param(
    [switch]$SkipCore,
    [switch]$SkipTests
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$backend = Join-Path $root "backend"
$desktop = Join-Path $root "desktop"
$sidecar = Join-Path $desktop "src-tauri\resources\backend\sora-core.exe"

$cargoBin = Join-Path $HOME ".cargo\bin"
if (Test-Path $cargoBin) { $env:Path = "$cargoBin;$env:Path" }
if (-not (Get-Command cargo -ErrorAction SilentlyContinue)) {
    throw "cargo was not found. Install Rust (https://rustup.rs) and the Visual Studio C++ Build Tools."
}

if (-not $SkipCore) {
    & (Join-Path $PSScriptRoot "build-core.ps1")
}
if (-not (Test-Path $sidecar)) {
    throw "sora-core.exe is missing. Run scripts\build-core.ps1 first."
}
if (-not $SkipTests) {
    & (Join-Path $PSScriptRoot "check.ps1")
}

Push-Location $desktop
try {
    Write-Host "[sora] Building the native shell and NSIS installer..."
    & npm run tauri -- build
    if ($LASTEXITCODE -ne 0) { throw "tauri build failed." }
} finally {
    Pop-Location
}

$release = Join-Path $desktop "src-tauri\target\release"
$exe = Join-Path $release "SORA.exe"
if (-not (Test-Path $exe)) { $exe = Join-Path $release "sora-desktop.exe" }
if (-not (Test-Path $exe)) { throw "The release executable was not produced." }

$installer = Get-ChildItem (Join-Path $release "bundle\nsis") -Filter "*-setup.exe" -ErrorAction SilentlyContinue |
    Sort-Object LastWriteTime -Descending |
    Select-Object -First 1
if (-not $installer) { throw "The NSIS installer was not produced." }

$dist = Join-Path $root "dist"
New-Item -ItemType Directory -Force -Path (Join-Path $dist "backend") | Out-Null
Copy-Item -Force $exe (Join-Path $dist "SORA.exe")
Copy-Item -Force $installer.FullName (Join-Path $dist "SORA_Setup.exe")
Copy-Item -Force $sidecar (Join-Path $dist "backend\sora-core.exe")
$releaseDocs = Join-Path $dist "docs"
New-Item -ItemType Directory -Force -Path $releaseDocs | Out-Null
foreach ($name in @("WINDOWS_RELEASE.md", "VOICE_LICENSES_AND_CONSENT.md")) {
    Copy-Item -Force (Join-Path (Join-Path $root "docs") $name) $releaseDocs
}

$exeMb = [math]::Round((Get-Item (Join-Path $dist "SORA.exe")).Length / 1MB, 1)
$setupMb = [math]::Round((Get-Item (Join-Path $dist "SORA_Setup.exe")).Length / 1MB, 1)
Write-Host "[sora] dist\SORA.exe ($exeMb MB)"
Write-Host "[sora] dist\SORA_Setup.exe ($setupMb MB)"
Write-Host "[sora] dist\backend\sora-core.exe (portable layout sidecar)"
