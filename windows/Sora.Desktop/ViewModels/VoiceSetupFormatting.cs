namespace Sora.Desktop.ViewModels;

internal static class VoiceSetupFormatting
{
    public static string Summary(bool enabled, bool workerConnected, string? workerVersion,
        string? workerError, bool microphoneAllowed, bool sessionActive, string state,
        string? activeProfileId)
    {
        string worker = workerConnected
            ? $"connected{(workerVersion is null ? "" : $" (v{workerVersion})")}"
            : $"not connected{(workerError is null ? "" : $" — {workerError}")}";
        string profile = activeProfileId is null ? "none selected" : activeProfileId;
        string session = sessionActive ? $"active ({state})" : state;
        return $"Voice: {(enabled ? "enabled" : "disabled in Core configuration")}\n"
            + $"Voice Worker: {worker}\n"
            + $"Microphone: {(microphoneAllowed ? "permitted" : "not permitted")} · Session: {session}\n"
            + $"Active profile: {profile}";
    }

    public static string ProfileDisplay(string name, string engine, string? preset, bool active,
        bool valid, string? errorMessage)
    {
        string suffix = preset is null ? "" : $" / {preset}";
        string state = !valid ? $"needs attention: {errorMessage ?? "validation failed"}"
            : active ? "active" : "ready";
        return $"{(active ? "● " : "")}{name} · {engine}{suffix} · {state}";
    }

    public static string ProfileDetail(bool valid, string? errorMessage, string engine, string? preset,
        string licenseNote)
    {
        if (!valid)
            return $"This profile cannot be activated: {errorMessage ?? "validation failed"}";
        return engine == "kokoro"
            ? $"Stock local voice · preset {preset ?? "unknown"} · {licenseNote}"
            : $"Reference voice · {licenseNote}";
    }

    public static string DeviceLabel(string? name, int? index, string? hostApi, string kind)
    {
        string label = name ?? (index is { } number ? $"Device {number}" : $"Unnamed {kind}");
        if (index is { } deviceIndex) label += $" (#{deviceIndex})";
        if (!string.IsNullOrWhiteSpace(hostApi)) label += $" · {hostApi}";
        return label;
    }
}
