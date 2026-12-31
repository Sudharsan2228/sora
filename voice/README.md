# SORA Voice Worker

The Voice Worker is a **separate Python environment** (`voice/.venv`, Python
3.12) that owns audio capture, voice activity detection, whisper.cpp speech
recognition and F5-TTS synthesis. It imports no Core engine modules, and the
Core environment does not install Torch or audio libraries.

Current status: **Phase V0 (feasibility spike)**. The modules below are real,
tested implementations used by the benchmark; the RPC worker service,
playback, wake word, echo cancellation and barge-in are Phase 3 work and are
not claimed yet. Measured results and the selected initial residency
configuration are in
[`docs/benchmarks/voice-v0-benchmark.md`](../docs/benchmarks/voice-v0-benchmark.md)
(machine-readable: [`docs/benchmarks/voice-v0-results.json`](../docs/benchmarks/voice-v0-results.json)).
Licenses, model provenance and the synthetic-reference consent position are in
[`docs/VOICE_LICENSES_AND_CONSENT.md`](../docs/VOICE_LICENSES_AND_CONSENT.md).
Overall project state: [`docs/DEVELOPMENT_STATUS.md`](../docs/DEVELOPMENT_STATUS.md).

## Layout

| Path | Purpose |
|---|---|
| `src/sora_voice/voice_configuration.py` | Versioned, external voice profiles: validation, SHA-256 reference binding, consent/license fields |
| `src/sora_voice/audio_capture.py` | PortAudio microphone capture with pre-roll ring buffer and resampling |
| `src/sora_voice/voice_activity_detection.py` | Silero VAD (CPU, 16 kHz) speech segments |
| `src/sora_voice/speech_recognition.py` | whisper.cpp adapter (`pywhispercpp`), local ggml model, WER helpers |
| `src/sora_voice/speech_synthesis/` | `SpeechSynthesizer` interface and F5-TTS adapter |
| `benchmarks/setup_voice_models.py` | Explicit setup-time model downloads into `%LOCALAPPDATA%\SORA\models` (resumable, SHA-256 verified; never runtime) |
| `benchmarks/bench_voice.py` | V0 latency / VRAM / RAM / co-residency benchmark |
| `profiles/voice_spike.example.json` | Example profile shape (real profile lives under `%LOCALAPPDATA%\SORA\voices\`) |

## Setup (one time, online)

```powershell
# 1. Create the synthetic, locally generated spike reference + profile
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\prepare-voice-spike.ps1

# 2. Create voice/.venv and install Torch (CUDA) + voice dependencies
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\setup-voice.ps1

# 3. Download whisper.cpp base.en and F5-TTS weights into local model folders
#    (%LOCALAPPDATA%\SORA\models\{whisper,f5tts}); resumable and SHA-256 checked
voice\.venv\Scripts\python.exe voice\benchmarks\setup_voice_models.py

# 4. Run the feasibility benchmark
voice\.venv\Scripts\python.exe voice\benchmarks\bench_voice.py
```

`setup_voice_models.py` verifies SHA-256 hashes before use and writes to:

| Asset | Local path under `%LOCALAPPDATA%\SORA\models\` | Size (bytes) | License |
|---|---|---|---|
| whisper.cpp `base.en` | `whisper\ggml-base.en.bin` | 147,964,211 | MIT |
| F5-TTS v1 Base checkpoint | `f5tts\F5TTS_v1_Base\model_1250000.safetensors` | 1,348,435,761 | CC-BY-NC-4.0 |
| Vocos config + weights | `f5tts\vocos-mel-24khz\{config.yaml,pytorch_model.bin}` | 461 + 54,365,991 | MIT |

The F5-TTS adapter defaults to these local paths and refuses to construct
upstream F5-TTS unless both checkpoint and vocoder files exist locally, so
inference never touches the network or a Hugging Face cache. Upstream F5-TTS
would otherwise download weights silently when `ckpt_file` /
`vocoder_local_path` are omitted.

Environment notes:

- `torch==2.9.1+cu130` and `torchaudio==2.9.1+cu130` are pinned; the CUDA torch
  wheel was downloaded directly from the PyTorch cu130 index and its SHA-256
  checked against `cd3232a562ad2a2699d48130255e1b24c07dfe694a40dcd24fad683c752de121`.
- `torchcodec` and FFmpeg are **not** installed. torchaudio 2.9's default
  decoder needs TorchCodec + FFmpeg shared libraries, so the F5 adapter serves
  upstream's single `torchaudio.load` call for the preprocessed reference WAV
  from `soundfile` instead. Only WAV reference audio is supported in V0;
  non-WAV input would need FFmpeg.
- `f5-tts` is installed with `--no-deps` after its inference dependencies, so
  it cannot replace the CUDA torch build or pull the Gradio demo UI.

`prepare-voice-spike.ps1` uses Windows SAPI (`Microsoft Zira Desktop`) to
synthesize a fixed English reference recording. It is a **synthetic** voice
for the spike only; it does not clone a third-party or celebrity voice. A
production profile must point at a user-owned or authorized recording and
carry the matching `consent_recorded` and `license_note`.

## Tests

```powershell
# Fast tests (profile validation, resampling, hardware-free helpers)
voice\.venv\Scripts\python.exe -m pytest tests -q

# Also run the real-model / hardware tests (VAD, whisper.cpp, F5-TTS GPU)
$env:SORA_VOICE_HEAVY_TESTS = "1"
voice\.venv\Scripts\python.exe -m pytest tests -q
```

Set `SORA_VOICE_HW_TESTS=1` to include the real microphone capture test.

## V0 scope and non-goals

Implemented and measured in V0:

- microphone enumeration and capture (1 s ambient check, not persisted);
- Silero VAD on the reference recording with added silence;
- whisper.cpp `base.en` transcription latency and WER;
- F5-TTS v1 Base load time, chunk generation time, real-time factor,
  ASR round-trip WER, VRAM and RAM use on GPU and CPU;
- Qwen via Ollama co-resident with F5-TTS, concurrent generation, and
  unload/swap behaviour.

Not part of V0: the Voice Worker RPC service, playback device control,
wake-word (openWakeWord), streaming partial transcripts, echo cancellation,
barge-in/interruption, voice UI wiring, long-duration soak tests. Those are
Phase 3 and require their own tests before being called complete.

## Model licenses (setup-time assets, not bundled in the installer)

- **F5-TTS weights** (`SWivid/F5-TTS`, `F5TTS_v1_Base`): CC-BY-NC 4.0 —
  non-commercial use only; review before any commercial distribution. The
  code package `f5-tts` is MIT.
- **Vocos vocoder** (`charactr/vocos-mel-24khz`): MIT.
- **whisper.cpp** and its `ggml-base.en` weights: MIT.
- **Silero VAD**: MIT.
- **Qwen3.5 models** via Ollama: follow their model license (Apache-2.0 for
  the Qwen3.5 open models; check the pinned model card before redistribution).

Full license/provenance/consent record: [`docs/VOICE_LICENSES_AND_CONSENT.md`](../docs/VOICE_LICENSES_AND_CONSENT.md).
