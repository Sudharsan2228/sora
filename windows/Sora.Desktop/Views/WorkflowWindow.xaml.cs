using System.Net.Http;
using System.Text.Json;
using System.Windows;
using System.Windows.Controls;
using Sora.Desktop.Services;

namespace Sora.Desktop.Views;

public partial class WorkflowWindow : Window
{
    private sealed record Step(string Title, string Skill, JsonElement Arguments, JsonElement ExpectedOutcome);
    private sealed record Plan(Step[] Steps);
    private sealed record Draft(string Name, Plan Plan);
    private sealed record VersionEntry(string Slug, int Version, Draft Draft, string SourcePath, string SourceHash,
        string Status, string ReviewHash, Dictionary<string, string> Pin, int? SandboxSteps)
    {
        public string Display => $"{Slug} · v{Version} · {Status}";
        public string Endpoint => $"/workflows/{Uri.EscapeDataString(Slug)}/{Version}";
    }
    private sealed record QueuedTask(string Id);

    private readonly CorePowerClient _core;
    private readonly Func<string?> _getConversationId;
    private readonly Action _showTasks;
    private readonly CancellationTokenSource _lifetime = new();
    private VersionEntry? Selected => Versions.SelectedItem as VersionEntry;

    internal WorkflowWindow(CorePowerClient core, Func<string?> getConversationId, Action showTasks)
    {
        _core = core;
        _getConversationId = getConversationId;
        _showTasks = showTasks;
        InitializeComponent();
        ShowSelection();
    }

    protected override void OnClosed(EventArgs e)
    {
        _lifetime.Cancel();
        _lifetime.Dispose();
        base.OnClosed(e);
    }

    private async void Window_Loaded(object sender, RoutedEventArgs e) => await RunAsync(async token =>
    {
        await LoadAsync(null, token);
        if (Versions.Items.Count == 0) Status.Text = "No workflows yet.";
    });

    private async Task LoadAsync(VersionEntry? preferred, CancellationToken token)
    {
        var versions = await _core.RequestAsync<VersionEntry[]>(HttpMethod.Get, "/workflows", null, token);
        Versions.ItemsSource = versions;
        Versions.SelectedItem = preferred is null ? versions.FirstOrDefault()
            : versions.FirstOrDefault(item => item.Slug == preferred.Slug && item.Version == preferred.Version);
    }

    private void Versions_SelectionChanged(object sender, SelectionChangedEventArgs e) => ShowSelection();

    private void ShowSelection()
    {
        var item = Selected;
        EnableButton.IsEnabled = item is not null && item.Status != "enabled";
        DisableButton.IsEnabled = RunButton.IsEnabled = item?.Status == "enabled";
        if (item is null)
        {
            Review.Text = "Select a version to see the steps and the document it came from.";
            return;
        }
        var steps = item.Draft.Plan.Steps.Select((step, index) =>
            $"{index + 1}. {step.Title}\n{step.Skill} {step.Arguments.GetRawText()}\nVerify: {step.ExpectedOutcome.GetRawText()}");
        string sandbox = item.SandboxSteps is { } count ? $"Sandbox: {count} step(s) passed\n" : "";
        Review.Text = $"{item.Draft.Name} · v{item.Version}\nSource: {item.SourcePath}\n"
            + $"Source fingerprint: {item.SourceHash}\n{sandbox}\n"
            + string.Join("\n\n", steps) + "\n\nPinned dependencies:\n"
            + string.Join("\n", item.Pin.Select(pin => $"{pin.Key}: {pin.Value}"))
            + $"\n\nReview fingerprint: {item.ReviewHash}";
        var enabled = Versions.Items.OfType<VersionEntry>().FirstOrDefault(version =>
            version.Slug == item.Slug && version.Status == "enabled");
        EnableButton.Content = enabled is not null && enabled.Version > item.Version
            ? $"Roll back to v{item.Version}" : "Enable this version";
    }

    private async void Draft_Click(object sender, RoutedEventArgs e)
    {
        string slug = WorkflowId.Text.Trim();
        string path = DocumentPath.Text.Trim();
        if (slug.Length == 0 || path.Length == 0)
        {
            Status.Text = "Enter a workflow ID and a workspace-relative Markdown or text path.";
            return;
        }
        await RunAsync(async token =>
        {
            var candidate = await _core.RequestAsync<VersionEntry>(HttpMethod.Post, "/workflows/candidates",
                new { slug, path }, token);
            await LoadAsync(candidate, token);
            Status.Text = "Draft created. Review the steps before enabling this version.";
        });
    }

    private async void Enable_Click(object sender, RoutedEventArgs e)
    {
        if (Selected is not { } item || System.Windows.MessageBox.Show(this,
            $"Enable the exact steps shown for {item.Slug} v{item.Version}? This replaces any enabled version.",
            "Review workflow", MessageBoxButton.YesNo, MessageBoxImage.Question, MessageBoxResult.No)
            != MessageBoxResult.Yes) return;
        await ChangeReviewAsync(item, "enable");
    }

    private async void Disable_Click(object sender, RoutedEventArgs e)
    {
        if (Selected is { } item) await ChangeReviewAsync(item, "disable");
    }

    private async Task ChangeReviewAsync(VersionEntry item, string decision) => await RunAsync(async token =>
    {
        var updated = await _core.RequestAsync<VersionEntry>(HttpMethod.Put, item.Endpoint + "/review",
            new { decision, review_hash = item.ReviewHash }, token);
        await LoadAsync(updated, token);
        Status.Text = $"{updated.Slug} v{updated.Version} {updated.Status}.";
    });

    private async void Run_Click(object sender, RoutedEventArgs e)
    {
        if (Selected is not { } item) return;
        if (_getConversationId() is not { } conversationId)
        {
            Status.Text = "Open the SORA conversation before running a workflow.";
            return;
        }
        await RunAsync(async token =>
        {
            var task = await _core.RequestAsync<QueuedTask>(HttpMethod.Post, item.Endpoint + "/runs",
                new { conversation_id = conversationId, review_hash = item.ReviewHash }, token);
            Status.Text = $"Workflow queued: {task.Id}. Follow its progress in Tasks.";
        });
    }

    private void Tasks_Click(object sender, RoutedEventArgs e) => _showTasks();

    private async Task RunAsync(Func<CancellationToken, Task> operation)
    {
        var token = _lifetime.Token;
        Controls.IsEnabled = false;
        Status.Text = "Working…";
        try { await operation(token); }
        catch (OperationCanceledException) when (token.IsCancellationRequested) { }
        catch (Exception error) when (error is HttpRequestException or InvalidOperationException
            or JsonException or OperationCanceledException or CoreRequestException)
        {
            Status.Text = error is OperationCanceledException ? "Core did not respond in time." : error.Message;
        }
        finally { if (!token.IsCancellationRequested) Controls.IsEnabled = true; }
    }
}
