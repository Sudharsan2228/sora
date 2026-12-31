import type { CSSProperties } from "react";

interface WaveformProps {
  /** Number of bars used when no live audio levels are available. */
  bars?: number;
  /**
   * Normalised 0..1 bar heights sampled from a real MediaStream via the Web
   * Audio API. When absent the bars animate in an ambient pattern.
   */
  levels?: number[];
  active?: boolean;
  tone?: "listening" | "speaking";
  label?: string;
}

/**
 * Voice waveform. With live Web Audio levels it is genuinely audio-reactive;
 * without them (no microphone/playback stream in this build) it shows a calm
 * ambient motion and reports `data-audio="ambient"` so nothing pretends to be
 * measured audio.
 */
export function Waveform({
  bars = 7,
  levels,
  active = true,
  tone = "speaking",
  label,
}: WaveformProps) {
  const live = Array.isArray(levels) && levels.length > 0;
  const count = live ? levels.length : Math.max(1, bars);

  return (
    <span
      className={`waveform waveform--${tone}${active ? " waveform--active" : ""}`}
      data-testid="waveform"
      data-audio={live ? "live" : "ambient"}
      data-tone={tone}
      role={label ? "img" : undefined}
      aria-label={label}
      aria-hidden={label ? undefined : true}
    >
      {Array.from({ length: count }, (_, index) => {
        if (live) {
          const clamped = Math.max(0.14, Math.min(1, levels[index] ?? 0));
          return (
            <i
              key={index}
              className="waveform__bar waveform__bar--live"
              style={{ height: `${Math.round(clamped * 100)}%` }}
            />
          );
        }
        const style = { "--bar-index": index } as CSSProperties;
        return <i key={index} className="waveform__bar" style={style} />;
      })}
    </span>
  );
}
