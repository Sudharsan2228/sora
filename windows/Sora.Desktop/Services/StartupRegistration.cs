using Microsoft.Win32;

namespace Sora.Desktop.Services;

internal static class StartupRegistration
{
    private const string RunKeyPath = @"Software\Microsoft\Windows\CurrentVersion\Run";
    private const string AppName = "SORA WPF";

    public static bool IsEnabled()
    {
        try
        {
            using var runKey = Registry.CurrentUser.OpenSubKey(RunKeyPath);
            return string.Equals(runKey?.GetValue(AppName) as string, Command, StringComparison.OrdinalIgnoreCase);
        }
        catch (Exception error) when (error is UnauthorizedAccessException or System.Security.SecurityException)
        {
            return false;
        }
    }

    private static string? Command => Environment.ProcessPath is { } path ? $"\"{path}\" --autostart" : null;

    public static bool SetEnabled(bool enabled)
    {
        if (Command is not { } command) return false;

        try
        {
            using var runKey = Registry.CurrentUser.CreateSubKey(RunKeyPath, writable: true);
            if (runKey is null) return false;
            if (enabled) runKey.SetValue(AppName, command, RegistryValueKind.String);
            else if (IsEnabled()) runKey.DeleteValue(AppName, throwOnMissingValue: false);
            return true;
        }
        catch (Exception error) when (error is UnauthorizedAccessException or System.Security.SecurityException)
        {
            return false;
        }
    }
}
