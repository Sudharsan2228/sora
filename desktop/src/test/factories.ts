import type { EventEnvelope, Message, Mode, Route } from "../lib/types";

let messageCounter = 0;
let eventCounter = 0;
let stampCounter = 0;

export function resetIds(): void {
  messageCounter = 0;
  eventCounter = 0;
  stampCounter = 0;
}

/**
 * Monotonic presence timestamp shared by the fake core and test events so
 * "newer wins" comparisons behave like the real single-clock backend.
 */
export function nextStamp(): string {
  stampCounter += 1;
  return new Date(Date.parse("2026-12-31T10:00:00.000Z") + stampCounter * 1000).toISOString();
}

export function makeMessage(overrides: Partial<Message> = {}): Message {
  messageCounter += 1;
  const id = `msg_${messageCounter}`;
  const turnId = "trn_1";
  const mode: Mode = overrides.mode ?? "casual";
  const route: Route = overrides.route ?? "converse";
  return {
    id,
    conversation_id: "cnv_1",
    turn_id: turnId,
    role: "assistant",
    content: "Hello.",
    status: "complete",
    route,
    mode,
    delivery: { mode, route, voice_profile_id: null, spoken: false },
    client_message_id: null,
    error: null,
    created_at: "2026-12-31T10:00:00.000Z",
    ...overrides,
  };
}

export function makeUserMessage(overrides: Partial<Message> = {}): Message {
  messageCounter += 1;
  return {
    id: `msg_${messageCounter}`,
    conversation_id: "cnv_1",
    turn_id: "trn_1",
    role: "user",
    content: "Hello Sora",
    status: "complete",
    route: null,
    mode: null,
    delivery: null,
    client_message_id: "client-msg",
    error: null,
    created_at: "2026-12-31T10:00:00.000Z",
    ...overrides,
  };
}

export function makeEvent(
  overrides: Partial<EventEnvelope> & Pick<EventEnvelope, "type">,
): EventEnvelope {
  eventCounter += 1;
  const { type, ...rest } = overrides;
  return {
    v: 1,
    seq: eventCounter + 2,
    ts: "2026-12-31T10:00:00.000Z",
    conversation_id: "cnv_1",
    turn_id: "trn_1",
    task_id: null,
    payload: {},
    ...rest,
    type,
  };
}
