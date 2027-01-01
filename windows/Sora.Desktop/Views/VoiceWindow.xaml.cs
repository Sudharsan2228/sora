using System.Globalization;
using System.Net.Http;
using System.Text.Json;
using System.Windows;
using System.Windows.Controls;
using Sora.Desktop.Services;
using Sora.Desktop.ViewModels;

namespace Sora.Desktop.Views;

public partial class VoiceWindow : Window
{
    private sealed record VoiceWorker(bool Connected, string? Version, string? LastError);
    private sealed record VoiceSession(bool Active, string? Id, string? ProfileId);
    private sealed record VoiceSettings(JsonElement InputDevice, JsonElement OutputDevice, string EchoMode,
        bool BargeInEnabled, double OutputVolume, bool PartialTranscripts, double Speed,
        bool NoiseSuppression, double VadThreshold, int PauseToleranceMs, double InterruptionSensitivity);
    private sealed record MicrophoneTest(bool SpeechDetected, double PeakLevel);
    private sealed record VoiceStatus(bool Enabled, string State, VoiceWorker Worker, VoiceSession Session,
        string? ActiveProfileId, VoiceSettings Settings);
    private sealed record Microphone(bool Allowed);
    private sealed record VoiceError(string Code, string Message);
    private sealed record Profile(string Id, string Name, int Version, string Engine, string? Preset, string Language,
        string LicenseNote, bool Active, bool Valid, VoiceError? Error)
    {
        public string Display => VoiceSetupFormatting.ProfileDisplay(Name, Engine, Preset, Active, Valid,
            Error?.Message);
    }
    private sealed record AudioDevice(int? Index, string? Name, string? HostApi);
    private sealed record DeviceListing(AudioDevice[] Inputs, AudioDevice[] Outputs,
        JsonElement SelectedInput, JsonElement SelectedOutput);
    private sealed record DeviceChoice(JsonElement Value, string Label)
    {
        public override string ToString() => Label;
    }

    private readonly CorePowerClient _core;
    private readonly CancellationTokenSource _lifetime = new();
    private bool _loading;
    private bool _voiceEnabled;
    private Profile? Selected => Profiles.SelectedItem as Profile;

    internal VoiceWindow(CorePowerClient core)
    {
        _core = core;
        InitializeComponent();
        ShowProfile(null);
    }

    protected override void OnClosed(EventArgs e)
    {
        _lifetime.Cancel();
        _lifetime.Dispose();
        base.OnClosed(e);
    }

    private async void Window_Loaded(object sender, RoutedEventArgs e) => await RunAsync(async token =>
    {
        await LoadAllAsync(token);
        if (Profiles.Items.Count == 0) Status.Text = "No local voice profiles found.";
    });

    private async Task LoadAllAsync(CancellationToken token)
    {
        _loading = true;
        try
        {
            var status = await _core.RequestAsync<VoiceStatus>(HttpMethod.Get, "/voice/status", null, token);
            var microphone = await _core.RequestAsync<Microphone>(HttpMethod.Get, "/voice/microphone", null, token);
            var profiles = await _core.RequestAsync<Profile[]>(HttpMethod.Get, "/voice/profiles", null, token);
            _voiceEnabled = status.Enabled;
            MicAllowed.IsChecked = microphone.Allowed;
            ApplySettings(status.Settings);
            ShowSummary(status, microphone);
            Profiles.ItemsSource = profiles;
            if (Selected is null)
                Profiles.SelectedItem = profiles.FirstOrDefault(profile => profile.Active) ?? profiles.FirstOrDefault();
            ShowProfile(Selected);
            SetupPanel.IsEnabled = _voiceEnabled;
            if (!_voiceEnabled)
            {
                DeviceNote.Text = "Voice is disabled in the Core configuration.";
                Status.Text = "";
                return;
            }
            try
            {
                await LoadDevicesAsync(token);
                DeviceNote.Text = "Applies to the next voice session.";
            }
            catch (Exception error) when (error is HttpRequestException or InvalidOperationException
                or JsonException or OperationCanceledException or CoreRequestException)
            {
                DeviceNote.Text = "Devices unavailable: " +
                    (error is OperationCanceledException ? "Core did not respond in time." : error.Message);
            }
        }
        finally { _loading = false; }
    }

    private void ShowSummary(VoiceStatus status, Microphone microphone)
    {
        Summary.Text = VoiceSetupFormatting.Summary(status.Enabled, status.Worker.Connected,
            status.Worker.Version, status.Worker.LastError, microphone.Allowed, status.Session.Active,
            status.State, status.ActiveProfileId);
    }

    private async Task LoadDevicesAsync(CancellationToken token)
    {
        var listing = await _core.RequestAsync<DeviceListing>(HttpMethod.Get, "/voice/devices", null, token);
        var inputs = BuildChoices(listing.Inputs, listing.SelectedInput, "microphone");
        var outputs = BuildChoices(listing.Outputs, listing.SelectedOutput, "speaker");
        InputDevice.ItemsSource = inputs;
        InputDevice.SelectedItem = inputs.FirstOrDefault(choice => JsonEqual(choice.Value, listing.SelectedInput)) ?? inputs[0];
        OutputDevice.ItemsSource = outputs;
        OutputDevice.SelectedItem = outputs.FirstOrDefault(choice => JsonEqual(choice.Value, listing.SelectedOutput)) ?? outputs[0];
    }

    private static DeviceChoice[] BuildChoices(AudioDevice[]? devices, JsonElement selected, string kind)
    {
        var choices = new List<DeviceChoice>();
        using var nullDocument = JsonDocument.Parse("null");
        choices.Add(new DeviceChoice(nullDocument.RootElement.Clone(), "System default"));
        foreach (var device in devices ?? [])
        {
            string label = VoiceSetupFormatting.DeviceLabel(device.Name, device.Index, device.HostApi, kind);
            choices.Add(new DeviceChoice(device.Index is { } value ? JsonSerializer.SerializeToElement(value)
                : JsonSerializer.SerializeToElement(device.Name), label));
        }
        if (!IsDefault(selected) && !choices.Any(choice => JsonEqual(choice.Value, selected)))
        {
            string saved = selected.ValueKind == JsonValueKind.String ? selected.GetString() ?? selected.GetRawText()
                : selected.GetRawText();
            choices.Add(new DeviceChoice(selected.Clone(), $"Saved {kind} (not connected): {saved}"));
        }
        return choices.ToArray();
    }

    private static bool IsDefault(JsonElement value) => value.ValueKind is JsonValueKind.Null or JsonValueKind.Undefined;
    private static bool JsonEqual(JsonElement left, JsonElement right) => left.GetRawText() == right.GetRawText();

    private void ApplySettings(VoiceSettings settings)
    {
        EchoMode.SelectedIndex = settings.EchoMode == "speaker" ? 1 : 0;
        BargeIn.IsChecked = settings.BargeInEnabled;
        PartialTranscripts.IsChecked = settings.PartialTranscripts;
        Speed.Text = settings.Speed.ToString("0.0#", CultureInfo.InvariantCulture);
        Volume.Text = settings.OutputVolume.ToString("0.0#", CultureInfo.InvariantCulture);
        NoiseSuppression.IsChecked = settings.NoiseSuppression;
        SpeechThreshold.Text = settings.VadThreshold.ToString("0.00", CultureInfo.InvariantCulture);
        PauseTolerance.Text = settings.PauseToleranceMs.ToString(CultureInfo.InvariantCulture);
        InterruptionSensitivity.Text = settings.InterruptionSensitivity.ToString("0.00", CultureInfo.InvariantCulture);
    }

    private void Profiles_SelectionChanged(object sender, SelectionChangedEventArgs e) => ShowProfile(Selected);

    private void ShowProfile(Profile? profile)
    {
        ActivateButton.IsEnabled = profile is { Valid: true } && !profile.Active;
        DeactivateButton.IsEnabled = profile?.Active == true;
        ProfileDetail.Text = profile is null
            ? "No local voice profile is available. Run scripts\\setup-kokoro.ps1 to provision the stock voice."
            : VoiceSetupFormatting.ProfileDetail(profile.Valid, profile.Error?.Message, profile.Engine,
                profile.Preset, profile.LicenseNote);
    }

    private async void MicAllowed_Changed(object sender, RoutedEventArgs e)
    {
        if (_loading) return;
        bool allowed = MicAllowed.IsChecked == true;
        await RunAsync(async token =>
        {
            await _core.RequestAsync<Microphone>(HttpMethod.Put, "/voice/microphone", new { allowed }, token);
            await LoadAllAsync(token);
            Status.Text = allowed ? "Microphone permitted for conversation sessions." : "Microphone permission removed.";
        });
    }

    private async void SaveDevices_Click(object sender, RoutedEventArgs e)
    {
        if (_loading) return;
        if (InputDevice.SelectedItem is not DeviceChoice input || OutputDevice.SelectedItem is not DeviceChoice output)
        {
            Status.Text = "Load the available devices before saving.";
            return;
        }
        await RunAsync(async token =>
        {
            await _core.RequestAsync<JsonElement>(HttpMethod.Post, "/voice/devices/select",
                new { input = input.Value, output = output.Value }, token);
            await LoadAllAsync(token);
            Status.Text = "Device selection saved. It applies to the next voice session.";
        });
    }

    private async void Activate_Click(object sender, RoutedEventArgs e)
    {
        if (Selected is not { } profile) return;
        await RunAsync(async token =>
        {
            await _core.RequestAsync<Profile>(HttpMethod.Post,
                $"/voice/profiles/{Uri.EscapeDataString(profile.Id)}/activate", null, token);
            await LoadAllAsync(token);
            Status.Text = $"Using {profile.Name} for new spoken replies.";
        });
    }

    private async void Deactivate_Click(object sender, RoutedEventArgs e)
    {
        await RunAsync(async token =>
        {
            await _core.RequestAsync<JsonElement>(HttpMethod.Post, "/voice/profiles/deactivate", null, token);
            await LoadAllAsync(token);
            Status.Text = "No voice profile is active; replies stay text-only.";
        });
    }

    private async void SaveBehaviour_Click(object sender, RoutedEventArgs e)
    {
        if (_loading) return;
        if (!double.TryParse(Speed.Text.Trim(), NumberStyles.Float, CultureInfo.InvariantCulture, out double speed)
            || !double.TryParse(Volume.Text.Trim(), NumberStyles.Float, CultureInfo.InvariantCulture, out double volume)
            || !double.TryParse(SpeechThreshold.Text, NumberStyles.Float, CultureInfo.InvariantCulture, out double threshold)
            || !double.TryParse(InterruptionSensitivity.Text, NumberStyles.Float, CultureInfo.InvariantCulture, out double sensitivity)
            || !int.TryParse(PauseTolerance.Text, NumberStyles.Integer, CultureInfo.InvariantCulture, out int pause))
        {
            Status.Text = "Enter valid numbers for the voice settings.";
            return;
        }
        await RunAsync(async token =>
        {
            await _core.RequestAsync<JsonElement>(HttpMethod.Patch, "/voice/settings", new
            {
                echo_mode = EchoMode.SelectedIndex == 1 ? "speaker" : "headset",
                barge_in_enabled = BargeIn.IsChecked == true,
                partial_transcripts = PartialTranscripts.IsChecked == true,
                noise_suppression = NoiseSuppression.IsChecked == true,
                vad_threshold = threshold,
                interruption_sensitivity = sensitivity,
                endpoint_silence_ms = pause,
                pause_tolerance_ms = pause,
                speed,
                output_volume = volume
            }, token);
            await LoadAllAsync(token);
            Status.Text = "Voice behaviour saved.";
        });
    }

    private async void TestMicrophone_Click(object sender, RoutedEventArgs e) => await RunAsync(async token =>
    {
        Status.Text = "Speak a short sentence now. This test does not submit a command.";
        var result = await _core.RequestAsync<MicrophoneTest>(HttpMethod.Post, "/voice/microphone/test", null, token);
        Status.Text = result.SpeechDetected ? "Speech detected." : result.PeakLevel > 0.01
            ? "The microphone picked up sound, but no speech was detected."
            : "Little or no sound reached the microphone.";
    });

    private async void ResetBehaviour_Click(object sender, RoutedEventArgs e) => await RunAsync(async token =>
    {
        await _core.RequestAsync<JsonElement>(HttpMethod.Post, "/voice/settings/reset", null, token);
        await LoadAllAsync(token);
        Status.Text = "Voice defaults restored.";
    });

    private async void Refresh_Click(object sender, RoutedEventArgs e) => await RunAsync(async token =>
    {
        await LoadAllAsync(token);
        Status.Text = "Voice setup refreshed.";
    });

    private void Close_Click(object sender, RoutedEventArgs e) => Close();

    private async Task RunAsync(Func<CancellationToken, Task> operation)
    {
        var token = _lifetime.Token;
        SetupPanel.IsEnabled = false;
        Status.Text = "Working…";
        try { await operation(token); }
        catch (OperationCanceledException) when (token.IsCancellationRequested) { }
        catch (Exception error) when (error is HttpRequestException or InvalidOperationException
            or JsonException or OperationCanceledException or CoreRequestException)
        {
            Status.Text = error is OperationCanceledException ? "Core did not respond in time." : error.Message;
        }
        finally { if (!token.IsCancellationRequested) SetupPanel.IsEnabled = _voiceEnabled; }
    }
}
