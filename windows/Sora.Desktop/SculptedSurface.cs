using System.Windows;
using System.Windows.Media;

namespace Sora.Desktop;

/// <summary>
/// Draws the actual sculpted glass surface. Only painted geometry participates
/// in hit testing, so the transparent corners outside the silhouette remain
/// click-through along with the native WM_NCHITTEST guard in MainWindow.
/// </summary>
public sealed class SculptedSurface : FrameworkElement
{
    public static readonly DependencyProperty KindProperty = DependencyProperty.Register(
        nameof(Kind), typeof(IslandSilhouette), typeof(SculptedSurface),
        new FrameworkPropertyMetadata(IslandSilhouette.Compact,
            FrameworkPropertyMetadataOptions.AffectsRender, OnKindChanged));

    private static readonly LinearGradientBrush BodyBrush = FrozenGradient("#2E3234", "#292D2F", "#24282A");
    private static readonly LinearGradientBrush HeaderBrush = FrozenGradient("#393E40", "#353A3C", "#313638");
    private static readonly Pen EdgePen = FrozenPen("#26FFFFFF", 1);
    private Geometry? _outer;

    public IslandSilhouette Kind
    {
        get => (IslandSilhouette)GetValue(KindProperty);
        set => SetValue(KindProperty, value);
    }

    public Geometry? CurrentGeometry => _outer;

    public SculptedSurface()
    {
        SnapsToDevicePixels = true;
        IsHitTestVisible = true;
    }

    protected override void OnRender(DrawingContext drawingContext)
    {
        base.OnRender(drawingContext);
        var size = RenderSize;
        if (size.Width <= 0 || size.Height <= 0)
        {
            _outer = null;
            return;
        }

        _outer = IslandGeometry.Outer(size, Kind);
        drawingContext.DrawGeometry(BodyBrush, null, _outer);
        if (Kind == IslandSilhouette.Sculpted && size.Width >= 220 && size.Height >= 150)
        {
            var header = IslandGeometry.Header(size);
            drawingContext.DrawGeometry(HeaderBrush, null, header);
        }
        // Inset edge: half of the stroke lies outside the layered window corners.
        drawingContext.DrawGeometry(null, EdgePen, _outer);
    }

    protected override HitTestResult? HitTestCore(PointHitTestParameters hitTestParameters) =>
        _outer is not null && _outer.FillContains(hitTestParameters.HitPoint)
            ? new PointHitTestResult(this, hitTestParameters.HitPoint)
            : null;

    private static void OnKindChanged(DependencyObject d, DependencyPropertyChangedEventArgs e) =>
        ((SculptedSurface)d).InvalidateVisual();

    private static LinearGradientBrush FrozenGradient(string top, string middle, string bottom)
    {
        var brush = new LinearGradientBrush
        {
            StartPoint = new Point(0.5, 0),
            EndPoint = new Point(0.5, 1),
            GradientStops =
            {
                new GradientStop((Color)ColorConverter.ConvertFromString(top), 0),
                new GradientStop((Color)ColorConverter.ConvertFromString(middle), 0.48),
                new GradientStop((Color)ColorConverter.ConvertFromString(bottom), 1)
            }
        };
        brush.Freeze();
        return brush;
    }

    private static Pen FrozenPen(string color, double thickness)
    {
        var brush = new SolidColorBrush((Color)ColorConverter.ConvertFromString(color));
        brush.Freeze();
        var pen = new Pen(brush, thickness);
        pen.Freeze();
        return pen;
    }
}
