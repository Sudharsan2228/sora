# SORA Windows desktop (WPF migration)

The WPF application is being introduced alongside the existing Tauri shell so
the current app remains available during migration.

## Current milestone

Milestone 1 shell: a borderless, transparent, topmost notch anchored flush to
the primary monitor's top centre. Clicking it or pressing `Ctrl+Shift+Space`
expands the surface downward; `Escape` collapses it. The expanded content is
deliberately honest about local Core and conversation integration still being
pending.

This is not yet a replacement for the Tauri app and does not yet provide the
assistant's conversation, voice, memory, or automation features.

## Build and test

Requires the .NET 8 SDK and Windows Desktop targeting pack:

```powershell
dotnet build windows\Sora.Windows.sln
dotnet test windows\Sora.Windows.sln
```

The desktop project targets `net8.0-windows`. Startup registration is enabled
only in Release builds; a stable installed path and an opt-out control are
required before treating Windows startup as installer-ready.
