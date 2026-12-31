# SORA — Self-Operating Reasoning Agent

SORA is a local-first, offline desktop assistant for Windows 11. It is not a
chat website wrapped in a window: the primary surface is a **Dynamic
Island-style floating pill** at the top of the screen, backed by a local
Python core and a native Tauri shell that starts and supervises that core.

> **SORA is built in phases.** Phases 1 and 2 are complete: the core
> foundation with the native island, and the Agent Intelligence & Safety
> Kernel. SORA holds text conversations with a local model and can plan,
> execute, verify and audit tasks using built-in safe workspace file skills,
> asking for explicit approval before any destructive action. It cannot yet
> control the Windows desktop or other apps, run terminal/network actions,
> listen through your microphone or speak through your speakers. Phase V0
> (voice feasibility) is a measured spike, not an integrated feature. See
> [`docs/DEVELOPMENT_STATUS.md`](docs/DEVELOPMENT_STATUS.md) for the exact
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
- **Voice V0 spike** (`voice/`): a separate Python 3.12 environment with
  measured VAD / whisper.cpp / F5-TTS benchmarks on this laptop. Not wired
  into the app; see [`docs/benchmarks/voice-v0-benchmark.md`](docs/benchmarks/voice-v0-benchmark.md)
  and [`docs/VOICE_LICENSES_AND_CONSENT.md`](docs/VOICE_LICENSES_AND_CONSENT.md).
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
#    Verifies with the frozen core: healthy, converse turn, task planned +
#    executed + verified in the workspace, destructive task held for approval
#    and rejected, audit chain valid, history/tasks persist across restart.
powershell -ExecutionPolicy Bypass -File scripts\build-core.ps1 -SkipInstall
backend\.venv\Scripts\python.exe scripts\real-model-gate.py
# or run the core from the backend venv: add --dev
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
for an approval bound to the exact action. `listening` is still implemented
against the event contract only — the voice worker is Phase 3, so it is never
faked.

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
The distribution was rebuilt after Phase 2 with the new sidecar and web
bundle; the rebuilt release exe was smoke-tested (health, webview boot with
the event socket, temp data dir with `sora.db` + `workspace\`, clean exit).
The silent install/uninstall verification was done on the Phase 1 installer
and was not repeated on the rebuilt one.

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
  voice/          separate Python 3.12 V0 feasibility environment (not wired to Core)
  scripts/        setup, dev, dev-desktop, check, build-core, build-installer,
                  real-model-gate, benchmark-models, voice setup
  docs/           MASTER_PLAN.md, DEVELOPMENT_STATUS.md, VOICE_LICENSES_AND_CONSENT.md,
                  benchmarks/voice-v0-benchmark.md (+ voice-v0-results.json)
```
