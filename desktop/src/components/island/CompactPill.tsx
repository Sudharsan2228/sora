import { CheckIcon } from "../Icons";
import { SoraMark } from "./SoraMark";

interface CompletedPillProps {
  onOpen: () => void;
}

/**
 * COMPLETED: a compact pill with a success indicator that smoothly contracts
 * from the conversation panel. Activating it reopens the conversation (the
 * core allows activation from completed/error).
 */
export function CompletedPill({ onOpen }: CompletedPillProps) {
  return (
    <button
      type="button"
      className="compact-pill completed-pill"
      data-testid="completed-pill"
      aria-label="SORA finished — open conversation"
      onClick={onOpen}
    >
      <SoraMark state="completed" size="sm" />
      <span className="completed-pill__check" aria-hidden="true">
        <CheckIcon />
      </span>
      <span className="compact-pill__copy">
        <span className="compact-pill__title">Done</span>
        <span className="compact-pill__sub">Reply ready</span>
      </span>
    </button>
  );
}
