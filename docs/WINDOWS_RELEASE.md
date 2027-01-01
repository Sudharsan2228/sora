# Windows release and offline setup

**`dist\SORA-WPF-Setup.exe`** installs the native WPF app for the current
Windows user. It bundles the .NET desktop runtime and SORA Core, so it does
not need a separately installed .NET runtime, Python, or WebView for text
chat, tasks, memory, or workflows.

## Install and provision

1. Run `SORA-WPF-Setup.exe` and open **SORA** from Start. Press **Ctrl+Alt+Space**
   to reopen the island. The tray menu has **Setup and diagnostics**.
2. Install Ollama separately and provision `qwen3.5:4b` locally before going
   offline. If you already have a different local model, set `SORA_MODEL`
   to its exact Ollama tag before launching SORA. Model weights are not bundled.
   For optional semantic memory search, provision a local embedding model and
   set `SORA_MEMORY_EMBEDDING_MODEL` to its tag.
3. For voice, prepare the separate worker with `scripts\setup-voice.ps1`
   from the source checkout (it also calls `scripts\setup-kokoro.ps1` to
   provision the natural local Kokoro stock voice and the `sora_heart`
   profile), or supply an already provisioned worker plus run
   `scripts\setup-kokoro.ps1`. Before starting the installed app, set
   `SORA_VOICE_PYTHON` to its Python executable and `SORA_VOICE_SOURCE_DIR` to
   the `voice\src` directory. Kokoro weights (`%LOCALAPPDATA%\SORA\models\kokoro`,
   about 120 MB, hash-verified) and the separate F5 models are never bundled and
   never downloaded at runtime; see
   [Voice licenses and consent](VOICE_LICENSES_AND_CONSENT.md). In SORA open
   **tray → Voice → Voice setup…** to choose the active voice profile, input
   and output devices, microphone permission, echo mode, barge-in, speed and
   volume. The window reports the worker/profile state honestly; starting a
   real session still checks the microphone and playback on the actual device.
4. The tray provides **Voice → Voice setup…**, **Manage tasks**,
   **Manage memory**, **Manage workflows**, and **Preferences → Start when I
   sign in**.

The app starts Core on an authenticated loopback port and stops it on exit.
Core's startup log is `%LOCALAPPDATA%\SORA\logs\core.log`. User data stays in
`%LOCALAPPDATA%\SORA` unless `SORA_DATA_DIR` is set. Uninstall removes the app
and its registration and preserves that data. Exit SORA from the tray before
upgrading or uninstalling.

## Build and test

Use a .NET 8 SDK, NSIS, and the repository's provisioned Python environment.
From the repository root:

```powershell
.\scripts\build-wpf-installer.ps1
.\scripts\smoke-wpf-installer.ps1 -TextTurn

# Hardware-free voice pipeline / crash recovery verification
.\scripts\test-voice-pipeline.ps1

# Native WPF voice-setup window against an isolated Core (needs local Kokoro assets)
.\scripts\smoke-wpf-voice-setup.ps1 -Configuration Release
```

Use `-DotNet` and `-MakeNsis` to supply explicit tool paths. The build outputs
the installer under `dist` and prints the path to the self-contained portable
directory under `build\wpf-release`. The smoke needs an interactive Windows
session, a local model for `-TextTurn`, and an account with no current
installation or running SORA WPF process. It silently installs into a unique
directory, starts the bundled Core, optionally checks a real reply in the
island, then exits and uninstalls. The installed shell smoke passed on the final
rebuilt package (see `DEVELOPMENT_STATUS.md` for the evidence and hashes).

## Final offline acceptance

In a clean Windows account or VM, provision local assets before disconnecting
external networking. Keep loopback available. Verify:

- [ ] Install, Start shortcut, tray wake, clean exit and uninstall.
- [ ] Real text turn and the Phase 4 development-workspace demo through the
  approval UI. Review the evidence timeline and restart recovery.
- [ ] Save, cite, edit and forget memory across a restart; sandbox, enable,
  run, disable and roll back a workflow.
- [ ] Configure the natural Kokoro stock voice (`sora_heart`) or an authorized
  F5 profile in **Voice setup**, then complete and interrupt real microphone
  turns. Check worker and device release on exit. Hardware echo/quality,
  live-latency and soak acceptance remain separate pending gates.
- [ ] Keyboard navigation, focus, reduced motion, contrast, and target-machine
  startup and voice latency.

## Third-party components

The distribution includes the .NET Desktop Runtime and Python Core frozen
with PyInstaller. The installer includes the .NET notices and a manifest of
the Python build environment with its available package licenses. The latter
may include packages used only at build or test time. Ollama, model weights
(including the Apache-2.0 Kokoro stock voice assets) and the separate Voice
Worker are provisioned separately; see their own terms and the linked voice
licensing guide. Local builds are unsigned.
