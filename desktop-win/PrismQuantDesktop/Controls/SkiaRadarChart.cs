using System.Globalization;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Media;
using Avalonia.Platform;
using Avalonia.Rendering.SceneGraph;
using Avalonia.Skia;
using Avalonia.Threading;
using SkiaSharp;

namespace PrismQuantDesktop.Controls;

public sealed record RadarAxisItem(string Label, double Score);

/// <summary>
/// 120fps 纯 Skia GPU 真亚克力多维综合体检罗盘雷达图（完全还原网页版 Result Compass 0-100）。
/// </summary>
public sealed class SkiaRadarChart : Control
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

    private List<RadarAxisItem> _axes = [];
    private double _score;
    private bool _isLight;

    public bool IsLightTheme { get => _isLight; set { _isLight = value; InvalidateVisual(); } }

    public SkiaRadarChart()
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

    public void SetData(IEnumerable<RadarAxisItem> axes, double totalScore = 0)
    {
        _axes = axes?.ToList() ?? [];
        _score = totalScore;
        InvalidateVisual();
    }

    public override void Render(DrawingContext context)
    {
        base.Render(context);
        if (Bounds.Width < 40 || Bounds.Height < 40) return;
        context.Custom(new RadarDrawOp(new Rect(0, 0, Bounds.Width, Bounds.Height), _axes, _score, _isLight));
    }

    private sealed class RadarDrawOp(Rect bounds, List<RadarAxisItem> axes, double score, bool isLight) : ICustomDrawOperation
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

            SKColor txtM = isLight ? new SKColor(0x47, 0x55, 0x69) : new SKColor(0x94, 0xA3, 0xB8);
            SKColor ringCol = isLight ? new SKColor(0x0F, 0x17, 0x2A, 0x24) : new SKColor(0xFF, 0xFF, 0xFF, 0x22);
            SKColor spokeCol = isLight ? new SKColor(0x0F, 0x17, 0x2A, 0x18) : new SKColor(0xFF, 0xFF, 0xFF, 0x16);
            SKColor accent = score >= 65 ? new SKColor(0x22, 0xC5, 0x5E) : (score >= 45 ? new SKColor(0x3B, 0x82, 0xF6) : new SKColor(0x60, 0xA5, 0xFA));

            using var lblP = KlineChartControl.MakeTextPaint(UiRegular, 10.5f, txtM, SKTextAlign.Center);

            if (axes.Count < 3)
            {
                c.DrawText("等待罗盘评估数据…", w * 0.5f, h * 0.5f + 4f, lblP);
                return;
            }

            float cx = w * 0.5f;
            float cy = h * 0.52f;
            float R = Math.Max(28f, Math.Min(w * 0.31f, h * 0.36f));
            int k = axes.Count;

            SKPoint Pt(int i, float rRatio)
            {
                double ang = -Math.PI / 2.0 + (i * 2.0 * Math.PI) / k;
                return new SKPoint(cx + R * rRatio * (float)Math.Cos(ang), cy + R * rRatio * (float)Math.Sin(ang));
            }

            // 同心 4 环多边形网格
            using var dashRingP = new SKPaint
            {
                Color = ringCol,
                StrokeWidth = 1f,
                Style = SKPaintStyle.Stroke,
                IsAntialias = true,
                PathEffect = SKPathEffect.CreateDash([3f, 3f], 0),
            };
            using var solidRingP = new SKPaint { Color = ringCol, StrokeWidth = 1.1f, Style = SKPaintStyle.Stroke, IsAntialias = true };

            float[] rings = [0.25f, 0.5f, 0.75f, 1.0f];
            foreach (var r in rings)
            {
                using var path = new SKPath();
                for (int i = 0; i < k; i++)
                {
                    var p = Pt(i, r);
                    if (i == 0) path.MoveTo(p); else path.LineTo(p);
                }
                path.Close();
                c.DrawPath(path, r < 0.99f ? dashRingP : solidRingP);
            }

            // 放射轴与维度标签
            using var spokeP = new SKPaint { Color = spokeCol, StrokeWidth = 1f, IsAntialias = true };
            for (int i = 0; i < k; i++)
            {
                var end = Pt(i, 1.0f);
                c.DrawLine(cx, cy, end.X, end.Y, spokeP);

                var lp = Pt(i, 1.24f);
                lblP.TextAlign = lp.X < cx - 8f ? SKTextAlign.Right : (lp.X > cx + 8f ? SKTextAlign.Left : SKTextAlign.Center);
                float ty = lp.Y + 3.5f;
                c.DrawText(axes[i].Label, lp.X, ty, lblP);
            }

            // 数据多边形（柔光填色 + 轮廓线 + 顶点圆点）
            using var poly = new SKPath();
            var pts = new SKPoint[k];
            for (int i = 0; i < k; i++)
            {
                float ratio = (float)Math.Clamp(axes[i].Score / 100.0, 0.06, 1.0);
                pts[i] = Pt(i, ratio);
                if (i == 0) poly.MoveTo(pts[i]); else poly.LineTo(pts[i]);
            }
            poly.Close();

            using var fillP = new SKPaint { Color = accent.WithAlpha(0x3C), Style = SKPaintStyle.Fill, IsAntialias = true };
            using var strokeP = new SKPaint { Color = accent, StrokeWidth = 2f, Style = SKPaintStyle.Stroke, IsAntialias = true };
            using var dotP = new SKPaint { Color = accent, Style = SKPaintStyle.Fill, IsAntialias = true };
            using var dotGlowP = new SKPaint { Color = accent.WithAlpha(0x55), Style = SKPaintStyle.Fill, IsAntialias = true };

            c.DrawPath(poly, fillP);
            c.DrawPath(poly, strokeP);
            foreach (var pt in pts)
            {
                c.DrawCircle(pt.X, pt.Y, 5.2f, dotGlowP);
                c.DrawCircle(pt.X, pt.Y, 3.0f, dotP);
            }
        }
    }
}
