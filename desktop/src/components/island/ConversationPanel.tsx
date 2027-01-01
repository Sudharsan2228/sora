import { useEffect, useState } from "react";

import type { SoraApi } from "../../lib/api";
import type { TurnPhase } from "../../lib/eventReducer";
import type { ConnectionStatus } from "../../lib/eventStream";
import type {
  ConversationSummary,
  DeviceSelection,
  Health,
  Message,
  Mode,
  ModeOverride,
  Route,
  VoiceDevices,
  VoiceProfile,
  VoiceSettings,
  VoiceStatus,
} from "../../lib/types";
import { voiceSessionHint, voiceWorkerStatusLabel } from "../../lib/voice";
import { Composer } from "../Composer";
import { ConnectionPill } from "../ConnectionPill";
import { CloseIcon, MenuIcon, MicIcon, RefreshIcon, StopIcon } from "../Icons";
import { LocalLibrary } from "../LocalLibrary";
import { ModeSelector } from "../ModeSelector";
import { Sidebar } from "../Sidebar";
import { Transcript } from "../Transcript";
import { VoiceSettingsPanel } from "../VoiceSettingsPanel";
import { SoraMark } from "./SoraMark";
import { Waveform } from "./Waveform";

export type ConversationAgentState = "activated" | "thinking" | "speaking";

/** Voice surface wiring passed from App when the Core reports voice enabled. */
export interface ConversationVoice {
  status: VoiceStatus;
  /** Bar heights derived from measured `voice.level` events (empty = ambient). */
  levelBars: number[];
  settingsOpen: boolean;
  profiles: VoiceProfile[];
  devices: VoiceDevices | null;
  loading: boolean;
  pending: boolean;
  error: string | null;
  onToggleSession: () => void;
  onInterrupt: () => void;
  onToggleSettings: () => void;
  onRefreshVoice: () => void;
  onUpdateSettings: (patch: Partial<VoiceSettings>) => void;
  onActivateProfile: (profileId: string) => void;
  onDeactivateProfile: () => void;
  onSelectDevice: (selection: DeviceSelection) => void;
}

interface ConversationPanelProps {
  api?: SoraApi | null;
  state: ConversationAgentState;
  connection: ConnectionStatus;
  health: Health | null;
  messages: Message[];
  phase: TurnPhase;
  streamRoute: Route | null;
  streamMode: Mode | null;
  streamContent: string;
  maxChars: number;
  draft: string;
  sending: boolean;
  bannerText: string | null;
  activeSummary: ConversationSummary | null;
  activeOverride: ModeOverride;
  modePending: boolean;
  conversations: ConversationSummary[];
  activeId: string | null;
  creating: boolean;
  /** Live audio levels for the speaking waveform (real voice or Web Audio). */
  audioLevels?: number[];
  voice?: ConversationVoice;
  onDraftChange: (value: string) => void;
  onSubmit: (value: string) => Promise<boolean>;
  onModeChange: (value: ModeOverride) => void;
  onSelectConversation: (id: string) => void;
  onNewConversation: () => void;
  onDismiss: () => void;
  onDismissBanner: () => void;
  onRefreshHealth: () => void;
}

const STATE_LABEL: Record<ConversationAgentState, string> = {
  activated: "Ready",
  thinking: "Thinking",
  speaking: "Speaking",
};

function modelStatus(health: Health | null): { label: string; ready: boolean } {
  if (!health) return { label: "Checking model", ready: false };
  if (!health.model.runtime_reachable) return { label: "Ollama offline", ready: false };
  if (!health.model.available) return { label: "Model not installed", ready: false };
  return { label: health.model.configured_model, ready: true };
}

/**
 * ACTIVATED / THINKING / SPEAKING — the expanded conversation panel. It is the
 * primary interaction surface: transcript, mode chips and composer live here,
 * and it grows out of the compact pill with a spring layout animation.
 */
export function ConversationPanel({
  api,
  state,
  connection,
  health,
  messages,
  phase,
  streamRoute,
  streamMode,
  streamContent,
  maxChars,
  draft,
  sending,
  bannerText,
  activeSummary,
  activeOverride,
  modePending,
  conversations,
  activeId,
  creating,
  audioLevels,
  voice,
  onDraftChange,
  onSubmit,
  onModeChange,
  onSelectConversation,
  onNewConversation,
  onDismiss,
  onDismissBanner,
  onRefreshHealth,
}: ConversationPanelProps) {
  const [sessionsOpen, setSessionsOpen] = useState(false);
  const [libraryOpen, setLibraryOpen] = useState(false);
  const busy = state === "thinking" || state === "speaking";
  const model = modelStatus(health);
  const voiceActive = voice?.status.session.active ?? false;
  const voiceState = voice?.status.state ?? null;
  // Only measured output levels drive the speaking waveform; a stale input
  // level from before the reply must not masquerade as playback audio.
  const speakingLevels =
    voice?.status.audio_level.source === "output" && voice.levelBars.length > 0 ?
       voice.levelBars
      : audioLevels;
  const listeningLevels =
    voice?.status.audio_level.source === "input" && voice.levelBars.length > 0 ?
       voice.levelBars
      : undefined;
  const showingVoiceListening =
    voiceActive && (voiceState === "listening" || voiceState === "transcribing");
  const showingInterrupted = voiceActive && voiceState === "interrupted";
  const voiceErrorText = voice?.error ?? voice?.status.last_error?.message ?? null;

  useEffect(() => {
    if (busy) setSessionsOpen(false);
  }, [busy]);

  const handleSelect = (id: string) => {
    setSessionsOpen(false);
    onSelectConversation(id);
  };
  const handleNew = () => {
    setSessionsOpen(false);
    onNewConversation();
  };

  return (
    <section
      className="island-panel conversation-panel"
      data-testid="conversation-panel"
      data-agent-state={state}
      aria-label="SORA conversation"
    >
      <header className="island-panel__head" data-island-drag>
        <div className="island-panel__id">
          <SoraMark state={state} size="md" />
          <div className="island-panel__titles">
            <span className="island-panel__name">SORA</span>
            <span className="island-panel__state" data-testid="agent-state-label">
              <span className={`state-dot state-dot--${state}`} aria-hidden="true" />
              {STATE_LABEL[state]}
            </span>
          </div>
        </div>

        <div className="island-panel__tools">
          <span
            className={`chip ${model.ready ? "chip--ok" : "chip--warn"}`}
            data-testid="model-status"
            title={`Local model: ${model.label}`}
          >
            <span className="chip__dot" aria-hidden="true" />
            {model.label}
          </span>
          <ConnectionPill status={connection} />
          {api && <button type="button" className="mode-chip" aria-expanded={libraryOpen}
            onClick={() => setLibraryOpen((open) => !open)}>Library</button>}
          <button
            type="button"
            className="icon-btn"
            aria-label="Sessions"
            aria-expanded={sessionsOpen}
            onClick={() => setSessionsOpen((open) => !open)}
          >
            <MenuIcon />
          </button>
          <button
            type="button"
            className="icon-btn"
            aria-label="Minimize SORA"
            title={busy ? "SORA is busy" : "Minimize to wake word"}
            disabled={busy}
            onClick={onDismiss}
          >
            <CloseIcon />
          </button>
        </div>
      </header>

      {api && libraryOpen && <LocalLibrary api={api} activeId={activeId} onClose={() => setLibraryOpen(false)} />}

      {sessionsOpen && (
        <Sidebar
          conversations={conversations}
          activeId={activeId}
          open={sessionsOpen}
          creating={creating}
          onClose={() => setSessionsOpen(false)}
          onSelect={handleSelect}
          onNew={handleNew}
        />
      )}

      {state === "speaking" && (
        <div className="voice-strip" data-testid="speaking-strip">
          <Waveform tone="speaking" levels={speakingLevels} active label="Speaking waveform" />
          <span className="voice-strip__label">Speaking</span>
          <span className="voice-strip__hint">
            {speakingLevels && speakingLevels.length > 0 ?
               "Live audio"
              : voiceActive ?
                 "Voice reply playing — waiting for audio levels"
                : "Voice playback is not enabled in this build — live text stream."}
          </span>
          {voiceActive && voice && (
            <button
              type="button"
              className="voice-strip__action"
              aria-label="Stop speaking"
              title="Stop speaking (barge-in) — running tasks keep going"
              disabled={voice.pending}
              onClick={voice.onInterrupt}
            >
              <StopIcon />
              Stop
            </button>
          )}
        </div>
      )}

      {showingVoiceListening && voice && (
        <div className="voice-strip" data-testid="voice-listening-strip">
          <Waveform
            tone="listening"
            levels={listeningLevels}
            active
            label="Microphone input level"
          />
          <span className="voice-strip__label">
            {voiceState === "transcribing" ? "Transcribing" : "Listening"}
          </span>
          <span className="voice-strip__hint" data-testid="voice-session-hint">
            {voiceSessionHint(voice.status) ?? "Listening for speech…"}
          </span>
          <button
            type="button"
            className="voice-strip__action"
            aria-label="End voice session"
            title="End voice session"
            disabled={voice.pending}
            onClick={voice.onToggleSession}
          >
            <StopIcon />
            End
          </button>
        </div>
      )}

      {showingInterrupted && voice && (
        <div className="voice-strip" data-testid="voice-interrupted-strip">
          <Waveform tone="listening" active label="Listening after interruption" />
          <span className="voice-strip__label">Stopped</span>
          <span className="voice-strip__hint">
            {voiceSessionHint(voice.status) ?? "Stopped — you can speak again"}
          </span>
        </div>
      )}

      {voice && voiceErrorText && !voice.settingsOpen && (
        <div
          className="voice-strip voice-strip--error"
          role="alert"
          data-testid="voice-error-banner"
        >
          <span className="voice-strip__label">Voice error</span>
          <span className="voice-strip__hint" title={voiceErrorText}>
            {voiceErrorText}
          </span>
        </div>
      )}

      {voice?.settingsOpen && (
        <VoiceSettingsPanel
          status={voice.status}
          profiles={voice.profiles}
          devices={voice.devices}
          loading={voice.loading}
          pending={voice.pending}
          error={voice.error}
          onClose={voice.onToggleSettings}
          onRefresh={voice.onRefreshVoice}
          onUpdateSettings={voice.onUpdateSettings}
          onActivateProfile={voice.onActivateProfile}
          onDeactivateProfile={voice.onDeactivateProfile}
          onSelectDevice={voice.onSelectDevice}
        />
      )}

      {bannerText && (
        <div className="banner" role="alert" data-testid="error-banner">
          <span className="banner__text">{bannerText}</span>
          <button
            type="button"
            className="icon-btn icon-btn--sm"
            aria-label="Dismiss error"
            onClick={onDismissBanner}
          >
            <CloseIcon />
          </button>
        </div>
      )}

      <div className="island-panel__body">
        <div className="conversation-panel__session">
          <span className="micro">Session</span>
          <span className="conversation-panel__title" data-testid="active-session-title">
            {activeSummary?.title ?? "New session"}
          </span>
        </div>

        <Transcript
          messages={messages}
          phase={phase}
          streamRoute={streamRoute}
          streamMode={streamMode}
          streamContent={streamContent}
          onSuggestion={(text) => onDraftChange(text)}
        />
      </div>

      <footer className="island-panel__foot">
        {voice && voice.status.enabled && (
          <div className="voice-controls" data-testid="voice-controls">
            <button
              type="button"
              className={`voice-toggle${voiceActive ? " voice-toggle--active" : ""}`}
              aria-label={voiceActive ? "End voice session" : "Start voice session"}
              aria-pressed={voiceActive}
              title={
                voiceActive ?
                   "End the voice session"
                  : "Start a local voice session (push-to-talk / wake gate)"
              }
              disabled={voice.pending || !voice.status.enabled}
              onClick={voice.onToggleSession}
            >
              <MicIcon />
              {voiceActive ? "Voice on" : "Talk"}
            </button>
            <button
              type="button"
              className="voice-link"
              aria-label="Voice settings"
              aria-expanded={voice.settingsOpen}
              onClick={voice.onToggleSettings}
            >
              Voice settings
            </button>
            <span className="voice-controls__status" data-testid="voice-controls-status">
              {voiceWorkerStatusLabel(voice.status)}
            </span>
          </div>
        )}
        <ModeSelector
          override={activeOverride}
          disabled={!activeSummary}
          pending={modePending}
          onChange={onModeChange}
        />
        <Composer
          value={draft}
          onChange={onDraftChange}
          onSubmit={onSubmit}
          busy={phase !== "idle"}
          sending={sending}
          maxChars={maxChars}
        />
        <div className="island-panel__meta">
          <span>Ctrl+Shift+Space toggles SORA · Esc minimizes when ready</span>
          <button
            type="button"
            className="link-btn"
            onClick={onRefreshHealth}
            title="Re-check Ollama and the local model"
          >
            <RefreshIcon />
            {model.ready ? "Model ready" : "Recheck model"}
          </button>
        </div>
      </footer>
    </section>
  );
}
