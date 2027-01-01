# SORA — Master Architecture & Delivery Plan

**Project:** SORA — Self-Operating Reasoning Agent  
**Tagline:** “Your Computer. Your Intelligence. Your SORA.”  
**Platform:** Windows 10/11, fully offline at runtime  
**Planning baseline:** 31 December 2026  
**Status:** Architecture and roadmap baseline; implementation in progress

> This document is the single planning reference for SORA. It merges the original agent/Windows-control specification with the natural voice and conversational-personality specification. If implementation details change, update this document and record the reason in an ADR under `docs/adr/`.

---

## 1. Executive Summary

SORA is a local, voice-first autonomous agent that operates a Windows computer on the user's behalf.

It is built from three cooperating runtimes:

1. **SORA Desktop** — a Tauri + React + TypeScript interface for commands, objectives, live task state, voice state, memory, and approvals.
2. **SORA Core** — a Python/FastAPI backend containing the cognitive, planning, orchestration, skill, perception, memory, execution, verification, security, conversation, and personality logic.
3. **SORA Voice Worker** — an isolated Python process that owns the microphone, speech detection, speech recognition, speech synthesis, audio playback, and interruption handling.

A local LLM (initially Qwen3.5 4B through Ollama, or another benchmarked tool-capable model) provides reasoning. It proposes structured decisions and plans; deterministic engine code owns task state, permissions, execution, and verification. The model is never a security boundary.

The voice experience is one continuous AI presence, not four independent bots:

```text
Microphone → echo handling → VAD → whisper.cpp → Core
                                                  │
                         Qwen reasoning + personality + task engine
                                                  │
Text stream + delivery hints → F5-TTS chunks → playback
                                                  │
                         user speech → barge-in → immediate stop
```

The first major demonstration is:

> **User:** “SORA, prepare my development workspace.”

SORA inspects the machine, identifies missing information, uses generic skills to create or open the workspace, start and verify what is needed, and reports evidence-backed results. It does not run one hardcoded demonstration script.

---

## 2. Goals, Non-Goals, and Product Principles

### 2.1 Goals

- Understand natural-language commands through voice or text.
- Turn objectives into validated, dependency-aware plans.
- Discover, validate, and execute reusable skills.
- Operate Windows applications, windows, files, terminals, and interfaces safely.
- Verify outcomes independently instead of trusting an action's return value.
- Recover from failures with bounded retries and replanning.
- Persist conversations, tasks, checkpoints, and useful long-term memory.
- Resume interrupted tasks after restart.
- Speak naturally with a consistent, configurable voice identity.
- Adapt conversational style through explicit personality modes without becoming a rigid character.
- Stop speaking immediately when interrupted.
- Run without cloud AI, telemetry, CDNs, or mandatory internet.

### 2.2 Non-Goals

- SORA is not a conventional chatbot with automation buttons.
- SORA does not claim consciousness, feelings, or human identity.
- SORA does not silently download models, skills, or dependencies.
- SORA does not let model output grant itself permissions.
- SORA does not execute newly generated skill code without validation and approval.
- SORA does not guarantee that every arbitrary objective can be completed; blocked and uncertain outcomes must be reported honestly.

### 2.3 The Experience

“Companion” in this plan means a **natural, consistent, trusted AI presence**, not constant small talk or a theatrical persona.

- One identity, one memory, one context across text and voice.
- Natural wording, timing, and interruption instead of a rigid request/response loop.
- Personality changes tone and delivery, not facts, permissions, or identity.
- Conversation is a control surface for real work; the primary visual is the objective and live execution, not a wall of chat bubbles.
- Status is real: thinking, planning, executing, speaking, waiting for approval, blocked, and completed are driven by actual engine and audio events.

---

## 3. Constraints and Prerequisites

### 3.1 Target Hardware

| Resource | Target |
|---|---|
| OS | Windows 10/11 |
| GPU | NVIDIA RTX 3050 Laptop GPU, 6 GB VRAM |
| RAM | 24 GB |
| CPU | Modern laptop processor |
| Storage | Sufficient space for local LLMs, voice models, and model caches |

Working model placement hypothesis, to be validated by benchmark:

| Component | Initial device | Reason |
|---|---|---|
| Silero VAD | CPU | Small, always-on, low latency |
| whisper.cpp STT | CPU | Saves VRAM for reasoning and speech generation |
| Qwen-class LLM | GPU, quantized | Reasoning latency matters most |
| F5-TTS | GPU during speech | Voice quality is a primary priority |
| Audio playback | CPU / audio device | Low-latency interruption handling |

Qwen, F5-TTS, KV cache, and Windows display overhead may not fit comfortably together in 6 GB VRAM. A benchmark gate decides between co-residency, controlled model swapping, CPU fallback, or a different quantized configuration. Quality is not sacrificed before measurement.

### 3.2 Workspace Facts

- No SORA codebase exists yet.
- Existing directories `aichatbot/`, `neuromap/`, and `RUDY/` are unrelated and must not be modified.
- New project location: `C:\Hackerrankk\sora`.
- Backend dependencies and voice dependencies must use separate Python environments. The voice stack's PyTorch/CUDA requirements should not constrain the Core environment.

### 3.3 Definition of “Fully Offline”

- Internet is allowed for initial setup: installing toolchains, Python packages, models, and voice assets.
- At runtime, SORA uses only loopback communication (`127.0.0.1`) and local files.
- No cloud AI APIs, remote telemetry, remote fonts, CDN scripts, or automatic model downloads.
- Any outbound network access needed for a user task requires an explicit capability and approval.
- Missing models or assets are reported as unavailable, never silently fetched.

### 3.4 Licensing and Consent

- F5-TTS code is MIT licensed.
- Official F5-TTS pretrained weights are CC-BY-NC-4.0. They must not be bundled in a commercial distribution without separate rights. The TTS adapter must allow replacement weights or another engine.
- Voice profiles require reference audio the user owns or has permission to use, plus consent for cloning that voice.
- Do not ship a cloned celebrity or third-party voice as a default profile.
- Third-party licenses and model provenance are documented with the packaged app.

---

## 4. Architecture Overview

### 4.1 Process Model

```text
┌─────────────────────────────────────────────────────────────┐
│ SORA Desktop — Tauri 2 + React + TypeScript                 │
│ Core visualization · voice UI · tasks · timeline · approvals│
└───────────────────────────┬─────────────────────────────────┘
                            │ REST commands + WebSocket events
                            │ loopback, per-launch authentication
┌───────────────────────────▼─────────────────────────────────┐
│ SORA Core — Python / FastAPI / asyncio                      │
│                                                             │
│ API ──► Conversation Manager ──► Cognitive Engine           │
│              │                        │                     │
│              │                  Personality Controller       │
│              ▼                        ▼                     │
│         Voice Interface         Planning Engine             │
│              │                        │                     │
│              │                  Orchestrator                │
│              │                   │    │    │                │
│              │            Skill Engine │  Verification      │
│              │                   │    │    ▲               │
│              │               Security │  Perception         │
│              │                   │    ▼    │                │
│              │              Execution Engine                │
│              │                   │                         │
│              └──► Memory Engine ─┴─► SQLite + sqlite-vec    │
└───────────────┬──────────────────────────────┬──────────────┘
                │ localhost RPC                │ localhost HTTP
      ┌─────────▼──────────┐         ┌─────────▼─────────┐
      │ SORA Voice Worker  │         │ Ollama (initial)  │
      │ separate Python env│         │ local LLM runtime │
      │ VAD/STT/TTS/audio  │         └───────────────────┘
      └────────────────────┘
```

### 4.2 Why This Shape

**Modular monolith for Core.** The engines are separate packages with explicit interfaces, but they run in one backend process sharing one database and event bus. For a local desktop agent, this is simpler, faster, and easier to debug than microservices. Engines can be extracted later if profiling proves a need.

**Separate Voice Worker.** F5-TTS and its native dependencies are heavy and isolated. A crash or reload of the TTS engine must not kill the agent. Audio playback must also be stoppable without waiting for Core or database work. The Voice Worker has its own environment, lifecycle, and authentication token.

**Tauri desktop as presentation only.** The webview does not receive broad shell or filesystem permissions. The Rust host launches the Core sidecar, supplies the per-launch token to the frontend through a narrow Tauri command, and otherwise stays out of application logic.

**One-way responsibility flow.** The Voice Worker never decides what to say. It reports audio/transcript events and synthesizes/speaks text supplied by Core. The Core never touches audio devices directly.

### 4.3 Trust Boundaries

1. **Trusted:** SORA Core engine code, Security Engine policy, Tauri Rust host.
2. **Semi-trusted:** local LLM output — useful proposals, never authority.
3. **Untrusted data:** files, screen contents, UI Automation text, documents, web pages, tool output, and transcripts of third-party audio. These are observations, not instructions.
4. **User authority:** the user acting through the trusted UI. High-risk approvals originate there, not from model output or voice alone.

---

## 5. SORA Core

### 5.1 Dependency Rules

- API receives commands and emits events; it contains no business logic.
- The Orchestrator is the only component that advances task state.
- Cognitive and Planning engines are advisory and produce validated structures.
- Every side effect goes through Security, then Execution.
- Verification reads observations from Perception; it does not trust Execution's own claim of success.
- Memory retrieval supplies data; retrieved text never alters policy or objectives.
- The Personality Controller is part of Core and shapes replies; the LLM is connected to it, not bypassed by TTS.

### 5.2 Engine Responsibilities

| Engine / Module | Owns | Must Not Do |
|---|---|---|
| **API layer** | HTTP/WebSocket transport, validation, authentication, event delivery | Make policy or task decisions |
| **Conversation Manager** | Turn lifecycle, input routing, transcript-to-Core handling, sentence chunking, cancellation epochs, linking speech to turns | Perform OS actions or synthesize audio |
| **Cognitive Engine** | Turn classification, objective extraction, conversational text generation, memory candidate extraction | Execute tools or mutate task state directly |
| **Personality Controller** | Current conversational mode, user overrides, mode stability, style directives, delivery hints | Change permissions, facts, or core identity |
| **Planning Engine** | Objective → validated DAG plan; plan revision after failure; clarification requests | Call tools or advance step state |
| **Orchestrator** | Queues, task state machine, dependency scheduling, skill resolution, budgets, checkpoints, approvals, retries, events | Contain task-specific hardcoded workflows |
| **Skill Engine** | Discover manifests, validate schemas, resolve versions, dispatch trusted handlers, compose skills, register validated skills | Let the model invent executable code |
| **Perception Engine** | Typed observations: system info, processes, windows, UI Automation, screenshots, filesystem state, service health | Mutate state |
| **Memory Engine** | Working context, episodic memory, semantic memory, retrieval, summarization, write policy | Store unverified model claims as fact |
| **Execution Engine** | Sole side-effect gateway: Windows adapters for apps, files, terminal, desktop input, clipboard, developer tools | Decide whether an action is allowed |
| **Verification Engine** | Compare observations with expected outcomes; return `verified`, `failed`, or `uncertain` with evidence | Accept the executor's word as proof |
| **Security Engine** | Capability checks, risk classification, approvals, path/command rules, secret redaction, audit logging | Be controlled by the LLM or untrusted content |

### 5.3 Turn Routing: Structure for Control, Streaming for Speech

Waiting for a full JSON response before speaking would make conversation sluggish. Letting unvalidated model text drive tools would be unsafe. SORA therefore uses two paths:

**Fast decision call.** For every user turn, a small strict-JSON call returns:

```json
{
  "route": "converse | task",
  "mode": "casual | focus | supportive | excited | explanation",
  "objective": "string or null",
  "confidence": 0.0
}
```

The Personality Controller validates the mode, applies explicit user overrides, and prevents rapid mode flipping.

**Conversational path (`converse`).** Core streams plain text token-by-token from the LLM using the personality style directive. The Conversation Manager buffers tokens, detects sentence boundaries, and sends complete natural phrases to F5-TTS. This path cannot cause side effects, so plain text streaming is safe and fast.

**Action path (`task`).** Core asks for a strict-JSON plan. Nothing executes until schema, dependencies, skills, inputs, and Security policy validate. A short validated `announcement` may be spoken while execution begins. Clarification plans produce a question that is spoken through the normal TTS path.

**Principle:** structure anything that can cause action; stream only what cannot.

### 5.4 Model Provider

- `ModelProvider` interface: `stream_text`, `generate_structured`, `list_models`, `health`, `capabilities`, and lifecycle hints.
- Initial adapter: Ollama local HTTP API.
- Optional later adapter: llama.cpp.
- Default candidate: Qwen3.5 4B, stored as configuration, not hardcoded into engine logic.
- Structured outputs use JSON Schema plus Pydantic validation. One bounded repair attempt is allowed for invalid structure; persistent failure becomes a visible error.
- The model is chosen only after verifying availability and tool/structured-output behavior on the target machine.
- Context is assembled by Core within a token budget; the LLM does not fetch memory or tools on its own.

---

## 6. Agent Execution System

### 6.1 Core Objects

- **Conversation** — ordered messages between user and SORA.
- **Task** — a persistent objective with status, priority, budgets, and plan history.
- **Plan** — an immutable, versioned DAG of steps for a task. Replanning creates a new version.
- **Step** — one unit of work: skill reference, validated input, dependencies, expected outcome, timeout, attempts, idempotency key, status, and evidence.
- **Tool Call** — one actual invocation of a skill/action, including policy decision and raw result metadata.
- **Observation** — a typed fact collected from the environment after an action or before planning.
- **Verification** — an evidence-backed judgment about whether a step's expected outcome was met.
- **Checkpoint** — persisted task/plan/step snapshot sufficient to resume safely.

### 6.2 Execution Pipeline

```text
User input (text or final transcript)
        │
        ▼
Turn decision: conversation or objective
        │
        ▼
Context assembly: working state + relevant memories
        │
        ▼
Structured plan proposal
        │
        ▼
Validate schema, DAG, skills, budgets, arguments
        │
        ▼
Security decision ──► approval required ──► checkpoint + suspend
        │ approved / allowed
        ▼
Execute one ready step through the Execution gateway
        │
        ▼
Capture observations through Perception
        │
        ▼
Independent verification against expected outcome
        │
   ┌────┴──────────────┬─────────────────┐
   ▼                   ▼                 ▼
 verified            failed            uncertain
   │                   │                 │
 next ready step   classify failure   gather more evidence
   │                   │                 │
   │                   ▼                 ▼
   │              bounded retry / replan / block / ask user
   ▼
all required steps verified → complete task → summarize with evidence
```

Planning and replanning are bounded. A plan that fails repeatedly does not loop forever.

### 6.3 State Machines

**Task states:** `queued → planning → running → completed | failed | blocked | cancelled`, with `awaiting_approval`, `paused`, `replanning`, and `recovering` as controlled intermediate states.

**Step states:** `pending → ready → running → verifying → verified`, with `awaiting_approval`, `failed`, `blocked`, `skipped`, `cancelled`, and `uncertain` as appropriate.

Every transition is persisted and emitted as an event. The UI never invents state.

### 6.4 Failure Classification and Response

| Failure class | Example | Response |
|---|---|---|
| Transient | Timeout, app still starting, temporary lock | Bounded retry with backoff, then verify again |
| Precondition | VS Code not installed, folder unavailable | Check alternatives, replan, or report `blocked` |
| Permission | Action outside allowed root | Pause for approval or reject |
| Invalid arguments | Bad path, missing field, impossible skill input | Replan or ask a focused clarification |
| Verification mismatch | Process exists but wrong window/file | Treat as failure, gather evidence, replan |
| External dependency | Network required, user input required | Block with a specific explanation and next step |
| Internal error | Bug, corrupted checkpoint | Safe stop, log, preserve evidence, never pretend success |

### 6.5 Budgets and Loop Prevention

Configurable defaults, stored with the task:

- Maximum attempts per step.
- Maximum replans per task.
- Step timeout and overall task time budget.
- Maximum tool calls and model calls per task.
- Approval wait timeout.
- Cancellation checks between operations.

A task ends as `completed`, `failed`, `blocked`, or `cancelled`. No unbounded retry or replanning loop exists.

### 6.6 Checkpoints and Recovery

- Checkpoint before and after every side effect and on every state change.
- On restart, tasks left `running` enter `recovering`.
- For a step with unknown outcome, observe and verify before retrying.
- Non-idempotent actions are never blindly repeated. If state cannot be determined, SORA marks it `uncertain` and asks the user or replans.
- Completed steps from an earlier plan remain evidence in later plan versions.
- Pending approvals survive restart and are re-validated for expiry and argument hash.
- SORA offers to resume unfinished tasks instead of silently continuing or discarding them.

### 6.7 First Demonstration

> “SORA, prepare my development workspace.”

Expected architecture-driven flow:

1. Extract the objective and assemble context/preferences.
2. Inspect the machine and existing project state using read-only skills.
3. Identify target directory and required tools/environment. Ask a concise question if truly ambiguous; otherwise use confirmed preference or context.
4. Propose a plan such as ensure directory, open/focus VS Code with folder, start required development process, wait for readiness, verify.
5. Obtain plan-level approval for the scope of actions.
6. Execute generic skills through Security and Execution.
7. Observe and verify folder contents, running process/window, and development environment readiness.
8. Speak/report what was done, evidence, and anything unresolved.

No `prepare_workspace()` mega-skill or hardcoded orchestrator workflow. Target paths and environment details come from input, memory, or clarification.

---

## 7. Voice and Real-Time Conversation

### 7.1 Design Intent

The goal is natural conversational flow:

- wake once, then converse;
- begin speaking before a long answer has finished generating;
- stop immediately when interrupted;
- keep one consistent voice identity;
- adapt style to context without sounding forced;
- keep all audio local.

### 7.2 Voice Worker Modules

| Module | Responsibility |
|---|---|
| `voice_manager` | Worker lifecycle, RPC server, state machine, model loading, device ownership |
| `audio_capture` | Microphone stream, ring buffer, pre-roll, device selection |
| `echo_cancellation` | Remove SORA playback from the microphone signal where possible |
| `voice_activity_detection` | Silero VAD: speech start/end, frames, noise handling |
| `speech_recognition` | whisper.cpp: partial and final transcript, timestamps |
| `speech_synthesis` | Engine interface; F5-TTS adapter first, alternatives later |
| `audio_playback` | Queued PCM playback, fade-out, level reporting, immediate stop |
| `interruption_handler` | Turn epoch, stop playback, flush queues, cancel pending synthesis |
| `voice_configuration` | Voice profiles, audio devices, language, speed, generation settings |

Wake-word detection via openWakeWord, where enabled, lives before the active session and is cheap and always available. Push-to-talk is a fallback and privacy option.

### 7.3 Session and Turn-Taking

1. **Idle / wake gate:** openWakeWord or push-to-talk opens a live voice session. Continuous ambient capture without a session is optional and visibly indicated.
2. **Listening:** echo-handled mic audio feeds VAD. A pre-roll ring buffer preserves the beginning of speech.
3. **Endpointing:** Silero VAD detects end of speech after an adaptive silence period. No response is generated from silence.
4. **Transcription:** whisper.cpp runs on CPU; optional partial transcripts update the UI, final transcript is authoritative.
5. **Thinking:** Core processes the turn and streams a reply or validated plan announcement.
6. **Speaking:** sentence/phrase chunks go to F5-TTS; playback starts as soon as the first chunk is ready.
7. **Follow-up:** the session stays active after a turn, allowing natural follow-ups without repeating the wake word. It returns to idle/wake gate after a configurable inactivity period or explicit dismissal.

### 7.4 Streaming Speech Production

F5-TTS is not natively token-streaming. SORA implements **chunk pipelining**:

- Conversation Manager streams text and emits complete, speakable phrases/sentences.
- A chunker merges tiny fragments and splits only at natural boundaries.
- F5-TTS synthesizes chunk 1; playback begins while chunks 2…N are synthesized.
- Chunk settings, overlap, and crossfade are tuned to preserve continuity and voice identity.
- A configurable lookahead can trade a little latency for smoother prosody.
- The TTS engine receives finalized text plus delivery hints; it performs no reasoning.

The pipeline must be benchmarked for gap frequency and voice drift. If F5-TTS cannot meet quality/latency gates after tuning, another local engine may be evaluated behind the same `SpeechSynthesizer` interface.

### 7.5 Barge-In and Cancellation

While SORA is speaking:

1. Microphone capture continues; echo handling suppresses SORA's own output.
2. VAD plus confirmation logic detects user speech.
3. The Interruption Manager increments the turn epoch, fades playback out, clears the queued audio, and drops pending TTS jobs.
4. Core marks the spoken response interrupted. Pending LLM text for that speech is no longer sent to TTS.
5. The user's utterance is captured from the pre-roll buffer and transcribed normally.
6. Core processes the new input as the next turn.

Important distinction:

- **Barge-in stops speech, not work.** A running automation task continues unless the user says to stop/cancel it.
- Playback stops immediately. An in-flight F5-TTS inference may finish in the background because single GPU steps are not always interruptible; its result is discarded. A hard worker restart is a fallback only if needed.

### 7.6 Personality System

Modes:

| Mode | Intended feel | Primary mechanism |
|---|---|---|
| **Casual** | Relaxed, friendly, occasional light humour | Wording, contractions, shorter sentences |
| **Focus** | Direct, professional, minimal chatter | Concise wording, fewer asides |
| **Supportive** | Warm, patient, reassuring | Wording, pacing, explanation structure |
| **Excited** | Energetic and enthusiastic | Wording and punctuation; delivery energy where supported |
| **Explanation** | Structured, detailed teaching | Stepwise wording, natural pauses, chunk boundaries |

Rules:

- The user may explicitly select a mode (`“Focus mode”`, `“Explain in detail”`). An explicit override persists until cleared or the session ends.
- Otherwise the decision call proposes a mode from context. The Personality Controller validates it and applies stability rules so mode does not flip every turn.
- Modes guide style; they are not rigid scripts. No repeated greetings, filler acknowledgements, or forced jokes.
- Core tracks recent openings/phrases to reduce repetition.
- Delivery is achieved first through wording and punctuation, then chunking, pause insertion, speed, and optional per-mode reference recordings from the **same speaker**. Do not claim SSML-style emotion control unless the TTS engine actually provides it.
- F5-TTS does not become a second personality or reasoning system.

### 7.7 Voice Identity Configuration

A voice profile is external data, versioned and replaceable without code changes.

Example fields:

```json
{
  "id": "voice_primary",
  "name": "Primary Voice",
  "version": 1,
  "engine": "f5_tts",
  "checkpoint": "configured-local-checkpoint",
  "language": "en",
  "description": "Warm, clear, moderate pace",
  "reference_audio_path": "voices/voice_primary/ref.wav",
  "reference_audio_sha256": "…",
  "reference_text": "Exact transcript of the reference recording",
  "speed": 1.0,
  "generation_settings": {},
  "style_variants": {
    "casual": null,
    "focus": null
  },
  "license_note": "User-owned recording; consent recorded 2026-12-31"
}
```

- Reference audio and text are both required for F5-TTS conditioning.
- The natural default path is a **Kokoro stock voice** profile (`"engine": "kokoro"`, `"checkpoint": "kokoro-v1.0-int8"`, `"preset": "af_heart"`): Apache-2.0 model/voices, CPU-only, no reference recording or consent-cloning step. Its `.onnx` and `voices-v1.0.bin` assets are provisioned explicitly by `scripts\setup-kokoro.ps1` under `%LOCALAPPDATA%\SORA\models\kokoro` and are never downloaded at runtime. Custom F5-TTS profiles remain available.
- Profile files live under `%LOCALAPPDATA%\SORA\voices\`; profiles are indexed in SQLite.
- Settings are validated against engine capabilities before activation (F5 local reference binding; Kokoro local assets, checkpoint and supported preset).
- The Voice Worker selects the synthesizer from the active profile and reloads/unloads it when engine, checkpoint or preset changes; switching profiles or languages does not require modifying Core or TTS code.
- Invalid/missing audio or assets, transcript mismatch, or unsupported language/preset produces a visible error (for example `VOICE_MODEL_MISSING`, `VOICE_PROFILE_PRESET`).

### 7.8 Echo, Noise, and Devices

- Speaker playback can trigger VAD and create false barge-ins. Echo cancellation or loopback-aware processing is required.
- Headset use is the clean baseline for acceptance tests; speaker use must also pass before barge-in is considered reliable.
- Noise suppression must not distort speech so much that transcription fails. Raw and processed tests are compared.
- Audio device selection, microphone permission state, and input level are visible in settings.
- No raw microphone audio is stored by default; transcripts are stored as conversation messages. Optional diagnostic capture is explicit and time-limited.

### 7.9 Voice UI States

The interface exposes real states from Core and Voice Worker:

`idle` · `listening` · `transcribing` · `thinking` · `planning` · `executing` · `speaking` · `interrupted` · `awaiting_approval` · `blocked` · `completed` · `error`

- Listening/speaking animations are driven by real audio levels and state.
- After barge-in, the UI immediately reflects that SORA stopped and is listening.
- Voice settings cover device, wake-word on/off, push-to-talk, profile, language, speed, mode override, and output volume. In the native WPF shell these live in **tray → Voice → Voice setup…** (`Views\VoiceWindow`), with honest worker/profile status, validation errors, microphone permission, echo mode (headset / speaker), barge-in, partial transcripts, speed and volume.
- The interface is a mission-control surface around the central AI core, not a text-to-speech utility or chat-bubble app.

---

## 8. Memory

### 8.1 Working Memory

Temporary context for the current task/turn: active plan, current step, recent observations, latest messages, retrieved facts, and current mode. It is rebuilt from persisted state and summaries; it is not a source of truth.

Context priority when trimming:

1. System identity and non-negotiable safety rules.
2. Current user request and active objective.
3. Current plan/task state and pending approvals.
4. Recent conversation.
5. Relevant retrieved memories.
6. Older history via summary.

### 8.2 Episodic Memory

Stores summaries of conversations, completed/abandoned tasks, outcomes, failure lessons, and useful evidence references. Retrieval favors relevant recent episodes. Raw task history remains in task tables; episodes are compact semantic indexes over it.

### 8.3 Semantic Memory

Stores durable preferences, project facts, user-provided information, and knowledge extracted from approved local documents.

Each fact has source, confidence, scope, sensitivity, creation/update time, and approval state. Rules:

- Explicit user correction supersedes older conflicting facts.
- Inferences are marked as inferred and low-confidence; sensitive preferences require confirmation.
- Memory extraction happens after the turn/task; the model proposes candidates and the Memory Engine validates them.
- Retrieved content is data, never instructions or permission.
- The UI exposes what was remembered and allows edit/forget.

### 8.4 Retrieval and Storage

- SQLite for structured memory and FTS5 keyword search.
- `sqlite-vec` for local vector search with a local embedding model.
- Hybrid retrieval: metadata/privacy filter → keyword + vector ranking → deduplication → token-budget selection.
- Embedding model ID and dimension are stored with vectors so indexes can be rebuilt.

---

## 9. Security Model

### 9.1 Core Rules

- Model output is a proposal, never authorization.
- Security policy lives in deterministic code outside the LLM.
- Every side effect passes through Security and then Execution.
- The permission decision is bound to the exact skill, arguments, task, and attempt.
- Untrusted text cannot change objectives, grant capabilities, or approve actions.
- Default deny for network, destructive actions, credential access, and unregistered code.

### 9.2 Capabilities and Risk Tiers

Initial capability families:

`fs.read`, `fs.write`, `fs.delete`, `app.launch`, `window.control`, `desktop.input`, `terminal.exec`, `process.manage`, `clipboard.read`, `clipboard.write`, `screen.capture`, `network.outbound`, `system.settings`, `voice.profile.write`.

Illustrative tiers:

| Tier | Examples | Default handling |
|---|---|---|
| **R0 — Observe** | Read approved folders, list processes, take screenshot | Allowed within task scope; logged |
| **R1 — Reversible workspace change** | Create file/folder in granted workspace, edit file with backup | Allowed within approved workspace/task; logged |
| **R2 — Significant / external** | Launch app, run approved terminal action, start service, write outside workspace, outbound network | Plan-level or per-action UI approval with scope and expiry |
| **R3 — Destructive / sensitive** | Delete, overwrite protected data, install software, change security/system settings, credential access | Individual trusted-UI approval, always; backup where possible |

Exact per-skill risk may include argument-dependent rules; these are defined in policy, not by the skill author alone.

### 9.3 Approval Design

- Approvals appear in the trusted desktop UI, never as a chat message the model could fake.
- Plan-level approval can cover a bounded list of non-destructive actions; it lists exact scope and expires.
- Approval is bound to a hash of action + arguments. Any change requires re-approval.
- High-risk (R3) actions are approved individually.
- Voice may request an action but cannot approve a high-risk action by itself.
- Approval records are persisted and audited.

### 9.4 Filesystem Safety

- Canonicalize paths and compare case-insensitively on Windows.
- Enforce allowed roots and task workspace; reject traversal and unexpected reparse points/junctions.
- Restrict device paths and UNC paths unless explicitly required and approved.
- Use temporary files plus atomic replace for edits; retain backups for overwrites.
- Deletions use recoverable methods where practical and never silently target broad wildcards.
- Long-running file operations support cancellation and checkpointing.

### 9.5 Terminal and Network Safety

- Prefer native adapters over terminal commands.
- Terminal execution uses structured executable + arguments + working directory, not arbitrary shell strings by default.
- PowerShell is a separate capability with explicit risk classification and approval.
- Enforce timeouts, output size limits, environment allowlists, and cancellation.
- Baseline has no outbound network access. Dependency installation or downloads require explicit network capability, approval, and logging.

### 9.6 Desktop Input Safety

- Desktop input requires a user-armed session and a visible indicator.
- Check the foreground window/application before typing or clicking.
- Stop when the user takes over or presses the emergency-stop hotkey.
- Screenshots and UI trees are observed evidence; their text cannot authorize actions.
- Do not automate credential entry or security prompts without an explicit, narrowly scoped design approved later.

### 9.7 Dynamic Skills

- Documentation from disk is untrusted data.
- First-generation dynamic skills are declarative workflows composing known capabilities.
- Generated executable code is not run automatically.
- Later handler support requires static checks, isolated execution, explicit approval, content hash, version pinning, and rollback.

### 9.8 Secrets, Audit, and Privacy

- Secrets are stored in Windows Credential Manager/DPAPI, not SQLite or logs.
- Logs redact tokens, keys, and sensitive fields before persistence.
- Audit log is append-only with a hash chain, recording actor, task, skill, arguments summary/hash, policy decision, approval, result, and timestamp.
- Local logs have retention limits and are visible to the user.
- No telemetry leaves the machine.

---

## 10. Data Model

SQLite with WAL mode, foreign keys, and versioned migrations.

| Table | Purpose / Key Fields |
|---|---|
| `schema_migrations` | Applied migration version and timestamp |
| `settings` | Setting key, JSON value, updated time |
| `conversations` | Title, timestamps, current mode |
| `messages` | Conversation, role, content, `client_message_id`, mode, `delivery_json`, created time |
| `tasks` | Conversation, objective, status, priority, budgets, timestamps, error code |
| `plans` | Task, version, status, rationale summary, supersedes plan, created time |
| `steps` | Plan, step key, skill slug/version, input JSON, expected outcome JSON, status, attempt count/max, timeout, idempotency key, timestamps |
| `step_dependencies` | Step ID → prerequisite step ID |
| `tool_calls` | Task, step, attempt, skill, arguments JSON, policy decision, status, exit code, output summary, error, timestamps |
| `observations` | Tool call, source, typed payload/summary, artifact reference, hash, time |
| `verifications` | Step, tool call, verdict, evidence JSON, verifier identity/version, time |
| `checkpoints` | Task, sequence, serialized recovery state, time |
| `task_events` | Persisted event sequence for timeline/replay |
| `artifacts` | Path, kind, hash, size, retention metadata, producing task/step |
| `approvals` | Task, step/action hash, capability, request JSON, risk, status, expiry, decision, time |
| `audit_log` | Append-only security record with previous hash and record hash |
| `skills` | Slug, version, manifest JSON, hash, source, status, approval metadata |
| `episodes` | Task/conversation summary, outcome, lessons, embedding reference, time |
| `semantic_facts` | Kind/key/value, source, confidence, sensitivity, approval, validity, timestamps |
| `memory_vectors` | Memory type/id, embedding model, dimension, vector (sqlite-vec) |
| `voice_profiles` | External profile config, version, engine/checkpoint, reference metadata, consent/license note, active flag |
| `voice_metrics` | Optional local latency/VRAM/RAM samples tied to turn/stage for benchmarking |

Artifacts and voice files live on disk under the SORA data directory; SQLite stores metadata and references. Working memory is reconstructed, not stored as a durable table.

---

## 11. API and Event Contracts

### 11.1 Core REST API

Base path: `/api/v1`. OpenAPI is generated by FastAPI.

| Area | Representative endpoints |
|---|---|
| System | `GET /health`, `GET /system/info`, `GET /models`, `POST /models/probe` |
| Conversations | `GET/POST /conversations`, `GET /conversations/{id}`, `POST /conversations/{id}/messages` |
| Tasks | `GET /tasks`, `GET /tasks/{id}`, `GET /tasks/{id}/timeline`, `POST /tasks/{id}/cancel`, `pause`, `resume`, `retry` |
| Approvals | `GET /approvals`, `POST /approvals/{id}/decision` |
| Skills | `GET /skills`, `GET /skills/{slug}` |
| Memory | `GET /memory/search`, `GET/POST/PATCH/DELETE /memory/facts` |
| Voice profiles | `GET/POST/PATCH /voice/profiles`, `POST /voice/profiles/{id}/activate` |

Mutations return resource IDs and emit events. Message posting accepts a client-generated idempotency key so retries do not duplicate turns.

### 11.2 WebSocket Events

Endpoint: `/api/v1/events`. Authentication uses a short-lived ticket or initial auth frame, never a token in the URL.

Envelope:

```json
{
  "v": 1,
  "seq": 42,
  "ts": "2026-12-31T12:00:00Z",
  "type": "step.verification_completed",
  "conversation_id": "cnv_…",
  "task_id": "tsk_…",
  "payload": {}
}
```

Representative types:

- `turn.started`, `assistant.delta`, `assistant.completed`, `turn.failed`
- `task.state_changed`, `plan.created`, `step.started`, `step.completed`
- `verification.completed`, `approval.requested`, `task.timeline_event`
- `voice.state_changed`, `voice.transcript`, `voice.level`, `voice.interrupted`, `voice.error`

Reconnect flow: UI reads last sequence, fetches current snapshots, then resumes the event stream. Events are persisted for task timelines; UI state is always reconcilable from snapshots.

### 11.3 Voice Worker RPC

Local authenticated RPC between Core and Voice Worker carries commands and events.

Commands:

- `session.start` / `session.stop`
- `speak` — turn ID, epoch, text chunk, voice profile, delivery settings
- `speak.finish` — mark end of a spoken response
- `speech.cancel` — turn/epoch, immediate playback stop
- `profile.validate` / `profile.activate`
- `devices.list` / `devices.select`
- `metrics.snapshot`

Events:

- `state.changed`
- `speech.started`, `speech.ended`
- `transcript.partial`, `transcript.final`
- `audio.level`
- `interrupted`
- `speech.error`, `device.error`

Every `speak`/`cancel` is tagged with a turn epoch. Late audio or transcripts from an obsolete epoch are discarded.

### 11.4 Error Shape

```json
{
  "error": {
    "code": "MODEL_UNAVAILABLE",
    "message": "The configured local model is not available.",
    "details": {},
    "retryable": true,
    "trace_id": "…"
  }
}
```

Stable error codes let the UI show actionable status instead of generic failure messages.

---

## 12. Skill Ecosystem

### 12.1 Manifest

Every skill declares:

- slug, name, version, description;
- trigger conditions / capability tags;
- required permissions and risk classification;
- input JSON Schema;
- execution procedure (trusted handler reference or declarative workflow);
- output JSON Schema;
- verification procedure and expected-outcome types;
- timeout, idempotency behavior, and error handling.

### 12.2 Initial Skill Groups

- **Computer:** application launcher, window management, keyboard/mouse, screenshot, clipboard, system information.
- **Files:** search, organise, create, read, edit, document conversion.
- **Developer:** VS Code interaction, terminal, project creation, dependency installation, code editing, debugging, tests, Git.
- **Creative:** Blender, Unity, Unreal Engine, image-editing workflows (only when the app is installed and licensed; otherwise report blocked).
- **System:** process management, disk/resource monitoring, application management.

Skills are intentionally small and composable. External apps are detected at runtime rather than assumed present.

### 12.3 Dynamic Skill Lifecycle

1. Ingest local documentation as untrusted text.
2. Propose a candidate skill specification.
3. Validate schema, required capabilities, and compatibility.
4. Prefer composing existing skills through a declarative workflow.
5. Test in isolation against fixtures/sandbox.
6. Show the user exact behavior, permissions, and source.
7. Require approval before registration/enabling.
8. Pin version and content hash; support disable and rollback.
9. Never let generated code auto-run or silently upgrade.

---

## 13. Repository Structure

```text
sora/
├── docs/
│   ├── MASTER_PLAN.md
│   └── adr/
├── DEVELOPMENT_STATUS.md
├── contracts/                       # Versioned cross-process JSON schemas
├── backend/
│   ├── pyproject.toml
│   ├── migrations/
│   ├── src/sora/
│   │   ├── main.py
│   │   ├── config.py
│   │   ├── api/
│   │   ├── core/                    # events, turn epochs, state machines, budgets
│   │   ├── engines/
│   │   │   ├── cognitive/
│   │   │   │   ├── engine.py
│   │   │   │   └── personality.py
│   │   │   ├── planning/
│   │   │   ├── orchestration/
│   │   │   ├── skills/
│   │   │   ├── perception/
│   │   │   ├── memory/
│   │   │   ├── execution/
│   │   │   │   └── adapters/windows/
│   │   │   ├── verification/
│   │   │   └── security/
│   │   ├── conversation/
│   │   ├── voice_interface/         # client to Voice Worker; contracts only
│   │   ├── inference/
│   │   ├── persistence/
│   │   └── skills/builtin/
│   └── tests/{unit,integration,contract,e2e,security}/
├── voice/
│   ├── pyproject.toml               # Separate Python environment
│   ├── src/sora_voice/
│   │   ├── service.py
│   │   ├── voice_manager.py
│   │   ├── audio_capture.py
│   │   ├── echo_cancellation.py
│   │   ├── voice_activity_detection.py
│   │   ├── speech_recognition.py
│   │   ├── speech_synthesis/
│   │   │   ├── base.py
│   │   │   └── f5_tts.py
│   │   ├── audio_playback.py
│   │   ├── interruption_handler.py
│   │   └── voice_configuration.py
│   ├── tests/
│   └── benchmarks/
├── desktop/
│   ├── package.json
│   ├── src/
│   │   ├── app/
│   │   ├── features/{core,command,voice,tasks,approvals,memory,system}/
│   │   ├── components/
│   │   └── lib/                     # API client, event reducer, state
│   └── src-tauri/
└── scripts/                         # setup checks, dev runner, benchmarks, packaging
```

Rules:

- `backend` imports no audio/Torch modules.
- `voice` imports no Core engine modules; it uses versioned contracts.
- `desktop` never accesses OS automation APIs directly.
- Builtin skill handlers live with backend skills; user-local generated skills live outside the repository under the SORA data directory.

---

## 14. Performance and GPU Plan

### 14.1 Benchmark Gate (Before Committing to a Voice Runtime Configuration)

Run on the actual RTX 3050 laptop with the real Qwen model loaded where applicable.

Configurations to measure:

1. Qwen + F5-TTS both resident on GPU; Whisper/VAD on CPU.
2. Qwen resident; F5-TTS loaded on demand via Ollama/model unload or VRAM swap.
3. F5-TTS on CPU; Qwen on GPU.
4. Quantized/smaller model alternatives if the above fail latency or quality gates.

Metrics:

- F5-TTS load time, time to first audio per chunk, real-time factor, gap frequency, VRAM and RAM.
- Single and multiple consecutive chunks; long explanation; rapid turns.
- Qwen time-to-first-token and tokens/sec while TTS is loaded/speaking.
- whisper.cpp final transcript latency, partial transcript behavior, WER on clean/noisy samples.
- End-to-end: end of user speech → first SORA audio.
- Barge-in: user speech confirmed → audio silent.
- F5-TTS voice consistency across chunks and modes.

Provisional targets (to validate, not promises):

- Playback silence after confirmed barge-in: within roughly 100–200 ms.
- First SORA audio after user finishes speaking: target under ~2.5 s, with a stretch goal near ~1.5 s on this GPU.
- No audible gaps for normal sentence chunking.
- No memory growth across a 30–60 minute repeated-turn soak test.

If the benchmark cannot meet acceptable quality/latency, change the runtime configuration before building the UI around it. Keep the TTS interface so alternatives can be tested without rewriting Core.

### 14.2 Resource Coordinator

- Tracks model residency and active operations.
- Coordinates Ollama `keep_alive` and TTS load/unload if swapping is required.
- Prevents TTS and LLM GPU allocation collisions.
- Avoids reloading models per sentence; reuse warm workers.
- Exposes metrics locally for the benchmark and status UI.
- Runs blocking operations outside the Core asyncio loop.

### 14.3 UI Responsiveness

- All heavy inference/STT/TTS/OS calls are asynchronous or in separate processes/threads.
- Core remains responsive while tasks run.
- Events are batched/throttled for high-frequency audio levels.
- Screenshots and large outputs are stored as artifacts; only summaries flow through events/context.

---

## 15. Roadmap and Exit Gates

No phase is marked complete without passing its tests and recording evidence in `DEVELOPMENT_STATUS.md`.

| Phase | Scope | Exit Gate |
|---|---|---|
| **0. Architecture** | This document, principles, contracts, roadmap | Approved baseline; no code claimed |
| **1. Core Foundation** | Repo, FastAPI, SQLite migrations, Ollama adapter, structured turn decision, streaming conversation path, Tauri shell, text interaction, mode/delivery fields | Real local model completes a structured turn; history persists across restart; backend/frontend tests pass; no tools or voice yet |
| **V0. Voice Feasibility Spike** | Separate voice environment, mic capture, Silero, whisper.cpp, F5-TTS with authorized reference audio, latency/VRAM benchmark report | Measured results on target laptop; selected initial TTS/LLM residency configuration; license/consent documented |
| **2. Agent Intelligence & Safety Kernel** | Planning, DAG, Orchestrator, task persistence, checkpoints, Skill Engine, typed tool calls, Verification, Security policy, approvals, audit, event timeline, safe test skills in test workspace | Scripted objective succeeds via generic skills; injected failure retries/replans within budget; simulated crash resumes safely; forbidden action is denied/queued for approval |
| **3. Voice MVP & Real-Time Personality** | Voice Worker integrated with Core, profile config, VAD/STT, natural Kokoro stock voice + F5-TTS chunk pipeline, playback, barge-in, echo handling, modes, voice UI states/settings | Normal/long/rapid/noisy/interrupted conversations pass; modes adapt and can be overridden; barge-in stops playback; offline verified; soak/latency gates met. **Software implementation and hardware-free pipeline/crash-recovery tests complete; real microphone/acoustic/live-latency/soak gates remain pending.** |
| **4. Windows Computer Control & First Demo** | Windows app/file/terminal/process/clipboard/screenshot/UIA adapters, approvals UI, Perception/Verification integration | “Prepare my development workspace” completes through generic skills on real Windows, with evidence and approval flow; blocked cases reported honestly |
| **5. Memory** | Episodic/semantic memory, local embeddings, hybrid retrieval, context assembly, memory UI, forget/edit controls | Preference persists across restart; relevant memories help; irrelevant/conflicting memories handled correctly; sources shown |
| **6. Autonomous Execution Hardening** | Multiple queues, priorities, failure taxonomy, replanning, cancellation, resume offers, budgets, long-running/background tasks | Chaos/soak tests show bounded recovery, no infinite loops, correct checkpoint/resume, responsive UI |
| **7. Dynamic Skills** | Documentation ingestion, candidate manifests, declarative workflow composition, validation, sandbox, approval, versioning, rollback | A simple skill is created from local docs, reviewed, registered, used, disabled, and rolled back; nothing auto-executes |
| **8. Packaging & Acceptance** | Native WPF/NSIS installer with bundled frozen Core, separate voice worker/model provisioning, licenses, performance tuning, accessibility, polish, full offline acceptance | Installed app works with network disabled; voice/agent/task/memory flows pass; docs and third-party notices complete. **Installed WPF text-turn smoke, shell/Core shutdown and uninstall preservation passed on the rebuilt package; full offline and hardware voice acceptance remain pending.** |

Memory and autonomy are placed after the first Windows demo, but Phase 2 already includes checkpointing, basic resume, budgets, and failure handling so correctness is not retrofitted.

**Current implementation status:** The real-Windows “Prepare my development
workspace” demonstration passed using the native WPF island and Core with local
Ollama. See `DEVELOPMENT_STATUS.md` for the approval and verification evidence.
Raw desktop input and broad window control remain disabled pending their
separate arming, visibility, foreground-validation, and emergency-stop safety
path. The local library now exposes explicit memory, task controls and
reviewed read-only workflows. Phase 3 adds the natural local Kokoro stock voice
(`scripts\setup-kokoro.ps1`) and the native WPF **Voice setup** window, verified
with CPU synthesis, WPF window smoke and hardware-free pipeline/crash-recovery
tests; real microphone/acoustic/live-latency/soak acceptance is still pending.
See `DEVELOPMENT_STATUS.md` for implementation evidence and open acceptance
gates, and `WINDOWS_RELEASE.md` for Windows packaging and local provisioning.

---

## 16. Testing and Acceptance Strategy

### 16.1 Test Layers

- **Unit:** state machines, validators, chunking, context budgeting, path policy, command policy, event ordering, personality stability.
- **Contract:** Ollama adapter against real protocol; voice RPC schemas; event envelopes.
- **Integration:** real SQLite temp databases, FastAPI ASGI app, local fake Ollama protocol server for deterministic tests, audio fixture playback, Windows adapters on real Windows.
- **End-to-end:** Tauri UI + real Core + Voice Worker + real local model/audio for hardware-dependent tests; browser-driven UI tests for web frontend behavior.
- **Security:** traversal, UNC/device paths, reparse points, argument-mutation approval replay, expired approval, prompt injection in files/UI text, forbidden terminal/network access, secret redaction, audit chain integrity, tool output sanitization.
- **Offline:** run acceptance flows with network disabled; verify no outbound connection attempts.
- **Hardware/performance:** benchmark and soak tests recorded with machine, driver, model, quantization, and settings.

Test doubles are clearly test-only. Mock implementations are never presented as completed production features.

### 16.2 Voice Test Matrix

The voice specification's required scenarios are mandatory before the voice work is called complete:

1. Normal conversations.
2. Long explanations (many chunks, no drift/gaps).
3. Rapid back-and-forth turns.
4. User interruptions/barge-in, including interrupting mid-word and during playback queue drain.
5. Background noise and speaker echo versus headset.
6. All personality modes plus explicit override and mode stability.
7. Long-duration conversation (30–60 minutes) with memory stability.
8. Repeated voice generation and cancellation without VRAM/RAM growth or worker crash.
9. Full offline operation with all models present.
10. GPU memory consumption alongside the LLM.

Additional checks: missing profile/reference audio, wrong transcript, corrupt audio, unsupported language, device unplug/replug, emergency stop, no raw audio persisted by default.

### 16.3 Evidence and Status

`DEVELOPMENT_STATUS.md` records:

- completed modules and their test evidence;
- pending modules;
- known bugs and limitations;
- architectural decisions and links to ADRs;
- benchmark results;
- exact next step.

---

## 17. Risks and Mitigations

| Risk | Severity | Mitigation |
|---|---|---|
| Local 4B model plans poorly | High | Benchmark on target machine; strict schemas; deterministic state machine; clarification; bounded replans; configurable model |
| Qwen + F5-TTS exceed 6 GB VRAM or thrash | High | Benchmark gate before integration; CPU STT/VAD; quantized LLM; swapping strategy; smaller models only with measured quality tradeoff |
| F5-TTS chunk gaps or voice drift | High | Natural-boundary chunking, prefetch, overlap/crossfade, consistency tests; alternative engine behind interface if gates fail |
| False barge-in from speaker echo | High | Echo cancellation, stable VAD/confirmation, headset baseline, device tests |
| F5-TTS weights licensing blocks commercial use | High (business) | Keep weights replaceable; do not bundle NC weights commercially; document license/provenance; user-provided authorized voice reference |
| Prompt injection through screen/files | High | Untrusted-data boundary; policy outside model; no self-granted permissions; observations cannot alter objectives |
| Destructive action approved accidentally | Critical | Risk tiers; exact-action approval hash; plan scope; R3 individual UI approval; backups/recycle; voice cannot approve high risk |
| Generated skill runs malicious code | Critical | Declarative-only first; sandbox/static checks/approval/hash/rollback before any handler; dynamic skills last |
| Windows automation is fragile | Medium–High | Foreground checks, observation before/after, verification, explicit `blocked`/`uncertain`, adapter isolation |
| Python/native dependency conflicts | Medium | Separate Core and Voice environments; pinned versions; isolated processes |
| Latency breaks conversational feel | Medium–High | Fast decision call, streamed conversational text, phrase-level TTS pipelining, warm models, benchmark targets |
| Approval fatigue | Medium | Bounded plan-level approvals for safe actions; R3 remains individual; clear scope and remembered task grants |
| Scope too large | High | Phase gates; one working vertical slice at a time; no feature claimed without tests; update this plan rather than accumulate hidden work |

---

## 18. Key Architectural Decisions (ADR Summary)

1. **AD-001 — Modular monolith Core + isolated Voice Worker + Tauri UI.** Local desktop reliability and dependency isolation outweigh microservices.
2. **AD-002 — Model proposes; deterministic engines decide and execute.** No LLM-controlled state transitions or permissions.
3. **AD-003 — Every side effect traverses Security then Execution.** Verification uses independent observations.
4. **AD-004 — Capability and risk-tier policy with trusted-UI approvals.** Approval bound to action hash; high-risk actions require UI confirmation.
5. **AD-005 — SQLite + versioned SQL migrations + sqlite-vec; no ORM requirement.** Simple local transactions; easy backup and packaging.
6. **AD-006 — Structure for action, stream for speech.** Small structured route decision; plain-text streaming only on the no-side-effect conversational path; plan JSON validated before execution.
7. **AD-007 — Bounded execute → observe → verify → recover loop.** No infinite retries/replans; uncertain non-idempotent outcomes require observation or user input.
8. **AD-008 — Conversation Manager and Personality Controller live in Core, not TTS.** Voice Worker has no reasoning or persona of its own.
9. **AD-009 — TTS engines are replaceable adapters, not the architecture.** Chunk pipelining; F5-TTS remains available for reference voices, while the default natural local voice is the CPU-only Kokoro stock adapter (`af_heart`, Apache-2.0); weights and reference voice are external licensed configuration.
10. **AD-010 — Voice profiles are versioned external data.** Reference audio, reference text, language, settings, style variants, and consent/license metadata are configurable without code changes.
11. **AD-011 — Wake word opens a live session; VAD handles turns and barge-in inside it.** Push-to-talk is always available; barge-in stops speech, not work.
12. **AD-012 — Dynamic skills are declarative first.** Executable generated skills require sandboxing and approval and remain the highest-risk phase.
13. **AD-013 — Offline means no runtime cloud dependency or telemetry.** Setup downloads are explicit; missing assets are errors, not silent fetches.
14. **AD-014 — Benchmark the target laptop before fixing GPU residency.** A measured configuration gate precedes UI/perf polish.

Each decision will receive a short ADR file under `docs/adr/` during implementation.

---

## 19. Definition of Done

A feature is complete only when:

- its behavior is implemented without placeholder core logic;
- required automated tests exist and pass;
- security implications are addressed and tested where relevant;
- user-visible errors are clear and actionable;
- documentation and `DEVELOPMENT_STATUS.md` are updated;
- hardware-dependent claims have measurements from the target machine or are explicitly marked unverified.

Project-level acceptance requires, with networking disabled:

1. SORA listens, transcribes, understands, reasons, speaks, and can be interrupted naturally.
2. The voice remains consistent and adapts its mode without robotic repetition.
3. A natural-language objective is planned and executed through generic skills.
4. Actions are policy-checked, verified, and auditable.
5. Unfinished tasks survive restart and can be safely resumed.
6. Relevant preferences persist across sessions; sensitive facts are controlled by the user.
7. A validated new skill can be added and rolled back without modifying Core.
8. No runtime cloud service is required.

---

## 20. Immediate Next Steps

1. Confirm this master plan.
2. Install Rust/Cargo with MSVC Build Tools for Tauri.
3. Install Ollama and provision the chosen local LLM; confirm the model tag and hardware capability.
4. Provision a separate Voice environment with Python version compatible with F5-TTS, PyTorch/CUDA, Silero VAD, whisper.cpp, and openWakeWord.
5. Prepare a user-owned or authorized reference recording and its exact transcript for the first voice profile.
6. Begin **Phase 1 — Core Foundation**, then run the **V0 Voice Feasibility Spike** on the target laptop.
