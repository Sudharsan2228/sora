# Generates the V0 feasibility-spike reference recording and voice profile.
# The reference is synthetic: Windows SAPI (Microsoft Zira Desktop) speaks a
# fixed transcript locally. No third-party or celebrity voice is cloned.
# Output: %LOCALAPPDATA%\SORA\voices\voice_spike\{reference.wav,reference.txt,profile.json}
[CmdletBinding()]
param(
    [string]$DataRoot = $(if ($env:SORA_DATA_DIR) { $env:SORA_DATA_DIR } else { Join-Path $env:LOCALAPPDATA "SORA" }),
    [string]$VoiceName = "Microsoft Zira Desktop"
)

$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.Speech

$dir = Join-Path $DataRoot "voices\voice_spike"
New-Item -ItemType Directory -Force -Path $dir | Out-Null
$wav = Join-Path $dir "reference.wav"
$text = "SORA voice feasibility check. The quick brown fox jumps over the lazy dog. Please confirm that this reference recording is clear and natural."

$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
try {
    $synth.SelectVoice($VoiceName)
    $format = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(
        24000,
        [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen,
        [System.Speech.AudioFormat.AudioChannel]::Mono
    )
    $synth.SetOutputToWaveFile($wav, $format)
    $synth.Speak($text)
} finally {
    $synth.Dispose()
}

Set-Content -Path (Join-Path $dir "reference.txt") -Value $text -Encoding UTF8
$hash = (Get-FileHash -Algorithm SHA256 -Path $wav).Hash.ToLowerInvariant()

$profile = [ordered]@{
    id = "voice_spike"
    name = "SORA Spike Reference (Windows SAPI Zira)"
    version = 1
    engine = "f5_tts"
    checkpoint = "F5TTS_v1_Base"
    language = "en"
    description = "Synthetic setup-time reference generated locally with Windows SAPI Microsoft Zira Desktop for the V0 feasibility spike."
    reference_audio_path = "voices/voice_spike/reference.wav"
    reference_audio_sha256 = $hash
    reference_text = $text
    speed = 1.0
    generation_settings = [ordered]@{ nfe_step = 32; cfg_strength = 2.0 }
    style_variants = [ordered]@{}
    license_note = "Synthetic TTS reference generated locally on this machine with Windows SAPI (Microsoft Zira Desktop). No third-party or celebrity voice is cloned. Replace with a user-owned or authorized recording for production."
    consent_recorded = $true
}
$profilePath = Join-Path $dir "profile.json"
$json = $profile | ConvertTo-Json -Depth 5
[System.IO.File]::WriteAllText($profilePath, $json, (New-Object System.Text.UTF8Encoding($false)))

Write-Host "[voice] reference: $wav"
Write-Host "[voice] profile:   $profilePath"
Write-Host "[voice] sha256:    $hash"
