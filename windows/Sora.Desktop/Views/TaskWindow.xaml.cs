using System.Net.Http;
using System.Text.Json;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Threading;
using Sora.Desktop.Services;

namespace Sora.Desktop.Views;

public partial class TaskWindow : Window
{
    private sealed record TaskEntry(string Id, string Objective, string Status, string? ErrorMessage)
    {
        public string DisplayStatus => Status.Replace('_', ' ');
        public bool Terminal => Status is "completed" or "failed" or "blocked" or "cancelled";
    }

    private sealed record TimelineEntry(long Seq, string Type, DateTimeOffset Ts, JsonElement Payload)
    {
        public string Display
        {
            get
            {
                string name = Type.Replace('.', ' ').Replace('_', ' ');
                string details = string.Join(" · ", new[] { "step_key", "status", "verdict", "error_code" }
                    .Select(key => Payload.TryGetProperty(key, out var value) && value.ValueKind == JsonValueKind.String
                        ? value.GetString() : null)
                    .Where(value => !string.IsNullOrEmpty(value)));
                return $"{Ts.ToLocalTime():HH:mm:ss}  {name}" + (details.Length == 0 ? "" : $" · {details}");
            }
        }
    }

    private sealed record TaskTimeline(TimelineEntry[] Events);

    private readonly CorePowerClient _core;
    private readonly DispatcherTimer _timer = new() { Interval = TimeSpan.FromSeconds(2) };
    private readonly CancellationTokenSource _lifetime = new();
    private TaskEntry[] _entries = [];
    private TimelineEntry[] _timeline = [];
    private bool _working;
    private string? _timelineTaskId;
    private TaskEntry? Selected => Entries.SelectedItem as TaskEntry;

    internal TaskWindow(CorePowerClient core)
    {
        _core = core;
        InitializeComponent();
        ApplySelection();
        _timer.Tick += async (_, _) => await RefreshAsync();
    }

    private async void Window_Loaded(object sender, RoutedEventArgs e)
    {
        _timer.Start();
        await RefreshAsync();
    }

    protected override void OnClosed(EventArgs e)
    {
        _timer.Stop();
        _lifetime.Cancel();
        _lifetime.Dispose();
        base.OnClosed(e);
    }

    private async void Refresh_Click(object sender, RoutedEventArgs e) => await RefreshAsync();

    private async Task RefreshAsync() => await RunAsync(LoadAsync);

    private async Task LoadAsync(CancellationToken token)
    {
        var updated = await _core.RequestAsync<TaskEntry[]>(HttpMethod.Get, "/tasks?limit=100", null, token);
        if (!_entries.SequenceEqual(updated))
        {
            string? id = Selected?.Id;
            _entries = updated;
            Entries.ItemsSource = _entries;
            Entries.SelectedItem = updated.FirstOrDefault(item => item.Id == id)
                ?? updated.FirstOrDefault(item => item.Status == "recovering") ?? updated.FirstOrDefault();
        }
        ApplySelection();
        await LoadTimelineAsync(token);
    }

    private void ApplySelection()
    {
        var item = Selected;
        PauseButton.IsEnabled = item?.Status is "queued" or "planning" or "running" or "replanning";
        ResumeButton.IsEnabled = item?.Status is "queued" or "paused" or "recovering";
        CancelButton.IsEnabled = item is { Terminal: false };
        Detail.Text = item?.Status switch
        {
            "recovering" => "SORA restarted. Review the recorded outcome, then resume or cancel.",
            "awaiting_approval" => "This task is waiting for a decision in the SORA conversation.",
            null => "No task selected.",
            _ => item.ErrorMessage ?? item.DisplayStatus,
        };
    }

    private async void Entries_SelectionChanged(object sender, SelectionChangedEventArgs e)
    {
        ApplySelection();
        if (_timelineTaskId != Selected?.Id)
        {
            _timelineTaskId = null;
            _timeline = [];
            Timeline.ItemsSource = null;
        }
        await RunAsync(LoadTimelineAsync);
    }

    private async Task LoadTimelineAsync(CancellationToken token)
    {
        if (Selected is not { } item) return;
        var timeline = await _core.RequestAsync<TaskTimeline>(HttpMethod.Get,
            $"/tasks/{Uri.EscapeDataString(item.Id)}/timeline", null, token);
        if (Selected?.Id != item.Id) return;
        var recent = timeline.Events.TakeLast(100).Reverse().ToArray();
        if (_timelineTaskId == item.Id && _timeline.Select(entry => entry.Seq).SequenceEqual(recent.Select(entry => entry.Seq)))
            return;
        _timelineTaskId = item.Id;
        _timeline = recent;
        Timeline.ItemsSource = recent.Select(entry => entry.Display).ToArray();
    }

    private async void Control_Click(object sender, RoutedEventArgs e)
    {
        if (Selected is not { } item || sender is not System.Windows.Controls.Button { Tag: string action }) return;
        if (action == "cancel" && System.Windows.MessageBox.Show(this, "Cancel the remaining steps of this task?",
            "SORA Tasks", MessageBoxButton.YesNo, MessageBoxImage.Question, MessageBoxResult.No)
            != MessageBoxResult.Yes) return;
        await RunAsync(async token =>
        {
            var result = await _core.RequestAsync<TaskEntry>(HttpMethod.Post,
                $"/tasks/{Uri.EscapeDataString(item.Id)}/{action}", null, token);
            await LoadAsync(token);
            Status.Text = action switch
            {
                "pause" when result.Status != "paused" => "Pause requested. Waiting for the current operation to settle.",
                "cancel" when !result.Terminal => "Cancellation requested. Waiting for the current operation to settle.",
                _ => $"Task status: {result.DisplayStatus}.",
            };
        });
    }

    private async Task RunAsync(Func<CancellationToken, Task> operation)
    {
        if (_working) return;
        var token = _lifetime.Token;
        _working = true;
        Actions.IsEnabled = false;
        try { await operation(token); }
        catch (OperationCanceledException) when (token.IsCancellationRequested) { }
        catch (Exception error) when (error is HttpRequestException or InvalidOperationException
            or JsonException or OperationCanceledException or CoreRequestException)
        {
            Status.Text = error is OperationCanceledException ? "Core did not respond in time." : error.Message;
        }
        finally
        {
            _working = false;
            if (!token.IsCancellationRequested) Actions.IsEnabled = true;
        }
    }
}
