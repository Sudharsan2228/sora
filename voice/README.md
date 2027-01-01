# SORA Voice Worker

The Voice Worker is a **separate Python environment** (`voice/.venv`, Python
3.12) that owns audio capture, voice activity detection, whisper.cpp speech
recognition, natural local synthesis (Kokoro stock voices on CPU, or F5-TTS
reference profiles), queued playback and interruption. It imports no Core
engine modules, and the Core environment does not install Torch or audio
libraries. The Core talks to it over an authenticated loopback JSON-lines RPC.

Current status: **Phase 3 Voice MVP (software-verified; hardware gates pending)**.
The worker service, streaming capture/recognition, chunked speech, playback
queue, barge-in, push-to-talk, the natural Kokoro stock voice and the Core/WPF
voice setup surfaces are implemented and covered by automated tests (fake audio
backends, the RPC contract, CPU Kokoro synthesis and a native WPF window smoke).
Real-hardware gates that still need to be run and recorded are listed under
[Remaining hardware gates](#remaining-hardware-gates). Phase V0 benchmark
measurements and the selected initial residency configuration are in
[`docs/benchmarks/voice-v0-benchmark.md`](../docs/benchmarks/voice-v0-benchmark.md)
(machine-readable: [`docs/benchmarks/voice-v0-results.json`](../docs/benchmarks/voice-v0-results.json)).
Licenses, model provenance and the synthetic-reference consent position are in
[`docs/VOICE_LICENSES_AND_CONSENT.md`](../docs/VOICE_LICENSES_AND_CONSENT.md).
Overall project state: [`docs/DEVELOPMENT_STATUS.md`](../docs/DEVELOPMENT_STATUS.md).

## Layout

| Path | Purpose |
|---|---|
| `src/sora_voice/rpc.py` | Loopback TCP JSON-lines protocol: `hello`/`hello.ack`, request ids, authenticated bearer token, events and protocol errors |
| `src/sora_voice/worker.py` | Worker entry point (`python -m sora_voice.worker`), real audio/VAD/STT/TTS adapters, RPC command dispatch |
| `src/sora_voice/voice_service.py` | Transport-free voice state machine: sessions, epochs, VAD/STT events, F5 chunk pipeline, playback queue, barge-in/cancellation |
| `src/sora_voice/streaming_vad.py` | Streaming utterance capture on top of Silero VAD, pre-roll, endpointing and measured input levels |
| `src/sora_voice/audio_playback.py` | Queued playback of synthesized WAV chunks, measured output levels, output gain and stop/interrupt |
| `src/sora_voice/wake_word.py` | Optional openWakeWord adapter; unavailable when the package/model is absent and never downloads at runtime |
| `src/sora_voice/voice_configuration.py` | Versioned, external voice profiles: validation, SHA-256 reference binding, consent/license fields |
| `src/sora_voice/audio_capture.py` | PortAudio microphone capture with pre-roll ring buffer and resampling |
| `src/sora_voice/voice_activity_detection.py` | Silero VAD (CPU, 16 kHz) speech segments |
| `src/sora_voice/speech_recognition.py` | whisper.cpp adapter (`pywhispercpp`), local ggml model, WER helpers |
| `src/sora_voice/speech_synthesis/` | `SpeechSynthesizer` interface, F5-TTS adapter and CPU-only Kokoro adapter (`kokoro.py`) |
| `tests/` | Fast unit/RPC tests with fake audio, STT and TTS backends, plus natural-voice tests; heavy/hardware tests are opt-in |
| `benchmarks/setup_voice_models.py` | Explicit setup-time model downloads into `%LOCALAPPDATA%\SORA\models` (resumable, SHA-256 verified; never runtime) |
| `scripts/setup-kokoro.ps1` (repo `scripts\`) | Explicit setup-time Kokoro stock-voice provisioning: downloads hash-verified `.onnx`/voices into `%LOCALAPPDATA%\SORA\models\kokoro` and creates the `sora_heart` profile |
| `benchmarks/bench_voice.py` | V0 latency / VRAM / RAM / co-residency benchmark |
| `profiles/voice_spike.example.json` | Example profile shape (real profile lives under `%LOCALAPPDATA%\SORA\voices\`) |

## Worker RPC contract (protocol 1)

The Core spawns the worker with a per-launch bearer token (`SORA_VOICE_TOKEN`)
and connects to the worker's loopback listener. The first frame from the client
must be a `hello` carrying the token; the worker answers `hello.ack` with its
version and capabilities. Only one client is served at a time (`RPC_BUSY`
otherwise). Requests are `{id, command, params}` and replies are
`{id, ok, result}` or `{id, ok:false, error}`. Worker-originated notifications
are `{type:"event", event, payload}`; protocol failures are
`{type:"error", error}`.

Commands: `session.start`, `session.stop`, `speak`, `speak.finish`,
`speech.cancel`, `profile.validate`, `profile.activate`, `devices.list`,
`devices.select`, `config.update`, `metrics.snapshot`, `ping`, `shutdown`.

Events: `state.changed`, `speech.started`, `speech.ended`, `transcript.partial`,
`transcript.final`, `transcript.error`, `audio.level`, `profile.activated`,
`interrupted`, `speech.error`, `device.error`.

Every `speak` and cancel operation is tagged with a turn epoch. Audio,
transcripts and errors from an obsolete epoch are discarded, so a cancelled or
barged-in reply cannot leak into the next turn. Raw microphone audio is not
persisted by default.

## Behaviour

- **Capture and recognition**: streaming pre-roll capture → Silero VAD →
  endpointing → whisper.cpp `base.en`; partial and final transcripts are
  emitted with utterance ids. Push-to-talk (press to start / press to stop) is
  available; wake word uses openWakeWord only when installed and configured.
- **Synthesis and playback**: the Core streams reply text in chunks to the
  active profile's engine — the natural stock **Kokoro** voice (`af_heart`,
  CPU `CPUExecutionProvider`, checkpoint `kokoro-v1.0-int8`) or **F5-TTS** for
  reference profiles. The synthesizer is recreated/unloaded when the active
  profile's engine, checkpoint or preset changes. Generated chunks enter a
  playback queue in order. Measured input/output levels are published to the
  Core for the WPF/desktop waveform.
- **Barge-in**: detected speech while output is playing cancels queued speech
  for the current epoch and emits `interrupted`; it does not cancel automation
  tasks running in the Core.
- **Echo handling**: `headset` is the clean baseline; `speaker` uses the
  loopback-aware path. Real acoustic echo performance is a hardware gate and
  has not been claimed from unit tests.
- **Configuration**: `devices.list` reports `inputs`/`outputs` with
  `default_input`/`default_output` (legacy `input`/`output` keys are tolerated
  by older clients). `config.update` clamps ranges and reports what applies now
  versus at the next session.

## Setup (one time, online)

```powershell
# 1. Create the synthetic, locally generated spike reference + profile
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\prepare-voice-spike.ps1

# 2. Create voice/.venv and install Torch (CUDA) + voice dependencies
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\setup-voice.ps1

# 3. Download whisper.cpp base.en and F5-TTS weights into local model folders
#    (%LOCALAPPDATA%\SORA\models\{whisper,f5tts}); resumable and SHA-256 checked
voice\.venv\Scripts\python.exe voice\benchmarks\setup_voice_models.py

# 4. Provision the natural local Kokoro stock voice and the sora_heart profile
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\setup-kokoro.ps1

# 5. Run the feasibility benchmark
voice\.venv\Scripts\python.exe voice\benchmarks\bench_voice.py
```

`setup-voice.ps1` now includes `kokoro-onnx>=0.7,<0.8` in the voice
environment and calls `scripts\setup-kokoro.ps1` after the F5 model setup. To
provision only the natural stock voice on an existing worker environment, run
`scripts\setup-kokoro.ps1` directly. The stock `sora_heart` profile has no
reference recording (`preset: af_heart`, `checkpoint: kokoro-v1.0-int8`,
`engine: kokoro`, `consent_recorded: true` documenting stock-voice provenance)
and is activated from the WPF **Voice setup** window (`tray → Voice → Voice
setup…`). Missing or tampered assets raise `VOICE_MODEL_MISSING` and are never
downloaded at runtime.

`setup_voice_models.py` verifies SHA-256 hashes before use and writes to:

| Asset | Local path under `%LOCALAPPDATA%\SORA\models\` | Size (bytes) | License |
|---|---|---|---|
| whisper.cpp `base.en` | `whisper\ggml-base.en.bin` | 147,964,211 | MIT |
| F5-TTS v1 Base checkpoint | `f5tts\F5TTS_v1_Base\model_1250000.safetensors` | 1,348,435,761 | CC-BY-NC-4.0 |
| Vocos config + weights | `f5tts\vocos-mel-24khz\{config.yaml,pytorch_model.bin}` | 461 + 54,365,991 | MIT |
| Kokoro stock model | `kokoro\kokoro-v1.0.int8.onnx` | 92,361,271 | Apache-2.0 |
| Kokoro stock voices | `kokoro\voices-v1.0.bin` | 28,214,398 | Apache-2.0 |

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
  from `soundfile` instead. Only WAV reference audio is supported; non-WAV
  input would need FFmpeg.
- `f5-tts` is installed with `--no-deps` after its inference dependencies, so
  it cannot replace the CUDA torch build or pull the Gradio demo UI.
- `kokoro-onnx` 0.7.0 (with `onnxruntime` 1.32.0 CPU) is installed into
  `voice/.venv` for the natural stock voice; it loads only local assets and
  uses `CPUExecutionProvider`.
- `openwakeword` is installed in `voice/.venv`, but no local wake-word model
  has been provisioned and the worker does not yet advertise/activate wake-word
  capture. The WPF/desktop surfaces keep the feature unavailable rather than
  allowing an implicit model download. Push-to-talk and explicit session start
  remain the working paths.

`prepare-voice-spike.ps1` uses Windows SAPI (`Microsoft Zira Desktop`) to
synthesize a fixed English reference recording. It is a **synthetic** voice
for the spike only; it does not clone a third-party or celebrity voice. A
production profile must point at a user-owned or authorized recording and
carry the matching `consent_recorded` and `license_note`.

## Tests

```powershell
# Fast tests (RPC, voice service state machine, streaming VAD, profiles)
voice\.venv\Scripts\python.exe -m pytest tests -q

# Also run the real-model / hardware tests (VAD, whisper.cpp, F5-TTS GPU)
$env:SORA_VOICE_HEAVY_TESTS = "1"
voice\.venv\Scripts\python.exe -m pytest tests -q
```

Set `SORA_VOICE_HW_TESTS=1` to include the real microphone capture test.

Current fast suite: **103 passed, 4 skipped** (the skipped tests are the
opt-in heavy/hardware gates: real-model VAD/STT/TTS and real capture; they are
not selected by default). `scripts\test-voice-pipeline.ps1` runs the
hardware-free capture→playback, streaming VAD, barge-in/PTT, Core worker
disconnect/restart and process-level worker crash checks reproducibly. The
Core suite adds its own fake-worker contract tests, so the worker does not need
audio hardware to test the RPC and state machine.

## Remaining hardware gates

The following are **not** claimed by the software-verified MVP and require a
recorded run on real hardware/assets:

- 30–60 minute normal/long/rapid/noisy/interrupted conversation soak;
- Ollama + F5-TTS GPU/VRAM coexistence and swap behaviour under live voice
  (the default Kokoro path is CPU-only);
- real microphone/speaker acoustic echo measurement in both `headset` and
  `speaker` modes (including barge-in false-trigger rate);
- wake-word model provisioning and detection through the live worker (the
  Python package is installed, but model integration is not complete);
- live end-to-end Core ↔ worker ↔ WPF spoken conversation, human listening
  acceptance of Kokoro `af_heart` voice quality, and live latency/underrun
  measurement with real audio devices;
- a user-owned F5 reference recording with recorded consent for custom F5
  profiles (the stock Kokoro profile needs none).

## V0 measurements (retained)

Measured in V0 on this machine:

- microphone enumeration and capture (1 s ambient check, not persisted);
- Silero VAD on the reference recording with added silence;
- whisper.cpp `base.en` transcription latency and WER;
- F5-TTS v1 Base load time, chunk generation time, real-time factor,
  ASR round-trip WER, VRAM and RAM use on GPU and CPU;
- Qwen via Ollama co-resident with F5-TTS, concurrent generation, and
  unload/swap behaviour.

See the benchmark documents linked above for numbers and limits.

## Model licenses (setup-time assets, not bundled in the installer)

- **F5-TTS weights** (`SWivid/F5-TTS`, `F5TTS_v1_Base`): CC-BY-NC 4.0 —
  non-commercial use only; review before any commercial distribution. The
  code package `f5-tts` is MIT.
- **Kokoro stock model and voices** (`kokoro-v1.0.int8.onnx`,
  `voices-v1.0.bin`): Apache-2.0; `kokoro-onnx` code is MIT, `onnxruntime` is
  MIT. Not bundled in the installer; provisioned by `scripts/setup-kokoro.ps1`.
- **Vocos vocoder** (`charactr/vocos-mel-24khz`): MIT.
- **whisper.cpp** and its `ggml-base.en` weights: MIT.
- **Silero VAD**: MIT.
- **Qwen3.5 models** via Ollama: follow their model license (Apache-2.0 for
  the Qwen3.5 open models; check the pinned model card before redistribution).

Full license/provenance/consent record: [`docs/VOICE_LICENSES_AND_CONSENT.md`](../docs/VOICE_LICENSES_AND_CONSENT.md).
