import type {
  ConversationDetail,
  EventEnvelope,
  Message,
  Mode,
  Route,
  TurnError,
} from "./types";

export type TurnPhase = "idle" | "thinking" | "responding";

export interface UiState {
  activeConversationId: string | null;
  messages: Message[];
  phase: TurnPhase;
  streamTurnId: string | null;
  streamRoute: Route | null;
  streamMode: Mode | null;
  streamContent: string;
  lastError: TurnError | null;
  /**
   * Turns that have already reached a terminal event. A local core can finish
   * a fast turn before the HTTP acceptance response arrives, so acceptance
   * must not reopen a turn that already settled.
   */
  settledTurns: string[];
}

export const initialUiState: UiState = {
  activeConversationId: null,
  messages: [],
  phase: "idle",
  streamTurnId: null,
  streamRoute: null,
  streamMode: null,
  streamContent: "",
  lastError: null,
  settledTurns: [],
};

const SETTLED_TURN_LIMIT = 50;

function markSettled(turns: string[], turnId: string | null): string[] {
  if (!turnId || turns.includes(turnId)) return turns;
  const next = [...turns, turnId];
  return next.length > SETTLED_TURN_LIMIT ? next.slice(next.length - SETTLED_TURN_LIMIT) : next;
}

export type UiAction =
  | { type: "conversation.loaded"; detail: ConversationDetail }
  | { type: "message.accepted"; userMessage: Message; turnId: string }
  | { type: "server.event"; event: EventEnvelope }
  | { type: "send.failed"; error: TurnError }
  | { type: "error.dismissed" };

const MODES: readonly Mode[] = ["casual", "focus", "supportive", "excited", "explanation"];

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}

function isMode(value: unknown): value is Mode {
  return typeof value === "string" && (MODES as readonly string[]).includes(value);
}

function asRoute(value: unknown): Route | null {
  return value === "converse" || value === "task" ? value : null;
}

function asMessage(value: unknown): Message | null {
  if (!isRecord(value)) return null;
  if (typeof value.id !== "string" || typeof value.conversation_id !== "string") return null;
  if (typeof value.turn_id !== "string") return null;
  if (value.role !== "user" && value.role !== "assistant") return null;
  if (typeof value.content !== "string") return null;
  if (value.status !== "complete" && value.status !== "error") return null;
  return value as unknown as Message;
}

function asTurnError(value: unknown): TurnError {
  if (isRecord(value) && typeof value.message === "string") {
    return {
      code: typeof value.code === "string" ? value.code : "TURN_FAILED",
      message: value.message,
      retryable: typeof value.retryable === "boolean" ? value.retryable : false,
    };
  }
  return {
    code: "TURN_FAILED",
    message: "The turn failed without a detailed error.",
    retryable: true,
  };
}

function upsertMessage(messages: Message[], message: Message): Message[] {
  if (messages.some((existing) => existing.id === message.id)) {
    return messages;
  }
  return [...messages, message];
}

function clearStream(): Pick<
  UiState,
  "phase" | "streamTurnId" | "streamRoute" | "streamMode" | "streamContent"
> {
  return {
    phase: "idle",
    streamTurnId: null,
    streamRoute: null,
    streamMode: null,
    streamContent: "",
  };
}

function reduceServerEvent(state: UiState, event: EventEnvelope): UiState {
  if (!state.activeConversationId || event.conversation_id !== state.activeConversationId) {
    return state;
  }
  const payload = isRecord(event.payload) ? event.payload : {};
  const turnId = event.turn_id;

  switch (event.type) {
    case "message.created": {
      const message = asMessage(payload.message);
      if (!message) return state;
      const messages = upsertMessage(state.messages, message);
      return messages === state.messages ? state : { ...state, messages };
    }

    case "turn.started": {
      if (!turnId || state.settledTurns.includes(turnId)) return state;
      if (turnId !== state.streamTurnId && state.phase !== "idle") return state;
      return {
        ...state,
        messages: state.messages,
        phase: "thinking",
        streamTurnId: turnId,
        streamRoute: null,
        streamMode: null,
        streamContent: "",
        lastError: null,
      };
    }

    case "assistant.started": {
      if (!turnId) return state;
      if (state.streamTurnId !== null && state.streamTurnId !== turnId) return state;
      return {
        ...state,
        phase: "responding",
        streamTurnId: turnId,
        streamRoute: asRoute(payload.route) ?? state.streamRoute,
        streamMode: isMode(payload.mode) ? payload.mode : state.streamMode,
        streamContent: "",
        lastError: null,
      };
    }

    case "assistant.delta": {
      if (!turnId || typeof payload.delta !== "string") return state;
      // A settled turn can still receive work later (a task finishing in the
      // background). Its message arrives complete via assistant.completed;
      // reopening a live stream for it would leave a dangling spinner.
      if (state.settledTurns.includes(turnId)) return state;
      if (state.streamTurnId !== null && state.streamTurnId !== turnId) return state;
      return {
        ...state,
        phase: "responding",
        streamTurnId: turnId,
        streamContent: state.streamContent + payload.delta,
        lastError: null,
      };
    }

    case "assistant.completed": {
      // A turn can persist more than one assistant message: the initial task
      // reply (`delivery.task_final: false`, for example waiting on approval)
      // and a later background completion (`task_final: true`). Each message
      // has its own id and is upserted in arrival order.
      const message = asMessage(payload.message);
      const messages = message ? upsertMessage(state.messages, message) : state.messages;
      if (!turnId || state.streamTurnId !== turnId) {
        const settledTurns = markSettled(state.settledTurns, turnId);
        if (messages === state.messages && settledTurns === state.settledTurns) return state;
        return { ...state, messages, settledTurns };
      }
      return {
        ...state,
        ...clearStream(),
        messages,
        settledTurns: markSettled(state.settledTurns, turnId),
        lastError: null,
      };
    }

    case "turn.failed": {
      const error = asTurnError(payload.error);
      const message = asMessage(payload.message);
      const messages = message ? upsertMessage(state.messages, message) : state.messages;
      const settledTurns = markSettled(state.settledTurns, turnId);
      const isCurrentTurn =
        turnId !== null && (state.streamTurnId === turnId || state.streamTurnId === null);
      if (!isCurrentTurn) {
        if (messages === state.messages && settledTurns === state.settledTurns) return state;
        return { ...state, messages, settledTurns };
      }
      return {
        ...state,
        ...clearStream(),
        messages,
        settledTurns,
        lastError: error,
      };
    }

    default:
      return state;
  }
}

export function uiReducer(state: UiState, action: UiAction): UiState {
  switch (action.type) {
    case "conversation.loaded": {
      return {
        ...initialUiState,
        activeConversationId: action.detail.id,
        messages: action.detail.messages,
      };
    }

    case "message.accepted": {
      if (state.activeConversationId !== action.userMessage.conversation_id) return state;
      const messages = upsertMessage(state.messages, action.userMessage);
      // Either the turn already settled before this HTTP response arrived, or
      // earlier events already opened the live stream for it.
      if (state.streamTurnId !== null || state.settledTurns.includes(action.turnId)) {
        return messages === state.messages ? state : { ...state, messages };
      }
      return {
        ...state,
        messages,
        phase: "thinking",
        streamTurnId: action.turnId,
        streamRoute: null,
        streamMode: null,
        streamContent: "",
        lastError: null,
      };
    }

    case "send.failed": {
      return { ...state, lastError: action.error };
    }

    case "error.dismissed": {
      return state.lastError === null ? state : { ...state, lastError: null };
    }

    case "server.event": {
      return reduceServerEvent(state, action.event);
    }

    default:
      return state;
  }
}

/** The most recent objective captured by the task route, if any. */
export function currentObjective(messages: Message[]): string | null {
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    const objective = messages[index].delivery?.objective;
    if (typeof objective === "string" && objective.length > 0) {
      return objective;
    }
  }
  return null;
}
