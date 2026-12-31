import { useEffect, useId, useState } from "react";

import { VOICE_LIMITS, voiceWorkerStatusLabel } from "../lib/voice";
import type {
  DeviceSelection,
  VoiceDevice,
  VoiceDeviceRef,
  VoiceDevices,
  VoiceProfile,
  VoiceSettings,
  VoiceStatus,
} from "../lib/types";
import { CloseIcon, RefreshIcon } from "./Icons";

interface VoiceSettingsPanelProps {
  status: VoiceStatus;
  profiles: VoiceProfile[];
  devices: VoiceDevices | null;
  loading: boolean;
  pending: boolean;
  error: string | null;
  onClose: () => void;
  onRefresh: () => void;
  onUpdateSettings: (patch: Partial<VoiceSettings>) => void;
  onActivateProfile: (profileId: string) => void;
  onDeactivateProfile: () => void;
  onSelectDevice: (selection: DeviceSelection) => void;
}

function deviceSelectValue(ref: VoiceDeviceRef): string {
  return ref === null ? "" : String(ref);
}

function deviceFromSelect(raw: string): VoiceDeviceRef {
  if (raw === "") return null;
  const asNumber = Number(raw);
  return Number.isInteger(asNumber) && String(asNumber) === raw ? asNumber : raw;
}

interface DeviceOption {
  key: string;
  value: string;
  label: string;
}

function deviceOptions(devices: VoiceDevice[], selected: VoiceDeviceRef): DeviceOption[] {
  // The select value always mirrors the persisted ref exactly: numeric refs
  // match by index, name refs match by name, and the option value is whichever
  // spelling the Core persisted so an unchanged select never looks like a bug.
  const options = devices.map((device) => {
    const matchedByName = selected !== null && typeof selected === "string" && selected === device.name;
    const matchedByIndex = selected !== null && typeof selected === "number" && selected === device.index;
    return {
      key: `${device.index}-${device.name}`,
      value: matchedByName || matchedByIndex ? String(selected) : String(device.index),
      label: device.name,
    };
  });
  // Keep a previously saved selection (e.g. a device name or an unplugged
  // index) visible instead of silently displaying "System default".
  if (
    selected !== null &&
    !devices.some((device) => device.index === selected || device.name === selected)
  ) {
    options.push({
      key: `saved-${typeof selected}-${String(selected)}`,
      value: String(selected),
      label: String(selected),
    });
  }
  return options;
}

/**
 * Voice settings surface: profile selection, devices, echo handling, wake
 * word, push-to-talk, partial transcripts, language, speed and output volume.
 * Every control writes through the Core REST API; nothing is faked locally.
 */
export function VoiceSettingsPanel({
  status,
  profiles,
  devices,
  loading,
  pending,
  error,
  onClose,
  onRefresh,
  onUpdateSettings,
  onActivateProfile,
  onDeactivateProfile,
  onSelectDevice,
}: VoiceSettingsPanelProps) {
  const settings = status.settings;
  const wake = status.wake_word;
  const volumeId = useId();
  const speedId = useId();
  const [speedDraft, setSpeedDraft] = useState(String(settings.speed));
  const [volumeDraft, setVolumeDraft] = useState(String(settings.output_volume));

  useEffect(() => {
    setSpeedDraft(String(settings.speed));
  }, [settings.speed]);

  useEffect(() => {
    setVolumeDraft(String(settings.output_volume));
  }, [settings.output_volume]);

  const commitSpeed = (raw: string) => {
    const value = Number(raw);
    if (Number.isFinite(value) && value >= VOICE_LIMITS.speedMin && value <= VOICE_LIMITS.speedMax) {
      onUpdateSettings({ speed: value });
    }
  };

  const commitVolume = (raw: string) => {
    const value = Number(raw);
    if (Number.isFinite(value) && value >= VOICE_LIMITS.volumeMin && value <= VOICE_LIMITS.volumeMax) {
      onUpdateSettings({ output_volume: value });
    }
  };

  const inputs = deviceOptions(devices?.inputs ?? [], settings.input_device);
  const outputs = deviceOptions(devices?.outputs ?? [], settings.output_device);
  const invalidProfiles = profiles.filter((profile) => !profile.valid);
  const disabled = !status.enabled;

  return (
    <section
      className="voice-settings"
      data-testid="voice-settings-panel"
      aria-label="Voice settings"
      aria-busy={pending || loading || undefined}
    >
      <header className="voice-settings__head">
        <div className="voice-settings__titles">
          <span className="micro">Voice</span>
          <span className="voice-settings__status" data-testid="voice-worker-status">
            {voiceWorkerStatusLabel(status)}
          </span>
        </div>
        <div className="voice-settings__head-actions">
          <button
            type="button"
            className="icon-btn icon-btn--sm"
            aria-label="Refresh voice devices"
            title="Refresh devices and profiles"
            disabled={disabled || pending || loading}
            onClick={onRefresh}
          >
            <RefreshIcon />
          </button>
          <button
            type="button"
            className="icon-btn icon-btn--sm"
            aria-label="Close voice settings"
            onClick={onClose}
          >
            <CloseIcon />
          </button>
        </div>
      </header>

      {!status.enabled && (
        <p className="voice-settings__note" data-testid="voice-disabled-note">
          Voice is disabled in this SORA configuration. Settings can still be reviewed.
        </p>
      )}

      {(error || status.last_error) && (
        <p className="voice-settings__error" role="alert" data-testid="voice-settings-error">
          {error ?? status.last_error?.message}
        </p>
      )}

      <div className="voice-settings__grid">
        <fieldset className="voice-settings__group">
          <legend className="micro">Voice profile</legend>
          <div
            className="voice-settings__profiles"
            role="radiogroup"
            aria-label="Voice profile"
            aria-busy={pending || undefined}
          >
            <button
              type="button"
              role="radio"
              aria-checked={status.active_profile_id === null}
              className={`mode-chip${status.active_profile_id === null ? " mode-chip--active" : ""}`}
              disabled={disabled || pending || status.active_profile_id === null}
              onClick={() => onDeactivateProfile()}
            >
              No profile (text only)
            </button>
            {profiles.map((profile) => {
              const active = status.active_profile_id === profile.id;
              return (
                <button
                  key={profile.id}
                  type="button"
                  role="radio"
                  aria-checked={active}
                  className={`mode-chip${active ? " mode-chip--active" : ""}${
                    profile.valid ? "" : " mode-chip--invalid"
                  }`}
                  disabled={disabled || pending || active || !profile.valid}
                  title={
                    profile.valid ?
                       profile.description || profile.name
                      : profile.error?.message ?? "Profile is invalid."
                  }
                  onClick={() => onActivateProfile(profile.id)}
                >
                  {profile.name}
                  <span className="mode-chip__meta"> v{profile.version}</span>
                </button>
              );
            })}
          </div>
          {profiles.length === 0 && !loading && (
            <p className="voice-settings__note" data-testid="voice-profiles-empty">
              No voice profiles found. Add a profile JSON under the SORA voices folder to enable
              F5-TTS speech.
            </p>
          )}
          {invalidProfiles.map((profile) => (
            <p key={profile.id} className="voice-settings__error" data-testid="voice-profile-error">
              {profile.name}: {profile.error?.message ?? "Invalid voice profile."}
            </p>
          ))}
          {status.active_profile_id === null && profiles.length > 0 && (
            <p className="voice-settings__note">
              Without an active profile, replies still stream as text and are not spoken.
            </p>
          )}
        </fieldset>

        <fieldset className="voice-settings__group">
          <legend className="micro">Audio devices</legend>
          <label className="voice-settings__field">
            <span>Microphone</span>
            <select
              aria-label="Microphone"
              value={deviceSelectValue(settings.input_device)}
              disabled={disabled || pending || loading}
              onChange={(event) =>
                onSelectDevice({ input: deviceFromSelect(event.target.value) })
              }
            >
              <option value="">System default</option>
              {inputs.map((option) => (
                <option key={`in-${option.key}`} value={option.value}>
                  {option.label}
                </option>
              ))}
            </select>
          </label>
          <label className="voice-settings__field">
            <span>Speakers / headphones</span>
            <select
              aria-label="Speakers"
              value={deviceSelectValue(settings.output_device)}
              disabled={disabled || pending || loading}
              onChange={(event) =>
                onSelectDevice({ output: deviceFromSelect(event.target.value) })
              }
            >
              <option value="">System default</option>
              {outputs.map((option) => (
                <option key={`out-${option.key}`} value={option.value}>
                  {option.label}
                </option>
              ))}
            </select>
          </label>
          {loading && <p className="voice-settings__note">Loading devices…</p>}
          {!loading && devices && devices.inputs.length === 0 && devices.outputs.length === 0 && (
            <p className="voice-settings__note" data-testid="voice-devices-empty">
              No audio devices reported by the Voice Worker yet.
            </p>
          )}
          <p className="voice-settings__note">Device changes apply to the next voice session.</p>
        </fieldset>

        <fieldset className="voice-settings__group">
          <legend className="micro">Playback and echo</legend>
          <label className="voice-settings__field">
            <span>Echo handling</span>
            <select
              aria-label="Echo handling"
              value={settings.echo_mode}
              disabled={disabled || pending}
              onChange={(event) =>
                onUpdateSettings({ echo_mode: event.target.value === "speaker" ? "speaker" : "headset" })
              }
            >
              <option value="headset">Headset (clean baseline)</option>
              <option value="speaker">Speakers (loopback-aware)</option>
            </select>
          </label>
          <div className="voice-settings__field">
            <span>
              <label htmlFor={volumeId}>Output volume</label>
              <output htmlFor={volumeId} aria-hidden="true">
                {Math.round(settings.output_volume * 100)}%
              </output>
            </span>
            <input
              id={volumeId}
              type="range"
              aria-label="Output volume"
              min={VOICE_LIMITS.volumeMin}
              max={VOICE_LIMITS.volumeMax}
              step={VOICE_LIMITS.volumeStep}
              value={volumeDraft}
              disabled={disabled || pending}
              onChange={(event) => {
                setVolumeDraft(event.target.value);
                commitVolume(event.target.value);
              }}
            />
          </div>
          <div className="voice-settings__field">
            <span>
              <label htmlFor={speedId}>Speed</label>
              <output htmlFor={speedId} aria-hidden="true">
                {settings.speed.toFixed(2)}×
              </output>
            </span>
            <input
              id={speedId}
              type="range"
              aria-label="Speech speed"
              min={VOICE_LIMITS.speedMin}
              max={VOICE_LIMITS.speedMax}
              step={VOICE_LIMITS.speedStep}
              value={speedDraft}
              disabled={disabled || pending}
              onChange={(event) => {
                setSpeedDraft(event.target.value);
                commitSpeed(event.target.value);
              }}
            />
          </div>
          <label className="voice-settings__check">
            <input
              type="checkbox"
              checked={settings.barge_in_enabled}
              disabled={disabled || pending}
              onChange={(event) => onUpdateSettings({ barge_in_enabled: event.target.checked })}
            />
            <span>Barge-in — stop speaking when I talk</span>
          </label>
        </fieldset>

        <fieldset className="voice-settings__group">
          <legend className="micro">Listening</legend>
          <label className="voice-settings__check">
            <input
              type="checkbox"
              checked={settings.wake_word_enabled}
              disabled={disabled || pending || !wake.available}
              onChange={(event) => onUpdateSettings({ wake_word_enabled: event.target.checked })}
            />
            <span>Wake word</span>
          </label>
          {!wake.available && (
            <p className="voice-settings__note" data-testid="wake-word-unavailable">
              Wake word is unavailable ({wake.code ?? "WAKE_WORD_UNAVAILABLE"}). Use push-to-talk
              instead.
            </p>
          )}
          <label className="voice-settings__check">
            <input
              type="checkbox"
              checked={settings.push_to_talk_enabled}
              disabled={disabled || pending}
              onChange={(event) => onUpdateSettings({ push_to_talk_enabled: event.target.checked })}
            />
            <span>Push-to-talk</span>
          </label>
          <label className="voice-settings__check">
            <input
              type="checkbox"
              checked={settings.partial_transcripts}
              disabled={disabled || pending}
              onChange={(event) => onUpdateSettings({ partial_transcripts: event.target.checked })}
            />
            <span>Live partial transcripts</span>
          </label>
          <label className="voice-settings__field">
            <span>Language</span>
            <select
              aria-label="Language"
              value={settings.language}
              disabled={disabled || pending}
              onChange={(event) => onUpdateSettings({ language: event.target.value })}
            >
              <option value="en">English (en)</option>
            </select>
          </label>
        </fieldset>
      </div>
    </section>
  );
}
