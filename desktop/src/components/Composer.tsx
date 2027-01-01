import { useEffect, useRef, type FormEvent, type KeyboardEvent } from "react";

import { LockIcon, SendIcon } from "./Icons";

interface ComposerProps {
  value: string;
  onChange: (value: string) => void;
  onSubmit: (value: string) => void | Promise<boolean>;
  busy: boolean;
  sending: boolean;
  maxChars: number;
}

export function Composer({ value, onChange, onSubmit, busy, sending, maxChars }: ComposerProps) {
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const trimmed = value.trim();
  const tooLong = value.length > maxChars;
  const locked = busy || sending;
  const canSend = !locked && trimmed.length > 0 && !tooLong;

  useEffect(() => {
    const el = textareaRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight || 0, 180)}px`;
  }, [value]);

  const submit = () => {
    if (!canSend) return;
    void onSubmit(value);
  };

  const handleSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    submit();
  };

  const handleKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault();
      submit();
    }
  };

  return (
    <div className="composer-wrap">
      <form className={`composer${locked ? " composer--locked" : ""}`} onSubmit={handleSubmit}>
        <label className="sr-only" htmlFor="sora-composer">
          Message Sora
        </label>
        <textarea
          id="sora-composer"
          ref={textareaRef}
          className="composer__input"
          rows={1}
          value={value}
          placeholder={locked ? "Sora is responding…" : "Ask Sora anything…"}
          onChange={(event) => onChange(event.target.value)}
          onKeyDown={handleKeyDown}
          disabled={locked}
          spellCheck
          autoComplete="off"
        />
        <button
          type="submit"
          className="composer__send"
          disabled={!canSend}
          aria-label="Send message"
        >
          <span>Send</span>
          <SendIcon />
        </button>
      </form>

      <div className="composer__meta">
        <span className="composer__hint">
          <LockIcon />
          Workspace tasks and selected Windows actions are available; sensitive actions require
          approval. Keyboard and mouse automation remain disabled.
        </span>
        <span className={`composer__count${tooLong ? " composer__count--over" : ""}`}>
          {value.length.toLocaleString()} / {maxChars.toLocaleString()}
        </span>
      </div>
      <p className="sr-only" role="status">
        {tooLong ? `Message is too long. Limit is ${maxChars} characters.` : ""}
      </p>
    </div>
  );
}
