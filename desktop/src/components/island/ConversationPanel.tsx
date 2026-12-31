import { useEffect, useState } from "react";

import type { TurnPhase } from "../../lib/eventReducer";
import type { ConnectionStatus } from "../../lib/eventStream";
import type {
  ConversationSummary,
  Health,
  Message,
  Mode,
  ModeOverride,
  Route,
} from "../../lib/types";
import { Composer } from "../Composer";
import { ConnectionPill } from "../ConnectionPill";
import { CloseIcon, MenuIcon, RefreshIcon } from "../Icons";
import { ModeSelector } from "../ModeSelector";
import { Sidebar } from "../Sidebar";
import { Transcript } from "../Transcript";
import { SoraMark } from "./SoraMark";
import { Waveform } from "./Waveform";

export type ConversationAgentState = "activated" | "thinking" | "speaking";

interface ConversationPanelProps {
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
  /** Live Web Audio levels when a real voice stream exists (none yet). */
  audioLevels?: number[];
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
  const busy = state === "thinking" || state === "speaking";
  const model = modelStatus(health);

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
          <Waveform tone="speaking" levels={audioLevels} active label="Speaking waveform" />
          <span className="voice-strip__label">Speaking</span>
          <span className="voice-strip__hint">
            {audioLevels && audioLevels.length > 0 ?
               "Live audio"
              : "Voice playback is not enabled in this build — live text stream."}
          </span>
        </div>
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
