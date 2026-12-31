import type { ConnectionStatus } from "../lib/eventStream";

const LABELS: Record<ConnectionStatus, string> = {
  connecting: "Linking",
  online: "Live",
  reconnecting: "Reconnecting",
  unauthorized: "Auth failed",
};

interface ConnectionPillProps {
  status: ConnectionStatus;
}

export function ConnectionPill({ status }: ConnectionPillProps) {
  return (
    <span className={`pill pill--${status}`} data-testid="connection-status" data-status={status}>
      <span className="pill__dot" aria-hidden="true" />
      <span className="pill__label">{LABELS[status]}</span>
    </span>
  );
}
