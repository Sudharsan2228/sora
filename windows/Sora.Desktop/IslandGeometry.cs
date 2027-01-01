using System.Windows;
using System.Windows.Media;

namespace Sora.Desktop;

public enum IslandSilhouette
{
    Compact,
    Sculpted
}

/// <summary>
/// Native WPF geometry for SORA's top-anchored silhouettes. The expanded
/// surface has a smaller left identity shoulder, a larger right voice shoulder,
/// a smooth concave valley between them, and a unified body with generous
/// bottom corners. No rectangular window background is drawn behind it.
/// </summary>
public static class IslandGeometry
{
    public static Geometry Outer(Size size, IslandSilhouette silhouette)
    {
        double w = Math.Max(1, size.Width);
        double h = Math.Max(1, size.Height);
        return silhouette == IslandSilhouette.Sculpted && w >= 220 && h >= 150
            ? SculptedOuter(w, h)
            : CompactOuter(w, h);
    }

    public static Geometry Header(Size size)
    {
        double w = Math.Max(1, size.Width);
        double h = Math.Max(1, size.Height);
        double s = w / 360d;
        var figure = new PathFigure { StartPoint = new Point(0, 42), IsClosed = true, IsFilled = true };
        figure.Segments.Add(Curve(0, 27, 10 * s, 18, 28 * s, 18));
        figure.Segments.Add(new LineSegment(new Point(78 * s, 18), true));
        figure.Segments.Add(Curve(98 * s, 18, 107 * s, 27, 118 * s, 34));
        figure.Segments.Add(Curve(126 * s, 40, 132 * s, 34, 138 * s, 25));
        figure.Segments.Add(Curve(146 * s, 10, 160 * s, 0, 186 * s, 0));
        figure.Segments.Add(new LineSegment(new Point(w - 34, 0), true));
        figure.Segments.Add(Curve(w - 14, 0, w, 14, w, 34));
        figure.Segments.Add(new LineSegment(new Point(w, Math.Min(62, h * 0.42)), true));
        figure.Segments.Add(Curve(w, 69, w - 12, 74, w - 32, 74));
        figure.Segments.Add(new LineSegment(new Point(32, 74), true));
        figure.Segments.Add(Curve(12, 74, 0, 69, 0, 62));
        return Finish(figure);
    }

    private static Geometry CompactOuter(double w, double h)
    {
        double r = Math.Min(22, h / 2);
        var figure = new PathFigure { StartPoint = new Point(0, 0), IsClosed = true, IsFilled = true };
        figure.Segments.Add(new LineSegment(new Point(w, 0), true));
        figure.Segments.Add(new LineSegment(new Point(w, h - r), true));
        figure.Segments.Add(Curve(w, h - r * 0.45, w - r * 0.45, h, w - r, h));
        figure.Segments.Add(new LineSegment(new Point(r, h), true));
        figure.Segments.Add(Curve(r * 0.45, h, 0, h - r * 0.45, 0, h - r));
        return Finish(figure);
    }

    private static Geometry SculptedOuter(double w, double h)
    {
        double s = w / 360d;
        var figure = new PathFigure { StartPoint = new Point(0, 42), IsClosed = true, IsFilled = true };
        figure.Segments.Add(Curve(0, 27, 10 * s, 18, 28 * s, 18));
        figure.Segments.Add(new LineSegment(new Point(78 * s, 18), true));
        figure.Segments.Add(Curve(98 * s, 18, 107 * s, 27, 118 * s, 34));
        figure.Segments.Add(Curve(126 * s, 40, 132 * s, 34, 138 * s, 25));
        figure.Segments.Add(Curve(146 * s, 10, 160 * s, 0, 186 * s, 0));
        figure.Segments.Add(new LineSegment(new Point(w - 34, 0), true));
        figure.Segments.Add(Curve(w - 14, 0, w, 14, w, 34));
        figure.Segments.Add(new LineSegment(new Point(w, h - 34), true));
        figure.Segments.Add(Curve(w, h - 14, w - 14, h, w - 34, h));
        figure.Segments.Add(new LineSegment(new Point(34, h), true));
        figure.Segments.Add(Curve(14, h, 0, h - 14, 0, h - 34));
        return Finish(figure);
    }

    private static BezierSegment Curve(double x1, double y1, double x2, double y2, double x3, double y3) =>
        new(new Point(x1, y1), new Point(x2, y2), new Point(x3, y3), true);

    private static Geometry Finish(PathFigure figure)
    {
        var geometry = new PathGeometry();
        geometry.Figures.Add(figure);
        geometry.Freeze();
        return geometry;
    }
}
