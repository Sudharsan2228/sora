using System.Collections.ObjectModel;
using System.ComponentModel;
using System.Net.Http;
using System.Runtime.CompilerServices;
using System.Text.Json;
using System.Windows.Input;
using System.Windows.Threading;
using Sora.Desktop.Services;

namespace Sora.Desktop.ViewModels;

public sealed record ConversationMessage(string Id, string TurnId, string Role, string Content,
    string Status, CoreDelivery? Delivery)
{
    public string Speaker => Role == "user" ? "You" : "SORA";
    public bool IsUser => Role == "user";
    public bool IsAssistant => Role == "assistant";
    public string MemorySourceCaption => Delivery?.MemorySources is { Length: > 0 } sources
        ? "Memory: " + string.Join(", ", sources.Select(source => source.Label))
        : "";
}

public sealed record MemorySource(string Id, string Label);
public sealed record CoreDelivery(string? TaskId, MemorySource[]? MemorySources = null);
public sealed record ConversationProfile(string Id, string Name, bool Valid);
public sealed record ApprovalAction(string Title, string SkillSlug, string Reason, JsonElement Arguments);

public sealed record ConversationApproval(string Id, string Capability, string Risk,
    DateTimeOffset ExpiresAt, ApprovalAction? Request)
{
    public bool CanReview => Request?.Arguments.ValueKind == JsonValueKind.Object
        && !string.IsNullOrWhiteSpace(Request.SkillSlug);
    public string Review => CanReview
        ? $"{Request!.Title}\n{Request.SkillSlug} · {Capability} · {Risk}\n"
            + $"{Request.Arguments.GetRawText()}\n{Request.Reason}\nExpires {ExpiresAt.ToLocalTime():g}"
        : "Core did not provide the action details. This request cannot be approved.";
}

internal sealed record CoreSessionInfo(string Id, string Title);
internal sealed record CoreConversation(ConversationMessage[] Messages);
internal sealed record AcceptedMessage(string TurnId);
internal sealed record CoreSetup(bool VoiceEnabled, int MaxUserMessageChars);
internal sealed record VoiceSession(bool Active, string? Id, string? ConversationId);
internal sealed record VoiceAudioLevel(string Source, double Level);
internal sealed record VoiceCapabilities(bool Connected);
internal sealed record VoiceSnapshot(bool Enabled, string State, VoiceSession Session, string? ActiveProfileId,
    string? PartialTranscript, CoreError? LastError, VoiceAudioLevel? AudioLevel,
    VoiceCapabilities? Worker = null);
internal sealed record MicrophonePreference(bool Allowed);

public sealed class ConversationViewModel : INotifyPropertyChanged, IDisposable
{
    private const string SessionTitle = "WPF conversation";
    private readonly CorePowerClient _core;
    private readonly CancellationTokenSource _lifetime = new();
    private readonly DispatcherTimer _refresh;
    private readonly DispatcherTimer _voiceRefresh;
    private bool _isOpen;
    private bool _refreshing;
    private bool _voiceRefreshing;
    private bool _suspended;
    private bool _working;
    private bool _ready;
    private bool _voiceEnabled;
    private bool _voiceActive;
    private bool _micAllowed = true;
    private bool _muted;
    private readonly DispatcherTimer _muteRetractTimer;
    private string? _conversationId;
    private string _latestAnswer = "";
    private string? _ownedVoiceSession;
    private string? _pendingTurn;
    private string? _requestId;
    private string? _requestText;
    private string _draft = "";
    private string _status = "Connecting to local Core…";
    private string _notice = "";
    private string _voiceCaption = "Voice ready";
    private string _voicePhase = "idle";
    private string _partialTranscript = "";
    private double _voiceLevel;
    private int _maxChars = 4000;
    private readonly VoiceSilenceDetector _silence = new();
    public WaveformBars Waveform { get; } = new();
    private ConversationApproval? _approval;
    private ConversationProfile? _profile;

    internal ConversationViewModel(CorePowerClient core)
    {
        _core = core;
        _refresh = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(900) };
        _refresh.Tick += async (_, _) => await RefreshConversationAsync();
        _voiceRefresh = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(90) };
        _voiceRefresh.Tick += async (_, _) => await RefreshVoiceAsync();
        _muteRetractTimer = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(1200) };
        _muteRetractTimer.Tick += (_, _) =>
        {
            _muteRetractTimer.Stop();
            SetMuted(false);
        };
        ConnectCommand = new ChatCommand(OpenAsync, () => !_working && !_ready);
        SendCommand = new ChatCommand(SendAsync, () => CanSend);
        VoiceCommand = new ChatCommand(VoiceControlAsync, () => !_working);
        InterruptVoiceCommand = new ChatCommand(InterruptVoiceAsync,
            () => _ready && _voiceActive && !_working);
        StopVoiceCommand = new ChatCommand(() => StopVoiceAsync(mutedFeedback: true),
            () => _ready && _voiceActive && !_working);
        ApproveCommand = new ChatCommand(() => DecideAsync("approved"), () =>
            !_working && Approval is { CanReview: true } item && item.ExpiresAt > DateTimeOffset.UtcNow);
        RejectCommand = new ChatCommand(() => DecideAsync("rejected"), () => !_working && Approval is not null);
        Messages.CollectionChanged += (_, _) => OnConversationContentChanged();
    }

    public event PropertyChangedEventHandler? PropertyChanged;
    public event Action? Interacted;
    public event Action? VoiceChanged;
    public ObservableCollection<ConversationMessage> Messages { get; } = new();
    public ObservableCollection<ConversationProfile> Profiles { get; } = new();
    public ICommand ConnectCommand { get; }
    public ICommand SendCommand { get; }
    public ICommand VoiceCommand { get; }
    public ICommand InterruptVoiceCommand { get; }
    public ICommand StopVoiceCommand { get; }
    public ICommand ApproveCommand { get; }
    public ICommand RejectCommand { get; }
    public string Status { get => _status; private set => Set(ref _status, value); }
    public string Notice
    {
        get => _notice;
        private set
        {
            if (!Set(ref _notice, value)) return;
            Notify(nameof(HasNotice));
            Notify(nameof(IsConversationEmpty));
        }
    }
    public bool HasNotice => !string.IsNullOrWhiteSpace(Notice);
    public string VoiceCaption
    {
        get => IsAssistantThinking ? "Working on your answer" : _voiceCaption;
        private set
        {
            if (Set(ref _voiceCaption, value)) Notify(nameof(VoiceCaption));
        }
    }
    public string VoicePhase
    {
        get => _voicePhase;
        private set
        {
            if (!Set(ref _voicePhase, value)) return;
            Notify(nameof(AssistantTitle));
            Notify(nameof(IsAssistantThinking));
            NotifyVoiceState();
        }
    }
    public string PartialTranscript
    {
        get => _partialTranscript;
        private set
        {
            if (!Set(ref _partialTranscript, value)) return;
            Notify(nameof(HasPartialTranscript));
            Notify(nameof(IsConversationEmpty));
        }
    }
    public bool HasPartialTranscript => !string.IsNullOrWhiteSpace(PartialTranscript);
    public double VoiceLevel
    {
        get => _voiceLevel;
        private set
        {
            if (!Set(ref _voiceLevel, Math.Clamp(value, 0, 1))) return;
            Notify(nameof(VoiceOrbScale));
        }
    }
    public double VoiceOrbScale => 1 + VoiceLevel * 0.08;
    public bool IsVoiceActive => _voiceActive;
    public bool VoiceEnabled => _voiceEnabled;
    public bool MicrophoneAllowed => _micAllowed;
    public bool MutedFeedback => _muted;
    public bool IsMuted => _muted || !_micAllowed;
    public bool IsVoiceListening => _voiceActive && VoicePhase == "listening";
    public bool IsVoiceSpeaking => _voiceActive && VoicePhase == "speaking";
    public bool IsVoiceTranscribing => _voiceActive && VoicePhase == "transcribing";
    public bool IsVoiceThinking => _voiceActive && (VoicePhase == "thinking" || VoicePhase == "transcribing");
    public bool IsVoicePaused => _voiceActive && VoicePhase == "interrupted";
    public string AssistantTitle => IsAssistantThinking && !_voiceActive ? "Thinking"
        : !_voiceActive && IsMuted ? "Muted"
        : !_voiceActive ? "SORA"
        : VoicePhase switch
        {
            "listening" => "Listening",
            "transcribing" => "Transcribing",
            "thinking" => "Thinking",
            "speaking" => "Speaking",
            "interrupted" => "Interrupted",
            "error" => "Voice unavailable",
            _ => "Listening"
        };
    public string VoiceControlGlyph => !_voiceActive || VoicePhase == "speaking" ? "●" : "■";
    public string VoiceControlLabel => !_voiceActive
        ? (_muted || !_micAllowed ? "Start voice after microphone is permitted" : "Start voice conversation")
        : VoicePhase == "speaking" ? "Interrupt SORA speech" : "Mute microphone and stop listening";
    public string MutedCaption => !_micAllowed
        ? "Microphone permission is off · enable it in the SORA tray"
        : "Microphone off · nothing is being recorded";
    public bool MicSilent => _silence.IsSilent;
    public string MicSilenceHint => "No audio is reaching SORA from this microphone. Check the Windows microphone mute, the laptop mic-mute key, or the selected input device.";
    public string VoiceStatusLine => _voiceActive ? VoicePhase switch
        {
            "listening" => MicSilent ? "No audio — check microphone mute" : "Listening on this device",
            "transcribing" => "Turning your speech into text",
            "thinking" => "Thinking about your request",
            "speaking" => "SORA is answering out loud",
            "interrupted" => "Speech interrupted · microphone still on",
            _ => VoiceCaption
        } : IsMuted ? "Microphone off" : "Voice ready";
    public bool IsThinking => _pendingTurn is not null;
    public bool IsAssistantThinking => IsThinking || VoicePhase == "thinking";
    public string LatestAnswer => _latestAnswer;
    public string AnswerPreview => _latestAnswer.Length <= 220
        ? _latestAnswer
        : $"{_latestAnswer[..217].TrimEnd()}…";
    public bool HasCurrentAnswer => !IsThinking && Approval is null && !string.IsNullOrWhiteSpace(_latestAnswer);
    public bool HasMessages => Messages.Any(item => !string.IsNullOrWhiteSpace(item.Content));
    public bool IsConversationEmpty => !HasMessages && !IsAssistantThinking && !HasPartialTranscript &&
        Approval is null && !HasNotice;
    public int MaxChars { get => _maxChars; private set => Set(ref _maxChars, value); }
    public string VoiceLabel => _voiceActive ? "Stop voice" : "Start voice";
    public bool Ready => _ready;
    public bool HasApproval => Approval is not null;
    public ConversationApproval? Approval
    {
        get => _approval;
        private set
        {
            if (!Set(ref _approval, value)) return;
            Notify(nameof(HasApproval));
            Notify(nameof(HasCurrentAnswer));
            Notify(nameof(IsConversationEmpty));
        }
    }
    public ConversationProfile? Profile
    {
        get => _profile;
        set
        {
            if (!Set(ref _profile, value)) return;
            Notify(nameof(VoiceCaption));
            CommandManager.InvalidateRequerySuggested();
        }
    }
    public string Draft { get => _draft; set => Set(ref _draft, value); }
    private bool CanSend => _ready && !_working && _pendingTurn is null &&
        !string.IsNullOrWhiteSpace(Draft) && Draft.Length <= MaxChars;

    internal async Task OpenAsync()
    {
        _isOpen = true;
        if (!_ready) await InitializeAsync();
        if (!_ready) return;
        if (!_suspended) _refresh.Start();
        await RefreshConversationAsync();
    }

    internal async Task InitializeAsync()
    {
        if (_ready || _working) return;
        await WorkAsync(ConnectCoreAsync);
    }

    internal void Collapse()
    {
        _isOpen = false;
        // Keep one lightweight conversation refresh while a voice session is
        // live so completed spoken answers stay synchronized with shared history.
        if (!_voiceActive) _refresh.Stop();
    }

    internal Task StartVoiceOnlyAsync() => WorkAsync(async () =>
    {
        if (!_ready) await ConnectCoreAsync();
        await StartVoiceCoreAsync();
    });

    internal Task UseActiveVoiceAsync() => WorkAsync(async () =>
    {
        if (_ownedVoiceSession is not { } sessionId) return;
        switch (VoicePhase)
        {
            case "speaking":
                await InterruptVoiceCoreAsync();
                break;
            case "thinking":
            case "transcribing":
                var result = await Post<JsonElement>("/voice/processing/cancel", new { session_id = sessionId });
                VoiceCaption = result.GetProperty("requested").GetBoolean()
                    ? "Cancellation requested" : "No operation can be cancelled";
                break;
            default:
                ApplyVoice(await Post<VoiceSnapshot>("/voice/capture/finish", new { session_id = sessionId }));
                if (!_voiceActive && !_isOpen) _refresh.Stop();
                break;
        }
    });

    internal async Task StopOwnedVoiceAsync()
    {
        if (_ownedVoiceSession is null) return;
        var voice = await Get<VoiceSnapshot>("/voice/status");
        if (voice.Session.Id == _ownedVoiceSession)
            ApplyVoice(await Post<VoiceSnapshot>("/voice/session/stop", null));
        else
            ApplyVoice(voice);
        _ownedVoiceSession = null;
        StopFastVoiceRefresh();
    }

    /// <summary>Stops all background polling and audio-driven rendering while Core is asleep or Gaming Mode is active.</summary>
    internal void Suspend()
    {
        _suspended = true;
        _refresh.Stop();
        _voiceRefresh.Stop();
        VoiceLevel = 0;
        Waveform.Reset();
        if (MicSilent)
        {
            _silence.Reset();
            NotifyVoiceState();
        }
    }

    internal void Resume()
    {
        if (!_suspended) return;
        _suspended = false;
        if (_ready && (_isOpen || _voiceActive)) _refresh.Start();
        if (_ready && _voiceActive) _voiceRefresh.Start();
    }

    internal void ClearNotice() => Notice = "";

    private async Task ConnectCoreAsync()
    {
        Status = "Connecting to local Core…";
        var setup = await Get<CoreSetup>("/system/info");
        MaxChars = setup.MaxUserMessageChars;
        _voiceEnabled = setup.VoiceEnabled;
        var list = await Get<CoreSessionInfo[]>("/conversations");
        _conversationId = (list.FirstOrDefault(item => item.Title == SessionTitle)
            ?? await Post<CoreSessionInfo>("/conversations", new { title = SessionTitle })).Id;
        await ReadConversationAsync();
        if (_voiceEnabled)
        {
            var voice = await Get<VoiceSnapshot>("/voice/status");
            await ReadMicrophoneAsync();
            foreach (var profile in await Get<ConversationProfile[]>("/voice/profiles"))
                if (profile.Valid) Profiles.Add(profile);
            Profile = Profiles.FirstOrDefault(item => item.Id == voice.ActiveProfileId)
                ?? Profiles.FirstOrDefault();
            ApplyVoice(voice);
        }
        else VoiceCaption = "Voice is disabled in Core settings.";
        _ready = true;
        Notify(nameof(Ready));
        Status = "Local Core connected";
        // Polling starts only when chat is visible or a voice session is live.
        if (_isOpen && !_suspended) _refresh.Start();
        VoiceChanged?.Invoke();
    }

    private async Task SendAsync()
    {
        if (!CanSend) return;
        string text = Draft.Trim();
        if (_requestText != text)
        {
            _requestText = text;
            _requestId = Guid.NewGuid().ToString("N");
        }
        await WorkAsync(async () =>
        {
            var accepted = await Post<AcceptedMessage>(ConversationPath + "/messages",
                new { content = text, client_message_id = _requestId });
            SetPendingTurn(accepted.TurnId);
            if (Draft.Trim() == text) Draft = "";
            _requestText = _requestId = null;
            Status = "Thinking…";
            await ReadConversationAsync();
        });
    }

    private async Task VoiceControlAsync()
    {
        if (!_ready) await InitializeAsync();
        if (!_ready) return;
        if (!_voiceActive)
        {
            await WorkAsync(StartVoiceCoreAsync);
            return;
        }
        await UseActiveVoiceAsync();
    }

    private Task InterruptVoiceAsync() => WorkAsync(InterruptVoiceCoreAsync);

    private async Task InterruptVoiceCoreAsync()
    {
        if (await Post<JsonElement>("/voice/interrupt", null) is { } result &&
            result.TryGetProperty("interrupted", out var interrupted) && !interrupted.GetBoolean())
        {
            VoiceCaption = "Nothing is playing right now";
            return;
        }
        ApplyVoice(await Get<VoiceSnapshot>("/voice/status"));
    }

    private Task StopVoiceAsync(bool mutedFeedback) => WorkAsync(() => StopVoiceCoreAsync(mutedFeedback));

    private async Task StopVoiceCoreAsync(bool mutedFeedback)
    {
        await StopOwnedVoiceAsync();
        if (mutedFeedback) SetMuted(true);
    }

    private async Task StartVoiceCoreAsync()
    {
        SetMuted(false);
        var current = await Get<VoiceSnapshot>("/voice/status");
        if (current.Session.Active && current.Session.ConversationId != _conversationId)
            throw new InvalidOperationException("Voice is already active in another conversation. Stop it there first.");
        if (current.Session.Active && current.Session.Id != _ownedVoiceSession)
            throw new InvalidOperationException("Voice is already active in another window. Stop it there first.");
        if (!_micAllowed)
            throw new InvalidOperationException("Microphone permission is off. Enable it from the SORA tray first.");
        if (Profile is null)
            throw new InvalidOperationException("No valid local voice profile is available for spoken replies.");
        if (current.ActiveProfileId != Profile.Id)
        {
            await Post<JsonElement>($"/voice/profiles/{Uri.EscapeDataString(Profile.Id)}/activate", null);
            current = await Get<VoiceSnapshot>("/voice/status");
        }
        VoiceCaption = "Starting the local Voice Worker…";
        VoiceChanged?.Invoke();
        var started = await Post<VoiceSnapshot>("/voice/session/start", new { conversation_id = _conversationId });
        if (started.Session.Active && started.Session.ConversationId == _conversationId)
            _ownedVoiceSession = started.Session.Id;
        ApplyVoice(started);
        if (_ownedVoiceSession is null)
            throw new InvalidOperationException("The local Voice Worker did not keep the microphone session open.");
        if (!_suspended)
        {
            _refresh.Start();
            _voiceRefresh.Start();
        }
    }

    private async Task RefreshConversationAsync()
    {
        if (!_ready || _working || _refreshing || _suspended) return;
        _refreshing = true;
        try
        {
            await ReadConversationAsync();
            await ReadMicrophoneAsync();
        }
        catch (Exception error) when (IsCoreError(error))
        {
            if (!_lifetime.IsCancellationRequested)
            {
                Notice = error.Message;
                if (error is HttpRequestException)
                {
                    _ready = false;
                    _refresh.Stop();
                    StopFastVoiceRefresh();
                    Profile = null;
                    Notify(nameof(Ready));
                    Status = "Core unavailable";
                    VoiceChanged?.Invoke();
                }
            }
        }
        finally { _refreshing = false; }
    }

    private async Task RefreshVoiceAsync()
    {
        if (!_ready || _working || _voiceRefreshing || !_voiceActive || _suspended) return;
        _voiceRefreshing = true;
        try
        {
            var voice = await Get<VoiceSnapshot>("/voice/status");
            if (!voice.Session.Active && _ownedVoiceSession is not null)
            {
                // The session was stopped outside this shell (for example,
                // microphone permission was revoked from the tray).
                _ownedVoiceSession = null;
                if (voice.LastError is not null) Notice = voice.LastError.Message;
            }
            ApplyVoice(voice);
        }
        catch (Exception error) when (IsCoreError(error))
        {
            if (!_lifetime.IsCancellationRequested) Notice = error.Message;
        }
        finally { _voiceRefreshing = false; }
    }

    private async Task DecideAsync(string decision) => await WorkAsync(async () =>
    {
        if (Approval is not { } approval) return;
        if (decision == "approved" && (!approval.CanReview || approval.ExpiresAt <= DateTimeOffset.UtcNow)) return;
        await Post<JsonElement>($"/approvals/{Uri.EscapeDataString(approval.Id)}/decision", new { decision });
        Approval = null;
        await ReadConversationAsync();
    });

    private async Task ReadConversationAsync()
    {
        var detail = await Get<CoreConversation>(ConversationPath);
        SyncMessages(detail.Messages.TakeLast(50).ToArray());
        var latestAnswer = detail.Messages.LastOrDefault(item => item.Role == "assistant")?.Content ?? "";
        if (Set(ref _latestAnswer, latestAnswer))
        {
            Notify(nameof(LatestAnswer));
            Notify(nameof(AnswerPreview));
            Notify(nameof(HasCurrentAnswer));
        }
        if (_pendingTurn is not null && detail.Messages.Any(item => item.TurnId == _pendingTurn && item.Role == "assistant"))
        {
            SetPendingTurn(null);
            Status = "Local Core connected";
            Notify(nameof(Ready));
        }
        Approval = (await Get<ConversationApproval[]>(
            $"/approvals?status=pending&limit=1&conversation_id={Uri.EscapeDataString(_conversationId!)}"))
            .FirstOrDefault();
    }

    /// <summary>
    /// Diffs the shared history in place. Avoids Clear()/Add() churn, which both
    /// resets scrolling and can leave orphaned ListBoxItem visuals in WPF.
    /// </summary>
    private void SyncMessages(IReadOnlyList<ConversationMessage> incoming)
    {
        for (int i = Messages.Count - 1; i >= 0; i--)
        {
            if (!incoming.Any(item => item.Id == Messages[i].Id))
                Messages.RemoveAt(i);
        }

        for (int i = 0; i < incoming.Count; i++)
        {
            var wanted = incoming[i];
            int existing = -1;
            for (int j = i; j < Messages.Count; j++)
            {
                if (Messages[j].Id != wanted.Id) continue;
                existing = j;
                break;
            }
            if (existing < 0)
            {
                Messages.Insert(Math.Min(i, Messages.Count), wanted);
                continue;
            }
            if (existing != i) Messages.Move(existing, i);
            var previous = Messages[i];
            if (previous with { Delivery = null } != wanted with { Delivery = null }
                || previous.Delivery?.TaskId != wanted.Delivery?.TaskId
                || previous.MemorySourceCaption != wanted.MemorySourceCaption)
                Messages[i] = wanted;
        }
    }

    private async Task ReadMicrophoneAsync()
    {
        bool allowed = (await Get<MicrophonePreference>("/voice/microphone")).Allowed;
        if (_micAllowed == allowed) return;
        _micAllowed = allowed;
        if (!allowed)
        {
            _ownedVoiceSession = null;
            StopFastVoiceRefresh();
        }
        NotifyVoiceState();
        VoiceChanged?.Invoke();
    }

    private void ApplyVoice(VoiceSnapshot voice)
    {
        bool active = voice.Session.Active && voice.Session.Id == _ownedVoiceSession && _ownedVoiceSession is not null;
        if (!voice.Session.Active) _ownedVoiceSession = null;
        bool activeChanged = _voiceActive != active;
        _voiceActive = active;
        if (active && voice.LastError is null) Notice = "";
        string phase = active ? NormalizePhase(voice.State) : _muted ? "muted" : "idle";
        VoicePhase = phase;
        PartialTranscript = active ? (voice.PartialTranscript ?? "").Trim() : "";
        VoiceLevel = active ? Math.Clamp(voice.AudioLevel?.Level ?? 0, 0, 1) : 0;
        if (active) Waveform.SetAmplitude(VoiceLevel);
        else Waveform.Reset();
        bool wasSilent = MicSilent;
        _silence.Update(active && phase == "listening", !string.IsNullOrWhiteSpace(voice.PartialTranscript),
            VoiceLevel, DateTime.UtcNow);
        if (wasSilent != MicSilent)
        {
            Notify(nameof(MicSilent));
            Notify(nameof(VoiceStatusLine));
            Notify(nameof(VoiceCaption));
        }
        VoiceCaption = !_micAllowed ? "Microphone permission is off. Enable it in the SORA tray."
            : active && voice.LastError is not null ? voice.LastError.Message
            : voice.LastError is not null && activeChanged && !active ? voice.LastError.Message
            : !active && voice.Session.Active ? "Voice is already active in another SORA session"
            : active ? voice.State switch
            {
                "listening" => string.IsNullOrWhiteSpace(voice.PartialTranscript)
                    ? (MicSilent ? MicSilenceHint : "Listening on this device · replies will be spoken")
                    : voice.PartialTranscript,
                "speaking" => "SORA is answering out loud",
                "transcribing" => "Turning your speech into text",
                "thinking" => "Preparing your spoken reply",
                "interrupted" => "Speech interrupted · microphone still listening",
                _ => $"Voice assistant · {voice.State}"
            }
            : _muted ? "Microphone off · nothing is being recorded"
            : Profile is null ? "No valid voice profile · spoken replies are unavailable"
            : $"Voice off · {Profile.Name} will answer aloud when you start";
        if (activeChanged) Notify(nameof(VoiceLabel));
        NotifyVoiceState();
        if (!active) StopFastVoiceRefresh();
        VoiceChanged?.Invoke();
    }

    private static string NormalizePhase(string? state) => state switch
    {
        "listening" or "transcribing" or "thinking" or "speaking" or "interrupted" or "error" => state,
        _ => "listening"
    };

    private void StopFastVoiceRefresh()
    {
        _voiceRefresh.Stop();
        if (!_isOpen && !_voiceActive && !_suspended) _refresh.Stop();
    }

    /// <summary>
    /// Core has no live worker-mute command; ending the owned session is the
    /// supported way to stop capture. The Muted presentation stays visible until
    /// a new voice session starts so the microphone state is never ambiguous.
    /// </summary>
    private void SetMuted(bool value)
    {
        if (_muted == value) return;
        _muted = value;
        if (!_voiceActive) VoicePhase = value ? "muted" : "idle";
        NotifyVoiceState();
        VoiceChanged?.Invoke();
        if (value)
        {
            _muteRetractTimer.Stop();
            _muteRetractTimer.Start();
        }
        else
        {
            _muteRetractTimer.Stop();
        }
    }

    private void OnConversationContentChanged()
    {
        Notify(nameof(HasMessages));
        Notify(nameof(IsConversationEmpty));
    }

    private void NotifyVoiceState()
    {
        Notify(nameof(IsVoiceActive));
        Notify(nameof(VoiceEnabled));
        Notify(nameof(MicrophoneAllowed));
        Notify(nameof(MutedFeedback));
        Notify(nameof(IsMuted));
        Notify(nameof(IsVoiceListening));
        Notify(nameof(IsVoiceSpeaking));
        Notify(nameof(IsVoiceTranscribing));
        Notify(nameof(IsVoiceThinking));
        Notify(nameof(IsVoicePaused));
        Notify(nameof(AssistantTitle));
        Notify(nameof(VoiceControlGlyph));
        Notify(nameof(VoiceControlLabel));
        Notify(nameof(MutedCaption));
        Notify(nameof(VoiceStatusLine));
        Notify(nameof(VoiceCaption));
        Notify(nameof(VoiceLabel));
        Notify(nameof(IsConversationEmpty));
    }

    internal string? ConversationId => _conversationId;
    private string ConversationPath => $"/conversations/{Uri.EscapeDataString(_conversationId!)}";
    private Task<T> Get<T>(string path) => _core.RequestAsync<T>(HttpMethod.Get, path, null, _lifetime.Token);
    private Task<T> Post<T>(string path, object? body) => _core.RequestAsync<T>(HttpMethod.Post, path, body, _lifetime.Token);

    private void SetPendingTurn(string? turnId)
    {
        if (_pendingTurn == turnId) return;
        _pendingTurn = turnId;
        Notify(nameof(IsThinking));
        Notify(nameof(IsAssistantThinking));
        Notify(nameof(AssistantTitle));
        Notify(nameof(VoiceCaption));
        Notify(nameof(VoiceStatusLine));
        Notify(nameof(HasCurrentAnswer));
        Notify(nameof(IsConversationEmpty));
    }

    private async Task WorkAsync(Func<Task> operation)
    {
        if (_working || _lifetime.IsCancellationRequested) return;
        _working = true;
        Notify(nameof(Ready));
        Interacted?.Invoke();
        Notice = "";
        try { await operation(); }
        catch (Exception error) when (IsCoreError(error))
        {
            if (!_lifetime.IsCancellationRequested)
            {
                Notice = error.Message;
                VoiceChanged?.Invoke();
            }
        }
        finally
        {
            _working = false;
            Notify(nameof(Ready));
        }
    }

    private static bool IsCoreError(Exception error) =>
        error is HttpRequestException or OperationCanceledException or JsonException or InvalidOperationException;

    private bool Set<T>(ref T field, T value, [CallerMemberName] string? name = null)
    {
        if (EqualityComparer<T>.Default.Equals(field, value)) return false;
        field = value;
        Notify(name);
        return true;
    }

    private void Notify(string? name)
    {
        PropertyChanged?.Invoke(this, new PropertyChangedEventArgs(name));
        CommandManager.InvalidateRequerySuggested();
    }

    public void Dispose()
    {
        _refresh.Stop();
        _voiceRefresh.Stop();
        _lifetime.Cancel();
        _lifetime.Dispose();
    }
}

internal sealed class ChatCommand(Func<Task> run, Func<bool> canRun) : ICommand
{
    public bool CanExecute(object? parameter) => canRun();
    public async void Execute(object? parameter) { if (canRun()) await run(); }
    public event EventHandler? CanExecuteChanged
    {
        add => CommandManager.RequerySuggested += value;
        remove => CommandManager.RequerySuggested -= value;
    }
}
