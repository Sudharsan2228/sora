using System.Collections.ObjectModel;
using System.ComponentModel;
using System.Runtime.CompilerServices;

namespace Sora.Desktop;

public sealed class WaveformBars : INotifyPropertyChanged
{
    private const int BarCount = 28;
    private readonly double[] _heights = new double[BarCount];

    public event PropertyChangedEventHandler? PropertyChanged;

    public ObservableCollection<double> Bars { get; } = new();

    public WaveformBars()
    {
        for (var i = 0; i < BarCount; i++)
        {
            _heights[i] = 4;
            Bars.Add(_heights[i]);
        }
    }

    /// <summary>Immediately returns every bar to its resting height without animation.</summary>
    public void Reset()
    {
        for (var i = 0; i < BarCount; i++)
        {
            if (Math.Abs(_heights[i] - 4) < 0.001) continue;
            _heights[i] = 4;
            Bars[i] = 4;
        }
        OnPropertyChanged(nameof(Bars));
    }

    public void SetAmplitude(double normalizedLevel)
    {
        var level = Math.Clamp(normalizedLevel, 0, 1);
        for (var i = 0; i < BarCount; i++)
        {
            var center = (BarCount - 1) / 2d;
            var distance = Math.Abs(i - center) / center;
            var envelope = 0.42 + (1 - distance) * 0.58;
            var baseHeight = 4;
            var target = level <= 0.01
                ? baseHeight
                : baseHeight + 18 * level * envelope;

            var next = _heights[i] + (target - _heights[i]) * 0.42;
            _heights[i] = next;
            Bars[i] = next;
        }
        OnPropertyChanged(nameof(Bars));
    }

    private void OnPropertyChanged([CallerMemberName] string? name = null) =>
        PropertyChanged?.Invoke(this, new PropertyChangedEventArgs(name));
}
