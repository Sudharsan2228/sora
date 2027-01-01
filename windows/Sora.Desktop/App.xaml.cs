using System.ComponentModel;
using System.IO;
using System.Windows;
using Sora.Desktop.Services;

namespace Sora.Desktop;

public partial class App : Application
{
    private Mutex? _instance;
    private bool _ownsInstance;
    private BundledCore? _bundledCore;
    internal string? StartupError { get; private set; }
    internal bool RestartRequested { get; set; }

    protected override async void OnStartup(StartupEventArgs e)
    {
        base.OnStartup(e);
        _instance = new Mutex(true, @"Local\Sora.Wpf.Desktop", out bool firstInstance);
        _ownsInstance = firstInstance;
        if (!firstInstance)
        {
            Shutdown();
            return;
        }
        if (Environment.GetEnvironmentVariable("SORA_API_BASE") is null && File.Exists(BundledCore.Executable))
        {
            try { _bundledCore = await BundledCore.StartAsync(); }
            catch (Exception error) when (error is Win32Exception or IOException or InvalidOperationException
                or UnauthorizedAccessException or TimeoutException or OperationCanceledException)
            {
                StartupError = error is OperationCanceledException ? "Local Core did not become ready." : error.Message;
            }
        }
        var window = new MainWindow();
        MainWindow = window;
        window.Show();
        if (e.Args.Contains("--voice-setup", StringComparer.OrdinalIgnoreCase))
            window.ShowVoiceSetup();
    }

    protected override void OnExit(ExitEventArgs e)
    {
        _bundledCore?.Dispose();
        if (_ownsInstance) _instance?.ReleaseMutex();
        _instance?.Dispose();
        base.OnExit(e);
        if (RestartRequested && Environment.ProcessPath is { } executable)
        {
            var command = new System.Diagnostics.ProcessStartInfo(executable);
            if (string.Equals(System.IO.Path.GetFileNameWithoutExtension(executable), "dotnet",
                    StringComparison.OrdinalIgnoreCase))
                command.ArgumentList.Add(typeof(App).Assembly.Location);
            try { System.Diagnostics.Process.Start(command)?.Dispose(); }
            catch (Win32Exception error) { System.Diagnostics.Trace.TraceError(error.Message); }
        }
    }
}
