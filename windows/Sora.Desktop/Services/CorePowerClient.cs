using System.Net.Http;
using System.Net.Http.Headers;
using System.Net.Http.Json;
using System.Text.Json;

namespace Sora.Desktop.Services;

internal sealed class CorePowerClient : IDisposable
{
    private static readonly JsonSerializerOptions Json = new(JsonSerializerDefaults.Web)
    {
        PropertyNamingPolicy = JsonNamingPolicy.SnakeCaseLower
    };
    private readonly HttpClient? _http;
    private readonly SemaphoreSlim _requests = new(1);
    private CancellationTokenSource? _retry;
    private string? _lastSent;
    private bool _disposed;

    public CorePowerClient(HttpClient? client = null)
    {
        if (client is not null)
        {
            _http = client;
            return;
        }
        var endpoint = Environment.GetEnvironmentVariable("SORA_API_BASE");
        var token = Environment.GetEnvironmentVariable("SORA_API_TOKEN");
        if (Uri.TryCreate(endpoint, UriKind.Absolute, out var uri) &&
            uri.Scheme == Uri.UriSchemeHttp && uri.IsLoopback &&
            string.IsNullOrEmpty(uri.UserInfo) && !string.IsNullOrWhiteSpace(token))
        {
            _http = new HttpClient(new HttpClientHandler { AllowAutoRedirect = false, UseProxy = false })
            {
                BaseAddress = new Uri(uri.GetLeftPart(UriPartial.Authority)),
                Timeout = TimeSpan.FromSeconds(90)
            };
            _http.DefaultRequestHeaders.Authorization = new AuthenticationHeaderValue("Bearer", token);
        }
    }

    public string ConnectionHint => _http is null ? "not configured" : "configured via environment";
    public bool Configured => _http is not null;

    public async Task<T> RequestAsync<T>(HttpMethod method, string path, object? body,
        CancellationToken cancellationToken)
    {
        if (_http is null || _disposed)
            throw new InvalidOperationException("No local Core is configured. Launch SORA using start-wpf.ps1.");
        using var request = new HttpRequestMessage(method, "/api/v1" + path);
        if (body is not null) request.Content = JsonContent.Create(body, options: Json);
        using var response = await _http.SendAsync(request, cancellationToken);
        if (!response.IsSuccessStatusCode)
        {
            string message = $"Core returned HTTP {(int)response.StatusCode}.";
            try
            {
                var error = await response.Content.ReadFromJsonAsync<CoreErrorEnvelope>(Json, cancellationToken);
                if (!string.IsNullOrWhiteSpace(error?.Error?.Message)) message = error.Error.Message;
            }
            catch (JsonException) { }
            throw new CoreRequestException(response.StatusCode, message);
        }
        if (response.StatusCode == System.Net.HttpStatusCode.NoContent && typeof(T) == typeof(JsonElement))
            return (T)(object)default(JsonElement);
        return await response.Content.ReadFromJsonAsync<T>(Json, cancellationToken)
            ?? throw new JsonException("Core returned an empty response.");
    }

    public async Task<string> ApplyAsync(PowerMode mode, Action<string>? progress = null)
    {
        if (_http is null || _disposed)
            return "Core lifecycle not configured";
        _retry?.Cancel();
        using var retry = new CancellationTokenSource();
        _retry = retry;
        string target = mode switch
        {
            PowerMode.LightSleep => "light_sleep",
            PowerMode.DeepSleep => "deep_sleep",
            PowerMode.Gaming => "gaming",
            _ => "normal"
        };
        try
        {
            while (!retry.IsCancellationRequested)
            {
                await _requests.WaitAsync(retry.Token);
                try
                {
                    if (target == "normal" && _lastSent is null)
                        return "No resource transition requested";
                    _lastSent = target;
                    using var response = await _http.PutAsJsonAsync(
                        "/api/v1/system/power", new { mode = target }, retry.Token);
                    if (!response.IsSuccessStatusCode)
                        return $"Core rejected lifecycle request ({(int)response.StatusCode})";
                    var status = await response.Content.ReadFromJsonAsync<JsonElement>();
                    string detail = status.GetProperty("detail").GetString() ?? "Core returned no detail";
                    if (status.GetProperty("settled").GetBoolean() ||
                        status.GetProperty("model_release").GetString() != "not_requested")
                        return detail;
                    if (!retry.IsCancellationRequested)
                        progress?.Invoke(detail);
                }
                finally
                {
                    _requests.Release();
                }
                await Task.Delay(TimeSpan.FromSeconds(3), retry.Token);
            }
        }
        catch (OperationCanceledException) when (retry.IsCancellationRequested) { }
        catch (Exception error) when (error is HttpRequestException or OperationCanceledException or JsonException
            or InvalidOperationException or KeyNotFoundException)
        {
            return "Core lifecycle could not be confirmed";
        }
        finally
        {
            if (_retry == retry) _retry = null;
        }
        return "Superseded";
    }

    public async Task<string> SetMicrophoneAsync(bool allowed)
    {
        if (_http is null || _disposed)
            return "Core lifecycle not configured";
        try
        {
            using var response = await _http.PutAsJsonAsync("/api/v1/voice/microphone", new { allowed });
            if (response.IsSuccessStatusCode)
                return allowed ? "Microphone permitted on demand" : "Microphone disabled";
        }
        catch (Exception error) when (error is HttpRequestException or OperationCanceledException) { }
        return "Microphone preference could not be confirmed";
    }

    public void Dispose()
    {
        _disposed = true;
        _retry?.Cancel();
        _http?.Dispose();
    }
}

internal sealed record CoreError(string Message);
internal sealed record CoreErrorEnvelope(CoreError? Error);
internal sealed class CoreRequestException(System.Net.HttpStatusCode status, string message)
    : HttpRequestException(message, null, status);
