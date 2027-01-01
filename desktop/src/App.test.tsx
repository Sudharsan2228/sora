import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import App from "./App";
import type { AgentState } from "./lib/types";
import { TEST_BASE_URL, TEST_TOKEN } from "./test/constants";
import { makeEvent, makeMessage, resetIds } from "./test/factories";
import { FakeCore } from "./test/fakeBackend";
import { FakeWebSocket } from "./test/fakeWebSocket";

let core: FakeCore;
let seq: number;

beforeEach(() => {
  resetIds();
  FakeWebSocket.reset();
  core = new FakeCore();
  seq = 0;
  vi.stubGlobal("WebSocket", FakeWebSocket);
  vi.stubGlobal(
    "fetch",
    vi.fn((input: RequestInfo | URL, init?: RequestInit) => core.handle(input, init)),
  );
  vi.stubEnv("VITE_SORA_API_TOKEN", TEST_TOKEN);
  vi.stubEnv("VITE_SORA_API_BASE", TEST_BASE_URL);
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
});

function nextSeq(): number {
  seq += 1;
  return seq;
}

interface EmitOptions {
  detail?: Record<string, unknown>;
  conversationId?: string | null;
  turnId?: string | null;
  snapshot?: boolean;
}

/**
 * Push a real `agent.state` event through the socket and move the fake core's
 * presence to the same state, exactly like the real backend does when a turn
 * starts, streams, completes or fails.
 */
function emitState(socket: FakeWebSocket, state: AgentState, options: EmitOptions = {}) {
  const detail = options.detail ?? {};
  const server = core.setPresence(
    state,
    detail,
    options.conversationId ?? null,
    options.turnId ?? null,
  );
  const payload: Record<string, unknown> = {
    state,
    previous: state,
    since: server.since,
    detail,
    conversation_id: server.conversation_id,
    turn_id: server.turn_id,
  };
  if (options.snapshot) payload.snapshot = true;
  act(() => {
    socket.serverSend(
      makeEvent({
        type: "agent.state",
        seq: options.snapshot ? 0 : nextSeq(),
        ts: server.since,
        conversation_id: server.conversation_id,
        turn_id: server.turn_id,
        payload,
      }),
    );
  });
  return server;
}

function pressHotkey() {
  fireEvent.keyDown(window, { key: " ", code: "Space", ctrlKey: true, shiftKey: true });
}

async function bootApp() {
  const user = userEvent.setup();
  render(<App />);
  await waitFor(() => expect(FakeWebSocket.instances).toHaveLength(1));
  const socket = FakeWebSocket.instances[0]!;
  act(() => {
    socket.serverOpen();
  });
  await waitFor(() =>
    expect(socket.sentFrames()).toEqual([
      { type: "auth", token: TEST_TOKEN, since: 0, presence: true },
    ]),
  );
  // Ready + dormant: the island hides (wait for the exit animation to finish).
  await waitFor(() => expect(screen.queryByTestId("island")).not.toBeInTheDocument(), {
    timeout: 3000,
  });
  return { user, socket };
}

async function wake() {
  pressHotkey();
  if (!screen.queryByTestId("conversation-panel")) {
    await userEvent.setup().click(await screen.findByTestId("ready-pill"));
  }
  return await screen.findByTestId("conversation-panel");
}

async function sendMessage(user: ReturnType<typeof userEvent.setup>, text: string) {
  await user.type(screen.getByLabelText("Message Sora"), text);
  await user.click(screen.getByRole("button", { name: "Send message" }));
  await waitFor(() => expect(screen.getByTestId("streaming-message")).toBeInTheDocument());
}

const presencePosts = (path: string) =>
  core.requests.filter((request) => request.method === "POST" && request.path === path);

describe("SORA Dynamic Island shell", () => {
  it("shows only the boot pill while starting and hides completely when idle", async () => {
    let release!: () => void;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    const responder = vi.fn((input: RequestInfo | URL, init?: RequestInit) =>
      core.handle(input, init),
    );
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        await gate;
        return responder(input, init);
      }),
    );

    render(<App />);
    const bootPill = await screen.findByTestId("boot-pill");
    expect(bootPill).toHaveTextContent("Starting SORA");
    expect(bootPill).toHaveTextContent("Contacting the local core");
    expect(screen.getByTestId("island")).toHaveAttribute("data-presentation", "boot");
    expect(screen.getByTestId("island")).toHaveAttribute("data-expanded", "false");
    expect(FakeWebSocket.instances).toHaveLength(0);

    release();
    await waitFor(() => expect(FakeWebSocket.instances).toHaveLength(1));
    const socket = FakeWebSocket.instances[0]!;
    expect(socket.url).toBe("ws://127.0.0.1:8765/api/v1/events");
    act(() => {
      socket.serverOpen();
    });
    await waitFor(() =>
      expect(socket.sentFrames()).toEqual([
        { type: "auth", token: TEST_TOKEN, since: 0, presence: true },
      ]),
    );

    // Ready and dormant: the idle island is hidden — no dashboard left behind.
    await waitFor(() => expect(screen.queryByTestId("island")).not.toBeInTheDocument(), {
      timeout: 3000,
    });
    expect(screen.getByTestId("island-stage")).toHaveAttribute("data-presentation", "hidden");
    expect(screen.queryByTestId("conversation-panel")).not.toBeInTheDocument();
    expect(screen.queryByRole("heading")).not.toBeInTheDocument();
    expect(document.documentElement.dataset.runtime).toBe("browser");

    // Health is the only unauthenticated call; everything else carries the token.
    const healthCall = core.requests.find((request) => request.path === "/api/v1/health");
    expect(healthCall?.authorization).toBeNull();
    const listCall = core.requests.find(
      (request) => request.method === "GET" && request.path === "/api/v1/conversations",
    );
    expect(listCall?.authorization).toBe(`Bearer ${TEST_TOKEN}`);
    expect(
      core.requests.some(
        (request) => request.method === "POST" && request.path === "/api/v1/conversations",
      ),
    ).toBe(true);
    // Idle never pings the presence endpoints on its own.
    expect(presencePosts("/api/v1/presence/activate")).toHaveLength(0);
    expect(presencePosts("/api/v1/presence/dismiss")).toHaveLength(0);
  });

  it("wakes into a compact island, expands on click, then hides from the shortcut", async () => {
    const { socket } = await bootApp();
    expect(FakeWebSocket.instances).toHaveLength(1);

    pressHotkey();
    const readyPill = await screen.findByTestId("ready-pill");
    expect(screen.getByTestId("island")).toHaveAttribute("data-expanded", "false");
    await userEvent.setup().click(readyPill);
    const panel = await screen.findByTestId("conversation-panel");
    expect(socket).toBeTruthy();
    expect(panel).toHaveAttribute("data-agent-state", "activated");
    expect(screen.getByTestId("island")).toHaveAttribute("data-state", "activated");
    expect(screen.getByTestId("island")).toHaveAttribute("data-expanded", "true");
    expect(screen.getByTestId("agent-state-label")).toHaveTextContent("Ready");
    expect(screen.getByRole("heading", { name: "Ask SORA anything." })).toBeInTheDocument();
    expect(screen.getByTestId("model-status")).toHaveTextContent("qwen3.5:4b");
    expect(screen.getByTestId("active-session-title")).toHaveTextContent("New session");
    expect(screen.getByTestId("connection-status")).toHaveAttribute("data-status", "online");
    expect(
      screen.getByText(/Workspace tasks and selected Windows actions are available/),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/Workspace tasks and selected Windows actions are available/),
    ).toBeInTheDocument();

    const activations = presencePosts("/api/v1/presence/activate");
    expect(activations).toHaveLength(1);
    expect(activations[0]?.authorization).toBe(`Bearer ${TEST_TOKEN}`);

    // Pressing the shortcut while ready hides the island through the core.
    pressHotkey();
    await waitFor(() => expect(screen.queryByTestId("island")).not.toBeInTheDocument(), {
      timeout: 3000,
    });
    expect(presencePosts("/api/v1/presence/dismiss")).toHaveLength(1);
    expect(presencePosts("/api/v1/presence/activate")).toHaveLength(1);
  });

  it("renders every activity state from real presence events, including task and approval panels", async () => {
    const { socket } = await bootApp();

    // A dormant snapshot keeps the island hidden.
    emitState(socket, "dormant", { snapshot: true });
    expect(screen.queryByTestId("island")).not.toBeInTheDocument();

    // ACTIVATED starts as the compact, island-shaped ready surface.
    emitState(socket, "activated", { snapshot: true });
    expect(await screen.findByTestId("ready-pill")).toBeInTheDocument();
    expect(screen.getByTestId("island")).toHaveAttribute("data-expanded", "false");
    await userEvent.setup().click(screen.getByTestId("ready-pill"));
    const conversation = await screen.findByTestId("conversation-panel");
    expect(conversation).toHaveAttribute("data-agent-state", "activated");
    expect(screen.getByTestId("island")).toHaveAttribute("data-state", "activated");
    expect(screen.getByTestId("island")).toHaveAttribute("data-expanded", "true");

    // LISTENING — compact pill, waveform and microphone indicator.
    emitState(socket, "listening");
    const listening = await screen.findByTestId("listening-pill");
    expect(listening).toHaveTextContent("Listening");
    expect(within(listening).getByTestId("mic-indicator")).toBeInTheDocument();
    expect(within(listening).getByTestId("waveform")).toHaveAttribute("data-tone", "listening");
    expect(screen.getByTestId("island")).toHaveAttribute("data-state", "listening");
    expect(screen.getByTestId("island")).toHaveAttribute("data-expanded", "false");
    expect(screen.queryByTestId("conversation-panel")).not.toBeInTheDocument();

    // THINKING — back to the expanded conversation with a processing indicator.
    emitState(socket, "thinking", { conversationId: "cnv_1", turnId: "trn_9" });
    expect(await screen.findByTestId("conversation-panel")).toHaveAttribute(
      "data-agent-state",
      "thinking",
    );
    expect(screen.getByTestId("agent-state-label")).toHaveTextContent("Thinking");
    expect(screen.getByTestId("island")).toHaveAttribute("data-state", "thinking");

    // SPEAKING — live response area, waveform strip and state label.
    emitState(socket, "speaking", { conversationId: "cnv_1", turnId: "trn_9" });
    const strip = await screen.findByTestId("speaking-strip");
    expect(screen.getByTestId("agent-state-label")).toHaveTextContent("Speaking");
    expect(within(strip).getByTestId("waveform")).toHaveAttribute("data-tone", "speaking");
    expect(within(strip).getByTestId("waveform")).toHaveAttribute("data-audio", "ambient");
    expect(strip).toHaveTextContent("Voice playback is not enabled in this build");

    // EXECUTING — larger rounded rectangular panel with task, skill, steps and progress.
    emitState(socket, "executing", {
      conversationId: "cnv_1",
      turnId: "trn_10",
      detail: {
        task: {
          objective: "Organise the Downloads folder",
          skill: "files",
          steps: [
            { title: "Inventory files", status: "done" },
            { title: "Group by type", status: "active" },
            { title: "Move files", status: "pending" },
          ],
          progress: { completed: 1, total: 3 },
        },
      },
    });
    const taskPanel = await screen.findByTestId("task-panel");
    expect(taskPanel).toHaveTextContent("Organise the Downloads folder");
    expect(within(taskPanel).getByTestId("task-skill")).toHaveTextContent("files");
    expect(within(taskPanel).getByTestId("task-progress-count")).toHaveTextContent(
      "1 of 3 steps · 33%",
    );
    expect(within(taskPanel).getAllByRole("listitem")).toHaveLength(3);
    expect(screen.getByTestId("island")).toHaveAttribute("data-state", "executing");
    expect(screen.queryByTestId("conversation-panel")).not.toBeInTheDocument();

    // APPROVAL REQUIRED — requested action plus approve/reject buttons.
    emitState(socket, "approval_required", {
      conversationId: "cnv_1",
      turnId: "trn_10",
      detail: {
        approval: {
          id: "apr_1",
          title: "Move 42 files into sorted folders",
          summary: "Files will be moved inside C:\\Users\\me\\Downloads.",
          risk: "medium",
        },
      },
    });
    const approval = await screen.findByTestId("approval-panel");
    expect(within(approval).getByTestId("approval-title")).toHaveTextContent(
      "Move 42 files into sorted folders",
    );
    // A real approval id makes the decision buttons active.
    expect(within(approval).getByRole("button", { name: "Approve" })).toBeEnabled();
    expect(within(approval).getByRole("button", { name: "Reject" })).toBeEnabled();
    expect(within(approval).queryByTestId("approval-note")).not.toBeInTheDocument();
    expect(screen.getByTestId("island")).toHaveAttribute("data-state", "approval_required");

    // COMPLETED — compact success pill that contracts back down.
    emitState(socket, "completed", { conversationId: "cnv_1", turnId: "trn_10" });
    const completed = await screen.findByTestId("completed-pill");
    expect(completed).toHaveTextContent("Done");
    expect(screen.getByTestId("island")).toHaveAttribute("data-expanded", "false");
    expect(screen.queryByTestId("approval-panel")).not.toBeInTheDocument();

    // ERROR — concise message, recovery guidance and actions.
    const error = { code: "MODEL_TIMEOUT", message: "The model took too long.", retryable: true };
    emitState(socket, "error", {
      conversationId: "cnv_1",
      turnId: "trn_10",
      detail: { error },
    });
    const errorPill = await screen.findByTestId("error-pill");
    expect(errorPill).toHaveAttribute("role", "alert");
    expect(within(errorPill).getByTestId("error-message")).toHaveTextContent(
      "The model took too long.",
    );
    expect(within(errorPill).getByTestId("error-hint")).toHaveTextContent("took too long");
    expect(within(errorPill).getByRole("button", { name: "Open conversation" })).toBeInTheDocument();
    expect(within(errorPill).getByRole("button", { name: "Dismiss" })).toBeInTheDocument();

    // DORMANT — hidden again.
    emitState(socket, "dormant", { snapshot: true });
    await waitFor(() => expect(screen.queryByTestId("island")).not.toBeInTheDocument(), {
      timeout: 3000,
    });
  });

  it("records an approval decision, follows the task into execution, and appends the background completion", async () => {
    const { user, socket } = await bootApp();
    core.addApproval({ id: "apr_1", title: "Delete old.txt", risk: "R3" });
    emitState(socket, "approval_required", {
      conversationId: "cnv_1",
      turnId: "trn_1",
      detail: {
        approval: {
          id: "apr_1",
          title: "Delete old.txt",
          summary: "fs.delete inside the SORA workspace.",
          risk: "R3",
        },
      },
    });
    const panel = await screen.findByTestId("approval-panel");
    const approve = within(panel).getByRole("button", { name: "Approve" });
    expect(approve).toBeEnabled();
    expect(within(panel).queryByTestId("approval-note")).not.toBeInTheDocument();

    // The first task reply is persisted while the task waits for approval.
    const waiting = makeMessage({
      id: "msg_wait",
      conversation_id: "cnv_1",
      turn_id: "trn_1",
      content: "I need your approval to delete old.txt.",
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
      id: "msg_done",
      conversation_id: "cnv_1",
      turn_id: "trn_1",
      content: "Done. old.txt was deleted and verified missing.",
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
    act(() => {
      socket.serverSend(
        makeEvent({
          type: "assistant.completed",
          seq: nextSeq(),
          task_id: "tsk_1",
          payload: { message: waiting },
        }),
      );
    });

    await user.click(approve);
    await waitFor(() =>
      expect(
        core.requests.some(
          (request) =>
            request.method === "POST" && request.path === "/api/v1/approvals/apr_1/decision",
        ),
      ).toBe(true),
    );
    const decisionRequests = core.requests.filter(
      (request) => request.path === "/api/v1/approvals/apr_1/decision",
    );
    expect(decisionRequests).toHaveLength(1);
    expect(decisionRequests[0]?.body).toEqual({ decision: "approved" });
    expect(decisionRequests[0]?.authorization).toBe(`Bearer ${TEST_TOKEN}`);

    // The fake core mirrors the real one: presence moves to executing and the
    // task panel replaces the approval prompt.
    const taskPanel = await screen.findByTestId("task-panel");
    expect(taskPanel).toHaveTextContent("Delete old.txt");
    expect(screen.getByTestId("island")).toHaveAttribute("data-state", "executing");
    expect(screen.queryByTestId("approval-panel")).not.toBeInTheDocument();

    // Background completion: the final message arrives and the island settles.
    act(() => {
      socket.serverSend(
        makeEvent({
          type: "assistant.delta",
          seq: nextSeq(),
          task_id: "tsk_1",
          payload: { delta: finished.content },
        }),
      );
      socket.serverSend(
        makeEvent({
          type: "assistant.completed",
          seq: nextSeq(),
          task_id: "tsk_1",
          payload: { message: finished },
        }),
      );
    });
    emitState(socket, "completed", { conversationId: "cnv_1", turnId: "trn_1" });
    const pill = await screen.findByTestId("completed-pill");
    await user.click(pill);

    const reopened = await screen.findByTestId("conversation-panel");
    const waitingBubble = within(reopened)
      .getByText("I need your approval to delete old.txt.")
      .closest('[data-testid="message"]') as HTMLElement;
    const doneBubble = within(reopened)
      .getByText("Done. old.txt was deleted and verified missing.")
      .closest('[data-testid="message"]') as HTMLElement;
    expect(within(waitingBubble).getByText("Task · awaiting approval")).toBeInTheDocument();
    expect(within(doneBubble).getByText("Task · completed")).toBeInTheDocument();
    expect(within(reopened).getAllByTestId("message")).toHaveLength(2);
    // The awaiting reply was not final, so its chip never claims done.
    expect(within(waitingBubble).queryByText(/Execution disabled/)).not.toBeInTheDocument();
  });

  it("records a rejection and shows the blocked outcome from the core", async () => {
    const { user, socket } = await bootApp();
    core.addApproval({ id: "apr_2", title: "Delete old.txt", risk: "R3" });
    emitState(socket, "approval_required", {
      conversationId: "cnv_1",
      turnId: "trn_1",
      detail: {
        approval: {
          id: "apr_2",
          title: "Delete old.txt",
          summary: "fs.delete inside the SORA workspace.",
          risk: "R3",
        },
      },
    });
    const panel = await screen.findByTestId("approval-panel");
    await user.click(within(panel).getByRole("button", { name: "Reject" }));

    await waitFor(() => {
      const request = core.requests.find(
        (item) => item.path === "/api/v1/approvals/apr_2/decision",
      );
      expect(request?.body).toEqual({ decision: "rejected" });
    });
    expect(core.approvals.get("apr_2")?.status).toBe("rejected");
    const errorPanel = await screen.findByTestId("error-pill");
    expect(errorPanel).toHaveTextContent("APPROVAL_REJECTED");
    expect(within(errorPanel).getByTestId("error-message")).toHaveTextContent(
      "The user rejected this action. Nothing was executed.",
    );
    expect(screen.queryByTestId("approval-panel")).not.toBeInTheDocument();
  });

  it("shows why a refused decision failed without pretending the action was approved", async () => {
    const { user, socket } = await bootApp();
    // The prompt is stale: the core already decided this approval.
    core.addApproval({ id: "apr_3", status: "approved", title: "Delete old.txt", risk: "R3" });
    emitState(socket, "approval_required", {
      conversationId: "cnv_1",
      turnId: "trn_1",
      detail: {
        approval: {
          id: "apr_3",
          title: "Delete old.txt",
          summary: "fs.delete inside the SORA workspace.",
          risk: "R3",
        },
      },
    });
    const panel = await screen.findByTestId("approval-panel");
    await user.click(within(panel).getByRole("button", { name: "Approve" }));

    const alert = await within(panel).findByRole("alert");
    expect(alert).toHaveTextContent("This approval is already approved.");
    // The prompt stays visible until the core actually moves on, and the
    // buttons become usable again for a retry or rejection.
    expect(within(panel).getByRole("button", { name: "Approve" })).toBeEnabled();
    expect(within(panel).getByRole("button", { name: "Reject" })).toBeEnabled();
    expect(
      core.requests.filter((request) => request.path === "/api/v1/approvals/apr_3/decision"),
    ).toHaveLength(1);
    expect(core.approvals.get("apr_3")?.status).toBe("approved");
  });

  it("sends a message, follows the turn through thinking and speaking, collapses on completed and reopens from the pill", async () => {
    const { user, socket } = await bootApp();
    await wake();
    const panel = await screen.findByTestId("conversation-panel");
    await sendMessage(user, "Hello Sora");

    expect(within(within(panel).getByTestId("transcript")).getByText("Hello Sora")).toBeInTheDocument();
    expect(screen.getByText("Deciding how to handle this…")).toBeInTheDocument();
    expect(screen.getByLabelText("Message Sora")).toBeDisabled();

    const sendRequest = core.requests.find(
      (request) =>
        request.method === "POST" && request.path === "/api/v1/conversations/cnv_1/messages",
    );
    expect(sendRequest?.authorization).toBe(`Bearer ${TEST_TOKEN}`);
    const sentBody = sendRequest?.body as { content: string; client_message_id: string };
    expect(sentBody.content).toBe("Hello Sora");
    expect(sentBody.client_message_id.length).toBeGreaterThan(8);

    const userMessage = core.conversations[0]!.messages[0]!;
    const assistant = makeMessage({
      id: "msg_reply",
      conversation_id: "cnv_1",
      turn_id: "trn_1",
      content: "Hello, friend.",
      mode: "focus",
      route: "converse",
    });

    emitState(socket, "thinking", { conversationId: "cnv_1", turnId: "trn_1" });
    expect(screen.getByTestId("agent-state-label")).toHaveTextContent("Thinking");
    expect(screen.getByTestId("island")).toHaveAttribute("data-state", "thinking");
    // A state change inside the conversation keeps the same panel mounted.
    expect(screen.getByTestId("conversation-panel")).toBe(panel);

    act(() => {
      socket.serverSend(
        makeEvent({ type: "message.created", seq: nextSeq(), payload: { message: userMessage } }),
      );
      socket.serverSend(
        makeEvent({ type: "turn.started", seq: nextSeq(), payload: { message_id: userMessage.id } }),
      );
      socket.serverSend(
        makeEvent({
          type: "assistant.started",
          seq: nextSeq(),
          payload: { mode: "focus", route: "converse" },
        }),
      );
      socket.serverSend(makeEvent({ type: "assistant.delta", seq: nextSeq(), payload: { delta: "Hello, " } }));
      socket.serverSend(makeEvent({ type: "assistant.delta", seq: nextSeq(), payload: { delta: "friend." } }));
    });
    emitState(socket, "speaking", { conversationId: "cnv_1", turnId: "trn_1" });

    await waitFor(() => {
      const live = screen.getByTestId("streaming-message");
      expect(live).toHaveTextContent("Hello, friend.");
      expect(within(live).getByText("Focus")).toBeInTheDocument();
      expect(within(live).getByText("Conversation")).toBeInTheDocument();
    });
    expect(screen.getByTestId("agent-state-label")).toHaveTextContent("Speaking");
    expect(screen.getByTestId("island")).toHaveAttribute("data-state", "speaking");
    expect(screen.getByTestId("conversation-panel")).toBe(panel);

    act(() => {
      socket.serverSend(
        makeEvent({ type: "assistant.completed", seq: nextSeq(), payload: { message: assistant } }),
      );
    });
    emitState(socket, "completed", { conversationId: "cnv_1", turnId: "trn_1" });

    const pill = await screen.findByTestId("completed-pill");
    expect(pill).toHaveTextContent("Done");
    expect(screen.queryByTestId("conversation-panel")).not.toBeInTheDocument();
    expect(screen.getByTestId("island")).toHaveAttribute("data-state", "completed");
    expect(screen.getByTestId("island")).toHaveAttribute("data-expanded", "false");

    // Contracting from the conversation to the compact pill did not lose the reply.
    await user.click(pill);
    const reopened = await screen.findByTestId("conversation-panel");
    expect(screen.getByTestId("agent-state-label")).toHaveTextContent("Ready");
    expect(screen.getByTestId("island")).toHaveAttribute("data-expanded", "true");
    expect(within(reopened).getByText("Hello, friend.")).toBeInTheDocument();
    expect(within(within(reopened).getByTestId("transcript")).getByText("Hello Sora")).toBeInTheDocument();
    const bubble = within(reopened)
      .getByText("Hello, friend.")
      .closest('[data-testid="message"]') as HTMLElement;
    expect(within(bubble).getByText("Focus")).toBeInTheDocument();
    expect(within(bubble).getByText("Conversation")).toBeInTheDocument();
    await waitFor(() =>
      expect(screen.getByTestId("active-session-title")).toHaveTextContent("Hello Sora"),
    );
    expect(presencePosts("/api/v1/presence/activate")).toHaveLength(2);
  });

  it("shows task captures as not executed and still marks the turn completed honestly", async () => {
    const { user, socket } = await bootApp();
    await wake();
    await sendMessage(user, "Open Visual Studio Code");

    const objective = "Open Visual Studio Code";
    const content = `I understood the objective: “${objective}”. Task planning and execution aren’t enabled in this build yet, so I haven’t changed anything on your computer.`;
    const assistant = makeMessage({
      id: "msg_task",
      conversation_id: "cnv_1",
      turn_id: "trn_1",
      content,
      route: "task",
      mode: "focus",
      delivery: {
        mode: "focus",
        route: "task",
        objective,
        task_execution_enabled: false,
        voice_profile_id: null,
        spoken: false,
      },
    });
    act(() => {
      socket.serverSend(makeEvent({ type: "turn.started", seq: nextSeq(), payload: {} }));
      socket.serverSend(
        makeEvent({
          type: "assistant.started",
          seq: nextSeq(),
          payload: { mode: "focus", route: "task" },
        }),
      );
      socket.serverSend(makeEvent({ type: "assistant.delta", seq: nextSeq(), payload: { delta: content } }));
    });

    await waitFor(() => {
      const live = screen.getByTestId("streaming-message");
      expect(live).toHaveTextContent(content);
      expect(within(live).getByText("Task")).toBeInTheDocument();
    });

    act(() => {
      socket.serverSend(
        makeEvent({ type: "assistant.completed", seq: nextSeq(), payload: { message: assistant } }),
      );
    });
    await waitFor(() => expect(screen.queryByTestId("streaming-message")).not.toBeInTheDocument());

    const transcript = screen.getByTestId("transcript");
    const bubble = within(transcript)
      .getByText(content)
      .closest('[data-testid="message"]') as HTMLElement;
    expect(within(bubble).getByText("Task captured · not executed")).toBeInTheDocument();
    expect(
      within(bubble).getByText("Execution disabled in this build. No actions were performed."),
    ).toBeInTheDocument();
    expect(within(bubble).getByText("Focus")).toBeInTheDocument();

    // The task was only captured: no execution state was ever entered.
    expect(core.requests.some((request) => request.path.includes("execute"))).toBe(false);
    expect(presencePosts("/api/v1/presence/dismiss")).toHaveLength(0);
  });

  it("surfaces turn failures as the error state with recovery info, then reopens or dismisses", async () => {
    const { user, socket } = await bootApp();
    await wake();
    await sendMessage(user, "Will this fail?");
    emitState(socket, "thinking", { conversationId: "cnv_1", turnId: "trn_1" });

    const error = { code: "MODEL_UNAVAILABLE", message: "Ollama is not running.", retryable: true };
    const failed = makeMessage({
      id: "msg_fail",
      conversation_id: "cnv_1",
      turn_id: "trn_1",
      content: "Partial answer",
      status: "error",
      route: null,
      mode: "casual",
      delivery: { mode: "casual", route: null, voice_profile_id: null, spoken: false },
      error,
    });
    act(() => {
      socket.serverSend(
        makeEvent({
          type: "assistant.started",
          seq: nextSeq(),
          payload: { mode: "casual", route: "converse" },
        }),
      );
      socket.serverSend(makeEvent({ type: "assistant.delta", seq: nextSeq(), payload: { delta: "Partial answer" } }));
      socket.serverSend(
        makeEvent({ type: "turn.failed", seq: nextSeq(), payload: { error, message: failed } }),
      );
    });
    emitState(socket, "error", {
      conversationId: "cnv_1",
      turnId: "trn_1",
      detail: { error },
    });

    const errorPanel = await screen.findByTestId("error-pill");
    expect(errorPanel).toHaveAttribute("role", "alert");
    expect(within(errorPanel).getByTestId("error-message")).toHaveTextContent("Ollama is not running.");
    expect(within(errorPanel).getByTestId("error-hint")).toHaveTextContent(
      "Ollama is not reachable",
    );
    expect(errorPanel).toHaveTextContent("MODEL_UNAVAILABLE");
    expect(screen.getByTestId("island")).toHaveAttribute("data-state", "error");

    // Reopening the conversation shows the failed turn inline and clears the banner.
    await user.click(within(errorPanel).getByRole("button", { name: "Open conversation" }));
    const panel = await screen.findByTestId("conversation-panel");
    expect(within(panel).getByTestId("error-banner")).toHaveTextContent("Ollama is not running.");
    const bubble = within(panel)
      .getByText("Partial answer")
      .closest('[data-testid="message"]') as HTMLElement;
    expect(bubble).toHaveAttribute("data-status", "error");
    expect(within(bubble).getByText("Retryable")).toBeInTheDocument();
    expect(within(bubble).getByText("Turn failed")).toBeInTheDocument();
    expect(screen.getByLabelText("Message Sora")).toBeEnabled();

    await user.click(within(panel).getByRole("button", { name: "Dismiss error" }));
    expect(screen.queryByTestId("error-banner")).not.toBeInTheDocument();
    // The failed message stays in the transcript after the banner is dismissed.
    expect(within(panel).getByText("Partial answer")).toBeInTheDocument();

    // A second failure can be dismissed directly from the island.
    emitState(socket, "error", {
      conversationId: "cnv_1",
      turnId: "trn_1",
      detail: { error },
    });
    const secondError = await screen.findByTestId("error-pill");
    await user.click(within(secondError).getByRole("button", { name: "Dismiss" }));
    await waitFor(() => expect(screen.queryByTestId("island")).not.toBeInTheDocument(), {
      timeout: 3000,
    });
    expect(presencePosts("/api/v1/presence/dismiss")).toHaveLength(1);
  });

  it("ignores wake and dismiss intents while SORA is busy and collapses the conversation on Escape", async () => {
    const { user, socket } = await bootApp();
    await wake();
    await sendMessage(user, "Take your time");
    emitState(socket, "thinking", { conversationId: "cnv_1", turnId: "trn_1" });

    // Busy: the button is disabled and both the hotkey and Escape are ignored.
    expect(screen.getByRole("button", { name: "Minimize SORA" })).toBeDisabled();
    pressHotkey();
    fireEvent.keyDown(window, { key: "Escape" });
    await waitFor(() =>
      expect(screen.getByTestId("conversation-panel")).toHaveAttribute(
        "data-agent-state",
        "thinking",
      ),
    );
    expect(presencePosts("/api/v1/presence/activate")).toHaveLength(1);
    expect(presencePosts("/api/v1/presence/dismiss")).toHaveLength(0);

    // The core reports the island ready again → Escape now minimizes it.
    emitState(socket, "activated");
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Minimize SORA" })).toBeEnabled(),
    );
    fireEvent.keyDown(window, { key: "Escape" });
    expect(await screen.findByTestId("ready-pill")).toBeInTheDocument();
    expect(screen.getByTestId("island")).toHaveAttribute("data-expanded", "false");
    expect(presencePosts("/api/v1/presence/dismiss")).toHaveLength(0);
  });

  it("keeps the draft and reports the error when the core rejects a send", async () => {
    const { user } = await bootApp();
    await wake();
    await user.type(screen.getByLabelText("Message Sora"), "Keep me");

    core.failNextWith(503, "CORE_BUSY", "The core is busy.");
    await user.click(screen.getByRole("button", { name: "Send message" }));

    const banner = await screen.findByTestId("error-banner");
    expect(within(banner).getByText("The core is busy.")).toBeInTheDocument();
    expect(screen.getByLabelText("Message Sora")).toHaveValue("Keep me");
    expect(screen.getByLabelText("Message Sora")).toBeEnabled();
    expect(screen.queryByTestId("streaming-message")).not.toBeInTheDocument();
    expect(within(screen.getByTestId("transcript")).queryByText("Keep me")).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Dismiss error" }));
    expect(screen.queryByTestId("error-banner")).not.toBeInTheDocument();
  });

  it("lets a mode override win and manages sessions from the island's sessions popover", async () => {
    const { user, socket } = await bootApp();
    await wake();

    const auto = screen.getByRole("radio", { name: "Auto" });
    const focus = screen.getByRole("radio", { name: "Focus" });
    expect(auto).toHaveAttribute("aria-checked", "true");

    await user.click(focus);
    await waitFor(() => expect(focus).toHaveAttribute("aria-checked", "true"));
    expect(auto).toHaveAttribute("aria-checked", "false");
    expect(screen.getByText(/Manual override — Focus wins every turn/)).toBeInTheDocument();
    const patch = core.requests.find((request) => request.method === "PATCH");
    expect(patch?.path).toBe("/api/v1/conversations/cnv_1");
    expect(patch?.body).toEqual({ mode_override: "focus" });
    expect(core.conversations[0]?.mode_override).toBe("focus");

    await user.click(auto);
    await waitFor(() => expect(auto).toHaveAttribute("aria-checked", "true"));
    expect(core.conversations[0]?.mode_override).toBeNull();

    const createCalls = () =>
      core.requests.filter(
        (request) => request.method === "POST" && request.path === "/api/v1/conversations",
      ).length;
    expect(createCalls()).toBe(1);

    // An empty "New session" is reused instead of piling up duplicates.
    await user.click(screen.getByRole("button", { name: "Sessions" }));
    const menu = await screen.findByTestId("sessions-menu");
    expect(within(menu).getByText("Sessions")).toBeInTheDocument();
    await user.click(within(menu).getByRole("button", { name: "New session" }));
    expect(createCalls()).toBe(1);
    expect(screen.queryByTestId("sessions-menu")).not.toBeInTheDocument();

    await sendMessage(user, "First topic");
    const userMessage = core.conversations[0]!.messages[0]!;
    const assistant = makeMessage({
      id: "msg_c1",
      conversation_id: "cnv_1",
      turn_id: userMessage.turn_id,
      content: "Reply one.",
    });
    // The real core persists the assistant message before publishing completion.
    core.conversations[0]!.messages.push(assistant);
    act(() => {
      socket.serverSend(makeEvent({ type: "turn.started", seq: nextSeq(), payload: {} }));
      socket.serverSend(
        makeEvent({
          type: "assistant.started",
          seq: nextSeq(),
          payload: { mode: "casual", route: "converse" },
        }),
      );
      socket.serverSend(makeEvent({ type: "assistant.delta", seq: nextSeq(), payload: { delta: "Reply one." } }));
      socket.serverSend(
        makeEvent({ type: "assistant.completed", seq: nextSeq(), payload: { message: assistant } }),
      );
    });
    await waitFor(() => expect(screen.queryByTestId("streaming-message")).not.toBeInTheDocument());
    await waitFor(() =>
      expect(screen.getByTestId("active-session-title")).toHaveTextContent("First topic"),
    );

    // With a real conversation present, "New session" creates a second one.
    await user.click(screen.getByRole("button", { name: "Sessions" }));
    const menu2 = await screen.findByTestId("sessions-menu");
    expect(within(menu2).getByRole("button", { name: /First topic/ })).toBeInTheDocument();
    await user.click(within(menu2).getByRole("button", { name: "New session" }));
    await waitFor(() => expect(createCalls()).toBe(2));
    await waitFor(() =>
      expect(screen.getByTestId("active-session-title")).toHaveTextContent("New session"),
    );
    expect(screen.getByRole("heading", { name: "Ask SORA anything." })).toBeInTheDocument();

    // Switching back restores the loaded conversation.
    await user.click(screen.getByRole("button", { name: "Sessions" }));
    const menu3 = await screen.findByTestId("sessions-menu");
    await user.click(within(menu3).getByRole("button", { name: /First topic/ }));
    await waitFor(() =>
      expect(screen.getByTestId("active-session-title")).toHaveTextContent("First topic"),
    );
    expect(screen.queryByTestId("sessions-menu")).not.toBeInTheDocument();
    const transcript = screen.getByTestId("transcript");
    expect(within(transcript).getByText("Reply one.")).toBeInTheDocument();
    expect(within(transcript).getByText("First topic")).toBeInTheDocument();
    expect(
      within(transcript).queryByRole("heading", { name: "Ask SORA anything." }),
    ).not.toBeInTheDocument();
    expect(core.conversations).toHaveLength(2);
  });
});

describe("SORA voice surfaces", () => {
  it("starts a session, streams transcripts, shows live levels, interrupts speech and returns to listening", async () => {
    const { user, socket } = await bootApp();
    await wake();

    const controls = await screen.findByTestId("voice-controls");
    expect(within(controls).getByTestId("voice-controls-status")).toHaveTextContent(
      "Voice Worker starts on first use",
    );
    await user.click(within(controls).getByRole("button", { name: "Start voice session" }));

    await waitFor(() =>
      expect(
        core.requests.some(
          (request) =>
            request.method === "POST" && request.path === "/api/v1/voice/session/start",
        ),
      ).toBe(true),
    );
    const startRequest = core.requests.find((request) => request.path === "/api/v1/voice/session/start");
    expect(startRequest?.authorization).toBe(`Bearer ${TEST_TOKEN}`);
    expect(startRequest?.body).toEqual({ activation: "manual", conversation_id: "cnv_1" });

    // The fake mirrors the Core: a session start moves presence to listening,
    // so the island contracts to the compact pill with a real stop control.
    const pill = await screen.findByTestId("listening-pill");
    expect(pill).toHaveAttribute("data-voice-state", "listening");
    expect(within(pill).getByTestId("listening-subtitle")).toHaveTextContent(
      "Speak — SORA is capturing your voice",
    );
    expect(within(pill).getByRole("button", { name: "End voice session" })).toBeEnabled();

    act(() => {
      socket.serverSend(
        makeEvent({
          type: "voice.transcript",
          seq: nextSeq(),
          payload: { kind: "partial", text: "hello sora", utterance_id: "utt_1" },
        }),
      );
      socket.serverSend(
        makeEvent({
          type: "voice.level",
          seq: nextSeq(),
          payload: { source: "input", level: 0.6 },
        }),
      );
    });
    await waitFor(() =>
      expect(screen.getByTestId("listening-subtitle")).toHaveTextContent("hello sora"),
    );
    const listeningWave = within(pill).getByTestId("waveform");
    expect(listeningWave).toHaveAttribute("data-audio", "live");
    expect(listeningWave.querySelectorAll(".waveform__bar--live")).toHaveLength(7);

    // Authoritative final transcript opens a normal turn; the voice state
    // follows into thinking and then speaking with output-only levels.
    act(() => {
      socket.serverSend(
        makeEvent({
          type: "voice.transcript",
          seq: nextSeq(),
          payload: {
            kind: "final",
            text: "Hello Sora",
            utterance_id: "utt_1",
            turn_id: "trn_1",
            conversation_id: "cnv_1",
            speech_ms: 900,
          },
        }),
      );
    });
    emitState(socket, "thinking", { conversationId: "cnv_1", turnId: "trn_1" });
    await screen.findByTestId("conversation-panel");
    expect(screen.getByTestId("agent-state-label")).toHaveTextContent("Thinking");

    act(() => {
      socket.serverSend(
        makeEvent({
          type: "voice.speech_started",
          seq: nextSeq(),
          payload: { epoch: 1, turn_id: "trn_1", chunk_id: "c1" },
        }),
      );
    });
    emitState(socket, "speaking", { conversationId: "cnv_1", turnId: "trn_1" });
    const speaking = await screen.findByTestId("speaking-strip");
    expect(within(speaking).getByTestId("waveform")).toHaveAttribute("data-tone", "speaking");
    // The earlier input level must not be presented as playback audio.
    expect(within(speaking).getByTestId("waveform")).toHaveAttribute("data-audio", "ambient");
    expect(speaking).toHaveTextContent("Voice reply playing — waiting for audio levels");
    expect(within(speaking).getByRole("button", { name: "Stop speaking" })).toBeEnabled();

    act(() => {
      socket.serverSend(
        makeEvent({
          type: "voice.level",
          seq: nextSeq(),
          payload: { source: "output", level: 0.8 },
        }),
      );
    });
    await waitFor(() => {
      const wave = within(screen.getByTestId("speaking-strip")).getByTestId("waveform");
      expect(wave).toHaveAttribute("data-audio", "live");
      expect(wave.querySelectorAll(".waveform__bar--live")).toHaveLength(7);
    });
    expect(screen.getByTestId("speaking-strip")).toHaveTextContent("Live audio");

    // Barge-in / explicit stop: stops speech, not tasks; the island returns to
    // listening and shows the interrupted state until new speech arrives.
    await user.click(screen.getByRole("button", { name: "Stop speaking" }));
    await waitFor(() =>
      expect(
        core.requests.some(
          (request) => request.method === "POST" && request.path === "/api/v1/voice/interrupt",
        ),
      ).toBe(true),
    );
    const interruptedPill = await screen.findByTestId("listening-pill");
    await waitFor(() => expect(interruptedPill).toHaveAttribute("data-voice-state", "interrupted"));
    expect(within(interruptedPill).getByTestId("listening-subtitle")).toHaveTextContent(
      "Stopped — speak again when ready",
    );
    expect(within(interruptedPill).getByRole("button", { name: "End voice session" })).toBeEnabled();

    // A late worker state transition does not erase the interrupted notice.
    act(() => {
      socket.serverSend(
        makeEvent({
          type: "voice.state_changed",
          seq: nextSeq(),
          payload: { state: "listening", previous: "speaking" },
        }),
      );
    });
    expect(screen.getByTestId("listening-pill")).toHaveAttribute("data-voice-state", "interrupted");

    act(() => {
      socket.serverSend(
        makeEvent({
          type: "voice.transcript",
          seq: nextSeq(),
          payload: { kind: "partial", text: "second question", utterance_id: "utt_2" },
        }),
      );
    });
    await waitFor(() =>
      expect(screen.getByTestId("listening-subtitle")).toHaveTextContent("second question"),
    );
    expect(screen.getByTestId("listening-pill")).toHaveAttribute("data-voice-state", "listening");

    // Ending the session from the pill settles presence back to completed.
    await user.click(screen.getByRole("button", { name: "End voice session" }));
    await waitFor(() =>
      expect(
        core.requests.some(
          (request) => request.method === "POST" && request.path === "/api/v1/voice/session/stop",
        ),
      ).toBe(true),
    );
    const done = await screen.findByTestId("completed-pill");
    expect(done).toHaveTextContent("Done");
    expect(core.voiceSessionActive).toBe(false);
  });

  it("loads devices, activates a profile and persists voice settings from the panel", async () => {
    const { user } = await bootApp();
    await wake();

    await user.click(screen.getByRole("button", { name: "Voice settings" }));
    const panel = await screen.findByTestId("voice-settings-panel");
    expect(screen.getByRole("button", { name: "Voice settings" })).toHaveAttribute(
      "aria-expanded",
      "true",
    );

    // Opening the panel lazily fetches profiles and the worker device list.
    await screen.findByRole("option", { name: "Fake Microphone" });
    expect(within(panel).getByRole("option", { name: "Fake Headphones" })).toBeInTheDocument();

    const profileChip = within(panel).getByRole("radio", { name: /Fake Reference Voice/ });
    await user.click(profileChip);
    await waitFor(() => expect(core.voiceActiveProfileId).toBe("voice_spike"));
    await waitFor(() =>
      expect(within(panel).getByRole("radio", { name: /Fake Reference Voice/ })).toHaveAttribute(
        "aria-checked",
        "true",
      ),
    );
    expect(within(panel).getByTestId("voice-worker-status")).toHaveTextContent(
      "Voice Worker ready · v0.1.0-fake",
    );

    await user.selectOptions(within(panel).getByLabelText("Microphone"), "0");
    await waitFor(() => expect(core.voiceSettings.input_device).toBe(0));
    await waitFor(() => expect(within(panel).getByLabelText("Microphone")).toBeEnabled());
    expect(within(panel).getByLabelText("Microphone")).toHaveValue("0");
    expect(
      core.requests.filter((request) => request.path === "/api/v1/voice/devices/select").at(-1)?.body,
    ).toEqual({ input: 0 });

    await user.selectOptions(within(panel).getByLabelText("Echo handling"), "speaker");
    await waitFor(() => expect(core.voiceSettings.echo_mode).toBe("speaker"));
    await waitFor(() => expect(within(panel).getByLabelText("Echo handling")).toBeEnabled());
    expect(
      core.requests.filter((request) => request.path === "/api/v1/voice/settings").at(-1)?.body,
    ).toEqual({ echo_mode: "speaker" });

    fireEvent.change(within(panel).getByLabelText("Speech speed"), { target: { value: "1.25" } });
    await waitFor(() => expect(core.voiceSettings.speed).toBe(1.25));
    await waitFor(() => expect(within(panel).getByLabelText("Speech speed")).toBeEnabled());
    expect(within(panel).getByText("1.25×")).toBeInTheDocument();

    fireEvent.change(within(panel).getByLabelText("Output volume"), { target: { value: "0.5" } });
    await waitFor(() => expect(core.voiceSettings.output_volume).toBe(0.5));
    await waitFor(() => expect(within(panel).getByLabelText("Output volume")).toBeEnabled());
    const lastPatch = core.requests
      .filter((request) => request.method === "PATCH" && request.path === "/api/v1/voice/settings")
      .at(-1);
    expect(lastPatch?.body).toEqual({ output_volume: 0.5 });

    await user.click(within(panel).getByLabelText("Push-to-talk"));
    await waitFor(() => expect(core.voiceSettings.push_to_talk_enabled).toBe(false));
    await waitFor(() => expect(within(panel).getByLabelText("Push-to-talk")).toBeEnabled());
    expect(within(panel).getByLabelText("Wake word")).toBeDisabled();

    const deviceFetches = () =>
      core.requests.filter(
        (request) => request.method === "GET" && request.path === "/api/v1/voice/devices",
      ).length;
    const beforeRefresh = deviceFetches();
    await user.click(within(panel).getByRole("button", { name: "Refresh voice devices" }));
    await waitFor(() => expect(deviceFetches()).toBe(beforeRefresh + 1));

    await user.click(within(panel).getByRole("radio", { name: "No profile (text only)" }));
    await waitFor(() => expect(core.voiceActiveProfileId).toBeNull());
    await waitFor(() =>
      expect(within(panel).getByRole("radio", { name: "No profile (text only)" })).toHaveAttribute(
        "aria-checked",
        "true",
      ),
    );

    await user.click(within(panel).getByRole("button", { name: "Close voice settings" }));
    expect(screen.queryByTestId("voice-settings-panel")).not.toBeInTheDocument();
  });

  it("surfaces a worker start failure without pretending the session started", async () => {
    const { user } = await bootApp();
    await wake();
    core.failNextWith(
      503,
      "VOICE_WORKER_UNAVAILABLE",
      "The SORA Voice Worker could not be started: model missing.",
    );

    const talk = await screen.findByRole("button", { name: "Start voice session" });
    expect(talk).toHaveAttribute("aria-pressed", "false");
    await user.click(talk);

    const banner = await screen.findByTestId("voice-error-banner");
    expect(banner).toHaveAttribute("role", "alert");
    expect(banner).toHaveTextContent("The SORA Voice Worker could not be started: model missing.");
    expect(core.requests.filter((request) => request.path === "/api/v1/voice/session/start")).toHaveLength(1);
    expect(screen.queryByTestId("listening-pill")).not.toBeInTheDocument();
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Start voice session" })).toBeEnabled(),
    );
    expect(screen.getByRole("button", { name: "Start voice session" })).toHaveAttribute(
      "aria-pressed",
      "false",
    );
    expect(core.voiceSessionActive).toBe(false);
  });

  it("hides voice controls when the core reports voice disabled", async () => {
    core.voiceEnabled = false;
    await bootApp();
    await wake();
    expect(screen.queryByTestId("voice-controls")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Start voice session" })).not.toBeInTheDocument();
    // No voice session is possible, so no worker is spawned by the UI.
    expect(core.requests.some((request) => request.path.includes("/voice/devices"))).toBe(false);
    expect(screen.getByLabelText("Message Sora")).toBeInTheDocument();
  });
});

describe("SORA island boot failures", () => {
  it("explains a missing token in the error panel and recovers when a retry succeeds", async () => {
    vi.stubEnv("VITE_SORA_API_TOKEN", "");
    const user = userEvent.setup();
    render(<App />);

    const panel = await screen.findByTestId("boot-error-panel");
    expect(panel).toHaveAttribute("role", "alert");
    expect(panel).toHaveTextContent("SORA Core is unavailable");
    expect(within(panel).getByTestId("error-message")).toHaveTextContent(
      /No API token is configured/,
    );
    expect(FakeWebSocket.instances).toHaveLength(0);
    expect(core.requests).toHaveLength(0);

    vi.stubEnv("VITE_SORA_API_TOKEN", TEST_TOKEN);
    await user.click(screen.getByRole("button", { name: "Retry connection" }));

    await waitFor(() => expect(FakeWebSocket.instances).toHaveLength(1));
    const socket = FakeWebSocket.instances[0]!;
    act(() => {
      socket.serverOpen();
    });
    await waitFor(() =>
      expect(socket.sentFrames()).toEqual([
        { type: "auth", token: TEST_TOKEN, since: 0, presence: true },
      ]),
    );
    await waitFor(() => expect(screen.queryByTestId("boot-error-panel")).not.toBeInTheDocument(), {
      timeout: 3000,
    });
    await waitFor(() => expect(screen.queryByTestId("island")).not.toBeInTheDocument(), {
      timeout: 3000,
    });
    expect(core.requests.some((request) => request.path === "/api/v1/health")).toBe(true);
  });

  it("explains an unreachable core and offers a retry", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(() => Promise.reject(new Error("connect ECONNREFUSED"))),
    );
    render(<App />);

    const panel = await screen.findByTestId("boot-error-panel");
    expect(within(panel).getByTestId("error-message")).toHaveTextContent(
      "SORA Core is unreachable at http://127.0.0.1:8765",
    );
    expect(within(panel).getByTestId("error-hint")).toHaveTextContent(
      /Make sure the local SORA core is running/,
    );
    expect(within(panel).getByRole("button", { name: "Retry connection" })).toBeInTheDocument();
    expect(FakeWebSocket.instances).toHaveLength(0);
  });
});
