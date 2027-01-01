import { useEffect, useRef } from "react";

import type { TurnPhase } from "../lib/eventReducer";
import { formatClock, modeLabel, routeLabel, taskDeliveryLabel } from "../lib/format";
import type { Message, Mode, Route } from "../lib/types";
import { OrbitIcon } from "./Icons";

const SUGGESTIONS = [
  "Explain how SQLite WAL mode works.",
  "Help me think through a tricky decision.",
  "What can you do in this build?",
];

interface TranscriptProps {
  messages: Message[];
  phase: TurnPhase;
  streamRoute: Route | null;
  streamMode: Mode | null;
  streamContent: string;
  onSuggestion: (text: string) => void;
}

function MessageItem({ message }: { message: Message }) {
  const isUser = message.role === "user";
  const isError = message.status === "error";
  const isTask = message.route === "task";
  // Phase 1 task captures were never executed; Phase 2 task messages report
  // the real terminal status from their delivery metadata.
  const taskNotExecuted = isTask && message.delivery?.task_execution_enabled === false;
  const routeChip = isTask ?
     taskDeliveryLabel(message.delivery)
    : isError ?
       "Turn failed"
      : routeLabel(message.route);

  return (
    <article
      className={`msg ${isUser ? "msg--user" : "msg--assistant"}${isError ? " msg--error" : ""}${
        isTask ? " msg--task" : ""
      }`}
      data-testid="message"
      data-role={message.role}
      data-status={message.status}
    >
      <header className="msg__head">
        <span className="msg__author">{isUser ? "You" : "Sora"}</span>
        {!isUser && message.mode && <span className="tag tag--mode">{modeLabel(message.mode)}</span>}
        {!isUser && routeChip && (
          <span className={`tag${isTask ? " tag--task" : isError ? " tag--error" : ""}`}>
            {routeChip}
          </span>
        )}
        <time className="msg__time" dateTime={message.created_at}>
          {formatClock(message.created_at)}
        </time>
      </header>

      {message.content && <div className="msg__body">{message.content}</div>}
      {!!message.delivery?.memory_sources?.length && (
        <footer className="msg__foot">
          Memory context: {message.delivery.memory_sources.map((item) => item.label).join(", ")}
        </footer>
      )}

      {isError && message.error && (
        <div className="msg__failure" role="note">
          <span className="msg__failure-code">{message.error.code}</span>
          <span className="msg__failure-text">{message.error.message}</span>
          {message.error.retryable && <span className="msg__failure-retry">Retryable</span>}
        </div>
      )}

      {taskNotExecuted && (
        <footer className="msg__foot">Execution disabled in this build. No actions were performed.</footer>
      )}
    </article>
  );
}

export function Transcript({
  messages,
  phase,
  streamRoute,
  streamMode,
  streamContent,
  onSuggestion,
}: TranscriptProps) {
  const scrollRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const el = scrollRef.current;
    if (el) {
      el.scrollTop = el.scrollHeight;
    }
  }, [messages.length, streamContent, phase]);

  const isEmpty = messages.length === 0 && phase === "idle";

  return (
    <div className="transcript" ref={scrollRef} data-testid="transcript">
      {isEmpty ? (
        <div className="standby">
          <div className="standby__ring" aria-hidden="true">
            <OrbitIcon />
          </div>
          <p className="micro standby__eyebrow">Local core · ready</p>
          <h2 className="standby__title">Ask SORA anything.</h2>
          <p className="standby__copy">
            Type a question or think out loud. SORA can run workspace tasks and selected Windows
            actions. Sensitive actions require approval; keyboard and mouse automation remain
            disabled.
          </p>
          <div className="standby__prompts" aria-label="Suggested prompts">
            {SUGGESTIONS.map((suggestion) => (
              <button
                key={suggestion}
                type="button"
                className="prompt-chip"
                onClick={() => onSuggestion(suggestion)}
              >
                {suggestion}
              </button>
            ))}
          </div>
        </div>
      ) : (
        <div className="transcript__list" aria-live="polite">
          {messages.map((message) => (
            <MessageItem key={message.id} message={message} />
          ))}

          {phase !== "idle" && (
            <article
              className="msg msg--assistant msg--streaming"
              data-testid="streaming-message"
              aria-live="polite"
            >
              <header className="msg__head">
                <span className="msg__author">Sora</span>
                {streamMode && <span className="tag tag--mode">{modeLabel(streamMode)}</span>}
                {streamRoute && (
                  <span className={`tag${streamRoute === "task" ? " tag--task" : ""}`}>
                    {routeLabel(streamRoute)}
                  </span>
                )}
                <span className="msg__live">
                  <span className="live-dot" aria-hidden="true" />
                  Live
                </span>
              </header>

              {phase === "thinking" ? (
                <div className="thinking">
                  <span className="dots" aria-hidden="true">
                    <i />
                    <i />
                    <i />
                  </span>
                  <span>Deciding how to handle this…</span>
                </div>
              ) : streamContent ? (
                <div className="msg__body">
                  {streamContent}
                  <span className="cursor" aria-hidden="true" />
                </div>
              ) : (
                <div className="thinking">
                  <span className="dots" aria-hidden="true">
                    <i />
                    <i />
                    <i />
                  </span>
                  <span>Composing a reply…</span>
                </div>
              )}
            </article>
          )}
        </div>
      )}
    </div>
  );
}
