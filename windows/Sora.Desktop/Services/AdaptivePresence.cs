using System.Diagnostics;
using System.Windows;
using System.Windows.Threading;
using Sora.Desktop.Models;

namespace Sora.Desktop.Services;

internal sealed class AdaptivePresence : IDisposable
{
    private readonly Dispatcher _dispatcher;
    private readonly ForegroundWindow _foreground;
    private readonly DispatcherTimer _pointer;
    private readonly DispatcherTimer _sleep;
    private readonly DispatcherTimer _restore;
    private readonly Dictionary<int, Process> _games = new();
    private readonly Action<IslandState> _show;
    private readonly Func<IslandState> _current;
    private readonly Func<Native.Rect?> _monitor;
    private ForegroundKind _kind;
    private string? _executable;
    private long? _dwellStarted;
    private long _lastUse = Stopwatch.GetTimestamp();
    private long? _leftAt;
    private bool _mustLeave;
    private bool _revisitForeground;
    private bool _locked;
    private bool _gameOverride;
    private bool _disposed;
    private PowerMode _manualPower;

    public AdaptivePresence(Dispatcher dispatcher, Action<IslandState> show, Func<IslandState> current,
        Func<Native.Rect?> monitor)
    {
        _dispatcher = dispatcher;
        _show = show;
        _current = current;
        _monitor = monitor;
        Settings = PresenceSettings.Load();
        _foreground = new(dispatcher, Settings.ForegroundDebounceMs);
        _foreground.Changed += ReadForeground;
        _pointer = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(100) };
        _pointer.Tick += CheckPointer;
        _sleep = new DispatcherTimer();
        _sleep.Tick += (_, _) => UpdatePower();
        _restore = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(Settings.GameRestoreMs) };
        _restore.Tick += (_, _) =>
        {
            _restore.Stop();
            _gameOverride = false;
            _lastUse = Stopwatch.GetTimestamp();
            ReadForeground();
            ApplyRest();
        };
    }

    public PresenceSettings Settings { get; private set; }
    public PowerMode Power { get; private set; } = PowerMode.Normal;
    public PowerMode SelectedPower => _manualPower;
    public event Action<PowerMode>? PowerChanged;
    public bool IsGaming => _manualPower == PowerMode.Gaming ||
        !_gameOverride && Settings.AutomaticGaming && (_games.Count > 0 || _restore.IsEnabled);

    public void Start()
    {
        ReadForeground();
        ApplyRest();
    }

    public void Configure(PresenceSettings settings)
    {
        settings.Save();
        Reload(settings);
    }

    public void Reload(PresenceSettings settings)
    {
        Settings = settings;
        _restore.Interval = TimeSpan.FromMilliseconds(settings.GameRestoreMs);
        if (!settings.AutomaticGaming)
        {
            _restore.Stop();
            _gameOverride = false;
            foreach (var game in _games.Values) game.Dispose();
            _games.Clear();
        }
        ReadForeground();
        ApplyRest();
    }

    public void SelectPower(PowerMode mode)
    {
        _manualPower = mode;
        _lastUse = Stopwatch.GetTimestamp();
        ApplyRest();
    }

    public void LeaveGaming()
    {
        _gameOverride = _games.Count > 0 || _restore.IsEnabled;
        SelectPower(PowerMode.Normal);
    }

    public void Wake(bool openConversation)
    {
        // Leaving Gaming is deliberate; a hotkey press alone does not release an automatic game lock.
        if (IsGaming || _locked)
            return;
        _manualPower = PowerMode.Normal;
        RecordInteraction();
        _pointer.Stop();
        _show(openConversation ? IslandState.Conversation : IslandState.Hover);
        if (!openConversation)
        {
            _leftAt = Stopwatch.GetTimestamp();
            _pointer.Start();
        }
    }

    public void RecordInteraction(bool wake = false)
    {
        if (wake && !IsGaming) _manualPower = PowerMode.Normal;
        _lastUse = Stopwatch.GetTimestamp();
        UpdatePower();
    }

    public void Hover()
    {
        if (Power == PowerMode.DeepSleep)
            return;
        _show(IslandState.Hover);
        _leftAt = null;
        _pointer.Start();
    }

    public void SetSessionLocked(bool locked)
    {
        _locked = locked;
        if (!locked) ReadForeground();
        ApplyRest(requirePointerExit: true);
    }

    public void ApplyRest(bool requirePointerExit = false)
    {
        _dwellStarted = null;
        _leftAt = null;
        _mustLeave = requirePointerExit;
        _pointer.Stop();
        var rest = _locked ? IslandState.Hidden : Settings.RestingState(_kind, _executable, IsGaming);
        _show(rest);
        UpdatePower();
        if (rest == IslandState.CeilingRest && Power != PowerMode.DeepSleep)
            _pointer.Start();
    }

    private void ReadForeground()
    {
        var observation = ForegroundWindow.Observe();
        if (observation is not { } foreground)
        {
            _revisitForeground = true;
            return;
        }
        bool changed = _revisitForeground || _kind != foreground.Kind || _executable != foreground.Path;
        _revisitForeground = false;
        _kind = foreground.Kind;
        _executable = foreground.Path;
        if (Settings.AutomaticGaming && foreground.Path is not null &&
            Settings.GameExecutables.Contains(foreground.Path, StringComparer.OrdinalIgnoreCase))
            TrackGame(foreground.Pid);
        if (changed || IsGaming && _current() != IslandState.Hidden)
            ApplyRest();
    }

    private void TrackGame(int pid)
    {
        if (_games.ContainsKey(pid))
            return;
        Process? game = null;
        try
        {
            game = Process.GetProcessById(pid);
            game.Exited += (_, _) => _dispatcher.InvokeAsync(() => GameExited(pid));
            game.EnableRaisingEvents = true;
            _games.Add(pid, game);
            _restore.Stop();
        }
        catch (Exception error) when (error is ArgumentException or InvalidOperationException or System.ComponentModel.Win32Exception)
        {
            game?.Dispose();
        }
    }

    private void GameExited(int pid)
    {
        if (!_games.Remove(pid, out var game))
            return;
        game.Dispose();
        if (_games.Count == 0 && !_disposed)
            _restore.Start();
    }

    private void CheckPointer(object? sender, EventArgs e)
    {
        if (_monitor() is not { } monitor || !Native.GetCursorPos(out var point))
            return;
        if (_current() == IslandState.Hover)
        {
            double center = (monitor.Left + monitor.Right) / 2d;
            bool inside = Math.Abs(point.X - center) <= 110 &&
                point.Y >= monitor.Top && point.Y <= monitor.Top + 75;
            if (inside) _leftAt = null;
            else _leftAt ??= Stopwatch.GetTimestamp();
            if (_leftAt is { } left && Stopwatch.GetElapsedTime(left).TotalMilliseconds >= Settings.CollapseMs)
                ApplyRest(requirePointerExit: true);
            return;
        }

        double monitorCenter = (monitor.Left + monitor.Right) / 2d;
        double scale = Native.GetDpiForWindow(Native.GetForegroundWindow()) / 96d;
        if (scale <= 0) scale = 1;
        bool overCeiling = Math.Abs(point.X - monitorCenter) <= 32 * scale &&
            point.Y >= monitor.Top && point.Y < monitor.Top + Math.Ceiling(3 * scale);
        bool pressed = new[] { 1, 2, 4, 5, 6 }.Any(key => Native.GetAsyncKeyState(key) < 0);
        if (!overCeiling || pressed)
        {
            _mustLeave = pressed && overCeiling;
            _dwellStarted = null;
            if (_current() == IslandState.CeilingHover) _show(IslandState.CeilingRest);
            return;
        }
        if (_mustLeave)
            return;
        _dwellStarted ??= Stopwatch.GetTimestamp();
        double elapsed = Stopwatch.GetElapsedTime(_dwellStarted.Value).TotalMilliseconds;
        if (elapsed >= Settings.DwellMs) Hover();
        else if (elapsed >= 200) _show(IslandState.CeilingHover);
    }

    private void UpdatePower()
    {
        if (_disposed) return;
        _sleep.Stop();
        var elapsed = Stopwatch.GetElapsedTime(_lastUse);
        var next = IsGaming ? PowerMode.Gaming : _manualPower != PowerMode.Normal
            ? _manualPower : Settings.AutomaticPower(elapsed);
        if (Power != next)
        {
            Power = next;
            if (next is PowerMode.DeepSleep or PowerMode.Gaming)
                _pointer.Stop();
            PowerChanged?.Invoke(next);
        }
        if (_manualPower != PowerMode.Normal || !Settings.AutomaticSleep || IsGaming)
            return;
        int threshold = next switch
        {
            PowerMode.Active => Settings.IdleSeconds,
            PowerMode.Idle => Settings.LightSleepSeconds,
            PowerMode.LightSleep => Settings.DeepSleepSeconds,
            _ => 0
        };
        if (threshold > 0)
        {
            _sleep.Interval = TimeSpan.FromMilliseconds(Math.Max(1, threshold * 1000 - elapsed.TotalMilliseconds));
            _sleep.Start();
        }
    }

    public void Dispose()
    {
        _disposed = true;
        _foreground.Dispose();
        _pointer.Stop();
        _sleep.Stop();
        _restore.Stop();
        foreach (var game in _games.Values) game.Dispose();
        _games.Clear();
    }
}
