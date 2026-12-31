import type { EventEnvelope } from "./types";

export type ConnectionStatus = "connecting" | "online" | "reconnecting" | "unauthorized";

export interface EventStreamHandlers {
  onEvent: (event: EventEnvelope) => void;
  onStatus: (status: ConnectionStatus) => void;
}

export interface EventStreamOptions {
  socketFactory?: (url: string) => WebSocket;
  reconnectDelaysMs?: number[];
}

type TimerHandle = ReturnType<typeof setTimeout>;

const TERMINAL_CLOSE_CODES = new Set([4400, 4401, 4408]);
const DEFAULT_DELAYS = [500, 1000, 2000, 4000, 8000];

function parseEnvelope(data: unknown): EventEnvelope | null {
  if (typeof data !== "string") return null;
  let parsed: unknown;
  try {
    parsed = JSON.parse(data);
  } catch {
    return null;
  }
  if (typeof parsed !== "object" || parsed === null) return null;
  const value = parsed as Record<string, unknown>;
  if (typeof value.type !== "string" || typeof value.seq !== "number") return null;
  if (typeof value.payload !== "object" || value.payload === null) return null;
  if (value.conversation_id !== null && typeof value.conversation_id !== "string") return null;
  if (value.turn_id !== null && typeof value.turn_id !== "string") return null;
  if (value.task_id !== undefined && value.task_id !== null && typeof value.task_id !== "string") {
    return null;
  }
  return {
    v: typeof value.v === "number" ? value.v : 1,
    seq: value.seq,
    ts: typeof value.ts === "string" ? value.ts : "",
    type: value.type,
    conversation_id: (value.conversation_id as string | null) ?? null,
    turn_id: (value.turn_id as string | null) ?? null,
    task_id: (value.task_id as string | null | undefined) ?? null,
    payload: value.payload as Record<string, unknown>,
  };
}

/**
 * Presence snapshots are sent by the core right after the replay when the
 * auth frame asks for them. They describe the current state and reuse the
 * last persisted sequence number, so they bypass the strict `seq > lastSeq`
 * filter that protects against replayed overlap.
 */
function isPresenceSnapshot(event: EventEnvelope): boolean {
  return event.type === "agent.state" && event.payload.snapshot === true;
}

export function eventsEndpointFor(baseUrl: string): string {
  const trimmed = baseUrl.replace(/\/+$/, "");
  const wsBase = trimmed.startsWith("https://") ?
     `wss://${trimmed.slice("https://".length)}`
    : trimmed.startsWith("http://") ?
       `ws://${trimmed.slice("http://".length)}`
      : trimmed;
  return `${wsBase}/api/v1/events`;
}

/**
 * Reconnecting event socket. It authenticates with a first frame containing
 * the per-launch token and the last received sequence for ordered replay.
 */
export class SoraEventStream {
  private socket: WebSocket | null = null;
  private stopped = false;
  private retry = 0;
  private lastSeq: number | null;
  private reconnectTimer: TimerHandle | null = null;
  private readonly socketFactory: (url: string) => WebSocket;
  private readonly delays: number[];

  constructor(
    private readonly baseUrl: string,
    private readonly token: string,
    since: number | null,
    private readonly handlers: EventStreamHandlers,
    options: EventStreamOptions = {},
  ) {
    this.lastSeq = since;
    this.socketFactory = options.socketFactory ?? ((url) => new WebSocket(url));
    this.delays = options.reconnectDelaysMs?.length ? options.reconnectDelaysMs : DEFAULT_DELAYS;
  }

  connect(): void {
    if (this.stopped) return;
    this.handlers.onStatus(this.retry === 0 ? "connecting" : "reconnecting");

    let socket: WebSocket;
    try {
      socket = this.socketFactory(eventsEndpointFor(this.baseUrl));
    } catch {
      this.scheduleReconnect();
      return;
    }
    this.socket = socket;

    socket.onopen = () => {
      if (this.stopped || this.socket !== socket) return;
      this.retry = 0;
      this.handlers.onStatus("online");
      socket.send(
        JSON.stringify({
          type: "auth",
          token: this.token,
          since: this.lastSeq,
          presence: true,
        }),
      );
    };

    socket.onmessage = (message: MessageEvent) => {
      if (this.stopped || this.socket !== socket) return;
      const event = parseEnvelope(message.data);
      if (!event) return;
      if (isPresenceSnapshot(event)) {
        this.handlers.onEvent(event);
        return;
      }
      if (this.lastSeq !== null && event.seq <= this.lastSeq) return;
      this.lastSeq = event.seq;
      this.handlers.onEvent(event);
    };

    socket.onerror = () => {
      if (this.socket !== socket) return;
      try {
        if (socket.readyState !== 2) socket.close();
      } catch {
        // The close handler schedules recovery.
      }
    };

    socket.onclose = (event: CloseEvent) => {
      if (this.socket === socket) this.socket = null;
      if (this.stopped) return;
      if (TERMINAL_CLOSE_CODES.has(event.code)) {
        this.stopped = true;
        this.handlers.onStatus("unauthorized");
        return;
      }
      this.scheduleReconnect();
    };
  }

  disconnect(): void {
    this.stopped = true;
    if (this.reconnectTimer !== null) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
    const socket = this.socket;
    this.socket = null;
    if (!socket) return;
    socket.onopen = null;
    socket.onmessage = null;
    socket.onerror = null;
    socket.onclose = null;
    try {
      socket.close(1000);
    } catch {
      // Already closed.
    }
  }

  private scheduleReconnect(): void {
    if (this.stopped || this.reconnectTimer !== null) return;
    const delay = this.delays[Math.min(this.retry, this.delays.length - 1)];
    this.retry += 1;
    this.handlers.onStatus("reconnecting");
    this.reconnectTimer = setTimeout(() => {
      this.reconnectTimer = null;
      this.connect();
    }, delay);
  }
}
