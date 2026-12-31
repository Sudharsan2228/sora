# SORA — Self-Operating Reasoning Agent

SORA is a local-first, offline desktop assistant for Windows 11. It is not a
chat website wrapped in a window: the primary surface is a **Dynamic
Island-style floating pill** at the top of the screen, backed by a local
Python core and a native Tauri shell that starts and supervises that core.

> **SORA is built in phases.** Phase 1 is the core foundation + island UI +
> native shell. SORA can hold text conversations with a local model and
> honestly reports when asked to do something it cannot do yet. It cannot
> take actions on your computer, approve permissions, listen through your
> microphone or speak through your speakers in this build. See
> [`docs/DEVELOPMENT_STATUS.md`](docs/DEVELOPMENT_STATUS.md) for the exact
> verified state.

## What works today

- **Local core** (`backend/`): FastAPI + asyncio + SQLite (WAL, versioned
  migrations), Ollama adapter, strict-JSON turn routing (`converse` vs
  `task`), streaming replies over a replayable WebSocket, bearer-token auth.
- **Honest task boundary**: task requests are captured and answered with an
  explicit “task execution is not enabled” reply. Nothing is executed.
- **Presence service**: a deterministic `agent.state` state machine owned by
  the core (`dormant → activated → thinking → speaking → completed/error →
  dormant`), persisted and replayed to every island client.
- **Island UI** (`desktop/`): React + TypeScript + Framer Motion + CSS.
  One floating near-black glass surface with a small animated SORA mark,
  compact pills, expanded conversation, task execution, approval and error
  panels, driven only by real backend events.
- **Native shell** (`desktop/src-tauri/`): transparent, borderless,
  always-on-top, skip-taskbar window that auto-sizes to the island, global
  shortcut (`Ctrl+Shift+Space`), tray icon/menu, optional Windows startup,
  and a managed Python core with a per-launch token, free localhost port,
  crash restart and clean shutdown.
- **Packaging scripts**: frozen core sidecar (`sora-core.exe`, PyInstaller)
  and installer build (NSIS via Tauri). See “Building” below for what was
  actually verified on the development machine.

## Quick start (from source)

Prerequisites: Windows 10/11, [uv](https://docs.astral.sh/uv/), Node.js 24+,
Rust (rustup, MSVC Build Tools), and [Ollama](https://ollama.com/) with the
configured model (`qwen3.5:4b` by default) for real replies. No AI model is
downloaded by any SORA script.

```powershell
# 1. Backend venv + desktop npm packages
powershell -ExecutionPolicy Bypass -File scripts\setup.ps1

# 2. Native desktop app: the shell spawns and supervises the local core
powershell -ExecutionPolicy Bypass -File scripts\dev-desktop.ps1

# 3. Full verification gate (backend pytest, typecheck, vitest, web build)
powershell -ExecutionPolicy Bypass -File scripts\check.ps1

# 4. Real-model gate against the local Ollama runtime (needs Ollama + model)
powershell -ExecutionPolicy Bypass -File scripts\build-core.ps1 -SkipInstall
backend\.venv\Scripts\python.exe scripts\real-model-gate.py
```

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
`listening` (listening pill), `executing` (task panel), `approval_required`
(approval panel), `completed` (success pill), `error` (recovery panel).
`listening`, `executing` and `approval_required` are implemented against the
event contract and covered by tests, but **no Phase 1 code path can produce
them** — the voice worker, task engine and approval endpoints do not exist
yet, so they are never faked.

## Architecture at a glance

```
desktop/ (React UI in Tauri WebView)
   │  REST + WebSocket (Bearer token, 127.0.0.1)
   ▼
Tauri shell (Rust) ── spawns/supervises ──► SORA Core (Python/FastAPI)
   │                                            │
   └── tray, global shortcut, autostart         ├─ SQLite (WAL, %LOCALAPPDATA%\SORA\sora.db)
                                                └─ Ollama (127.0.0.1:11434)
```

- The LLM proposes; deterministic code owns task state, permissions,
  execution and verification. Every side effect must pass through Security →
  Execution → independent verification (Phase 2+).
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

Models are never bundled because they are multiple gigabytes. Install Ollama
separately and pull the model yourself (`ollama pull qwen3.5:4b`, ~3 GB).
An in-app first-run model setup flow is not implemented yet; when the model
is missing the island reports it honestly and the model chip re-checks
health.

## Repository layout

```
sora/
  backend/        Python core: API, conversation engine, inference, persistence, presence
  desktop/        React island UI + src-tauri native shell
  scripts/        setup, dev, dev-desktop, check, build-core, build-installer
  docs/           MASTER_PLAN.md, DEVELOPMENT_STATUS.md
```
