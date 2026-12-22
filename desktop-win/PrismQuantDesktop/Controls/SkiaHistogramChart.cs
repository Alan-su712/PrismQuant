using System.Globalization;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Input;
using Avalonia.Media;
using Avalonia.Platform;
using Avalonia.Rendering.SceneGraph;
using Avalonia.Skia;
using Avalonia.Threading;
using SkiaSharp;

namespace PrismQuantDesktop.Controls;

public sealed record HistogramBar(string Label, double Value, string? DisplayText = null, Color? Color = null);

/// <summary>
/// 120fps 纯 Skia GPU 真亚克力科研级柱图 / 双轴叠加图 / 分布直方图 / ACF 衰减曲线控件：
/// - 竖直正负双向柱图（Q1-Q5 五分位收益、Walk-Forward 各折收益）
/// - 双图层叠加：绿红柱 + 蓝线累计 IC（Rolling RankIC）、收益柱 + 橙色上涨概率折线双轴（Q1→Q5）
/// - 分布直方图：支持 P50 中位绿虚线标注与 Y 轴刻度
/// - ACF 衰减曲线模式：支持 0.5 水平金色虚线 + HL 半衰期标注
/// </summary>
public sealed class SkiaHistogramChart : Control
{
    private static SKTypeface UiRegular = SKTypeface.FromFamilyName("Microsoft YaHei UI", SKFontStyleWeight.Normal, SKFontStyleWidth.Normal, SKFontStyleSlant.Upright) ?? SKTypeface.Default;
    private static SKTypeface UiSemiBold = SKTypeface.FromFamilyName("Microsoft YaHei UI", SKFontStyleWeight.SemiBold, SKFontStyleWidth.Normal, SKFontStyleSlant.Upright) ?? SKTypeface.Default;
    private static event Action? GlobalFontChanged;

    public static void SetGlobalFont(string familyName, string? regularTtfPath, string? boldTtfPath)
    {
        try
        {
            SKTypeface? reg = (!string.IsNullOrEmpty(regularTtfPath) && System.IO.File.Exists(regularTtfPath))
                ? SKTypeface.FromFile(regularTtfPath)
                : SKTypeface.FromFamilyName(familyName, SKFontStyleWeight.Normal, SKFontStyleWidth.Normal, SKFontStyleSlant.Upright);
            SKTypeface? bold = (!string.IsNullOrEmpty(boldTtfPath) && System.IO.File.Exists(boldTtfPath))
                ? SKTypeface.FromFile(boldTtfPath)
                : SKTypeface.FromFamilyName(familyName, SKFontStyleWeight.SemiBold, SKFontStyleWidth.Normal, SKFontStyleSlant.Upright);
            if (reg != null) UiRegular = reg;
            if (bold != null) UiSemiBold = bold;
        }
        catch { }
        GlobalFontChanged?.Invoke();
    }

    private List<HistogramBar> _bars = [];
    private List<double> _overlay = [];
    private Color _overlayColor = Color.Parse("#F59E0B");
    private string _overlayLegend = "";
    private string _overlaySuffix = "";
    private bool _showOverlayPointLabels;
    private int _medianIndex = -1;
    private string _medianLabel = "";
    private double? _refLineVal;
    private string _refLineLabel = "";
    private Color _refLineColor = Color.Parse("#F59E0B");
    private bool _lineMode;
    private int _hoverIdx = -1;
    private bool _isLight;

    public string ValueSuffix { get; set; } = "";
    public bool ShowBarValues { get; set; } = true;
    public bool UseSignColor { get; set; } = true;
    public string EmptyText { get; set; } = "暂无柱图数据";
    public bool IsLightTheme { get => _isLight; set { _isLight = value; InvalidateVisual(); } }

    public SkiaHistogramChart()
    {
        ClipToBounds = true;
        AttachedToVisualTree += (_, _) =>
        {
            GlobalFontChanged -= OnFontChanged;
            GlobalFontChanged += OnFontChanged;
            InvalidateVisual();
        };
        DetachedFromVisualTree += (_, _) => GlobalFontChanged -= OnFontChanged;
    }

    private void OnFontChanged() => Dispatcher.UIThread.Post(InvalidateVisual);

    public void SetBars(IEnumerable<HistogramBar> bars, string? suffix = null)
    {
        _bars = bars?.ToList() ?? [];
        _overlay = [];
        _overlayLegend = "";
        _medianIndex = -1;
        _refLineVal = null;
        _lineMode = false;
        if (suffix != null) ValueSuffix = suffix;
        InvalidateVisual();
    }

    /// <summary>设置双图层：柱体 + 独立右轴叠加折线（例如 Q1-Q5 收益柱+橙色上涨概率折线，或 Rolling IC 绿红柱+蓝色累计曲线）。</summary>
    public void SetBarsWithOverlay(
        IEnumerable<HistogramBar> bars,
        IEnumerable<double> overlayValues,
        Color overlayColor,
        string overlayLegend,
        string? barSuffix = null,
        string overlaySuffix = "",
        bool showOverlayPointLabels = false)
    {
        _bars = bars?.ToList() ?? [];
        _overlay = overlayValues?.ToList() ?? [];
        _overlayColor = overlayColor;
        _overlayLegend = overlayLegend;
        _overlaySuffix = overlaySuffix;
        _showOverlayPointLabels = showOverlayPointLabels;
        _medianIndex = -1;
        _refLineVal = null;
        _lineMode = false;
        if (barSuffix != null) ValueSuffix = barSuffix;
        InvalidateVisual();
    }

    /// <summary>设置带 P50 中位参考虚线的分布直方图。</summary>
    public void SetDistribution(IEnumerable<HistogramBar> bars, int medianIndex, string medianLabel)
    {
        _bars = bars?.ToList() ?? [];
        _overlay = [];
        _overlayLegend = "";
        _medianIndex = medianIndex;
        _medianLabel = medianLabel;
        _refLineVal = null;
        _lineMode = false;
        ShowBarValues = false;
        UseSignColor = false;
        InvalidateVisual();
    }

    /// <summary>设置多滞后自相关（ACF）衰减曲线与 0.5 半衰期水平虚线。</summary>
    public void SetDecayLine(IEnumerable<HistogramBar> points, double refLineVal, string refLineLabel)
    {
        _bars = points?.ToList() ?? [];
        _overlay = [];
        _overlayLegend = "";
        _medianIndex = -1;
        _refLineVal = refLineVal;
        _refLineLabel = refLineLabel;
        _refLineColor = Color.Parse("#F59E0B");
        _lineMode = true;
        ShowBarValues = false;
        InvalidateVisual();
    }

    protected override void OnPointerMoved(PointerEventArgs e)
    {
        base.OnPointerMoved(e);
        if (_bars.Count == 0) return;
        var p = e.GetPosition(this);
        double padL = 38;
        double padR = _overlay.Count > 0 ? 42 : 12;
        double plotW = Math.Max(20, Bounds.Width - padL - padR);
        int idx = (int)Math.Floor((p.X - padL) / (plotW / _bars.Count));
        if (idx < 0 || idx >= _bars.Count) idx = -1;
        if (idx != _hoverIdx) { _hoverIdx = idx; InvalidateVisual(); }
    }

    protected override void OnPointerExited(PointerEventArgs e)
    {
        base.OnPointerExited(e);
        if (_hoverIdx != -1) { _hoverIdx = -1; InvalidateVisual(); }
    }

    public override void Render(DrawingContext context)
    {
        base.Render(context);
        if (Bounds.Width < 20 || Bounds.Height < 20) return;
        context.Custom(new HistDrawOp(
            new Rect(0, 0, Bounds.Width, Bounds.Height),
            _bars, _overlay, _overlayColor, _overlayLegend, _overlaySuffix, _showOverlayPointLabels,
            _medianIndex, _medianLabel, _refLineVal, _refLineLabel, _refLineColor, _lineMode,
            _hoverIdx, ValueSuffix, ShowBarValues, UseSignColor, EmptyText, _isLight));
    }

    private sealed class HistDrawOp(
        Rect bounds, List<HistogramBar> bars, List<double> overlay, Color overlayColor, string overlayLegend, string overlaySuffix, bool showOverlayPts,
        int medianIdx, string medianLabel, double? refVal, string refLabel, Color refCol, bool lineMode,
        int hoverIdx, string suffix, bool showVals, bool signCol, string emptyText, bool isLight) : ICustomDrawOperation
    {
        public Rect Bounds => bounds;
        public void Dispose() { }
        public bool Equals(ICustomDrawOperation? other) => false;
        public bool HitTest(Point p) => bounds.Contains(p);

        public void Render(ImmediateDrawingContext context)
        {
            var leaseFeature = context.TryGetFeature<ISkiaSharpApiLeaseFeature>();
            if (leaseFeature == null) return;
            using var lease = leaseFeature.Lease();
            var c = lease.SkCanvas;
            float w = (float)bounds.Width;
            float h = (float)bounds.Height;
            if (w < 24f || h < 24f) return;

            SKColor txtM = isLight ? new SKColor(0x64, 0x74, 0x8B) : new SKColor(0x94, 0xA3, 0xB8);
            SKColor txtP = isLight ? new SKColor(0x0F, 0x17, 0x2A) : new SKColor(0xF1, 0xF5, 0xF9);
            SKColor axisCol = isLight ? new SKColor(0x0F, 0x17, 0x2A, 0x2A) : new SKColor(0xFF, 0xFF, 0xFF, 0x22);
            SKColor gridCol = isLight ? new SKColor(0x0F, 0x17, 0x2A, 0x12) : new SKColor(0xFF, 0xFF, 0xFF, 0x10);
            SKColor gainCol = new(0x22, 0xC5, 0x5E, 0xDC);
            SKColor lossCol = new(0xEF, 0x44, 0x44, 0xDC);
            SKColor blueCol = new(0x4F, 0x86, 0xF7, 0xDF);
            SKColor ovCol = new(overlayColor.R, overlayColor.G, overlayColor.B, 0xF2);

            using var lblP = KlineChartControl.MakeTextPaint(UiRegular, 9.8f, txtM, SKTextAlign.Center);
            using var axisLblP = KlineChartControl.MakeTextPaint(UiRegular, 9.5f, txtM, SKTextAlign.Right);
            using var valP = KlineChartControl.MakeTextPaint(UiSemiBold, 9.8f, txtP, SKTextAlign.Center);

            if (bars.Count == 0)
            {
                c.DrawText(emptyText, w * 0.5f, h * 0.5f + 4f, lblP);
                return;
            }

            bool hasOv = overlay.Count >= 2;
            double minV = lineMode ? -0.5 : 0;
            double maxV = lineMode ? 1.05 : 0;
            foreach (var b in bars)
            {
                if (!double.IsFinite(b.Value)) continue;
                if (b.Value < minV) minV = b.Value;
                if (b.Value > maxV) maxV = b.Value;
            }
            if (Math.Abs(maxV - minV) < 1e-9) { maxV = 1.0; minV = 0.0; }
            double padSpan = (maxV - minV) * 0.08;
            if (!lineMode && minV >= 0) { maxV += padSpan; }
            else if (!lineMode) { maxV += padSpan; minV -= padSpan; }

            float padL = 38f;
            float padR = hasOv ? 44f : 12f;
            float padT = string.IsNullOrEmpty(overlayLegend) && string.IsNullOrEmpty(medianLabel) ? 18f : 24f;
            float padB = 22f;
            float plotW = Math.Max(20f, w - padL - padR);
            float plotH = Math.Max(24f, h - padT - padB);
            double span = maxV - minV;
            float YOf(double v) => (float)(padT + (maxV - v) / span * plotH);
            float zeroY = MathF.Round(YOf(0)) + 0.5f;

            // 背景网格线 + 左 Y 轴 3 档刻度
            using var gridP = new SKPaint { Color = gridCol, StrokeWidth = 1f, IsAntialias = false };
            using var axisP = new SKPaint { Color = axisCol, StrokeWidth = 1f, IsAntialias = false };
            double[] yTicks = minV < 0 ? [maxV, 0, minV] : [maxV, maxV * 0.5, 0];
            foreach (var yv in yTicks)
            {
                float yy = MathF.Round(YOf(yv)) + 0.5f;
                c.DrawLine(padL, yy, w - padR, yy, Math.Abs(yv) < 1e-9 ? axisP : gridP);
                string yt = Math.Abs(yv) >= 100 ? yv.ToString("0", CultureInfo.InvariantCulture)
                    : (Math.Abs(yv) >= 10 ? yv.ToString("0.#", CultureInfo.InvariantCulture) : yv.ToString("0.##", CultureInfo.InvariantCulture));
                c.DrawText(yt + (suffix.Length <= 3 ? suffix : ""), padL - 5f, yy + 3.5f, axisLblP);
            }

            // 顶部叠加图例
            if (!string.IsNullOrEmpty(overlayLegend))
            {
                using var legDot = new SKPaint { Color = ovCol, Style = SKPaintStyle.Fill, IsAntialias = true };
                using var legTxt = KlineChartControl.MakeTextPaint(UiSemiBold, 9.6f, ovCol, SKTextAlign.Left);
                c.DrawCircle(padL + 6f, 11f, 3f, legDot);
                c.DrawText(overlayLegend, padL + 13f, 14.5f, legTxt);
            }

            float step = plotW / bars.Count;
            float barW = bars.Count > 40 ? Math.Max(1.8f, step * 0.82f) : Math.Clamp(step * 0.64f, 4f, 42f);
            int labelStride = Math.Max(1, (int)Math.Ceiling(44f / Math.Max(4f, step)));

            if (lineMode)
            {
                // ACF 0.5 参考虚线 + HL 标注
                if (refVal.HasValue)
                {
                    float ry = MathF.Round(YOf(refVal.Value)) + 0.5f;
                    var rc = new SKColor(refCol.R, refCol.G, refCol.B, 0xD8);
                    using var refP = new SKPaint { Color = rc, StrokeWidth = 1.2f, PathEffect = SKPathEffect.CreateDash([4f, 4f], 0), IsAntialias = true };
                    c.DrawLine(padL, ry, w - padR, ry, refP);
                    if (!string.IsNullOrEmpty(refLabel))
                    {
                        using var rt = KlineChartControl.MakeTextPaint(UiSemiBold, 9.8f, rc, SKTextAlign.Right);
                        c.DrawText(refLabel, w - padR - 4f, ry - 4f, rt);
                    }
                }

                // 折线 + 柔光面积 + 圆点
                using var linePath = new SKPath();
                var pts = new List<SKPoint>(bars.Count);
                for (int i = 0; i < bars.Count; i++)
                {
                    float cx = padL + (bars.Count == 1 ? plotW * 0.5f : (float)i / (bars.Count - 1) * plotW);
                    float cy = YOf(double.IsFinite(bars[i].Value) ? bars[i].Value : 0);
                    pts.Add(new SKPoint(cx, cy));
                    if (i == 0) linePath.MoveTo(cx, cy); else linePath.LineTo(cx, cy);
                }
                using var strokeP = new SKPaint { Color = new SKColor(0x60, 0xA5, 0xFA), StrokeWidth = 2.0f, Style = SKPaintStyle.Stroke, IsAntialias = true };
                using var dotP = new SKPaint { Color = new SKColor(0x93, 0xC5, 0xFD), Style = SKPaintStyle.Fill, IsAntialias = true };
                c.DrawPath(linePath, strokeP);
                for (int i = 0; i < pts.Count; i++)
                {
                    c.DrawCircle(pts[i].X, pts[i].Y, i == hoverIdx ? 4.5f : 3.0f, dotP);
                    if (i % labelStride == 0 || i == pts.Count - 1 || i == hoverIdx)
                    {
                        lblP.Color = i == hoverIdx ? txtP : txtM;
                        c.DrawText(bars[i].Label, pts[i].X, h - 6f, lblP);
                    }
                }
                return;
            }

            // 柱体渲染
            for (int i = 0; i < bars.Count; i++)
            {
                var b = bars[i];
                double v = double.IsFinite(b.Value) ? b.Value : 0;
                float cx = padL + i * step + step * 0.5f;
                float y = YOf(v);
                float top = Math.Min(zeroY, y);
                float bh = Math.Max(1.6f, Math.Abs(y - zeroY));
                bool hi = i == hoverIdx;

                SKColor col = b.Color.HasValue
                    ? new SKColor(b.Color.Value.R, b.Color.Value.G, b.Color.Value.B, hi ? (byte)0xFF : (byte)0xD8)
                    : (signCol ? (v >= 0 ? gainCol : lossCol) : blueCol);
                if (hi) col = col.WithAlpha(0xFF);

                var rect = new SKRect(cx - barW * 0.5f, top, cx + barW * 0.5f, top + bh);
                using var fp = new SKPaint { Color = col, Style = SKPaintStyle.Fill, IsAntialias = bars.Count <= 48 };
                if (bars.Count <= 36) c.DrawRoundRect(rect, 3f, 3f, fp);
                else c.DrawRect(rect, fp);

                if (showVals && (bars.Count <= 10 || hi))
                {
                    string vt = !string.IsNullOrEmpty(b.DisplayText) ? b.DisplayText : $"{(v >= 0 && signCol ? "+" : "")}{v.ToString("0.##", CultureInfo.InvariantCulture)}{suffix}";
                    valP.Color = signCol ? (v >= 0 ? gainCol.WithAlpha(0xFF) : lossCol.WithAlpha(0xFF)) : txtP;
                    float ty = v >= 0 ? Math.Max(14f, top - 4f) : Math.Min(h - padB - 2f, top + bh + 11f);
                    c.DrawText(vt, cx, ty, valP);
                }

                if (bars.Count <= 12 || i == 0 || i == bars.Count - 1 || i == bars.Count / 2 || i == bars.Count / 4 || i == (bars.Count * 3) / 4 || hi)
                {
                    if (!string.IsNullOrEmpty(b.Label))
                    {
                        lblP.Color = hi ? txtP : txtM;
                        c.DrawText(b.Label, cx, h - 6f, lblP);
                    }
                }
            }

            // P50 中位绿虚线标注（直方图）
            if (medianIdx >= 0 && medianIdx < bars.Count)
            {
                float mx = padL + medianIdx * step + step * 0.5f;
                var mc = new SKColor(0x22, 0xC5, 0x5E, 0xE6);
                using var mp = new SKPaint { Color = mc, StrokeWidth = 1.2f, PathEffect = SKPathEffect.CreateDash([3f, 3f], 0), IsAntialias = true };
                c.DrawLine(mx, padT - 2f, mx, h - padB, mp);
                if (!string.IsNullOrEmpty(medianLabel))
                {
                    using var mt = KlineChartControl.MakeTextPaint(UiSemiBold, 9.6f, mc, SKTextAlign.Center);
                    c.DrawText(medianLabel, Math.Clamp(mx, padL + 26f, w - padR - 26f), padT - 7f, mt);
                }
            }

            // 双图层叠加折线（独立右侧坐标轴）
            if (hasOv)
            {
                double oMin = double.MaxValue, oMax = double.MinValue;
                foreach (var ov in overlay)
                {
                    if (!double.IsFinite(ov)) continue;
                    if (ov < oMin) oMin = ov;
                    if (ov > oMax) oMax = ov;
                }
                if (oMin >= oMax) { oMin -= 1; oMax += 1; }
                double oPad = (oMax - oMin) * 0.14;
                oMin -= oPad; oMax += oPad;
                double oSpan = oMax - oMin;
                float OvY(double v) => (float)(padT + (oMax - v) / oSpan * plotH);

                using var ovPath = new SKPath();
                int cnt = Math.Min(bars.Count, overlay.Count);
                for (int i = 0; i < cnt; i++)
                {
                    float cx = padL + i * step + step * 0.5f;
                    float cy = OvY(double.IsFinite(overlay[i]) ? overlay[i] : oMin);
                    if (i == 0) ovPath.MoveTo(cx, cy); else ovPath.LineTo(cx, cy);
                }
                using var ovStroke = new SKPaint { Color = ovCol, StrokeWidth = 1.9f, Style = SKPaintStyle.Stroke, IsAntialias = true };
                c.DrawPath(ovPath, ovStroke);

                if (showOverlayPts || cnt <= 10)
                {
                    using var ovDot = new SKPaint { Color = ovCol, Style = SKPaintStyle.Fill, IsAntialias = true };
                    using var ovValP = KlineChartControl.MakeTextPaint(UiSemiBold, 9.5f, ovCol, SKTextAlign.Center);
                    for (int i = 0; i < cnt; i++)
                    {
                        float cx = padL + i * step + step * 0.5f;
                        float cy = OvY(overlay[i]);
                        c.DrawCircle(cx, cy, 3.0f, ovDot);
                        if (showOverlayPts)
                            c.DrawText($"{overlay[i].ToString("0.#", CultureInfo.InvariantCulture)}{overlaySuffix}", cx, Math.Max(padT + 9f, cy - 6f), ovValP);
                    }
                }

                // 右 Y 轴上下端点刻度
                using var rightLbl = KlineChartControl.MakeTextPaint(UiRegular, 9.2f, ovCol, SKTextAlign.Left);
                c.DrawText($"{oMax.ToString("0.#", CultureInfo.InvariantCulture)}{overlaySuffix}", w - padR + 5f, padT + 8f, rightLbl);
                c.DrawText($"{oMin.ToString("0.#", CultureInfo.InvariantCulture)}{overlaySuffix}", w - padR + 5f, h - padB, rightLbl);
            }
        }
    }
}
