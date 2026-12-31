import type {
  AgentState,
  ApprovalStatus,
  ConversationDetail,
  ConversationSummary,
  Message,
  PresenceOut,
} from "../lib/types";
import { TEST_TOKEN } from "./constants";
import { nextStamp } from "./factories";

export interface RecordedRequest {
  method: string;
  path: string;
  body: unknown;
  authorization: string | null;
}

interface ErrorSpec {
  status: number;
  code: string;
  message: string;
}

const NOW = "2026-12-31T10:00:00.000Z";

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function errorBody(code: string, message: string) {
  return {
    error: { code, message, details: {}, retryable: false, trace_id: "err_test" },
  };
}

function toSummary(detail: ConversationDetail): ConversationSummary {
  return {
    id: detail.id,
    title: detail.title,
    mode_override: detail.mode_override,
    created_at: detail.created_at,
    updated_at: detail.updated_at,
  };
}

export interface FakeApproval {
  id: string;
  taskId: string;
  status: ApprovalStatus;
  title: string;
  summary: string;
  risk: string;
  capability: string;
}

/**
 * In-memory stand-in for SORA Core, shaped exactly like the REST contract.
 * Turn events are pushed by each test through the FakeWebSocket so streaming
 * and failure paths stay deterministic.
 */
export class FakeCore {
  readonly requests: RecordedRequest[] = [];
  readonly conversations: ConversationDetail[] = [];
  readonly approvals = new Map<string, FakeApproval>();
  failNext: ErrorSpec | null = null;

  addApproval(overrides: Partial<FakeApproval> & { id: string }): FakeApproval {
    const approval: FakeApproval = {
      taskId: "tsk_1",
      status: "pending",
      title: "Delete old.txt",
      summary: "fs.delete inside the SORA workspace.",
      risk: "R3",
      capability: "fs.delete",
      ...overrides,
    };
    this.approvals.set(approval.id, approval);
    return approval;
  }

  /** Server-side presence, returned by the /presence endpoints. */
  presence: PresenceOut = {
    state: "dormant",
    since: NOW,
    detail: {},
    conversation_id: null,
    turn_id: null,
  };

  private conversationSeq = 0;
  private messageSeq = 0;
  private turnSeq = 0;

  failNextWith(status: number, code: string, message: string): void {
    this.failNext = { status, code, message };
  }

  /** Test helper: move the fake core's presence state forward in time. */
  setPresence(
    state: AgentState,
    detail: Record<string, unknown> = {},
    conversationId: string | null = null,
    turnId: string | null = null,
  ): PresenceOut {
    this.presence = {
      state,
      since: nextStamp(),
      detail,
      conversation_id: conversationId,
      turn_id: turnId,
    };
    return this.presence;
  }

  createConversation(title?: string): ConversationSummary {
    this.conversationSeq += 1;
    const detail: ConversationDetail = {
      id: `cnv_${this.conversationSeq}`,
      title: (title ?? "").trim() || "New session",
      mode_override: null,
      created_at: NOW,
      updated_at: NOW,
      messages: [],
      last_event_seq: 0,
    };
    this.conversations.unshift(detail);
    return toSummary(detail);
  }

  private addUserMessage(conversationId: string, content: string, clientMessageId: string) {
    const detail = this.conversations.find((item) => item.id === conversationId);
    if (!detail) return null;
    this.turnSeq += 1;
    this.messageSeq += 1;
    const turnId = `trn_${this.turnSeq}`;
    const message: Message = {
      id: `msg_${this.messageSeq}`,
      conversation_id: conversationId,
      turn_id: turnId,
      role: "user",
      content,
      status: "complete",
      route: null,
      mode: null,
      delivery: null,
      client_message_id: clientMessageId,
      error: null,
      created_at: NOW,
    };
    detail.messages.push(message);
    if (detail.title === "New session") {
      const normalized = content.replace(/\s+/g, " ").trim();
      detail.title =
        normalized.length <= 48 ? normalized : `${normalized.slice(0, 47).trimEnd()}…`;
    }
    detail.updated_at = NOW;
    return { detail, turnId, message };
  }

  handle = async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const url = new URL(
      typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url,
    );
    const method = (init?.method ?? "GET").toUpperCase();
    const headers = new Headers(init?.headers);
    const authorization = headers.get("Authorization");
    let body: unknown = null;
    if (typeof init?.body === "string" && init.body.length > 0) {
      body = JSON.parse(init.body) as unknown;
    }
    this.requests.push({ method, path: url.pathname, body, authorization });

    if (method === "GET" && url.pathname === "/api/v1/health") {
      return json(200, {
        status: "ok",
        version: "0.1.0",
        database: "ok",
        model: {
          configured_model: "qwen3.5:4b",
          runtime_reachable: true,
          runtime_version: "0.0.0-fake",
          available: true,
          installed_models: ["qwen3.5:4b"],
          error: null,
        },
      });
    }

    const fail = this.failNext;
    if (fail) {
      this.failNext = null;
      return json(fail.status, errorBody(fail.code, fail.message));
    }

    if (authorization !== `Bearer ${TEST_TOKEN}`) {
      return json(401, errorBody("UNAUTHORIZED", "A valid bearer token is required."));
    }

    if (method === "GET" && url.pathname === "/api/v1/system/info") {
      return json(200, {
        app: "SORA",
        version: "0.1.0",
        platform: "Windows",
        python_version: "3.13",
        phase: "agent_kernel",
        model: "qwen3.5:4b",
        ollama_base_url: "http://127.0.0.1:11434",
        task_execution_enabled: true,
        voice_enabled: false,
        max_user_message_chars: 8000,
      });
    }

    if (url.pathname === "/api/v1/presence") {
      if (method === "GET") return json(200, this.presence);
    }

    if (url.pathname === "/api/v1/presence/activate" && method === "POST") {
      if (this.presence.state === "dormant" || this.presence.state === "completed" || this.presence.state === "error") {
        return json(200, this.setPresence("activated"));
      }
      return json(200, this.presence);
    }

    if (url.pathname === "/api/v1/presence/dismiss" && method === "POST") {
      if (this.presence.state === "activated" || this.presence.state === "completed" || this.presence.state === "error") {
        return json(200, this.setPresence("dormant"));
      }
      return json(200, this.presence);
    }

    if (url.pathname === "/api/v1/conversations") {
      if (method === "GET") return json(200, this.conversations.map(toSummary));
      if (method === "POST") {
        const title = (body as { title?: string } | null)?.title;
        return json(201, this.createConversation(title));
      }
    }

    const approvalMatch = /^\/api\/v1\/approvals\/([^/]+)\/decision$/.exec(url.pathname);
    if (approvalMatch && method === "POST") {
      const approval = this.approvals.get(decodeURIComponent(approvalMatch[1]));
      if (!approval) return json(404, errorBody("NOT_FOUND", "Approval not found."));
      const decision = (body as { decision?: unknown } | null)?.decision;
      if (decision !== "approved" && decision !== "rejected") {
        return json(
          422,
          errorBody("VALIDATION_ERROR", "The approval decision must be 'approved' or 'rejected'."),
        );
      }
      if (approval.status !== "pending") {
        return json(
          409,
          errorBody("APPROVAL_ALREADY_DECIDED", `This approval is already ${approval.status}.`),
        );
      }
      approval.status = decision;
      if (decision === "approved") {
        // Mirrors the real core: approval resumes the task into "executing".
        this.setPresence(
          "executing",
          {
            task: {
              objective: "Delete old.txt",
              skill: "fs.delete_path",
              steps: [{ title: "Delete old.txt", status: "active" }],
              progress: { completed: 0, total: 1 },
            },
          },
          null,
          null,
        );
      } else {
        this.setPresence(
          "error",
          {
            error: {
              code: "APPROVAL_REJECTED",
              message: "The user rejected this action. Nothing was executed.",
              retryable: false,
            },
          },
          null,
          null,
        );
      }
      return json(200, {
        approval: {
          id: approval.id,
          task_id: approval.taskId,
          status: decision,
          decided_at: NOW,
          decision_channel: "ui",
          decided_by: "local-user",
        },
        task: { id: approval.taskId, status: decision === "approved" ? "queued" : "blocked" },
      });
    }

    const messageMatch = /^\/api\/v1\/conversations\/([^/]+)\/messages$/.exec(url.pathname);
    if (messageMatch && method === "POST") {
      const conversationId = decodeURIComponent(messageMatch[1]);
      const payload = body as { content: string; client_message_id: string };
      const added = this.addUserMessage(
        conversationId,
        payload.content,
        payload.client_message_id,
      );
      if (!added) {
        return json(404, errorBody("NOT_FOUND", "Conversation not found."));
      }
      return json(202, {
        conversation_id: conversationId,
        turn_id: added.turnId,
        user_message: added.message,
        duplicate: false,
      });
    }

    const conversationMatch = /^\/api\/v1\/conversations\/([^/]+)$/.exec(url.pathname);
    if (conversationMatch) {
      const conversationId = decodeURIComponent(conversationMatch[1]);
      const detail = this.conversations.find((item) => item.id === conversationId);
      if (!detail) return json(404, errorBody("NOT_FOUND", "Conversation not found."));
      if (method === "GET") return json(200, detail);
      if (method === "PATCH") {
        const mode = (body as { mode_override: string }).mode_override;
        detail.mode_override = mode === "auto" ? null : (mode as ConversationDetail["mode_override"]);
        detail.updated_at = NOW;
        return json(200, toSummary(detail));
      }
    }

    return json(404, errorBody("NOT_FOUND", "Resource not found."));
  };
}
