import { describe, expect, it } from "vitest";

import { FakeCore, makeVoiceProfile } from "../test/fakeBackend";
import { makeEvent } from "../test/factories";
import type { VoiceProfile, VoiceState, VoiceStatus } from "./types";
import {
  DEFAULT_VOICE_SETTINGS,
  deviceSelectionBody,
  initialVoiceUiState,
  isVoiceEventType,
  levelToBars,
  parseVoiceDevices,
  parseVoiceProfile,
  parseVoiceSettings,
  parseVoiceStatus,
  settingsPatch,
  voiceReducer,
  voiceSessionHint,
  voiceWorkerStatusLabel,
  type VoiceUiState,
} from "./voice";

function voiceStatus(patch: Record<string, unknown> = {}): VoiceStatus {
  const core = new FakeCore();
  const parsed = parseVoiceStatus({ ...core.voiceStatusPayload(), ...patch });
  if (!parsed) throw new Error("fake voice status did not parse");
  return parsed;
}

function withStatus(status: VoiceStatus): VoiceUiState {
  return voiceReducer(initialVoiceUiState, { type: "voice.status", status });
}

function withEvent(state: VoiceUiState, type: string, payload: Record<string, unknown>): VoiceUiState {
  return voiceReducer(state, {
    type: "voice.event",
    event: makeEvent({ type, payload }),
  });
}

function activeStatus(overrides: Partial<VoiceStatus> = {}): VoiceStatus {
  return voiceStatus({
    state: "listening",
    session: {
      active: true,
      id: "vsn_1",
      conversation_id: "cnv_1",
      profile_id: null,
      activation: "manual",
      ptt_active: false,
      started_at: "2026-12-31T10:00:00.000Z",
    },
    ...overrides,
  });
}

describe("voice wire parsing", () => {
  it("parses the full status contract and clamps audio levels", () => {
    const core = new FakeCore();
    const parsed = parseVoiceStatus({
      ...core.voiceStatusPayload(),
      audio_level: { source: "output", level: 3 },
      last_error: { code: "VOICE_X", message: "Something failed.", source: "worker", retryable: true },
      last_transcript: { kind: "final", text: "Hello", turn_id: "trn_1" },
    });
    expect(parsed).not.toBeNull();
    expect(parsed?.enabled).toBe(true);
    expect(parsed?.state).toBe("idle");
    expect(parsed?.settings).toEqual(DEFAULT_VOICE_SETTINGS);
    expect(parsed?.audio_level).toEqual({ source: "output", level: 1 });
    expect(parsed?.last_error?.message).toBe("Something failed.");
    expect(parsed?.wake_word).toEqual({
      enabled: false,
      available: false,
      code: "WAKE_WORD_UNAVAILABLE",
    });
    expect(parsed?.last_transcript).toMatchObject({
      kind: "final",
      text: "Hello",
      turn_id: "trn_1",
    });
  });

  it("rejects malformed status and settings payloads", () => {
    expect(parseVoiceStatus(null)).toBeNull();
    expect(parseVoiceStatus({ ...new FakeCore().voiceStatusPayload(), state: "dancing" })).toBeNull();
    expect(
      parseVoiceStatus({ ...new FakeCore().voiceStatusPayload(), settings: { speed: 1 } }),
    ).toBeNull();

    expect(parseVoiceSettings({ ...DEFAULT_VOICE_SETTINGS })).toEqual(DEFAULT_VOICE_SETTINGS);
    expect(parseVoiceSettings({ ...DEFAULT_VOICE_SETTINGS, echo_mode: "stereo" })).toBeNull();
    expect(parseVoiceSettings({ ...DEFAULT_VOICE_SETTINGS, barge_in_enabled: "yes" })).toBeNull();
    expect(parseVoiceSettings({ ...DEFAULT_VOICE_SETTINGS, speed: Number.NaN })).toBeNull();
    expect(parseVoiceSettings({ ...DEFAULT_VOICE_SETTINGS, input_device: 2 })).not.toBeNull();
    expect(parseVoiceSettings({ ...DEFAULT_VOICE_SETTINGS, output_device: "Speakers" })).not.toBeNull();
  });

  it("normalises device listings from both worker spellings", () => {
    const plural = parseVoiceDevices({
      inputs: [{ index: 0, name: "Mic", hostapi: "WASAPI" }],
      outputs: [{ index: 1, name: "Headphones" }, { bad: true }],
      default_input: 0,
      default_output: 1,
      selected_input: 0,
      selected_output: null,
    });
    expect(plural?.inputs).toEqual([{ index: 0, name: "Mic", hostapi: "WASAPI" }]);
    expect(plural?.outputs).toEqual([
      { index: 1, name: "Headphones", hostapi: undefined },
    ]);
    expect(plural?.defaultInput).toBe(0);
    expect(plural?.defaultOutput).toBe(1);
    expect(plural?.selectedInput).toBe(0);
    expect(plural?.selectedOutput).toBeNull();

    const legacy = parseVoiceDevices({
      input: [{ index: 3, name: "Old Mic" }],
      output: [{ index: 4, name: "Old Speakers" }],
    });
    expect(legacy?.inputs[0]?.index).toBe(3);
    expect(legacy?.outputs[0]?.index).toBe(4);
    expect(legacy?.defaultInput).toBeNull();
    expect(parseVoiceDevices([])).toBeNull();
  });

  it("parses profiles, including validation errors, and sorts/rejects safely", () => {
    const profile = parseVoiceProfile({ ...makeVoiceProfile(), active: true, version: 2 });
    expect(profile).toMatchObject({ id: "voice_spike", active: true, version: 2, valid: true });

    const invalid = parseVoiceProfile({
      ...makeVoiceProfile(),
      valid: false,
      error: { code: "VOICE_PROFILE_REFERENCE_MISSING", message: "Reference missing." },
    });
    expect(invalid?.valid).toBe(false);
    expect(invalid?.error).toEqual({
      code: "VOICE_PROFILE_REFERENCE_MISSING",
      message: "Reference missing.",
    });
    expect(parseVoiceProfile(null)).toBeNull();
    expect(parseVoiceProfile({ id: "x", name: "y", version: "1" })).toBeNull();
  });

  it("builds request bodies without dropping explicit nulls", () => {
    expect(settingsPatch({ speed: 1.25 })).toEqual({ speed: 1.25 });
    expect(deviceSelectionBody({ input: null })).toEqual({ input: null });
    expect(deviceSelectionBody({ input: 0, output: "Headphones" })).toEqual({
      input: 0,
      output: "Headphones",
    });
    expect(deviceSelectionBody({})).toEqual({});
  });

  it("classifies and converts live levels without inventing motion from silence", () => {
    expect(isVoiceEventType("voice.level")).toBe(true);
    expect(isVoiceEventType("voice.transcript")).toBe(true);
    expect(isVoiceEventType("agent.state")).toBe(false);
    expect(levelToBars(0)).toEqual([]);
    expect(levelToBars(0.01)).toEqual([]);
    expect(levelToBars(Number.NaN)).toEqual([]);
    const bars = levelToBars(0.5, 7);
    expect(bars).toHaveLength(7);
    expect(Math.min(...bars)).toBeGreaterThanOrEqual(0.12);
    expect(Math.max(...bars)).toBeLessThanOrEqual(1);
    expect(levelToBars(10, 3)).toEqual([1, 1, 1]);
  });
});

describe("voice UI reducer", () => {
  it("follows a session from start through partial, final, speech and end", () => {
    let state = withStatus(voiceStatus());
    expect(state.status?.state).toBe("idle");

    state = withEvent(state, "voice.session_started", {
      session_id: "vsn_1",
      conversation_id: "cnv_1",
      activation: "manual",
      profile_id: "voice_spike",
    });
    expect(state.status?.state).toBe("listening");
    expect(state.status?.session.active).toBe(true);
    expect(state.status?.session.profile_id).toBe("voice_spike");

    state = withEvent(state, "voice.transcript", {
      kind: "partial",
      text: "what is the",
      utterance_id: "utt_1",
    });
    expect(state.status?.partial_transcript).toBe("what is the");
    expect(state.status?.last_transcript?.kind).toBe("partial");
    expect(state.status?.state).toBe("listening");

    state = withEvent(state, "voice.transcript", {
      kind: "final",
      text: "What is the weather?",
      turn_id: "trn_7",
      utterance_id: "utt_1",
    });
    expect(state.status?.partial_transcript).toBe("");
    expect(state.status?.last_transcript?.text).toBe("What is the weather?");
    expect(state.status?.active_turn_id).toBe("trn_7");
    expect(state.status?.state).toBe("thinking");

    state = withEvent(state, "voice.speech_started", {
      epoch: 1,
      turn_id: "trn_7",
      chunk_id: "c1",
    });
    expect(state.status?.state).toBe("speaking");
    expect(state.status?.active_turn_id).toBe("trn_7");

    state = withEvent(state, "voice.speech_ended", {
      epoch: 1,
      turn_id: "trn_7",
      reason: "completed",
      chunks_spoken: 2,
    });
    expect(state.status?.active_turn_id).toBeNull();
    expect(state.status?.state).toBe("listening");

    state = withEvent(state, "voice.session_stopped", {
      reason: "user",
      conversation_id: "cnv_1",
    });
    expect(state.status?.state).toBe("idle");
    expect(state.status?.session.active).toBe(false);
    expect(state.status?.partial_transcript).toBe("");
  });

  it("keeps the interrupted state until new speech arrives", () => {
    let state = withStatus(activeStatus({ state: "speaking", active_turn_id: "trn_1" }));
    state = withEvent(state, "voice.interrupted", {
      epoch: 1,
      turn_id: "trn_1",
      reason: "barge_in",
    });
    expect(state.status?.state).toBe("interrupted");
    expect(state.status?.active_turn_id).toBeNull();
    expect(state.status?.partial_transcript).toBe("");

    // The worker's own follow-up `listening` transition must not hide it.
    state = withEvent(state, "voice.state_changed", {
      state: "listening",
      previous: "speaking",
    });
    expect(state.status?.state).toBe("interrupted");

    // New input clears the interrupted state.
    state = withEvent(state, "voice.transcript", {
      kind: "partial",
      text: "next question",
    });
    expect(state.status?.state).toBe("listening");
    expect(state.status?.partial_transcript).toBe("next question");

    // A fresh speech start is accepted normally.
    state = withEvent(state, "voice.speech_started", { epoch: 2, turn_id: "trn_2" });
    expect(state.status?.state).toBe("speaking");
  });

  it("tracks measured audio levels for input and output", () => {
    let state = withStatus(activeStatus());
    state = withEvent(state, "voice.level", { source: "output", level: 0.42 });
    expect(state.status?.audio_level).toEqual({ source: "output", level: 0.42 });
    state = withEvent(state, "voice.level", { source: "input", level: 9 });
    expect(state.status?.audio_level).toEqual({ source: "input", level: 1 });
    state = withEvent(state, "voice.level", { source: "other", level: -2 });
    expect(state.status?.audio_level).toEqual({ source: "input", level: 0 });
  });

  it("applies settings updates and keeps the last valid settings on malformed events", () => {
    let state = withStatus(activeStatus());
    state = withEvent(state, "voice.settings_updated", {
      changed: ["speed"],
      settings: { ...DEFAULT_VOICE_SETTINGS, speed: 1.3 },
    });
    expect(state.status?.settings.speed).toBe(1.3);

    state = withEvent(state, "voice.settings_updated", { changed: ["speed"], settings: { speed: 2 } });
    expect(state.status?.settings.speed).toBe(1.3);

    const next = { ...DEFAULT_VOICE_SETTINGS, echo_mode: "speaker" as const, output_volume: 0.6 };
    state = voiceReducer(state, { type: "voice.settings", settings: next });
    expect(state.status?.settings.echo_mode).toBe("speaker");
    expect(state.status?.settings.output_volume).toBe(0.6);
  });

  it("loads, sorts, activates, updates and deactivates profiles", () => {
    let state = withStatus(voiceStatus());
    const beta: VoiceProfile = makeVoiceProfile({ id: "beta", name: "Beta Voice" });
    const alpha: VoiceProfile = makeVoiceProfile({ id: "alpha", name: "Alpha Voice" });
    state = voiceReducer(state, { type: "voice.profiles", profiles: [beta, alpha] });
    expect(state.profiles.map((profile) => profile.id)).toEqual(["alpha", "beta"]);

    state = withEvent(state, "voice.profile_activated", {
      profile_id: "beta",
      profile: { ...beta, active: true },
    });
    expect(state.status?.active_profile_id).toBe("beta");
    expect(state.profiles.find((profile) => profile.id === "beta")?.active).toBe(true);
    expect(state.profiles.find((profile) => profile.id === "alpha")?.active).toBe(false);

    state = withEvent(state, "voice.profile_updated", {
      profile: { ...beta, name: "Beta Voice 2", active: true },
    });
    expect(state.profiles.find((profile) => profile.id === "beta")?.name).toBe("Beta Voice 2");

    state = withEvent(state, "voice.profile_deactivated", {});
    expect(state.status?.active_profile_id).toBeNull();
    expect(state.profiles.every((profile) => !profile.active)).toBe(true);

    // Profile actions without a matching status still keep the list usable.
    state = voiceReducer(state, {
      type: "voice.profile",
      profile: { ...alpha, active: true },
    });
    expect(state.status?.active_profile_id).toBe("alpha");

    state = withEvent(state, "voice.profile_created", {
      profile: { ...makeVoiceProfile({ id: "gamma", name: "Gamma" }) },
    });
    expect(state.profiles.map((profile) => profile.id)).toEqual(["alpha", "beta", "gamma"]);
  });

  it("surfaces worker/device failures and clears dismissed errors", () => {
    let state = withStatus(activeStatus({ state: "speaking" }));
    state = withEvent(state, "voice.session_stopped", {
      reason: "worker_disconnected",
      conversation_id: "cnv_1",
    });
    expect(state.status?.state).toBe("error");
    expect(state.status?.session.active).toBe(false);

    const error = {
      code: "VOICE_WORKER_UNAVAILABLE",
      message: "The worker could not start.",
      source: "worker",
      retryable: true,
    };
    state = withEvent(state, "voice.error", error);
    expect(state.status?.last_error).toEqual(error);
    state = voiceReducer(state, { type: "voice.error.dismissed" });
    expect(state.status?.last_error).toBeNull();

    const fresh = withStatus(activeStatus());
    const ended = withEvent(fresh, "voice.session_stopped", { reason: "user" });
    expect(ended.status?.state).toBe("idle");
    expect(ended.status?.session.active).toBe(false);
  });

  it("ignores non-voice events and resets cleanly", () => {
    const state = withStatus(activeStatus());
    const unchanged = withEvent(state, "agent.state", { state: "thinking" });
    expect(unchanged).toBe(state);
    expect(voiceReducer(state, { type: "voice.reset" })).toEqual(initialVoiceUiState);
    expect(voiceReducer(initialVoiceUiState, { type: "voice.settings", settings: DEFAULT_VOICE_SETTINGS })).toEqual(
      initialVoiceUiState,
    );
  });
});

describe("voice copy helpers", () => {
  it("describes worker availability honestly", () => {
    expect(voiceWorkerStatusLabel(null)).toBe("Voice status unavailable");
    expect(voiceWorkerStatusLabel(voiceStatus({ enabled: false }))).toBe(
      "Voice disabled in configuration",
    );
    expect(voiceWorkerStatusLabel(voiceStatus())).toBe("Voice Worker starts on first use");
    expect(
      voiceWorkerStatusLabel(
        voiceStatus({
          worker: { connected: true, version: "0.1.0", capabilities: {}, last_error: null },
        }),
      ),
    ).toBe("Voice Worker ready · v0.1.0");
    expect(
      voiceWorkerStatusLabel(
        voiceStatus({
          worker: { connected: false, version: null, capabilities: null, last_error: "Boom" },
        }),
      ),
    ).toBe("Boom");
  });

  it("only shows session hints while an enabled session is active", () => {
    expect(voiceSessionHint(null)).toBeNull();
    expect(voiceSessionHint(voiceStatus({ enabled: false }))).toBeNull();
    expect(voiceSessionHint(voiceStatus())).toBeNull();
    expect(voiceSessionHint(activeStatus({ state: "listening" }))).toBe("Listening for speech…");
    expect(
      voiceSessionHint(activeStatus({ state: "listening", partial_transcript: "hello" })),
    ).toBe("“hello”");
    expect(voiceSessionHint(activeStatus({ state: "transcribing" }))).toContain("whisper.cpp");
    expect(voiceSessionHint(activeStatus({ state: "thinking" }))).toContain("Thinking");
    expect(voiceSessionHint(activeStatus({ state: "speaking" }))).toContain("Speaking");
    expect(voiceSessionHint(activeStatus({ state: "interrupted" }))).toContain("Stopped");
    expect(
      voiceSessionHint(
        activeStatus({
          state: "error",
          last_error: { code: "X", message: "Device lost.", source: "device", retryable: true },
        }),
      ),
    ).toBe("Device lost.");
  });
});

describe("voice state labels coverage", () => {
  it("treats every voice state as valid", () => {
    const states: VoiceState[] = [
      "idle",
      "listening",
      "transcribing",
      "thinking",
      "speaking",
      "interrupted",
      "error",
    ];
    for (const state of states) {
      const parsed = parseVoiceStatus({
        ...new FakeCore().voiceStatusPayload(),
        state,
      });
      expect(parsed?.state).toBe(state);
    }
  });
});
