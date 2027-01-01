using System.IO;
using System.Text.Json;
using System.Text.Json.Serialization;
using Sora.Desktop.Models;

namespace Sora.Desktop.Services;

internal enum PresenceMode { Adaptive, AlwaysVisible, CeilingRest, Hidden }
internal enum ForegroundKind { Desktop, Application, Fullscreen }
internal enum PowerMode { Normal, Active, Idle, LightSleep, DeepSleep, Gaming }

internal sealed record PresenceSettings
{
    public static string FilePath { get; } = Path.Combine(
        Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
        "SORA", "wpf-presence.json");

    private static readonly JsonSerializerOptions Json = new()
    {
        WriteIndented = true,
        Converters = { new JsonStringEnumConverter() }
    };

    public PresenceMode Mode { get; init; }
    public int DwellMs { get; init; } = 450;
    public int CollapseMs { get; init; } = 700;
    public int ForegroundDebounceMs { get; init; } = 300;
    public bool AutomaticSleep { get; init; } = true;
    public int IdleSeconds { get; init; } = 15;
    public int LightSleepSeconds { get; init; } = 120;
    public int DeepSleepSeconds { get; init; } = 600;
    public bool AutomaticGaming { get; init; } = true;
    public int GameRestoreMs { get; init; } = 5000;
    public string[] GameExecutables { get; init; } = [];
    public Dictionary<string, PresenceMode> ApplicationProfiles { get; init; } = new();

    public static PresenceSettings Load()
    {
        try
        {
            var value = JsonSerializer.Deserialize<PresenceSettings>(File.ReadAllText(FilePath), Json);
            if (value is null || !Enum.IsDefined(value.Mode))
                return new();
            int idle = Math.Clamp(value.IdleSeconds, 1, 3600);
            int light = Math.Clamp(value.LightSleepSeconds, idle + 1, 7200);
            return value with
            {
                DwellMs = Math.Clamp(value.DwellMs, 250, 5000),
                CollapseMs = Math.Clamp(value.CollapseMs, 0, 5000),
                ForegroundDebounceMs = Math.Clamp(value.ForegroundDebounceMs, 100, 1500),
                IdleSeconds = idle,
                LightSleepSeconds = light,
                DeepSleepSeconds = Math.Clamp(value.DeepSleepSeconds, light + 1, 86400),
                GameRestoreMs = Math.Clamp(value.GameRestoreMs, 1000, 60000),
                GameExecutables = value.GameExecutables ?? [],
                ApplicationProfiles = value.ApplicationProfiles ?? new()
            };
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException or JsonException)
        {
            return new();
        }
    }

    public void Save()
    {
        Directory.CreateDirectory(Path.GetDirectoryName(FilePath)!);
        string staging = FilePath + ".tmp";
        File.WriteAllText(staging, JsonSerializer.Serialize(this, Json));
        File.Move(staging, FilePath, overwrite: true);
    }

    public IslandState RestingState(ForegroundKind foreground, string? executable, bool gaming)
    {
        if (gaming || Mode == PresenceMode.Hidden)
            return IslandState.Hidden;
        if (Mode == PresenceMode.AlwaysVisible)
            return IslandState.Idle;
        if (Mode == PresenceMode.CeilingRest)
            return IslandState.CeilingRest;
        if (foreground == ForegroundKind.Fullscreen)
            return IslandState.Hidden;
        var profile = ApplicationProfiles.FirstOrDefault(
            item => string.Equals(item.Key, executable, StringComparison.OrdinalIgnoreCase)).Value;
        return profile switch
        {
            PresenceMode.Hidden => IslandState.Hidden,
            PresenceMode.AlwaysVisible => IslandState.Idle,
            PresenceMode.CeilingRest => IslandState.CeilingRest,
            _ => foreground == ForegroundKind.Desktop ? IslandState.Idle : IslandState.CeilingRest
        };
    }

    public PowerMode AutomaticPower(TimeSpan elapsed) =>
        !AutomaticSleep ? PowerMode.Normal :
        elapsed.TotalSeconds >= DeepSleepSeconds ? PowerMode.DeepSleep :
        elapsed.TotalSeconds >= LightSleepSeconds ? PowerMode.LightSleep :
        elapsed.TotalSeconds >= IdleSeconds ? PowerMode.Idle : PowerMode.Active;
}
