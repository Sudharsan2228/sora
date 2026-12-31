import { beforeEach, describe, expect, it } from "vitest";

import { makeEvent, makeMessage, makeUserMessage, resetIds } from "../test/factories";
import {
  currentObjective,
  initialUiState,
  uiReducer,
  type UiAction,
  type UiState,
} from "./eventReducer";
import type { ConversationDetail, EventEnvelope } from "./types";

function detail(overrides: Partial<ConversationDetail> = {}): ConversationDetail {
  return {
    id: "cnv_1",
    title: "Test session",
    mode_override: null,
    created_at: "2026-12-31T10:00:00.000Z",
    updated_at: "2026-12-31T10:00:00.000Z",
    messages: [],
    last_event_seq: 0,
    ...overrides,
  };
}

function loaded(detailOverrides: Partial<ConversationDetail> = {}): UiState {
  return uiReducer(initialUiState, { type: "conversation.loaded", detail: detail(detailOverrides) });
}

function apply(state: UiState, ...actions: UiAction[]): UiState {
  return actions.reduce(uiReducer, state);
}

function send(state: UiState, ...events: EventEnvelope[]): UiState {
  return apply(
    state,
    ...events.map((event): UiAction => ({ type: "server.event", event })),
  );
}

beforeEach(() => {
  resetIds();
});

describe("uiReducer streaming lifecycle", () => {
  it("moves from thinking to responding to idle across a full turn", () => {
    const user = makeUserMessage({ id: "msg_u", turn_id: "trn_1", content: "Hi Sora" });
    const assistant = makeMessage({
      id: "msg_a",
      turn_id: "trn_1",
      content: "Hello, friend.",
      mode: "focus",
      route: "converse",
    });

    let state = loaded();
    state = apply(state, { type: "message.accepted", userMessage: user, turnId: "trn_1" });
    expect(state.phase).toBe("thinking");
    expect(state.streamTurnId).toBe("trn_1");
    expect(state.messages).toEqual([user]);

    state = send(
      state,
      makeEvent({ type: "message.created", seq: 2, payload: { message: user } }),
      makeEvent({ type: "turn.started", seq: 3, payload: { message_id: "msg_u" } }),
    );
    // The message.created echo must not duplicate the optimistic/HTTP user message.
    expect(state.messages).toHaveLength(1);
    expect(state.phase).toBe("thinking");

    state = send(
      state,
      makeEvent({ type: "assistant.started", seq: 4, payload: { mode: "focus", route: "converse" } }),
      makeEvent({ type: "assistant.delta", seq: 5, payload: { delta: "Hello, " } }),
      makeEvent({ type: "assistant.delta", seq: 6, payload: { delta: "friend." } }),
    );
    expect(state.phase).toBe("responding");
    expect(state.streamMode).toBe("focus");
    expect(state.streamRoute).toBe("converse");
    expect(state.streamContent).toBe("Hello, friend.");
    expect(state.messages).toHaveLength(1);

    state = send(
      state,
      makeEvent({ type: "assistant.completed", seq: 7, payload: { message: assistant } }),
    );
    expect(state.phase).toBe("idle");
    expect(state.streamTurnId).toBeNull();
    expect(state.streamMode).toBeNull();
    expect(state.streamRoute).toBeNull();
    expect(state.streamContent).toBe("");
    expect(state.messages.map((message) => message.id)).toEqual(["msg_u", "msg_a"]);
    expect(state.messages[1]?.content).toBe("Hello, friend.");
    expect(state.lastError).toBeNull();
  });

  it("does not regress when events arrive before the HTTP acceptance", () => {
    const user = makeUserMessage({ id: "msg_u", turn_id: "trn_9" });
    let state = loaded();
    state = send(
      state,
      makeEvent({ type: "message.created", seq: 2, turn_id: "trn_9", payload: { message: user } }),
      makeEvent({ type: "turn.started", seq: 3, turn_id: "trn_9", payload: {} }),
      makeEvent({
        type: "assistant.delta",
        seq: 4,
        turn_id: "trn_9",
        payload: { delta: "Hi" },
      }),
    );
    expect(state.phase).toBe("responding");
    expect(state.streamContent).toBe("Hi");

    state = apply(state, { type: "message.accepted", userMessage: user, turnId: "trn_9" });
    expect(state.phase).toBe("responding");
    expect(state.streamContent).toBe("Hi");
    expect(state.messages).toHaveLength(1);
  });

  it("stays idle when a fast turn finishes before the HTTP acceptance arrives", () => {
    const user = makeUserMessage({ id: "msg_u", turn_id: "trn_fast" });
    const assistant = makeMessage({ id: "msg_a", turn_id: "trn_fast", content: "Quick reply." });
    let state = loaded();
    state = send(
      state,
      makeEvent({ type: "message.created", turn_id: "trn_fast", payload: { message: user } }),
      makeEvent({ type: "turn.started", turn_id: "trn_fast", payload: {} }),
      makeEvent({
        type: "assistant.started",
        turn_id: "trn_fast",
        payload: { mode: "casual", route: "converse" },
      }),
      makeEvent({ type: "assistant.delta", turn_id: "trn_fast", payload: { delta: "Quick reply." } }),
      makeEvent({
        type: "assistant.completed",
        turn_id: "trn_fast",
        payload: { message: assistant },
      }),
    );
    expect(state.phase).toBe("idle");
    expect(state.streamTurnId).toBeNull();

    // The acceptance now arrives late; it must not reopen the settled turn.
    state = apply(state, { type: "message.accepted", userMessage: user, turnId: "trn_fast" });
    expect(state.phase).toBe("idle");
    expect(state.streamTurnId).toBeNull();
    expect(state.messages.map((message) => message.id)).toEqual(["msg_u", "msg_a"]);

    // A replayed start for a settled turn is ignored too.
    state = send(
      state,
      makeEvent({ type: "turn.started", turn_id: "trn_fast", seq: 99, payload: {} }),
    );
    expect(state.phase).toBe("idle");
    expect(state.streamTurnId).toBeNull();
  });

  it("does not reopen a turn that failed before its acceptance arrived", () => {
    const user = makeUserMessage({ id: "msg_u", turn_id: "trn_bad" });
    let state = loaded();
    state = send(
      state,
      makeEvent({ type: "message.created", turn_id: "trn_bad", payload: { message: user } }),
      makeEvent({
        type: "turn.failed",
        turn_id: "trn_bad",
        payload: { error: { code: "MODEL_UNAVAILABLE", message: "Ollama is down.", retryable: true } },
      }),
    );
    expect(state.phase).toBe("idle");
    expect(state.lastError?.code).toBe("MODEL_UNAVAILABLE");

    state = apply(state, { type: "message.accepted", userMessage: user, turnId: "trn_bad" });
    expect(state.phase).toBe("idle");
    expect(state.streamTurnId).toBeNull();
    expect(state.lastError?.code).toBe("MODEL_UNAVAILABLE");
    expect(state.messages.map((message) => message.id)).toEqual(["msg_u"]);
  });

  it("ignores deltas, starts and deltas from other turns while one is streaming", () => {
    let state = loaded();
    state = apply(state, {
      type: "message.accepted",
      userMessage: makeUserMessage({ turn_id: "trn_2" }),
      turnId: "trn_2",
    });
    expect(state.streamTurnId).toBe("trn_2");

    state = send(
      state,
      makeEvent({ type: "turn.started", turn_id: "trn_1", seq: 2, payload: {} }),
      makeEvent({
        type: "assistant.started",
        turn_id: "trn_1",
        seq: 3,
        payload: { mode: "excited", route: "converse" },
      }),
      makeEvent({ type: "assistant.delta", turn_id: "trn_1", seq: 4, payload: { delta: "stale" } }),
    );
    expect(state.streamTurnId).toBe("trn_2");
    expect(state.phase).toBe("thinking");
    expect(state.streamContent).toBe("");
    expect(state.streamMode).toBeNull();

    state = send(
      state,
      makeEvent({ type: "assistant.delta", turn_id: "trn_2", seq: 5, payload: { delta: "fresh" } }),
    );
    expect(state.streamContent).toBe("fresh");
  });

  it("ignores events for a conversation that is not active", () => {
    const state = loaded();
    const next = send(
      state,
      makeEvent({ type: "message.created", conversation_id: "cnv_other", payload: { message: makeUserMessage({ conversation_id: "cnv_other" }) } }),
      makeEvent({ type: "turn.started", conversation_id: "cnv_other", payload: {} }),
      makeEvent({ type: "assistant.delta", conversation_id: "cnv_other", payload: { delta: "hi" } }),
      makeEvent({ type: "turn.failed", conversation_id: "cnv_other", payload: { error: { message: "nope" } } }),
    );
    expect(next).toBe(state);
  });

  it("still upserts a completed message whose turn is not the tracked stream", () => {
    let state = loaded();
    state = apply(state, {
      type: "message.accepted",
      userMessage: makeUserMessage({ turn_id: "trn_2" }),
      turnId: "trn_2",
    });
    const completed = makeMessage({ id: "msg_other", turn_id: "trn_1", content: "Earlier reply." });
    state = send(
      state,
      makeEvent({
        type: "assistant.completed",
        turn_id: "trn_1",
        seq: 2,
        payload: { message: completed },
      }),
    );
    expect(state.streamTurnId).toBe("trn_2");
    expect(state.phase).toBe("thinking");
    expect(state.messages.map((message) => message.id)).toContain("msg_other");
  });

  it("stores a background task completion as a second assistant message on the same turn", () => {
    const user = makeUserMessage({ id: "msg_u", turn_id: "trn_task", content: "Delete old.txt" });
    const waiting = makeMessage({
      id: "msg_waiting",
      turn_id: "trn_task",
      content: "I need approval before I can delete old.txt.",
      route: "task",
      mode: "focus",
      delivery: {
        mode: "focus",
        route: "task",
        objective: "Delete old.txt",
        task_id: "tsk_1",
        task_status: "awaiting_approval",
        task_execution_enabled: true,
        task_final: false,
        voice_profile_id: null,
        spoken: false,
      },
    });
    const finished = makeMessage({
      id: "msg_finished",
      turn_id: "trn_task",
      content: "Done. I deleted old.txt and verified it is gone.",
      route: "task",
      mode: "focus",
      delivery: {
        mode: "focus",
        route: "task",
        objective: "Delete old.txt",
        task_id: "tsk_1",
        task_status: "completed",
        task_execution_enabled: true,
        task_final: true,
        voice_profile_id: null,
        spoken: false,
      },
    });
    let state = loaded();
    state = apply(state, { type: "message.accepted", userMessage: user, turnId: "trn_task" });
    state = send(
      state,
      makeEvent({ type: "turn.started", turn_id: "trn_task", seq: 2, payload: {} }),
      makeEvent({
        type: "assistant.started",
        turn_id: "trn_task",
        seq: 3,
        payload: { mode: "focus", route: "task" },
      }),
      makeEvent({
        type: "assistant.delta",
        turn_id: "trn_task",
        seq: 4,
        payload: { delta: waiting.content },
      }),
      makeEvent({
        type: "assistant.completed",
        turn_id: "trn_task",
        seq: 5,
        task_id: "tsk_1",
        payload: { message: waiting },
      }),
    );
    expect(state.phase).toBe("idle");
    expect(state.streamTurnId).toBeNull();
    expect(state.messages.map((message) => message.id)).toEqual(["msg_u", "msg_waiting"]);

    // Later, after approval, the task finishes in the background. Its delta
    // must not reopen a live stream on the settled turn.
    state = send(
      state,
      makeEvent({
        type: "assistant.delta",
        turn_id: "trn_task",
        seq: 6,
        task_id: "tsk_1",
        payload: { delta: finished.content },
      }),
    );
    expect(state.phase).toBe("idle");
    expect(state.streamTurnId).toBeNull();
    expect(state.streamContent).toBe("");
    expect(state.messages).toHaveLength(2);

    state = send(
      state,
      makeEvent({
        type: "assistant.completed",
        turn_id: "trn_task",
        seq: 7,
        task_id: "tsk_1",
        payload: { message: finished },
      }),
    );
    expect(state.phase).toBe("idle");
    expect(state.messages.map((message) => message.id)).toEqual([
      "msg_u",
      "msg_waiting",
      "msg_finished",
    ]);
    expect(state.messages[1]?.delivery?.task_final).toBe(false);
    expect(state.messages[2]?.delivery?.task_final).toBe(true);
    expect(state.settledTurns).toContain("trn_task");
    expect(state.lastError).toBeNull();

    // A duplicate completion event (reconnect replay) is deduplicated by id.
    state = send(
      state,
      makeEvent({
        type: "assistant.completed",
        turn_id: "trn_task",
        seq: 8,
        task_id: "tsk_1",
        payload: { message: finished },
      }),
    );
    expect(state.messages).toHaveLength(3);
  });
});

describe("uiReducer failures and snapshots", () => {
  it("records a failed turn, keeps the partial error bubble, and clears on dismissal", () => {
    const user = makeUserMessage({ id: "msg_u" });
    const failed = makeMessage({
      id: "msg_failed",
      content: "Partial answer",
      status: "error",
      route: null,
      mode: "casual",
      error: { code: "MODEL_UNAVAILABLE", message: "Ollama is not running.", retryable: true },
    });
    let state = loaded();
    state = apply(state, { type: "message.accepted", userMessage: user, turnId: "trn_1" });
    state = send(
      state,
      makeEvent({ type: "turn.started", seq: 2 }),
      makeEvent({ type: "assistant.started", seq: 3, payload: { mode: "casual", route: "converse" } }),
      makeEvent({ type: "assistant.delta", seq: 4, payload: { delta: "Partial answer" } }),
      makeEvent({
        type: "turn.failed",
        seq: 5,
        payload: {
          error: { code: "MODEL_UNAVAILABLE", message: "Ollama is not running.", retryable: true },
          message: failed,
        },
      }),
    );

    expect(state.phase).toBe("idle");
    expect(state.streamContent).toBe("");
    expect(state.lastError).toEqual({
      code: "MODEL_UNAVAILABLE",
      message: "Ollama is not running.",
      retryable: true,
    });
    expect(state.messages.map((message) => message.id)).toEqual(["msg_u", "msg_failed"]);

    state = apply(state, { type: "error.dismissed" });
    expect(state.lastError).toBeNull();
    expect(state.messages).toHaveLength(2);
  });

  it("handles turn.failed with no persisted message and a malformed error", () => {
    let state = loaded();
    state = apply(state, { type: "message.accepted", userMessage: makeUserMessage(), turnId: "trn_1" });
    state = send(
      state,
      makeEvent({ type: "turn.failed", seq: 2, payload: { error: null, message: null } }),
    );
    expect(state.phase).toBe("idle");
    expect(state.messages).toHaveLength(1);
    expect(state.lastError).toEqual({
      code: "TURN_FAILED",
      message: "The turn failed without a detailed error.",
      retryable: true,
    });
  });

  it("only lets an in-progress failure end the matching tracked turn", () => {
    let state = loaded();
    state = apply(state, { type: "message.accepted", userMessage: makeUserMessage(), turnId: "trn_2" });
    const staleFailed = makeMessage({ id: "msg_stale", turn_id: "trn_1", status: "error" });
    state = send(
      state,
      makeEvent({
        type: "turn.failed",
        turn_id: "trn_1",
        seq: 2,
        payload: { error: { message: "old failure" }, message: staleFailed },
      }),
    );
    // The stale error bubble is stored, but the active turn keeps streaming.
    expect(state.phase).toBe("thinking");
    expect(state.streamTurnId).toBe("trn_2");
    expect(state.lastError).toBeNull();
    expect(state.messages.map((message) => message.id)).toContain("msg_stale");
  });

  it("ignores malformed payloads without throwing", () => {
    let state = loaded();
    state = apply(state, { type: "message.accepted", userMessage: makeUserMessage(), turnId: "trn_1" });
    state = send(
      state,
      makeEvent({ type: "message.created", seq: 2, payload: { message: { id: 42 } } }),
      makeEvent({ type: "assistant.started", seq: 3, payload: { mode: "not-a-mode", route: 7 } }),
      makeEvent({ type: "assistant.delta", seq: 4, payload: { delta: 12 } }),
    );
    expect(state.phase).toBe("responding");
    expect(state.streamMode).toBeNull();
    expect(state.streamRoute).toBeNull();
    expect(state.streamContent).toBe("");
    expect(state.messages).toHaveLength(1);

    // A completion with an unusable message still ends the live stream, but
    // nothing is upserted into the transcript.
    state = send(
      state,
      makeEvent({ type: "assistant.completed", seq: 5, payload: { message: "nope" } }),
    );
    expect(state.phase).toBe("idle");
    expect(state.streamTurnId).toBeNull();
    expect(state.messages).toHaveLength(1);
  });

  it("replaces stream state from a REST snapshot and records send failures", () => {
    let state = loaded();
    state = apply(state, {
      type: "message.accepted",
      userMessage: makeUserMessage({ turn_id: "trn_1" }),
      turnId: "trn_1",
    });
    expect(state.phase).toBe("thinking");

    const snapshot = detail({
      id: "cnv_2",
      title: "Other",
      messages: [makeMessage({ id: "msg_saved", conversation_id: "cnv_2", content: "Saved." })],
    });
    state = apply(state, { type: "conversation.loaded", detail: snapshot });
    expect(state.activeConversationId).toBe("cnv_2");
    expect(state.messages.map((message) => message.id)).toEqual(["msg_saved"]);
    expect(state.phase).toBe("idle");
    expect(state.streamTurnId).toBeNull();
    expect(state.streamContent).toBe("");

    state = apply(state, {
      type: "send.failed",
      error: { code: "CORE_UNREACHABLE", message: "Core is offline.", retryable: true },
    });
    expect(state.lastError?.code).toBe("CORE_UNREACHABLE");
    expect(state.messages).toHaveLength(1);

    // A message.accepted for another conversation must not leak into this one.
    state = apply(state, {
      type: "message.accepted",
      userMessage: makeUserMessage({ conversation_id: "cnv_1" }),
      turnId: "trn_9",
    });
    expect(state.messages).toHaveLength(1);
    expect(state.phase).toBe("idle");
  });
});

describe("currentObjective", () => {
  it("returns the most recent captured task objective only", () => {
    expect(currentObjective([])).toBeNull();
    expect(
      currentObjective([
        makeMessage({ role: "assistant", route: "task", delivery: { objective: "First objective" } }),
        makeMessage({ role: "assistant", route: "converse", delivery: { mode: "casual" } }),
      ]),
    ).toBe("First objective");
    expect(
      currentObjective([
        makeMessage({ role: "assistant", route: "task", delivery: { objective: "First" } }),
        makeMessage({ role: "assistant", route: "task", delivery: { objective: "Second" } }),
      ]),
    ).toBe("Second");
    expect(
      currentObjective([makeMessage({ role: "assistant", route: "task", delivery: { objective: "" } })]),
    ).toBeNull();
  });
});
