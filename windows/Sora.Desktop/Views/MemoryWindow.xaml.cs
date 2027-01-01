using System.Net.Http;
using System.Text.Json;
using System.Windows;
using System.Windows.Controls;
using Sora.Desktop.Services;

namespace Sora.Desktop.Views;

public partial class MemoryWindow : Window
{
    private sealed record Entry(string Id, string Scope, string Kind, string Label, string Value,
        string? SourceId, string Sensitivity, string Source, string ApprovalState)
    {
        public string DisplayLabel => ApprovalState == "pending" ? $"{Label} · Review"
            : Scope.Length == 0 ? Label : $"{Label} · This chat";
    }

    private readonly CorePowerClient _core;
    private readonly string? _conversationId;
    private readonly CancellationTokenSource _lifetime = new();
    private Entry? Selected => Entries.SelectedItem as Entry;

    internal MemoryWindow(CorePowerClient core, string? conversationId)
    {
        _core = core;
        _conversationId = conversationId;
        InitializeComponent();
        DocumentImport.IsEnabled = conversationId is not null;
        EpisodeKind.IsEnabled = conversationId is not null;
        ShowEntry(null);
    }

    protected override void OnClosed(EventArgs e)
    {
        _lifetime.Cancel();
        _lifetime.Dispose();
        base.OnClosed(e);
    }

    private async void Window_Loaded(object sender, RoutedEventArgs e) => await RunAsync(async token =>
    {
        await LoadEntriesAsync(null, token);
        Status.Text = Entries.Items.Count == 0 ? "No saved memories yet." : "";
    });

    private async Task LoadEntriesAsync(string? selectId, CancellationToken token)
    {
        string path = _conversationId is null ? "/memory?limit=200"
            : $"/memory?limit=200&conversation_id={Uri.EscapeDataString(_conversationId)}";
        var entries = await _core.RequestAsync<Entry[]>(HttpMethod.Get, path, null, token);
        Entries.ItemsSource = entries;
        Entries.SelectedItem = entries.FirstOrDefault(entry => entry.Id == selectId);
        if (Selected is null) ShowEntry(null);
    }

    private void Entries_SelectionChanged(object sender, SelectionChangedEventArgs e) => ShowEntry(Selected);

    private void ShowEntry(Entry? entry)
    {
        bool editable = entry?.Kind != "episode";
        MemoryLabel.Text = entry?.Label ?? "";
        MemoryValue.Text = entry?.Value ?? "";
        Kind.SelectedIndex = entry?.Kind switch { "fact" => 1, "episode" => 2, _ => 0 };
        Scoped.IsChecked = entry is { Scope.Length: > 0 };
        Private.IsChecked = entry?.Sensitivity == "private";
        Source.Text = entry switch
        {
            { ApprovalState: "pending", Source: "document", SourceId: { } path } => $"Draft from {path}. Save to approve it.",
            { ApprovalState: "pending" } => "Draft from your message. Save to approve it, or Forget to discard it.",
            { Source: "task", SourceId: { } task } => $"Source task: {task}",
            { Source: "document", SourceId: { } path } => $"Source document: {path}",
            { Source: "conversation" } => "Source: this conversation",
            { Source: "inferred" } => "Source: your conversation",
            _ => "",
        };
        MemoryLabel.IsReadOnly = MemoryValue.IsReadOnly = !editable;
        Kind.IsEnabled = Private.IsEnabled = SaveButton.IsEnabled = editable;
        Scoped.IsEnabled = editable && _conversationId is not null;
        ForgetButton.IsEnabled = entry is not null;
    }

    private void New_Click(object sender, RoutedEventArgs e)
    {
        Entries.SelectedItem = null;
        ShowEntry(null);
        Status.Text = "";
        MemoryLabel.Focus();
    }

    private async void Save_Click(object sender, RoutedEventArgs e)
    {
        string label = MemoryLabel.Text.Trim();
        string value = MemoryValue.Text.Trim();
        if (label.Length == 0 || value.Length == 0)
        {
            Status.Text = "Enter a label and details.";
            return;
        }
        bool episode = Kind.SelectedIndex == 2;
        string sensitivity = Private.IsChecked == true ? "private" : "normal";
        if (episode)
        {
            if (_conversationId is null || Selected is not null)
            {
                Status.Text = "Choose New to save a summary for the current chat.";
                return;
            }
            await RunAsync(async token =>
            {
                var saved = await _core.RequestAsync<Entry>(HttpMethod.Post, "/memory/conversation-episodes",
                    new { label, value, conversation_id = _conversationId, sensitivity }, token);
                await LoadEntriesAsync(saved.Id, token);
                Status.Text = "Summary saved to this chat.";
            });
            return;
        }
        var body = new
        {
            kind = Kind.SelectedIndex == 0 ? "preference" : "fact",
            label,
            value,
            conversation_id = Scoped.IsChecked == true ? _conversationId : null,
            sensitivity,
        };
        var selected = Selected;
        await RunAsync(async token =>
        {
            var saved = await _core.RequestAsync<Entry>(selected is null ? HttpMethod.Post : HttpMethod.Put,
                selected is null ? "/memory" : $"/memory/{Uri.EscapeDataString(selected.Id)}", body, token);
            await LoadEntriesAsync(saved.Id, token);
            Status.Text = "Memory saved.";
        });
    }

    private async void Forget_Click(object sender, RoutedEventArgs e)
    {
        if (Selected is not { } entry || System.Windows.MessageBox.Show(this, $"Forget “{entry.Label}”?",
            "SORA Memory", MessageBoxButton.YesNo, MessageBoxImage.Question, MessageBoxResult.No)
            != MessageBoxResult.Yes) return;
        await RunAsync(async token =>
        {
            await _core.RequestAsync<JsonElement>(HttpMethod.Delete,
                $"/memory/{Uri.EscapeDataString(entry.Id)}", null, token);
            await LoadEntriesAsync(null, token);
            Status.Text = "Memory forgotten.";
        });
    }

    private async void Import_Click(object sender, RoutedEventArgs e)
    {
        string path = DocumentPath.Text.Trim();
        if (_conversationId is null || path.Length == 0)
        {
            Status.Text = "Enter a workspace-relative path to a .txt or .md file.";
            return;
        }
        await RunAsync(async token =>
        {
            var draft = await _core.RequestAsync<Entry>(HttpMethod.Post, "/memory/document-drafts",
                new { path, conversation_id = _conversationId }, token);
            await LoadEntriesAsync(draft.Id, token);
            Status.Text = "Review the draft before saving.";
        });
    }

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
