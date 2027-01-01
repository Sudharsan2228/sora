import { SoraMark } from "./SoraMark";

interface ReadyPillProps {
  onOpen: () => void;
}

export function ReadyPill({ onOpen }: ReadyPillProps) {
  return (
    <button
      type="button"
      className="compact-pill ready-pill"
      data-testid="ready-pill"
      aria-label="Open SORA conversation"
      title="Open SORA"
      onClick={onOpen}
    >
      <SoraMark state="activated" size="sm" />
      <span className="ready-pill__label">SORA</span>
    </button>
  );
}
