import { describe, expect, it } from "vitest";

import {
  INITIAL_PRESENCE,
  islandPresentation,
  isActivatable,
  isAgentState,
  isBusyState,
  isDismissable,
  parseApprovalDetail,
  parseTaskDetail,
  parseTurnError,
  presenceFromEventPayload,
  presenceFromWire,
  recoveryHint,
  STATE_LABELS,
} from "./island";
import { AGENT_STATES, type AgentState, type Presence } from "./types";

function presence(state: AgentState, detail: Record<string, unknown> = {}): Presence {
  return { state, detail, conversationId: null, turnId: null, since: "2026-12-31T10:00:00.000Z" };
}

describe("island presentation contract", () => {
  it("covers the full backend state contract", () => {
    expect(AGENT_STATES).toEqual([
      "dormant",
      "activated",
      "listening",
      "thinking",
      "speaking",
      "executing",
      "approval_required",
      "completed",
      "error",
    ]);
    for (const state of AGENT_STATES) {
      expect(STATE_LABELS[state]).toBeTruthy();
      expect(isAgentState(state)).toBe(true);
    }
    expect(isAgentState("launching")).toBe(false);
    expect(isAgentState(42)).toBe(false);
  });

  it("maps each agent state to exactly one surface", () => {
    const table: Record<AgentState, string> = {
      dormant: "hidden",
      activated: "compact",
      listening: "listening",
      thinking: "conversation",
      speaking: "conversation",
      executing: "task",
      approval_required: "approval",
      completed: "pill",
      error: "error",
    };
    for (const state of AGENT_STATES) {
      expect(islandPresentation(presence(state), "ready")).toBe(table[state]);
    }
  });

  it("expands the activated island only after an explicit open action", () => {
    expect(islandPresentation(presence("activated"), "ready")).toBe("compact");
    expect(islandPresentation(presence("activated"), "ready", true)).toBe("conversation");
  });

  it("shows the boot surfaces until the core is ready and hides when dormant", () => {
    expect(islandPresentation(INITIAL_PRESENCE, "loading")).toBe("boot");
    expect(islandPresentation(INITIAL_PRESENCE, "error")).toBe("boot-error");
    expect(islandPresentation(INITIAL_PRESENCE, "ready")).toBe("hidden");
    // Boot failures win over whatever state the island last knew.
    expect(islandPresentation(presence("speaking"), "error")).toBe("boot-error");
  });

  it("matches the backend rules for activatable, dismissable and busy states", () => {
    expect(AGENT_STATES.filter(isActivatable)).toEqual(["dormant", "completed", "error"]);
    expect(AGENT_STATES.filter(isDismissable)).toEqual(["activated", "completed", "error"]);
    expect(AGENT_STATES.filter(isBusyState)).toEqual([
      "listening",
      "thinking",
      "speaking",
      "executing",
      "approval_required",
    ]);
  });

  it("parses presence from REST and from agent.state event payloads", () => {
    const wire = presenceFromWire({
      state: "thinking",
      since: "2026-12-31T10:00:01.500Z",
      detail: { note: 1 },
      conversation_id: "cnv_1",
      turn_id: "trn_9",
    });
    expect(wire).toEqual({
      state: "thinking",
      detail: { note: 1 },
      conversationId: "cnv_1",
      turnId: "trn_9",
      since: "2026-12-31T10:00:01.500Z",
    });

    const fromEvent = presenceFromEventPayload(
      {
        state: "error",
        detail: { error: { code: "MODEL_TIMEOUT", message: "Too slow.", retryable: true } },
        conversation_id: "cnv_2",
        turn_id: "trn_10",
        since: "2026-12-31T10:00:02.000Z",
      },
      "2026-12-31T10:00:02.100Z",
    );
    expect(fromEvent?.state).toBe("error");
    expect(fromEvent?.since).toBe("2026-12-31T10:00:02.000Z");
    expect(fromEvent?.conversationId).toBe("cnv_2");
    expect(fromEvent?.turnId).toBe("trn_10");

    // Malformed payloads are ignored instead of crashing the island.
    expect(presenceFromEventPayload({ state: "flying" }, "t")).toBeNull();
    expect(presenceFromEventPayload({ detail: {} }, "t")).toBeNull();
    // Missing/odd fields fall back safely.
    expect(presenceFromEventPayload({ state: "dormant", detail: [], since: 7 }, "2026-12-31T10:00:00.000Z")).toEqual({
      state: "dormant",
      detail: {},
      conversationId: null,
      turnId: null,
      since: "2026-12-31T10:00:00.000Z",
    });
  });
});

describe("island detail parsers", () => {
  it("parses execution detail with steps and real progress", () => {
    const task = parseTaskDetail({
      task: {
        objective: "Organise the Downloads folder",
        skill: "files",
        steps: [
          { title: "Inventory files", status: "done" },
          { title: "Group by type", status: "active" },
          { title: "Confirm move list", status: "weird-status" },
          "not a step",
        ],
        progress: { completed: 1, total: 3 },
      },
    });
    expect(task).toEqual({
      objective: "Organise the Downloads folder",
      skill: "files",
      steps: [
        { title: "Inventory files", status: "done" },
        { title: "Group by type", status: "active" },
        { title: "Confirm move list", status: "pending" },
      ],
      progress: { completed: 1, total: 3 },
    });
  });

  it("rejects malformed execution detail instead of inventing a task", () => {
    expect(parseTaskDetail({})).toBeNull();
    expect(parseTaskDetail({ task: { objective: "   " } })).toBeNull();
    expect(parseTaskDetail({ task: { objective: "Run", skill: 4, steps: "nope", progress: { completed: -1, total: 2 } } })).toEqual({
      objective: "Run",
      skill: null,
      steps: [],
      progress: null,
    });
  });

  it("parses approval detail with safe defaults", () => {
    expect(
      parseApprovalDetail({
        approval: { id: "apr_1", title: "Delete temp files", summary: "Removes 12 files.", risk: "medium" },
      }),
    ).toEqual({
      id: "apr_1",
      title: "Delete temp files",
      summary: "Removes 12 files.",
      risk: "medium",
      capability: null,
      arguments: {},
      expiresAt: null,
    });

    expect(parseApprovalDetail({ approval: { summary: "Only a summary." } })).toEqual({
      id: null,
      title: "SORA is requesting permission",
      summary: "Only a summary.",
      risk: null,
      capability: null,
      arguments: {},
      expiresAt: null,
    });
    expect(parseApprovalDetail({})).toBeNull();
    expect(parseApprovalDetail({ approval: 5 })).toBeNull();
  });

  it("parses turn errors defensively", () => {
    expect(parseTurnError({ code: "MODEL_TIMEOUT", message: "Too slow.", retryable: true })).toEqual({
      code: "MODEL_TIMEOUT",
      message: "Too slow.",
      retryable: true,
    });
    expect(parseTurnError({ message: "Boom" })).toEqual({
      code: "TURN_FAILED",
      message: "Boom",
      retryable: false,
    });
    expect(parseTurnError(null)).toBeNull();
    expect(parseTurnError({ code: "X" })).toBeNull();
  });
});

describe("recovery hints", () => {
  it("explains what the user can do for each failure class", () => {
    expect(recoveryHint(null)).toMatch(/restart SORA/i);
    expect(
      recoveryHint({ code: "MODEL_UNAVAILABLE", message: "x", retryable: true }, false),
    ).toMatch(/Ollama is not reachable on this PC/);
    expect(
      recoveryHint({ code: "MODEL_TIMEOUT", message: "x", retryable: true }, true),
    ).toMatch(/took too long/);
    expect(recoveryHint({ code: "MODEL_BAD_RESPONSE", message: "x", retryable: true })).toMatch(
      /configured model is installed/,
    );
    expect(recoveryHint({ code: "CORE_UNREACHABLE", message: "x", retryable: true })).toMatch(
      /SORA Core is not responding/,
    );
    expect(recoveryHint({ code: "VALIDATION_ERROR", message: "x", retryable: false })).toMatch(
      /Check your message/,
    );
    expect(recoveryHint({ code: "WEIRD", message: "x", retryable: true })).toMatch(/Try again/);
  });
});
