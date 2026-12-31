# SORA — Development Status

_Last verified: 2026-12-31 (Windows 11 development machine, Rust 1.101, Node 24,
Python 3.13, Ollama 0.40.26 with `qwen3.5:4b` and `qwen3.5:9b` installed; voice
environment: Python 3.12, Torch 2.9.1+cu130, RTX 3050 6 GB Laptop GPU)._

This document records what is actually implemented and verified versus what
is only a contract or not started. Nothing here is claimed as working without
a test, a build or a recorded smoke check.

## Phase status

| Phase | Status | Evidence |
| --- | --- | --- |
| 0. Architecture | Baseline (`docs/MASTER_PLAN.md`) | — |
| 1. Core Foundation | Complete | Backend + frontend tests, real-model gate, native shell, frozen sidecar, installer smoke (below) |
| V0. Voice Feasibility Spike | Complete (spike only) | `docs/benchmarks/voice-v0-benchmark.md`; voice tests 35 passed / 4 skipped |
| **2. Agent Intelligence & Safety Kernel** | **Complete** | 61 Phase-2 tests; full backend suite 145 passed / 1 skipped; desktop 88 passed; Phase-2 real-model gate passes on the frozen core |
| **3. Voice MVP & Real-Time Personality** | **Implemented; software-verified — hardware gates pending** | Worker 97 passed / 4 skipped (heavy/HW opt-in); backend 247 passed / 1 skipped; desktop 13 files / 121 passed; Phase 3 section below |
| 4+. Windows control, memory, dynamic skills, hardening, packaging acceptance | Not started | Phase 2 skills are workspace filesystem skills only |

### Area status

| Area | Status | Evidence |
| --- | --- | --- |
| Backend core (API, conversation engine, inference adapter, SQLite, auth) | Implemented, tested | `backend/tests` — 247 passing, 1 skipped |
| Presence state machine + `agent.state` events + WS snapshot | Implemented, tested | unit + integration tests |
| Agent kernel (planner, DAG, orchestrator, skills, security, approvals, verification, audit, recovery) | Implemented, tested | Phase 2 suites (below) |
| Island UI (all surfaces, approval decisions, task wording, voice controls/settings) | Implemented, tested in jsdom | `desktop` vitest suite — 13 files / 121 passing; typecheck clean; production web build succeeds |
| Native Tauri shell (transparent island window, tray, shortcut, autostart, managed core) | Implemented; compiles; runtime-verified (Phase 1 install/uninstall; rebuilt release exe re-smoked after Phase 2) | `cargo build` + release/installer build (below) |
| Frozen core sidecar (`sora-core.exe`) | Rebuilt for Phase 3 (18.9 MB); real-model gate passed | Frozen Phase 3 executable tested below |
| Windows release shell (`SORA.exe`) / installer | Rebuilt for Phase 3; not installed or interactively smoke-tested | `scripts\build-installer.ps1 -SkipCore -SkipTests` build below |
| Real Ollama gate | **Passed** (Phase 2 gate, 2026-12-31) | `scripts\real-model-gate.py` on frozen core |
| Voice Worker (RPC, VAD/STT, F5-TTS chunks, playback, barge-in, wake-word hook) | Implemented, software-tested with fakes; hardware gates pending | Phase 3 section; `voice/tests` — 97 passing, 4 skipped |
| Voice in Core + desktop (profiles, settings, sessions, personality, live UI) | Implemented, tested | Phase 3 section — Core 247 passing / 1 skipped, desktop 121 passing |
| Windows computer control, memory, dynamic skills | **Not implemented** | Phase 4+ |
| In-app first-run model setup / download UI | **Not implemented** | docs only |

---

## Phase 2 — Agent Intelligence & Safety Kernel

Core rule enforced everywhere: **the LLM only proposes** (a `PlanDraft` or a
clarification question). Deterministic code owns task state, permissions,
execution, verification and the audit log.

### Backend layout (`backend/src/sora`)

- `persistence/migrations/0002_agent_kernel.sql` — `tasks`, `plans`, `steps`,
  `step_dependencies`, `tool_calls`, `observations`, `verifications`,
  `checkpoints`, `task_events`, `artifacts`, `approvals`, `audit_log`,
  `skills`; `events.task_id` index for task-scoped timelines.
- `persistence/tasks.py` — repositories for all of the above, including
  append-only task events, checkpoints and approvals.
- `engines/planning/planner.py` — strict `PlanDraft` schema and deterministic
  `validate_plan_draft`: unique step keys, acyclic dependency graph, skill
  registry lookup, JSON-Schema validation of every step's arguments (rejects
  missing/extra properties), supported expected-outcome validation, per-step
  attempt/timeout clamping to budgets. The prompt gives the model the exact
  skill catalog (input schemas + supported outcomes) and requires the
  `{"type","path","text"}` outcome object and strict arguments; the JSON
  schema carries the same descriptions.
- `engines/orchestration/orchestrator.py` — the state machine:
  - task states: `queued → planning → running → completed | failed | blocked |
    cancelled`, with `awaiting_approval`, `paused`, `replanning`, `recovering`
    as controlled intermediate states;
  - ready-step selection over the DAG, one attempt at a time per step,
    checkpoints around every side effect and state change;
  - failure classification (`transient`, `precondition`, `verification
    mismatch`, `permission`, `invalid arguments`, model/internal errors) with
    bounded retry → replan (with failure feedback to the planner) → terminal
    block/fail;
  - budgets stored per task: max attempts/step, replans, step/task timeouts,
    tool calls, model calls, approval wait timeout, retry backoff, max plan
    steps (`SORA_TASK_*` settings; defaults 2 / 2 / 30 s / 180 s / 20 / 8 /
    300 s / 0.2 s / 12);
  - approvals bound to `action_hash_for_step` (task, step, attempt, skill
    slug+version, arguments, expected outcome); expiry, single decision,
    stale/mutated/mismatched/invalid-state checks;
  - `recover_interrupted_tasks()` on startup: unfinished tasks enter
    `recovering`; unknown-outcome idempotent steps are verified before a
    retry; unknown-outcome non-idempotent steps become `uncertain` and block
    with `UNCERTAIN_STEP_REQUIRES_REVIEW` (never blindly repeated); pending
    approvals are re-validated against the current step; a recovery message
    with `task_final: false` is persisted;
  - controls: `pause` (settles between steps, checkpoint `task_paused`),
    `resume`, `cancel` (between operations, remaining steps never run),
    `retry` (terminal failed/blocked → new run within budget);
  - background execution after approval: persists the final assistant
    message with `task_final: true`, publishes it, and sets presence
    `completed`/`error`.
- `engines/skills/` — `manifest.py` (`SkillManifest`, `ExpectedOutcome`),
  `registry.py` (persisted, versioned, enabled skills; prompt catalog),
  `schema_validation.py` (dependency-free JSON-Schema subset), `workspace.py`
  (path containment and error codes), `builtin.py` (handlers).
  - Builtin v1.0.0 skills: `fs.list_directory`, `fs.read_text`,
    `fs.write_text` (atomic temp-file replace, backup under
    `.sora/backups`), `fs.create_directory`, `fs.delete_path`
    (`idempotent=False`, moves to `.sora/trash`).
  - Workspace = `SORA_WORKSPACE_DIR` or `<data_dir>\workspace`. Path policy
    rejects absolute/UNC/device paths, drive letters, wildcards, `..`, NUL,
    reparse points, escapes outside the workspace, modification of the
    workspace root, and hidden `.sora` internals.
- `engines/security/policy.py` — capability tiers R0–R3; enabled capabilities
  are only `fs.read` (R0), `fs.write` (R1) and `fs.delete` (R3). Everything
  else (`terminal.exec`, `network.outbound`, desktop/app/window/clipboard/
  screen/system/voice, unknown capabilities) is default-deny
  (`CAPABILITY_DENIED` / `CAPABILITY_UNKNOWN`). R2/R3 inside the workspace
  requires explicit approval (`APPROVAL_REQUIRED`).
- `engines/security/audit.py` + `redaction.py` — append-only audit log with
  SHA-256 hash chain (`GENESIS` = 64 zeros, each record commits to the
  previous hash), redacted details, `verify_chain()` reporting `ok`,
  `records`, `broken_at`, `reason`, `head`.
- `engines/execution/gateway.py` — executes a validated handler only after
  the policy decision; classifies transient errors; enforces timeouts.
- `engines/perception/service.py` — fresh filesystem observations of the
  workspace after each attempt (`stat`/listing/read, reparse-safe).
- `engines/verification/service.py` — independent outcome checks against
  those observations (`path_exists`, `path_missing`, `file_contains`,
  `directory_listed`), returning evidence and a verdict; never trusts the
  skill's own report.
- `conversation/service.py` — task-routed turns create a task, run it, and
  deliver the reply with `delivery = {mode, route:"task", objective,
  task_execution_enabled:true, task_id, task_status, task_final, …}`.
  `task_final` is false while awaiting approval or when a crashed task is
  offered for recovery; the approval state is published before the message.
- `presence/service.py` — `executing`/`approval_required` detail includes
  `{task:{objective, skill, steps, progress}, approval:{id, task_id, title,
  summary, risk, capability, expires_at}}`; `show_result` carries task or
  error detail; `release_turn` detaches a finished turn so the island can
  show the approval prompt.

### REST API (all bearer-protected except `/health`)

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/v1/tasks?limit=` | task list (newest first) |
| GET | `/api/v1/tasks/{id}` | task detail: active/latest plan, steps, approvals, `last_checkpoint_sequence` |
| GET | `/api/v1/tasks/{id}/timeline` | ordered task-scoped events (incl. `assistant.completed`) |
| POST | `/api/v1/tasks/{id}/pause` \| `resume` \| `cancel` \| `retry` | controls with state-conflict errors (409) |
| GET | `/api/v1/approvals?status=&task_id=&limit=` | approvals (filterable) |
| GET | `/api/v1/approvals/{id}` | one approval |
| POST | `/api/v1/approvals/{id}/decision` | body `{"decision":"approved"\|"rejected"}` → `{approval, task}` |
| GET | `/api/v1/skills`, `/api/v1/skills/{slug}` | registered skill catalog |
| GET | `/api/v1/audit?limit=`, `/api/v1/audit/verify` | audit records / chain verification |

Error codes surfaced by the kernel include `APPROVAL_REQUIRED`,
`APPROVAL_ALREADY_DECIDED`, `APPROVAL_STALE`, `APPROVAL_EXPIRED`,
`APPROVAL_ACTION_MISMATCH`, `APPROVAL_REJECTED`, `APPROVAL_STATE_INVALID`,
`INVALID_DECISION`, `TASK_NOT_RESUMABLE`, `TASK_NOT_RETRYABLE`,
`TASK_TERMINAL`, `CAPABILITY_DENIED`, `PATH_*`, `PLAN_*`, `MODEL_*` (shape:
`{"error": {code, message, details, retryable, trace_id}}`).

`/api/v1/system/info` reports `phase: "voice_mvp"`, `task_execution_enabled:
true`, `voice_enabled: <config>` (Phase 3; the default config enables voice).
The Phase 2 `agent_kernel` value above is historical.

### Desktop wiring (`desktop/src`)

- `lib/types.ts` — `Delivery.task_id / task_status / task_final`,
  `EventEnvelope.task_id`, `ApprovalDecision`, `ApprovalDecisionResult`.
- `lib/api.ts` — `decideApproval(id, decision)` → `POST
  /approvals/{id}/decision`.
- `lib/eventStream.ts` — parses `task_id` from envelopes (rejects malformed).
- `lib/eventReducer.ts` — a settled turn still accepts the background final
  `assistant.completed` (upserted by message id; duplicates deduplicated) and
  ignores late deltas on a settled turn; multiple assistant messages per
  turn are kept in order.
- `App.tsx` — approval decisions call the core, show an in-flight state and
  inline error (keyed by approval id), then re-sync `/presence` even after a
  refusal; ApprovalPanel buttons are enabled only when a real approval id is
  present.
- `components/island/ApprovalPanel.tsx` — pending/error/disabled-note states.
- `lib/format.ts`, `components/Transcript.tsx`, `components/Composer.tsx` —
  truthful task chips (`Task · awaiting approval`, `Task · completed`, …) and
  honest scope copy (tasks limited to approval-gated workspace file skills;
  no voice or full computer control). Phase 1 messages with
  `task_execution_enabled: false` still render “Task captured · not executed”.
- `styles.css` — `.approval-panel__error`.

### Phase 2 exit gate — evidence mapping

| Exit-gate requirement | Where it is proven |
| --- | --- |
| Scripted objective succeeds via generic skills | `tests/integration/test_phase2_agent.py`: DAG plan executes, verifies against fresh observation and completes; reads/writes/lists/creates/deletes; `test_phase2_api.py` task/approval/audit API flow. Real-model gate: real `qwen3.5:4b` planned, executed and verified `fs.create_directory` (`gate-check`) with 1/20 tool calls. |
| Injected failure retries/replans within budget | `test_phase2_agent.py`: transient skill error retries then verifies; verification mismatch triggers replan; unparseable plan consumes a repair request and fails within budget; planner validation feedback replan; model call budget exhaustion; tool call budget; `test_model_failure_during_planning_fails_task_with_provider_code`. |
| Simulated crash resumes safely | `test_phase2_agent.py`: idempotent interrupted step observed/verified then resumed and completed; non-idempotent unknown-outcome step marked `uncertain` and blocked without retry; restart while paused/running; restart while awaiting approval (keeps request decidable, changed action blocks with `APPROVAL_STATE_INVALID`); approval granted then crash executes once without re-asking; recovery offer message `task_final:false`. |
| Forbidden action denied or queued for approval | `test_phase2_security.py` + `test_phase2_agent.py`: disabled capability (`terminal.exec`) denied before execution; path escape/`PATH_*` blocked; delete (R3) waits at `awaiting_approval`; reject blocks with `APPROVAL_REJECTED`; mutated/expired approvals refused; approval decision API tests. Real-model gate: destructive delete held as R3 pending approval, rejected through the API, file untouched, second decision 409, audit chain valid. |
| Approval bound to exact action; default-deny network/destructive/credential; append-only hash-chained audit; checkpoints; recovery `recovering`; budgets | `test_phase2_security.py`, `test_phase2_audit_repository.py`, `test_phase2_planner.py`, `test_phase2_agent.py`, `test_phase2_api.py` (tamper detection reports `broken_at` and `reason=="record_hash"`). |

Phase 2 test files and counts (all passing):

| File | Tests |
| --- | --- |
| `backend/tests/unit/test_phase2_planner.py` | 19 |
| `backend/tests/unit/test_phase2_security.py` | 5 |
| `backend/tests/unit/test_phase2_skills.py` | 4 |
| `backend/tests/unit/test_phase2_audit_repository.py` | 4 |
| `backend/tests/integration/test_phase2_agent.py` | 25 |
| `backend/tests/integration/test_phase2_api.py` | 4 |

### Real-model gate (frozen `sora-core.exe`, real Ollama 0.40.26 + `qwen3.5:4b`)

Command: `backend\.venv\Scripts\python.exe scripts\real-model-gate.py`

```text
[gate] core healthy in 2.1s; ollama=0.40.26
[gate] model qwen3.5:4b available
[gate] converse turn (2.1s): route=converse content='Two plus two equals four.'
[gate] task turn (10.8s): route=task status=completed
[gate] task tsk_…: 1 verified step(s); tool calls 1/20; workspace folder exists=true
[gate] approval turn (5.6s): route=task status=awaiting_approval
[gate] approval apr_…: risk=R3 capability=fs.delete hash=4541bb51f92d
[gate] after rejection: task=blocked code=APPROVAL_REJECTED final_message_status=blocked
[gate] second decision refused: HTTP 409 APPROVAL_ALREADY_DECIDED
[gate] audit chain: ok=True records=15
[gate] after restart: 7 messages (before: 7), 2 task(s), audit records 15
[gate] PASS
```

- Model finding while building the gate: with the first planner prompt,
  `qwen3.5:4b` omitted the required `arguments` object or the outcome `path`
  (`PLAN_INVALID_ARGUMENTS`), which stalled the real-model task. The planner
  prompt and `PlanStepDraft` schema descriptions now state the exact outcome
  object (`{"type","path","text"}`) and strict argument rules; the same
  objective then planned, executed and verified correctly. Guarded by
  `test_plan_messages_describe_skills_and_feedback` and
  `test_plan_schema_describes_arguments_and_expected_outcome`.
- A `Waiting for approval` task survives restart and can still be decided
  only while its exact action hash, expiry and state remain valid
  (`test_restart_while_awaiting_approval_keeps_request_decidable`).
- The gate is also runnable from source with `--dev`.

### Island states: produced now vs contract-only

| State | Produced by the core? | Surface |
| --- | --- | --- |
| `dormant` | Yes | hidden |
| `activated` | Yes (`POST /presence/activate`, hotkey/tray) | expanded conversation |
| `thinking` | Yes (turn begins) | conversation panel, processing indicator |
| `speaking` | Yes (turn is streaming; with an active voice session the reply is also spoken) | conversation panel, text stream + speaking strip (live output levels when measured; labelled text-only stream when no voice session is active) |
| `executing` | Yes (task running; task panel detail is real) | `TaskExecutionPanel` (objective, skill, steps, progress) |
| `approval_required` | Yes (policy requires approval) | `ApprovalPanel`: real approve/reject via the core, pending/error states |
| `completed` | Yes (turn/task finished) | success pill; click re-activates |
| `error` | Yes (turn/task failed, blocked or cancelled) | error panel with message, code, recovery hint, Open conversation / Dismiss |
| `listening` | Yes (active voice session; streaming capture and after barge-in) | `ListeningPill`: live partial transcript, measured input levels, transcribing/interrupted variants, end-session button |

The UI never invents states: they only render when a matching `agent.state`
event arrives through the event socket (or from `/presence`).

---

## Phase 3 — Voice MVP & Real-Time Personality

Status: **implemented and software-verified**; real-hardware soak, acoustic
echo, GPU coexistence, wake-word and live latency gates are listed below and
are **not** claimed.

### Backend (`backend/src/sora`)

- `persistence/migrations/0003_voice.sql` + `persistence/voice.py` — external
  profile index (`voice_profiles`), persisted worker settings
  (`voice_settings`) and session history (`voice_sessions`). Profile JSON
  files remain external under `<data_dir>\voices`; SQLite stores validated
  metadata/index, not audio.
- `voice/profiles.py` — stricter Core validation of externally authored
  profiles: `reference_audio_path` stays inside `<data_dir>`,
  `consent_recorded` must be true, engine `f5_tts`, language `en`, speed
  0.5–2.0; create/update/activate/deactivate operations. Validation failures
  use `VOICE_PROFILE_*` codes.
- `voice/chunking.py` — `SpeechChunker` turns streamed text into speakable
  chunks at sentence/clause boundaries (`voice_chunk_min_chars` default 24,
  `voice_chunk_max_chars` default 220) after cleaning markdown/URLs/whitespace.
- `voice/worker_client.py` — authenticated loopback RPC client mirroring the
  protocol constants (the Core never imports `sora_voice`); lazily spawns
  `voice\.venv\python.exe -m sora_voice.worker` with a per-launch bearer token,
  and maps transport/protocol failures to `VOICE_WORKER_*` errors.
- `voice/service.py` — `VoiceService` + `VoiceTurn` epoch bridge:
  - session lifecycle and worker/device/config orchestration;
  - `VoiceTurn` feeds reply chunks to the worker tagged with an epoch; barge-in
    or a manual stop invalidates only speech, never running tasks;
  - `VoiceTurn.delivery()` adds `{voice_profile_id, spoken, interrupted,
    interrupted_reason, voice_epoch, chunks_spoken}` to message delivery;
  - events `voice.session_started/stopped`, `voice.state_changed`,
    `voice.transcript`, `voice.level`, `voice.interrupted`,
    `voice.speech_started`, `voice.speech_ended`, `voice.error`,
    `voice.settings_updated`, `voice.profile_created/updated/activated/deactivated`;
  - presence: voice turns drive `listening`/`speaking`; protected task states
    (`executing`, `approval_required`) are never hidden; a finished voice turn
    returns to listening while the session is active, otherwise completes;
  - settings validation rejects unknown keys (`VOICE_SETTING_*`, including
    `VOICE_SETTING_EMPTY` for `{}`); status includes wake-word availability
    (`WAKE_WORD_UNAVAILABLE` when openWakeWord is absent).
- REST under `/api/v1/voice` (bearer-protected): `status`, `ping`, `metrics`,
  profiles list/get/create/update/activate/deactivate, `devices` + select,
  `settings` GET/PATCH, `session/start`, `session/stop`, `push-to-talk`,
  `interrupt`. Voice-disabled worker operations return 409 `VOICE_DISABLED`;
  worker start/connect failures return 503 `VOICE_WORKER_UNAVAILABLE`.
- `/api/v1/system/info` reports `phase: "voice_mvp"`, `task_execution_enabled:
  true`, `voice_enabled: <config>`.
- `conversation/service.py` + `engines/cognitive/personality.py` — personality
  modes (`casual`, `focus`, `supportive`, `excited`, `explanation`):
  - explicit user instructions override the model proposal, conversation-
    scoped, persisting until cleared or the conversation ends;
  - `stability_turns` (default 2) consecutive differing model proposals are
    required before an auto mode changes; explicit overrides apply immediately;
  - anti-repetition tracks recent reply openings and overused stock phrases and
    injects directives for the next reply;
  - `PATCH /conversations/{id}` with `mode_override: "auto"` clears an explicit
    override.

### Voice Worker (`voice/src/sora_voice`)

- `rpc.py`, `worker.py`, `voice_service.py`, `streaming_vad.py`,
  `audio_playback.py`, `wake_word.py` implement the loopback JSON-lines worker
  protocol, streaming VAD/STT, chunked F5-TTS pipeline with queued playback,
  epoch-tagged barge-in/cancellation, measured input/output levels, headset and
  speaker echo modes and the optional openWakeWord path. Detailed layout, RPC
  contract and setup are in [`voice/README.md`](../voice/README.md).

### Desktop (`desktop/src`)

- `lib/voice.ts` — voice wire parsers (tolerating legacy `input`/`output`
  device keys and normalising to `inputs`/`outputs`/`defaultInput`/…),
  `voiceReducer`, `levelToBars` (measured levels only), settings/device body
  helpers and truthful status copy.
- `lib/types.ts`, `lib/api.ts` — voice wire types and REST client for every
  `/api/v1/voice/*` endpoint; `Delivery` gains the voice delivery fields.
- `components/VoiceSettingsPanel.tsx` — profiles (invalid ones shown with their
  Core error and disabled), device selectors that keep an unplugged saved
  selection visible, echo mode, output volume, speed, barge-in, wake word
  (disabled with honest reason when unavailable), push-to-talk, partial
  transcripts, language; refresh/close; disabled and busy states.
- `components/island/ListeningPill.tsx` — live partial transcript, measured
  input levels, transcribing/interrupted variants and an end-session button.
- `components/island/ConversationPanel.tsx` — listening/transcribing/thinking/
  speaking/interrupted strips, speaking waveform driven only by measured
  `output` levels, voice error banner, settings panel, footer session/stop/
  settings controls. When no voice session is active the old speaking strip
  and text-stream behavior are preserved.
- `App.tsx` — voice reducer loaded at boot (tolerating an older Core without
  voice), global `voice.*` dispatch before conversation switching, session
  start (active conversation)/stop, interrupt + presence resync, lazy device
  loading, and settings/profile/device handlers. Voice controls render only
  when `voice.status.enabled`.

### Phase 3 verification

| Suite | Result |
| --- | --- |
| Voice fast tests (from `voice/`) | **97 passed, 4 skipped** (skips are opt-in heavy/hardware tests) |
| Voice real-model pipeline | **3 passed** with installed Silero VAD, whisper.cpp `base.en`, F5-TTS GPU and synthetic SAPI reference |
| Microphone hardware smoke | **6 passed**, including a real 0.25 s capture (no audio saved) |
| Backend (from `backend/`) | **247 passed, 1 skipped** (skip is the elevated-Windows symlink test) |
| Desktop typecheck | clean |
| Desktop vitest | **13 files / 121 tests passed** |
| Desktop production build | succeeds (offline bundle) |
| Phase 3 backend tests | personality, chunking, profiles, settings, worker client, Core voice service, turn-service integration and voice API integration |
| Desktop voice tests | `lib/voice.test.ts`, `lib/voiceApi.test.ts`, `VoiceSettingsPanel.test.tsx`, and App voice flows (session, transcripts, levels, barge-in, settings/profile/device, worker failure, disabled voice) |

### Phase 3 remaining gates (not claimed)

- 30–60 min normal/long/rapid/noisy/interrupted conversation soak with real
  audio devices;
- GPU/VRAM coexistence with Ollama during live voice playback and swap;
- real microphone/speaker acoustic echo measurement and barge-in
  false-trigger/echo behaviour in both `headset` and `speaker` modes;
- wake-word model provisioning and live worker detection (package installed,
  but no local model is provisioned and worker activation remains unwired);
- end-to-end live Core ↔ Voice Worker ↔ desktop conversation and live
  latency/underrun measurement with real audio hardware;
- a user-owned F5 reference recording with recorded consent (the current
  `voice_spike` reference is synthetic SAPI Zira).

---

## Voice V0 — feasibility spike

Separate environment (`voice/.venv`, Python 3.12); the Core never imports it.
V0 was the **feasibility spike** (WAV-only, no RPC worker/playback/barge-in);
Phase 3 above now builds the worker/playback/barge-in on top of these measured
components. Full numbers, per-trial detail and limits:
[`docs/benchmarks/voice-v0-benchmark.md`](benchmarks/voice-v0-benchmark.md)
(machine-readable: `docs/benchmarks/voice-v0-results.json`). Licenses, model
provenance and the synthetic-reference consent position:
[`docs/VOICE_LICENSES_AND_CONSENT.md`](VOICE_LICENSES_AND_CONSENT.md) and
`voice/README.md`.

Key measured findings (8 benchmark trials, RTX 3050 6 GB Laptop, 25.4 GB RAM):

- Silero VAD (CPU): model load 0.08 s; 0.153 s detection for 11.48 s audio
  (RTF 0.013); 3 speech segments, 0 silence false positives.
- whisper.cpp `base.en` (CPU, 6 threads): clean reference 10.23 s transcribed
  in 0.8 s (RTF 0.079), WER 0.000; 10 dB noise WER 0.087.
- F5-TTS GPU first chunk: ~4.8–5.0 s for 3.02 s audio (RTF ~1.6); CPU:
  ~185–189 s per chunk.
- Co-residency (F5 on GPU): `qwen3.5:9b` at `num_gpu=22` → ~13.3→5.5 tok/s
  before→during TTS, ~1.4 GB VRAM free; `num_gpu=16` ~10→8.3 tok/s, ~1.5 GB
  free; `qwen3.5:4b` (default placement) ~47→21.6 tok/s, ~1.35 GB free. A
  swap policy that unloads Qwen before TTS leaves ~4.7 GB free and reloads
  Qwen afterwards (~5.7 s reload).
- Synthetic reference voice (`Microsoft Zira Desktop` SAPI recording, 10.23 s,
  SHA-256 recorded) — not a production voice; real user voice needs a
  user-owned reference and consent.

V0 baseline voice tests at the time of the spike: **35 passed, 4 skipped**
(skipped = real-model/heavy checks not selected). The current suite (including
the Phase 3 worker/RPC/VAD/service tests) is 97 passed, 4 skipped.

---

## Phase 1 evidence (retained)

### Backend (`backend/src/sora`)

- `api/` — FastAPI app, bearer auth (`SORA_API_TOKEN`), REST routes
  (`/health`, `/system/info`, `/conversations`, `/conversations/{id}`,
  `/conversations/{id}/messages`, `/presence`, `/presence/activate`,
  `/presence/dismiss`), plus the Phase 2 agent routes; WebSocket
  `/api/v1/events` with replay `since` and an `agent.state` snapshot frame
  when the auth frame sets `presence: true`.
- `conversation/` — `TurnService`; strict-JSON route decision
  (`converse` / `task`), streaming reply deltas, terminal failure events.
- `inference/` — Ollama HTTP adapter, model availability probes, structured
  JSON repair.
- `persistence/` — SQLite WAL, versioned SQL migrations bundled as package
  data (`importlib.resources`): `0001_initial.sql`,
  `0002_agent_kernel.sql`.
- `presence/` — deterministic 9-state machine; owned by the core, persisted
  as `agent.state` events, exposes activate/dismiss, auto-settles completed
  and error after a dwell. Busy states (`listening`, `thinking`, `speaking`,
  `executing`, `approval_required`) ignore activate/dismiss.

### Desktop UI (`desktop/src`)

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
  transparent native background, browser-preview backdrop. Viewport-based
  clamping applies **only** in browser preview; the native island sizes to its
  content so the window can follow it.

### Native shell (`desktop/src-tauri`)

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

### Phase 1 verification log (recorded at Phase 1 completion)

- Backend: `.venv\Scripts\python.exe -m pytest -q` → 85 passed at that time
  (now superseded by the 145-passed suite below).
- Real-model gate (Phase 1 version of `scripts\real-model-gate.py`, frozen
  `sora-core.exe`, real Ollama 0.40.26 + `qwen3.5:4b`): PASS — core healthy
  in 1.6 s; converse turn 5.7 s → route `converse`, reply “Two plus two equals
  four.”; task turn answered with the then-current honest “not available”
  template; 4 messages persisted identically across a core restart. The
  script now runs the Phase 2 gate described above.
- Thinking mode: Qwen3.5 is a thinking model. With Ollama's default (thinking
  on) a trivial chat generated ~225–238 tokens and a short plan ~2,200
  reasoning tokens, taking 29 s and 61–225 s. `OllamaProvider` sends
  `"think": false` by default (`SORA_MODEL_THINKING=true` re-enables it) for
  both streaming replies and structured generation. Warm `qwen3.5:4b` chat
  reply afterwards: 0.24 s.
- Local model benchmark (`scripts\benchmark-models.py`, 8K context, thinking
  off, 6 GB laptop GPU): `qwen3.5:4b` — 3.38 GB loaded, 100% in VRAM, 37–40
  tok/s, ~2.5 s for a small JSON plan; `qwen3.5:9b` with Ollama's default
  placement — 6.45 GB loaded, 55% in VRAM, 11–13 tok/s, ~9.5 s for the same
  plan.
- 9B GPU placement sweep (`SORA_MODEL_NUM_GPU` / `SORA_MODEL_NUM_CTX`):
  `num_gpu=0` → 7.1 tok/s, ~7 GB RAM, no GPU; `16` → 10.3 tok/s, ~4.6 GB RAM,
  ~2.4 GB VRAM free; `20` → 13.1 tok/s, ~4.0 GB RAM, ~1.9 GB free; `22` →
  14.3–14.6 tok/s, ~3.7 GB RAM, ~1.6 GB free; `24` → 15.9 tok/s, ~3.5 GB
  RAM, ~1.35 GB free; `32` → 19.4 tok/s, ~270 MiB free; `33` → 21.6 tok/s,
  ~60 MiB free. Recommended modest-GPU setting: `num_gpu=16` (or `22` when
  ~1.6 GB VRAM reserve is enough). Real-model gate passes on the frozen core
  with `qwen3.5:9b` at `num_gpu=32` (converse 6.6 s, task 2.5 s) and at 22/16.
- Frontend at Phase 1: typecheck clean; 10 files / 82 tests passed; production
  build succeeded (offline bundle; no CDN/external assets).
- Rust: debug `cargo build` and release `tauri build` succeeded; the Phase 1
  release produced `SORA.exe` (9.1 MB) and `SORA_0.1.0_x64-setup.exe`
  (20.5 MiB) with the sidecar at `backend\sora-core.exe`.
- Frozen core at Phase 1 (18.6 MB): started against a temp data folder and
  stub Ollama URL; `/health` 200 (migrations ran from bundled package data),
  `/presence` `dormant` with bearer token, 401 without, `POST /conversations`
  succeeded.
- Native runtime smoke at Phase 1 (release `SORA.exe`, no external backend,
  `SORA_PORT` fixed, fresh bundled sidecar): shell + sidecar healthy after
  5.1 s (model report honest when Ollama absent); webview booted (core log:
  `GET /system/info`, `POST /conversations`, open `/api/v1/events` socket);
  killing the sidecar tree → replacement serving `/health` after 4.5 s;
  graceful exit left no listener.
- Installer at Phase 1 (silent `/S` install, `uninstall.exe /S`): exit 0;
  installed `SORA.exe`, `backend\…\sora-core.exe`, `uninstall.exe` into
  `%LOCALAPPDATA%\SORA`; installed app launched, webview booted, exited 0;
  uninstaller removed app files and registry entry, left `sora.db` and
  `logs\` intact.

---

## Verification log (current)

- **Phase 3 current verification (2026-12-31):**
  - Backend (all tests): `cd backend; .venv\Scripts\python.exe -m pytest -o
    addopts="" -q` → **247 passed, 1 skipped** in 100.15 s (the skip is the
    symlink-creation reparse-point test in `test_phase2_security.py`, which
    Windows refuses without elevation; the junction/other reparse checks still
    run).
  - Voice (fast tests): `cd voice; .venv\Scripts\python.exe -m pytest -q` →
    **97 passed, 4 skipped** (the opt-in real-model/hardware tests were run
    separately below).
  - Voice real-model pipeline: with `SORA_VOICE_HEAVY_TESTS=1`,
    `python -m pytest tests/test_pipeline_integration.py -q` → **3 passed**:
    Silero VAD detects local reference speech and silence; whisper.cpp
    transcribes the reference in less than its duration; F5-TTS synthesizes
    a finite, non-silent 24 kHz WAV on CUDA. Uses already-installed models and
    synthetic SAPI reference; no download.
  - Microphone hardware smoke: with `SORA_VOICE_HW_TESTS=1`,
    `python -m pytest tests/test_audio_utils.py -q` → **6 passed**, including
    a 0.25 s real microphone capture. Audio was not saved.
  - Live Core/Worker audio-device smoke (source Core, real worker): enumerated
    19 inputs and 24 outputs; started a real microphone session (`listening`)
    and stopped it cleanly (`idle`). No speech was submitted and no audio was
    retained. The isolated temporary data dir used a hard link to the
    already-present whisper model; no model was downloaded.
  - Desktop: `npm run typecheck` clean; `npm test` → **13 files / 121 tests
    passed**; `npm run build` succeeds (offline bundle, no CDN assets).
  - Full gate: `powershell -NoProfile -ExecutionPolicy Bypass -File
    scripts\check.ps1` → **All checks passed** on 2026-12-31 after the Phase 3
    changes (backend 247 passed / 1 skipped, voice 97 passed / 4 skipped,
    desktop typecheck, 13 files / 121 tests, production build).
  - Full agent real-model gate: `backend\.venv\Scripts\python.exe
    scripts\real-model-gate.py --dev` → **PASS** on real Ollama 0.40.26 +
    `qwen3.5:4b`: converse, planned/executed/independently verified workspace
    task, R3 approval and rejection, duplicate-decision refusal, audit-chain
    verification, and persistence across Core restart. The gate now accepts
    both Phase 2 `agent_kernel` and Phase 3 `voice_mvp` system phase values.
  - **Not re-run for Phase 3:** installer/distribution rebuild, whole-app
    interactive shell smoke and extended real audio-hardware gates. The
    frozen core and installer were rebuilt; the installer was not installed.
  - Release build: `scripts\build-installer.ps1 -SkipCore -SkipTests` →
    Tauri release `SORA.exe` and NSIS installer built successfully (20.83 MiB);
    no install was performed.
- Phase 2 suites (retained, included in the full suite): planner 19,
  security 5, skills 4, audit repository 4, agent integration 25, API
  integration 4 — **61 passing**.
- Phase 2 desktop baseline was **10 files / 88 tests**; Phase 2 voice was **35
  passed, 4 skipped**; Phase 2 backend was **145 passed, 1 skipped**.
- Frozen core (Phase 3): rebuilt with `scripts\build-core.ps1 -SkipInstall` →
  `desktop\src-tauri\resources\backend\sora-core.exe` (18.9 MB, SHA-256
  `C682AF0ED1C5137C37A42EB7FAB3DCF905083371424BABC604F5CFC19040B217`).
- Real-model gate: Phase 3 frozen Core passed with real Ollama +
  `qwen3.5:4b` (converse, task verification, approval/rejection, audit and
  restart persistence); the source Core passed too.
- Distribution rebuilt after Phase 2 (`scripts\build-installer.ps1 -SkipCore
  -SkipTests`): `dist\SORA.exe` (9.1 MB), `dist\SORA_Setup.exe` (20.7 MB) and
  `dist\backend\sora-core.exe` (identical hash to the frozen core). Release
  smoke against the rebuilt `dist\SORA.exe` with a temp data dir:
  `/health` 200 after 3.1 s; webview booted (core log shows
  `GET /api/v1/system/info` and an open `/api/v1/events` WebSocket); data dir
  contained `sora.db`, WAL files and the new `workspace\` directory; graceful
  close exited 0 and the port was released. The silent install/uninstall
  smoke was not repeated on the rebuilt installer (Phase 1 result above).
- Phase 2 flakiness found and fixed while running the suite under load: a few
  integration tests read the conversation immediately after the task row
  reached its terminal status, racing the orchestrator’s background append
  of the final assistant message. They now wait for the `task_final: true`
  message (`_wait_for_final_message`), which is the contract clients rely on.
  After the fix, `test_phase2_agent.py` + `test_phase2_api.py` (29 tests)
  passed 4 of 4 consecutive runs (~25 s each), and the full backend suite was
  re-run on the final tree: **145 passed, 1 skipped** (65 s). The full
  `scripts\check.ps1` gate was re-run on the same final tree: **all checks
  passed** (backend 145/1 skipped, voice 35/4 skipped, desktop typecheck
  clean, 10 files / 88 tests, production build).
- Phase 2 full gate (historical): `scripts\check.ps1` — passed on 2026-12-31
  with backend 145 passed / 1 skipped, voice 35 passed / 4 skipped, desktop
  typecheck, 10 files / 88 tests, production build.

---

## Known gaps / not verified

- **Skills are workspace filesystem skills only.** No Windows desktop, app,
  window, clipboard, terminal, process or network skills exist yet (Phase 4).
  Capabilities outside `fs.read` / `fs.write` / `fs.delete` are default-deny
  by design, not merely unimplemented adapters.
- **No dynamic skill loading** (Phase 7): builtin manifests are registered at
  startup from a fixed table; the `skills` table stores them.
- **Task controls have no UI yet.** Pause/resume/cancel/retry exist over REST
  and are tested, but the island only surfaces the current task/approval and
  the final result. There is no approval queue/history screen.
- **Planning quality depends on the local model.** `qwen3.5:4b` needed the
  explicit outcome/argument rules in the planner prompt; the real-model gate
  exercises a create-folder objective and a delete-approval rejection. Other
  objectives (multi-step DAGs, replans, 9B output) are covered with the
  deterministic fake-Ollama integration tests, not with every real model.
- Only one model role exists (`SORA_MODEL`); separate decision/chat/planner
  models are not implemented.
- Voice MVP has real local-model component tests and a real microphone capture
  smoke, but the Phase 3 acceptance gates are incomplete: no recorded 30–60
  min conversation soak, Core↔worker↔desktop live conversation, GPU/VRAM
  coexistence during live playback, acoustic echo / barge-in false-trigger
  measurement, live latency/underrun measurement, or wake-word test
  (`openwakeword` package is installed but no local model is provisioned and
  worker activation is not wired; push-to-talk is the fallback). F5-TTS produced
  real non-silent output, but listening/quality acceptance remains open; the
  current reference voice is synthetic SAPI Zira, not a production voice, and
  a real user-owned reference with consent is still needed.
- No memory (episodic/semantic) and no in-app model download/setup UI.
- Windows 10 and multi-monitor / mixed-DPI hardware were not available for
  physical testing; anchor validation is covered by pure-helper tests only.
  Native window drag, tray clicks, global hotkey and Windows autostart compile
  and are wired but were not exercised by an automated UI driver.
- The installer is not code-signed (SmartScreen warns on other machines).
  Installed app files and user data share `%LOCALAPPDATA%\SORA`; uninstall was
  verified to keep `sora.db` and `logs\`.
- `/health` takes ~3.7 s when Ollama is not running (Windows loopback refusal
  latency); startup tolerates this and an installed Ollama answers quickly.
- The Phase 2 `dist\` installer was rebuilt from the updated sidecar and web
  bundle, but the silent install/uninstall smoke from Phase 1 was not repeated
  after the rebuild.
