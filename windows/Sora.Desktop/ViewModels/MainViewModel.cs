using System.ComponentModel;
using System.Runtime.CompilerServices;
using System.Windows.Input;
using Sora.Desktop.Models;

namespace Sora.Desktop.ViewModels;

public sealed class MainViewModel : INotifyPropertyChanged
{
    private IslandState _state = IslandState.Idle;
    private string _message = "Ready";
    private double _audioLevelWidth;
    private double _progressWidth;
    private double _coreOpacity = 0.85;

    public event PropertyChangedEventHandler? PropertyChanged;

    public IslandState State
    {
        get => _state;
        private set
        {
            if (_state == value)
                return;

            _state = value;
            CoreOpacity = value == IslandState.Idle ? 0.82 : 1;
            OnPropertyChanged();
            OnPropertyChanged(nameof(IsExpanded));
        }
    }

    public bool IsExpanded => State == IslandState.Conversation;
    public ConversationViewModel? Conversation { get; internal set; }
    public string Message { get => _message; private set => Set(ref _message, value); }
    public double AudioLevelWidth { get => _audioLevelWidth; private set => Set(ref _audioLevelWidth, value); }
    public double ProgressWidth { get => _progressWidth; private set => Set(ref _progressWidth, value); }
    public double CoreOpacity { get => _coreOpacity; private set => Set(ref _coreOpacity, value); }
    public ICommand ToggleConversationCommand { get; }
    public ICommand CollapseConversationCommand { get; }
    public ICommand ToggleExpandedCommand => ToggleConversationCommand;

    public MainViewModel()
    {
        ToggleConversationCommand = new RelayCommand(ToggleConversation);
        CollapseConversationCommand = new RelayCommand(() => SetState(IslandState.Idle));
    }

    public void SetState(IslandState state, string? message = null)
    {
        State = state;
        if (message is not null)
            Message = message;
    }

    public void SetAudioLevel(double normalizedLevel) =>
        AudioLevelWidth = Math.Clamp(normalizedLevel, 0, 1) * 282;

    public void SetProgress(double normalizedProgress) =>
        ProgressWidth = Math.Clamp(normalizedProgress, 0, 1) * 256;

    private void ToggleConversation() =>
        State = State == IslandState.Conversation ? IslandState.Idle : IslandState.Conversation;

    private bool Set<T>(ref T field, T value, [CallerMemberName] string? propertyName = null)
    {
        if (EqualityComparer<T>.Default.Equals(field, value))
            return false;
        field = value;
        OnPropertyChanged(propertyName);
        return true;
    }

    private void OnPropertyChanged([CallerMemberName] string? propertyName = null) =>
        PropertyChanged?.Invoke(this, new PropertyChangedEventArgs(propertyName));
}

internal sealed class RelayCommand(Action execute) : ICommand
{
    public event EventHandler? CanExecuteChanged { add { } remove { } }
    public bool CanExecute(object? parameter) => true;
    public void Execute(object? parameter) => execute();
}
