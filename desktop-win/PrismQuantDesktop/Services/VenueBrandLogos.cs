using System.Collections.Concurrent;
using System.IO;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Layout;
using Avalonia.Media;
using Avalonia.Platform;
using Avalonia.Rendering.SceneGraph;
using Avalonia.Skia;
using SkiaSharp;

namespace PrismQuantDesktop.Services;

/// <summary>
/// 交易平台官方品牌 Logo 工厂（4K 纯 Skia GPU 抗锯齿超椭圆 + 矢量/三线性 Mipmap 渲染）：
/// - 所有图标圆角均通过 Skia 硬件亚像素抗锯齿着色器绘制，彻底消除 Avalonia Border.ClipToBounds 锯齿毛边
/// - 几何标志（Binance / OKX / Bitget / Gate.io / KuCoin / Hyperliquid / IBKR / Polymarket）走纯 Skia 矢量无限锐利绘制
/// - 图形与文字商标（Schwab / Alpaca / Tradier / Bybit）走 SKImage + Mipmap 三线性高质量采样，4K 缩放零模糊
/// </summary>
public static class VenueBrandLogos
{
    private static readonly ConcurrentDictionary<string, SKImage?> _skImageCache = new(StringComparer.OrdinalIgnoreCase);

    public sealed record VenueMeta(
        string Id,
        string NameCn,
        string NameEn,
        string Tagline,
        string AccentHex,
        string BgHex,
        string GlyphText,
        string AssetFile,
        bool NeedsDarkBackdrop = false);

    public static readonly VenueMeta[] UsBrokers =
    [
        new("schwab", "Charles Schwab", "嘉信理财", "OAuth2 官方直连 · 23h 美股与 L1 NBBO", "#00A0DF", "#00A0DF", "CS", "schwab.png"),
        new("ibkr", "Interactive Brokers", "盈透证券", "Client Portal Gateway / TWS 机构级直连", "#E11D48", "#111318", "IB", "ibkr.png"),
        new("alpaca", "Alpaca Markets", "Alpaca 美股", "零佣金现代 REST / WebSocket 美股 API", "#F59E0B", "#0F172A", "AL", "alpaca.png", NeedsDarkBackdrop: true),
        new("tradier", "Tradier Brokerage", "Tradier 美股", "原生美股与期权 REST 券商通道", "#10B981", "#FFFFFF", "TR", "tradier.png"),
        new("moomoo", "Moomoo", "富途牛牛", "OpenD 本地网关 · 美股/港股/期权直连", "#FF6B00", "#FF6B00", "MM", "moomoo.png"),
    ];

    public static readonly VenueMeta[] CryptoExchanges =
    [
        new("binance", "Binance", "币安合约 / 现货", "全球流动性核心 · USDT-M 永续与 Alpha 池", "#F0B90B", "#14151A", "BN", "binance.png"),
        new("bybit", "Bybit", "Bybit 永续", "低延迟统一账户 · 全球地区高可用直连", "#F7A600", "#111216", "BB", "bybit.png"),
        new("okx", "OKX", "OKX 永续 / 现货", "机构级统一保证金与 V5 极速行情接口", "#E5E7EB", "#0A0A0C", "OK", "okx.png"),
        new("bitget", "Bitget", "Bitget 永续", "USDT-M 合约与跟单流动性通道", "#00D4E5", "#00E5F5", "BG", "bitget.png"),
        new("gateio", "Gate.io", "Gate 永续 / 现货", "多币种现货与 USDT 永续合约池", "#2354E6", "#FFFFFF", "GT", "gateio.png"),
        new("kucoin", "KuCoin", "KuCoin 永续 / 现货", "全球多币种现货与 Futures 永续", "#23AF91", "#16B981", "KC", "kucoin.png"),
        new("hyperliquid", "Hyperliquid", "链上永续 DEX", "去中心化链上永续订单簿 · 零地域封锁", "#50E3C2", "#071E1A", "HL", "hyperliquid.png"),
    ];

    public static readonly VenueMeta[] PredictionVenues =
    [
        new("polymarket", "Polymarket", "Polymarket CLOB", "Polygon 链上 EIP-712 订单簿 · Route A 主轨道", "#3B82F6", "#1E5BF6", "PM", "polymarket.png"),
        new("binance_prediction", "Binance Prediction", "币安预测市场", "合规事件合约轨道 · 复用币安主账户凭据", "#F0B90B", "#14151A", "BP", "binance.png"),
    ];

    private static SKImage? LoadSkImage(string assetFile)
    {
        if (string.IsNullOrWhiteSpace(assetFile)) return null;
        return _skImageCache.GetOrAdd(assetFile, static file =>
        {
            try
            {
                var uri = new Uri($"avares://PrismQuant/Assets/Venues/{file}");
                if (AssetLoader.Exists(uri))
                {
                    using var stream = AssetLoader.Open(uri);
                    using var ms = new MemoryStream();
                    stream.CopyTo(ms);
                    using var data = SKData.CreateCopy(ms.ToArray());
                    return SKImage.FromEncodedData(data);
                }
            }
            catch { }
            return null;
        });
    }

    /// <summary>构建 4K 纯 Skia 抗锯齿超椭圆官方品牌 Logo 徽章。</summary>
    public static Border CreateBadge(VenueMeta meta, double size = 40)
    {
        return new Border
        {
            Width = size,
            Height = size,
            Background = Brushes.Transparent,
            VerticalAlignment = VerticalAlignment.Center,
            Child = new SkiaVenueBadgeControl(meta) { Width = size, Height = size },
        };
    }

    private sealed class SkiaVenueBadgeControl(VenueMeta meta) : Control
    {
        public override void Render(DrawingContext context)
        {
            base.Render(context);
            if (Bounds.Width <= 1 || Bounds.Height <= 1) return;
            context.Custom(new DrawOp(new Rect(0, 0, Bounds.Width, Bounds.Height), meta));
        }

        private sealed class DrawOp(Rect bounds, VenueMeta meta) : ICustomDrawOperation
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

                float s = (float)Math.Min(bounds.Width, bounds.Height);
                float r = s * 0.25f;
                var rect = new SKRect(0, 0, s, s);
                using var rr = new SKRoundRect(rect, r, r);

                c.Save();
                // 1. 硬件抗锯齿超椭圆裁切路径（彻底消灭锯齿圆角）
                c.ClipRoundRect(rr, SKClipOperation.Intersect, antialias: true);

                // 2. 几何标志走 4K 无限锐利纯 Skia 矢量绘制，图像标志走三线性 Mipmap 高清采样
                if (!TryDrawCrispVectorLogo(c, meta.Id, s))
                {
                    using var bgPaint = new SKPaint { IsAntialias = true, Color = ParseSkColor(meta.BgHex) };
                    c.DrawRect(rect, bgPaint);

                    var img = LoadSkImage(meta.AssetFile);
                    if (img != null)
                    {
                        float inset = meta.NeedsDarkBackdrop ? s * 0.06f : -s * 0.02f;
                        var dst = new SKRect(inset, inset, s - inset, s - inset);
                        using var imgPaint = new SKPaint
                        {
                            IsAntialias = true,
                            FilterQuality = SKFilterQuality.High,
                        };
                        c.DrawImage(img, dst, imgPaint);
                    }
                }
                c.Restore();

                // 3. 仅对极深色底图标加 0.75px 极细微内边，让黑底图标在深色卡片上清晰可辨且绝不泛白描边
                string idLow = meta.Id.ToLowerInvariant();
                if (idLow is "binance" or "binance_prediction" or "bybit" or "okx" or "ibkr" or "alpaca" or "hyperliquid")
                {
                    using var edgePaint = new SKPaint
                    {
                        IsAntialias = true,
                        Style = SKPaintStyle.Stroke,
                        StrokeWidth = 0.8f,
                        Color = new SKColor(0xFF, 0xFF, 0xFF, 0x22),
                    };
                    var inRect = new SKRect(0.4f, 0.4f, s - 0.4f, s - 0.4f);
                    using var inRr = new SKRoundRect(inRect, r - 0.4f, r - 0.4f);
                    c.DrawRoundRect(inRr, edgePaint);
                }
            }

            private static bool TryDrawCrispVectorLogo(SKCanvas c, string rawId, float s)
            {
                string id = rawId.ToLowerInvariant();
                var rect = new SKRect(0, 0, s, s);

                if (id is "binance" or "binance_prediction")
                {
                    using var bg = new SKPaint { IsAntialias = true, Color = new SKColor(0x16, 0x1A, 0x22) };
                    c.DrawRect(rect, bg);
                    using var gold = new SKPaint { IsAntialias = true, Color = new SKColor(0xF3, 0xBA, 0x2F) };
                    float cx = s * 0.5f, cy = s * 0.5f;
                    void Diamond(float x, float y, float d)
                    {
                        using var p = new SKPath();
                        p.MoveTo(x, y - d); p.LineTo(x + d, y); p.LineTo(x, y + d); p.LineTo(x - d, y); p.Close();
                        c.DrawPath(p, gold);
                    }
                    // Center, left, right small diamonds
                    Diamond(cx, cy, s * 0.088f);
                    Diamond(cx - s * 0.255f, cy, s * 0.072f);
                    Diamond(cx + s * 0.255f, cy, s * 0.072f);
                    // Top & bottom chevron arms
                    using var arm = new SKPaint { IsAntialias = true, Style = SKPaintStyle.Stroke, StrokeWidth = s * 0.095f, StrokeCap = SKStrokeCap.Square, StrokeJoin = SKStrokeJoin.Miter, Color = new SKColor(0xF3, 0xBA, 0x2F) };
                    using var topP = new SKPath();
                    topP.MoveTo(cx - s * 0.165f, cy - s * 0.095f); topP.LineTo(cx, cy - s * 0.26f); topP.LineTo(cx + s * 0.165f, cy - s * 0.095f);
                    c.DrawPath(topP, arm);
                    using var botP = new SKPath();
                    botP.MoveTo(cx - s * 0.165f, cy + s * 0.095f); botP.LineTo(cx, cy + s * 0.26f); botP.LineTo(cx + s * 0.165f, cy + s * 0.095f);
                    c.DrawPath(botP, arm);
                    return true;
                }

                if (id == "okx")
                {
                    using var bg = new SKPaint { IsAntialias = true, Color = new SKColor(0x0A, 0x0A, 0x0D) };
                    c.DrawRect(rect, bg);
                    using var w = new SKPaint { IsAntialias = true, Color = SKColors.White };
                    float cell = s * 0.175f;
                    float gap = s * 0.015f;
                    float step = cell + gap;
                    float start = (s - (cell * 3 + gap * 2)) * 0.5f;
                    (int gx, int gy)[] cells = [(0, 0), (2, 0), (1, 1), (0, 2), (2, 2)];
                    foreach (var (gx, gy) in cells)
                        c.DrawRoundRect(new SKRect(start + gx * step, start + gy * step, start + gx * step + cell, start + gy * step + cell), s * 0.028f, s * 0.028f, w);
                    return true;
                }

                if (id == "polymarket")
                {
                    using var bg = new SKPaint { IsAntialias = true };
                    bg.Shader = SKShader.CreateLinearGradient(
                        new SKPoint(0, 0), new SKPoint(s, s),
                        [new SKColor(0x28, 0x76, 0xFF), new SKColor(0x16, 0x4A, 0xE8)],
                        [0f, 1f], SKShaderTileMode.Clamp);
                    c.DrawRect(rect, bg);
                    using var pen = new SKPaint
                    {
                        IsAntialias = true,
                        Style = SKPaintStyle.Stroke,
                        StrokeWidth = s * 0.064f,
                        StrokeCap = SKStrokeCap.Round,
                        StrokeJoin = SKStrokeJoin.Round,
                        Color = SKColors.White,
                    };
                    float xL = s * 0.27f, xR = s * 0.73f;
                    float yLT = s * 0.32f, yLB = s * 0.68f;
                    float yRT = s * 0.21f, yRB = s * 0.79f;
                    float yM = s * 0.50f;
                    c.DrawLine(xL, yLT, xL, yLB, pen);
                    c.DrawLine(xR, yRT, xR, yRB, pen);
                    c.DrawLine(xL, yLT, xR, yRT, pen);
                    c.DrawLine(xL, yLB, xR, yRB, pen);
                    c.DrawLine(xL, yLT, xR, yM, pen);
                    c.DrawLine(xL, yLB, xR, yM, pen);
                    return true;
                }

                if (id == "bitget")
                {
                    using var bg = new SKPaint { IsAntialias = true };
                    bg.Shader = SKShader.CreateLinearGradient(
                        new SKPoint(0, 0), new SKPoint(s, s),
                        [new SKColor(0x00, 0xF0, 0xFF), new SKColor(0x00, 0xB8, 0xD9)],
                        [0f, 1f], SKShaderTileMode.Clamp);
                    c.DrawRect(rect, bg);
                    using var pen = new SKPaint
                    {
                        IsAntialias = true,
                        Style = SKPaintStyle.Stroke,
                        StrokeWidth = s * 0.105f,
                        StrokeCap = SKStrokeCap.Square,
                        StrokeJoin = SKStrokeJoin.Miter,
                        Color = new SKColor(0x09, 0x13, 0x1A),
                    };
                    using var p1 = new SKPath();
                    p1.MoveTo(s * 0.46f, s * 0.24f); p1.LineTo(s * 0.25f, s * 0.45f); p1.LineTo(s * 0.50f, s * 0.58f);
                    c.DrawPath(p1, pen);
                    using var p2 = new SKPath();
                    p2.MoveTo(s * 0.54f, s * 0.76f); p2.LineTo(s * 0.75f, s * 0.55f); p2.LineTo(s * 0.50f, s * 0.42f);
                    c.DrawPath(p2, pen);
                    return true;
                }

                if (id == "gateio")
                {
                    using var bg = new SKPaint { IsAntialias = true, Color = SKColors.White };
                    c.DrawRect(rect, bg);
                    float cx = s * 0.5f, cy = s * 0.5f, rad = s * 0.27f;
                    using var blue = new SKPaint
                    {
                        IsAntialias = true,
                        Style = SKPaintStyle.Stroke,
                        StrokeWidth = s * 0.135f,
                        StrokeCap = SKStrokeCap.Butt,
                        Color = new SKColor(0x23, 0x54, 0xE6),
                    };
                    c.DrawArc(new SKRect(cx - rad, cy - rad, cx + rad, cy + rad), 0f, 270f, false, blue);
                    using var green = new SKPaint { IsAntialias = true, Color = new SKColor(0x17, 0xE6, 0xA1) };
                    float sq = s * 0.17f;
                    c.DrawRect(new SKRect(cx, cy - sq, cx + sq, cy), green);
                    return true;
                }

                if (id == "kucoin")
                {
                    using var bg = new SKPaint { IsAntialias = true };
                    bg.Shader = SKShader.CreateLinearGradient(
                        new SKPoint(0, 0), new SKPoint(s, s),
                        [new SKColor(0x23, 0xC4, 0x93), new SKColor(0x12, 0x99, 0x72)],
                        [0f, 1f], SKShaderTileMode.Clamp);
                    c.DrawRect(rect, bg);
                    using var pen = new SKPaint
                    {
                        IsAntialias = true,
                        Style = SKPaintStyle.Stroke,
                        StrokeWidth = s * 0.095f,
                        StrokeCap = SKStrokeCap.Round,
                        StrokeJoin = SKStrokeJoin.Round,
                        Color = SKColors.White,
                    };
                    c.DrawLine(s * 0.29f, s * 0.24f, s * 0.29f, s * 0.76f, pen);
                    using var kPath = new SKPath();
                    kPath.MoveTo(s * 0.68f, s * 0.30f);
                    kPath.LineTo(s * 0.54f, s * 0.20f);
                    kPath.LineTo(s * 0.31f, s * 0.50f);
                    kPath.LineTo(s * 0.54f, s * 0.80f);
                    kPath.LineTo(s * 0.68f, s * 0.70f);
                    c.DrawPath(kPath, pen);
                    using var dot = new SKPaint { IsAntialias = true, Color = SKColors.White };
                    c.DrawCircle(s * 0.58f, s * 0.50f, s * 0.055f, dot);
                    return true;
                }

                if (id == "hyperliquid")
                {
                    using var bg = new SKPaint { IsAntialias = true, Color = new SKColor(0x07, 0x20, 0x1B) };
                    c.DrawRect(rect, bg);
                    using var mint = new SKPaint { IsAntialias = true, Color = new SKColor(0x88, 0xF7, 0xDC) };
                    // Official smooth Hyperliquid twin-lobe organic droplet mark
                    using var blob = new SKPath();
                    blob.MoveTo(s * 0.29f, s * 0.36f);
                    blob.CubicTo(s * 0.14f, s * 0.36f, s * 0.14f, s * 0.64f, s * 0.29f, s * 0.64f);
                    blob.CubicTo(s * 0.42f, s * 0.64f, s * 0.46f, s * 0.56f, s * 0.54f, s * 0.60f);
                    blob.CubicTo(s * 0.66f, s * 0.76f, s * 0.86f, s * 0.68f, s * 0.86f, s * 0.50f);
                    blob.CubicTo(s * 0.86f, s * 0.32f, s * 0.66f, s * 0.24f, s * 0.54f, s * 0.40f);
                    blob.CubicTo(s * 0.46f, s * 0.44f, s * 0.42f, s * 0.36f, s * 0.29f, s * 0.36f);
                    blob.Close();
                    c.DrawPath(blob, mint);
                    return true;
                }

                if (id == "ibkr")
                {
                    using var bg = new SKPaint { IsAntialias = true, Color = new SKColor(0x11, 0x13, 0x19) };
                    c.DrawRect(rect, bg);
                    using var red = new SKPaint { IsAntialias = true, Color = new SKColor(0xE1, 0x1D, 0x38) };
                    using var darkRed = new SKPaint { IsAntialias = true, Color = new SKColor(0x9E, 0x11, 0x26) };
                    using var tri1 = new SKPath();
                    tri1.MoveTo(s * 0.24f, s * 0.16f); tri1.LineTo(s * 0.52f, s * 0.16f); tri1.LineTo(s * 0.24f, s * 0.58f); tri1.Close();
                    c.DrawPath(tri1, red);
                    using var tri2 = new SKPath();
                    tri2.MoveTo(s * 0.24f, s * 0.58f); tri2.LineTo(s * 0.66f, s * 0.84f); tri2.LineTo(s * 0.24f, s * 0.84f); tri2.Close();
                    c.DrawPath(tri2, darkRed);
                    c.DrawCircle(s * 0.64f, s * 0.50f, s * 0.135f, red);
                    return true;
                }

                if (id == "moomoo")
                {
                    using var bg = new SKPaint { IsAntialias = true };
                    bg.Shader = SKShader.CreateLinearGradient(
                        new SKPoint(0, 0), new SKPoint(s, s),
                        [new SKColor(0xFF, 0x82, 0x1A), new SKColor(0xE8, 0x52, 0x05)],
                        [0f, 1f], SKShaderTileMode.Clamp);
                    c.DrawRect(rect, bg);

                    // 4K 矢量富途/Moomoo 牛角 + 几何 M 徽标
                    using var white = new SKPaint { IsAntialias = true, Color = SKColors.White };
                    using var bull = new SKPath();
                    // 左侧牛角弧线 -> 额头 -> 右侧牛角弧线 -> 脸颊收底
                    bull.MoveTo(s * 0.18f, s * 0.25f);
                    bull.QuadTo(s * 0.24f, s * 0.42f, s * 0.36f, s * 0.39f);
                    bull.LineTo(s * 0.50f, s * 0.47f);
                    bull.LineTo(s * 0.64f, s * 0.39f);
                    bull.QuadTo(s * 0.76f, s * 0.42f, s * 0.82f, s * 0.25f);
                    bull.QuadTo(s * 0.84f, s * 0.48f, s * 0.72f, s * 0.54f);
                    bull.LineTo(s * 0.72f, s * 0.75f);
                    bull.LineTo(s * 0.59f, s * 0.75f);
                    bull.LineTo(s * 0.59f, s * 0.57f);
                    bull.LineTo(s * 0.50f, s * 0.65f);
                    bull.LineTo(s * 0.41f, s * 0.57f);
                    bull.LineTo(s * 0.41f, s * 0.75f);
                    bull.LineTo(s * 0.28f, s * 0.75f);
                    bull.LineTo(s * 0.28f, s * 0.54f);
                    bull.QuadTo(s * 0.16f, s * 0.48f, s * 0.18f, s * 0.25f);
                    bull.Close();
                    c.DrawPath(bull, white);
                    return true;
                }

                return false;
            }

            private static SKColor ParseSkColor(string hex)
            {
                try
                {
                    var c = Color.Parse(hex);
                    return new SKColor(c.R, c.G, c.B, c.A);
                }
                catch { return new SKColor(0x18, 0x1C, 0x26); }
            }
        }
    }
}
