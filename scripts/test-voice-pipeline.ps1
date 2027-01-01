# Reproducible, hardware-free verification of the SORA voice pipeline.
#
# Covers: capture -> VAD -> transcription -> final transcript (fake audio),
# chunked synthesis -> playback queue -> speech.ended, barge-in / PTT,
# Core worker crash/disconnect handling, worker respawn, and the separate
# process-level worker crash (exit code + stderr tail + on_disconnect).
# It does NOT exercise a physical microphone/speaker, acoustic echo, live
# latency/underrun or a long soak; those remain explicit hardware gates in
# docs/DEVELOPMENT_STATUS.md.
[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$backendPython = Join-Path $root "backend\.venv\Scripts\python.exe"
$voicePython = Join-Path $root "voice\.venv\Scripts\python.exe"
foreach ($python in @($backendPython, $voicePython)) {
    if (-not (Test-Path $python)) {
        throw "Missing Python environment: $python. Run scripts\setup-voice.ps1 and set up backend\.venv first."
    }
}

Push-Location $root
try {
    Write-Host "[voice-test] Voice pipeline, streaming VAD and natural-voice adapters..."
    & $voicePython -m pytest `
        voice\tests\test_voice_service.py `
        voice\tests\test_worker_rpc.py `
        voice\tests\test_adapters_with_fakes.py `
        voice\tests\test_streaming_vad.py `
        voice\tests\test_natural_voice.py `
        voice\tests\test_voice_configuration.py `
        voice\tests\test_audio_utils.py -q
    if ($LASTEXITCODE -ne 0) { throw "Voice pipeline tests failed." }

    Write-Host "[voice-test] Core voice service, worker crash recovery and API..."
    & $backendPython -m pytest `
        backend\tests\unit\test_voice_service_core.py `
        backend\tests\unit\test_voice_worker_client.py `
        backend\tests\unit\test_voice_profiles.py `
        backend\tests\unit\test_voice_settings.py `
        backend\tests\unit\test_voice_chunking.py `
        backend\tests\integration\test_phase3_voice_api.py -q
    if ($LASTEXITCODE -ne 0) { throw "Core voice recovery tests failed." }
} finally {
    Pop-Location
}

Write-Host "[voice-test] Hardware-free pipeline and crash recovery passed."
Write-Host "[voice-test] Pending hardware gates: real microphone turn, acoustic echo/quality, live latency/underrun, 30-60 min soak."
