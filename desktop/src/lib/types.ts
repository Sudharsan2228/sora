export const MODES = ["casual", "focus", "supportive", "excited", "explanation"] as const;
export type Mode = (typeof MODES)[number];
export type ModeOverride = Mode | "auto";
export type Route = "converse" | "task";
export type MessageRole = "user" | "assistant";
export type MessageStatus = "complete" | "error";

export const MODE_LABELS: Record<Mode, string> = {
  casual: "Casual",
  focus: "Focus",
  supportive: "Supportive",
  excited: "Excited",
  explanation: "Explanation",
};

export interface TurnError {
  code: string;
  message: string;
  retryable: boolean;
}

export interface Delivery {
  memory_sources?: MemorySource[];
  mode?: Mode;
  route?: Route | null;
  objective?: string;
  task_execution_enabled?: boolean;
  task_id?: string;
  task_status?: string;
  /** True only for the terminal task message of a turn; false while more is coming. */
  task_final?: boolean;
  voice_profile_id?: string | null;
  spoken?: boolean;
  interrupted?: boolean;
  interrupted_reason?: string | null;
  voice_epoch?: number;
  chunks_spoken?: number;
}

export interface MemorySource {
  id: string;
  label: string;
  kind: "preference" | "fact" | "episode";
  source_id: string | null;
}

export interface MemoryItem extends MemorySource {
  scope: string;
  value: string;
  sensitivity: "normal" | "private";
  updated_at: string;
}

export interface MemoryDraft {
  label: string;
  value: string;
  kind: "preference" | "fact";
  conversation_id: string | null;
  sensitivity: "normal" | "private";
}

export interface WorkflowVersion {
  slug: string;
  version: number;
  draft: { name: string; plan: { steps: Array<Record<string, unknown>> } };
  pin: Record<string, string>;
  review_hash: string;
  source_path: string;
  status: "candidate" | "enabled" | "disabled";
}

export interface LocalTask {
  id: string;
  objective: string;
  status: string;
  error_message: string | null;
}

export interface SetupStatus {
  ollama_reachable: boolean;
  model_installed: boolean;
  model: string;
  voice_status: "disabled" | "missing_runtime" | "configured" | "connected";
  voice_profile_active: boolean;
}

export interface Message {
  id: string;
  conversation_id: string;
  turn_id: string;
  role: MessageRole;
  content: string;
  status: MessageStatus;
  route: Route | null;
  mode: Mode | null;
  delivery: Delivery | null;
  client_message_id: string | null;
  error: TurnError | null;
  created_at: string;
}

export interface ConversationSummary {
  id: string;
  title: string;
  mode_override: Mode | null;
  created_at: string;
  updated_at: string;
}

export interface ConversationDetail extends ConversationSummary {
  messages: Message[];
  last_event_seq: number;
}

export interface ModelHealth {
  configured_model: string;
  runtime_reachable: boolean;
  runtime_version: string | null;
  available: boolean;
  installed_models: string[];
  error: string | null;
}

export interface Health {
  status: "ok";
  version: string;
  database: "ok";
  model: ModelHealth;
}

export interface SystemInfo {
  app: string;
  version: string;
  platform: string;
  python_version: string;
  phase: string;
  model: string;
  ollama_base_url: string;
  task_execution_enabled: boolean;
  voice_enabled: boolean;
  max_user_message_chars: number;
}

export interface ModelsInfo {
  configured_model: string;
  runtime_reachable: boolean;
  runtime_version: string | null;
  model_available: boolean;
  installed_models: string[];
  error: string | null;
}

export interface MessageAccepted {
  conversation_id: string;
  turn_id: string;
  user_message: Message;
  duplicate: boolean;
}

export interface EventEnvelope {
  v: number;
  seq: number;
  ts: string;
  type: string;
  conversation_id: string | null;
  turn_id: string | null;
  /** Set when the event belongs to a task; task-scoped events share this id. */
  task_id: string | null;
  payload: Record<string, unknown>;
}

export type ApprovalDecision = "approved" | "rejected";
export type ApprovalStatus =
  | "pending"
  | ApprovalDecision
  | "cancelled"
  | "expired"
  | "invalidated";

/** Wire shape of POST /api/v1/approvals/{id}/decision. */
export interface ApprovalDecisionResult {
  approval: {
    id: string;
    task_id: string;
    status: ApprovalStatus;
    decided_at: string | null;
    decision_channel: string | null;
    decided_by: string | null;
  };
  task: {
    id: string;
    status: string;
  };
}

export interface ApiErrorBody extends TurnError {
  details?: Record<string, unknown>;
  trace_id?: string;
}

/** Public activity states published by SORA Core as `agent.state` events. */
export const AGENT_STATES = [
  "dormant",
  "activated",
  "listening",
  "thinking",
  "speaking",
  "executing",
  "approval_required",
  "completed",
  "error",
] as const;
export type AgentState = (typeof AGENT_STATES)[number];

export interface Presence {
  state: AgentState;
  detail: Record<string, unknown>;
  conversationId: string | null;
  turnId: string | null;
  since: string | null;
}

/** Wire shape of GET /api/v1/presence and the POST activate/dismiss replies. */
export interface PresenceOut {
  state: AgentState;
  since: string;
  detail: Record<string, unknown>;
  conversation_id: string | null;
  turn_id: string | null;
}

/** Contract for `executing` presence detail (driven by the Phase 2 task engine). */
export type TaskStepStatus = "pending" | "active" | "done" | "failed" | "skipped";

export interface TaskStep {
  title: string;
  status: TaskStepStatus;
}

export interface TaskDetail {
  id?: string;
  objective: string;
  skill: string | null;
  steps: TaskStep[];
  progress: { completed: number; total: number } | null;
}

/** Contract for `approval_required` presence detail (Phase 2 security kernel). */
export interface ApprovalDetail {
  id: string | null;
  title: string;
  summary: string;
  risk: string | null;
  capability?: string | null;
  arguments?: Record<string, unknown>;
  expiresAt?: string | null;
}

/** Public voice states reported by `GET /api/v1/voice/status`. */
export const VOICE_STATES = [
  "idle",
  "listening",
  "transcribing",
  "thinking",
  "speaking",
  "interrupted",
  "error",
] as const;
export type VoiceState = (typeof VOICE_STATES)[number];

export const VOICE_STATE_LABELS: Record<VoiceState, string> = {
  idle: "Idle",
  listening: "Listening",
  transcribing: "Transcribing",
  thinking: "Thinking",
  speaking: "Speaking",
  interrupted: "Interrupted",
  error: "Error",
};

export type VoiceEchoMode = "headset" | "speaker";
export type VoiceDeviceRef = number | string | null;

export interface VoiceSettings {
  input_device: VoiceDeviceRef;
  output_device: VoiceDeviceRef;
  echo_mode: VoiceEchoMode;
  barge_in_enabled: boolean;
  output_volume: number;
  wake_word_enabled: boolean;
  push_to_talk_enabled: boolean;
  partial_transcripts: boolean;
  endpoint_silence_ms: number;
  vad_threshold: number;
  language: string;
  speed: number;
}

export interface VoiceSettingsUpdateResult {
  changed: string[];
  applied_to_worker: boolean;
  settings: VoiceSettings;
}

export interface VoiceDevice {
  index: number;
  name: string;
  hostapi?: string;
}

/** Normalised audio device listing (worker `devices.list` + core selection). */
export interface VoiceDevices {
  inputs: VoiceDevice[];
  outputs: VoiceDevice[];
  defaultInput: number | null;
  defaultOutput: number | null;
  selectedInput: VoiceDeviceRef;
  selectedOutput: VoiceDeviceRef;
}

export interface DeviceSelection {
  input?: VoiceDeviceRef;
  output?: VoiceDeviceRef;
}

export interface VoiceDeviceSelectResult {
  selected_input: VoiceDeviceRef;
  selected_output: VoiceDeviceRef;
  changed: string[];
  applied_to_worker: boolean;
  applies_to: string;
  settings: VoiceSettings;
}

export interface VoiceWakeWord {
  enabled: boolean;
  available: boolean;
  code: string | null;
}

export interface VoiceCapabilities {
  connected: boolean;
  version: string | null;
  capabilities: Record<string, unknown> | null;
  last_error: string | null;
}

export interface VoiceSession {
  active: boolean;
  id: string | null;
  conversation_id: string | null;
  profile_id: string | null;
  activation: string | null;
  ptt_active: boolean;
  started_at: string | null;
}

export interface VoiceTranscript {
  kind: "partial" | "final";
  text: string;
  utterance_id: string | null;
  turn_id: string | null;
  conversation_id: string | null;
  speech_ms: number | null;
}

export interface VoiceAudioLevel {
  source: "input" | "output";
  level: number;
}

export interface VoiceError {
  code: string;
  message: string;
  source: string;
  retryable: boolean;
}

export interface VoiceStatus {
  enabled: boolean;
  state: VoiceState;
  worker: VoiceCapabilities;
  session: VoiceSession;
  active_profile_id: string | null;
  conversation_id: string | null;
  active_turn_id: string | null;
  partial_transcript: string;
  last_transcript: VoiceTranscript | null;
  audio_level: VoiceAudioLevel;
  wake_word: VoiceWakeWord;
  settings: VoiceSettings;
  last_error: VoiceError | null;
}

export interface VoiceProfile {
  id: string;
  name: string;
  version: number;
  engine: string;
  checkpoint: string;
  language: string;
  description: string;
  reference_audio_path: string;
  reference_audio_sha256: string;
  reference_text: string;
  speed: number;
  generation_settings: Record<string, unknown>;
  style_variants: Record<string, unknown>;
  license_note: string;
  consent_recorded: boolean;
  active: boolean;
  valid: boolean;
  error: { code?: string; message?: string } | null;
  source_path: string;
  created_at: string;
  updated_at: string;
}

export interface VoiceInterruptResult {
  interrupted: boolean;
  reason?: string;
  epoch?: number;
  turn_id?: string | null;
}

export interface VoicePingResult {
  ok: boolean;
  protocol?: number;
  version?: string;
  state?: string;
}
