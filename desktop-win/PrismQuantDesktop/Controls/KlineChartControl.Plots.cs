using SkiaSharp;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Controls;

public sealed partial class KlineChartControl
{
    internal const int HistoryLimit = 32000;
    internal enum Plot { Candles, Bars, Hollow, Volume, Line, Markers, Step, Area, Hlc, Baseline, Columns, Range }
    [Flags] internal enum Extras { None, Ma5, Ma60, Vwma20 = 4, Channel = 8 }
    internal Plot PlotStyle { get; set; }
    internal Extras Studies { get; set; }
    internal CandleBar? Tail => _bars.Count == 0 ? null : _bars[^1];
    internal long FirstTime => _bars.Count == 0 ? 0 : _bars[0].Ts;
    internal long LastTime => _bars.Count == 0 ? 0 : _bars[^1].Ts;
    internal IEnumerable<CandleBar> After(long timestamp) => _bars.Where(b => b.Ts > timestamp);
    internal event Action? Earlier;
    private void RequestOlder()
    {
        if (_bars.Count + _rightOffset - _visibleCount < 30 && _bars.Count < HistoryLimit)
            Earlier?.Invoke();
    }

    internal void Prepend(List<CandleBar> older)
    {
        if (_bars.Count == 0 || older.Count == 0 || older[^1].Ts >= FirstTime) return;
        _bars = [.. older.TakeLast(HistoryLimit - _bars.Count), .. _bars];
        RecomputeIndicators();
        RefreshCursor();
        InvalidateVisual();
    }

    private static void DrawAlternative(SKCanvas canvas, KlineRenderState s, int start, int end,
        Func<double, float> x, Func<double, float> y, float width, double maxVolume, SKColor gain, SKColor loss)
    {
        using var pen = new SKPaint { IsAntialias = true, StrokeWidth = 1.5f };
        float bottom = y(s.Bars[start].Low);
        for (int i = start + 1; i <= end; i++) bottom = Math.Max(bottom, y(s.Bars[i].Low));
        float baseline = y(s.Bars[start].Close);
        var ink = WorkstationTheme.Accent.Ink(s.IsLight);
        using var fill = new SKPath();
        for (int i = start; i <= end; i++)
        {
            var b = s.Bars[i];
            float cx = x(i), close = y(b.Close), open = y(b.Open), high = y(b.High), low = y(b.Low);
            bool up = b.Close >= b.Open;
            pen.Color = up ? gain : loss;
            pen.Style = SKPaintStyle.Stroke;
            float r = width / 2;
            switch (s.Style)
            {
                case Plot.Bars:
                    canvas.DrawLine(cx, high, cx, low, pen);
                    canvas.DrawLine(cx-r, open, cx, open, pen);
                    canvas.DrawLine(cx, close, cx+r, close, pen);
                    break;
                case Plot.Hollow:
                case Plot.Volume:
                    if (s.Style == Plot.Volume && maxVolume > 0)
                        r *= .2f + .8f * (float)Math.Sqrt(b.Volume / maxVolume);
                    float top = Math.Min(open, close), foot = Math.Max(open, close);
                    canvas.DrawLine(cx, high, cx, top, pen);
                    canvas.DrawLine(cx, foot, cx, low, pen);
                    if (!up || s.Style == Plot.Volume) pen.Style = SKPaintStyle.Fill;
                    canvas.DrawRect(cx-r, top, r*2, Math.Max(1, foot-top), pen);
                    break;
                case Plot.Range:
                case Plot.Columns:
                    pen.Style = SKPaintStyle.Fill;
                    float a = s.Style == Plot.Range ? high : close;
                    canvas.DrawRect(cx-r, a, r*2, Math.Max(1, (s.Style == Plot.Range ? low : bottom)-a), pen);
                    break;
                default:
                    pen.Color = ink;
                    if (s.Style == Plot.Markers || i == start || s.Gap(i))
                        canvas.DrawCircle(cx, close, 2, pen);
                    if (i == start || s.Gap(i)) continue;
                    var prev = s.Bars[i-1];
                    float left = x(i-1), last = y(prev.Close);
                    if (s.Style is Plot.Area or Plot.Hlc or Plot.Baseline)
                    {
                        if (s.Style == Plot.Baseline) pen.Color = close <= baseline ? gain : loss;
                        bool band = s.Style == Plot.Hlc;
                        float floor = s.Style == Plot.Baseline ? baseline : bottom;
                        fill.Rewind();
                        fill.MoveTo(left, band ? y(prev.High) : last);
                        fill.LineTo(cx, band ? high : close);
                        fill.LineTo(cx, band ? low : floor);
                        fill.LineTo(left, band ? y(prev.Low) : floor);
                        fill.Close();
                        var color = pen.Color;
                        pen.Color = color.WithAlpha(52);
                        pen.Style = SKPaintStyle.Fill;
                        canvas.DrawPath(fill, pen);
                        pen.Style = SKPaintStyle.Stroke;
                        pen.Color = color;
                    }
                    if (s.Style == Plot.Step) canvas.DrawLine(left, last, cx, last, pen);
                    canvas.DrawLine(s.Style == Plot.Step ? cx : left, last, cx, close, pen);
                    break;
            }
        }
    }

    private static void DrawStudies(SKCanvas canvas, SKPaint pen, KlineRenderState s, int first, int last,
        Func<double, float> x, Func<double, float> y)
    {
        void Series(Extras flag, int count, SKColor color, bool lower = false)
        {
            if (!s.Studies.HasFlag(flag)) return;
            float? prior = null;
            pen.Color = color;
            pen.StrokeWidth = 1.25f;
            for (int i = Math.Max(first, count-1); i <= last; i++)
            {
                double sum = 0, weight = 0, extreme = lower ? double.MaxValue : double.MinValue;
                for (int j = i-count+1; j <= i; j++)
                {
                    var b = s.Bars[j];
                    if (flag == Extras.Channel) extreme = lower ? Math.Min(extreme, b.Low) : Math.Max(extreme, b.High);
                    else
                    {
                        double w = flag == Extras.Vwma20 ? b.Volume : 1;
                        sum += b.Close * w;
                        weight += w;
                    }
                }
                if (flag != Extras.Channel && weight == 0) { prior = null; continue; }
                float now = y(flag == Extras.Channel ? extreme : sum / weight);
                if (prior.HasValue && !s.Gap(i)) canvas.DrawLine(x(i-1), prior.Value, x(i), now, pen);
                prior = now;
            }
        }
        Series(Extras.Ma5, 5, WorkstationTheme.Gain.Ink(s.IsLight));
        Series(Extras.Ma60, 60, WorkstationTheme.Loss.Ink(s.IsLight));
        Series(Extras.Vwma20, 20, WorkstationTheme.Accent.Ink(s.IsLight));
        Series(Extras.Channel, 20, Ma20Color.WithAlpha(150));
        Series(Extras.Channel, 20, Ma20Color.WithAlpha(150), true);
    }
}
