using System.ComponentModel;
using System.Runtime.CompilerServices;
using Sora.Desktop.Models;

namespace Sora.Desktop.Services;

/// <summary>
/// User-facing conversational states. These are intentionally separate from
/// Core's execution state: a task can keep running while the island is muted,
/// resting, or hidden during Gaming Mode.
/// </summary>
public enum ConversationState
{
    DeepSleep,
    Resting,
    Ready,
    Listening,
    Transcribing,
    Thinking,
    Speaking,
    Executing,
    Interrupted,
    Muted,
    ChatExpanded,
    PerformanceMode,
    Error
}

/// <summary>
/// Single place that combines environmental presence, chat presentation, and
/// real Core voice facts. Keeping this mapping out of templates prevents the UI
/// from claiming listening/speaking when the microphone session is not active.
/// </summary>
internal sealed class ConversationStateManager : INotifyPropertyChanged
{
    private IslandState _ambient = IslandState.Idle;
    private bool _chatExpanded;
    private bool _voiceActive;
    private bool _microphoneAllowed = true;
    private bool _muted;
    private bool _connected;
    private bool _voiceEnabled = true;
    private bool _executing;
    private bool _voiceError;
    private bool _transientError;
    private PowerMode _power = PowerMode.Normal;
    private string _voicePhase = "idle";
    private int _batchDepth;
    private bool _batchDirty;

    public event PropertyChangedEventHandler? PropertyChanged;
    public event Action? Changed;

    public ConversationState State { get; private set; } = ConversationState.Resting;
    public IslandState IslandState { get; private set; } = IslandState.Idle;
    public bool ShowsVoiceCapsule => State is ConversationState.Listening or ConversationState.Transcribing
        or ConversationState.Thinking or ConversationState.Speaking or ConversationState.Interrupted
        or ConversationState.Muted or ConversationState.Error;
    public bool IsExecuting => _executing;
    public bool IsMuted => _muted || !_microphoneAllowed;
    public PowerMode Power => _power;

    /// <summary>Applies related inputs atomically so the window never animates through a transient state.</summary>
    public void Batch(Action changes)
    {
        _batchDepth++;
        try { changes(); }
        finally
        {
            _batchDepth--;
            if (_batchDepth == 0 && _batchDirty)
            {
                _batchDirty = false;
                Recalculate();
            }
        }
    }

    public void SetAmbient(IslandState ambient)
    {
        if (_ambient == ambient) return;
        _ambient = ambient;
        Recalculate();
    }

    public void SetChatExpanded(bool expanded)
    {
        if (_chatExpanded == expanded) return;
        _chatExpanded = expanded;
        Recalculate();
    }

    public void SetConnected(bool connected, bool voiceEnabled = true)
    {
        if (_connected == connected && _voiceEnabled == voiceEnabled) return;
        _connected = connected;
        _voiceEnabled = voiceEnabled;
        Recalculate();
    }

    public void SetPower(PowerMode power)
    {
        if (_power == power) return;
        _power = power;
        Recalculate();
    }

    public void SetExecuting(bool executing)
    {
        if (_executing == executing) return;
        _executing = executing;
        Recalculate();
    }

    public void SyncVoice(bool active, string phase, bool microphoneAllowed, bool muted, bool voiceError)
    {
        active = active && microphoneAllowed;
        phase = string.IsNullOrWhiteSpace(phase) ? "idle" : phase;
        if (_voiceActive == active && _voicePhase == phase && _microphoneAllowed == microphoneAllowed &&
            _muted == muted && _voiceError == voiceError)
            return;
        _voiceActive = active;
        _voicePhase = phase;
        _microphoneAllowed = microphoneAllowed;
        _muted = muted;
        _voiceError = voiceError;
        Recalculate();
    }

    public void SetTransientError(bool visible)
    {
        if (_transientError == visible) return;
        _transientError = visible;
        Recalculate();
    }

    private void Recalculate()
    {
        if (_batchDepth > 0)
        {
            _batchDirty = true;
            return;
        }
        var state = ResolveConversationState();
        var island = ResolveIslandState(state);
        if (state == State && island == IslandState) return;
        State = state;
        IslandState = island;
        OnPropertyChanged(nameof(State));
        OnPropertyChanged(nameof(IslandState));
        OnPropertyChanged(nameof(ShowsVoiceCapsule));
        OnPropertyChanged(nameof(IsExecuting));
        OnPropertyChanged(nameof(IsMuted));
        Changed?.Invoke();
    }

    private ConversationState ResolveConversationState()
    {
        if (_power == PowerMode.Gaming || _ambient == IslandState.Hidden)
            return ConversationState.PerformanceMode;
        if (_power == PowerMode.DeepSleep)
            return ConversationState.DeepSleep;
        if (_chatExpanded)
            return ConversationState.ChatExpanded;
        if (_voiceActive && _voiceEnabled)
        {
            return _voicePhase switch
            {
                "transcribing" => ConversationState.Transcribing,
                "thinking" => ConversationState.Thinking,
                "speaking" => ConversationState.Speaking,
                "interrupted" => ConversationState.Interrupted,
                "error" => ConversationState.Error,
                _ => ConversationState.Listening
            };
        }
        if (_muted || !_microphoneAllowed)
            return ConversationState.Muted;
        if (_voiceError || _transientError)
            return ConversationState.Error;
        if (_executing)
            return ConversationState.Executing;
        if (_ambient is IslandState.CeilingRest or IslandState.CeilingHover or IslandState.Hidden)
            return _ambient == IslandState.Hidden ? ConversationState.PerformanceMode : ConversationState.Resting;
        return _connected ? ConversationState.Ready : ConversationState.Resting;
    }

    private IslandState ResolveIslandState(ConversationState state)
    {
        if (state == ConversationState.PerformanceMode)
            return IslandState.Hidden;
        if (state == ConversationState.DeepSleep)
            return IslandState.CeilingRest;
        if (state == ConversationState.ChatExpanded)
            return IslandState.Conversation;
        if (state is ConversationState.Listening or ConversationState.Transcribing or ConversationState.Thinking
            or ConversationState.Speaking or ConversationState.Interrupted or ConversationState.Muted
            or ConversationState.Error)
        {
            if (_voiceActive && _voiceEnabled)
            {
                return _voicePhase switch
                {
                    "transcribing" => IslandState.Transcribing,
                    "thinking" => IslandState.Thinking,
                    "speaking" => IslandState.Speaking,
                    "interrupted" => IslandState.Interrupted,
                    "error" => IslandState.Error,
                    _ => IslandState.Listening
                };
            }
            if (state == ConversationState.Muted) return IslandState.Muted;
            if (state == ConversationState.Error) return IslandState.Error;
        }
        return _ambient;
    }

    private void OnPropertyChanged([CallerMemberName] string? name = null) =>
        PropertyChanged?.Invoke(this, new PropertyChangedEventArgs(name));
}
