import {
  VOICE_STATES,
  type DeviceSelection,
  type EventEnvelope,
  type VoiceAudioLevel,
  type VoiceCapabilities,
  type VoiceDevice,
  type VoiceDeviceRef,
  type VoiceDevices,
  type VoiceEchoMode,
  type VoiceError,
  type VoiceInterruptResult,
  type VoiceProfile,
  type VoiceSession,
  type VoiceSettings,
  type VoiceState,
  type VoiceStatus,
  type VoiceTranscript,
  type VoiceWakeWord,
} from "./types";

/** Defaults mirrored from the Core's `DEFAULT_VOICE_SETTINGS`. */
export const DEFAULT_VOICE_SETTINGS: VoiceSettings = {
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

/** Settings ranges enforced by the Core (used by the settings controls). */
export const VOICE_LIMITS = {
  speedMin: 0.5,
  speedMax: 2.0,
  speedStep: 0.05,
  volumeMin: 0,
  volumeMax: 1.5,
  volumeStep: 0.05,
} as const;

export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isFiniteNumber(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

export function isVoiceState(value: unknown): value is VoiceState {
  return typeof value === "string" && (VOICE_STATES as readonly string[]).includes(value);
}

export function isVoiceEventType(type: string): boolean {
  return type.startsWith("voice.");
}

function isDeviceRef(value: unknown): value is VoiceDeviceRef {
  return value === null || typeof value === "string" || isFiniteNumber(value);
}

function asDeviceRef(value: unknown, fallback: VoiceDeviceRef = null): VoiceDeviceRef {
  return isDeviceRef(value) ? value : fallback;
}

export function parseVoiceSettings(value: unknown): VoiceSettings | null {
  if (!isRecord(value)) return null;
  const echo = value.echo_mode;
  if (echo !== "headset" && echo !== "speaker") return null;
  if (
    !isDeviceRef(value.input_device) ||
    !isDeviceRef(value.output_device) ||
    typeof value.barge_in_enabled !== "boolean" ||
    !isFiniteNumber(value.output_volume) ||
    typeof value.wake_word_enabled !== "boolean" ||
    typeof value.push_to_talk_enabled !== "boolean" ||
    typeof value.partial_transcripts !== "boolean" ||
    !isFiniteNumber(value.endpoint_silence_ms) ||
    !isFiniteNumber(value.vad_threshold) ||
    typeof value.language !== "string" ||
    !isFiniteNumber(value.speed)
  ) {
    return null;
  }
  return {
    input_device: value.input_device,
    output_device: value.output_device,
    echo_mode: echo,
    barge_in_enabled: value.barge_in_enabled,
    output_volume: value.output_volume,
    wake_word_enabled: value.wake_word_enabled,
    push_to_talk_enabled: value.push_to_talk_enabled,
    partial_transcripts: value.partial_transcripts,
    endpoint_silence_ms: value.endpoint_silence_ms,
    vad_threshold: value.vad_threshold,
    language: value.language,
    speed: value.speed,
  };
}

export function parseVoiceProfile(value: unknown): VoiceProfile | null {
  if (!isRecord(value)) return null;
  if (typeof value.id !== "string" || typeof value.name !== "string") return null;
  if (!isFiniteNumber(value.version)) return null;
  const error =
    isRecord(value.error) && typeof value.error.message === "string" ?
       {
        code: typeof value.error.code === "string" ? value.error.code : undefined,
        message: value.error.message,
      }
    : null;
  return {
    id: value.id,
    name: value.name,
    version: value.version,
    engine: typeof value.engine === "string" ? value.engine : "",
    checkpoint: typeof value.checkpoint === "string" ? value.checkpoint : "",
    language: typeof value.language === "string" ? value.language : "en",
    description: typeof value.description === "string" ? value.description : "",
    reference_audio_path:
      typeof value.reference_audio_path === "string" ? value.reference_audio_path : "",
    reference_audio_sha256:
      typeof value.reference_audio_sha256 === "string" ? value.reference_audio_sha256 : "",
    reference_text: typeof value.reference_text === "string" ? value.reference_text : "",
    speed: isFiniteNumber(value.speed) ? value.speed : 1.0,
    generation_settings: isRecord(value.generation_settings) ? value.generation_settings : {},
    style_variants: isRecord(value.style_variants) ? value.style_variants : {},
    license_note: typeof value.license_note === "string" ? value.license_note : "",
    consent_recorded: value.consent_recorded === true,
    active: value.active === true,
    valid: value.valid !== false,
    error,
    source_path: typeof value.source_path === "string" ? value.source_path : "",
    created_at: typeof value.created_at === "string" ? value.created_at : "",
    updated_at: typeof value.updated_at === "string" ? value.updated_at : "",
  };
}

export function parseVoiceProfiles(value: unknown): VoiceProfile[] {
  if (!Array.isArray(value)) return [];
  return value
    .map(parseVoiceProfile)
    .filter((profile): profile is VoiceProfile => profile !== null);
}

function parseDevicesList(value: unknown): VoiceDevice[] {
  if (!Array.isArray(value)) return [];
  const devices: VoiceDevice[] = [];
  for (const item of value) {
    if (!isRecord(item) || !isFiniteNumber(item.index) || typeof item.name !== "string") continue;
    devices.push({
      index: item.index,
      name: item.name,
      hostapi: typeof item.hostapi === "string" ? item.hostapi : undefined,
    });
  }
  return devices;
}

/**
 * Normalise `GET /api/v1/voice/devices`. Core passes the worker's
 * `devices.list` result through and adds the current selection; older worker
 * builds used `input` / `output`, so both spellings are accepted.
 */
export function parseVoiceDevices(value: unknown): VoiceDevices | null {
  if (!isRecord(value)) return null;
  return {
    inputs: parseDevicesList(value.inputs ?? value.input),
    outputs: parseDevicesList(value.outputs ?? value.output),
    defaultInput: isFiniteNumber(value.default_input) ? value.default_input : null,
    defaultOutput: isFiniteNumber(value.default_output) ? value.default_output : null,
    selectedInput: asDeviceRef(value.selected_input),
    selectedOutput: asDeviceRef(value.selected_output),
  };
}

function parseVoiceCapabilities(value: unknown): VoiceCapabilities {
  if (!isRecord(value)) {
    return { connected: false, version: null, capabilities: null, last_error: null };
  }
  return {
    connected: value.connected === true,
    version: typeof value.version === "string" ? value.version : null,
    capabilities: isRecord(value.capabilities) ? value.capabilities : null,
    last_error: typeof value.last_error === "string" ? value.last_error : null,
  };
}

function parseVoiceSession(value: unknown): VoiceSession {
  if (!isRecord(value)) {
    return {
      active: false,
      id: null,
      conversation_id: null,
      profile_id: null,
      activation: null,
      ptt_active: false,
      started_at: null,
    };
  }
  return {
    active: value.active === true,
    id: typeof value.id === "string" ? value.id : null,
    conversation_id: typeof value.conversation_id === "string" ? value.conversation_id : null,
    profile_id: typeof value.profile_id === "string" ? value.profile_id : null,
    activation: typeof value.activation === "string" ? value.activation : null,
    ptt_active: value.ptt_active === true,
    started_at: typeof value.started_at === "string" ? value.started_at : null,
  };
}

function parseWakeWord(value: unknown): VoiceWakeWord {
  if (!isRecord(value)) return { enabled: false, available: false, code: "WAKE_WORD_UNAVAILABLE" };
  return {
    enabled: value.enabled === true,
    available: value.available === true,
    code: typeof value.code === "string" ? value.code : null,
  };
}

function parseAudioLevel(value: unknown): VoiceAudioLevel {
  if (!isRecord(value)) return { source: "input", level: 0 };
  const level = isFiniteNumber(value.level) ? Math.max(0, Math.min(1, value.level)) : 0;
  return { source: value.source === "output" ? "output" : "input", level };
}

export function parseVoiceTranscript(value: unknown): VoiceTranscript | null {
  if (!isRecord(value)) return null;
  if (value.kind !== "partial" && value.kind !== "final") return null;
  if (typeof value.text !== "string") return null;
  return {
    kind: value.kind,
    text: value.text,
    utterance_id: typeof value.utterance_id === "string" ? value.utterance_id : null,
    turn_id: typeof value.turn_id === "string" ? value.turn_id : null,
    conversation_id: typeof value.conversation_id === "string" ? value.conversation_id : null,
    speech_ms: isFiniteNumber(value.speech_ms) ? value.speech_ms : null,
  };
}

export function parseVoiceError(value: unknown): VoiceError | null {
  if (!isRecord(value) || typeof value.message !== "string") return null;
  return {
    code: typeof value.code === "string" ? value.code : "VOICE_ERROR",
    message: value.message,
    source: typeof value.source === "string" ? value.source : "worker",
    retryable: value.retryable === true,
  };
}

/** Parse `GET /api/v1/voice/status` (and the session start/stop replies). */
export function parseVoiceStatus(value: unknown): VoiceStatus | null {
  if (!isRecord(value)) return null;
  if (!isVoiceState(value.state)) return null;
  const settings = parseVoiceSettings(value.settings);
  if (!settings) return null;
  const transcript =
    value.last_transcript === null || value.last_transcript === undefined ?
       null
      : parseVoiceTranscript(value.last_transcript);
  const lastError =
    value.last_error === null || value.last_error === undefined ?
       null
      : parseVoiceError(value.last_error);
  return {
    enabled: value.enabled === true,
    state: value.state,
    worker: parseVoiceCapabilities(value.worker),
    session: parseVoiceSession(value.session),
    active_profile_id: typeof value.active_profile_id === "string" ? value.active_profile_id : null,
    conversation_id: typeof value.conversation_id === "string" ? value.conversation_id : null,
    active_turn_id: typeof value.active_turn_id === "string" ? value.active_turn_id : null,
    partial_transcript: typeof value.partial_transcript === "string" ? value.partial_transcript : "",
    last_transcript: transcript,
    audio_level: parseAudioLevel(value.audio_level),
    wake_word: parseWakeWord(value.wake_word),
    settings,
    last_error: lastError,
  };
}

export function parseVoiceInterruptResult(value: unknown): VoiceInterruptResult {
  if (!isRecord(value)) return { interrupted: false, reason: "nothing_playing" };
  return {
    interrupted: value.interrupted === true,
    reason: typeof value.reason === "string" ? value.reason : undefined,
    epoch: isFiniteNumber(value.epoch) ? value.epoch : undefined,
    turn_id: typeof value.turn_id === "string" ? value.turn_id : null,
  };
}

/**
 * Turn a single measured audio level (0..1) into waveform bar heights driven
 * by that level. Returns an empty list for silence so the waveform falls back
 * to its ambient animation instead of inventing motion.
 */
export function levelToBars(level: number, count = 7): number[] {
  if (!Number.isFinite(level) || level <= 0.01) return [];
  const weights = [1.15, 1.8, 2.25, 1.55, 2.05, 1.4, 1.0, 1.35, 1.7];
  return Array.from({ length: Math.max(1, count) }, (_, index) => {
    const weight = weights[index % weights.length] ?? 1;
    return Math.max(0.12, Math.min(1, level * weight));
  });
}

/** Build the request body for `PATCH /api/v1/voice/settings`. */
export function settingsPatch(patch: Partial<VoiceSettings>): Record<string, unknown> {
  return { ...patch };
}

export function deviceSelectionBody(selection: DeviceSelection): Record<string, unknown> {
  const body: Record<string, unknown> = {};
  if ("input" in selection) body.input = selection.input ?? null;
  if ("output" in selection) body.output = selection.output ?? null;
  return body;
}

// --------------------------------------------------------------------------- //
// Voice UI reducer
// --------------------------------------------------------------------------- //

export interface VoiceUiState {
  status: VoiceStatus | null;
  profiles: VoiceProfile[];
  devices: VoiceDevices | null;
}

export const initialVoiceUiState: VoiceUiState = {
  status: null,
  profiles: [],
  devices: null,
};

export type VoiceAction =
  | { type: "voice.status"; status: VoiceStatus }
  | { type: "voice.settings"; settings: VoiceSettings }
  | { type: "voice.profiles"; profiles: VoiceProfile[] }
  | { type: "voice.devices"; devices: VoiceDevices | null }
  | { type: "voice.profile"; profile: VoiceProfile }
  | { type: "voice.event"; event: EventEnvelope }
  | { type: "voice.error.dismissed" }
  | { type: "voice.reset" };

function upsertProfile(profiles: VoiceProfile[], profile: VoiceProfile): VoiceProfile[] {
  const exists = profiles.some((item) => item.id === profile.id);
  const next = exists ?
     profiles.map((item) => (item.id === profile.id ? profile : item))
    : [...profiles, profile];
  return next.sort((a, b) => a.name.localeCompare(b.name));
}

function applyProfileToStatus(status: VoiceStatus, profile: VoiceProfile): VoiceStatus {
  const activeId = profile.active ? profile.id : status.active_profile_id;
  return {
    ...status,
    active_profile_id: activeId,
    session:
      activeId === null ?
         { ...status.session, profile_id: null }
        : status.active_profile_id === activeId ?
           status.session
          : { ...status.session, profile_id: activeId },
  };
}

function reduceVoiceEvent(state: VoiceUiState, event: EventEnvelope): VoiceUiState {
  const status = state.status;
  const payload = isRecord(event.payload) ? event.payload : {};
  switch (event.type) {
    case "voice.state_changed": {
      if (!status || !isVoiceState(payload.state)) return state;
      // After barge-in / manual stop the public state stays `interrupted`
      // until new speech arrives; the worker's follow-up `listening` state
      // transition is about its own capture loop, not a new user utterance.
      if (status.state === "interrupted" && payload.state === "listening") return state;
      return { ...state, status: { ...status, state: payload.state } };
    }

    case "voice.transcript": {
      if (!status) return state;
      const transcript = parseVoiceTranscript(payload);
      if (!transcript) return state;
      if (transcript.kind === "partial") {
        const listening =
          status.session.active && status.active_turn_id === null && status.state !== "error";
        return {
          ...state,
          status: {
            ...status,
            partial_transcript: transcript.text,
            last_transcript: transcript,
            state: listening ? "listening" : status.state,
          },
        };
      }
      return {
        ...state,
        status: {
          ...status,
          partial_transcript: "",
          last_transcript: transcript,
          active_turn_id: transcript.turn_id ?? status.active_turn_id,
          state: transcript.turn_id ? "thinking" : status.state,
        },
      };
    }

    case "voice.level": {
      if (!status) return state;
      const source = payload.source === "output" ? "output" : "input";
      const level = isFiniteNumber(payload.level) ?
         Math.max(0, Math.min(1, payload.level))
        : 0;
      return { ...state, status: { ...status, audio_level: { source, level } } };
    }

    case "voice.speech_started": {
      if (!status) return state;
      return {
        ...state,
        status: {
          ...status,
          state: "speaking",
          active_turn_id: typeof payload.turn_id === "string" ? payload.turn_id : status.active_turn_id,
        },
      };
    }

    case "voice.speech_ended": {
      if (!status) return state;
      const endedTurnId = typeof payload.turn_id === "string" ? payload.turn_id : null;
      const activeTurnId =
        endedTurnId !== null && status.active_turn_id === endedTurnId ? null : status.active_turn_id;
      const nextState: VoiceState =
        status.session.active ?
           activeTurnId ? "thinking"
          : "listening"
        : "idle";
      return {
        ...state,
        status: {
          ...status,
          state: nextState,
          active_turn_id: activeTurnId,
          audio_level: { ...status.audio_level, level: 0 },
        },
      };
    }

    case "voice.interrupted": {
      if (!status) return state;
      return {
        ...state,
        status: {
          ...status,
          state: "interrupted",
          active_turn_id: null,
          partial_transcript: "",
          audio_level: { ...status.audio_level, level: 0 },
        },
      };
    }

    case "voice.error": {
      if (!status) return state;
      const error = parseVoiceError(payload);
      if (!error) return state;
      return { ...state, status: { ...status, last_error: error } };
    }

    case "voice.session_started": {
      if (!status) return state;
      const profileId =
        typeof payload.profile_id === "string" ? payload.profile_id : status.active_profile_id;
      return {
        ...state,
        status: {
          ...status,
          state: "listening",
          conversation_id:
            typeof payload.conversation_id === "string" ?
               payload.conversation_id
              : status.conversation_id,
          active_profile_id: profileId,
          active_turn_id: null,
          partial_transcript: "",
          session: {
            active: true,
            id: typeof payload.session_id === "string" ? payload.session_id : status.session.id,
            conversation_id:
              typeof payload.conversation_id === "string" ?
                 payload.conversation_id
                : status.session.conversation_id,
            profile_id: profileId,
            activation:
              typeof payload.activation === "string" ?
                 payload.activation
                : status.session.activation,
            ptt_active: payload.activation === "push_to_talk",
            started_at: status.session.started_at ?? new Date().toISOString(),
          },
        },
      };
    }

    case "voice.session_stopped": {
      if (!status) return state;
      const workerFailure =
        payload.reason === "worker_disconnected" || payload.reason === "device_error";
      return {
        ...state,
        status: {
          ...status,
          state: workerFailure ? "error" : "idle",
          partial_transcript: "",
          active_turn_id: null,
          audio_level: { ...status.audio_level, level: 0 },
          session: {
            ...status.session,
            active: false,
            id: null,
            activation: null,
            ptt_active: false,
            started_at: null,
          },
        },
      };
    }

    case "voice.settings_updated": {
      if (!status) return state;
      const settings = parseVoiceSettings(payload.settings);
      if (!settings) return state;
      return { ...state, status: { ...status, settings } };
    }

    case "voice.profile_created":
    case "voice.profile_updated": {
      const profile = parseVoiceProfile(payload.profile);
      if (!profile) return state;
      const profiles = upsertProfile(state.profiles, profile);
      return {
        ...state,
        profiles,
        status: status ? applyProfileToStatus(status, profile) : null,
      };
    }

    case "voice.profile_activated": {
      const profile = parseVoiceProfile(payload.profile);
      const profileId =
        profile?.id ?? (typeof payload.profile_id === "string" ? payload.profile_id : null);
      if (!profile && !profileId) return state;
      if (!status) {
        return profile ? { ...state, profiles: upsertProfile(state.profiles, profile) } : state;
      }
      const activeId = profileId as string;
      const nextProfiles =
        profile ?
           upsertProfile(
            state.profiles.map((item) => ({ ...item, active: item.id === activeId })),
            { ...profile, active: true },
          )
          : state.profiles.map((item) => ({ ...item, active: item.id === activeId }));
      return {
        ...state,
        profiles: nextProfiles,
        status: {
          ...status,
          active_profile_id: activeId,
          session: { ...status.session, profile_id: activeId },
        },
      };
    }

    case "voice.profile_deactivated": {
      if (!status) return state;
      return {
        ...state,
        profiles: state.profiles.map((item) => ({ ...item, active: false })),
        status: {
          ...status,
          active_profile_id: null,
          session: { ...status.session, profile_id: null },
        },
      };
    }

    default:
      return state;
  }
}

export function voiceReducer(state: VoiceUiState, action: VoiceAction): VoiceUiState {
  switch (action.type) {
    case "voice.status": {
      const activeId = action.status.active_profile_id;
      return {
        ...state,
        status: action.status,
        profiles:
          state.profiles.length > 0 ?
             state.profiles.map((item) => ({ ...item, active: item.id === activeId }))
            : state.profiles,
      };
    }

    case "voice.settings": {
      if (!state.status) return state;
      return { ...state, status: { ...state.status, settings: action.settings } };
    }

    case "voice.profiles": {
      const activeId = state.status?.active_profile_id ?? null;
      return {
        ...state,
        profiles: [...action.profiles]
          .map((item) => ({ ...item, active: activeId ? item.id === activeId : item.active }))
          .sort((a, b) => a.name.localeCompare(b.name)),
      };
    }

    case "voice.devices":
      return { ...state, devices: action.devices };

    case "voice.profile": {
      const profiles = upsertProfile(
        action.profile.active ?
           state.profiles.map((item) => ({ ...item, active: item.id === action.profile.id }))
          : state.profiles,
        action.profile,
      );
      return {
        ...state,
        profiles,
        status: state.status ? applyProfileToStatus(state.status, action.profile) : null,
      };
    }

    case "voice.event":
      return isVoiceEventType(action.event.type) ? reduceVoiceEvent(state, action.event) : state;

    case "voice.error.dismissed": {
      if (!state.status || state.status.last_error === null) return state;
      return { ...state, status: { ...state.status, last_error: null } };
    }

    case "voice.reset":
      return initialVoiceUiState;

    default:
      return state;
  }
}

/** Text for the voice activity strip while a session is active. */
export function voiceSessionHint(status: VoiceStatus | null): string | null {
  if (!status || !status.enabled || !status.session.active) return null;
  switch (status.state) {
    case "listening":
      return status.partial_transcript ? `“${status.partial_transcript}”` : "Listening for speech…";
    case "transcribing":
      return status.partial_transcript ?
          `“${status.partial_transcript}”`
        : "Transcribing locally with whisper.cpp…";
    case "thinking":
      return "Thinking about your request…";
    case "speaking":
      return "Speaking the reply…";
    case "interrupted":
      return "Stopped — you can speak again";
    case "error":
      return status.last_error?.message ?? "Voice error";
    case "idle":
    default:
      return null;
  }
}

/** Extra settings keys the UI shows as "applies next session" hints. */
export function voiceWorkerStatusLabel(status: VoiceStatus | null): string {
  if (!status) return "Voice status unavailable";
  if (!status.enabled) return "Voice disabled in configuration";
  if (status.worker.connected) {
    return `Voice Worker ready${status.worker.version ? ` · v${status.worker.version}` : ""}`;
  }
  return status.worker.last_error ?? "Voice Worker starts on first use";
}

export type { VoiceEchoMode, VoiceDeviceRef };
