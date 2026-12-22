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

public sealed record HeatmapTile(string Symbol, string Name, double Price, double ChangePct, string SubHint = "");

/// <summary>
/// 120fps 纯 Skia GPU 真亚克力交互式行业板块热力图（支持紧凑 3×4 与全幅 4×3 两种布局）：
/// - 按实时涨跌幅动态映射红绿冷暖梯度，与 Win11 原生亚克力毛玻璃自然融合
/// - 悬停柔和亮边、点击发射 TileClicked(symbol) 直跳 K 线深度分析
/// </summary>
public sealed class SkiaMarketHeatmap : Control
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

    private List<HeatmapTile> _tiles = [];
    private List<(SKRect Rect, HeatmapTile Tile)> _hitRects = [];
    private int _hoverIdx = -1;
    private bool _isLight;
    private bool _isGlass = true;

    public int Columns { get; set; } = 4;
    public bool CompactMode { get; set; }
    public bool IsLightTheme { get => _isLight; set { _isLight = value; InvalidateVisual(); } }
    public bool IsGlassBackdrop { get => _isGlass; set { _isGlass = value; InvalidateVisual(); } }

    public event Action<string>? TileClicked;

    public SkiaMarketHeatmap()
    {
        ClipToBounds = true;
        Cursor = new Cursor(StandardCursorType.Hand);
        AttachedToVisualTree += (_, _) =>
        {
            GlobalFontChanged -= OnFontChanged;
            GlobalFontChanged += OnFontChanged;
            InvalidateVisual();
        };
        DetachedFromVisualTree += (_, _) => GlobalFontChanged -= OnFontChanged;
    }

    private void OnFontChanged() => Dispatcher.UIThread.Post(InvalidateVisual);

    public void SetTiles(IEnumerable<HeatmapTile> tiles)
    {
        _tiles = tiles?.ToList() ?? [];
        InvalidateVisual();
    }

    protected override void OnPointerMoved(PointerEventArgs e)
    {
        base.OnPointerMoved(e);
        var p = e.GetPosition(this);
        int hit = HitTestIdx((float)p.X, (float)p.Y);
        if (hit != _hoverIdx)
        {
            _hoverIdx = hit;
            InvalidateVisual();
        }
    }

    protected override void OnPointerExited(PointerEventArgs e)
    {
        base.OnPointerExited(e);
        if (_hoverIdx != -1)
        {
            _hoverIdx = -1;
            InvalidateVisual();
        }
    }

    protected override void OnPointerPressed(PointerPressedEventArgs e)
    {
        base.OnPointerPressed(e);
        if (!e.GetCurrentPoint(this).Properties.IsLeftButtonPressed) return;
        var p = e.GetPosition(this);
        int hit = HitTestIdx((float)p.X, (float)p.Y);
        if (hit >= 0 && hit < _hitRects.Count)
        {
            TileClicked?.Invoke(_hitRects[hit].Tile.Symbol);
            e.Handled = true;
        }
    }

    private int HitTestIdx(float x, float y)
    {
        for (int i = 0; i < _hitRects.Count; i++)
        {
            if (_hitRects[i].Rect.Contains(x, y)) return i;
        }
        return -1;
    }

    public override void Render(DrawingContext context)
    {
        base.Render(context);
        if (Bounds.Width < 20 || Bounds.Height < 20) return;

        float w = (float)Bounds.Width;
        float h = (float)Bounds.Height;
        int count = _tiles.Count;
        var rects = new List<(SKRect Rect, HeatmapTile Tile)>(count);

        if (count > 0)
        {
            int cols = Math.Max(1, Columns);
            int rows = Math.Max(1, (int)Math.Ceiling(count / (double)cols));
            float gap = CompactMode ? 5f : 7f;
            float pad = CompactMode ? 2f : 4f;
            float cellW = Math.Max(20f, (w - pad * 2f - gap * (cols - 1)) / cols);
            float cellH = Math.Max(22f, (h - pad * 2f - gap * (rows - 1)) / rows);

            for (int i = 0; i < count; i++)
            {
                int r = i / cols;
                int c = i % cols;
                float x = pad + c * (cellW + gap);
                float y = pad + r * (cellH + gap);
                rects.Add((new SKRect(x, y, x + cellW, y + cellH), _tiles[i]));
            }
        }
        _hitRects = rects;
        context.Custom(new HeatmapDrawOp(new Rect(0, 0, Bounds.Width, Bounds.Height), rects, _hoverIdx, _isLight, _isGlass, CompactMode));
    }

    private sealed class HeatmapDrawOp(
        Rect bounds,
        List<(SKRect Rect, HeatmapTile Tile)> items,
        int hoverIdx,
        bool isLight,
        bool isGlass,
        bool compact) : ICustomDrawOperation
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

            try
            {
                RenderCore(c);
            }
            catch
            {
                // 渲染隔离：防止极小缩放瞬间拖垮整窗 Avalonia 渲染帧
            }
        }

        private static string FitText(string text, SKPaint paint, float maxWidth)
        {
            if (string.IsNullOrEmpty(text) || maxWidth <= 8f) return "";
            if (paint.MeasureText(text) <= maxWidth) return text;
            const string ell = "…";
            float ellW = paint.MeasureText(ell);
            int len = text.Length;
            while (len > 1 && paint.MeasureText(text.AsSpan(0, len)) + ellW > maxWidth)
                len--;
            return len > 0 ? text[..len] + ell : "";
        }

        private void RenderCore(SKCanvas c)
        {
            if (bounds.Width < 20 || bounds.Height < 20) return;

            if (items.Count == 0)
            {
                using var emp = KlineChartControl.MakeTextPaint(UiRegular, 11.5f, isLight ? new SKColor(0x64, 0x74, 0x8B) : new SKColor(0x88, 0x92, 0xA2), SKTextAlign.Center);
                c.DrawText(LocaleService.Tr("正在同步美股 12 大板块实时行情…"), (float)bounds.Width * 0.5f, (float)bounds.Height * 0.5f + 4f, emp);
                return;
            }

            using var symP = KlineChartControl.MakeTextPaint(LocaleService.ResolveSkiaTypeface(true, UiSemiBold), compact ? 11.2f : 13.5f, SKColors.White);
            using var nameP = KlineChartControl.MakeTextPaint(LocaleService.ResolveSkiaTypeface(false, UiRegular), compact ? 10.0f : 11.5f, isLight ? new SKColor(0x1E, 0x29, 0x3B) : new SKColor(0xE2, 0xE8, 0xF0));
            using var pctP = KlineChartControl.MakeTextPaint(LocaleService.ResolveSkiaTypeface(true, UiSemiBold), compact ? 10.8f : 14f, SKColors.White);
            using var subP = KlineChartControl.MakeTextPaint(LocaleService.ResolveSkiaTypeface(false, UiRegular), 10.0f, isLight ? new SKColor(0x47, 0x55, 0x69) : new SKColor(0xCB, 0xD5, 0xE1));

            for (int i = 0; i < items.Count; i++)
            {
                var (rect, tile) = items[i];
                if (rect.Width < 18f || rect.Height < 16f) continue;

                bool hover = i == hoverIdx;
                bool live = tile.Price > 0;
                double pct = tile.ChangePct;

                var (fillCol, bdCol, accentCol) = ResolveTilePalette(pct, live, isLight, isGlass, hover);
                float radius = compact ? 7f : 11f;

                using var bgPaint = new SKPaint { Style = SKPaintStyle.Fill, IsAntialias = true };
                if (!compact)
                {
                    // Apple Pro 磨砂玻璃斜向层次微渐变（通透立体、绝不死灰）
                    var topCol = new SKColor(
                        (byte)Math.Min(255, fillCol.Red + (hover ? 26 : 16)),
                        (byte)Math.Min(255, fillCol.Green + (hover ? 26 : 16)),
                        (byte)Math.Min(255, fillCol.Blue + (hover ? 26 : 16)),
                        (byte)Math.Min(245, fillCol.Alpha + (hover ? 24 : 12)));
                    var botCol = new SKColor(
                        (byte)Math.Max(0, fillCol.Red - 10),
                        (byte)Math.Max(0, fillCol.Green - 10),
                        (byte)Math.Max(0, fillCol.Blue - 10),
                        (byte)Math.Max(30, fillCol.Alpha - 12));
                    bgPaint.Shader = SKShader.CreateLinearGradient(
                        new SKPoint(rect.Left, rect.Top),
                        new SKPoint(rect.Right, rect.Bottom),
                        [topCol, botCol],
                        [0f, 1f],
                        SKShaderTileMode.Clamp);
                }
                else
                {
                    bgPaint.Color = fillCol;
                }
                using var bdPaint = new SKPaint { Color = bdCol, Style = SKPaintStyle.Stroke, StrokeWidth = hover ? 1.5f : 1f, IsAntialias = true };
                c.DrawRoundRect(rect, radius, radius, bgPaint);
                if (!compact)
                {
                    // 顶部 1px Apple 玻璃漫反射微高光内边
                    using var sheen = new SKPaint
                    {
                        IsAntialias = true,
                        Style = SKPaintStyle.Stroke,
                        StrokeWidth = 1f,
                        Color = new SKColor(0xFF, 0xFF, 0xFF, hover ? (byte)0x42 : (byte)0x1E),
                    };
                    c.DrawLine(rect.Left + radius, rect.Top + 1f, rect.Right - radius, rect.Top + 1f, sheen);
                }
                c.DrawRoundRect(rect, radius, radius, bdPaint);

                float padX = compact ? MathF.Min(7f, rect.Width * 0.08f) : 12f;
                float padY = compact ? MathF.Min(5f, rect.Height * 0.14f) : 10f;
                string pctStr = live ? $"{(pct >= 0 ? "+" : "")}{pct:0.00}%" : "--";
                string tileName = LocaleService.Tr(tile.Name);

                c.Save();
                using var clipRr = new SKRoundRect(rect, radius, radius);
                c.ClipRoundRect(clipRr, SKClipOperation.Intersect, true);

                if (compact || rect.Height < 56f)
                {
                    // 自适应字号，确保任何合法窗口尺寸下绝无文字重叠
                    float dynSize = Math.Clamp(MathF.Min(rect.Height * 0.34f, rect.Width * 0.135f), 8.8f, 11.4f);
                    symP.TextSize = dynSize;
                    pctP.TextSize = Math.Clamp(dynSize - 0.3f, 8.6f, 11.0f);
                    subP.TextSize = Math.Clamp(dynSize - 1.2f, 8.2f, 9.8f);

                    if (rect.Height < 46f)
                    {
                        // 紧凑单行模式：严格测量右侧涨跌幅宽度，左侧板块名精准裁切，物理零重叠！
                        float midY = rect.MidY + dynSize * 0.36f;
                        pctP.Color = accentCol;
                        pctP.TextAlign = SKTextAlign.Right;
                        float pctW = pctP.MeasureText(pctStr);
                        c.DrawText(pctStr, rect.Right - padX, midY, pctP);

                        float availNameW = rect.Width - padX * 2f - pctW - 6f;
                        if (availNameW > 12f)
                        {
                            symP.Color = isLight ? new SKColor(0x0F, 0x17, 0x2A) : new SKColor(0xF8, 0xFA, 0xFC);
                            symP.TextAlign = SKTextAlign.Left;
                            c.DrawText(FitText(tileName, symP, availNameW), rect.Left + padX, midY, symP);
                        }
                    }
                    else
                    {
                        // 两行安全间距模式：上行(左板块名 + 右代码)，下行(左涨跌幅)
                        float topBase = rect.Top + padY + dynSize;
                        float botBase = rect.Bottom - padY - 1f;
                        float symW = 0f;
                        if (rect.Width >= 96f)
                        {
                            subP.TextAlign = SKTextAlign.Right;
                            symW = subP.MeasureText(tile.Symbol) + 6f;
                            c.DrawText(tile.Symbol, rect.Right - padX, topBase, subP);
                        }
                        symP.Color = isLight ? new SKColor(0x0F, 0x17, 0x2A) : new SKColor(0xF8, 0xFA, 0xFC);
                        symP.TextAlign = SKTextAlign.Left;
                        c.DrawText(FitText(tileName, symP, rect.Width - padX * 2f - symW), rect.Left + padX, topBase, symP);

                        pctP.Color = accentCol;
                        pctP.TextAlign = SKTextAlign.Left;
                        c.DrawText(FitText(pctStr, pctP, rect.Width - padX * 2f), rect.Left + padX, botBase, pctP);
                    }
                }
                else
                {
                    // Apple Pro 全幅模式：左上大号板块名 + 右上代码玻璃胶囊，居中超大号涨跌幅，底部左现价 + 右龙头/说明
                    float scaleH = Math.Clamp(rect.Height / 108f, 0.85f, 1.32f);
                    symP.TextSize = 13.5f * scaleH;
                    pctP.TextSize = 18.5f * scaleH;
                    subP.TextSize = 10.5f * Math.Min(1.15f, scaleH);
                    nameP.TextSize = 12.0f * Math.Min(1.15f, scaleH);

                    float padFullX = Math.Clamp(rect.Width * 0.065f, 11f, 18f);
                    float padFullY = Math.Clamp(rect.Height * 0.11f, 10f, 16f);

                    // 右上代码玻璃徽标胶囊
                    float symTxtW = subP.MeasureText(tile.Symbol);
                    float pillW = symTxtW + 12f;
                    float pillH = subP.TextSize + 7f;
                    var pillRect = new SKRect(rect.Right - padFullX - pillW, rect.Top + padFullY - 1f, rect.Right - padFullX, rect.Top + padFullY - 1f + pillH);
                    using var pillBg = new SKPaint { IsAntialias = true, Color = isLight ? new SKColor(0x0F, 0x17, 0x2A, 0x14) : new SKColor(0xFF, 0xFF, 0xFF, 0x1A) };
                    c.DrawRoundRect(pillRect, 5f, 5f, pillBg);
                    subP.TextAlign = SKTextAlign.Center;
                    subP.Color = isLight ? new SKColor(0x1E, 0x29, 0x3B) : new SKColor(0xE8, 0xEE, 0xF7);
                    c.DrawText(tile.Symbol, pillRect.MidX, pillRect.MidY + subP.TextSize * 0.35f, subP);

                    symP.Color = isLight ? new SKColor(0x0F, 0x17, 0x2A) : new SKColor(0xFA, 0xFC, 0xFF);
                    symP.TextAlign = SKTextAlign.Left;
                    c.DrawText(FitText(tileName, symP, rect.Width - padFullX * 2f - pillW - 8f), rect.Left + padFullX, rect.Top + padFullY + symP.TextSize * 0.92f, symP);

                    pctP.Color = accentCol;
                    pctP.TextAlign = SKTextAlign.Left;
                    float midY = rect.MidY + pctP.TextSize * 0.32f;
                    c.DrawText(pctStr, rect.Left + padFullX, midY, pctP);

                    if (rect.Height >= 76f)
                    {
                        string botLeft = live
                            ? (tile.Price >= 1000 ? $"${tile.Price:N1}" : $"${tile.Price.ToString("0.00", CultureInfo.InvariantCulture)}")
                            : LocaleService.Tr("同步中…");
                        nameP.TextAlign = SKTextAlign.Left;
                        nameP.Color = isLight ? new SKColor(0x1E, 0x29, 0x3B) : new SKColor(0xEA, 0xF0, 0xF8);
                        c.DrawText(botLeft, rect.Left + padFullX, rect.Bottom - padFullY, nameP);

                        if (!string.IsNullOrWhiteSpace(tile.SubHint) && rect.Width >= 126f)
                        {
                            subP.TextAlign = SKTextAlign.Right;
                            subP.Color = isLight ? new SKColor(0x47, 0x55, 0x69) : new SKColor(0xB8, 0xC4, 0xD6);
                            float leftW = nameP.MeasureText(botLeft) + 10f;
                            c.DrawText(FitText(LocaleService.Tr(tile.SubHint), subP, rect.Width - padFullX * 2f - leftW), rect.Right - padFullX, rect.Bottom - padFullY, subP);
                        }
                    }
                }
                c.Restore();
            }
        }

        private static (SKColor Fill, SKColor Border, SKColor Accent) ResolveTilePalette(double pct, bool live, bool light, bool glass, bool hover)
        {
            if (!live || Math.Abs(pct) < 0.02)
            {
                var f = light
                    ? new SKColor(0xE2, 0xE8, 0xF0, glass ? (byte)0x88 : (byte)0xDD)
                    : new SKColor(0x3F, 0x3F, 0x46, glass ? (byte)0x55 : (byte)0xCC);
                var b = hover
                    ? new SKColor(0x60, 0xA5, 0xFA, 0xCC)
                    : (light ? new SKColor(0x0F, 0x17, 0x2A, 0x1C) : new SKColor(0xFF, 0xFF, 0xFF, 0x1C));
                var a = light ? new SKColor(0x47, 0x55, 0x69) : new SKColor(0xA1, 0xA1, 0xAA);
                return (f, b, a);
            }

            float intensity = (float)Math.Clamp(Math.Abs(pct) / 2.2, 0.25, 1.0);
            if (pct > 0)
            {
                byte alpha = (byte)(glass ? (48 + intensity * 92) : (70 + intensity * 116));
                if (hover) alpha = (byte)Math.Min(235, alpha + 28);
                var f = light ? new SKColor(0x16, 0xA3, 0x4A, alpha) : new SKColor(0x28, 0xC7, 0x6F, alpha);
                var b = new SKColor(0x30, 0xD1, 0x58, hover ? (byte)0xF0 : (byte)0x78);
                var a = light ? new SKColor(0x14, 0x53, 0x2D) : new SKColor(0x7C, 0xF5, 0xA8);
                return (f, b, a);
            }
            else
            {
                byte alpha = (byte)(glass ? (48 + intensity * 92) : (70 + intensity * 116));
                if (hover) alpha = (byte)Math.Min(235, alpha + 28);
                var f = light ? new SKColor(0xDC, 0x26, 0x26, alpha) : new SKColor(0xF0, 0x3E, 0x3E, alpha);
                var b = new SKColor(0xFF, 0x5A, 0x52, hover ? (byte)0xF0 : (byte)0x78);
                var a = light ? new SKColor(0x7F, 0x1D, 0x1D) : new SKColor(0xFF, 0xA8, 0xA8);
                return (f, b, a);
            }
        }
    }
}
