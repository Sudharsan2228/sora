import type {
  AgentState,
  ApprovalStatus,
  ConversationDetail,
  ConversationSummary,
  Message,
  PresenceOut,
  VoiceDeviceRef,
  VoiceError,
  VoiceProfile,
  VoiceSettings,
  VoiceState,
  VoiceTranscript,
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

export const FAKE_VOICE_SETTINGS: VoiceSettings = {
  input_device: null,
  output_device: null,
  echo_mode: "headset",
  barge_in_enabled: true,
  output_volume: 1.0,
  wake_word_enabled: false,
  push_to_talk_enabled: true,
  partial_transcripts: true,
  endpoint_silence_ms: 500,
  vad_threshold: 0.5,
  language: "en",
  speed: 1.0,
};

export function makeVoiceProfile(overrides: Partial<VoiceProfile> = {}): VoiceProfile {
  return {
    id: "voice_spike",
    name: "Fake Reference Voice",
    version: 1,
    engine: "f5_tts",
    checkpoint: "f5_tts",
    language: "en",
    description: "Synthetic reference voice used by desktop tests.",
    reference_audio_path: "voices/ref/fake_reference.wav",
    reference_audio_sha256: "0".repeat(64),
    reference_text: "This is a synthetic reference voice for tests.",
    speed: 1.0,
    generation_settings: {},
    style_variants: {},
    license_note: "Synthetic test asset — not a real person's voice.",
    consent_recorded: true,
    active: false,
    valid: true,
    error: null,
    source_path: "voices/voice_spike.json",
    created_at: NOW,
    updated_at: NOW,
    ...overrides,
  };
}

interface VoiceSettingsPatchError {
  status: number;
  code: string;
  message: string;
}

interface VoiceStatusFields {
  partial_transcript: string;
  active_turn_id: string | null;
  last_transcript: VoiceTranscript | null;
  last_error: VoiceError | null;
}

/** Mirror of the Core's `validate_voice_settings_changes` for UI tests. */
function applyVoiceSettingsPatch(
  current: VoiceSettings,
  raw: unknown,
): { settings: VoiceSettings } | { error: VoiceSettingsPatchError } {
  if (typeof raw !== "object" || raw === null || Array.isArray(raw)) {
    return {
      error: {
        status: 422,
        code: "VOICE_SETTING_INVALID",
        message: "Voice settings payload must be an object.",
      },
    };
  }
  const changes = raw as Record<string, unknown>;
  const unknownKeys = Object.keys(changes)
    .filter((key) => !(key in current))
    .sort();
  if (unknownKeys.length > 0) {
    return {
      error: {
        status: 422,
        code: "VOICE_SETTING_UNKNOWN",
        message: `Unknown voice setting(s): ${unknownKeys.join(", ")}.`,
      },
    };
  }
  const invalid = (message: string): { error: VoiceSettingsPatchError } => ({
    error: { status: 422, code: "VOICE_SETTING_INVALID", message },
  });
  const next: VoiceSettings = { ...current };
  for (const [key, value] of Object.entries(changes)) {
    switch (key) {
      case "echo_mode":
        if (value !== "headset" && value !== "speaker") {
          return invalid("echo_mode must be 'headset' or 'speaker'.");
        }
        next.echo_mode = value;
        break;
      case "barge_in_enabled":
      case "wake_word_enabled":
      case "push_to_talk_enabled":
      case "partial_transcripts": {
        if (typeof value !== "boolean") {
          return invalid(`'${key}' must be a boolean.`);
        }
        next[key] = value;
        break;
      }
      case "output_volume":
        if (typeof value !== "number" || !Number.isFinite(value) || value < 0 || value > 1.5) {
          return invalid("output_volume must be between 0 and 1.5.");
        }
        next.output_volume = value;
        break;
      case "speed":
        if (typeof value !== "number" || !Number.isFinite(value) || value < 0.5 || value > 2.0) {
          return invalid("speed must be between 0.5 and 2.0.");
        }
        next.speed = value;
        break;
      case "vad_threshold":
        if (typeof value !== "number" || !Number.isFinite(value) || value < 0.05 || value > 0.99) {
          return invalid("vad_threshold must be between 0.05 and 0.99.");
        }
        next.vad_threshold = value;
        break;
      case "endpoint_silence_ms":
        if (
          typeof value !== "number" ||
          !Number.isInteger(value) ||
          value < 100 ||
          value > 5000
        ) {
          return invalid("endpoint_silence_ms must be an integer between 100 and 5000.");
        }
        next.endpoint_silence_ms = value;
        break;
      case "language":
        if (value !== "en") {
          return invalid("Only language 'en' is supported by the configured voice engine.");
        }
        next.language = value;
        break;
      case "input_device":
      case "output_device":
        if (
          value !== null &&
          typeof value !== "string" &&
          (typeof value !== "number" || !Number.isInteger(value))
        ) {
          return invalid(`'${key}' must be a device index, device name or null.`);
        }
        next[key] = value as VoiceDeviceRef;
        break;
      default:
        break;
    }
  }
  return { settings: next };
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

  // -- Voice (mirrors the Core's `/api/v1/voice/*` contract) -----------------
  voiceEnabled = true;
  voiceState: VoiceState = "idle";
  voiceProfiles: VoiceProfile[] = [makeVoiceProfile()];
  voiceActiveProfileId: string | null = null;
  voiceSettings: VoiceSettings = { ...FAKE_VOICE_SETTINGS };
  voicePartialTranscript = "";
  voiceLastTranscript: VoiceTranscript | null = null;
  voiceLastError: VoiceError | null = null;
  voiceWorkerConnected = false;
  voiceWorkerVersion: string | null = null;
  voiceWorkerLastError: string | null = null;
  voiceSessionActive = false;
  voiceSessionId: string | null = null;
  voiceSessionStartedAt: string | null = null;
  voiceActivation: string | null = null;
  voiceConversationId: string | null = null;
  voiceActiveTurnId: string | null = null;
  voiceAudioLevel = 0;
  voiceDeviceList = {
    inputs: [{ index: 0, name: "Fake Microphone", hostapi: "Fake Audio" }],
    outputs: [{ index: 1, name: "Fake Headphones", hostapi: "Fake Audio" }],
    default_input: 0,
    default_output: 1,
  };

  private voiceSessionSeq = 0;

  voiceStatusPayload(): Record<string, unknown> {
    const activeProfile = this.voiceProfiles.some((p) => p.id === this.voiceActiveProfileId);
    return {
      enabled: this.voiceEnabled,
      state: this.voiceEnabled ? this.voiceState : "idle",
      worker: {
        connected: this.voiceWorkerConnected,
        version: this.voiceWorkerVersion,
        capabilities: this.voiceWorkerConnected ?
           { wake_word: false, barge_in: true, streaming: true }
          : null,
        last_error: this.voiceWorkerLastError,
      },
      session: {
        active: this.voiceSessionActive,
        id: this.voiceSessionActive ? this.voiceSessionId : null,
        conversation_id: this.voiceSessionActive ? this.voiceConversationId : null,
        profile_id: activeProfile ? this.voiceActiveProfileId : null,
        activation: this.voiceSessionActive ? this.voiceActivation : null,
        ptt_active: this.voiceSessionActive && this.voiceActivation === "push_to_talk",
        started_at: this.voiceSessionActive ? this.voiceSessionStartedAt : null,
      },
      active_profile_id: activeProfile ? this.voiceActiveProfileId : null,
      conversation_id: this.voiceConversationId,
      active_turn_id: this.voiceActiveTurnId,
      partial_transcript: this.voicePartialTranscript,
      last_transcript: this.voiceLastTranscript,
      audio_level: { source: "input", level: this.voiceAudioLevel },
      wake_word: {
        enabled: this.voiceSettings.wake_word_enabled,
        available: false,
        code: "WAKE_WORD_UNAVAILABLE",
      },
      settings: { ...this.voiceSettings },
      last_error: this.voiceLastError,
    };
  }

  /** Test helper: move the fake voice status to a public state. */
  setVoiceState(state: VoiceState, overrides: Partial<VoiceStatusFields> = {}): void {
    this.voiceState = state;
    if (overrides.partial_transcript !== undefined) {
      this.voicePartialTranscript = overrides.partial_transcript;
    }
    if (overrides.active_turn_id !== undefined) {
      this.voiceActiveTurnId = overrides.active_turn_id;
    }
    if (overrides.last_transcript !== undefined) {
      this.voiceLastTranscript = overrides.last_transcript;
    }
    if (overrides.last_error !== undefined) {
      this.voiceLastError = overrides.last_error;
    }
  }

  private startFakeVoiceSession(conversationId: string | null, activation: string): void {
    this.voiceSessionSeq += 1;
    this.voiceWorkerConnected = true;
    this.voiceWorkerVersion = "0.1.0-fake";
    this.voiceWorkerLastError = null;
    this.voiceSessionActive = true;
    this.voiceSessionId = `vsn_${this.voiceSessionSeq}`;
    this.voiceSessionStartedAt = nextStamp();
    this.voiceActivation = activation;
    this.voiceConversationId = conversationId;
    this.voiceState = "listening";
    this.voiceActiveTurnId = null;
    this.voicePartialTranscript = "";
    this.voiceLastError = null;
  }

  private stopFakeVoiceSession(): void {
    this.voiceSessionActive = false;
    this.voiceSessionId = null;
    this.voiceSessionStartedAt = null;
    this.voiceActivation = null;
    this.voiceActiveTurnId = null;
    this.voicePartialTranscript = "";
    this.voiceState = "idle";
  }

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
        phase: "voice_mvp",
        model: "qwen3.5:4b",
        ollama_base_url: "http://127.0.0.1:11434",
        task_execution_enabled: true,
        voice_enabled: this.voiceEnabled,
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

    // -- Voice ----------------------------------------------------------------

    const voiceDisabled = () =>
      json(409, errorBody("VOICE_DISABLED", "Voice is disabled in this SORA configuration."));

    if (url.pathname === "/api/v1/voice/status" && method === "GET") {
      return json(200, this.voiceStatusPayload());
    }

    if (url.pathname === "/api/v1/voice/settings") {
      if (method === "GET") return json(200, { ...this.voiceSettings });
      if (method === "PATCH") {
        if (
          body === null ||
          (typeof body === "object" && !Array.isArray(body) && Object.keys(body).length === 0)
        ) {
          return json(
            422,
            errorBody("VOICE_SETTING_EMPTY", "Provide at least one voice setting to change."),
          );
        }
        const result = applyVoiceSettingsPatch(this.voiceSettings, body);
        if ("error" in result) {
          return json(result.error.status, errorBody(result.error.code, result.error.message));
        }
        const changed = (Object.keys(body as Record<string, unknown>) as (keyof VoiceSettings)[]).filter(
          (key) => result.settings[key] !== this.voiceSettings[key],
        );
        this.voiceSettings = result.settings;
        return json(200, {
          changed,
          applied_to_worker: this.voiceEnabled && this.voiceWorkerConnected && changed.length > 0,
          settings: { ...this.voiceSettings },
        });
      }
    }

    if (url.pathname === "/api/v1/voice/profiles" && method === "GET") {
      return json(200, this.voiceProfiles.map((profile) => ({ ...profile })));
    }

    if (url.pathname === "/api/v1/voice/profiles/deactivate" && method === "POST") {
      this.voiceActiveProfileId = null;
      this.voiceProfiles = this.voiceProfiles.map((profile) => ({ ...profile, active: false }));
      return json(200, this.voiceStatusPayload());
    }

    const activateVoiceProfileMatch = /^\/api\/v1\/voice\/profiles\/([^/]+)\/activate$/.exec(
      url.pathname,
    );
    if (activateVoiceProfileMatch && method === "POST") {
      if (!this.voiceEnabled) return voiceDisabled();
      const profileId = decodeURIComponent(activateVoiceProfileMatch[1]);
      const profile = this.voiceProfiles.find((item) => item.id === profileId);
      if (!profile) return json(404, errorBody("NOT_FOUND", "Voice profile not found."));
      if (!profile.valid) {
        return json(
          409,
          errorBody(
            profile.error?.code ?? "VOICE_PROFILE_INVALID",
            profile.error?.message ?? "Voice profile is invalid.",
          ),
        );
      }
      this.voiceWorkerConnected = true;
      this.voiceWorkerVersion = "0.1.0-fake";
      this.voiceActiveProfileId = profile.id;
      this.voiceProfiles = this.voiceProfiles.map((item) => ({
        ...item,
        active: item.id === profile.id,
      }));
      return json(200, { ...this.voiceProfiles.find((item) => item.id === profile.id)! });
    }

    if (url.pathname === "/api/v1/voice/devices" && method === "GET") {
      if (!this.voiceEnabled) return voiceDisabled();
      this.voiceWorkerConnected = true;
      this.voiceWorkerVersion = this.voiceWorkerVersion ?? "0.1.0-fake";
      return json(200, {
        ...this.voiceDeviceList,
        selected_input: this.voiceSettings.input_device,
        selected_output: this.voiceSettings.output_device,
        settings: { ...this.voiceSettings },
      });
    }

    if (url.pathname === "/api/v1/voice/devices/select" && method === "POST") {
      if (!this.voiceEnabled) return voiceDisabled();
      const raw = (body ?? {}) as Record<string, unknown>;
      const patch: Record<string, unknown> = {};
      if ("input" in raw) patch.input_device = raw.input;
      if ("output" in raw) patch.output_device = raw.output;
      if (Object.keys(patch).length === 0) {
        return json(
          422,
          errorBody(
            "VOICE_DEVICE_SELECT_EMPTY",
            "Provide input and/or output (device index, name or null).",
          ),
        );
      }
      const result = applyVoiceSettingsPatch(this.voiceSettings, patch);
      if ("error" in result) {
        return json(result.error.status, errorBody(result.error.code, result.error.message));
      }
      this.voiceSettings = result.settings;
      this.voiceWorkerConnected = true;
      this.voiceWorkerVersion = this.voiceWorkerVersion ?? "0.1.0-fake";
      return json(200, {
        selected_input: this.voiceSettings.input_device,
        selected_output: this.voiceSettings.output_device,
        changed: Object.keys(patch),
        applied_to_worker: true,
        applies_to: "next_session",
        settings: { ...this.voiceSettings },
      });
    }

    if (url.pathname === "/api/v1/voice/session/start" && method === "POST") {
      if (!this.voiceEnabled) return voiceDisabled();
      if (this.voiceSessionActive) return json(200, this.voiceStatusPayload());
      const raw = (body ?? {}) as { conversation_id?: unknown; activation?: unknown };
      const conversationId =
        typeof raw.conversation_id === "string" ? raw.conversation_id : null;
      if (
        conversationId &&
        !this.conversations.some((item) => item.id === conversationId)
      ) {
        return json(404, errorBody("NOT_FOUND", "Conversation not found."));
      }
      const activation = typeof raw.activation === "string" ? raw.activation : "manual";
      this.startFakeVoiceSession(conversationId, activation);
      this.setPresence(
        "listening",
        { voice: true, reason: "session_started" },
        conversationId,
        null,
      );
      return json(200, this.voiceStatusPayload());
    }

    if (url.pathname === "/api/v1/voice/session/stop" && method === "POST") {
      this.stopFakeVoiceSession();
      if (this.presence.state === "listening" || this.presence.state === "speaking") {
        this.setPresence(
          "completed",
          { voice: true, reason: "session_stopped" },
          this.voiceConversationId,
          null,
        );
      }
      return json(200, this.voiceStatusPayload());
    }

    if (url.pathname === "/api/v1/voice/push-to-talk" && method === "POST") {
      if (!this.voiceEnabled) return voiceDisabled();
      if (this.voiceSessionActive) {
        this.stopFakeVoiceSession();
        if (this.presence.state === "listening" || this.presence.state === "speaking") {
          this.setPresence(
            "completed",
            { voice: true, reason: "session_stopped" },
            this.voiceConversationId,
            null,
          );
        }
        return json(200, this.voiceStatusPayload());
      }
      const raw = (body ?? {}) as { conversation_id?: unknown };
      const conversationId =
        typeof raw.conversation_id === "string" ? raw.conversation_id : null;
      this.startFakeVoiceSession(conversationId, "push_to_talk");
      this.setPresence(
        "listening",
        { voice: true, reason: "session_started" },
        conversationId,
        null,
      );
      return json(200, this.voiceStatusPayload());
    }

    if (url.pathname === "/api/v1/voice/interrupt" && method === "POST") {
      // Tests drive the UI with websocket events without round-tripping them
      // through the fake's voice fields, so presence `speaking` also counts as
      // an active playback epoch here.
      if (
        this.voiceState === "speaking" ||
        this.voiceActiveTurnId !== null ||
        this.presence.state === "speaking"
      ) {
        const turnId = this.voiceActiveTurnId ?? "trn_1";
        this.voiceState = "interrupted";
        this.voiceActiveTurnId = null;
        this.voicePartialTranscript = "";
        if (
          this.presence.state === "speaking" ||
          this.presence.state === "thinking" ||
          this.presence.state === "listening"
        ) {
          this.setPresence(
            "listening",
            { voice: true, reason: "user_stop" },
            this.voiceConversationId,
            null,
          );
        }
        return json(200, {
          interrupted: true,
          epoch: 1,
          turn_id: turnId,
          reason: "user_stop",
        });
      }
      return json(200, { interrupted: false, reason: "nothing_playing" });
    }

    if (url.pathname === "/api/v1/voice/ping" && method === "POST") {
      if (!this.voiceEnabled) return voiceDisabled();
      this.voiceWorkerConnected = true;
      this.voiceWorkerVersion = "0.1.0-fake";
      return json(200, {
        ok: true,
        protocol: 1,
        version: "0.1.0-fake",
        state: this.voiceState,
      });
    }

    if (url.pathname === "/api/v1/voice/metrics" && method === "GET") {
      return json(200, {
        connected: this.voiceWorkerConnected,
        worker: this.voiceWorkerConnected ? { state: this.voiceState } : null,
        error: null,
        core: {
          enabled: this.voiceEnabled,
          session_active: this.voiceSessionActive,
          epoch: 0,
          bridge_turns: 0,
          interrupted_epochs: 0,
          last_error: this.voiceLastError,
        },
      });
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
