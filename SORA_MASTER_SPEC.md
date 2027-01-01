SORA — MASTER DEVELOPMENT SPECIFICATION

Native Windows AI Desktop Assistant

You are the lead software architect, senior Windows desktop developer, AI engineer, voice engineer, UI/UX designer, and QA engineer responsible for building Sora.

Your responsibility is to deliver a complete, functional, polished Windows desktop AI assistant — not a prototype, mockup, web application, or partially working demonstration.

You must independently plan, implement, test, debug, optimize, and package the application.

---

1. PRODUCT VISION

Build Sora, a fully offline-capable personal AI desktop assistant inspired by the macOS Dynamic Island interaction model.

Sora must feel like a native extension of Windows rather than a conventional chatbot.

The application must:

- Live at the top centre of the desktop.
- Have a compact Dynamic Island-style capsule.
- Expand downward when activated.
- Support voice and mouse interaction.
- Listen for a configurable wake word.
- Understand natural language.
- Respond with natural human-like speech.
- Execute permitted desktop tasks.
- Maintain conversational context.
- Run without internet connectivity.
- Package into a Windows executable installer.

Do not create a conventional floating chatbot window.

Do not create a browser-based interface.

Do not use a permanently visible large chat panel.

2. HARDWARE TARGET

Primary development machine:

- OS: Windows 11 64-bit
- GPU: NVIDIA RTX 3050 Laptop GPU
- VRAM: 6 GB
- RAM: 24 GB
- Storage: Limited; optimize dependencies and model downloads.
- Operating mode: Offline-first.
- Target: Practical daily desktop companion.

Performance priorities:

1. UI responsiveness.
2. Reliable voice interaction.
3. Natural conversation.
4. Accurate task execution.
5. Reasoning quality.
6. Efficient GPU and RAM usage.

Never assume the GPU has all 6 GB available. Account for Windows desktop usage and model overhead.

3. TECHNOLOGY STACK

Use the following architecture unless a documented technical incompatibility requires a better alternative.

Desktop application

- C#
- .NET 8
- WPF
- XAML
- Windows APIs / Win32
- SkiaSharp where custom drawing is beneficial.
- MVVM architecture.

AI inference

Create a model-independent inference layer.

Support:

- llama.cpp server.
- Ollama as an optional local inference backend.
- Configurable GGUF models.
- Separate fast-response and reasoning model configurations.

Do not hardcode model names throughout the codebase.

The system must be able to switch models through configuration.

Speech recognition

Primary candidate:

- Faster-Whisper.

Requirements:

- Local inference.
- Microphone input.
- Voice activity detection.
- Configurable recognition language.
- Noise tolerance.
- Continuous listening mode.
- Wake-word detection.

Use a lightweight wake-word engine separately from full speech recognition.

Speech generation

Primary candidate:

- F5-TTS.

Requirements:

- Local inference.
- Configurable voice.
- Streaming or chunked speech playback where supported.
- Interruptible playback.
- Sentence-level audio generation.
- Natural conversational delivery.

Do not block AI generation while waiting for TTS to finish.

If F5-TTS is too resource-intensive, implement a configurable lightweight fallback.

Communication

Use asynchronous local communication between the desktop application and AI services.

Prefer:

- Localhost HTTP APIs.
- WebSockets where streaming is useful.
- JSON message contracts.
- Cancellation tokens.
- Health checks.

Never expose local AI services to the public internet.

4. DYNAMIC ISLAND INTERFACE

This is the most important visual component.

Create a borderless, transparent, topmost WPF window.

The capsule must be positioned at the top centre of the primary display.

It must not behave like an ordinary floating window.

Visual identity

Theme:

- Deep black.
- Emerald green.
- Subtle dark gradients.
- Minimal glow.
- Smooth transitions.
- Premium futuristic appearance.

Avoid:

- Excessive neon.
- Gaming HUD appearance.
- Large unnecessary icons.
- Constantly flashing animations.
- Excessive transparency that reduces readability.

Interface states

Implement the following states as separate visual states.

STATE A — IDLE

A compact black capsule.

Display:

- Sora identity.
- Small emerald indicator.
- Optional subtle idle animation.

It should consume minimal screen space.

STATE B — LISTENING

Triggered by wake word or microphone button.

Display:

- Listening indicator.
- Animated waveform.
- Live microphone state.

Use actual audio activity to drive the waveform.

Do not use fake waveform animations when there is no audio input.

STATE C — THINKING

Display:

- Sora identity.
- Animated processing indicator.
- Short status messages when appropriate.

The UI must remain responsive even if inference takes several minutes.

STATE D — SPEAKING

Display:

- Animated audio waveform.
- Speech playback state.
- Stop-speaking control.

Support immediate interruption.

STATE E — EXPANDED CONVERSATION

When activated, the island expands downward.

Include:

- Conversation history.
- User messages.
- Sora responses.
- Microphone button.
- Text input.
- Send button.
- Stop generation.
- Minimize control.
- Close/hide control.

Responses must support:

- Long text.
- Code blocks.
- Lists.
- Scrollable content.
- Copying text.

Do not truncate responses merely to fit the island.

STATE F — TASK EXECUTION

When performing a desktop operation, display:

- Current task.
- Current execution stage.
- Progress indicator.
- Cancel button.
- Success or failure status.

Progress must reflect actual task execution, not invented percentages.

5. WINDOW BEHAVIOUR

Implement:

- Top-centre positioning.
- Always-on-top behaviour.
- Transparent window background.
- No standard title bar.
- No standard window borders.
- Smooth expansion and contraction.
- Correct DPI scaling.
- Multi-monitor awareness.
- Screen-resolution awareness.
- Safe handling of display changes.

The expanded interface must grow downward without moving the capsule away from its top-centre anchor.

Do not make the island permanently click-through.

Support normal mouse interaction.

Do not steal keyboard focus unnecessarily.

Use a global keyboard shortcut to open or close the expanded interface.

Make the shortcut configurable.

When minimized, return to the compact island, not a random desktop position.

6. VOICE ACTIVATION

Voice and mouse activation are both mandatory.

Implement:

1. Configurable wake word.
2. Microphone button.
3. Global activation shortcut.
4. Voice activity detection.
5. Automatic speech-end detection.
6. Speech recognition.
7. AI response generation.
8. TTS playback.

The interaction should follow:

Wake word → Listening → Speech recognition → Thinking → Speaking → Idle.

Allow the user to interrupt Sora while speaking.

Implement microphone permission and device selection handling.

Prevent microphone feedback loops when Sora is speaking.

Provide a clear visual microphone-active indicator.

Do not secretly record or transmit microphone data.

7. AI BRAIN ARCHITECTURE

Do not build Sora around a single hardcoded model.

Create an intelligent model-routing system.

Fast-response brain

Use for:

- Casual conversation.
- Basic questions.
- Simple explanations.
- Short commands.
- Basic desktop interactions.

Reasoning brain

Use for:

- Multi-step planning.
- Coding assistance.
- Complex questions.
- File analysis.
- Technical explanations.
- Difficult task decomposition.

Routing requirements

- Classify requests.
- Choose an appropriate model.
- Maintain conversation context.
- Support model timeouts.
- Support cancellation.
- Recover from inference errors.
- Avoid loading multiple large models into VRAM unnecessarily.

Provide configurable model settings.

Never silently switch to a weaker model without reporting the change.

Do not claim a task was completed simply because the model generated a response.

8. PERSONALITY AND CONVERSATION

Sora should behave like a personal AI companion rather than a robotic command executor.

Personality:

- Intelligent.
- Natural.
- Friendly.
- Calm.
- Conversational.
- Slightly playful when appropriate.
- Professional during serious work.

Requirements:

- Understand conversational context.
- Remember recent conversation locally.
- Avoid repeating unnecessary explanations.
- Give detailed answers when asked.
- Ask for clarification when necessary.
- Communicate failures honestly.

Create a configurable personality system.

Store conversation history locally.

Provide controls for clearing history and managing retained context.

9. DESKTOP AUTOMATION

Sora must be capable of executing useful desktop operations.

Implement a permission-controlled tool system.

Initial tools:

Application operations

- Launch applications.
- Open applications.
- Switch applications.
- Close applications with confirmation when appropriate.

File operations

- Search for files.
- Open files.
- Create folders.
- Rename files.
- Organize files.
- Read supported document formats.

System operations

- Check battery.
- Check CPU and RAM usage.
- Check storage.
- Check network status.
- Adjust supported system settings.

Productivity

- Create notes.
- Set reminders.
- Open websites when explicitly requested.
- Perform calculations.
- Search local documents.

Safety

Use an allowlist-based tool permission system.

Ask before:

- Deleting files.
- Overwriting important data.
- Installing software.
- Sending messages.
- Making purchases.
- Running elevated commands.
- Performing irreversible operations.

Never execute arbitrary model-generated shell commands without validation and authorization.

Log actions locally.

Provide a task cancellation mechanism.

10. MEMORY SYSTEM

Build local persistent memory.

Separate:

- Conversation history.
- User preferences.
- Important facts.
- Active tasks.
- Application settings.

Use SQLite for structured storage.

Provide:

- Memory inspection.
- Memory deletion.
- Conversation deletion.
- Export and import.
- Configurable retention.

Never store passwords, authentication tokens, or other secrets in plain text.

11. TASK EXECUTION ENGINE

Build a modular task executor.

Every complex task must have:

1. Intent detection.
2. Planning.
3. Tool selection.
4. Permission checking.
5. Execution.
6. Result verification.
7. User-facing explanation.

Implement bounded retries.

If an operation fails:

- Identify the failure.
- Try a safe alternative when possible.
- Record the error.
- Report the actual result.

Do not create infinite execution loops.

Long-running tasks must support cancellation and recovery.

12. PERFORMANCE OPTIMIZATION

The application must remain usable on the target hardware.

Requirements:

- Keep the WPF interface independent from AI inference.
- Run expensive operations asynchronously.
- Avoid unnecessary GPU model duplication.
- Monitor VRAM and RAM.
- Implement model unloading.
- Implement idle resource management.
- Use lazy loading where possible.
- Cache reusable resources.
- Avoid unnecessary background polling.

Set configurable inference limits.

Benchmark real token generation speed and latency.

Do not advertise performance numbers without measurements.

13. PROJECT STRUCTURE

Organize the repository into clear modules.

Suggested structure:

Sora/
├── Sora.sln
├── README.md
├── SORA_MASTER_SPEC.md
├── docs/
│   ├── architecture.md
│   ├── installation.md
│   ├── troubleshooting.md
│   └── security.md
├── src/
│   ├── Sora.Desktop/
│   │   ├── Views/
│   │   ├── ViewModels/
│   │   ├── Controls/
│   │   ├── Animations/
│   │   └── Services/
│   ├── Sora.Core/
│   │   ├── Models/
│   │   ├── Interfaces/
│   │   ├── Routing/
│   │   └── Conversation/
│   ├── Sora.Voice/
│   │   ├── Recognition/
│   │   ├── WakeWord/
│   │   └── Speech/
│   ├── Sora.AI/
│   │   ├── Inference/
│   │   ├── ModelRouting/
│   │   └── Context/
│   ├── Sora.Automation/
│   │   ├── Tools/
│   │   ├── Permissions/
│   │   └── Execution/
│   └── Sora.Memory/
├── services/
│   ├── voice_service/
│   └── inference_service/
├── tests/
│   ├── UnitTests/
│   ├── IntegrationTests/
│   └── UIAutomationTests/
├── scripts/
├── models/
├── assets/
└── installer/

Modify this structure when necessary, but maintain separation of responsibilities.

14. INSTALLATION AND DEPENDENCIES

Build an installation system that checks dependencies.

Provide:

- .NET runtime requirements.
- NVIDIA driver compatibility checks.
- AI inference backend setup.
- Voice model setup.
- Microphone checks.
- Local database initialization.

Model downloads must be optional installation steps.

Never bundle huge model files blindly inside the installer.

Allow the user to select models.

Display estimated download size before downloading.

Once installed and configured, all core assistant functions must work offline.

Do not make external API calls silently.

15. WINDOWS EXECUTABLE

Final deliverable must be a Windows application.

Provide:

- Sora.exe.
- Installer.
- Desktop shortcut.
- Start menu shortcut.
- Application icon.
- Configuration directory.
- Local data directory.
- Uninstaller.

The UI must not depend on opening a browser.

The application must launch directly into the compact island.

Ensure clean shutdown of background services.

Do not leave orphaned Python or inference processes.

16. TESTING AND QUALITY ASSURANCE

Test all major functionality.

UI tests

- Correct top-centre positioning.
- Expand/collapse.
- DPI scaling.
- Mouse interaction.
- Keyboard shortcuts.
- Multi-monitor behaviour.

Voice tests

- Microphone input.
- Wake-word detection.
- Speech recognition.
- Speech generation.
- Interruptions.
- Audio device changes.

AI tests

- Model loading.
- Model switching.
- Streaming responses.
- Long responses.
- Cancellation.
- Recovery after inference errors.

Automation tests

- Application launching.
- File searching.
- Permission checks.
- Task cancellation.
- Failure reporting.

Performance tests

- Startup time.
- Idle memory usage.
- GPU memory usage.
- Model loading time.
- Response latency.
- Speech generation latency.

Create reproducible tests.

Never mark an untested feature as complete.

17. DEVELOPMENT EXECUTION STRATEGY

Do not attempt to build the entire application in one enormous coding operation.

Work in milestones.

Milestone 1 — Desktop shell

Build:

- WPF application.
- Top-centre island.
- Idle state.
- Expand/collapse animations.
- Sora visual theme.
- Keyboard interaction.

Acceptance: The island works independently without AI.

Milestone 2 — Conversation interface

Build:

- Message history.
- Text input.
- Response rendering.
- Copy controls.
- Streaming response support.

Acceptance: The interface works with a simulated backend, then a real local backend.

Milestone 3 — AI integration

Build:

- Local inference client.
- Model configuration.
- Model routing.
- Conversation context.
- Cancellation.

Acceptance: Sora can answer questions using a locally running model.

Milestone 4 — Voice

Build:

- Microphone capture.
- Wake-word detection.
- Faster-Whisper integration.
- F5-TTS integration.
- Speech interruption.

Acceptance: Complete voice conversation works offline.

Milestone 5 — Automation

Build:

- Tool registry.
- Permission system.
- Desktop actions.
- Task planner.
- Execution verification.

Acceptance: Sora can perform authorized desktop tasks reliably.

Milestone 6 — Memory

Build:

- SQLite.
- Conversation persistence.
- User preferences.
- Memory management.

Acceptance: Context survives application restarts.

Milestone 7 — Optimization and packaging

Build:

- Performance monitoring.
- Error handling.
- Installer.
- EXE packaging.
- Documentation.

Acceptance: A clean installation works on the target Windows machine.

18. AUTONOMOUS DEVELOPMENT RULES

You must operate as a persistent development agent.

The project is not finished when the first version compiles.

For every milestone:

1. Inspect the current repository.
2. Understand existing architecture.
3. Create an implementation plan.
4. Implement the required functionality.
5. Build the application.
6. Run tests.
7. Inspect failures.
8. Fix the failures.
9. Repeat until acceptance criteria pass.
10. Update documentation.
11. Record remaining limitations.
12. Move to the next milestone.

Do not repeatedly rewrite working modules.

Do not delete working code to simplify implementation.

Do not replace actual functionality with placeholders.

Do not create fake buttons.

Do not use hardcoded demonstration responses in the production application.

Do not report success without verification.

If an external dependency is unavailable:

- Identify the issue.
- Find a compatible alternative.
- Document the decision.
- Continue with independent work.

If context or session limits approach:

- Save current progress.
- Update DEVELOPMENT_STATUS.md.
- Record completed milestones.
- Record remaining tasks.
- Record exact build and test results.
- Record the next action.

Resume from the saved state rather than restarting the project.

Maintain a clear distinction between:

- Completed.
- In progress.
- Blocked.
- Not implemented.

19. REQUIRED DOCUMENTATION

Maintain:

DEVELOPMENT_STATUS.md
ARCHITECTURE.md
DEPENDENCIES.md
INSTALLATION.md
TEST_REPORT.md
KNOWN_ISSUES.md

Keep these files updated throughout development.

20. FINAL ACCEPTANCE CRITERIA

The project is complete only when:

- Sora launches as a native Windows application.
- The island is positioned at the top centre.
- The island expands downward.
- The emerald-accented visual theme is implemented.
- Mouse activation works.
- Voice activation works.
- Wake-word detection works.
- Offline speech recognition works.
- Offline speech generation works.
- Local AI inference works.
- Model routing works.
- Conversation context works.
- Authorized desktop automation works.
- Permission checks work.
- Local memory works.
- UI remains responsive during inference.
- Error handling works.
- Application can restart cleanly.
- Installer works.
- Documentation is complete.
- Major acceptance tests pass.

FINAL INSTRUCTION

Start by inspecting the development environment and available dependencies.

Then create the project architecture and implement Milestone 1.

Do not stop after producing a plan.

Do not ask me to manually implement ordinary development tasks.

Make reasonable engineering decisions independently.

Prioritize a working, polished, reliable application over unnecessary complexity.

Build Sora as a genuine offline-capable personal desktop AI companion, not a chatbot demo.

Continue through the milestones until the acceptance criteria are satisfied, preserving progress between sessions.