using System.Diagnostics;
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

public sealed record ResonanceTelemetry(
    double ResonanceScore,
    string RegimeLabel,
    string UsHeadline,
    string UsSub,
    double UsBias,
    string CryptoHeadline,
    string CryptoSub,
    double CryptoBias,
    string PredHeadline,
    string PredSub,
    double PredBias,
    string RiskHeadline);

/// <summary>
/// Lumen OS 标志性 120fps 纯 Skia GPU 三市场共振星图：
/// 动态渲染 美股 TradFi × 加密永续 Crypto × 预测市场 Prediction 三域流动性脉冲弧线与中央宏观共振核心。
/// </summary>
public sealed class SkiaResonanceCanvas : Control
{
    private static SKTypeface UiReg = SKTypeface.FromFamilyName("Microsoft YaHei UI") ?? SKTypeface.Default;
    private static SKTypeface UiBold = SKTypeface.FromFamilyName("Microsoft YaHei UI", SKFontStyleWeight.SemiBold, SKFontStyleWidth.Normal, SKFontStyleSlant.Upright) ?? SKTypeface.Default;

    private readonly Stopwatch _sw = Stopwatch.StartNew();
    private readonly DispatcherTimer _animTimer;
    private ResonanceTelemetry _data = new(
        72, "CROSS-ASSET SYNC",
        "美股 · SPY --", "QQQ -- · TLT --", 0.35,
        "加密 · BTC --", "资金费率 -- · Alpha-X", 0.25,
        "预测 · Polymarket", "高 Edge 事件 --", 0.40,
        "组合 VaR -- · DR --");
    private bool _isLight;

    public bool IsLightTheme
    {
        get => _isLight;
        set { _isLight = value; InvalidateVisual(); }
    }

    public SkiaResonanceCanvas()
    {
        ClipToBounds = true;
        _animTimer = new DispatcherTimer(TimeSpan.FromMilliseconds(33), DispatcherPriority.Render, (_, _) =>
        {
            // 剃刀计划：视图隐藏或主窗最小化时 0% GPU/CPU 重绘消耗
            if (!IsEffectivelyVisible) return;
            if (TopLevel.GetTopLevel(this) is Window w && (!w.IsVisible || w.WindowState == WindowState.Minimized)) return;
            InvalidateVisual();
        });
        AttachedToVisualTree += (_, _) => _animTimer.Start();
        DetachedFromVisualTree += (_, _) => _animTimer.Stop();
    }

    public void UpdateTelemetry(ResonanceTelemetry telemetry)
    {
        _data = telemetry;
        InvalidateVisual();
    }

    public override void Render(DrawingContext context)
    {
        base.Render(context);
        if (Bounds.Width < 120 || Bounds.Height < 120) return;
        context.Custom(new DrawOp(new Rect(0, 0, Bounds.Width, Bounds.Height), _data, _sw.Elapsed.TotalSeconds, _isLight));
    }

    private sealed class DrawOp(Rect bounds, ResonanceTelemetry data, double sec, bool isLight) : ICustomDrawOperation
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
            float cx = w * 0.5f;
            float cy = h * 0.53f;
            float rx = Math.Min(w * 0.34f, 320f);
            float ry = Math.Min(h * 0.32f, 130f);

            // 1. 中心轨道参考环与径向柔光
            using var glowPaint = new SKPaint { IsAntialias = true };
            var coreColor = data.ResonanceScore >= 70 ? new SKColor(0x38, 0xBD, 0xF8) : (data.ResonanceScore >= 45 ? new SKColor(0xF5, 0x9E, 0x0B) : new SKColor(0xEF, 0x44, 0x44));
            glowPaint.Shader = SKShader.CreateRadialGradient(
                new SKPoint(cx, cy), Math.Max(rx, 140f),
                [coreColor.WithAlpha(isLight ? (byte)36 : (byte)48), SKColors.Transparent],
                [0f, 1f], SKShaderTileMode.Clamp);
            c.DrawCircle(cx, cy, Math.Max(rx, 140f), glowPaint);

            using var orbitPaint = new SKPaint
            {
                IsAntialias = true,
                Style = SKPaintStyle.Stroke,
                StrokeWidth = 1f,
                Color = isLight ? new SKColor(0x0F, 0x17, 0x2A, 0x24) : new SKColor(0xFF, 0xFF, 0xFF, 0x1E),
                PathEffect = SKPathEffect.CreateDash([4f, 6f], (float)(sec * 12.0)),
            };
            c.DrawOval(cx, cy, rx, ry, orbitPaint);
            c.DrawOval(cx, cy, rx * 0.56f, ry * 0.56f, orbitPaint);

            // 三市场节点坐标：左上美股 / 右上加密 / 正下预测市场
            var pUs = new SKPoint(cx - rx * 0.86f, cy - ry * 0.62f);
            var pCr = new SKPoint(cx + rx * 0.86f, cy - ry * 0.62f);
            var pPm = new SKPoint(cx, cy + ry * 0.96f);
            var pCenter = new SKPoint(cx, cy);

            // 2. 跨市场动态共振脉冲连线 + 流动性光粒
            DrawFlowLink(c, pUs, pCr, new SKColor(0x60, 0xA5, 0xFA), sec * 0.45);
            DrawFlowLink(c, pCr, pPm, new SKColor(0xF5, 0x9E, 0x0B), sec * 0.55 + 0.33);
            DrawFlowLink(c, pPm, pUs, new SKColor(0x22, 0xC5, 0x5E), sec * 0.50 + 0.66);

            DrawCenterSpoke(c, pCenter, pUs, new SKColor(0x3B, 0x82, 0xF6), sec);
            DrawCenterSpoke(c, pCenter, pCr, new SKColor(0xF5, 0x9E, 0x0B), sec + 0.4);
            DrawCenterSpoke(c, pCenter, pPm, new SKColor(0xA7, 0x8B, 0xFA), sec + 0.8);

            // 3. 中央 Lumen 共振核心仪表环
            float pulse = (float)(1.0 + 0.04 * Math.Sin(sec * 2.8));
            float coreR = 52f * pulse;
            using var coreFill = new SKPaint
            {
                IsAntialias = true,
                Color = isLight ? new SKColor(0xFF, 0xFF, 0xFF, 0xD8) : new SKColor(0x10, 0x15, 0x24, 0xDC),
            };
            using var coreRing = new SKPaint
            {
                IsAntialias = true,
                Style = SKPaintStyle.Stroke,
                StrokeWidth = 3.2f,
                StrokeCap = SKStrokeCap.Round,
                Color = coreColor,
            };
            c.DrawCircle(cx, cy, coreR, coreFill);
            float sweep = (float)Math.Clamp(data.ResonanceScore / 100.0, 0.08, 1.0) * 360f;
            c.DrawArc(new SKRect(cx - coreR, cy - coreR, cx + coreR, cy + coreR), -90f, sweep, false, coreRing);

            DrawCenteredText(c, $"{data.ResonanceScore:0}", cx, cy - 2f, 22f, UiBold, isLight ? new SKColor(0x0F, 0x17, 0x2A) : SKColors.White);
            DrawCenteredText(c, LocaleService.Tr(data.RegimeLabel), cx, cy + 16f, 9.5f, UiBold, coreColor);
            DrawCenteredText(c, LocaleService.Tr(data.RiskHeadline), cx, cy + 31f, 8.8f, UiReg, isLight ? new SKColor(0x47, 0x55, 0x69) : new SKColor(0x94, 0xA3, 0xB8));

            // 4. 三市场玻璃遥测卡片节点
            DrawMarketNode(c, pUs, "美股 TRADFI", data.UsHeadline, data.UsSub, new SKColor(0x3B, 0x82, 0xF6), data.UsBias, isLight);
            DrawMarketNode(c, pCr, "加密 CRYPTO", data.CryptoHeadline, data.CryptoSub, new SKColor(0xF5, 0x9E, 0x0B), data.CryptoBias, isLight);
            DrawMarketNode(c, pPm, "预测 PREDICTION", data.PredHeadline, data.PredSub, new SKColor(0xA7, 0x8B, 0xFA), data.PredBias, isLight);
        }

        private static void DrawFlowLink(SKCanvas c, SKPoint a, SKPoint b, SKColor col, double phase)
        {
            using var pLine = new SKPaint
            {
                IsAntialias = true,
                Style = SKPaintStyle.Stroke,
                StrokeWidth = 1.4f,
                Color = col.WithAlpha(0x55),
            };
            c.DrawLine(a, b, pLine);

            float t = (float)(phase - Math.Floor(phase));
            float px = a.X + (b.X - a.X) * t;
            float py = a.Y + (b.Y - a.Y) * t;
            using var pDot = new SKPaint { IsAntialias = true, Color = col };
            c.DrawCircle(px, py, 3.2f, pDot);
        }

        private static void DrawCenterSpoke(SKCanvas c, SKPoint a, SKPoint b, SKColor col, double phase)
        {
            using var p = new SKPaint
            {
                IsAntialias = true,
                Style = SKPaintStyle.Stroke,
                StrokeWidth = 1.2f,
                Color = col.WithAlpha(0x44),
            };
            c.DrawLine(a, b, p);
            float t = (float)((phase * 0.6) - Math.Floor(phase * 0.6));
            using var dot = new SKPaint { IsAntialias = true, Color = col.WithAlpha(0xCC) };
            c.DrawCircle(a.X + (b.X - a.X) * t, a.Y + (b.Y - a.Y) * t, 2.5f, dot);
        }

        private static void DrawMarketNode(SKCanvas c, SKPoint pt, string tag, string head, string sub, SKColor accent, double bias, bool isLight)
        {
            float bw = 196f, bh = 58f;
            var rect = new SKRect(pt.X - bw * 0.5f, pt.Y - bh * 0.5f, pt.X + bw * 0.5f, pt.Y + bh * 0.5f);
            using var rr = new SKRoundRect(rect, 10f, 10f);
            using var fill = new SKPaint
            {
                IsAntialias = true,
                Color = isLight ? new SKColor(0xFF, 0xFF, 0xFF, 0xDA) : new SKColor(0x14, 0x1A, 0x29, 0xD4),
            };
            using var stroke = new SKPaint
            {
                IsAntialias = true,
                Style = SKPaintStyle.Stroke,
                StrokeWidth = 1.2f,
                Color = accent.WithAlpha(0x90),
            };
            c.DrawRoundRect(rr, fill);
            c.DrawRoundRect(rr, stroke);

            // 左侧状态色条
            using var bar = new SKPaint { IsAntialias = true, Color = accent };
            c.DrawRoundRect(new SKRect(rect.Left + 4, rect.Top + 9, rect.Left + 7, rect.Bottom - 9), 2, 2, bar);

            using var pTag = new SKPaint { IsAntialias = true, SubpixelText = true, LcdRenderText = false, Color = accent, Typeface = UiBold, TextSize = 9.5f, TextAlign = SKTextAlign.Left };
            c.DrawText(LocaleService.Tr(tag), rect.Left + 14, rect.Top + 17, pTag);

            using var pHead = new SKPaint { IsAntialias = true, SubpixelText = true, LcdRenderText = false, Color = isLight ? new SKColor(0x0F, 0x17, 0x2A) : SKColors.White, Typeface = UiBold, TextSize = 12.5f, TextAlign = SKTextAlign.Left };
            c.DrawText(LocaleService.Tr(head), rect.Left + 14, rect.Top + 35, pHead);

            using var pSub = new SKPaint { IsAntialias = true, SubpixelText = true, LcdRenderText = false, Color = isLight ? new SKColor(0x47, 0x55, 0x69) : new SKColor(0x9C, 0xAC, 0xC2), Typeface = UiReg, TextSize = 10f, TextAlign = SKTextAlign.Left };
            c.DrawText(LocaleService.Tr(sub), rect.Left + 14, rect.Top + 50, pSub);

            // 右上角多空脉冲点
            var biasCol = bias >= 0 ? new SKColor(0x22, 0xC5, 0x5E) : new SKColor(0xEF, 0x44, 0x44);
            using var bDot = new SKPaint { IsAntialias = true, Color = biasCol };
            c.DrawCircle(rect.Right - 12, rect.Top + 13, 3.6f, bDot);
        }

        private static void DrawCenteredText(SKCanvas c, string txt, float cx, float y, float size, SKTypeface tf, SKColor col)
        {
            using var paint = new SKPaint { IsAntialias = true, SubpixelText = true, LcdRenderText = false, Color = col, Typeface = tf, TextSize = size, TextAlign = SKTextAlign.Center };
            c.DrawText(txt, cx, y, paint);
        }
    }
}
