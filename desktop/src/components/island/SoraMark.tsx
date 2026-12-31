import type { AgentState } from "../../lib/types";
import { OrbitIcon } from "../Icons";

interface SoraMarkProps {
  state?: AgentState | "boot";
  size?: "sm" | "md" | "lg";
}

/**
 * The animated SORA identity mark: a small orbit glyph with a cyan core and
 * a state-driven halo. Motion is pure CSS so it also works while the window
 * is idle or reduced-motion is requested.
 */
export function SoraMark({ state = "dormant", size = "md" }: SoraMarkProps) {
  return (
    <span
      className={`sora-mark sora-mark--${size}`}
      data-state={state}
      data-testid="sora-mark"
      aria-hidden="true"
    >
      <span className="sora-mark__halo" />
      <OrbitIcon className="sora-mark__orbit" />
      <span className="sora-mark__core" />
    </span>
  );
}
