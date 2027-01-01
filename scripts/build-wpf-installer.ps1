[CmdletBinding()]
param(
    [string]$DotNet = "dotnet",
    [string]$MakeNsis = "makensis",
    [switch]$SkipTests,
    [switch]$SkipCoreToolsInstall
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$stage = Join-Path $root ("build\wpf-release\" + [guid]::NewGuid().ToString("N"))
$distribution = Join-Path $root "dist"
$project = Join-Path $root "windows\Sora.Desktop\Sora.Desktop.csproj"
New-Item -ItemType Directory -Path $stage -Force | Out-Null
New-Item -ItemType Directory -Path $distribution -Force | Out-Null

if (-not $SkipTests) {
    & $DotNet test (Join-Path $root "windows\Sora.Windows.sln") -c Release
    if ($LASTEXITCODE -ne 0) { throw "WPF tests failed." }
    & (Join-Path $root "backend\.venv\Scripts\python.exe") -m pytest (Join-Path $root "backend\tests")
    if ($LASTEXITCODE -ne 0) { throw "Core tests failed." }
}

& $DotNet publish $project -c Release -r win-x64 --self-contained true -o $stage
if ($LASTEXITCODE -ne 0) { throw "WPF publish failed." }
& (Join-Path $PSScriptRoot "build-core.ps1") -SkipInstall:$SkipCoreToolsInstall -OutputDirectory (Join-Path $stage "backend")

$docs = Join-Path $stage "docs"
New-Item -ItemType Directory -Path $docs | Out-Null
foreach ($name in @("WINDOWS_RELEASE.md", "VOICE_LICENSES_AND_CONSENT.md")) {
    Copy-Item (Join-Path $root "docs\$name") $docs
}
$sdk = Split-Path -Parent (Get-Command $DotNet -CommandType Application -ErrorAction Stop).Source
foreach ($name in @("LICENSE.txt", "ThirdPartyNotices.txt")) {
    $notice = Join-Path $sdk $name
    if (-not (Test-Path $notice)) { throw "The .NET notice is missing: $notice" }
    Copy-Item $notice (Join-Path $docs "dotnet-$name")
}
& (Join-Path $root "backend\.venv\Scripts\python.exe") `
    (Join-Path $PSScriptRoot "collect-core-notices.py") $docs
if ($LASTEXITCODE -ne 0) { throw "Collecting Core dependency notices failed." }

$installer = Join-Path $distribution "SORA-WPF-Setup.exe"
& $MakeNsis "/DSTAGE_DIR=$stage" "/DOUTPUT_FILE=$installer" (Join-Path $root "windows\installer\Sora.nsi")
if ($LASTEXITCODE -ne 0 -or -not (Test-Path $installer)) { throw "Building the WPF installer failed." }
Write-Host "[sora] Installer: $installer"
Write-Host "[sora] Portable app: $stage\Sora.Desktop.exe"
