# SORA — Self-Operating Reasoning Agent

SORA is a local-first, offline desktop assistant for Windows 11. It is not a
chat website wrapped in a window: the primary surface is a **Dynamic
Island-style floating pill** at the top of the screen, backed by a local
Python core and a native Tauri shell that starts and supervises that core.

> **SORA is built in phases.** Phases 1 and 2 are complete and gate-verified;
> Phase 3 (Voice MVP & Real-Time Personality) is code-complete and
> software-verified, while its real-hardware soak/echo/latency gates remain
> pending. SORA holds text conversations with a local model, can plan,
> execute, verify and audit tasks using built-in safe workspace file skills
> with explicit approval before destructive actions, and — when the optional
> local voice environment is set up — runs a separate Voice Worker for
> microphone VAD/STT, chunked F5-TTS speech, queued playback, barge-in and
> personality modes. It cannot yet control the Windows desktop or other apps,
> run terminal/network actions, or provide memory/dynamic skills (Phase 4+).
> See [`docs/DEVELOPMENT_STATUS.md`](docs/DEVELOPMENT_STATUS.md) for the exact
> verified state and evidence.

## What works today

- **Local core** (`backend/`): FastAPI + asyncio + SQLite (WAL, versioned
  migrations), Ollama adapter, strict-JSON turn routing (`converse` vs
  `task`), streaming replies over a replayable WebSocket, bearer-token auth.
- **Agent Intelligence & Safety Kernel** (Phase 2): the local model only
  *proposes* a plan; deterministic code validates it, owns task state,
  permissions, execution and verification.
  - **Planning & DAG**: strict plan schema, acyclic dependency validation,
    argument/outcome validation against trusted skill manifests, bounded
    retries and replans with feedback, clarification requests.
  - **Skills** (built-in v1.0.0): `fs.list_directory`, `fs.read_text`,
    `fs.write_text` (atomic, with backups), `fs.create_directory`,
    `fs.delete_path` (moves to recoverable trash). Everything is confined to
    the SORA workspace (`%LOCALAPPDATA%\SORA\workspace` by default).
  - **Security**: default-deny capabilities; only `fs.read`, `fs.write`,
    `fs.delete` are enabled. Wrong-drive/absolute/UNC/traversal/wildcard/
    reparse-point paths and internal `.sora` paths are rejected; R2/R3
    actions (like delete) pause for approval bound to the exact action hash
    and expiry. Approve or reject from the island or `POST
    /api/v1/approvals/{id}/decision`.
  - **Verification**: every executed step is checked against a fresh,
    independent filesystem observation, never the skill's own report.
  - **Durability**: checkpoints around every side effect, append-only
    SHA-256 hash-chained audit log, restart recovery that marks interrupted
    tasks `recovering`, verifies unknown outcomes of idempotent steps, and
    never blindly repeats non-idempotent actions.
  - **Budgets**: attempts per step, replans, tool calls, model calls, step
    and task timeouts, approval wait timeout — all bounded and configurable
    via `SORA_TASK_*` settings.
- **Presence service**: a deterministic `agent.state` state machine owned by
  the core (`dormant → activated → thinking → speaking → executing /
  approval_required → completed/error → dormant`), persisted and replayed to
  every island client.
- **Island UI** (`desktop/`): React + TypeScript + Framer Motion + CSS.
  One floating near-black glass surface with a small animated SORA mark,
  compact pills, expanded conversation, task execution, approval (with live
  approve/reject) and error panels, driven only by real backend events.
- **Native shell** (`desktop/src-tauri/`): transparent, borderless,
  always-on-top, skip-taskbar window that auto-sizes to the island, global
  shortcut (`Ctrl+Shift+Space`), tray icon/menu, optional Windows startup,
  and a managed Python core with a per-launch token, free localhost port,
  crash restart and clean shutdown.
- **Voice MVP** (`voice/`, Phase 3): a separate Python 3.12 worker
  (`sora_voice`) connected to the Core over authenticated loopback JSON-lines
  RPC. It provides streaming Silero VAD, whisper.cpp STT, chunked F5-TTS
  synthesis with queued playback, measured input/output audio levels,
  epoch-tagged barge-in/cancellation, headset/speaker echo modes,
  push-to-talk and an optional openWakeWord hook. The Core persists voice
  profiles/settings/sessions (migration `0003_voice`), exposes
  `/api/v1/voice/*`, drives five personality modes (`casual`, `focus`,
  `supportive`, `excited`, `explanation`) with explicit override, stability
  hysteresis and anti-repetition, and the island renders live transcripts,
  measured waveforms, speaking/interrupted strips and a full settings panel.
  The worker is spawned lazily; no audio leaves the machine and raw microphone
  audio is not persisted by default. Real-hardware soak, acoustic-echo,
  latency/underrun and wake-word gates are still pending — see
  [`voice/README.md`](voice/README.md) and
  [`docs/DEVELOPMENT_STATUS.md`](docs/DEVELOPMENT_STATUS.md).
- **Voice V0 spike** (`voice/benchmarks/`): the measured VAD / whisper.cpp /
  F5-TTS feasibility benchmarks that preceded Phase 3. See
  [`docs/benchmarks/voice-v0-benchmark.md`](docs/benchmarks/voice-v0-benchmark.md)
  and [`docs/VOICE_LICENSES_AND_CONSENT.md`](docs/VOICE_LICENSES_AND_CONSENT.md).
- **Packaging scripts**: frozen core sidecar (`sora-core.exe`, PyInstaller)
  and installer build (NSIS via Tauri). See “Building” below for what was
  actually verified on the development machine.

## Quick start (from source)

Prerequisites: Windows 10/11, [uv](https://docs.astral.sh/uv/), Node.js 24+,
Rust (rustup, MSVC Build Tools), and [Ollama](https://ollama.com/) with the
configured model (`qwen3.5:4b` by default) for real replies. The core/desktop
setup script does not download AI models; the optional voice model prep script
does (explicitly, once — see [Voice setup](#voice-setup-optional)).

```powershell
# 1. Backend venv + desktop npm packages
powershell -ExecutionPolicy Bypass -File scripts\setup.ps1

# 2. Native desktop app: the shell spawns and supervises the local core
powershell -ExecutionPolicy Bypass -File scripts\dev-desktop.ps1

# 3. Full verification gate (backend pytest, typecheck, vitest, web build)
powershell -ExecutionPolicy Bypass -File scripts\check.ps1

# 4. Real-model gate against the local Ollama runtime (needs Ollama + model)
#    Verifies with the frozen core: healthy, converse turn, task planned +
#    executed + verified in the workspace, destructive task held for approval
#    and rejected, audit chain valid, history/tasks persist across restart.
powershell -ExecutionPolicy Bypass -File scripts\build-core.ps1 -SkipInstall
backend\.venv\Scripts\python.exe scripts\real-model-gate.py
# or run the core from the backend venv: add --dev
```

### Voice setup (optional)

Voice is fully optional and stays local. The Core never imports the voice
environment; it lazily spawns the worker only when a voice session starts.

```powershell
# One-time: separate Python 3.12 voice venv + dependencies (large CUDA torch)
powershell -ExecutionPolicy Bypass -File scripts\setup-voice.ps1

# One-time: explicit, resumable download of whisper/F5/Vocos weights into
# %LOCALAPPDATA%\SORA\models (skipped automatically when files are verified)
voice\.venv\Scripts\python.exe voice\benchmarks\setup_voice_models.py

# Optional synthetic reference voice (Windows SAPI Zira) for smoke tests
powershell -ExecutionPolicy Bypass -File scripts\prepare-voice-spike.ps1
```

Then start the app normally and use the voice control in the island. The
worker reports `WAKE_WORD_UNAVAILABLE` until `openwakeword` is installed;
push-to-talk works without it. A production voice needs a user-owned
reference recording with consent (the bundled `voice_spike` reference is
synthetic). See [`voice/README.md`](voice/README.md) for the RPC contract,
environment variables and hardware test flags
(`SORA_VOICE_HEAVY_TESTS=1`, `SORA_VOICE_HW_TESTS=1`).

The model is configuration: `SORA_MODEL` selects it (default `qwen3.5:4b`).
Qwen3.5 is a thinking model, so SORA sends `think: false` by default to keep
replies fast (`SORA_MODEL_THINKING=true` re-enables reasoning; expect tens of
seconds per turn). On a 6 GB GPU, `qwen3.5:9b` gets only ~11 tok/s with
Ollama’s default placement (55% in VRAM). `SORA_MODEL_NUM_GPU` and
`SORA_MODEL_NUM_CTX` tune placement:
- `SORA_MODEL_NUM_GPU=22` + `SORA_MODEL_NUM_CTX=8192` **recommended balance**
  when up to ~4 GB system RAM may be used: ~14.5 tok/s, ~3.7 GB RAM,
  ~1.6 GB VRAM stays free;
- `SORA_MODEL_NUM_GPU=20` → ~13.1 tok/s, ~4.0 GB RAM, ~1.9 GB VRAM free;
- `SORA_MODEL_NUM_GPU=16` → ~10.3 tok/s, ~4.6 GB RAM, ~2.4 GB VRAM free
  (modest GPU use);
- `SORA_MODEL_NUM_GPU=32` → ~19 tok/s, ~270 MiB free (GPU nearly full);
- `SORA_MODEL_NUM_GPU=0` → no GPU at all, ~7.1 tok/s on CPU/RAM, ~7 GB RAM.

`scripts\benchmark-models.py qwen3.5:4b qwen3.5:9b` measures latency,
tokens/sec and VRAM split on your machine (see `docs\DEVELOPMENT_STATUS.md`
for the recorded numbers).

Task-kernel configuration (all optional, environment variables with the
`SORA_` prefix):
- `SORA_WORKSPACE_DIR` — the only filesystem root safe skills may touch
  (default `<SORA_DATA_DIR>\workspace`).
- `SORA_TASK_MAX_ATTEMPTS_PER_STEP` (2), `SORA_TASK_MAX_REPLANS` (2),
  `SORA_TASK_STEP_TIMEOUT_SECONDS` (30), `SORA_TASK_TIMEOUT_SECONDS` (180),
  `SORA_TASK_MAX_TOOL_CALLS` (20), `SORA_TASK_MAX_MODEL_CALLS` (8),
  `SORA_TASK_APPROVAL_WAIT_TIMEOUT_SECONDS` (300),
  `SORA_TASK_RETRY_BACKOFF_SECONDS` (0.2), `SORA_TASK_MAX_PLAN_STEPS` (12).

REST endpoints for the agent kernel (Bearer token required, like all other
routes except `/health`): `GET /api/v1/tasks`, `GET /api/v1/tasks/{id}`,
`GET /api/v1/tasks/{id}/timeline`, `POST /api/v1/tasks/{id}/pause|resume|cancel|retry`,
`GET /api/v1/approvals`, `GET /api/v1/approvals/{id}`,
`POST /api/v1/approvals/{id}/decision` (`{"decision":"approved"|"rejected"}`),
`GET /api/v1/skills`, `GET /api/v1/skills/{slug}`, `GET /api/v1/audit`,
`GET /api/v1/audit/verify`. See `docs\DEVELOPMENT_STATUS.md` for the state
machines, error codes and evidence.

Browser-only UI development (the island is still driven by the real core):

```powershell
powershell -ExecutionPolicy Bypass -File scripts\dev.ps1
# open http://127.0.0.1:1420 with the printed dev token pre-wired by Vite
```

### Controls

| Action | Result |
| --- | --- |
| `Ctrl+Shift+Space` (global, also works in browser tab) | `dormant`/`completed`/`error` → wake; `activated` → hide; busy states stay put |
| `Esc` | Hide while ready; ignored while SORA is thinking or speaking |
| Drag the island header | Move the island; the anchor is remembered and validated against connected monitors |
| Tray icon (left click) / “Wake SORA” | Wake or focus the island |
| Tray menu | Wake, Hide, Start with Windows toggle, Quit |

The island states are driven by `agent.state` events from the core:
`dormant` (hidden), `activated`/`thinking`/`speaking` (conversation panel),
`listening` (listening pill), `executing` (task panel with real step
progress), `approval_required` (approval panel; Approve/Reject record a
decision through the core), `completed` (success pill), `error` (recovery
panel).
`executing` and `approval_required` are produced by real Phase 2 code paths:
task requests are planned by the local model, validated and executed through
the security gateway inside the SORA workspace, and destructive actions wait
for an approval bound to the exact action. `listening` is produced by a real
active voice session (streaming capture and after barge-in); the listening
pill shows live partial transcripts and measured input levels, and the
speaking strip shows measured output levels. When no voice session is active
the UI never invents audio activity.

## Architecture at a glance

```
desktop/ (React UI in Tauri WebView)
   │  REST + WebSocket (Bearer token, 127.0.0.1)
   ▼
Tauri shell (Rust) ── spawns/supervises ──► SORA Core (Python/FastAPI)
   │                                            │
   └── tray, global shortcut, autostart         ├─ SQLite (WAL, %LOCALAPPDATA%\SORA\sora.db)
                                                ├─ Agent kernel: Planner → Orchestrator
                                                │    → Security (approvals, audit) → Execution
                                                │    → Perception → Verification (workspace skills)
                                                ├─ VoiceService ── authenticated loopback
                                                │    JSON-lines RPC ──► Voice Worker
                                                │      (sora_voice, separate Python 3.12 env:
                                                │       VAD/STT, F5-TTS, playback, barge-in)
                                                └─ Ollama (127.0.0.1:11434)
```

- The LLM proposes; deterministic code owns task state, permissions,
  execution and verification. Every side effect passes through Security →
  Execution → independent perception and verification (implemented in
  Phase 2 for workspace filesystem skills).
- Plan versions are immutable; replans create a new version with feedback
  from the failed attempt. Checkpoints and a hash-chained audit log make
  every transition and side effect recoverable and inspectable.
- The core listens on `127.0.0.1` on a free port chosen by the shell. The
  shell generates a random bearer token per launch and passes it only through
  the child process environment. `/api/v1/health` is intentionally public.
- Logs from the managed core go to `%LOCALAPPDATA%\SORA\logs\core.log`.

Full design, roadmap and definition of done: [`docs/MASTER_PLAN.md`](docs/MASTER_PLAN.md).

## Building a distribution

```powershell
# 1. Freeze SORA Core into desktop\src-tauri\resources\backend\sora-core.exe
powershell -ExecutionPolicy Bypass -File scripts\build-core.ps1

# 2. Build SORA.exe and the NSIS installer, then collect them in dist\
powershell -ExecutionPolicy Bypass -File scripts\build-installer.ps1
```

`dist\` receives `SORA.exe` and `SORA_Setup.exe` (plus the bundled
`backend\sora-core.exe` used for the portable layout). SORA does **not**
bundle Python, Node.js or Ollama for the end user to install manually: the
core is a frozen executable inside the installer; WebView2 is present on
Windows 11 and bootstrapped by the installer on Windows 10 if missing.
The distribution was rebuilt after Phase 2 with the then-current sidecar and
web bundle; the rebuilt release exe was smoke-tested (health, webview boot
with the event socket, temp data dir with `sora.db` + `workspace\`, clean
exit). The silent install/uninstall verification was done on the Phase 1
installer and was not repeated on the rebuilt one. The Phase 3 Core sidecar,
Tauri release app and NSIS installer have now been rebuilt; the frozen Core
passed its real-model gate. The installer has **not** been installed or
smoke-tested interactively. The separate voice worker environment/models are
setup-time assets and are not packaged, so voice still requires the optional
local setup described above.

Models are never bundled because they are multiple gigabytes. Install Ollama
separately and pull the model yourself (`ollama pull qwen3.5:4b`, ~3 GB).
An in-app first-run model setup flow is not implemented yet; when the model
is missing the island reports it honestly and the model chip re-checks
health.

## Repository layout

```
sora/
  backend/        Python core: API, conversation engine, inference, persistence,
                  presence, and engines/ (planning, orchestration, skills,
                  security, execution, perception, verification)
  desktop/        React island UI + src-tauri native shell
  voice/          separate Python 3.12 Voice Worker (sora_voice): RPC server,
                  VAD/STT, F5-TTS, playback, barge-in; V0 benchmarks live in
                  voice/benchmarks/
  scripts/        setup, dev, dev-desktop, check, build-core, build-installer,
                  real-model-gate, benchmark-models, voice setup
  docs/           MASTER_PLAN.md, DEVELOPMENT_STATUS.md, VOICE_LICENSES_AND_CONSENT.md,
                  benchmarks/voice-v0-benchmark.md (+ voice-v0-results.json)
```
