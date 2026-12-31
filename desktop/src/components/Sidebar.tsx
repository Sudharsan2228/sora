import { formatWhen, modeLabel } from "../lib/format";
import type { ConversationSummary } from "../lib/types";
import { CloseIcon, PlusIcon } from "./Icons";

interface SidebarProps {
  conversations: ConversationSummary[];
  activeId: string | null;
  open: boolean;
  creating: boolean;
  onClose: () => void;
  onSelect: (id: string) => void;
  onNew: () => void;
}

/**
 * Sessions popover shown inside the expanded conversation panel. It replaces
 * the old full-page sidebar: the island stays the single surface.
 */
export function Sidebar({
  conversations,
  activeId,
  open,
  creating,
  onClose,
  onSelect,
  onNew,
}: SidebarProps) {
  if (!open) return null;
  return (
    <aside className="sessions" aria-label="Sessions" data-testid="sessions-menu">
      <header className="sessions__head">
        <span className="micro">Sessions</span>
        <button type="button" className="icon-btn icon-btn--sm" aria-label="Close sessions" onClick={onClose}>
          <CloseIcon />
        </button>
      </header>

      <button type="button" className="sessions__new" onClick={onNew} disabled={creating}>
        <PlusIcon />
        <span>{creating ? "Creating…" : "New session"}</span>
      </button>

      <ul className="sessions__list">
        {conversations.map((conversation) => {
          const active = conversation.id === activeId;
          return (
            <li key={conversation.id}>
              <button
                type="button"
                className={`sessions__item${active ? " sessions__item--active" : ""}`}
                aria-current={active ? "true" : undefined}
                onClick={() => onSelect(conversation.id)}
              >
                <span className="sessions__title">{conversation.title}</span>
                <span className="sessions__meta">
                  {modeLabel(conversation.mode_override) || "Auto"} · {formatWhen(conversation.updated_at)}
                </span>
              </button>
            </li>
          );
        })}
      </ul>
    </aside>
  );
}
