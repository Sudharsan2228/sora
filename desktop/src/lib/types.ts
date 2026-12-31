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
}
