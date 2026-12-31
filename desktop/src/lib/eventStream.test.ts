import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { FakeWebSocket } from "../test/fakeWebSocket";
import { SoraEventStream, eventsEndpointFor, type ConnectionStatus } from "./eventStream";
import type { EventEnvelope } from "./types";

function event(seq: number, type = "assistant.delta", payload: Record<string, unknown> = { delta: "x" }): EventEnvelope {
  return {
    v: 1,
    seq,
    ts: "2026-12-31T10:00:00.000Z",
    type,
    conversation_id: "cnv_1",
    turn_id: "trn_1",
    task_id: null,
    payload,
  };
}

function build(since: number | null, delays: number[] = [1000, 2000]) {
  const events: EventEnvelope[] = [];
  const statuses: ConnectionStatus[] = [];
  const stream = new SoraEventStream(
    "http://127.0.0.1:8765",
    "secret-token",
    since,
    {
      onEvent: (received) => events.push(received),
      onStatus: (status) => statuses.push(status),
    },
    { reconnectDelaysMs: delays },
  );
  return { stream, events, statuses };
}

beforeEach(() => {
  vi.useFakeTimers();
  FakeWebSocket.reset();
  vi.stubGlobal("WebSocket", FakeWebSocket);
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("eventsEndpointFor", () => {
  it("converts http and https bases to ws endpoints", () => {
    expect(eventsEndpointFor("http://127.0.0.1:8765")).toBe("ws://127.0.0.1:8765/api/v1/events");
    expect(eventsEndpointFor("http://127.0.0.1:8765///")).toBe("ws://127.0.0.1:8765/api/v1/events");
    expect(eventsEndpointFor("https://sora.local:9443")).toBe("wss://sora.local:9443/api/v1/events");
  });
});

describe("SoraEventStream", () => {
  it("authenticates on open and forwards strictly newer events only", () => {
    const { stream, events, statuses } = build(4);
    stream.connect();

    expect(statuses).toEqual(["connecting"]);
    expect(FakeWebSocket.instances).toHaveLength(1);
    const socket = FakeWebSocket.latest();
    expect(socket.url).toBe("ws://127.0.0.1:8765/api/v1/events");
    expect(socket.sent).toHaveLength(0);

    socket.serverOpen();
    expect(statuses).toEqual(["connecting", "online"]);
    expect(socket.sentFrames()).toEqual([{ type: "auth", token: "secret-token", since: 4, presence: true }]);

    socket.serverSend(event(5));
    socket.serverSend(event(5));
    socket.serverSend(event(4));
    socket.serverSend(event(6, "assistant.completed", { message: {} }));
    socket.serverSendRaw("this is not json");
    socket.serverSendRaw(JSON.stringify({ type: "missing-seq" }));
    socket.serverSendRaw(JSON.stringify({ type: "no-payload", seq: 7 }));

    expect(events.map((item) => item.seq)).toEqual([5, 6]);
    expect(events[1]?.type).toBe("assistant.completed");
    expect(events[1]?.task_id).toBeNull();

    // Task-scoped envelopes keep their task_id and reject a malformed one.
    socket.serverSend({ ...event(8), task_id: "tsk_7", type: "task.completed" });
    socket.serverSend({ ...event(9), task_id: 42 });
    expect(events.map((item) => item.seq)).toEqual([5, 6, 8]);
    expect(events[2]?.task_id).toBe("tsk_7");
    expect(events[2]?.type).toBe("task.completed");
  });

  it("forwards presence snapshots without advancing the replay cursor", () => {
    const { stream, events } = build(4);
    stream.connect();
    const socket = FakeWebSocket.latest();
    socket.serverOpen();
    socket.serverSend(event(5, "assistant.delta", { delta: "a" }));
    socket.serverSend(event(5, "agent.state", { delta: "x" }));

    const snapshot = event(5, "agent.state", { state: "dormant", snapshot: true });
    socket.serverSend(snapshot);
    // A duplicate live frame still respects the strict seq filter.
    socket.serverSend(event(5, "assistant.delta", { delta: "a" }));
    socket.serverSend(event(6, "assistant.delta", { delta: "b" }));

    expect(events.map((item) => item.seq)).toEqual([5, 5, 6]);
    expect(events[1]?.type).toBe("agent.state");
    expect(events[1]?.payload.snapshot).toBe(true);

    // Reconnecting resumes from the last real sequence, not from the snapshot.
    socket.serverClose(1006);
    vi.advanceTimersByTime(1000);
    const second = FakeWebSocket.latest();
    second.serverOpen();
    expect(second.sentFrames()).toEqual([
      { type: "auth", token: "secret-token", since: 6, presence: true },
    ]);
  });

  it("asks for no replay when no since value is given", () => {
    const { stream } = build(null);
    stream.connect();
    FakeWebSocket.latest().serverOpen();
    expect(FakeWebSocket.latest().sentFrames()).toEqual([
      { type: "auth", token: "secret-token", since: null, presence: true },
    ]);
  });

  it("reconnects with the last seen sequence and de-duplicates replayed overlap", () => {
    const { stream, events, statuses } = build(4);
    stream.connect();
    const first = FakeWebSocket.latest();
    first.serverOpen();
    first.serverSend(event(5));
    first.serverSend(event(6));

    first.serverClose(1006);
    expect(statuses.at(-1)).toBe("reconnecting");
    vi.advanceTimersByTime(999);
    expect(FakeWebSocket.instances).toHaveLength(1);
    vi.advanceTimersByTime(1);
    expect(FakeWebSocket.instances).toHaveLength(2);

    const second = FakeWebSocket.latest();
    second.serverOpen();
    expect(second.sentFrames()).toEqual([{ type: "auth", token: "secret-token", since: 6, presence: true }]);
    second.serverSend(event(6));
    second.serverSend(event(7));
    expect(events.map((item) => item.seq)).toEqual([5, 6, 7]);
  });

  it("backs off when reconnect attempts fail before opening", () => {
    const { stream, statuses } = build(0);
    stream.connect();
    const first = FakeWebSocket.latest();
    first.serverOpen();
    first.serverClose(1006);

    vi.advanceTimersByTime(1000);
    expect(FakeWebSocket.instances).toHaveLength(2);
    const second = FakeWebSocket.latest();
    // Never opens; the server drops it immediately.
    second.serverClose(1006);
    expect(statuses.at(-1)).toBe("reconnecting");

    vi.advanceTimersByTime(1999);
    expect(FakeWebSocket.instances).toHaveLength(2);
    vi.advanceTimersByTime(1);
    expect(FakeWebSocket.instances).toHaveLength(3);

    vi.advanceTimersByTime(10_000);
    expect(FakeWebSocket.instances).toHaveLength(3);

    const third = FakeWebSocket.latest();
    third.serverOpen();
    expect(third.sentFrames()).toEqual([{ type: "auth", token: "secret-token", since: 0, presence: true }]);
    expect(statuses.at(-1)).toBe("online");

    // A successful open resets the backoff to the first delay.
    third.serverClose(1006);
    vi.advanceTimersByTime(1000);
    expect(FakeWebSocket.instances).toHaveLength(4);
  });

  it.each([4400, 4401, 4408])(
    "stops permanently when the server closes with %i",
    (code) => {
      const { stream, statuses } = build(0);
      stream.connect();
      const socket = FakeWebSocket.latest();
      socket.serverOpen();
      socket.serverClose(code);

      expect(statuses.at(-1)).toBe("unauthorized");
      vi.advanceTimersByTime(120_000);
      expect(FakeWebSocket.instances).toHaveLength(1);
      expect(statuses.filter((status) => status === "reconnecting")).toHaveLength(0);
    },
  );

  it("treats a socket error as a dropped connection and retries with the default delay", () => {
    const { stream, statuses } = build(0, []);
    stream.connect();
    const socket = FakeWebSocket.latest();
    socket.serverOpen();

    socket.onerror?.(new Event("error"));
    expect(socket.readyState).toBe(3);
    expect(statuses.at(-1)).toBe("reconnecting");

    vi.advanceTimersByTime(499);
    expect(FakeWebSocket.instances).toHaveLength(1);
    vi.advanceTimersByTime(1);
    expect(FakeWebSocket.instances).toHaveLength(2);
  });

  it("cancels pending reconnects and closes the socket on disconnect", () => {
    const { stream, statuses } = build(0);
    stream.connect();
    const socket = FakeWebSocket.latest();
    socket.serverOpen();
    socket.serverClose(1006);
    expect(statuses.at(-1)).toBe("reconnecting");

    stream.disconnect();
    vi.advanceTimersByTime(120_000);
    expect(FakeWebSocket.instances).toHaveLength(1);

    const fresh = build(0);
    fresh.stream.connect();
    const openSocket = FakeWebSocket.latest();
    openSocket.serverOpen();
    fresh.stream.disconnect();
    expect(openSocket.readyState).toBe(3);
    vi.advanceTimersByTime(120_000);
    expect(FakeWebSocket.instances).toHaveLength(2);
  });
});
