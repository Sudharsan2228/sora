# SORA — Development Status

_Last verified: 2026-12-31 (Windows 11 development machine, Rust 1.101, Node 24,
Python 3.13, Ollama 0.40.26 with `qwen3.5:4b` and `qwen3.5:9b` installed)._

This document records what is actually implemented and verified versus what
is only a contract or not started. Nothing here is claimed as working without
a test, a build or a recorded smoke check.

## Phase status

| Area | Status | Evidence |
| --- | --- | --- |
| Backend core (API, conversation engine, inference adapter, SQLite, auth) | Implemented, tested | `backend/tests` — 85 passing |
| Presence state machine + `agent.state` events + WS snapshot | Implemented, tested | unit + integration tests |
| Island UI (all surfaces) | Implemented, tested in jsdom | `desktop` vitest suite — 82 passing |
| Native Tauri shell (transparent island window, tray, shortcut, autostart, managed core) | Implemented; compiles | `cargo build` + release/installer build (see below) |
| Frozen core sidecar (`sora-core.exe`) | Built and smoke-tested | health 200, 401 without token, conversation create |
| Windows release shell (`SORA.exe`) | Built and runtime smoke-tested | bundled sidecar spawns, webview boots, crash recovery, graceful shutdown |
| Windows installer (`SORA_Setup.exe`) | Built, silent-install and uninstall tested; data preserved | see “Installer verification” |
| Real Ollama model contract gate | **Passed** (2026-12-31) | `scripts\real-model-gate.py` — see verification log |
| Voice capture / wake word / playback | **Not implemented** | Phase 2+ |
| Task engine, approvals, execution, verification | **Not implemented** | task requests return the honest template reply |
| Memory, dynamic skills | **Not implemented** | Phase 3+ |
| In-app first-run model setup / download UI | **Not implemented** | docs only |

## Backend (`backend/src/sora`)

- `api/` — FastAPI app, bearer auth (`SORA_API_TOKEN`), REST routes
  (`/health`, `/system/info`, `/conversations`, `/conversations/{id}`,
  `/conversations/{id}/messages`, `/presence`, `/presence/activate`,
  `/presence/dismiss`), WebSocket `/api/v1/events` with replay `since`,
  `agent.state` snapshot frame when the auth frame sets `presence: true`.
- `conversation/` — `TurnService`; strict-JSON route decision
  (`converse` / `task`), streaming reply deltas, terminal failure events.
- `inference/` — Ollama HTTP adapter, model availability probes, structured
  JSON repair.
- `persistence/` — SQLite WAL, versioned SQL migrations bundled as package
  data (`importlib.resources`).
- `presence/` — deterministic 9-state machine; owned by the core, persisted
  as `agent.state` events, exposes activate/dismiss, auto-settles completed
  and error after a dwell. Busy states (`listening`, `thinking`, `speaking`,
  `executing`, `approval_required`) ignore activate/dismiss.
- `engines/` — skeletons/interfaces only; no side effects can be executed.

### Island states: produced now vs contract-only

| State | Produced by Phase 1 core? | Surface |
| --- | --- | --- |
| `dormant` | Yes | hidden |
| `activated` | Yes (`POST /presence/activate`, hotkey/tray) | expanded conversation |
| `thinking` | Yes (turn begins) | conversation panel, processing indicator |
| `speaking` | Yes (turn is streaming) | conversation panel, text stream + ambient waveform strip (explicitly labelled: voice playback not enabled) |
| `completed` | Yes (turn finished) | success pill; click re-activates |
| `error` | Yes (turn failed) | error panel with message, code, recovery hint, Open conversation / Dismiss |
| `listening` | **No** — voice worker absent | `ListeningPill` (waveform + mic indicator), tested against the event contract only |
| `executing` | **No** — task engine absent | `TaskExecutionPanel` (objective, skill, steps, real progress), contract-only |
| `approval_required` | **No** — no approval endpoint | `ApprovalPanel`; buttons rendered but disabled with an honest note, contract-only |

The UI never invents these states: they only render when a matching
`agent.state` event arrives through the event socket.

## Desktop UI (`desktop/src`)

- `App.tsx` — island-first root: boot (health + system info + session +
  replayable event stream asking for a presence snapshot), presence adoption,
  activation/dismissal, hotkey/Escape/tray intents, managed-core readiness
  wait, automatic window sizing.
- `components/island/` — `DynamicIsland` shell, `SoraMark`, `Waveform`,
  `CompactPill` (completed), `ListeningPill`, `ConversationPanel`,
  `TaskPanel`, `ApprovalPanel`, `ErrorPanel`.
- `components/` — `Transcript`, `Composer`, `ModeSelector`, `Sidebar`
  (sessions popover inside the conversation panel), `ConnectionPill`, `Icons`.
- `lib/island.ts` — presentation mapping, event/REST presence parsing, task
  and approval detail validation, error parsing and recovery hints.
- `lib/desktop.ts` — Tauri runtime detection, global shortcut registration,
  tray action listener, window focus/drag, anchor-aware auto-resize
  controller, autostart helpers. All are safe no-ops in a plain browser.
- `lib/audioLevels.ts` — Web Audio band normalisation + `useAudioLevels`.
  Waveforms use live levels only when a real `MediaStream` exists; otherwise
  they are animated ambient bars marked `data-audio="ambient"`.
- `styles.css` — near-black translucent glass, fully rounded compact pills,
  rounded-rectangle expanded panels, cyan/blue accent, reduced-motion support,
  transparent native background, browser-preview backdrop.
  Viewport-based clamping applies **only** in browser preview; the native
  island sizes to its content so the window can follow it.

## Native shell (`desktop/src-tauri`)

- Window: 420×116 initial, transparent, undecorated, always-on-top,
  skip-taskbar, no shadow, non-resizable, created hidden and shown after the
  first position/resize. Anchor defaults to top-centre of the primary monitor,
  is draggable via header regions, persisted in `localStorage` and validated
  against all connected monitors on restore.
- Global shortcut: `CommandOrControl+Shift+Space` via
  `tauri-plugin-global-shortcut`.
- Autostart: `tauri-plugin-autostart`; toggled from the tray check item
  (“Start with Windows”).
- Tray: icon + menu (Wake SORA, Hide SORA, Start with Windows, Quit); left
  click wakes/focuses. Menu actions emit `sora://tray` to the UI, which maps
  them onto the core’s activate/dismiss rules.
- Managed core (`src/backend.rs`): picks a free localhost port, generates a
  two-UUID bearer token per launch, spawns the core with the token passed by
  environment only, redirects stdout/stderr to
  `%LOCALAPPDATA%\SORA\logs\core.log`, restarts it if it exits unexpectedly,
  and kills the whole process tree (`taskkill /T`) on exit.
  - Dev: `backend\.venv\Scripts\python.exe -m sora`.
  - Release: bundled `backend\sora-core.exe` next to `SORA.exe` or in the
    resource directory.
  - External core can still be adopted via `SORA_API_BASE` + `SORA_API_TOKEN`.
- Capabilities: explicit window, event, global-shortcut and autostart
  permissions only.

## Verification log

- Backend: `.venv\Scripts\python.exe -m pytest -q` → **85 passed**.
- Real-model gate (`scripts\real-model-gate.py`, frozen `sora-core.exe` against
  real Ollama 0.40.26 + `qwen3.5:4b`): **PASS** — core healthy in 1.6 s;
  converse turn 5.7 s → route `converse`, reply “Two plus two equals four.”;
  task turn 2.1 s → route `task` and the honest
  `TASK_NOT_AVAILABLE_TEMPLATE` reply reflecting the objective; 4 messages
  persisted identically across a core restart.
- Thinking mode: Qwen3.5 is a thinking model. With Ollama's default (thinking
  on) a trivial chat generated ~225–238 tokens and a short plan ~2,200
  reasoning tokens, taking 29 s and 61–225 s. `OllamaProvider` now sends
  `"think": false` by default (`SORA_MODEL_THINKING=true` re-enables it) for
  both streaming replies and structured generation; two new tests assert the
  payload. Warm `qwen3.5:4b` chat reply after the change: 0.24 s.
- Local model benchmark (`scripts\benchmark-models.py`, 8K context, thinking
  off, 6 GB laptop GPU, ~5.4 GB free VRAM with desktop running):
  `qwen3.5:4b` — 3.38 GB loaded, 100% in VRAM, 37–40 tok/s, ~2.5 s for a
  small JSON plan; `qwen3.5:9b` with Ollama's default placement — 6.45 GB
  loaded, 3.52 GB (55%) in VRAM + rest in RAM, 11–13 tok/s, ~9.5 s for the
  same plan. Cold model load adds ~4 s (4B) / ~8 s (9B). Both returned valid
  JSON; which model SORA uses is set by `SORA_MODEL`.
- 9B GPU placement tuning (same prompt, 8K context, `num_gpu` = layers of 33;
  free VRAM from `nvidia-smi` with ~530 MiB used by the desktop; “GPU used”
  is the remaining ~6 GB minus desktop):
  `num_gpu=0` → 0 GPU (pure CPU/RAM), 7.1 tok/s, ~5468 MiB free;
  `num_gpu=6` → 1.73 GB model VRAM, 7.2 tok/s, ~3721 MiB free;
  `num_gpu=10` → 2.28 GB, 8.1 tok/s, ~3197 MiB free;
  `num_gpu=14` → 2.83 GB, 9.7 tok/s, ~2675 MiB free;
  `num_gpu=16` → 3.10 GB, 10.3 tok/s, **~2415 MiB free**;
  `num_gpu=18` → 3.39 GB, 11.4 tok/s, ~2139 MiB free;
  `num_gpu=20` → 3.64 GB, 13.1 tok/s, ~1899 MiB free;
  `num_gpu=22` → 3.94 GB, 14.6 tok/s, ~1615 MiB free;
  `num_gpu=24` → 4.21 GB, 15.9 tok/s, ~1353 MiB free;
  `num_gpu=28` → 4.74 GB, 14.4–14.5 tok/s, ~830 MiB free;
  `num_gpu=30` → 5.04 GB (79%), 16.4–16.6 tok/s, ~550 MiB free;
  `num_gpu=32` → 5.33 GB (84%), 19.4 tok/s, ~270 MiB free;
  `num_gpu=33` (all) → 5.77 GB (100%), 21.6 tok/s, ~60 MiB free.
  Exposed as `SORA_MODEL_NUM_GPU` / `SORA_MODEL_NUM_CTX` (unset = Ollama’s
  own placement). `SORA_MODEL_NUM_GPU=16` is the recommended modest-GPU
  setting: ~10 tok/s, Ollama uses roughly half the GPU (~3 GB including
  CUDA overhead) and ~2.4 GB stays free. `SORA_MODEL_NUM_GPU=22` keeps
  ~1.6 GB free at ~14.6 tok/s; `num_gpu=0` runs the 9B entirely on CPU/RAM
  at ~7 tok/s with no GPU use at all. For reference, `qwen3.5:4b` fully on
  GPU (Ollama default, 8K context) leaves ~1491 MiB free in `nvidia-smi`
  and runs at 37–40 tok/s.
  Resident memory per loaded model (8K context, measured after load; system
  RAM delta, not virtual commit): `qwen3.5:9b` at `num_gpu=16` uses ~4.6 GB
  RAM and ~2.4 GB VRAM stays free; at `num_gpu=22` ~3.7 GB RAM and ~1.6 GB
  VRAM stays free; at `num_gpu=0` (CPU only) ~7.0 GB RAM and no GPU use;
  `qwen3.5:4b` fully on GPU uses ~1.2 GB RAM and leaves ~1.5 GB VRAM free.
  Full RAM/VRAM sweep (warm speed, system-RAM delta, nvidia-smi): `num_gpu=14`
  → 10.3 tok/s, 4.84 GB RAM, ~2675 MiB VRAM free; `num_gpu=18` → 12.3 tok/s,
  4.28 GB RAM, ~2139 MiB free; `num_gpu=20` → 13.1 tok/s, 4.03 GB RAM,
  ~1899 MiB free; `num_gpu=22` → 14.3–14.6 tok/s, 3.74 GB RAM, ~1615 MiB
  free; `num_gpu=24` → 15.9 tok/s, 3.47 GB RAM, ~1353 MiB free.
  For a 6–8 GB system-RAM budget plus a ≥1.5 GB VRAM reserve for the voice
  worker: `num_gpu=22` is the speed-favouring pick (within both limits);
  `num_gpu=20` gives extra VRAM headroom (~1.9 GB free) for ~1.2 tok/s less;
  `num_gpu=16` (10.3 tok/s, 4.6 GB RAM, 2.4 GB VRAM free) is the
  headroom-favouring pick. `num_gpu=0` needs ~7.0 GB RAM and fits an 8 GB
  budget only, not 6 GB. RAM and VRAM use will grow with longer context and
  when other apps are open.
  With `SORA_MODEL=qwen3.5:9b`, `SORA_MODEL_NUM_GPU=32`,
  `SORA_MODEL_NUM_CTX=8192`, the real-model gate passes on the frozen core:
  converse turn 6.6 s, task turn 2.5 s, history persists across restart.
  With `SORA_MODEL_NUM_GPU=22` it passes (converse 8.1 s, task 5.1 s) and
  with `SORA_MODEL_NUM_GPU=16` it passes too (converse 9.6 s, task 6.6 s).
  Desktop apps also consume VRAM and RAM, so step `num_gpu` down when a
  browser or game is open. Voice worker memory is not measured yet (the
  voice stack is Phase V0 and not installed).
- Frontend: `npm run typecheck` clean; `npm test` → **10 files / 82 tests
  passed**; `npm run build` succeeds (offline bundle; no CDN/external assets).
- Rust: debug `cargo build` and release `tauri build` succeed; the release
  build produces `SORA.exe` (9.1 MB) and `SORA_0.1.0_x64-setup.exe`
  (20.5 MiB) with the sidecar at `backend\sora-core.exe`.
- Frozen core: `sora-core.exe` (18.6 MB) started against a temp data folder
  and stub Ollama URL; `/health` returned 200 in ~4 s (migrations ran from
  bundled package data), `/presence` returned `dormant` with bearer token,
  unauthenticated `/presence` returned 401, `POST /conversations` succeeded.
- Native runtime smoke, release `SORA.exe` (no external backend, `SORA_PORT`
  fixed to the test port, fresh bundled sidecar):
  - startup: shell + frozen sidecar healthy after 5.1 s; model report honest
    (“Ollama is not reachable at http://127.0.0.1:11434”);
  - the real webview booted against the spawned core (core log shows
    `GET /api/v1/system/info`, `POST /api/v1/conversations`, and an open
    `/api/v1/events` WebSocket);
  - crash recovery: killing the whole sidecar process tree was detected and a
    replacement sidecar was serving `/health` again after 4.5 s; the
    supervisor logged the restart;
  - graceful exit (`taskkill /PID` → WM_CLOSE): shell exited 0, sidecar tree
    was terminated, nothing was left listening.
  - note: the earlier “urllib timeout” in the test harness was a harness
    timing artefact — `/health` takes ~3.7 s when Ollama is not running
    because Windows loopback connection refusal is slow; the timeout was
    raised to 12 s and every check above passed.
- Installer verification (silent `/S` install, then `uninstall.exe /S`):
  - exit code 0; installed `SORA.exe`, `backend\…\sora-core.exe` and
    `uninstall.exe` into `%LOCALAPPDATA%\SORA` and registered the
    per-user uninstaller;
  - launching the installed `SORA.exe` served `/health` after 5.1 s, started
    the installed sidecar, booted the webview and exited cleanly (code 0, no
    leftover processes);
  - uninstaller exit code 0; removed the app files and the registry entry
    and left `sora.db` and `logs\` intact (user data is not deleted).
  - `dist\` contains `SORA.exe`, `SORA_Setup.exe` and
    `backend\sora-core.exe` (portable layout).

## Known gaps / not verified

- Only one model role exists (`SORA_MODEL`); separate decision / chat /
  planner models (e.g. 4B fast lane + 9B heavy lane) are not implemented yet.
- The real-model gate covers one short converse turn and one honest task
  reply; broader prompt quality and long conversations are not yet evaluated.
- No live voice worker, microphone capture, wake word or audio playback.
- No task planning, skill execution, permission gating, verification passes
  or approval decision endpoint.
- The in-app model download/setup flow with storage-size disclosure is not
  implemented. The UI reports a missing model and re-checks health.
- Windows 10 and multi-monitor / mixed-DPI hardware were not available for
  physical testing; anchor validation is covered by code paths and tests of
  pure helpers only.
- The installer is not code-signed (SmartScreen will warn on other machines).
- Installed app files and user data share `%LOCALAPPDATA%\SORA` (Tauri's
  per-user install location). Uninstall was verified to keep `sora.db` and
  `logs\`, but a dedicated data subfolder would be cleaner.
- `/health` takes ~3.7 s when Ollama is not running (Windows loopback refusal
  latency); startup tolerates this, and an installed Ollama answers quickly.
- Native window drag, tray menu clicks, global hotkey and Windows autostart
  registration compile and are wired but were not exercised by an automated
  UI driver (no UI-automation harness on this machine).
