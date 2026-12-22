using System.Diagnostics;
using System.Globalization;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Input;
using Avalonia.Media;
using Avalonia.Platform;
using Avalonia.Rendering.SceneGraph;
using Avalonia.Skia;
using Avalonia.Threading;
using PrismQuantDesktop.Services;
using SkiaSharp;

namespace PrismQuantDesktop.Controls;

public sealed record ChartSeries(string Name, Color Color, IReadOnlyList<double> Values, bool FillArea = false);

/// <summary>
/// 纯 Avalonia Skia GPU 120fps 真亚克力净值/研究折线图控件：
/// - 共享主窗口 WinUIComposition 视觉树，100% 穿透 Win11 原生亚克力毛玻璃
/// - 首尾像素 100% 贴边锁死（左右零多余留白）、单序列柔光渐变面积、多序列对比、OOS 样本外区间带、悬停发光圆点与原生磨砂加载遮罩
/// </summary>
public sealed class LineChartControl : Control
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

    private List<ChartSeries> _series = [];
    private List<string> _labels = [];
    private int _oosStartIdx = -1;
    private string _valuePrefix = "";
    private string _valueSuffix = "";

    private bool _isLightTheme;
    private bool _isGlassBackdrop = true;

    private bool _loading;
    private string _loadingText = "正在加载数据…";
    private readonly DispatcherTimer _spinTimer;
    private readonly Stopwatch _spinWatch = Stopwatch.StartNew();
    private double _spinStartSec;

    private bool _isHovering;
    private Point _hoverPt;

    public bool IsLightTheme
    {
        get => _isLightTheme;
        set { _isLightTheme = value; InvalidateVisual(); }
    }

    public bool IsGlassBackdrop
    {
        get => _isGlassBackdrop;
        set { _isGlassBackdrop = value; InvalidateVisual(); }
    }

    public string EmptyText { get; set; } = "暂无净值曲线数据";

    public LineChartControl()
    {
        ClipToBounds = true;
        Cursor = new Cursor(StandardCursorType.Cross);
        _spinTimer = new DispatcherTimer(TimeSpan.FromMilliseconds(33), DispatcherPriority.Render, OnSpinTick);

        DetachedFromVisualTree += (_, _) =>
        {
            GlobalFontChanged -= OnGlobalFontChanged;
            _spinTimer.Stop();
        };
        AttachedToVisualTree += (_, _) =>
        {
            GlobalFontChanged -= OnGlobalFontChanged;
            GlobalFontChanged += OnGlobalFontChanged;
            if (_loading) _spinTimer.Start();
            InvalidateVisual();
        };
    }

    private void OnSpinTick(object? sender, EventArgs e)
    {
        if (!_loading) { _spinTimer.Stop(); return; }
        // 门禁：不可见 / 窗口失焦 / 最小化时不重绘并降到 300ms 休眠节拍；加载超过 90s 视为悬挂自动熄火
        if (_spinWatch.Elapsed.TotalSeconds - _spinStartSec > 90) { _loading = false; _spinTimer.Stop(); InvalidateVisual(); return; }
        if (!UiActivityGate.Pass(this, _spinTimer, 33)) return;
        InvalidateVisual();
    }

    private void OnGlobalFontChanged() => Dispatcher.UIThread.Post(InvalidateVisual);

    public void ApplyFont(string _) => InvalidateVisual();

    public void SetLoading(bool loading, string? text = null)
    {
        _loading = loading;
        if (!string.IsNullOrWhiteSpace(text)) _loadingText = text;
        if (_loading) { _spinStartSec = _spinWatch.Elapsed.TotalSeconds; _spinTimer.Start(); }
        else _spinTimer.Stop();
        InvalidateVisual();
    }

    public void SetData(List<ChartSeries> series, List<string>? xLabels = null, int oosStartIdx = -1, string prefix = "", string suffix = "")
    {
        _series = series ?? [];
        _labels = xLabels ?? [];
        _oosStartIdx = oosStartIdx;
        _valuePrefix = prefix ?? "";
        _valueSuffix = suffix ?? "";
        _loading = false;
        _spinTimer.Stop();
        InvalidateVisual();
    }

    protected override void OnPointerMoved(PointerEventArgs e)
    {
        base.OnPointerMoved(e);
        _hoverPt = e.GetPosition(this);
        _isHovering = true;
        InvalidateVisual();
    }

    protected override void OnPointerExited(PointerEventArgs e)
    {
        base.OnPointerExited(e);
        _isHovering = false;
        InvalidateVisual();
    }

    public override void Render(DrawingContext context)
    {
        base.Render(context);
        if (Bounds.Width < 10 || Bounds.Height < 10) return;

        var snap = new LineRenderState
        {
            Bounds = new Rect(0, 0, Bounds.Width, Bounds.Height),
            Series = _series,
            Labels = _labels,
            OosStartIdx = _oosStartIdx,
            Prefix = _valuePrefix,
            Suffix = _valueSuffix,
            EmptyText = EmptyText,
            IsLight = _isLightTheme,
            IsGlass = _isGlassBackdrop,
            IsHovering = _isHovering,
            HoverPt = _hoverPt,
            Loading = _loading,
            LoadingText = _loadingText,
            SpinAngleDeg = (float)((_spinWatch.Elapsed.TotalSeconds * 340.0) % 360.0),
        };
        context.Custom(new LineDrawOp(snap));
    }

    private sealed class LineRenderState
    {
        public Rect Bounds;
        public required List<ChartSeries> Series;
        public required List<string> Labels;
        public int OosStartIdx;
        public string Prefix = "";
        public string Suffix = "";
        public string EmptyText = "";
        public bool IsLight;
        public bool IsGlass;
        public bool IsHovering;
        public Point HoverPt;
        public bool Loading;
        public string LoadingText = "";
        public float SpinAngleDeg;
    }

    private sealed class LineDrawOp(LineRenderState s) : ICustomDrawOperation
    {
        public Rect Bounds => s.Bounds;
        public void Dispose() { }
        public bool Equals(ICustomDrawOperation? other) => false;
        public bool HitTest(Point p) => s.Bounds.Contains(p);

        public void Render(ImmediateDrawingContext context)
        {
            if (s.Bounds.Width < 16 || s.Bounds.Height < 16) return;
            var leaseFeature = context.TryGetFeature<ISkiaSharpApiLeaseFeature>();
            if (leaseFeature == null) return;
            using var lease = leaseFeature.Lease();
            try { DrawAll(lease.SkCanvas, s); } catch { }
        }
    }

    private static void DrawAll(SKCanvas c, LineRenderState s)
    {
        float w = (float)s.Bounds.Width;
        float h = (float)s.Bounds.Height;

        SKColor bgCol = s.IsGlass
            ? (s.IsLight ? new SKColor(0xFF, 0xFF, 0xFF, 0x2C) : new SKColor(0x14, 0x16, 0x1C, 0x14))
            : (s.IsLight ? new SKColor(0xF8, 0xF8, 0xFA, 0xFF) : new SKColor(0x18, 0x18, 0x1B, 0xFF));
        SKColor gridCol = s.IsLight ? new SKColor(0x18, 0x18, 0x1B, 0x14) : new SKColor(0xFF, 0xFF, 0xFF, 0x12);
        SKColor axisBorderCol = s.IsLight ? new SKColor(0x18, 0x18, 0x1B, 0x26) : new SKColor(0xFF, 0xFF, 0xFF, 0x22);
        SKColor textCol = s.IsLight ? new SKColor(0x47, 0x55, 0x69, 0xFF) : new SKColor(0xB4, 0xBC, 0xC8, 0xFF);
        SKColor crossCol = s.IsLight ? new SKColor(0x00, 0x67, 0xC0, 0x8C) : new SKColor(0x60, 0xA5, 0xFA, 0x99);
        SKColor crossTagBg = s.IsLight ? new SKColor(0x00, 0x67, 0xC0, 0xFF) : new SKColor(0x25, 0x63, 0xEB, 0xFF);

        using var bgPaint = new SKPaint { Color = bgCol, Style = SKPaintStyle.Fill };
        c.DrawRect(0, 0, w, h, bgPaint);

        using var axisPaint = KlineChartControl.MakeTextPaint(UiRegular, 11f, textCol);
        using var boldPaint = KlineChartControl.MakeTextPaint(UiSemiBold, 11f, SKColors.White);
        using var legendPaint = KlineChartControl.MakeTextPaint(UiSemiBold, 11.2f, textCol);

        int maxLen = 0;
        double minV = double.MaxValue, maxV = double.MinValue;
        foreach (var ser in s.Series)
        {
            if (ser.Values == null) continue;
            if (ser.Values.Count > maxLen) maxLen = ser.Values.Count;
            foreach (double v in ser.Values)
            {
                if (!double.IsFinite(v)) continue;
                if (v < minV) minV = v;
                if (v > maxV) maxV = v;
            }
        }

        if (maxLen == 0 || minV > maxV)
        {
            if (!s.Loading)
            {
                axisPaint.TextAlign = SKTextAlign.Center;
                c.DrawText(LocaleService.Tr(string.IsNullOrWhiteSpace(s.EmptyText) ? "暂无数据" : s.EmptyText), w * 0.5f, h * 0.5f, axisPaint);
            }
            if (s.Loading) KlineChartControl.DrawLoadingOverlay(c, w, h, s.IsLight, LocaleService.Tr(s.LoadingText), s.SpinAngleDeg);
            return;
        }

        if (Math.Abs(maxV - minV) < 1e-12)
        {
            double pad = Math.Max(1.0, Math.Abs(minV) * 0.01);
            minV -= pad;
            maxV += pad;
        }
        else
        {
            double pad = (maxV - minV) * 0.10;
            minV -= pad;
            maxV += pad;
        }

        string sampleMax = FmtVal(maxV, s.Prefix, s.Suffix);
        string sampleMin = FmtVal(minV, s.Prefix, s.Suffix);
        float rightW = Math.Clamp(Math.Max(axisPaint.MeasureText(sampleMax), axisPaint.MeasureText(sampleMin)) + 20f, 64f, 108f);
        float bottomH = 24f;
        float plotLeft = 6f;
        float plotRight = Math.Max(plotLeft + 40f, w - rightW);
        float plotW = plotRight - plotLeft;
        float plotTop = 26f;
        float plotBottom = Math.Max(plotTop + 30f, h - bottomH);
        float plotH = plotBottom - plotTop;

        // 首尾像素 100% 贴边锁死：i=0 严格落在 plotLeft，i=maxLen-1 严格落在 plotRight
        float XOf(int i) => maxLen <= 1 ? plotLeft + plotW * 0.5f : plotLeft + (float)(i / (double)(maxLen - 1) * plotW);
        float YOf(double v) => (float)(plotTop + (maxV - v) / (maxV - minV) * plotH);

        using var gridPaint = new SKPaint { Color = gridCol, StrokeWidth = 1f, IsAntialias = false };
        using var axisLinePaint = new SKPaint { Color = axisBorderCol, StrokeWidth = 1f, IsAntialias = false };

        // 1. 水平网格与右侧刻度
        double step = KlineChartControl.NiceStep(maxV - minV, Math.Max(3, (int)(plotH / 44f)));
        double firstTick = Math.Ceiling(minV / step) * step;
        axisPaint.TextAlign = SKTextAlign.Left;
        for (double v = firstTick; v <= maxV; v += step)
        {
            float y = MathF.Round(YOf(v)) + 0.5f;
            if (y < 14f || y > plotBottom - 4f) continue;
            c.DrawLine(0, y, plotRight, y, gridPaint);
            c.DrawText(FmtVal(v, s.Prefix, s.Suffix), plotRight + 8f, y + 4f, axisPaint);
        }

        // 2. 垂直网格与底部时间标签（首尾贴边并防重叠）
        int tickCount = Math.Clamp((int)(plotW / 140f), 3, 7);
        float lastLabelRight = -100f;
        for (int t = 0; t <= tickCount; t++)
        {
            int idx = maxLen <= 1 ? 0 : (int)Math.Round(t * (maxLen - 1) / (double)tickCount);
            float x = MathF.Round(XOf(idx)) + 0.5f;
            if (t > 0 && t < tickCount)
                c.DrawLine(x, 0, x, plotBottom, gridPaint);
            string lbl = idx < s.Labels.Count && !string.IsNullOrWhiteSpace(s.Labels[idx]) ? s.Labels[idx] : $"#{idx + 1}";
            float lw = axisPaint.MeasureText(lbl);
            float drawX = t == 0 ? Math.Max(plotLeft, x) : (t == tickCount ? Math.Min(plotRight - lw, x - lw) : x - lw * 0.5f);
            if (drawX > lastLabelRight + 8f)
            {
                c.DrawText(lbl, drawX, plotBottom + 16f, axisPaint);
                lastLabelRight = drawX + lw;
            }
        }

        // 轴边框
        c.DrawLine(plotRight + 0.5f, 0, plotRight + 0.5f, h, axisLinePaint);
        c.DrawLine(0, plotBottom + 0.5f, w, plotBottom + 0.5f, axisLinePaint);

        c.Save();
        c.ClipRect(new SKRect(0, 0, plotRight, plotBottom));

        // 3. OOS 样本外区间柔和紫蓝高亮带
        if (s.OosStartIdx > 0 && s.OosStartIdx < maxLen)
        {
            float ox = XOf(s.OosStartIdx);
            using var oosFill = new SKPaint { Color = new SKColor(0xA7, 0x8B, 0xFA, 0x1A), Style = SKPaintStyle.Fill };
            c.DrawRect(ox, 0, plotRight - ox, plotBottom, oosFill);
            using var oosLine = new SKPaint
            {
                Color = new SKColor(0xA7, 0x8B, 0xFA, 0x99),
                StrokeWidth = 1.1f,
                PathEffect = SKPathEffect.CreateDash([4f, 4f], 0),
            };
            c.DrawLine(ox, 0, ox, plotBottom, oosLine);
            boldPaint.Color = new SKColor(0xC4, 0xB5, 0xFD, 0xE6);
            boldPaint.TextAlign = SKTextAlign.Left;
            c.DrawText(LocaleService.Tr("OOS 样本外"), Math.Min(ox + 6f, plotRight - 66f), 16f, boldPaint);
        }

        // 4. 绘制各序列曲线与单序列渐变填充
        bool allowFill = s.Series.Count == 1;
        foreach (var ser in s.Series)
        {
            if (ser.Values == null || ser.Values.Count == 0) continue;
            var skCol = new SKColor(ser.Color.R, ser.Color.G, ser.Color.B, 0xFF);
            var pts = new List<SKPoint>(ser.Values.Count);
            for (int i = 0; i < ser.Values.Count; i++)
            {
                double v = ser.Values[i];
                if (!double.IsFinite(v)) continue;
                pts.Add(new SKPoint(XOf(i), YOf(v)));
            }
            if (pts.Count == 0) continue;

            if ((allowFill || ser.FillArea) && pts.Count >= 2)
            {
                using var area = new SKPath();
                area.MoveTo(pts[0].X, plotBottom);
                foreach (var p in pts) area.LineTo(p);
                area.LineTo(pts[^1].X, plotBottom);
                area.Close();

                using var shader = SKShader.CreateLinearGradient(
                    new SKPoint(0, plotTop),
                    new SKPoint(0, plotBottom),
                    [skCol.WithAlpha(0x4C), skCol.WithAlpha(0x04)],
                    null,
                    SKShaderTileMode.Clamp);
                using var fillP = new SKPaint { Shader = shader, Style = SKPaintStyle.Fill, IsAntialias = true };
                c.DrawPath(area, fillP);
            }

            if (pts.Count >= 2)
            {
                using var linePath = new SKPath();
                linePath.MoveTo(pts[0]);
                for (int i = 1; i < pts.Count; i++) linePath.LineTo(pts[i]);
                using var lineP = new SKPaint
                {
                    Color = skCol,
                    Style = SKPaintStyle.Stroke,
                    StrokeWidth = 2.0f,
                    StrokeJoin = SKStrokeJoin.Round,
                    StrokeCap = SKStrokeCap.Round,
                    IsAntialias = true,
                };
                c.DrawPath(linePath, lineP);
            }
            else
            {
                using var dotP = new SKPaint { Color = skCol, Style = SKPaintStyle.Fill, IsAntialias = true };
                c.DrawCircle(pts[0], 3.5f, dotP);
            }
        }

        // 5. 主序列最新值水平虚线
        ChartSeries? primary = s.Series.FirstOrDefault(x => x.Values != null && x.Values.Count > 0);
        float lastValY = -100f;
        double lastVal = 0;
        SKColor primaryCol = new(0x38, 0xBD, 0xF8);
        if (primary != null)
        {
            primaryCol = new SKColor(primary.Color.R, primary.Color.G, primary.Color.B, 0xFF);
            for (int i = primary.Values.Count - 1; i >= 0; i--)
            {
                if (double.IsFinite(primary.Values[i]))
                {
                    lastVal = primary.Values[i];
                    lastValY = MathF.Round(YOf(lastVal)) + 0.5f;
                    break;
                }
            }
            if (lastValY >= 0 && lastValY <= plotBottom)
            {
                using var dashP = new SKPaint
                {
                    Color = primaryCol.WithAlpha(0x99),
                    StrokeWidth = 1f,
                    PathEffect = SKPathEffect.CreateDash([3f, 3f], 0),
                };
                c.DrawLine(0, lastValY, plotRight, lastValY, dashP);
            }
        }

        // 6. 悬停十字光标与发光吸附数据点
        int hoverIdx = -1;
        float hoverX = 0;
        if (s.IsHovering && s.HoverPt.X >= 0 && s.HoverPt.X <= plotRight && s.HoverPt.Y >= 0 && s.HoverPt.Y <= plotBottom)
        {
            double norm = maxLen <= 1 ? 0 : Math.Clamp((s.HoverPt.X - plotLeft) / plotW, 0.0, 1.0);
            hoverIdx = Math.Clamp((int)Math.Round(norm * (maxLen - 1)), 0, maxLen - 1);
            hoverX = MathF.Round(XOf(hoverIdx)) + 0.5f;

            using var chP = new SKPaint
            {
                Color = crossCol,
                StrokeWidth = 1f,
                PathEffect = SKPathEffect.CreateDash([4f, 4f], 0),
            };
            c.DrawLine(hoverX, 0, hoverX, plotBottom, chP);

            foreach (var ser in s.Series)
            {
                if (ser.Values == null || hoverIdx >= ser.Values.Count) continue;
                double v = ser.Values[hoverIdx];
                if (!double.IsFinite(v)) continue;
                float py = YOf(v);
                var col = new SKColor(ser.Color.R, ser.Color.G, ser.Color.B, 0xFF);
                using var halo = new SKPaint { Color = col.WithAlpha(0x45), Style = SKPaintStyle.Fill, IsAntialias = true };
                using var core = new SKPaint { Color = col, Style = SKPaintStyle.Fill, IsAntialias = true };
                using var ring = new SKPaint { Color = SKColors.White, Style = SKPaintStyle.Stroke, StrokeWidth = 1.6f, IsAntialias = true };
                c.DrawCircle(hoverX, py, 7f, halo);
                c.DrawCircle(hoverX, py, 3.6f, core);
                c.DrawCircle(hoverX, py, 3.6f, ring);
            }
        }

        // 7. 左上角实时多序列图例（悬停显示对应点，未悬停显示最新点）
        int dispIdx = hoverIdx >= 0 ? hoverIdx : maxLen - 1;
        float lx = 10f;
        float ly = 16f;
        legendPaint.TextAlign = SKTextAlign.Left;
        foreach (var ser in s.Series)
        {
            if (ser.Values == null || ser.Values.Count == 0) continue;
            int idx = Math.Min(dispIdx, ser.Values.Count - 1);
            double v = ser.Values[idx];
            if (!double.IsFinite(v)) continue;
            var col = new SKColor(ser.Color.R, ser.Color.G, ser.Color.B, 0xFF);
            using var dotP = new SKPaint { Color = col, Style = SKPaintStyle.Fill, IsAntialias = true };
            c.DrawCircle(lx + 3.5f, ly - 3.5f, 3.3f, dotP);
            string txt = $"{LocaleService.Tr(ser.Name)} {FmtVal(v, s.Prefix, s.Suffix)}";
            legendPaint.Color = col;
            c.DrawText(txt, lx + 11f, ly, legendPaint);
            lx += legendPaint.MeasureText(txt) + 22f;
        }
        if (dispIdx >= 0 && dispIdx < s.Labels.Count && !string.IsNullOrWhiteSpace(s.Labels[dispIdx]))
        {
            axisPaint.TextAlign = SKTextAlign.Left;
            c.DrawText(s.Labels[dispIdx], lx, ly, axisPaint);
        }

        c.Restore();

        // 8. 右轴最新值高亮胶囊
        if (primary != null && lastValY >= 8f && lastValY <= plotBottom - 8f)
        {
            KlineChartControl.DrawAxisPill(c, plotRight + 3f, lastValY - 9.5f, rightW - 6f, 19f, primaryCol, SKColors.White, FmtVal(lastVal, s.Prefix, s.Suffix), boldPaint);
        }

        // 9. 底轴悬停时间胶囊
        if (hoverIdx >= 0 && hoverIdx < s.Labels.Count && !string.IsNullOrWhiteSpace(s.Labels[hoverIdx]))
        {
            string tsLbl = s.Labels[hoverIdx];
            float tw = Math.Max(64f, boldPaint.MeasureText(tsLbl) + 14f);
            float tx = Math.Clamp(hoverX - tw * 0.5f, 2f, Math.Max(2f, plotRight - tw - 2f));
            KlineChartControl.DrawAxisPill(c, tx, plotBottom + 2f, tw, 20f, crossTagBg, SKColors.White, tsLbl, boldPaint);
        }

        // 10. 原生 120fps 磨砂加载遮罩
        if (s.Loading)
            KlineChartControl.DrawLoadingOverlay(c, w, h, s.IsLight, s.LoadingText, s.SpinAngleDeg);
    }

    private static string FmtVal(double v, string prefix, string suffix)
    {
        if (!double.IsFinite(v)) return "--";
        double a = Math.Abs(v);
        string num = a >= 1000 ? v.ToString("N2", CultureInfo.InvariantCulture)
            : a >= 1 ? v.ToString("0.00", CultureInfo.InvariantCulture)
            : v.ToString("0.0000", CultureInfo.InvariantCulture);
        return $"{prefix}{num}{suffix}";
    }
}




