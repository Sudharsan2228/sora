import { MicIcon, StopIcon } from "../Icons";
import { SoraMark } from "./SoraMark";
import { Waveform } from "./Waveform";

interface ListeningPillProps {
  /** `transcribing` is shown while the local recognizer finalizes speech. */
  state?: "listening" | "transcribing";
  /** Live partial transcript published by the Core (`voice.transcript`). */
  partial?: string;
  /** Real input levels derived from `voice.level` events (absent = ambient). */
  levels?: number[];
  /** True right after barge-in / manual stop, until new speech arrives. */
  interrupted?: boolean;
  /** Ends the active voice session from the compact pill. */
  onStop?: () => void;
}

/**
 * LISTENING / TRANSCRIBING: compact pill with the microphone waveform and a mic
 * activity indicator. Driven by the Core's `agent.state: listening` and the
 * Voice Worker session, with live partial transcripts and measured input
 * levels when the worker publishes them.
 */
export function ListeningPill({
  state = "listening",
  partial,
  levels,
  interrupted = false,
  onStop,
}: ListeningPillProps) {
  const transcribing = state === "transcribing" && !interrupted;
  const partialText = partial?.trim() ?? "";
  const voiceState = interrupted ? "interrupted" : state;
  const subtitle = partialText ?
     `“${partialText}”`
    : interrupted ?
       "Stopped — speak again when ready"
      : transcribing ?
         "Transcribing locally with whisper.cpp…"
        : "Speak — SORA is capturing your voice";
  const title = interrupted ? "Listening" : transcribing ? "Transcribing" : "Listening";
  const micTitle = interrupted ?
     "Stopped after interruption"
    : transcribing ?
       "Transcribing speech"
      : "Microphone active";

  return (
    <div
      className="compact-pill listening-pill"
      data-testid="listening-pill"
      data-voice-state={voiceState}
      data-island-drag
      role="status"
      aria-live="polite"
    >
      <SoraMark state="listening" size="sm" />
      <span className="listening-pill__mic" data-testid="mic-indicator" title={micTitle}>
        <MicIcon />
        <i aria-hidden="true" />
      </span>
      <Waveform tone="listening" bars={7} levels={levels} label="Microphone input level" />
      <span className="compact-pill__copy">
        <span className="compact-pill__title">{title}</span>
        <span className="compact-pill__sub" data-testid="listening-subtitle">
          {subtitle}
        </span>
      </span>
      {onStop && (
        <button
          type="button"
          className="listening-pill__stop"
          aria-label="End voice session"
          title="End voice session"
          onClick={onStop}
        >
          <StopIcon />
        </button>
      )}
    </div>
  );
}
