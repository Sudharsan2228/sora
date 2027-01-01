# SORA Voice — Licenses, Provenance and Consent (V0 Spike)

Status: Phase V0 feasibility spike. This document records the license,
provenance and consent position for every voice component and asset used by
the spike. Exact installed versions and measured numbers are recorded in
[`docs/benchmarks/voice-v0-benchmark.md`](benchmarks/voice-v0-benchmark.md)
and its JSON companion `docs/benchmarks/voice-v0-results.json`.

Nothing listed here is bundled in the SORA installer. Python packages are
installed into the separate `voice/.venv` at setup time, and model weights are
downloaded explicitly by `voice/benchmarks/setup_voice_models.py` into
`%LOCALAPPDATA%\SORA\models\`. The Core backend environment does not install
any of these packages.

## Components and licenses

| Component | Source pin (V0) | License | How it is obtained | Bundled in installer? |
|---|---|---|---|---|
| Silero VAD (`silero-vad`, JIT model ships inside the wheel) | PyPI `silero-vad>=6.0` | MIT | `uv pip install` at setup | No |
| whisper.cpp bindings (`pywhispercpp`) | PyPI `pywhispercpp` 1.5.3 (cp312 win_amd64 wheel with prebuilt whisper.cpp) | MIT | `uv pip install` at setup | No |
| whisper.cpp weights `ggml-base.en.bin` | `ggerganov/whisper.cpp` on Hugging Face (OpenAI Whisper base.en export) | MIT | `setup_voice_models.py`, SHA-256 `a03779c86df3323075f5e796cb2ce5029f00ec8869eee3fdfb897afe36c6d002` | No |
| F5-TTS code (`f5-tts`) | PyPI `f5-tts` 1.2.2 | MIT | `uv pip install --no-deps` at setup | No |
| F5-TTS weights `F5TTS_v1_Base/model_1250000.safetensors` | `SWivid/F5-TTS` on Hugging Face | **CC-BY-NC-4.0 (non-commercial)** | `setup_voice_models.py`, SHA-256 `670900fd14e6c458b95da6e9ed317cdb20dbaf7a1c02ac06a05475a9d32b6a38` | No |
| Vocos mel-24khz vocoder (`config.yaml`, `pytorch_model.bin`) | `charactr/vocos-mel-24khz` on Hugging Face | MIT | `setup_voice_models.py`, hashes pinned in the script | No |
| Kokoro ONNX runtime (`kokoro-onnx`) | PyPI `kokoro-onnx==0.7.0` (with `onnxruntime` 1.32.0 CPU, `phonemizer`, `espeakng-loader`) | MIT (`kokoro-onnx`, `onnxruntime`; supporting packages under their own OSI licenses) | `uv pip install` at setup (installed by `setup-voice.ps1` / `setup-kokoro.ps1`) | No |
| Kokoro stock model `kokoro-v1.0.int8.onnx` | `thewh1teagle/kokoro-onnx` release `model-files-v1.0` (Kokoro-82M) | Apache-2.0 (model and voices) | `scripts/setup-kokoro.ps1`, SHA-256 `6e742170d309016e5891a994e1ce1559c702a2ccd0075e67ef7157974f6406cb`, 92,361,271 bytes | No |
| Kokoro stock voices `voices-v1.0.bin` | `thewh1teagle/kokoro-onnx` release `model-files-v1.0` | Apache-2.0 (model and voices) | `scripts/setup-kokoro.ps1`, SHA-256 `bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d`, 28,214,398 bytes | No |
| PyTorch + torchaudio | `torch==2.9.1+cu130` (wheel SHA-256 `cd3232a562ad2a2699d48130255e1b24c07dfe694a40dcd24fad683c752de121`), `torchaudio==2.9.1+cu130` from the PyTorch cu130 index | PyTorch BSD-3-Clause, torchaudio BSD-2-Clause; CUDA runtime libraries in the wheel carry NVIDIA's redistributable EULA | `uv pip install` at setup | No |
| Supporting inference packages (`transformers`, `vocos`, `x-transformers`, `accelerate`, `ema-pytorch`, `librosa`, `pydub`, `hydra-core`, `omegaconf`, `safetensors`, etc.) | PyPI | Each package's own OSI license (predominantly Apache-2.0 / MIT / BSD); see the installed distributions' metadata | `uv pip install` at setup | No |
| Windows SAPI voice `Microsoft Zira Desktop` (spike reference only) | Windows 11 built-in speech synthesis | Microsoft OS component; used locally to render a fixed text | `scripts/prepare-voice-spike.ps1` on this machine | No |

Qwen models (`qwen3.5:9b`, `qwen3.5:4b`) are managed by Ollama outside the
voice environment; check the pinned model card before redistribution.

### Installed voice environment at V0 verification (2026-12-31)

`voice/.venv` is Python 3.12.16 with 133+ distributions. Key pins:
`torch==2.9.1+cu130`, `torchaudio==2.9.1+cu130`, `numpy==2.6.0`,
`sounddevice==0.5.6`, `soundfile==0.14.0`, `silero-vad==6.3`,
`pywhispercpp==1.5.3`, `f5-tts==1.2.2`, `vocos==0.1.0`,
`kokoro-onnx==0.7.0`, `onnxruntime==1.32.0`, `phonemizer==3.6.0`,
`espeakng-loader==0.2.4`, `transformers==5.24.1`, `pydub==0.25.1`,
`x-transformers==2.35.31`, `ema-pytorch==0.8.6`, `accelerate==1.16.0`,
`librosa==1.0.1`, `huggingface-hub==1.33.0`, `pytest==9.2.0`,
`sora-voice==0.1.0`.
`torchcodec` and FFmpeg are intentionally **not** installed: the V0 pipeline
is WAV-only, and the F5 adapter serves upstream's single reference-audio
`torchaudio.load` from `soundfile` (see below). No package from this list is
installed in `backend/.venv`.

## Spike reference voice: provenance and consent

The V0 spike needs a reference recording for F5-TTS that nobody could object
to. Instead of using a human, celebrity or third-party voice, the spike
generates a **synthetic** reference locally with Windows SAPI:

- Generator: `scripts/prepare-voice-spike.ps1` (`System.Speech`, voice
  `Microsoft Zira Desktop`, 24 kHz 16-bit mono WAV).
- Output: `%LOCALAPPDATA%\SORA\voices\voice_spike\reference.wav`
  (10.23 s, SHA-256 `15ea7dbcbe30f88d5a591695065d5bb1a43cd5ead92a3cece99e5340b9511a5e`).
- Transcript (`reference.txt`): “SORA voice feasibility check. The quick brown
  fox jumps over the lazy dog. Please confirm that this reference recording is
  clear and natural.”
- No human recording was captured for V0. No third-party, celebrity or
  cloned human voice is used, stored or redistributed.

`profile.json` sets `consent_recorded: true`. For this spike that flag records
that the reference is a locally generated synthetic voice whose origin is
fully documented above — it is **not** consent for cloning any human voice.
A production profile must contain:

- reference audio the user owns or has explicit permission to use;
- a recorded consent statement (who consented, to what use, when);
- a `license_note` describing provenance;
- the exact transcript and the matching audio SHA-256.

## Offline and no-silent-download guarantees

- Downloads happen only during explicit setup (`scripts/setup-voice.ps1`,
  `voice/benchmarks/setup_voice_models.py`), are resumable, and are verified
  against pinned sizes and SHA-256 hashes before moving into place.
- At runtime the voice adapters load only local files: whisper.cpp reads
  `%LOCALAPPDATA%\SORA\models\whisper\ggml-base.en.bin`; Silero VAD's model is
  inside the installed wheel.
- The Kokoro adapter loads only the pinned local
  `%LOCALAPPDATA%\SORA\models\kokoro\kokoro-v1.0.int8.onnx` and
  `voices-v1.0.bin` files through `kokoro-onnx` with
  `CPUExecutionProvider`. `scripts/setup-kokoro.ps1` downloads them explicitly
  at setup time, verifies the pinned SHA-256 hashes, copies them into place,
  and writes the stock `sora_heart` profile (`preset: af_heart`, no reference
  recording, `consent_recorded: true` documenting stock-voice provenance).
  Missing or corrupted local assets raise `VOICE_MODEL_MISSING`; nothing is
  fetched silently.
- The F5 adapter resolves pinned local `checkpoint_path` and `vocoder_path`
  files under `%LOCALAPPDATA%\SORA\models\f5tts\` by default and passes them
  explicitly to upstream `F5TTS(ckpt_file=..., vocoder_local_path=...)`.
  Upstream would silently download from the Hugging Face Hub when those
  arguments are absent, so the adapter refuses to construct upstream without
  local paths. A pre-verification test run accidentally triggered a Hub
  download through an older default-path-less test; that cache entry was
  removed, the adapter was tightened, the test was fixed, and the rerun
  confirmed local-only loading (`Load vocos from local path ...`, local model
  path printed, no Hub cache files created).
- Because torchaudio 2.9 on Windows decodes via TorchCodec (which needs FFmpeg
  shared libraries), the adapter supplies a WAV-only `torchaudio.load`
  replacement backed by `soundfile` for the single reference-read call inside
  upstream F5-TTS. All other upstream code is unchanged.
- Missing model files raise an explicit error; nothing is fetched silently.

## Commercial-use warning for F5-TTS weights

The official F5-TTS **pretrained weights** are CC-BY-NC-4.0: they may not be
used commercially or redistributed as part of a commercial product without
separate rights from the rights holder. This is a business risk recorded in
the master plan. The architecture keeps the engine replaceable: the
`SpeechSynthesizer` interface, voice profiles, and explicit
`checkpoint_path` / `vocoder_path` settings let SORA switch to differently
licensed F5-TTS weights or another local engine without changing Core.

The natural stock voice path uses **Kokoro** (`kokoro-onnx==0.7.0`) with
Apache-2.0 weights and the stock `af_heart` preset. It does not clone or require
a human reference recording, avoiding the F5-TTS non-commercial weight issue for
the default local voice. Custom F5 profiles remain available and remain subject
to the warning above.

## Phase 8 follow-up

Before packaging, the installer must ship third-party notices covering every
dependency in `backend/.venv`, `desktop`, and (if voice is bundled) the voice
stack, and must not bundle CC-BY-NC weights by default. The current WPF
installer bundles neither the Voice Worker environment nor Kokoro/F5 model
assets; those are provisioned explicitly by the user with the setup scripts
above, and the installer ships the Core notices plus the voice licensing guide.
