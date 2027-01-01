using System.Runtime.InteropServices;
using System.Windows.Threading;

namespace Sora.Desktop.Services;

internal sealed class ForegroundWindow : IDisposable
{
    private readonly Dispatcher _dispatcher;
    private readonly Native.WinEvent _callback;
    private readonly nint _foregroundHook;
    private readonly nint _locationHook;
    private readonly DispatcherTimer _debounce;

    public ForegroundWindow(Dispatcher dispatcher, int debounceMs)
    {
        _dispatcher = dispatcher;
        _debounce = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(debounceMs) };
        _debounce.Tick += (_, _) => { _debounce.Stop(); Changed?.Invoke(); };
        _callback = OnWinEvent;
        _foregroundHook = Native.SetWinEventHook(3, 3, 0, _callback, 0, 0, 0);
        _locationHook = Native.SetWinEventHook(0x800B, 0x800B, 0, _callback, 0, 0, 0);
    }

    public event Action? Changed;

    private void OnWinEvent(nint hook, uint type, nint window, int obj, int child, uint thread, uint time)
    {
        if (window == 0 || type != 3 && (obj != 0 || child != 0 || window != Native.GetForegroundWindow()))
            return;
        if (!_dispatcher.CheckAccess())
            return;
        _debounce.Stop();
        _debounce.Start();
    }

    public static (ForegroundKind Kind, int Pid, string? Path)? Observe()
    {
        nint window = Native.GetForegroundWindow();
        if (window == 0)
            return null;
        Native.GetWindowThreadProcessId(window, out int pid);
        if (pid == Environment.ProcessId)
            return null;
        var className = new System.Text.StringBuilder(128);
        Native.GetClassName(window, className, className.Capacity);
        if (window == Native.GetShellWindow() || className.ToString() is "WorkerW" or "Progman")
            return (ForegroundKind.Desktop, pid, null);
        if (className.ToString() is "MultitaskingViewFrame" or "Shell_TrayWnd" or "#32768")
            return null;
        var monitor = Native.Bounds(Native.MonitorFromWindow(window, 2));
        bool fullscreen = monitor is { } bounds && Native.GetWindowRect(window, out var rect) &&
            rect.Left <= bounds.Left && rect.Top <= bounds.Top &&
            rect.Right >= bounds.Right && rect.Bottom >= bounds.Bottom;
        // Maximized windows can include invisible resize borders. Prefer the visible frame.
        if (fullscreen && Native.DwmGetWindowAttribute(window, 9, out var frame, 16) == 0)
            fullscreen = monitor is { } area && frame.Left <= area.Left && frame.Top <= area.Top &&
                frame.Right >= area.Right && frame.Bottom >= area.Bottom &&
                (!Native.IsZoomed(window) || (Native.GetWindowStyle(window, -16) & 0x00C00000) == 0);
        string? path = null;
        try
        {
            using var process = System.Diagnostics.Process.GetProcessById(pid);
            path = process.MainModule?.FileName;
        }
        catch (Exception error) when (error is ArgumentException or InvalidOperationException or System.ComponentModel.Win32Exception) { }
        return (fullscreen ? ForegroundKind.Fullscreen : ForegroundKind.Application, pid, path);
    }

    public void Dispose()
    {
        _debounce.Stop();
        if (_foregroundHook != 0) Native.UnhookWinEvent(_foregroundHook);
        if (_locationHook != 0) Native.UnhookWinEvent(_locationHook);
    }
}

internal static class Native
{
    [StructLayout(LayoutKind.Sequential)]
    internal struct Point { public int X; public int Y; }

    [StructLayout(LayoutKind.Sequential)]
    internal struct Rect { public int Left; public int Top; public int Right; public int Bottom; }

    [StructLayout(LayoutKind.Sequential)]
    private struct MonitorInfo { public int Size; public Rect Monitor, Work; public uint Flags; }

    internal delegate void WinEvent(nint hook, uint type, nint window, int obj, int child, uint thread, uint time);

    internal static Rect? Bounds(nint monitor)
    {
        var info = new MonitorInfo { Size = Marshal.SizeOf<MonitorInfo>() };
        return GetMonitorInfo(monitor, ref info) ? info.Monitor : null;
    }

    [DllImport("user32.dll")] internal static extern nint SetWinEventHook(uint min, uint max, nint module, WinEvent callback, uint process, uint thread, uint flags);
    [DllImport("user32.dll")] internal static extern bool UnhookWinEvent(nint hook);
    [DllImport("user32.dll")] internal static extern nint GetForegroundWindow();
    [DllImport("user32.dll")] internal static extern nint GetShellWindow();
    [DllImport("user32.dll")] internal static extern uint GetWindowThreadProcessId(nint window, out int pid);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] internal static extern int GetClassName(nint window, System.Text.StringBuilder name, int length);
    [DllImport("user32.dll")] internal static extern bool GetWindowRect(nint window, out Rect rect);
    [DllImport("user32.dll")] internal static extern bool IsZoomed(nint window);
    [DllImport("user32.dll", EntryPoint = "GetWindowLongW")] internal static extern int GetWindowStyle(nint window, int index);
    [DllImport("user32.dll", EntryPoint = "SetWindowLongW")] internal static extern int SetWindowStyle(nint window, int index, int value);
    [DllImport("user32.dll")] internal static extern nint MonitorFromWindow(nint window, uint flags);
    [DllImport("user32.dll")] internal static extern nint MonitorFromPoint(Point point, uint flags);
    [DllImport("user32.dll", CharSet = CharSet.Auto)] private static extern bool GetMonitorInfo(nint monitor, ref MonitorInfo info);
    [DllImport("dwmapi.dll")] internal static extern int DwmGetWindowAttribute(nint window, uint attribute, out Rect rect, int size);
    [DllImport("user32.dll")] internal static extern bool GetCursorPos(out Point point);
    [DllImport("user32.dll")] internal static extern short GetAsyncKeyState(int key);
    [DllImport("user32.dll")] internal static extern uint GetDpiForWindow(nint window);
    [DllImport("user32.dll")] internal static extern bool SetWindowPos(nint window, nint after, int x, int y, int cx, int cy, uint flags);
}
