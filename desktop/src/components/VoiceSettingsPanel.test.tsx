import { fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { FakeCore, makeVoiceProfile } from "../test/fakeBackend";
import type { VoiceDevices, VoiceStatus } from "../lib/types";
import { parseVoiceStatus } from "../lib/voice";
import { VoiceSettingsPanel } from "./VoiceSettingsPanel";

function makeStatus(overrides: Record<string, unknown> = {}): VoiceStatus {
  const base = new FakeCore().voiceStatusPayload();
  const parsed = parseVoiceStatus({ ...base, ...overrides });
  if (!parsed) throw new Error("test status did not parse");
  return parsed;
}

const devices: VoiceDevices = {
  inputs: [
    { index: 0, name: "Fake Microphone", hostapi: "Fake" },
    { index: 2, name: "USB Mic", hostapi: "Fake" },
  ],
  outputs: [{ index: 1, name: "Fake Headphones", hostapi: "Fake" }],
  defaultInput: 0,
  defaultOutput: 1,
  selectedInput: null,
  selectedOutput: null,
};

function renderPanel(overrides: {
  status?: VoiceStatus;
  profiles?: ReturnType<typeof makeVoiceProfile>[];
  devices?: VoiceDevices | null;
  loading?: boolean;
  pending?: boolean;
  error?: string | null;
} = {}) {
  const handlers = {
    onClose: vi.fn(),
    onRefresh: vi.fn(),
    onUpdateSettings: vi.fn(),
    onActivateProfile: vi.fn(),
    onDeactivateProfile: vi.fn(),
    onSelectDevice: vi.fn(),
  };
  render(
    <VoiceSettingsPanel
      status={overrides.status ?? makeStatus()}
      profiles={overrides.profiles ?? []}
      devices={overrides.devices === undefined ? devices : overrides.devices}
      loading={overrides.loading ?? false}
      pending={overrides.pending ?? false}
      error={overrides.error ?? null}
      {...handlers}
    />,
  );
  return handlers;
}

describe("VoiceSettingsPanel", () => {
  it("lists profiles, activates valid ones and disables invalid ones", async () => {
    const user = userEvent.setup();
    const alpha = makeVoiceProfile({ id: "alpha", name: "Alpha Voice", active: true });
    const beta = makeVoiceProfile({ id: "beta", name: "Beta Voice" });
    const broken = makeVoiceProfile({
      id: "broken",
      name: "Broken Voice",
      valid: false,
      error: { code: "VOICE_PROFILE_REFERENCE_MISSING", message: "Reference is missing." },
    });
    const handlers = renderPanel({
      status: makeStatus({ active_profile_id: "alpha" }),
      profiles: [beta, broken, alpha],
    });

    const panel = screen.getByTestId("voice-settings-panel");
    expect(within(panel).getByTestId("voice-worker-status")).toHaveTextContent(
      "Voice Worker starts on first use",
    );

    const alphaChip = within(panel).getByRole("radio", { name: /Alpha Voice/ });
    expect(alphaChip).toHaveAttribute("aria-checked", "true");
    expect(alphaChip).toBeDisabled();

    const betaChip = within(panel).getByRole("radio", { name: /Beta Voice/ });
    expect(betaChip).toHaveAttribute("aria-checked", "false");
    await user.click(betaChip);
    expect(handlers.onActivateProfile).toHaveBeenCalledWith("beta");

    const brokenChip = within(panel).getByRole("radio", { name: /Broken Voice/ });
    expect(brokenChip).toBeDisabled();
    expect(within(panel).getByTestId("voice-profile-error")).toHaveTextContent(
      "Reference is missing.",
    );

    await user.click(within(panel).getByRole("radio", { name: "No profile (text only)" }));
    expect(handlers.onDeactivateProfile).toHaveBeenCalledTimes(1);
  });

  it("shows honest empty states and deactivates the no-profile option correctly", () => {
    renderPanel({ profiles: [], devices: null });
    const panel = screen.getByTestId("voice-settings-panel");
    expect(within(panel).getByTestId("voice-profiles-empty")).toHaveTextContent(
      "No voice profiles found",
    );
    expect(within(panel).queryByTestId("voice-profile-error")).not.toBeInTheDocument();
    const noProfile = within(panel).getByRole("radio", { name: "No profile (text only)" });
    expect(noProfile).toHaveAttribute("aria-checked", "true");
    expect(noProfile).toBeDisabled();
    expect(within(panel).getByLabelText("Microphone")).toHaveValue("");
  });

  it("writes device selection, echo, volume, speed and toggles through the handlers", async () => {
    const user = userEvent.setup();
    const handlers = renderPanel({ status: makeStatus() });
    const panel = screen.getByTestId("voice-settings-panel");

    await user.selectOptions(within(panel).getByLabelText("Microphone"), "0");
    expect(handlers.onSelectDevice).toHaveBeenLastCalledWith({ input: 0 });
    await user.selectOptions(within(panel).getByLabelText("Microphone"), "");
    expect(handlers.onSelectDevice).toHaveBeenLastCalledWith({ input: null });
    await user.selectOptions(within(panel).getByLabelText("Speakers"), "1");
    expect(handlers.onSelectDevice).toHaveBeenLastCalledWith({ output: 1 });

    await user.selectOptions(within(panel).getByLabelText("Echo handling"), "speaker");
    expect(handlers.onUpdateSettings).toHaveBeenLastCalledWith({ echo_mode: "speaker" });

    fireEvent.change(within(panel).getByLabelText("Output volume"), { target: { value: "0.6" } });
    expect(handlers.onUpdateSettings).toHaveBeenLastCalledWith({ output_volume: 0.6 });

    fireEvent.change(within(panel).getByLabelText("Speech speed"), { target: { value: "1.4" } });
    expect(handlers.onUpdateSettings).toHaveBeenLastCalledWith({ speed: 1.4 });

    // The slider bounds are enforced both in the DOM and when committing.
    fireEvent.change(within(panel).getByLabelText("Speech speed"), { target: { value: "0.5" } });
    expect(handlers.onUpdateSettings).toHaveBeenLastCalledWith({ speed: 0.5 });

    await user.click(within(panel).getByLabelText("Barge-in — stop speaking when I talk"));
    expect(handlers.onUpdateSettings).toHaveBeenLastCalledWith({ barge_in_enabled: false });

    const wake = within(panel).getByLabelText("Wake word");
    expect(wake).toBeDisabled();
    expect(within(panel).getByTestId("wake-word-unavailable")).toHaveTextContent(
      "WAKE_WORD_UNAVAILABLE",
    );

    await user.click(within(panel).getByLabelText("Push-to-talk"));
    expect(handlers.onUpdateSettings).toHaveBeenLastCalledWith({ push_to_talk_enabled: false });

    await user.click(within(panel).getByLabelText("Live partial transcripts"));
    expect(handlers.onUpdateSettings).toHaveBeenLastCalledWith({ partial_transcripts: false });

    expect(within(panel).getByLabelText("Language")).toHaveValue("en");
    expect(within(panel).queryByRole("option", { name: /Spanish/ })).not.toBeInTheDocument();
  });

  it("keeps a previously saved device selected even when the worker no longer lists it", () => {
    renderPanel({
      status: makeStatus({
        settings: {
          ...makeStatus().settings,
          input_device: 7,
          output_device: "Unplugged Speakers",
        },
      }),
    });
    expect(screen.getByLabelText("Microphone")).toHaveValue("7");
    expect(screen.getByLabelText("Speakers")).toHaveValue("Unplugged Speakers");
    expect(screen.getByRole("option", { name: "7" })).toBeInTheDocument();
    expect(screen.getByRole("option", { name: "Unplugged Speakers" })).toBeInTheDocument();
  });

  it("shows disabled, error, empty-device and busy states and wires refresh/close", async () => {
    const user = userEvent.setup();
    const handlers = renderPanel({
      status: makeStatus({ enabled: false }),
      devices: {
        inputs: [],
        outputs: [],
        defaultInput: null,
        defaultOutput: null,
        selectedInput: null,
        selectedOutput: null,
      },
      error: "The Voice Worker could not be started.",
      pending: true,
    });
    const panel = screen.getByTestId("voice-settings-panel");
    expect(panel).toHaveAttribute("aria-busy", "true");
    expect(within(panel).getByTestId("voice-disabled-note")).toHaveTextContent("Voice is disabled");
    expect(within(panel).getByTestId("voice-settings-error")).toHaveTextContent(
      "The Voice Worker could not be started.",
    );
    expect(within(panel).getByTestId("voice-devices-empty")).toHaveTextContent(
      "No audio devices reported",
    );
    expect(within(panel).getByTestId("voice-worker-status")).toHaveTextContent(
      "Voice disabled in configuration",
    );
    expect(within(panel).getByLabelText("Echo handling")).toBeDisabled();
    expect(within(panel).getByLabelText("Microphone")).toBeDisabled();
    expect(within(panel).getByRole("button", { name: "Refresh voice devices" })).toBeDisabled();

    // Close remains available even while a request is pending.
    await user.click(within(panel).getByRole("button", { name: "Close voice settings" }));
    expect(handlers.onClose).toHaveBeenCalledTimes(1);
  });

  it("shows the persisted last error and lets refresh run when enabled", async () => {
    const user = userEvent.setup();
    const handlers = renderPanel({
      status: makeStatus({
        last_error: {
          code: "VOICE_DEVICE_LIST_FAILED",
          message: "No audio devices were found.",
          source: "worker",
          retryable: false,
        },
      }),
    });
    expect(screen.getByTestId("voice-settings-error")).toHaveTextContent(
      "No audio devices were found.",
    );
    await user.click(screen.getByRole("button", { name: "Refresh voice devices" }));
    expect(handlers.onRefresh).toHaveBeenCalledTimes(1);
  });
});
