import type { TurnError } from "../../lib/types";
import { AlertIcon, CloseIcon } from "../Icons";
import { SoraMark } from "./SoraMark";

interface ErrorPanelProps {
  /** Short headline, e.g. "Something went wrong". */
  title?: string;
  message: string;
  /** Concise recovery guidance derived from the error code. */
  hint: string;
  errorCode?: string | null;
  /** Primary recovery action (retry / reopen conversation). */
  actionLabel?: string;
  onAction?: () => void;
  /** Optional dismiss (absent for boot failures that must be retried). */
  onDismiss?: () => void;
  dismissLabel?: string;
  testId?: string;
}

/**
 * ERROR: concise error message plus recovery information. Shared by the
 * presence `error` state and by desktop boot failures.
 */
export function ErrorPanel({
  title = "Something went wrong",
  message,
  hint,
  errorCode,
  actionLabel,
  onAction,
  onDismiss,
  dismissLabel = "Dismiss",
  testId = "error-pill",
}: ErrorPanelProps) {
  return (
    <section
      className="island-panel error-panel"
      data-testid={testId}
      role="alert"
      aria-label={title}
    >
      <header className="island-panel__head" data-island-drag>
        <div className="island-panel__id">
          <SoraMark state="error" size="sm" />
          <span className="island-panel__name">SORA</span>
          <span className="island-panel__state island-panel__state--error">{title}</span>
        </div>
        {onDismiss && (
          <button
            type="button"
            className="icon-btn"
            aria-label="Close error"
            onClick={onDismiss}
          >
            <CloseIcon />
          </button>
        )}
      </header>

      <div className="error-panel__body">
        <span className="error-panel__icon" aria-hidden="true">
          <AlertIcon />
        </span>
        <div className="error-panel__text">
          <p className="error-panel__message" data-testid="error-message">
            {message}
          </p>
          <p className="error-panel__hint" data-testid="error-hint">
            {hint}
          </p>
          {errorCode && <span className="error-panel__code">{errorCode}</span>}
        </div>
      </div>

      {(onAction || onDismiss) && (
        <footer className="error-panel__actions">
          {onAction && actionLabel && (
            <button type="button" className="primary-btn" onClick={onAction}>
              {actionLabel}
            </button>
          )}
          {onDismiss && (
            <button type="button" className="ghost-btn" onClick={onDismiss}>
              {dismissLabel}
            </button>
          )}
        </footer>
      )}
    </section>
  );
}

interface PresenceErrorPanelProps {
  error: TurnError | null;
  hint: string;
  onOpenConversation: () => void;
  onDismiss: () => void;
}

/** ERROR while the core is reachable: reopen the conversation or dismiss. */
export function PresenceErrorPanel({
  error,
  hint,
  onOpenConversation,
  onDismiss,
}: PresenceErrorPanelProps) {
  return (
    <ErrorPanel
      title="Something went wrong"
      message={error?.message ?? "SORA could not finish that request."}
      hint={hint}
      errorCode={error?.code}
      actionLabel="Open conversation"
      onAction={onOpenConversation}
      onDismiss={onDismiss}
      testId="error-pill"
    />
  );
}
