import { invoke } from "@tauri-apps/api/core";

import type {
  ApiErrorBody,
  ApprovalDecision,
  ApprovalDecisionResult,
  ConversationDetail,
  ConversationSummary,
  DeviceSelection,
  Health,
  LocalTask,
  MemoryDraft,
  MemoryItem,
  MessageAccepted,
  ModeOverride,
  PresenceOut,
  SystemInfo,
  SetupStatus,
  TurnError,
  VoiceDeviceSelectResult,
  VoiceDevices,
  VoiceInterruptResult,
  VoicePingResult,
  VoiceProfile,
  VoiceSettings,
  VoiceSettingsUpdateResult,
  VoiceStatus,
  WorkflowVersion,
} from "./types";
import { deviceSelectionBody, parseVoiceDevices, settingsPatch } from "./voice";

export interface RuntimeConfig {
  apiBaseUrl: string;
  token: string;
  /** True when the desktop shell launched and supervises the local core. */
  managed?: boolean;
  /** Set by the desktop shell when the managed core could not be launched. */
  startupError?: string | null;
}

interface TauriBackendConfig {
  apiBaseUrl: string;
  token: string;
  managed?: boolean;
  startupError?: string | null;
}

function trimBaseUrl(value: string): string {
  return value.replace(/\/+$/, "");
}

function isTauriRuntime(): boolean {
  return typeof window !== "undefined" && "__TAURI_INTERNALS__" in window;
}

/**
 * In the desktop shell, Tauri supplies the backend URL and per-launch token.
 * In a plain browser during development, Vite environment variables are used.
 */
export async function resolveRuntimeConfig(): Promise<RuntimeConfig> {
  if (isTauriRuntime()) {
    const config = await invoke<TauriBackendConfig>("get_backend_config");
    return {
      apiBaseUrl: trimBaseUrl(config.apiBaseUrl),
      token: config.token,
      managed: config.managed === true,
      startupError: config.startupError ?? null,
    };
  }
  const base = (import.meta.env.VITE_SORA_API_BASE as string | undefined) || "http://127.0.0.1:8765";
  const token = (import.meta.env.VITE_SORA_API_TOKEN as string | undefined) || "";
  return { apiBaseUrl: trimBaseUrl(base), token };
}

export class SoraApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly retryable: boolean;
  readonly details: Record<string, unknown>;
  readonly traceId: string | null;

  constructor(
    message: string,
    options: {
      status: number;
      code: string;
      retryable?: boolean;
      details?: Record<string, unknown>;
      traceId?: string | null;
    },
  ) {
    super(message);
    this.name = "SoraApiError";
    this.status = options.status;
    this.code = options.code;
    this.retryable = options.retryable ?? false;
    this.details = options.details ?? {};
    this.traceId = options.traceId ?? null;
  }

  static async fromResponse(response: Response): Promise<SoraApiError> {
    let body: { error?: Partial<ApiErrorBody> } | null = null;
    try {
      body = (await response.json()) as { error?: Partial<ApiErrorBody> };
    } catch {
      body = null;
    }
    const error = body?.error;
    return new SoraApiError(error?.message || `SORA Core returned HTTP ${response.status}.`, {
      status: response.status,
      code: error?.code || "HTTP_ERROR",
      retryable: error?.retryable ?? false,
      details: error?.details,
      traceId: error?.trace_id ?? null,
    });
  }
}

export function toTurnError(error: unknown): TurnError {
  if (error instanceof SoraApiError) {
    return { code: error.code, message: error.message, retryable: error.retryable };
  }
  if (error instanceof Error) {
    return {
      code: "CORE_UNREACHABLE",
      message: `SORA Core could not be reached: ${error.message}`,
      retryable: true,
    };
  }
  return {
    code: "UNKNOWN_ERROR",
    message: "An unexpected error occurred while contacting SORA Core.",
    retryable: true,
  };
}

export class SoraApi {
  private readonly base: string;
  private readonly token: string;

  constructor(config: RuntimeConfig) {
    this.base = trimBaseUrl(config.apiBaseUrl);
    this.token = config.token;
  }

  private async request<T>(
    path: string,
    init: RequestInit = {},
    authenticate = true,
  ): Promise<T> {
    const headers = new Headers(init.headers);
    headers.set("Accept", "application/json");
    if (authenticate && this.token) {
      headers.set("Authorization", `Bearer ${this.token}`);
    }
    if (init.body !== undefined && !headers.has("Content-Type")) {
      headers.set("Content-Type", "application/json");
    }

    let response: Response;
    try {
      response = await fetch(`${this.base}/api/v1${path}`, { ...init, headers });
    } catch (error) {
      if (error instanceof Error) {
        throw new SoraApiError(`SORA Core is unreachable at ${this.base}. ${error.message}`, {
          status: 0,
          code: "CORE_UNREACHABLE",
          retryable: true,
        });
      }
      throw error;
    }

    if (!response.ok) {
      throw await SoraApiError.fromResponse(response);
    }
    if (response.status === 204) return undefined as T;
    return (await response.json()) as T;
  }

  health(): Promise<Health> {
    // Health is public on the local core, so it never carries the bearer token.
    return this.request<Health>("/health", {}, false);
  }

  systemInfo(): Promise<SystemInfo> {
    return this.request<SystemInfo>("/system/info");
  }

  setupStatus(): Promise<SetupStatus> {
    return this.request("/system/setup");
  }

  listMemory(conversationId: string | null): Promise<MemoryItem[]> {
    return this.request(`/memory${conversationId ? `?conversation_id=${encodeURIComponent(conversationId)}` : ""}`);
  }

  saveMemory(body: MemoryDraft, id?: string): Promise<MemoryItem> {
    return this.request(id ? `/memory/${encodeURIComponent(id)}` : "/memory", {
      method: id ? "PUT" : "POST", body: JSON.stringify(body),
    });
  }

  forgetMemory(id: string): Promise<void> {
    return this.request(`/memory/${encodeURIComponent(id)}`, { method: "DELETE" });
  }

  listWorkflows(): Promise<WorkflowVersion[]> {
    return this.request("/workflows");
  }

  proposeWorkflow(slug: string, path: string): Promise<WorkflowVersion> {
    return this.request("/workflows/candidates", { method: "POST", body: JSON.stringify({ slug, path }) });
  }

  reviewWorkflow(item: WorkflowVersion, decision: "enable" | "disable"): Promise<WorkflowVersion> {
    return this.request(`/workflows/${encodeURIComponent(item.slug)}/${item.version}/review`, {
      method: "PUT", body: JSON.stringify({ decision, review_hash: item.review_hash }),
    });
  }

  runWorkflow(item: WorkflowVersion, conversationId: string): Promise<LocalTask> {
    return this.request(`/workflows/${encodeURIComponent(item.slug)}/${item.version}/runs`, {
      method: "POST", body: JSON.stringify({ conversation_id: conversationId, review_hash: item.review_hash }),
    });
  }

  listTasks(conversationId: string): Promise<LocalTask[]> {
    return this.request(`/tasks?conversation_id=${encodeURIComponent(conversationId)}`);
  }

  controlTask(id: string, action: "pause" | "resume" | "cancel"): Promise<LocalTask> {
    return this.request(`/tasks/${encodeURIComponent(id)}/${action}`, { method: "POST" });
  }

  getTask(id: string): Promise<LocalTask> {
    return this.request(`/tasks/${encodeURIComponent(id)}`);
  }

  listConversations(): Promise<ConversationSummary[]> {
    return this.request<ConversationSummary[]>("/conversations");
  }

  createConversation(title?: string): Promise<ConversationSummary> {
    return this.request<ConversationSummary>("/conversations", {
      method: "POST",
      body: JSON.stringify(title ? { title } : {}),
    });
  }

  getConversation(conversationId: string): Promise<ConversationDetail> {
    return this.request<ConversationDetail>(`/conversations/${encodeURIComponent(conversationId)}`);
  }

  updateModeOverride(
    conversationId: string,
    modeOverride: ModeOverride,
  ): Promise<ConversationSummary> {
    return this.request<ConversationSummary>(
      `/conversations/${encodeURIComponent(conversationId)}`,
      {
        method: "PATCH",
        body: JSON.stringify({ mode_override: modeOverride }),
      },
    );
  }

  getPresence(): Promise<PresenceOut> {
    return this.request<PresenceOut>("/presence");
  }

  activatePresence(): Promise<PresenceOut> {
    return this.request<PresenceOut>("/presence/activate", { method: "POST" });
  }

  dismissPresence(): Promise<PresenceOut> {
    return this.request<PresenceOut>("/presence/dismiss", { method: "POST" });
  }

  sendMessage(
    conversationId: string,
    content: string,
    clientMessageId: string,
  ): Promise<MessageAccepted> {
    return this.request<MessageAccepted>(
      `/conversations/${encodeURIComponent(conversationId)}/messages`,
      {
        method: "POST",
        body: JSON.stringify({ content, client_message_id: clientMessageId }),
      },
    );
  }

  /**
   * Record an approval decision for one exact pending action. The core owns
   * the decision state; the UI never assumes an approval without this call.
   */
  decideApproval(
    approvalId: string,
    decision: ApprovalDecision,
  ): Promise<ApprovalDecisionResult> {
    return this.request<ApprovalDecisionResult>(
      `/approvals/${encodeURIComponent(approvalId)}/decision`,
      {
        method: "POST",
        body: JSON.stringify({ decision }),
      },
    );
  }

  // -- Voice ----------------------------------------------------------------

  voiceStatus(): Promise<VoiceStatus> {
    return this.request<VoiceStatus>("/voice/status");
  }

  voiceProfiles(): Promise<VoiceProfile[]> {
    return this.request<VoiceProfile[]>("/voice/profiles");
  }

  activateVoiceProfile(profileId: string): Promise<VoiceProfile> {
    return this.request<VoiceProfile>(`/voice/profiles/${encodeURIComponent(profileId)}/activate`, {
      method: "POST",
    });
  }

  deactivateVoiceProfile(): Promise<VoiceStatus> {
    return this.request<VoiceStatus>("/voice/profiles/deactivate", { method: "POST" });
  }

  async voiceDevices(): Promise<VoiceDevices> {
    const raw = await this.request<unknown>("/voice/devices");
    const devices = parseVoiceDevices(raw);
    if (!devices) throw new SoraApiError("Voice devices response was malformed.", { status: 0, code: "VOICE_DEVICE_LIST_FAILED" });
    return devices;
  }

  selectVoiceDevices(selection: DeviceSelection): Promise<VoiceDeviceSelectResult> {
    return this.request<VoiceDeviceSelectResult>("/voice/devices/select", {
      method: "POST",
      body: JSON.stringify(deviceSelectionBody(selection)),
    });
  }

  voiceSettings(): Promise<VoiceSettings> {
    return this.request<VoiceSettings>("/voice/settings");
  }

  updateVoiceSettings(patch: Partial<VoiceSettings>): Promise<VoiceSettingsUpdateResult> {
    return this.request<VoiceSettingsUpdateResult>("/voice/settings", {
      method: "PATCH",
      body: JSON.stringify(settingsPatch(patch)),
    });
  }

  startVoiceSession(
    conversationId?: string | null,
    activation: "manual" | "push_to_talk" | "wake_word" = "manual",
  ): Promise<VoiceStatus> {
    const body: Record<string, unknown> = { activation };
    if (conversationId) body.conversation_id = conversationId;
    return this.request<VoiceStatus>("/voice/session/start", {
      method: "POST",
      body: JSON.stringify(body),
    });
  }

  stopVoiceSession(): Promise<VoiceStatus> {
    return this.request<VoiceStatus>("/voice/session/stop", { method: "POST" });
  }

  pushToTalk(conversationId?: string | null): Promise<VoiceStatus> {
    const body: Record<string, unknown> = {};
    if (conversationId) body.conversation_id = conversationId;
    return this.request<VoiceStatus>("/voice/push-to-talk", {
      method: "POST",
      body: JSON.stringify(body),
    });
  }

  interruptVoice(): Promise<VoiceInterruptResult> {
    return this.request<VoiceInterruptResult>("/voice/interrupt", { method: "POST" });
  }

  pingVoice(): Promise<VoicePingResult> {
    return this.request<VoicePingResult>("/voice/ping", { method: "POST" });
  }
}
