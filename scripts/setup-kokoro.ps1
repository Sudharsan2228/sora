# Provisions the natural, local Kokoro stock voice for SORA.
#
# Model weights are downloaded only by this explicit, online setup step. They
# are pinned by size and SHA-256, copied under %LOCALAPPDATA%\SORA\models, and
# loaded by the Voice Worker without runtime downloads. This stock voice does
# not clone or require a reference recording.
[CmdletBinding()]
param(
    [string]$DataDirectory = $(Join-Path $env:LOCALAPPDATA "SORA"),
    [string]$CacheDirectory = $(Join-Path $env:TEMP "sora-kokoro-assets"),
    [string]$VoicePython = ""
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
if ([string]::IsNullOrWhiteSpace($VoicePython)) {
    $VoicePython = Join-Path $root "voice\.venv\Scripts\python.exe"
}
if (-not (Test-Path $VoicePython)) {
    throw "Voice environment not found at $VoicePython. Run scripts\setup-voice.ps1 first."
}

$release = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0"
$assets = @(
    @{ Name = "kokoro-v1.0.int8.onnx"; Sha256 = "6e742170d309016e5891a994e1ce1559c702a2ccd0075e67ef7157974f6406cb" },
    @{ Name = "voices-v1.0.bin"; Sha256 = "bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d" }
)

New-Item -ItemType Directory -Path $CacheDirectory -Force | Out-Null
$models = Join-Path $DataDirectory "models\kokoro"
New-Item -ItemType Directory -Path $models -Force | Out-Null

function Get-Sha256([string]$Path) {
    return (Get-FileHash -Path $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}

foreach ($asset in $assets) {
    $cached = Join-Path $CacheDirectory $asset.Name
    $target = Join-Path $models $asset.Name
    if ((Test-Path $cached) -and ((Get-Sha256 $cached) -ne $asset.Sha256)) {
        Remove-Item -Path $cached -Force
    }
    if (-not (Test-Path $cached)) {
        if (-not (Get-Command curl.exe -ErrorAction SilentlyContinue)) {
            throw "curl.exe is required to download $($asset.Name)."
        }
        Write-Host "[voice] Downloading $($asset.Name) (resumable)..."
        & curl.exe --fail --location --silent --show-error --retry 3 --continue-at - --max-time 600 "$release/$($asset.Name)" --output $cached
        if ($LASTEXITCODE -ne 0) { throw "Download failed: $($asset.Name)" }
    }
    if ((Get-Sha256 $cached) -ne $asset.Sha256) {
        throw "SHA-256 verification failed for $($asset.Name). The file was not installed."
    }
    if (-not (Test-Path $target) -or ((Get-Sha256 $target) -ne $asset.Sha256)) {
        Copy-Item -Path $cached -Destination $target -Force
    }
    Write-Host "[voice] Verified $($asset.Name)"
}

& $VoicePython -c "import kokoro_onnx" 2>$null
if ($LASTEXITCODE -ne 0) {
    if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
        throw "Install kokoro-onnx in the voice environment: uv pip install --python `"$VoicePython`" 'kokoro-onnx>=0.7,<0.8'"
    }
    Write-Host "[voice] Installing kokoro-onnx into the voice environment..."
    & uv pip install --python $VoicePython "kokoro-onnx>=0.7,<0.8"
    if ($LASTEXITCODE -ne 0) { throw "kokoro-onnx install failed." }
}

$profileDirectory = Join-Path $DataDirectory "voices\sora_heart"
$profilePath = Join-Path $profileDirectory "profile.json"
if (-not (Test-Path $profilePath)) {
    New-Item -ItemType Directory -Path $profileDirectory -Force | Out-Null
    $profile = [ordered]@{
        id = "sora_heart"
        name = "SORA Heart"
        version = 1
        engine = "kokoro"
        checkpoint = "kokoro-v1.0-int8"
        language = "en"
        description = "Natural local English stock voice with a warm, clear tone."
        preset = "af_heart"
        speed = 1.0
        license_note = "Kokoro-82M stock voice, Apache-2.0 (hexgrad/Kokoro-82M; kokoro-onnx model-files-v1.0)."
        consent_recorded = $true
    }
    $profile | ConvertTo-Json -Depth 5 | Set-Content -Path $profilePath -Encoding utf8
}

$previousPythonPath = $env:PYTHONPATH
$env:PYTHONPATH = Join-Path $root "voice\src"
try {
    & $VoicePython -c "import sys; from sora_voice.voice_configuration import load_profile; p = load_profile(sys.argv[1], data_root=sys.argv[2]); print('[voice] Profile ready:', p.id, p.engine, p.preset)" $profilePath $DataDirectory
    if ($LASTEXITCODE -ne 0) { throw "Kokoro profile validation failed." }
} finally {
    $env:PYTHONPATH = $previousPythonPath
}

Write-Host "[voice] Kokoro stock voice provisioned in $models"
Write-Host "[voice] Activate profile 'sora_heart' from SORA > Voice > Voice setup."
