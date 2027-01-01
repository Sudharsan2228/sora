import type { ApprovalDetail } from "../../lib/types";
import { AlertIcon, CheckIcon, CloseIcon } from "../Icons";
import { SoraMark } from "./SoraMark";

interface ApprovalPanelProps {
  approval: ApprovalDetail | null;
  /**
   * True when the prompt carries a real approval id that the core can decide.
   * Without one the buttons stay disabled so the UI never pretends a decision
   * was recorded.
   */
  actionsEnabled?: boolean;
  /** A decision request for this approval is currently in flight. */
  pending?: boolean;
  /** Why the last decision attempt for this approval was refused. */
  error?: string | null;
  onApprove?: () => void;
  onReject?: () => void;
}

/**
 * APPROVAL REQUIRED — shows the exact action SORA wants to take and offers
 * approve / reject bound to that one approval request. The decision is
 * recorded by the core's security kernel, never by the language model.
 */
export function ApprovalPanel({
  approval,
  actionsEnabled = false,
  pending = false,
  error = null,
  onApprove,
  onReject,
}: ApprovalPanelProps) {
  const title = approval?.title ?? "SORA is requesting permission";
  const summary = approval?.summary ?? "The requested action was not described.";
  const disabled = !actionsEnabled || pending;

  return (
    <section
      className="island-panel approval-panel"
      data-testid="approval-panel"
      aria-label="Approval required"
      aria-busy={pending || undefined}
    >
      <header className="island-panel__head" data-island-drag>
        <div className="island-panel__id">
          <SoraMark state="approval_required" size="md" />
          <div className="island-panel__titles">
            <span className="island-panel__name">SORA</span>
            <span className="island-panel__state island-panel__state--warn" data-testid="agent-state-label">
              <AlertIcon />
              Approval required
            </span>
          </div>
        </div>
        {approval?.risk && (
          <span className="risk-badge" data-testid="approval-risk">
            Risk · {approval.risk}
          </span>
        )}
      </header>

      <div className="approval-panel__body">
        <span className="micro">Requested action</span>
        <h2 data-testid="approval-title">{title}</h2>
        {summary && (
          <p className="approval-panel__summary" data-testid="approval-summary">
            {summary}
          </p>
        )}
        {approval?.capability && (
          <p className="approval-panel__scope" data-testid="approval-capability">
            Capability · {approval.capability}
          </p>
        )}
        {approval?.arguments && Object.keys(approval.arguments).length > 0 && (
          <pre className="approval-panel__scope" data-testid="approval-arguments">
            {JSON.stringify(approval.arguments, null, 2)}
          </pre>
        )}
        {approval?.expiresAt && (
          <p className="approval-panel__scope" data-testid="approval-expiry">
            Expires · {approval.expiresAt}
          </p>
        )}
        {error && (
          <p className="approval-panel__error" role="alert" data-testid="approval-error">
            {error}
          </p>
        )}
      </div>

      <footer className="approval-panel__actions">
        <button
          type="button"
          className="ghost-btn approval-panel__reject"
          disabled={disabled}
          onClick={onReject}
        >
          <CloseIcon />
          Reject
        </button>
        <button
          type="button"
          className="primary-btn approval-panel__approve"
          disabled={disabled}
          onClick={onApprove}
        >
          <CheckIcon />
          Approve
        </button>
      </footer>

      {pending && (
        <p className="approval-panel__note" data-testid="approval-pending" role="status">
          Recording your decision…
        </p>
      )}
      {!actionsEnabled && (
        <p className="approval-panel__note" data-testid="approval-note">
          Approve and reject are unavailable because this prompt has no actionable approval request.
        </p>
      )}
    </section>
  );
}
