import {
  AGENT_STATES,
  type AgentState,
  type ApprovalDetail,
  type Presence,
  type PresenceOut,
  type TaskDetail,
  type TaskStep,
  type TaskStepStatus,
  type TurnError,
} from "./types";

export const BUSY_STATES: ReadonlySet<AgentState> = new Set<AgentState>([
  "listening",
  "thinking",
  "speaking",
  "executing",
  "approval_required",
]);

const ACTIVATABLE: ReadonlySet<AgentState> = new Set<AgentState>(["dormant", "completed", "error"]);
const DISMISSABLE: ReadonlySet<AgentState> = new Set<AgentState>(["activated", "completed", "error"]);

export const INITIAL_PRESENCE: Presence = {
  state: "dormant",
  detail: {},
  conversationId: null,
  turnId: null,
  since: null,
};

export type BootState = "loading" | "error" | "ready";

export type IslandPresentation =
  | "hidden"
  | "boot"
  | "boot-error"
  | "compact"
  | "listening"
  | "conversation"
  | "task"
  | "approval"
  | "pill"
  | "error";

export const STATE_LABELS: Record<AgentState, string> = {
  dormant: "Idle",
  activated: "Ready",
  listening: "Listening",
  thinking: "Thinking",
  speaking: "Responding",
  executing: "Executing",
  approval_required: "Approval required",
  completed: "Done",
  error: "Something went wrong",
};

export function isAgentState(value: unknown): value is AgentState {
  return typeof value === "string" && (AGENT_STATES as readonly string[]).includes(value);
}

export function isBusyState(state: AgentState): boolean {
  return BUSY_STATES.has(state);
}

export function isActivatable(state: AgentState): boolean {
  return ACTIVATABLE.has(state);
}

export function isDismissable(state: AgentState): boolean {
  return DISMISSABLE.has(state);
}

/** Decide which island surface is shown for the current presence and boot state. */
export function islandPresentation(
  presence: Presence,
  boot: BootState,
  conversationExpanded = false,
): IslandPresentation {
  if (boot === "loading") return "boot";
  if (boot === "error") return "boot-error";
  switch (presence.state) {
    case "dormant":
      return "hidden";
    case "activated":
      return conversationExpanded ? "conversation" : "compact";
    case "thinking":
    case "speaking":
      return "conversation";
    case "listening":
      return "listening";
    case "executing":
      return "task";
    case "approval_required":
      return "approval";
    case "completed":
      return "pill";
    case "error":
      return "error";
  }
}

export function presenceFromWire(out: PresenceOut): Presence {
  return {
    state: out.state,
    detail: out.detail ?? {},
    conversationId: out.conversation_id ?? null,
    turnId: out.turn_id ?? null,
    since: out.since ?? null,
  };
}

/** Build a Presence from an `agent.state` event payload. Returns null if malformed. */
export function presenceFromEventPayload(
  payload: Record<string, unknown>,
  eventTs: string,
): Presence | null {
  if (!isAgentState(payload.state)) return null;
  const detail =
    typeof payload.detail === "object" && payload.detail !== null && !Array.isArray(payload.detail) ?
       (payload.detail as Record<string, unknown>)
      : {};
  return {
    state: payload.state,
    detail,
    conversationId: typeof payload.conversation_id === "string" ? payload.conversation_id : null,
    turnId: typeof payload.turn_id === "string" ? payload.turn_id : null,
    since: typeof payload.since === "string" ? payload.since : eventTs,
  };
}

export function presenceEquals(a: Presence, b: Presence): boolean {
  return (
    a.state === b.state &&
    a.since === b.since &&
    a.conversationId === b.conversationId &&
    a.turnId === b.turnId &&
    a.detail === b.detail
  );
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** Parse a TurnError from an untrusted payload. */
export function parseTurnError(value: unknown): TurnError | null {
  if (!isRecord(value) || typeof value.message !== "string") return null;
  return {
    code: typeof value.code === "string" ? value.code : "TURN_FAILED",
    message: value.message,
    retryable: typeof value.retryable === "boolean" ? value.retryable : false,
  };
}

const STEP_STATUSES: readonly TaskStepStatus[] = [
  "pending",
  "active",
  "done",
  "failed",
  "skipped",
];

function parseTaskStep(value: unknown): TaskStep | null {
  if (!isRecord(value) || typeof value.title !== "string") return null;
  const status = STEP_STATUSES.includes(value.status as TaskStepStatus) ?
     (value.status as TaskStepStatus)
    : "pending";
  return { title: value.title, status };
}

/** Parse `presence.detail.task` for the expanded task execution panel. */
export function parseTaskDetail(detail: Record<string, unknown>): TaskDetail | null {
  const task = detail.task;
  if (!isRecord(task) || typeof task.objective !== "string" || !task.objective.trim()) return null;
  const steps = Array.isArray(task.steps) ?
     task.steps.map(parseTaskStep).filter((step): step is TaskStep => step !== null)
    : [];
  let progress: TaskDetail["progress"] = null;
  if (isRecord(task.progress)) {
    const completed = task.progress.completed;
    const total = task.progress.total;
    if (
      typeof completed === "number" &&
      typeof total === "number" &&
      completed >= 0 &&
      total >= 0
    ) {
      progress = { completed, total };
    }
  }
  return {
    ...(typeof task.id === "string" ? { id: task.id } : {}),
    objective: task.objective,
    skill: typeof task.skill === "string" && task.skill.trim() ? task.skill : null,
    steps,
    progress,
  };
}

/** Parse `presence.detail.approval` for the approval panel. */
export function parseApprovalDetail(detail: Record<string, unknown>): ApprovalDetail | null {
  const approval = detail.approval;
  if (!isRecord(approval)) return null;
  if (typeof approval.title !== "string" && typeof approval.summary !== "string") return null;
  return {
    id: typeof approval.id === "string" ? approval.id : null,
    title: typeof approval.title === "string" ? approval.title : "SORA is requesting permission",
    summary: typeof approval.summary === "string" ? approval.summary : "",
    risk: typeof approval.risk === "string" ? approval.risk : null,
    capability: typeof approval.capability === "string" ? approval.capability : null,
    arguments: isRecord(approval.arguments) ? approval.arguments : {},
    expiresAt: typeof approval.expires_at === "string" ? approval.expires_at : null,
  };
}

/** Actionable recovery guidance for the island's error state. */
export function recoveryHint(error: TurnError | null, runtimeReachable?: boolean | null): string {
  if (!error) return "Try again. If this keeps happening, restart SORA.";
  if (runtimeReachable === false) {
    return "Ollama is not reachable on this PC. Start Ollama, then open SORA and try again.";
  }
  if (error.code === "CORE_UNREACHABLE" || error.code === "CORE_BUSY") {
    return "SORA Core is not responding right now. Wait a moment and try again.";
  }
  if (error.code === "MODEL_UNAVAILABLE") {
    return "Ollama is not reachable. Start Ollama on this PC, then try again.";
  }
  if (error.code === "MODEL_TIMEOUT") {
    return "The local model took too long to answer. Try a shorter request or restart Ollama.";
  }
  if (error.code.startsWith("MODEL_")) {
    return "Check that Ollama is running and the configured model is installed, then try again.";
  }
  return error.retryable ?
     "Try again. If it keeps failing, make sure Ollama is running and restart SORA."
    : "Check your message and try again.";
}
