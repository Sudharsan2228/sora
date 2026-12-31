import { afterEach, describe, expect, it, vi } from "vitest";

import { TEST_BASE_URL, TEST_TOKEN } from "../test/constants";
import { FakeCore, makeVoiceProfile } from "../test/fakeBackend";
import { SoraApi, SoraApiError } from "./api";
import { DEFAULT_VOICE_SETTINGS } from "./voice";

function setup() {
  const core = new FakeCore();
  core.createConversation("Voice API test");
  const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => core.handle(input, init));
  vi.stubGlobal("fetch", fetchMock);
  const api = new SoraApi({ apiBaseUrl: `${TEST_BASE_URL}/`, token: TEST_TOKEN });
  return { core, api, fetchMock };
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("SoraApi voice endpoints", () => {
  it("reads status, profiles and normalised devices with the bearer token", async () => {
    const { core, api } = setup();
    const status = await api.voiceStatus();
    expect(status.enabled).toBe(true);
    expect(status.state).toBe("idle");
    expect(status.settings).toEqual(DEFAULT_VOICE_SETTINGS);
    expect(status.session.active).toBe(false);

    const profiles = await api.voiceProfiles();
    expect(profiles.map((profile) => profile.id)).toEqual(["voice_spike"]);

    const devices = await api.voiceDevices();
    expect(devices.inputs).toEqual([{ index: 0, name: "Fake Microphone", hostapi: "Fake Audio" }]);
    expect(devices.outputs).toEqual([{ index: 1, name: "Fake Headphones", hostapi: "Fake Audio" }]);
    expect(devices.defaultInput).toBe(0);
    expect(devices.defaultOutput).toBe(1);
    expect(devices.selectedInput).toBeNull();
    expect(devices.selectedOutput).toBeNull();

    for (const path of [
      "/api/v1/voice/status",
      "/api/v1/voice/profiles",
      "/api/v1/voice/devices",
    ]) {
      const request = core.requests.find((item) => item.path === path);
      expect(request?.authorization).toBe(`Bearer ${TEST_TOKEN}`);
    }
  });

  it("patches settings with a raw JSON body and surfaces stable error codes", async () => {
    const { core, api } = setup();
    const result = await api.updateVoiceSettings({ speed: 1.25, echo_mode: "speaker" });
    expect(result.changed).toEqual(["speed", "echo_mode"]);
    expect(result.settings.speed).toBe(1.25);
    expect(result.settings.echo_mode).toBe("speaker");
    expect(result.applied_to_worker).toBe(false);
    const patch = core.requests.find(
      (request) => request.method === "PATCH" && request.path === "/api/v1/voice/settings",
    );
    expect(patch?.body).toEqual({ speed: 1.25, echo_mode: "speaker" });
    expect(core.voiceSettings.speed).toBe(1.25);

    await expect(api.updateVoiceSettings({} as never)).rejects.toMatchObject({
      status: 422,
      code: "VOICE_SETTING_EMPTY",
    });
    await expect(
      api.updateVoiceSettings({ unknown_flag: true } as never),
    ).rejects.toMatchObject({ status: 422, code: "VOICE_SETTING_UNKNOWN" });
    await expect(api.updateVoiceSettings({ speed: 4 })).rejects.toMatchObject({
      status: 422,
      code: "VOICE_SETTING_INVALID",
    });
    await expect(api.updateVoiceSettings({ speed: 0.2 })).rejects.toBeInstanceOf(SoraApiError);

    const settings = await api.voiceSettings();
    expect(settings.speed).toBe(1.25);
  });

  it("selects devices with optional null reset and updates persisted settings", async () => {
    const { core, api } = setup();
    const selected = await api.selectVoiceDevices({ input: 0, output: "Fake Headphones" });
    expect(selected.selected_input).toBe(0);
    expect(selected.selected_output).toBe("Fake Headphones");
    expect(selected.changed).toEqual(["input_device", "output_device"]);
    expect(selected.applies_to).toBe("next_session");
    expect(selected.settings.input_device).toBe(0);
    expect(selected.settings.output_device).toBe("Fake Headphones");

    const selectRequest = core.requests.find((request) => request.path === "/api/v1/voice/devices/select");
    expect(selectRequest?.body).toEqual({ input: 0, output: "Fake Headphones" });

    const reset = await api.selectVoiceDevices({ output: null });
    expect(reset.selected_output).toBeNull();
    expect(core.requests.filter((r) => r.path === "/api/v1/voice/devices/select").at(-1)?.body).toEqual({
      output: null,
    });

    const devices = await api.voiceDevices();
    expect(devices.selectedInput).toBe(0);
    expect(devices.selectedOutput).toBeNull();

    await expect(api.selectVoiceDevices({})).rejects.toMatchObject({
      status: 422,
      code: "VOICE_DEVICE_SELECT_EMPTY",
    });
    await expect(api.selectVoiceDevices({ input: 1.5 })).rejects.toMatchObject({
      status: 422,
      code: "VOICE_SETTING_INVALID",
    });
  });

  it("activates valid profiles and reports invalid or missing ones", async () => {
    const { core, api } = setup();
    core.voiceProfiles.push(
      makeVoiceProfile({
        id: "broken",
        name: "Broken Voice",
        valid: false,
        error: { code: "VOICE_PROFILE_REFERENCE_MISSING", message: "Reference is missing." },
      }),
    );

    await expect(api.activateVoiceProfile("missing")).rejects.toMatchObject({
      status: 404,
      code: "NOT_FOUND",
    });
    await expect(api.activateVoiceProfile("broken")).rejects.toMatchObject({
      status: 409,
      code: "VOICE_PROFILE_REFERENCE_MISSING",
    });

    const activated = await api.activateVoiceProfile("voice_spike");
    expect(activated.id).toBe("voice_spike");
    expect(activated.active).toBe(true);
    expect((await api.voiceStatus()).active_profile_id).toBe("voice_spike");
    expect(core.voiceProfiles.find((p) => p.id === "voice_spike")?.active).toBe(true);

    const deactivated = await api.deactivateVoiceProfile();
    expect(deactivated.active_profile_id).toBeNull();
    expect(core.voiceActiveProfileId).toBeNull();
  });

  it("starts, stops and interrupts voice sessions, including push-to-talk", async () => {
    const { core, api } = setup();
    const started = await api.startVoiceSession("cnv_1");
    expect(started.state).toBe("listening");
    expect(started.session.active).toBe(true);
    expect(started.session.conversation_id).toBe("cnv_1");
    expect(started.session.activation).toBe("manual");
    const startRequest = core.requests.find((request) => request.path === "/api/v1/voice/session/start");
    expect(startRequest?.body).toEqual({ activation: "manual", conversation_id: "cnv_1" });

    const again = await api.startVoiceSession("cnv_1", "wake_word");
    expect(again.session.id).toBe(started.session.id);
    expect(again.session.activation).toBe("manual");

    const stopped = await api.stopVoiceSession();
    expect(stopped.state).toBe("idle");
    expect(stopped.session.active).toBe(false);

    const ptt = await api.pushToTalk("cnv_1");
    expect(ptt.session.active).toBe(true);
    expect(ptt.session.activation).toBe("push_to_talk");
    expect(ptt.session.ptt_active).toBe(true);
    expect(core.requests.filter((r) => r.path === "/api/v1/voice/push-to-talk").at(-1)?.body).toEqual({
      conversation_id: "cnv_1",
    });
    const pttOff = await api.pushToTalk("cnv_1");
    expect(pttOff.session.active).toBe(false);

    expect(await api.interruptVoice()).toEqual({ interrupted: false, reason: "nothing_playing" });

    await api.startVoiceSession("cnv_1");
    core.setVoiceState("speaking", { active_turn_id: "trn_1" });
    const interrupted = await api.interruptVoice();
    expect(interrupted.interrupted).toBe(true);
    expect(interrupted.reason).toBe("user_stop");
    const status = await api.voiceStatus();
    expect(status.state).toBe("interrupted");
    expect(status.active_turn_id).toBeNull();
  });

  it("reports voice-disabled errors for worker-backed operations", async () => {
    const { core, api } = setup();
    core.voiceEnabled = false;
    const status = await api.voiceStatus();
    expect(status.enabled).toBe(false);
    expect(status.state).toBe("idle");

    await expect(api.startVoiceSession("cnv_1")).rejects.toMatchObject({
      status: 409,
      code: "VOICE_DISABLED",
    });
    await expect(api.pushToTalk()).rejects.toMatchObject({ status: 409, code: "VOICE_DISABLED" });
    await expect(api.voiceDevices()).rejects.toMatchObject({ status: 409, code: "VOICE_DISABLED" });
    await expect(api.pingVoice()).rejects.toMatchObject({ status: 409, code: "VOICE_DISABLED" });
    await expect(api.activateVoiceProfile("voice_spike")).rejects.toMatchObject({
      status: 409,
      code: "VOICE_DISABLED",
    });
    // Stop and interrupt remain safe no-ops when disabled.
    expect((await api.stopVoiceSession()).session.active).toBe(false);
    expect((await api.interruptVoice()).interrupted).toBe(false);
  });

  it("pings the worker and exposes metrics", async () => {
    const { api } = setup();
    const ping = await api.pingVoice();
    expect(ping.ok).toBe(true);
    expect(ping.version).toBe("0.1.0-fake");
    const response = await fetch(`${TEST_BASE_URL}/api/v1/voice/metrics`, {
      headers: { Authorization: `Bearer ${TEST_TOKEN}` },
    });
    expect(response.ok).toBe(true);
    expect(await response.json()).toMatchObject({
      connected: true,
      core: { enabled: true, session_active: false },
    });
  });
});
