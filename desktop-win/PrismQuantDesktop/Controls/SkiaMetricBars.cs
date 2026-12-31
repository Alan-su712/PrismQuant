using Avalonia;
using Avalonia.Controls;
using Avalonia.Media;
using Avalonia.Platform;
using Avalonia.Rendering.SceneGraph;
using Avalonia.Skia;
using Avalonia.Threading;
using PrismQuantDesktop.Services;
using SkiaSharp;

namespace PrismQuantDesktop.Controls;

public sealed record MetricBarItem(
    string Label,
    double Value,
    string ValueText,
    double SecondaryValue = double.NaN,
    string SecondaryText = "",
    Color? Accent = null);

/// <summary>
/// 120fps 纯 Skia GPU 真亚克力水平柱状图控件：
/// - Bidirectional=true：以零轴为中心的正负双向瀑布条形图（行业涨跌幅贡献、收益归因、因子 IC）
/// - Bidirectional=false：单条或双条对比水平柱图（如头寸权重 vs 风险贡献、风险限额监控）
/// </summary>
public sealed class SkiaMetricBars : Control
{
    private static SKTypeface UiRegular = SKTypeface.FromFamilyName("Microsoft YaHei UI", SKFontStyleWeight.Normal, SKFontStyleWidth.Normal, SKFontStyleSlant.Upright) ?? SKTypeface.Default;
    private static SKTypeface UiSemiBold = SKTypeface.FromFamilyName("Microsoft YaHei UI", SKFontStyleWeight.SemiBold, SKFontStyleWidth.Normal, SKFontStyleSlant.Upright) ?? SKTypeface.Default;
    private static event Action? GlobalFontChanged;

    internal static void SetGlobalFont(SKTypeface? reg, SKTypeface? bold)
    {
        if (reg != null) UiRegular = reg;
        if (bold != null) UiSemiBold = bold;
        GlobalFontChanged?.Invoke();
    }

    private List<MetricBarItem> _items = [];
    internal int ItemCount => _items.Count;
    private bool _isLight;

    public bool Bidirectional { get; set; }
    public double MinimumScale { get; init; }
    public string PrimaryLegend { get; set; } = "";
    public string SecondaryLegend { get; set; } = "";
    public string EmptyText { get; set; } = "暂无指标数据";
    public bool IsLightTheme { get => _isLight; set { _isLight = value; InvalidateVisual(); } }

    public SkiaMetricBars()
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

    public void SetItems(IEnumerable<MetricBarItem> items)
    {
        _items = items?.ToList() ?? [];
        InvalidateVisual();
    }

    public override void Render(DrawingContext context)
    {
        base.Render(context);
        if (Bounds.Width < 20 || Bounds.Height < 20) return;
        context.Custom(new MetricBarsDrawOp(new Rect(0, 0, Bounds.Width, Bounds.Height), _items, Bidirectional, PrimaryLegend, SecondaryLegend, EmptyText, _isLight, MinimumScale));
    }

    private sealed class MetricBarsDrawOp(
        Rect bounds,
        List<MetricBarItem> items,
        bool bidirectional,
        string priLegend,
        string secLegend,
        string emptyText,
        bool isLight, double minimumScale) : ICustomDrawOperation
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
            if (w < 20f || h < 20f) return;

            SKColor txtPrimary = isLight ? new SKColor(0x1E, 0x29, 0x3B) : new SKColor(0xE2, 0xE8, 0xF0);
            SKColor txtMuted = isLight ? new SKColor(0x64, 0x74, 0x8B) : new SKColor(0x94, 0xA3, 0xB8);
            SKColor trackCol = isLight ? new SKColor(0x0F, 0x17, 0x2A, 0x12) : new SKColor(0xFF, 0xFF, 0xFF, 0x12);
            SKColor axisCol = isLight ? new SKColor(0x0F, 0x17, 0x2A, 0x2A) : new SKColor(0xFF, 0xFF, 0xFF, 0x26);
            SKColor blueCol = new(0x3B, 0x82, 0xF6);
            SKColor grayBarCol = isLight ? new SKColor(0x94, 0xA3, 0xB8, 0xCC) : new SKColor(0x94, 0xA3, 0xB8, 0x88);
            SKColor gainCol = new(0x22, 0xC5, 0x5E);
            SKColor lossCol = new(0xEF, 0x44, 0x44);

            using var lblP = KlineChartControl.MakeTextPaint(LocaleService.ResolveSkiaTypeface(false, UiRegular), 11.2f, txtPrimary);
            using var valP = KlineChartControl.MakeTextPaint(LocaleService.ResolveSkiaTypeface(true, UiSemiBold), 11f, txtPrimary);
            using var legP = KlineChartControl.MakeTextPaint(LocaleService.ResolveSkiaTypeface(false, UiRegular), 10.5f, txtMuted);

            if (items.Count == 0)
            {
                lblP.Color = txtMuted;
                lblP.TextAlign = SKTextAlign.Center;
                c.DrawText(Truncate(LocaleService.Tr(emptyText), lblP, w - 12f), w * 0.5f, h * 0.5f + 4f, lblP);
                return;
            }

            float topY = 6f;
            if (!string.IsNullOrWhiteSpace(priLegend))
            {
                string pLeg = LocaleService.Tr(priLegend);
                float lx = 8f;
                using var d1 = new SKPaint { Color = blueCol, IsAntialias = true };
                c.DrawRoundRect(new SKRect(lx, topY + 2f, lx + 9f, topY + 11f), 2f, 2f, d1);
                c.DrawText(pLeg, lx + 13f, topY + 10.5f, legP);
                lx += legP.MeasureText(pLeg) + 26f;

                if (!string.IsNullOrWhiteSpace(secLegend))
                {
                    using var d2 = new SKPaint { Color = grayBarCol, IsAntialias = true };
                    c.DrawRoundRect(new SKRect(lx, topY + 2f, lx + 9f, topY + 11f), 2f, 2f, d2);
                    c.DrawText(LocaleService.Tr(secLegend), lx + 13f, topY + 10.5f, legP);
                }
                topY += 20f;
            }

            double maxAbs = Math.Max(1e-6, minimumScale);
            float maxValTxtW = 0f;
            foreach (var it in items)
            {
                if (double.IsFinite(it.Value)) maxAbs = Math.Max(maxAbs, Math.Abs(it.Value));
                if (double.IsFinite(it.SecondaryValue)) maxAbs = Math.Max(maxAbs, Math.Abs(it.SecondaryValue));
                if (!string.IsNullOrEmpty(it.ValueText))
                    maxValTxtW = Math.Max(maxValTxtW, valP.MeasureText(it.ValueText));
            }

            float labelW = Math.Clamp(w * 0.24f, 62f, 96f);
            float rightValW = Math.Clamp(maxValTxtW + 14f, 40f, Math.Clamp(w * .48f, 40f, 184f));
            float plotLeft = labelW + 10f;
            float plotRight = Math.Max(plotLeft + 36f, w - rightValW - 10f);
            float plotW = plotRight - plotLeft;
            float availH = Math.Max(20f, h - topY - 6f);
            int maxRows = Math.Min(items.Count, Math.Max(1, (int)(availH / 22f)));
            float rowH = availH / maxRows;
            if (w - rightValW - plotLeft < 46f)
            {
                valP.TextAlign = SKTextAlign.Right;
                float valueWidth = Math.Min(w * .58f, rightValW);
                for (int i = 0; i < maxRows; i++)
                {
                    var item = items[i];
                    float y = topY + (i + .5f) * rowH + 4f;
                    c.DrawText(Truncate(LocaleService.Tr(item.Label), lblP, w - valueWidth - 10f), 4f, y, lblP);
                    c.DrawText(Truncate(item.ValueText, valP, valueWidth - 6f), w - 4f, y, valP);
                }
                return;
            }

            using var trackP = new SKPaint { Color = trackCol, Style = SKPaintStyle.Fill, IsAntialias = true };
            using var zeroP = new SKPaint { Color = axisCol, StrokeWidth = 1f, IsAntialias = false };

            if (bidirectional)
            {
                float zeroX = MathF.Round(plotLeft + plotW * 0.5f) + 0.5f;
                c.DrawLine(zeroX, topY, zeroX, h - 6f, zeroP);

                for (int i = 0; i < maxRows; i++)
                {
                    var it = items[i];
                    float y = topY + i * rowH;
                    float cy = y + rowH * 0.5f;
                    float barH = Math.Clamp(rowH * 0.46f, 7f, 13f);

                    lblP.TextAlign = SKTextAlign.Right;
                    c.DrawText(Truncate(LocaleService.Tr(it.Label), lblP, labelW - 6f), labelW, cy + 4f, lblP);

                    float frac = (float)Math.Clamp(Math.Abs(it.Value) / maxAbs, 0.0, 1.0);
                    float bw = frac * (plotW * 0.48f);
                    SKColor barCol = it.Accent.HasValue
                        ? new SKColor(it.Accent.Value.R, it.Accent.Value.G, it.Accent.Value.B, 0xDF)
                        : (it.Value >= 0 ? gainCol.WithAlpha(0xD8) : lossCol.WithAlpha(0xD8));

                    using var bp = new SKPaint { Color = barCol, Style = SKPaintStyle.Fill, IsAntialias = true };
                    var rect = it.Value >= 0
                        ? new SKRect(zeroX, cy - barH * 0.5f, zeroX + bw, cy + barH * 0.5f)
                        : new SKRect(zeroX - bw, cy - barH * 0.5f, zeroX, cy + barH * 0.5f);
                    c.DrawRoundRect(rect, 3f, 3f, bp);

                    valP.Color = it.Value >= 0 ? gainCol : lossCol;
                    valP.TextAlign = SKTextAlign.Right;
                    c.DrawText(Truncate(LocaleService.Tr(it.ValueText), valP, rightValW - 8f), w - 8f, cy + 4f, valP);
                }
            }
            else
            {
                for (int i = 0; i < maxRows; i++)
                {
                    var it = items[i];
                    float y = topY + i * rowH;
                    float cy = y + rowH * 0.5f;
                    bool hasSec = double.IsFinite(it.SecondaryValue);

                    lblP.TextAlign = SKTextAlign.Right;
                    c.DrawText(Truncate(LocaleService.Tr(it.Label), lblP, labelW - 6f), labelW, cy + 4f, lblP);

                    if (hasSec)
                    {
                        float bh = Math.Clamp(rowH * 0.28f, 5f, 9f);
                        float y1 = cy - bh - 1.2f;
                        float y2 = cy + 1.2f;
                        float w1 = (float)Math.Clamp(Math.Abs(it.Value) / maxAbs, 0.0, 1.0) * plotW;
                        float w2 = (float)Math.Clamp(Math.Abs(it.SecondaryValue) / maxAbs, 0.0, 1.0) * plotW;

                        c.DrawRoundRect(new SKRect(plotLeft, y1, plotRight, y1 + bh), 2.5f, 2.5f, trackP);
                        c.DrawRoundRect(new SKRect(plotLeft, y2, plotRight, y2 + bh), 2.5f, 2.5f, trackP);

                        SKColor c1 = it.Accent.HasValue ? new SKColor(it.Accent.Value.R, it.Accent.Value.G, it.Accent.Value.B, 0xE6) : blueCol;
                        using var p1 = new SKPaint { Color = c1, Style = SKPaintStyle.Fill, IsAntialias = true };
                        using var p2 = new SKPaint { Color = grayBarCol, Style = SKPaintStyle.Fill, IsAntialias = true };
                        c.DrawRoundRect(new SKRect(plotLeft, y1, plotLeft + w1, y1 + bh), 2.5f, 2.5f, p1);
                        c.DrawRoundRect(new SKRect(plotLeft, y2, plotLeft + w2, y2 + bh), 2.5f, 2.5f, p2);
                    }
                    else
                    {
                        float bh = Math.Clamp(rowH * 0.40f, 7f, 12f);
                        float by = cy - bh * 0.5f;
                        float bw = (float)Math.Clamp(Math.Abs(it.Value) / maxAbs, 0.0, 1.0) * plotW;
                        c.DrawRoundRect(new SKRect(plotLeft, by, plotRight, by + bh), 3f, 3f, trackP);
                        SKColor c1 = it.Accent.HasValue ? new SKColor(it.Accent.Value.R, it.Accent.Value.G, it.Accent.Value.B, 0xE0) : blueCol;
                        using var p1 = new SKPaint { Color = c1, Style = SKPaintStyle.Fill, IsAntialias = true };
                        c.DrawRoundRect(new SKRect(plotLeft, by, plotLeft + bw, by + bh), 3f, 3f, p1);
                    }

                    valP.Color = txtPrimary;
                    valP.TextAlign = SKTextAlign.Right;
                    c.DrawText(Truncate(LocaleService.Tr(it.ValueText), valP, rightValW - 8f), w - 8f, cy + 4f, valP);
                }
            }
        }

        private static string Truncate(string text, SKPaint p, float maxW)
        {
            if (maxW <= 0 || string.IsNullOrEmpty(text)) return "";
            if (p.MeasureText(text) <= maxW) return text;
            string s = text;
            while (s.Length > 0 && p.MeasureText(s + "…") > maxW) s = s[..^1];
            return s + "…";
        }
    }
}
