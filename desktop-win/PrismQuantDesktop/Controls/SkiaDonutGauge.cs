using Avalonia;
using Avalonia.Controls;
using Avalonia.Media;
using Avalonia.Platform;
using Avalonia.Rendering.SceneGraph;
using Avalonia.Skia;
using Avalonia.Threading;
using SkiaSharp;

namespace PrismQuantDesktop.Controls;

public sealed record DonutSlice(string Label, double Value, string DetailText, Color Color);

/// <summary>
/// 120fps 纯 Skia GPU 真亚克力环形配置图 & 系统健康度仪表环：
/// - 左侧高精抗锯齿环形扇区 + 中心主副大字汇总
/// - 右侧自适应图例（色点 + 类别 + 占比/金额）
/// </summary>
public sealed class SkiaDonutGauge : Control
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

    private List<DonutSlice> _slices = [];
    private string _centerTitle = "--";
    private string _centerSub = "";
    private bool _isLight;

    public bool ShowLegend { get; set; } = true;
    public bool IsLightTheme { get => _isLight; set { _isLight = value; InvalidateVisual(); } }

    public SkiaDonutGauge()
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

    public void SetData(IEnumerable<DonutSlice> slices, string centerTitle, string centerSub)
    {
        _slices = slices?.Where(s => s.Value > 0).ToList() ?? [];
        _centerTitle = centerTitle ?? "--";
        _centerSub = centerSub ?? "";
        InvalidateVisual();
    }

    public override void Render(DrawingContext context)
    {
        base.Render(context);
        if (Bounds.Width < 30 || Bounds.Height < 30) return;
        context.Custom(new DonutDrawOp(new Rect(0, 0, Bounds.Width, Bounds.Height), _slices, _centerTitle, _centerSub, ShowLegend, _isLight));
    }

    private sealed class DonutDrawOp(
        Rect bounds,
        List<DonutSlice> slices,
        string centerTitle,
        string centerSub,
        bool showLegend,
        bool isLight) : ICustomDrawOperation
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

            SKColor txtPrimary = isLight ? new SKColor(0x0F, 0x17, 0x2A) : new SKColor(0xF8, 0xFA, 0xFC);
            SKColor txtMuted = isLight ? new SKColor(0x64, 0x74, 0x8B) : new SKColor(0x94, 0xA3, 0xB8);
            SKColor trackCol = isLight ? new SKColor(0x0F, 0x17, 0x2A, 0x14) : new SKColor(0xFF, 0xFF, 0xFF, 0x14);

            bool sideLegend = showLegend && w >= 220f && slices.Count > 0;
            float donutAreaW = sideLegend ? Math.Min(h + 18f, w * 0.44f) : w;
            float cx = donutAreaW * 0.5f;
            float cy = h * 0.5f;
            float radius = Math.Max(22f, Math.Min(donutAreaW, h) * 0.40f);
            float strokeW = Math.Clamp(radius * 0.28f, 9f, 16f);

            using var trackP = new SKPaint { Color = trackCol, Style = SKPaintStyle.Stroke, StrokeWidth = strokeW, IsAntialias = true };
            c.DrawCircle(cx, cy, radius, trackP);

            double total = slices.Sum(s => s.Value);
            if (total > 0)
            {
                float startDeg = -90f;
                float gapDeg = slices.Count > 1 ? 2.5f : 0f;
                var arcRect = new SKRect(cx - radius, cy - radius, cx + radius, cy + radius);

                foreach (var sl in slices)
                {
                    float sweep = (float)(sl.Value / total * 360.0) - gapDeg;
                    if (sweep <= 0.5f) sweep = 0.5f;
                    var col = new SKColor(sl.Color.R, sl.Color.G, sl.Color.B, 0xEB);
                    using var arcP = new SKPaint
                    {
                        Color = col,
                        Style = SKPaintStyle.Stroke,
                        StrokeWidth = strokeW,
                        StrokeCap = slices.Count == 1 ? SKStrokeCap.Round : SKStrokeCap.Butt,
                        IsAntialias = true,
                    };
                    using var path = new SKPath();
                    path.AddArc(arcRect, startDeg, sweep);
                    c.DrawPath(path, arcP);
                    startDeg += sweep + gapDeg;
                }
            }

            // 中心标题与副标题
            float titleSize = Math.Clamp(radius * 0.34f, 12f, 18f);
            using var tPaint = KlineChartControl.MakeTextPaint(UiSemiBold, titleSize, txtPrimary, SKTextAlign.Center);
            using var sPaint = KlineChartControl.MakeTextPaint(UiRegular, 10.2f, txtMuted, SKTextAlign.Center);
            c.DrawText(centerTitle, cx, cy + (string.IsNullOrEmpty(centerSub) ? 5f : 1f), tPaint);
            if (!string.IsNullOrEmpty(centerSub))
                c.DrawText(centerSub, cx, cy + 16f, sPaint);

            // 右侧图例明细
            if (sideLegend)
            {
                float lx = donutAreaW + 8f;
                float lw = Math.Max(72f, w - lx - 10f);
                int maxRows = Math.Min(slices.Count, Math.Max(1, (int)((h - 12f) / 24f)));
                float blockH = maxRows * 24f;
                float startY = Math.Max(12f, (h - blockH) * 0.5f) + 14f;

                using var lPaint = KlineChartControl.MakeTextPaint(UiRegular, 11f, txtPrimary);
                using var dPaint = KlineChartControl.MakeTextPaint(UiSemiBold, 11f, txtMuted, SKTextAlign.Right);

                for (int i = 0; i < maxRows; i++)
                {
                    var sl = slices[i];
                    float y = startY + i * 24f;
                    using var dotP = new SKPaint { Color = new SKColor(sl.Color.R, sl.Color.G, sl.Color.B), IsAntialias = true };
                    c.DrawRoundRect(new SKRect(lx, y - 8f, lx + 8f, y), 2.5f, 2.5f, dotP);
                    float valW = dPaint.MeasureText(sl.DetailText);
                    float maxLblW = Math.Max(28f, lw - valW - 18f);
                    string lbl = sl.Label;
                    while (lbl.Length > 1 && lPaint.MeasureText(lbl) > maxLblW) lbl = lbl[..^1];
                    c.DrawText(lbl, lx + 13f, y, lPaint);
                    c.DrawText(sl.DetailText, lx + lw, y, dPaint);
                }
            }
        }
    }
}
