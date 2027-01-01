# SORA Phase V0 voice setup: creates voice\.venv (Python 3.12), installs the
# CUDA build of PyTorch plus the voice dependencies, and installs sora_voice
# in editable mode. Core (backend) and voice environments stay separate.
#
# Online only for setup. Model weights are downloaded separately by
# `voice\benchmarks\setup_voice_models.py`; nothing is fetched at runtime.
[CmdletBinding()]
param(
    [string]$TorchIndex = "https://download.pytorch.org/whl/cu130",
    [string]$TorchVersion = "2.9.1",
    [string]$LocalWheels = $(Join-Path $env:TEMP "sora-voice-wheels"),
    [switch]$SkipModels
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$voice = Join-Path $root "voice"
$venvPython = Join-Path $voice ".venv\Scripts\python.exe"

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    throw "uv is required (https://docs.astral.sh/uv/)."
}

Push-Location $voice
try {
    if (-not (Test-Path $venvPython)) {
        Write-Host "[voice] Creating voice\.venv with Python 3.12..."
        uv venv .venv --python 3.12
        if ($LASTEXITCODE -ne 0) { throw "uv venv failed." }
    }
    $python = ".venv\Scripts\python.exe"

    # 1. PyTorch CUDA build first, so no later step pulls the CPU wheel.
    $cached = Get-ChildItem -Path $LocalWheels -Filter "torch-$TorchVersion+cu*.whl" -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($null -ne $cached) {
        Write-Host "[voice] Installing PyTorch from local wheel: $($cached.Name)"
        # Install the wheel's own small dependencies (sympy, networkx, jinja2,
        # filelock, fsspec) so torch can import; torch itself comes only from
        # the local CUDA wheel, never from PyPI.
        uv pip install --python $python $cached.FullName
        if ($LASTEXITCODE -ne 0) { throw "PyTorch install failed." }
        uv pip install --python $python --index-url $TorchIndex "torchaudio==$TorchVersion"
        if ($LASTEXITCODE -ne 0) { throw "torchaudio install failed." }
    } else {
        Write-Host "[voice] Installing PyTorch CUDA build from $TorchIndex..."
        uv pip install --python $python --index-url $TorchIndex "torch==$TorchVersion" "torchaudio==$TorchVersion"
        if ($LASTEXITCODE -ne 0) { throw "PyTorch install failed." }
    }
    # torchcodec is intentionally NOT installed: its Windows DLLs need FFmpeg
    # shared libraries, while the V0 spike only reads/writes WAV (pydub WAV
    # path and soundfile need no FFmpeg).

    # 2. Voice runtime and F5-TTS inference dependencies. f5-tts is installed
    #    with --no-deps so its manifest cannot replace the CUDA torch build or
    #    pull the Gradio demo UI, which inference does not use.
    Write-Host "[voice] Installing voice dependencies (torch is already pinned)..."
    $packages = @(
        "numpy>=1.26", "sounddevice>=0.5", "soundfile>=0.12",
        "silero-vad>=6.0", "pywhispercpp>=1.5", "pytest>=8.0",
        "accelerate>=0.33.0", "cached-path", "hydra-core>=1.3.0", "librosa",
        "matplotlib", "pydub", "pypinyin<=0.54.0", "rjieba", "safetensors",
        "torchdiffeq", "tqdm", "transformers", "transformers-stream-generator",
        "unidecode", "vocos", "x-transformers", "ema-pytorch", "datasets",
        "wandb", "omegaconf", "huggingface-hub", "kokoro-onnx>=0.7,<0.8"
    )
    uv pip install --python $python @packages
    if ($LASTEXITCODE -ne 0) { throw "Voice dependency install failed." }
    uv pip install --python $python --no-deps "f5-tts>=1.2"
    if ($LASTEXITCODE -ne 0) { throw "f5-tts install failed." }

    # 3. The voice package itself (no dependency resolution needed).
    uv pip install --python $python --no-deps -e .
    if ($LASTEXITCODE -ne 0) { throw "sora-voice editable install failed." }

    Write-Host "[voice] Verifying Torch CUDA..."
    & $python -c "import torch, torchaudio; print('torch', torch.__version__, 'torchaudio', torchaudio.__version__, 'cuda', torch.cuda.is_available(), torch.cuda.get_device_name(0) if torch.cuda.is_available() else 'n/a'); assert torch.cuda.is_available(), 'CUDA is not available'"
    if ($LASTEXITCODE -ne 0) { throw "Torch CUDA verification failed." }

    if (-not $SkipModels) {
        Write-Host "[voice] Downloading whisper.cpp base.en and F5-TTS weights (one time)..."
        & $python benchmarks\setup_voice_models.py
        if ($LASTEXITCODE -ne 0) { throw "Voice model setup failed." }
        Write-Host "[voice] Provisioning the natural local Kokoro stock voice..."
        & (Join-Path $PSScriptRoot "setup-kokoro.ps1") -VoicePython $venvPython
        if ($LASTEXITCODE -ne 0) { throw "Kokoro voice setup failed." }
    }
} finally {
    Pop-Location
}

Write-Host "[voice] Setup complete."
Write-Host "[voice] Next: voice\.venv\Scripts\python.exe voice\benchmarks\bench_voice.py"
