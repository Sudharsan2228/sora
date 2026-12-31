import { MicIcon } from "../Icons";
import { SoraMark } from "./SoraMark";
import { Waveform } from "./Waveform";

/**
 * LISTENING: compact pill with the animated microphone waveform and a mic
 * activity indicator. Driven by the core's `agent.state: listening`, which the
 * voice worker will publish once voice capture exists.
 */
export function ListeningPill() {
  return (
    <div
      className="compact-pill listening-pill"
      data-testid="listening-pill"
      data-island-drag
      role="status"
      aria-live="polite"
    >
      <SoraMark state="listening" size="sm" />
      <span className="listening-pill__mic" data-testid="mic-indicator" title="Microphone active">
        <MicIcon />
        <i aria-hidden="true" />
      </span>
      <Waveform tone="listening" bars={7} label="Microphone input level" />
      <span className="compact-pill__copy">
        <span className="compact-pill__title">Listening</span>
        <span className="compact-pill__sub">Speak — SORA is capturing your voice</span>
      </span>
    </div>
  );
}
