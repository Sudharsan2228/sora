using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Net;
using System.Net.Http;
using System.Net.Http.Headers;
using System.Net.Sockets;
using System.Security.Cryptography;

namespace Sora.Desktop.Services;

internal sealed class BundledCore : IDisposable
{
    private readonly Process _process;
    private readonly StreamWriter _log;
    private readonly object _logLock = new();
    private bool _disposed;
    private int _logCharacters;
    private const int LogLimit = 2_000_000;

    private BundledCore(Process process, StreamWriter log)
    {
        _process = process;
        _log = log;
        process.OutputDataReceived += (_, e) => WriteLog(e.Data);
        process.ErrorDataReceived += (_, e) => WriteLog(e.Data);
        process.BeginOutputReadLine();
        process.BeginErrorReadLine();
    }

    internal static string Executable =>
        Path.Combine(AppContext.BaseDirectory, "backend", "sora-core.exe");

    internal static string DataDirectory =>
        Environment.GetEnvironmentVariable("SORA_DATA_DIR") is { Length: > 0 } path
            ? Path.GetFullPath(path)
            : Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "SORA");

    internal static string LogPath => Path.Combine(DataDirectory, "logs", "core.log");

    internal static async Task<BundledCore> StartAsync()
    {
        int port;
        using (var listener = new TcpListener(IPAddress.Loopback, 0))
        {
            listener.Start();
            port = ((IPEndPoint)listener.LocalEndpoint).Port;
        }
        var endpoint = new Uri($"http://127.0.0.1:{port}");
        string token = RandomNumberGenerator.GetHexString(64);
        var start = new ProcessStartInfo(Executable)
        {
            WorkingDirectory = AppContext.BaseDirectory,
            UseShellExecute = false,
            CreateNoWindow = true,
            RedirectStandardInput = true,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
        };
        start.Environment["SORA_HOST"] = "127.0.0.1";
        start.Environment["SORA_PORT"] = port.ToString(System.Globalization.CultureInfo.InvariantCulture);
        start.Environment["SORA_API_TOKEN"] = token;
        start.Environment["SORA_DATA_DIR"] = DataDirectory;
        start.Environment["SORA_MANAGED_CORE"] = "1";

        // The installer deliberately keeps the Voice Worker separate. For a
        // source checkout or installed package, prefer the provisioned voice
        // environment and source tree. The frozen Core does not know paths
        // outside this executable unless they are supplied explicitly.
        string localSoraVoice = Path.Combine(DataDirectory, "voice");
        string[] candidateVoicePythons =
        {
            Environment.GetEnvironmentVariable("SORA_VOICE_PYTHON") ?? "",
            @"C:\Hackerrankk\sora\voice\.venv\Scripts\python.exe",
            Path.Combine(localSoraVoice, ".venv", "Scripts", "python.exe"),
            Path.Combine(AppContext.BaseDirectory, "voice", ".venv", "Scripts", "python.exe"),
        };
        string[] candidateVoiceSources =
        {
            Environment.GetEnvironmentVariable("SORA_VOICE_SOURCE_DIR") ?? "",
            @"C:\Hackerrankk\sora\voice\src",
            Path.Combine(localSoraVoice, "src"),
            Path.Combine(AppContext.BaseDirectory, "voice", "src"),
        };

        string? voicePython = candidateVoicePythons.FirstOrDefault(File.Exists);
        string? voiceSource = candidateVoiceSources.FirstOrDefault(Directory.Exists);

        if (File.Exists(voicePython))
            start.Environment["SORA_VOICE_PYTHON"] = voicePython;
        if (Directory.Exists(voiceSource))
            start.Environment["SORA_VOICE_SOURCE_DIR"] = voiceSource;

        Directory.CreateDirectory(Path.GetDirectoryName(LogPath)!);
        var log = new StreamWriter(LogPath, append: false) { AutoFlush = true };
        BundledCore? host = null;
        try
        {
            var process = Process.Start(start) ?? throw new InvalidOperationException("Core could not be started.");
            host = new BundledCore(process, log);
            using var http = new HttpClient(new HttpClientHandler { AllowAutoRedirect = false, UseProxy = false })
            {
                BaseAddress = endpoint,
                Timeout = TimeSpan.FromSeconds(1),
            };
            http.DefaultRequestHeaders.Authorization = new AuthenticationHeaderValue("Bearer", token);
            using var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(30));
            while (!timeout.IsCancellationRequested)
            {
                if (process.HasExited)
                    throw new InvalidOperationException($"Local Core exited with code {process.ExitCode}.");
                try
                {
                    using var response = await http.GetAsync("/api/v1/system/info", timeout.Token);
                    if (response.IsSuccessStatusCode)
                    {
                        Environment.SetEnvironmentVariable("SORA_API_BASE", endpoint.ToString());
                        Environment.SetEnvironmentVariable("SORA_API_TOKEN", token);
                        return host;
                    }
                }
                catch (Exception error) when (error is HttpRequestException or OperationCanceledException) { }
                await Task.Delay(200, timeout.Token);
            }
            throw new TimeoutException("Local Core did not become ready.");
        }
        catch
        {
            if (host is not null) host.Dispose();
            else log.Dispose();
            throw;
        }
    }

    private void WriteLog(string? line)
    {
        if (line is null) return;
        lock (_logLock)
        {
            if (_disposed || _logCharacters >= LogLimit) return;
            try
            {
                _log.WriteLine(line);
                _logCharacters += line.Length + Environment.NewLine.Length;
            }
            catch (IOException error) { Trace.TraceWarning(error.Message); }
        }
    }

    public void Dispose()
    {
        try
        {
            if (!_process.HasExited)
            {
                try { _process.StandardInput.Close(); }
                catch (IOException error) { Trace.TraceWarning(error.Message); }
                if (!_process.WaitForExit(6000))
                {
                    _process.Kill(entireProcessTree: true);
                    _process.WaitForExit(3000);
                }
            }
        }
        catch (Exception error) when (error is InvalidOperationException or Win32Exception)
        {
            Trace.TraceWarning(error.Message);
        }
        finally
        {
            _process.Dispose();
            lock (_logLock)
            {
                _disposed = true;
                _log.Dispose();
            }
            Environment.SetEnvironmentVariable("SORA_API_BASE", null);
            Environment.SetEnvironmentVariable("SORA_API_TOKEN", null);
        }
    }
}
