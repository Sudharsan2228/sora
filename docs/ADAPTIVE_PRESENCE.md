# Adaptive Presence, Sleep, and Gaming Mode

The WPF shell owns native window placement, foreground classification, pointer
dwell, tray controls, and game-session tracking. Python Core owns permission
checks, task checkpoints, inference admission, and its Voice Worker. The
connected WPF shell is the only assistant surface: one sculpted voice-first
island holds listening/transcribing/speaking capsules, approvals, and the
compact shared conversation (voice and typed turns together). There is no
separate transcript window. Approvals remain exact-action and user-visible.

## Run on Windows

From the repository root, with the .NET 8 SDK and the project environments
provisioned, use the connected launcher:

```powershell
.\scripts\start-wpf.ps1
```

Close previous shell instances first to avoid opening the production
database with multiple Core processes. The launcher starts the Core and
passes its per-session credentials to WPF. To start the WPF visuals alone for
layout work:

```powershell
dotnet build .\windows\Sora.Windows.sln -c Debug
& .\windows\Sora.Desktop\bin\Debug\net8.0-windows\Sora.Desktop.exe
```

This runs local presence and tray controls without launching Core. To test
power and microphone controls, pass the location and bearer token of a
running, authenticated loopback Core in the environment of WPF. For example,
with Ollama already running and port 8765 free:

```powershell
$env:SORA_API_BASE = 'http://127.0.0.1:8765'
$env:SORA_API_TOKEN = [guid]::NewGuid().ToString('N') + [guid]::NewGuid().ToString('N')
$env:SORA_PORT = '8765'
$env:SORA_HOST = '127.0.0.1'
$core = Start-Process -FilePath (Resolve-Path .\backend\.venv\Scripts\python.exe) `
    -ArgumentList '-m', 'sora' -WorkingDirectory .\backend -PassThru -NoNewWindow
& .\windows\Sora.Desktop\bin\Debug\net8.0-windows\Sora.Desktop.exe
```

Exit WPF from the tray when finished. A Core launched independently remains
owned by its launcher.

WPF defaults to **Ctrl+Alt+Space**. Set `SORA_WPF_PRIMARY_SHORTCUT=1` before
starting WPF standalone to have WPF request **Ctrl+Shift+Space** instead.
The tray reports an unavailable shortcut and remains a recovery path.
**Escape** collapses the active island. Waking
from Gaming through the tray or shortcut asks for confirmation.

## Presence and resource policy

- In Adaptive mode, the desktop (and AlwaysVisible) shows the 120 × 26 DIP
  resting notch with its direct voice control. Foreground apps use Ceiling
  Rest (64 × 3 DIP); unknown fullscreen windows
  hide the island without requesting Gaming. Native no-activate and
  click-through styles apply during rest. The cursor is sampled every 100 ms
  only while pointer activation or compact hover is relevant. Holding at the
  top centre for about 200 ms shows feedback; the default reveal/collapse
  delays are 450/700 ms. Pointer buttons suppress dwell. Transitions use
  eased, replaceable animations and respect Windows reduced motion.
- Foreground changes use debounced Windows events. Presence controls and
  game configuration are stored in `%LOCALAPPDATA%\SORA\wpf-presence.json`.
  From **Preferences → Open settings file**, add absolute paths to
  `GameExecutables`, or use `ApplicationProfiles` to set `Adaptive`,
  `AlwaysVisible`, `CeilingRest`, or `Hidden` for an exact executable path.
  Save and use **Reload settings**. `DwellMs`, `CollapseMs`,
  `ForegroundDebounceMs` (applies on restart), `AutomaticSleep`,
  `IdleSeconds`, `LightSleepSeconds`, `DeepSleepSeconds`, `AutomaticGaming`,
  and `GameRestoreMs` are configurable. Bad values receive safe defaults
  or bounded timings. Only explicitly configured game executables are
  automatically tracked; launchers, browsers, and unknown fullscreen
  windows are never inferred to be games by filename.
- Assistant inactivity defaults to 15 seconds (Idle), 2 minutes (Light
  Sleep), and 10 minutes (Deep Sleep). Light Sleep may close an idle Voice
  Worker. Deep Sleep waits for active conversations, voice sessions, and
  task boundaries before suspending the worker and model requests. The tray
  stays available. Normal operation is restored on explicit wake; the Voice
  Worker and Ollama model are then used on demand.
- Gaming hides the island and tracks confirmed foreground game processes
  until they exit, even when alt-tabbing. Restoration waits 5 seconds after
  the last tracked game exits. Core blocks new turns and asks existing task
  runners to pause cooperatively; it preserves pending approvals and
  rechecks current approval and path policy before a delayed side effect.
  In-progress inference or a critical step can defer settlement. The
  Voice Worker is shut down and cannot restart until the suspension is
  lifted. Exit and recovery do not reopen microphone capture.
- By default Core treats Ollama as shared and does not explicitly unload a
  model or terminate its server. Set `SORA_MODEL_EXCLUSIVE=true` **on Core**
  only for a model SORA exclusively uses. Core then uses a 2-minute
  keep-alive and, on Deep Sleep or Gaming, requests `keep_alive: 0` for the
  configured model and verifies it via `/api/ps`. It reports shared,
  resident, or unverified status separately from verified release.
- The authenticated Core routes are `GET`/`PUT /api/v1/system/power` and
  `GET`/`PUT /api/v1/voice/microphone`. Microphone controls persist an
  allow/deny preference; enabling it permits a future user-initiated
  session rather than opening an audio stream. Existing Core installations
  retain the previous default of allowing explicitly started sessions.

## Sculpted island, state manager, and voice semantics

The island is no longer a rounded rectangle. Its outer silhouette and header
are Bezier `PathGeometry` curves (`IslandGeometry.cs`): a smaller rounded
upper-left identity hump, a smooth valley, and a taller elongated upper-right
voice hump descending into a unified graphite body with generously rounded
bottom corners. `SculptedSurface.cs` draws the body/header gradients and edge
highlight and restricts hit testing to the fill geometry; `MainWindow.xaml.cs`
clips content to the same geometry and answers `WM_NCHITTEST` with
`HTTRANSPARENT` outside it, so transparent corners never intercept mouse
input. Compact states (resting notch, voice capsules, notifications, progress)
use the same geometry system with a square-top, rounded-bottom silhouette.

Palette (WPF `#AARRGGBB`): body `#292D2F`, upper sculpted surface `#353A3C`,
recessed capsule/control `#080B0C`, input `#181C1E`, primary emerald `#00DDB0`,
secondary `#00A88A`, text `#F2F4F5`, muted `#929B9E`, highlight `#12FFFFFF`.
No neon, glass, RGB, or yellow focus ring is used.

### Dimensions

| Surface | Size (DIP) |
| --- | --- |
| Resting notch (Desktop / AlwaysVisible, collapsed) | 120 × 26 |
| Ceiling Rest (foreground app, adaptive) | 64 × 3 |
| Deep Sleep | 80 × 6 |
| Standalone voice capsule — listening / transcribing | 320 × 70 |
| Standalone voice capsule — speaking | 340 × 90 |
| Expanded empty conversation | 360 × 200 (minimum, grows to fit content) |
| Expanded active conversation | 360 × 244 base, adapts up to 380 × 320 |
| Conversation with approval | 360 × 320 |
| Muted presentation | 300 × 64 |

The expanded header integrates a recessed black voice capsule (202 × 44 DIP)
with a 28-bar waveform and a 34 DIP circular emerald/ring voice control. The
conversation body and header share one silhouette (no seam); the composer is a
38 DIP recessed pill with the placeholder “Ask SORA anything...” and no separate
microphone button. The empty state reads “Ready when you are.” with the optional
subline “Speak or type to get started.”.

### Central conversational state

`Services/ConversationStateManager.cs` is the single resolver from ambient
presence, chat expansion, voice phase, mute/microphone permission, transient
errors, executing, and power mode to `IslandState` (Deep Sleep, Resting, Ready,
Listening, Transcribing, Thinking, Speaking, Executing, Interrupted, Muted,
Chat Expanded, Performance Mode, Error). Presentation and execution state stay
separate: active voice wins over hover/rest, muted or microphone-denied resolves
to `Muted`, Deep Sleep to `CeilingRest`, and Gaming/Hidden ambient to `Hidden`.
`Batch` applies tightly related updates atomically.

- **Direct voice from rest**: the resting notch exposes an enabled voice orb
  that starts the selected profile through Core’s `/voice/session/start`
  without opening chat. The standalone capsule replaces the notch and remains
  active when chat is collapsed. Requesting a new session from the Muted
  presentation starts voice again.
- **Shared history**: typed turns and microphone turns appear in the same
  conversation list (polled from Core while chat is open or voice is active).
  Typed replies remain text-only; Core routes microphone-originated turns
  through TTS. History updates are diffed in place (`SyncMessages`) instead of
  clear/refill, avoiding scroll resets and orphaned WPF list containers.
- **Interrupt vs mute**: the circular control interrupts speech
  (`/voice/interrupt`, returning the session to listening) and stops/mutes
  while listening or transcribing. Core has no live “mute while keeping the
  worker capturing” command, so live mute stops the owned session via
  `/voice/session/stop` and shows a persistent **Muted** capsule with a
  mic-off note (“nothing is being recorded”) until a new session starts. This
  is honest about backend support rather than simulating a muted live capture.
- **Waveform**: 28 bars driven by Core’s real scalar `audio_level.level` with
  smoothing and a fixed envelope; it stops updating and resets immediately when
  the voice session ends or the shell suspends for Deep Sleep/Gaming. It is
  amplitude-driven, not a per-band FFT spectrum, and never synthesizes random
  or connection-status animation.
- **Silent-microphone diagnostic**: if a live session is listening but Core
  reports only digital-silence level (≤ 0.0005) with no partial transcript for
  6 seconds, `VoiceSilenceDetector` switches the capsule/chat text to a clear
  “no audio reaching SORA — check the Windows microphone mute, laptop mic-mute
  key, or input device” hint. It clears immediately when real audio or a
  partial transcript arrives. This keeps a muted endpoint, firmware mic-mute
  key, or missing capture device from looking like a healthy “Listening”
  state. (Observed on the test machine: the Windows capture endpoint was
  muted; unmuting it still delivered only zeros from the Realtek array while
  an independent PortAudio probe and Windows replay confirmed speaker output
  worked.)
- **Power suspension**: Deep Sleep and Gaming call
  `ConversationViewModel.Suspend()` (stops polling timers, zeroes level, resets
  the waveform, releases decorative timers) and stop any voice session; leaving
  those modes calls `Resume()`.
- **Motion**: state transitions use ~180–250 ms eased animations and respect
  Windows reduced-motion (`SystemParameters.ClientAreaAnimation`). Conversation
  resizes are coalesced to one render pass per burst of history updates.
- Wake-word activation remains inactive: Core’s default is disabled and the
  capability is unverified. The UI does not pretend it is listening for a wake
  word.

## Evidence

- Real WPF smoke: the visible window measured **64 × 3 physical pixels** on
  the test display in foreground-app ceiling rest, with its top at **0**,
  native click-through/no-activate flags set, and the foreground window
  unchanged after launch. With presence set to Always Visible, the resting
  notch rendered at 120 × 26 DIP (150 × 33 px at 125% scaling) and its voice
  orb started the real Voice Worker directly without opening chat.
- Real WPF conversation smoke (Release): text question passed through the
  sculpted chat (Thinking → real Ollama answer “Two plus two equals four.”).
  With `-Microphone`, the integrated/standalone capsule started the selected
  profile’s real Voice Worker session, survived chat collapse, and stopped
  through the circular control to the persistent Muted presentation.
- Real-window screenshots captured and inspected: empty sculpted chat,
  thinking, answer, expanded listening, standalone listening capsule, muted,
  resting notch, and direct voice from rest. They confirmed silhouette,
  palette, no duplicate bubbles, and the corrected semi-transparent
  highlights (WPF `#AARRGGBB` ordering).
- Real model smoke: a separate local Ollama instance loaded `qwen3.5:4b`
  with a 2,048-token context on the RTX 3050 6 GB Laptop GPU. Ollama reported
  **2,948 MiB** attributed to the loaded model. After Core entered Deep
  Sleep, Ollama reported **zero resident models**. `nvidia-smi` reported
  **808 → 4,504 → 808 MiB** total device usage before load, with the model
  loaded, and after release. These are point samples, not standby or game
  benchmarks.
- Automated tests cover resting policy, dimensions, sleep thresholds,
  authenticated power changes, shared ownership, release verification,
  worker shutdown, microphone preference, gating, and a task that reaches
  a checkpoint before Gaming settles and keeps its pending delete approval.
  Results: Core **267 passed, 1 skipped**; WPF **17 passed** in Release
  (including `RedesignTests` for sculpted geometry, click-through hit testing,
  direct resting voice + chat collapse, voice-phase/mute mapping, Deep
  Sleep/Gaming suppression, real-amplitude waveform reset, and the
  silent-microphone detector) and the WPF Release build succeeded. Tauri has a
  separate frontend suite but is not part of the WPF assistant runtime.

## Manual acceptance still pending

- [ ] In maximized Chrome, click and drag tabs over the centre; double-click
  the title bar and scroll. Verify focus stays in Chrome. Cross the rest
  indicator quickly, then intentionally dwell and open/collapse the island.
- [ ] Enter fullscreen video and presentation mode. Confirm the island
  hides and no model unload is requested. Check mixed-DPI monitor changes,
  monitor removal, display sleep, lock/unlock, and Explorer restart.
- [ ] Load an exclusive model and start a real voice session. Launch a
  configured game, verify the island disappears and actual audio capture
  stops, and check Ollama residency and device VRAM. Alt+Tab, test two
  games, and exit or crash the last game. Confirm silent restoration and
  preserved conversation history in the WPF island.
- [ ] Hold each standby mode for at least 30 minutes. Measure CPU, memory,
  GPU and VRAM for the WPF process, Core, Voice Worker and Ollama separately;
  check for orphaned children, hooks and unwanted restarts or microphone
  capture.

WPF uses authenticated Core snapshots while the conversation is open.
Automatic games must have been observed in the foreground;
there is no launcher catalog or enumeration of background games. Core
lifecycle status is in the WPF tray; it does not supervise a Core restarted
externally. The Phase 4 real development-workspace demo is a separate gate.

## Connected conversation smoke

`scripts\smoke-wpf-conversation.ps1 -Configuration Release`
opened the actual sculpted WPF island, submitted a text question through the
conversation composer, saw the Thinking state, verified the real Ollama reply
in the shared history, and confirmed no secondary transcript window opened.
With `-Microphone`, it pressed the integrated header capsule to start the
selected local profile’s real Voice Worker session, verified that live voice
survived chat collapse into the standalone capsule, and stopped it with the
circular control to reach the Muted presentation (handling the automatic
focus-loss collapse while the worker loads). It used isolated test data,
copied the synthetic local profile, and did not change saved microphone
settings or capture a spoken conversation. Typed-chat replies remain
text-only; Core currently sends microphone-originated turns to TTS.
The hardware-enabled Voice Worker tests passed for Silero speech detection,
whisper.cpp transcription, and non-silent F5-TTS synthesis on the local
synthetic reference. A real spoken turn and audible speaker playback still
need in-room acceptance; wake-word activation is not wired.

Direct voice from the resting notch was verified separately with presence set
to `AlwaysVisible` in `%LOCALAPPDATA%\SORA\wpf-presence.json`: the resting
orb started the real Voice Worker session without opening chat, the standalone
listening capsule replaced the notch, and stopping produced the muted capsule.

## Implementation files

| Area | New files | Existing entry points updated |
| --- | --- | --- |
| WPF presence | `windows/Sora.Desktop/Services/{AdaptivePresence,ForegroundWindow,PresenceSettings,CorePowerClient}.cs` | `windows/Sora.Desktop/{App.xaml.cs,MainWindow.xaml,MainWindow.xaml.cs,IslandMetrics.cs,Models/IslandState.cs,Sora.Desktop.csproj,AssemblyInfo.cs}` |
| WPF sculpted island | `windows/Sora.Desktop/{IslandGeometry.cs,SculptedSurface.cs}`, `windows/Sora.Desktop/Services/ConversationStateManager.cs`, `windows/Sora.Desktop/ViewModels/ConversationViewModel.cs`, `windows/Sora.Desktop/Views/IslandTemplates.xaml`, `windows/Sora.Desktop/WaveformBars.cs` | `windows/Sora.Desktop/{MainWindow.xaml,MainWindow.xaml.cs,IslandMetrics.cs}` |
| Core | `backend/src/sora/presence/power.py` | `backend/src/sora/{api/app.py,api/routes/system.py,api/routes/conversations.py,api/routes/voice.py,config.py,services.py,conversation/service.py,engines/orchestration/orchestrator.py,inference/ollama.py,voice/service.py}` |
| Tests & smoke | `windows/Sora.Desktop.Tests/{AdaptivePresenceTests.cs,RedesignTests.cs}`, `backend/tests/integration/test_adaptive_power.py`, `backend/tests/unit/test_ollama_power.py` | `windows/Sora.Desktop.Tests/UnitTest1.cs`, `scripts/smoke-wpf-conversation.ps1` |
