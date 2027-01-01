using System.ComponentModel;
using System.Runtime.InteropServices;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Interop;
using System.Windows.Media;
using System.Windows.Media.Animation;
using System.Windows.Threading;
using Sora.Desktop.Models;
using Sora.Desktop.Services;
using Sora.Desktop.ViewModels;
using Sora.Desktop.Views;
using Forms = System.Windows.Forms;

namespace Sora.Desktop;

public partial class MainWindow : Window
{
    private const int HotkeyId = 0x534F;
    private const int WmHotkey = 0x0312;
    private const int WmNcHitTest = 0x0084;
    private const uint ModControl = 0x0002;
    private const uint ModShift = 0x0004;
    private const uint ModAlt = 0x0001;
    private const uint VkSpace = 0x20;
    private HwndSource? _source;
    private nint _monitor;
    private readonly AdaptivePresence _presence;
    private readonly CorePowerClient _corePower = new();
    private readonly ConversationStateManager _state = new();
    private readonly DispatcherTimer _transientTimer;
    private Forms.NotifyIcon? _tray;
    private Forms.ToolStripMenuItem? _status;
    private MemoryWindow? _memoryWindow;
    private TaskWindow? _taskWindow;
    private WorkflowWindow? _workflowWindow;
    private VoiceWindow? _voiceWindow;
    private System.Drawing.Icon? _trayIcon;
    private string _shortcut = "Shortcut unavailable; use the tray";
    private string? _transientMessage;
    private Geometry? _hitGeometry;
    private bool _voiceInteraction;
    private bool _voiceActivating;
    private string? _reviewApprovalId;
    private IslandState _ambientState = IslandState.Idle;
    private DateTime _lastVoiceKeepAlive = DateTime.MinValue;

    private MainViewModel ViewModel => (MainViewModel)DataContext;

    public MainWindow()
    {
        InitializeComponent();
        _transientTimer = new DispatcherTimer { Interval = TimeSpan.FromSeconds(3.5) };
        _transientTimer.Tick += (_, _) =>
        {
            _transientTimer.Stop();
            _transientMessage = null;
            ViewModel.Conversation?.ClearNotice();
            _state.SetTransientError(false);
        };
        var conversation = new ConversationViewModel(_corePower);
        DataContext = new MainViewModel { Conversation = conversation };
        _state.Changed += ConversationState_Changed;
        conversation.PropertyChanged += Conversation_PropertyChanged;
        conversation.VoiceChanged += Conversation_VoiceChanged;
        _presence = new AdaptivePresence(Dispatcher, ApplyAmbientState, () => ViewModel.State,
            () => Native.Bounds(_monitor));
        _presence.PowerChanged += async mode =>
        {
            _state.SetPower(mode);
            if (mode is PowerMode.DeepSleep or PowerMode.Gaming)
            {
                _transientTimer.Stop();
                _transientMessage = null;
                _state.SetTransientError(false);
                // Deep Sleep and Gaming suppress decorative, polling, and audio-rendering work.
                conversation.Suspend();
                await StopConversationVoiceAsync();
            }
            else conversation.Resume();
            string result = await _corePower.ApplyAsync(mode, detail =>
            {
                if (_status is not null) _status.Text = $"{mode} — {detail}";
            });
            if (_status is not null && _presence.Power == mode)
                _status.Text = $"{mode} — {result}";
        };
        conversation.Interacted += () => _presence.RecordInteraction(wake: true);
        Closing += Window_Closing;
        ViewModel.PropertyChanged += ViewModel_PropertyChanged;
        RefreshStateTemplate();
    }

    private void Window_Loaded(object sender, RoutedEventArgs e)
    {
        if (_tray is not null)
            return;
        SetupTray();
        CenterAtTop();
        _presence.Start();
        // Connect at startup so the resting voice control works immediately and
        // the real microphone permission state is known before first use.
        _ = Dispatcher.InvokeAsync(async () => await ViewModel.Conversation!.InitializeAsync());
        if (Environment.GetCommandLineArgs().Contains("--conversation", StringComparer.Ordinal))
            _ = Dispatcher.InvokeAsync(() => Wake(openConversation: true));
    }

    private void Window_SourceInitialized(object? sender, EventArgs e)
    {
        var handle = new WindowInteropHelper(this).Handle;
        _source = HwndSource.FromHwnd(handle);
        _source?.AddHook(WindowProc);
        _ = WTSRegisterSessionNotification(handle, 0);
        _monitor = Native.MonitorFromWindow(handle, 1);
        if (RegisterHotKey(handle, HotkeyId, ModControl | ModAlt | 0x4000, VkSpace))
            _shortcut = "Ctrl+Alt+Space";
        else if (RegisterHotKey(handle, HotkeyId, ModControl | ModShift | 0x4000, VkSpace))
            _shortcut = "Ctrl+Shift+Space";
    }

    private void Window_Closed(object? sender, EventArgs e)
    {
        var handle = new WindowInteropHelper(this).Handle;
        _ = UnregisterHotKey(handle, HotkeyId);
        _ = WTSUnRegisterSessionNotification(handle);
        _source?.RemoveHook(WindowProc);
        ViewModel.PropertyChanged -= ViewModel_PropertyChanged;
        if (ViewModel.Conversation is { } conversation)
        {
            conversation.PropertyChanged -= Conversation_PropertyChanged;
            conversation.VoiceChanged -= Conversation_VoiceChanged;
        }
        _state.Changed -= ConversationState_Changed;
        _transientTimer.Stop();
        _presence.Dispose();
        _memoryWindow?.Close();
        _taskWindow?.Close();
        _workflowWindow?.Close();
        ViewModel.Conversation?.Dispose();
        _corePower.Dispose();
        if (_tray is not null)
        {
            _tray.Visible = false;
            _tray.ContextMenuStrip?.Dispose();
            _tray.Dispose();
        }
        _trayIcon?.Dispose();
    }

    private bool _closing;
    private bool _canClose;
    private async void Window_Closing(object? sender, CancelEventArgs e)
    {
        if (_canClose) return;
        e.Cancel = true;
        if (_closing) return;
        _closing = true;
        Hide();
        _presence.Dispose();
        try
        {
            await StopConversationVoiceAsync().WaitAsync(TimeSpan.FromSeconds(4));
            await _corePower.ApplyAsync(PowerMode.Normal).WaitAsync(TimeSpan.FromSeconds(4));
        }
        catch (TimeoutException) { }
        _canClose = true;
        _ = Dispatcher.InvokeAsync(Close);
    }

    private void Window_Deactivated(object? sender, EventArgs e)
    {
        if (ViewModel.IsExpanded)
            _presence.ApplyRest(requirePointerExit: true);
    }

    private void Window_PreviewKeyDown(object sender, System.Windows.Input.KeyEventArgs e)
    {
        if (e.Key != System.Windows.Input.Key.Escape)
        {
            if (ViewModel.IsExpanded) _presence.RecordInteraction();
            return;
        }

        _presence.ApplyRest(requirePointerExit: true);
        e.Handled = true;
    }

    private void Window_MouseEnter(object sender, System.Windows.Input.MouseEventArgs e)
    {
        if (ViewModel.State == IslandState.Idle)
            _presence.Hover();
    }

    private void Window_SizeChanged(object sender, SizeChangedEventArgs e)
    {
        CenterAtTop();
        UpdateHitGeometry(new Size(ActualWidth, ActualHeight));
    }

    private void SyncFromConversation()
    {
        if (ViewModel.Conversation is not { } conversation) return;
        _state.Batch(() =>
        {
            _state.SetConnected(conversation.Ready, conversation.VoiceEnabled);
            _state.SyncVoice(conversation.IsVoiceActive, conversation.VoicePhase,
                conversation.MicrophoneAllowed, conversation.MutedFeedback, false);
        });
    }

    private void Conversation_VoiceChanged()
    {
        if (!Dispatcher.CheckAccess())
        {
            _ = Dispatcher.InvokeAsync(SyncFromConversation);
            return;
        }
        SyncFromConversation();
        // A live microphone session is real activity: keep automatic sleep from
        // tearing down voice while the user is still speaking or listening.
        if (ViewModel.Conversation is { IsVoiceActive: true } &&
            (DateTime.UtcNow - _lastVoiceKeepAlive).TotalSeconds >= 4)
        {
            _lastVoiceKeepAlive = DateTime.UtcNow;
            _presence.RecordInteraction();
        }
    }

    private void ConversationState_Changed()
    {
        if (!Dispatcher.CheckAccess())
        {
            _ = Dispatcher.InvokeAsync(() => ApplyResolvedState());
            return;
        }
        ApplyResolvedState();
    }

    private void Conversation_PropertyChanged(object? sender, PropertyChangedEventArgs e)
    {
        if (ViewModel.Conversation is not { } conversation) return;
        if (e.PropertyName is nameof(ConversationViewModel.Ready))
            SyncFromConversation();
        if (e.PropertyName == nameof(ConversationViewModel.Approval) &&
            (_reviewApprovalId is not null || conversation.IsVoiceActive))
        {
            _reviewApprovalId = conversation.Approval?.Id;
            ApplyResolvedState();
        }
        if (e.PropertyName is nameof(ConversationViewModel.Notice))
        {
            if (!string.IsNullOrWhiteSpace(conversation.Notice) && !ViewModel.IsExpanded &&
                ViewModel.State is not (IslandState.Conversation or IslandState.Hidden or IslandState.CeilingRest or IslandState.CeilingHover))
                FlashTransientError(conversation.Notice);
            else if (string.IsNullOrWhiteSpace(conversation.Notice))
            {
                _transientTimer.Stop();
                _transientMessage = null;
                _state.SetTransientError(false);
            }
            ResizeConversation();
        }
        if (e.PropertyName is nameof(ConversationViewModel.HasApproval)
            or nameof(ConversationViewModel.HasCurrentAnswer)
            or nameof(ConversationViewModel.HasMessages)
            or nameof(ConversationViewModel.IsConversationEmpty)
            or nameof(ConversationViewModel.HasPartialTranscript)
            or nameof(ConversationViewModel.IsAssistantThinking)
            or nameof(ConversationViewModel.IsVoiceActive)
            or nameof(ConversationViewModel.IsMuted))
            ResizeConversation();
    }

    private bool _resizePending;
    private Size? _requestedSize;

    private void FlashTransientError(string message)
    {
        _transientMessage = message;
        _transientTimer.Stop();
        _transientTimer.Start();
        _state.SetTransientError(true);
    }

    /// <summary>Presence requests the ambient surface. Chat expansion is presentation state layered on top.</summary>
    private void ApplyAmbientState(IslandState requested)
    {
        if (requested == IslandState.Conversation)
        {
            _ambientState = IslandState.Idle;
            _state.Batch(() =>
            {
                _state.SetAmbient(_ambientState);
                _state.SetChatExpanded(true);
            });
            return;
        }
        _ambientState = requested;
        _state.Batch(() =>
        {
            _state.SetAmbient(requested);
            _state.SetChatExpanded(false);
        });
    }

    private void ApplyResolvedState()
    {
        var next = _state.IslandState;
        if (next == IslandState.Hidden)
        {
            if (ViewModel.State != IslandState.Hidden) ViewModel.SetState(IslandState.Hidden);
            Hide();
            BeginAnimation(WidthProperty, null);
            BeginAnimation(HeightProperty, null);
            IslandContent.Visibility = Visibility.Collapsed;
            _hitGeometry = null;
            _requestedSize = null;
            _resizePending = false;
            return;
        }

        if (next != IslandState.Conversation && _voiceActivating)
            next = IslandState.Activating;
        else if (next is not (IslandState.Conversation or IslandState.Speaking or IslandState.CeilingRest or IslandState.CeilingHover) &&
                 _reviewApprovalId is not null && ViewModel.Conversation?.Approval?.Id == _reviewApprovalId)
            next = IslandState.Approval;

        if (ViewModel.State != next)
        {
            string? message = next switch
            {
                IslandState.Error => _transientMessage ?? "Voice unavailable",
                IslandState.Muted => "Microphone off",
                _ => null
            };
            ViewModel.SetState(next, message);
        }
        else if (next == IslandState.Error && _transientMessage is not null &&
                 ViewModel.Message != _transientMessage)
        {
            ViewModel.SetState(next, _transientMessage);
        }
        ApplyVisualState(next);
    }

    private Size TargetSize(IslandState state)
    {
        if (state == IslandState.Conversation && ViewModel.Conversation is { } conversation)
            return IslandMetrics.ForConversation(
                conversation.HasApproval || conversation.HasNotice,
                conversation.HasCurrentAnswer,
                conversation.Messages.Count,
                conversation.IsAssistantThinking,
                conversation.HasPartialTranscript,
                conversation.IsVoiceActive);
        string message = state == IslandState.Error ? (_transientMessage ?? ViewModel.Message) : ViewModel.Message;
        return IslandMetrics.For(state, message);
    }

    private void ResizeConversation()
    {
        if (ViewModel.State != IslandState.Conversation || ViewModel.Conversation is null || !IsVisible) return;
        if (_resizePending) return;
        _resizePending = true;
        // Coalesce bursty history/stream updates into one resize per render pass.
        _ = Dispatcher.InvokeAsync(ApplyPendingResize, DispatcherPriority.Render);
    }

    private void ApplyPendingResize()
    {
        _resizePending = false;
        if (ViewModel.State != IslandState.Conversation || ViewModel.Conversation is null || !IsVisible) return;
        var target = TargetSize(IslandState.Conversation);
        if (_requestedSize == target) return;
        _requestedSize = target;
        UpdateHitGeometry(target);
        if (Math.Abs(Width - target.Width) < 0.5 && Math.Abs(Height - target.Height) < 0.5) return;
        if (!SystemParameters.ClientAreaAnimation)
        {
            BeginAnimation(WidthProperty, null);
            BeginAnimation(HeightProperty, null);
            Width = target.Width;
            Height = target.Height;
            CenterAtTop();
            return;
        }
        var duration = TimeSpan.FromMilliseconds(IslandMetrics.ExpansionDurationMs);
        var easing = new CubicEase { EasingMode = EasingMode.EaseOut };
        AnimateDimension(WidthProperty, ActualWidth > 0 ? ActualWidth : target.Width, target.Width, duration, easing);
        AnimateDimension(HeightProperty, ActualHeight > 0 ? ActualHeight : target.Height, target.Height, duration, easing);
    }

    private void ViewModel_PropertyChanged(object? sender, PropertyChangedEventArgs e)
    {
        if (e.PropertyName != nameof(MainViewModel.State) || ViewModel.Conversation is not { } conversation)
            return;

        if (ViewModel.State == IslandState.Conversation)
        {
            _state.SetChatExpanded(true);
            _presence.RecordInteraction(wake: true);
            _ = conversation.OpenAsync();
            if (IsVisible) Activate();
            return;
        }

        // Collapsing chat is presentation-only: keep a live microphone session.
        conversation.Collapse();
        _state.SetChatExpanded(false);
    }

    private async Task StopConversationVoiceAsync()
    {
        if (ViewModel.Conversation is not { } conversation) return;
        try { await conversation.StopOwnedVoiceAsync(); }
        catch (Exception error) when (error is System.Net.Http.HttpRequestException
            or OperationCanceledException or System.Text.Json.JsonException or InvalidOperationException)
        {
            if (_status is not null) _status.Text = "Microphone stop could not be confirmed";
        }
    }

    private async void Island_MouseLeftButtonUp(object sender, System.Windows.Input.MouseButtonEventArgs e)
    {
        if (ViewModel.IsExpanded || _hitGeometry?.FillContains(e.GetPosition(IslandRoot)) != true) return;
        e.Handled = true;
        IslandSurface.BeginAnimation(OpacityProperty, new DoubleAnimation(0.8, 1,
            TimeSpan.FromMilliseconds(120)), HandoffBehavior.SnapshotAndReplace);
        await ActivateVoiceOnlyAsync();
    }

    private async Task ActivateVoiceOnlyAsync()
    {
        if (_presence.IsGaming || _voiceInteraction || ViewModel.Conversation is not { } conversation) return;
        _voiceInteraction = true;
        try
        {
            _presence.Wake(openConversation: false);
            if (conversation.IsVoiceSpeaking)
                await conversation.UseActiveVoiceAsync();
            else if (conversation.Approval is { } approval && approval.ExpiresAt > DateTimeOffset.UtcNow)
            {
                _reviewApprovalId = approval.Id;
                ApplyResolvedState();
            }
            else if (conversation.IsVoiceActive)
            {
                await conversation.UseActiveVoiceAsync();
                if (!conversation.IsVoiceActive) _presence.ApplyRest(requirePointerExit: true);
            }
            else
            {
                _voiceActivating = true;
                ApplyResolvedState();
                await conversation.StartVoiceOnlyAsync();
                if (!conversation.IsVoiceActive && !string.IsNullOrWhiteSpace(conversation.Notice))
                    FlashTransientError(conversation.Notice);
            }
        }
        finally
        {
            _voiceActivating = false;
            _voiceInteraction = false;
            ApplyResolvedState();
        }

    }

    private void ApplyVisualState(IslandState state)
    {
        RefreshStateTemplate();
        bool ceiling = state is IslandState.CeilingRest or IslandState.CeilingHover;
        IslandContent.Visibility = ceiling ? Visibility.Collapsed : Visibility.Visible;
        IslandSurface.Kind = state == IslandState.Conversation ? IslandSilhouette.Sculpted : IslandSilhouette.Compact;
        IslandRoot.Cursor = state == IslandState.Conversation ? null : System.Windows.Input.Cursors.Hand;
        if (_source is not null)
        {
            const int noActivate = 0x08000000;
            int style = Native.GetWindowStyle(_source.Handle, -20);
            int desiredStyle = state == IslandState.Conversation ? style & ~noActivate : style | noActivate;
            if (style != desiredStyle)
                Native.SetWindowStyle(_source.Handle, -20, desiredStyle);
        }
        var target = TargetSize(state);
        _requestedSize = target;
        UpdateHitGeometry(target);
        bool animate = SystemParameters.ClientAreaAnimation && IsVisible;
        if (!animate)
        {
            BeginAnimation(WidthProperty, null);
            BeginAnimation(HeightProperty, null);
            Width = target.Width;
            Height = target.Height;
            if (!IsVisible) Show();
            CenterAtTop();
            return;
        }
        var duration = TimeSpan.FromMilliseconds(IslandMetrics.TransitionDuration(state));
        var easing = new CubicEase { EasingMode = EasingMode.EaseOut };
        AnimateDimension(WidthProperty, Width, target.Width, duration, easing);
        AnimateDimension(HeightProperty, Height, target.Height, duration, easing);
        if (!ceiling)
            IslandContent.BeginAnimation(OpacityProperty,
                new DoubleAnimation(0.72, 1, TimeSpan.FromMilliseconds(IslandMetrics.ContentFadeDurationMs))
                {
                    EasingFunction = new SineEase { EasingMode = EasingMode.EaseOut }
                }, HandoffBehavior.SnapshotAndReplace);
        else
            IslandContent.BeginAnimation(OpacityProperty, null);
    }

    private void UpdateHitGeometry(Size size)
    {
        if (size.Width <= 0 || size.Height <= 0 || ViewModel.State == IslandState.Hidden)
        {
            _hitGeometry = null;
            IslandContent.Clip = null;
            return;
        }
        var kind = ViewModel.State == IslandState.Conversation ? IslandSilhouette.Sculpted : IslandSilhouette.Compact;
        _hitGeometry = IslandGeometry.Outer(size, kind);
        // Custom clipping keeps every template pixel inside the sculpted silhouette.
        IslandContent.Clip = _hitGeometry;
    }

    private void RefreshStateTemplate()
    {
        var selector = (IslandStateTemplateSelector)FindResource("IslandTemplateSelector");
        IslandContent.Visibility = ViewModel.State is IslandState.CeilingRest or IslandState.CeilingHover
            ? Visibility.Collapsed : Visibility.Visible;
        IslandContent.ContentTemplate = selector.SelectTemplate(ViewModel, IslandContent);
    }

    private void AnimateDimension(DependencyProperty property, double current, double target,
        Duration duration, IEasingFunction easing)
    {
        SetCurrentValue(property, target);
        BeginAnimation(property, new DoubleAnimation
        {
            From = current,
            To = target,
            Duration = duration,
            EasingFunction = easing,
            FillBehavior = FillBehavior.Stop
        }, HandoffBehavior.SnapshotAndReplace);
    }

    private void CenterAtTop()
    {
        if (!IsLoaded || PresentationSource.FromVisual(this) is not HwndSource source)
            return;

        var bounds = Native.Bounds(_monitor);
        if (bounds is null)
        {
            _monitor = Native.MonitorFromWindow(source.Handle, 1);
            bounds = Native.Bounds(_monitor);
        }
        if (bounds is not { } monitor)
            return;

        double scale = source.CompositionTarget?.TransformToDevice.M11 ?? 1;
        int x = monitor.Left + (int)Math.Round((monitor.Right - monitor.Left - ActualWidth * scale) / 2);
        _ = Native.SetWindowPos(source.Handle, 0, x, monitor.Top, 0, 0, 0x0001 | 0x0004 | 0x0010);
    }

    private IntPtr WindowProc(IntPtr hwnd, int message, IntPtr wParam, IntPtr lParam, ref bool handled)
    {
        if (message == WmNcHitTest && _hitGeometry is not null && Native.GetCursorPos(out var cursor))
        {
            var local = PointFromScreen(new Point(cursor.X, cursor.Y));
            if (!_hitGeometry.FillContains(local))
            {
                handled = true;
                return new IntPtr(-1); // HTTRANSPARENT: transparent silhouette regions are click-through.
            }
        }
        if (message == 0x0021 && ViewModel.State != IslandState.Conversation)
        {
            handled = true;
            return new IntPtr(3); // MA_NOACTIVATE: deliver the click without taking foreground focus.
        }
        if (message == WmHotkey && wParam.ToInt32() == HotkeyId)
        {
            Dispatcher.InvokeAsync(ActivateVoiceOnlyAsync);
            handled = true;
        }
        if (message is 0x007E or 0x02E0 or 0x001A)
            Dispatcher.InvokeAsync(CenterAtTop);
        if (message == 0x02B1 && wParam.ToInt32() is 7 or 8)
        {
            bool locked = wParam.ToInt32() == 7;
            Dispatcher.InvokeAsync(() => _presence.SetSessionLocked(locked));
        }

        return IntPtr.Zero;
    }

    private void Wake(bool openConversation)
    {
        if (_presence.IsGaming)
        {
            if (MessageBox.Show("Leave Gaming Mode for this session?", "SORA",
                    MessageBoxButton.YesNo, MessageBoxImage.Question, MessageBoxResult.No) != MessageBoxResult.Yes)
                return;
            _presence.LeaveGaming();
        }
        _presence.Wake(openConversation);
    }

    private void SetupTray()
    {
        using var stream = typeof(MainWindow).Assembly.GetManifestResourceStream("Sora.Tray.ico");
        if (stream is null) return;
        using var icon = new System.Drawing.Icon(stream);
        _trayIcon = (System.Drawing.Icon)icon.Clone();
        var menu = new Forms.ContextMenuStrip();
        menu.Items.Add("Wake SORA", null, (_, _) => Wake(openConversation: false));
        menu.Items.Add("Open conversation", null, (_, _) => Wake(openConversation: true));
        menu.Items.Add("Manage memory", null, (_, _) =>
        {
            if (_memoryWindow is null)
            {
                var window = new MemoryWindow(_corePower, ViewModel.Conversation?.ConversationId);
                window.Closed += (_, _) => _memoryWindow = null;
                _memoryWindow = window;
                window.Show();
            }
            else _memoryWindow.Activate();
        });
        menu.Items.Add("Manage tasks", null, (_, _) => ShowTasks());
        menu.Items.Add("Manage workflows", null, (_, _) =>
        {
            if (_workflowWindow is null)
            {
                var window = new WorkflowWindow(_corePower, () => ViewModel.Conversation?.ConversationId, ShowTasks);
                window.Closed += (_, _) => _workflowWindow = null;
                _workflowWindow = window;
                window.Show();
            }
            else _workflowWindow.Activate();
        });
        _status = new Forms.ToolStripMenuItem($"Core lifecycle: {_corePower.ConnectionHint}") { Enabled = false };
        menu.Items.Add(_status);
        menu.Items.Add("Setup and diagnostics", null, async (_, _) => await ShowSetupAsync());
        menu.Items.Add(new Forms.ToolStripMenuItem(_shortcut) { Enabled = false });
        var visibility = new Forms.ToolStripMenuItem("Presence");
        foreach (var mode in Enum.GetValues<PresenceMode>())
        {
            var item = new Forms.ToolStripMenuItem(mode.ToString());
            item.Click += (_, _) => SaveSettings(_presence.Settings with { Mode = mode });
            visibility.DropDownOpening += (_, _) => item.Checked = _presence.Settings.Mode == mode;
            visibility.DropDownItems.Add(item);
        }
        menu.Items.Add(visibility);
        var power = new Forms.ToolStripMenuItem("Power");
        foreach (var mode in new[] { PowerMode.Normal, PowerMode.LightSleep, PowerMode.DeepSleep, PowerMode.Gaming })
        {
            var item = new Forms.ToolStripMenuItem(mode.ToString());
            item.Click += (_, _) => _presence.SelectPower(mode);
            power.DropDownOpening += (_, _) => item.Checked = _presence.SelectedPower == mode;
            power.DropDownItems.Add(item);
        }
        menu.Items.Add(power);
        var voice = new Forms.ToolStripMenuItem("Voice");
        voice.DropDownItems.Add("Voice setup…", null, (_, _) => ShowVoiceSetup());
        voice.DropDownItems.Add("Enable microphone for Core sessions", null, async (_, _) =>
            _status.Text = await _corePower.SetMicrophoneAsync(true));
        voice.DropDownItems.Add("Disable microphone", null, async (_, _) =>
            _status.Text = await _corePower.SetMicrophoneAsync(false));
        menu.Items.Add(voice);
        var preferences = new Forms.ToolStripMenuItem("Preferences");
        if (System.IO.File.Exists(BundledCore.Executable))
        {
            var startup = new Forms.ToolStripMenuItem("Start when I sign in");
            startup.Click += (_, _) =>
            {
                if (!StartupRegistration.SetEnabled(!startup.Checked))
                    _status.Text = "Windows did not update the startup preference.";
                startup.Checked = StartupRegistration.IsEnabled();
            };
            preferences.DropDownOpening += (_, _) => startup.Checked = StartupRegistration.IsEnabled();
            preferences.DropDownItems.Add(startup);
        }
        var automatic = new Forms.ToolStripMenuItem("Automatic game detection");
        automatic.Click += (_, _) => SaveSettings(_presence.Settings with
        {
            AutomaticGaming = !_presence.Settings.AutomaticGaming
        });
        preferences.DropDownOpening += (_, _) => automatic.Checked = _presence.Settings.AutomaticGaming;
        preferences.DropDownItems.Add(automatic);
        preferences.DropDownItems.Add("Open settings file", null, (_, _) =>
        {
            try
            {
                if (!System.IO.File.Exists(PresenceSettings.FilePath))
                    _presence.Settings.Save();
                var start = new System.Diagnostics.ProcessStartInfo(
                    System.IO.Path.Combine(Environment.SystemDirectory, "notepad.exe"));
                start.ArgumentList.Add(PresenceSettings.FilePath);
                System.Diagnostics.Process.Start(start)?.Dispose();
            }
            catch (Exception error) when (error is System.IO.IOException or UnauthorizedAccessException or Win32Exception)
            {
                _status.Text = error.Message;
            }
        });
        preferences.DropDownItems.Add("Reload settings", null, (_, _) => _presence.Reload(PresenceSettings.Load()));
        menu.Items.Add(preferences);
        menu.Items.Add("Restart SORA", null, (_, _) =>
        {
            ((App)Application.Current).RestartRequested = true;
            Close();
        });
        menu.Items.Add("Exit SORA", null, (_, _) => Close());
        _tray = new Forms.NotifyIcon { Icon = _trayIcon, Text = "SORA", ContextMenuStrip = menu, Visible = true };
        _tray.DoubleClick += (_, _) => Wake(openConversation: true);
    }

    internal void ShowVoiceSetup()
    {
        if (_voiceWindow is null)
        {
            var window = new VoiceWindow(_corePower);
            window.Closed += (_, _) => _voiceWindow = null;
            _voiceWindow = window;
            window.Show();
        }
        else _voiceWindow.Activate();
    }

    private void ShowTasks()
    {
        if (_taskWindow is null)
        {
            var window = new TaskWindow(_corePower);
            window.Closed += (_, _) => _taskWindow = null;
            _taskWindow = window;
            window.Show();
        }
        else _taskWindow.Activate();
    }

    private sealed record SetupStatus(bool OllamaReachable, bool ModelInstalled, string Model,
        string VoiceStatus, bool VoiceProfileActive);

    private async Task ShowSetupAsync()
    {
        string details;
        if (((App)Application.Current).StartupError is { } startupError)
        {
            details = $"Core failed to start: {startupError}\n\nLog: {BundledCore.LogPath}";
        }
        else
        {
            using var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(10));
            try
            {
                var setup = await _corePower.RequestAsync<SetupStatus>(System.Net.Http.HttpMethod.Get,
                    "/system/setup", null, timeout.Token);
                string model = setup.ModelInstalled ? $"{setup.Model} is ready."
                    : $"{setup.Model} is not installed. Provision it in the local Ollama runtime.";
                string voice = setup.VoiceStatus switch
                {
                    "connected" => "Voice worker connected.",
                    "configured" => "Voice worker configured; start voice to check the microphone and playback.",
                    "disabled" => "Voice is disabled in Core settings.",
                    _ => "Voice worker is missing. See the Windows release guide for local provisioning.",
                };
                details = $"Ollama: {(setup.OllamaReachable ? "reachable" : "not reachable on loopback")}\n"
                    + $"Model: {model}\n\n{voice}\n"
                    + $"Voice profile: {(setup.VoiceProfileActive ? "active" : "none selected")}\n\n"
                    + $"Data: {BundledCore.DataDirectory}";
            }
            catch (Exception error) when (error is System.Net.Http.HttpRequestException or CoreRequestException
                or InvalidOperationException or OperationCanceledException or System.Text.Json.JsonException)
            {
                details = error is OperationCanceledException ? "Core did not respond in time." : error.Message;
            }
        }
        if (!_closing) System.Windows.MessageBox.Show(details, "SORA setup and diagnostics",
            MessageBoxButton.OK, MessageBoxImage.Information);
    }

    private void SaveSettings(PresenceSettings settings)
    {
        try { _presence.Configure(settings); }
        catch (Exception error) when (error is System.IO.IOException or UnauthorizedAccessException)
        {
            if (_status is not null) _status.Text = error.Message;
        }
    }

    [DllImport("user32.dll", SetLastError = true)] private static extern bool RegisterHotKey(IntPtr hWnd, int id, uint fsModifiers, uint vk);
    [DllImport("user32.dll", SetLastError = true)] private static extern bool UnregisterHotKey(IntPtr hWnd, int id);
    [DllImport("wtsapi32.dll")] private static extern bool WTSRegisterSessionNotification(IntPtr hWnd, uint flags);
    [DllImport("wtsapi32.dll")] private static extern bool WTSUnRegisterSessionNotification(IntPtr hWnd);
}
