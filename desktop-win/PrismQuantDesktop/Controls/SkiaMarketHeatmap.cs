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

public sealed record HeatmapTile(string Symbol, string Name, double Price, double ChangePct, string SubHint = "", bool HasChange = true)
{
    internal HeatmapTile[] Members { get; init; } = [];
}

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

    internal static void SetGlobalFont(SKTypeface? reg, SKTypeface? bold)
    {
        if (reg != null) UiRegular = reg;
        if (bold != null) UiSemiBold = bold;
        GlobalFontChanged?.Invoke();
    }

    private List<HeatmapTile> _tiles = [];
    private List<(SKRect Rect, HeatmapTile Tile)> _hitRects = [];
    private int _hoverIdx = -1;
    private bool _isLight;
    private bool _isGlass = true;

    public int Columns { get; set; } = 4;
    public bool CompactMode { get; set; }
    internal bool SectorMode { get; init; }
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
        if (SectorMode || CompactMode)
        {
            _hitRects = [];
            _hoverIdx = -1;
            ToolTip.SetTip(this, null);
        }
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
            if (SectorMode || CompactMode)
            {
                var tile = hit < 0 ? null : _hitRects[hit].Tile;
                string? tip = tile == null ? null : $"{tile.Symbol}  {LocaleService.Tr(tile.Name)}";
                if (tile?.Price > 0) tip += $"   {QuoteDisplay.Price(tile.Price)}";
                ToolTip.SetTip(this, tip);
            }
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
            float gap = SectorMode || CompactMode ? UiScale.Fine : UiScale.Unit;
            float pad = gap;
            float cellW = Math.Max(20f, (w - pad * 2f - gap * (cols - 1)) / cols);
            float cellH = Math.Max(22f, (h - pad * 2f - gap * (rows - 1)) / rows);

            for (int i = 0; i < count; i++)
            {
                int r = i / cols;
                int c = i % cols;
                float x = pad + c * (cellW + gap);
                float y = pad + r * (cellH + gap);
                var tile = _tiles[i];
                if (tile.Members.Length > 0 && cellH >= UiScale.TitleBar + UiScale.Section && cellW >= UiScale.Rail * tile.Members.Length)
                {
                    float memberWidth = (cellW + 1) / tile.Members.Length;
                    rects.Add((new SKRect(x, y, x + cellW, y + (float)UiScale.CompactControl), tile));
                    for (int j = 0; j < tile.Members.Length; j++)
                    {
                        float left = x + j * memberWidth;
                        rects.Add((new SKRect(left, y + (float)UiScale.CompactControl + 1, left + memberWidth - 1, y + cellH), tile.Members[j]));
                    }
                }
                else rects.Add((new SKRect(x, y, x + cellW, y + cellH), tile));
            }
        }
        _hitRects = rects;
        context.Custom(new HeatmapDrawOp(new Rect(0, 0, Bounds.Width, Bounds.Height), rects, _hoverIdx, _isLight, _isGlass, CompactMode, SectorMode));
    }

    private sealed class HeatmapDrawOp(
        Rect bounds,
        List<(SKRect Rect, HeatmapTile Tile)> items,
        int hoverIdx,
        bool isLight,
        bool isGlass,
        bool compact, bool sector) : ICustomDrawOperation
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
                c.DrawText(LocaleService.Tr("暂无板块行情"), (float)bounds.Width * 0.5f, (float)bounds.Height * 0.5f + 4f, emp);
                return;
            }

            using var symP = KlineChartControl.MakeTextPaint(LocaleService.ResolveSkiaTypeface(true, UiSemiBold), compact ? 11.2f : 13.5f, SKColors.White);
            using var nameP = KlineChartControl.MakeTextPaint(LocaleService.ResolveSkiaTypeface(false, UiRegular), compact ? 10.0f : 11.5f, isLight ? new SKColor(0x1E, 0x29, 0x3B) : new SKColor(0xE2, 0xE8, 0xF0));
            using var pctP = KlineChartControl.MakeTextPaint(LocaleService.ResolveSkiaTypeface(true, UiSemiBold), compact ? 10.8f : 14f, SKColors.White);
            using var subP = KlineChartControl.MakeTextPaint(LocaleService.ResolveSkiaTypeface(false, UiRegular), 10.0f, isLight ? new SKColor(0x47, 0x55, 0x69) : new SKColor(0xCB, 0xD5, 0xE1));
            using var bgPaint = new SKPaint { Style = SKPaintStyle.Fill, IsAntialias = true };

            for (int i = 0; i < items.Count; i++)
            {
                var (rect, tile) = items[i];
                if (rect.Width < 18f || rect.Height < 16f) continue;

                bool hover = i == hoverIdx;
                bool live = tile.Price > 0;
                bool usdt = tile.Symbol.EndsWith("USDT", StringComparison.Ordinal);
                string code = usdt ? tile.Symbol[..^4] : tile.Symbol;
                double pct = tile.HasChange ? tile.ChangePct : 0;

                var (fillCol, bdCol, accentCol) = ResolveTilePalette(pct, live, isLight, isGlass, hover);
                bgPaint.Color = fillCol;
                if (sector || compact) c.DrawRect(rect, bgPaint);
                else c.DrawRoundRect(rect, UiScale.Unit, UiScale.Unit, bgPaint);
                if (hover)
                {
                    using var outline = new SKPaint { Color = bdCol, Style = SKPaintStyle.Stroke, StrokeWidth = UiScale.Fine, IsAntialias = true };
                    c.DrawRoundRect(rect, UiScale.Unit, UiScale.Unit, outline);
                }

                float padX = compact ? MathF.Min(7f, rect.Width * 0.08f) : 12f;
                float padY = compact ? MathF.Min(5f, rect.Height * 0.14f) : 10f;
                string pctStr = live && tile.HasChange ? QuoteDisplay.Change(pct) : "—";
                string tileName = LocaleService.Tr(tile.Name);
                if (tileName == code) code = "";

                c.Save();
                c.ClipRect(rect);

                if (sector || compact)
                {
                    float width = rect.Width - UiScale.Gap;
                    symP.TextSize = (float)(rect.Height >= UiScale.Field ? UiScale.Caption : UiScale.Micro);
                    pctP.TextSize = symP.TextSize;
                    symP.Color = pctP.Color = WorkstationTheme.Text.Ink(isLight);
                    if (rect.Height >= UiScale.Tab)
                    {
                        string title = symP.MeasureText(tileName) <= width || code.Length == 0 ? tileName : code;
                        symP.TextAlign = pctP.TextAlign = SKTextAlign.Center;
                        c.DrawText(FitText(title, symP, width), rect.MidX, rect.MidY - UiScale.Fine, symP);
                        c.DrawText(FitText(pctStr, pctP, width), rect.MidX, rect.MidY + (float)UiScale.Body, pctP);
                    }
                    else
                    {
                        float baseY = rect.MidY + UiScale.Unit;
                        symP.TextAlign = SKTextAlign.Left;
                        pctP.TextAlign = SKTextAlign.Right;
                        float space = width - pctP.MeasureText(pctStr) - UiScale.Unit;
                        string title = symP.MeasureText(tileName) <= space || code.Length == 0 ? tileName : code;
                        c.DrawText(FitText(title, symP, space), rect.Left + UiScale.Unit, baseY, symP);
                        c.DrawText(pctStr, rect.Right - UiScale.Unit, baseY, pctP);
                    }
                }
                else if (rect.Height < 56f)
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
                            string display = usdt && code.Length > 0 && symP.MeasureText(tileName) > availNameW ? code : tileName;
                            c.DrawText(FitText(display, symP, availNameW), rect.Left + padX, midY, symP);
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
                            symW = subP.MeasureText(code) + 6f;
                            c.DrawText(code, rect.Right - padX, topBase, subP);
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

                    float codeWidth = subP.MeasureText(code);
                    subP.TextAlign = SKTextAlign.Right;
                    subP.Color = isLight ? new SKColor(0x1E, 0x29, 0x3B) : new SKColor(0xE8, 0xEE, 0xF7);
                    c.DrawText(code, rect.Right - padFullX, rect.Top + padFullY + symP.TextSize * 0.92f, subP);

                    symP.Color = isLight ? new SKColor(0x0F, 0x17, 0x2A) : new SKColor(0xFA, 0xFC, 0xFF);
                    symP.TextAlign = SKTextAlign.Left;
                    c.DrawText(FitText(tileName, symP, rect.Width - padFullX * 2f - codeWidth - 8f), rect.Left + padFullX, rect.Top + padFullY + symP.TextSize * 0.92f, symP);

                    pctP.Color = accentCol;
                    pctP.TextAlign = SKTextAlign.Left;
                    float midY = rect.MidY + pctP.TextSize * 0.32f;
                    c.DrawText(pctStr, rect.Left + padFullX, midY, pctP);

                    if (rect.Height >= 76f)
                    {
                        string botLeft = live
                            ? (usdt ? "" : "$") + QuoteDisplay.Price(tile.Price)
                            : LocaleService.Tr("暂无报价");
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
            if (!live || pct == 0)
            {
                var fill = WorkstationTheme.Text.Ink(light).WithAlpha(glass ? (byte)14 : (byte)18);
                var edge = hover ? WorkstationTheme.Highlight.Ink(light) : WorkstationTheme.Text.Ink(light).WithAlpha(28);
                return (fill, edge, WorkstationTheme.Muted.Ink(light));
            }

            float intensity = (float)Math.Clamp(Math.Abs(pct) / 2.2, 0.25, 1.0);
            if (pct > 0)
            {
                byte alpha = (byte)(glass ? (32 + intensity * 72) : (42 + intensity * 95));
                if (hover) alpha = (byte)Math.Min(235, alpha + 28);
                var f = light ? new SKColor(0x16, 0xA3, 0x4A, alpha) : new SKColor(0x10, 0xAF, 0x83, alpha);
                var b = new SKColor(0x30, 0xD1, 0x58, hover ? (byte)0xF0 : (byte)0x78);
                var a = light ? new SKColor(0x14, 0x53, 0x2D) : new SKColor(0x90, 0xFF, 0xDA);
                return (f, b, a);
            }
            else
            {
                byte alpha = (byte)(glass ? (32 + intensity * 72) : (42 + intensity * 95));
                if (hover) alpha = (byte)Math.Min(235, alpha + 28);
                var f = light ? new SKColor(0xDC, 0x26, 0x26, alpha) : new SKColor(0xD0, 0x3A, 0x56, alpha);
                var b = new SKColor(0xFF, 0x5A, 0x52, hover ? (byte)0xF0 : (byte)0x78);
                var a = light ? new SKColor(0x7F, 0x1D, 0x1D) : new SKColor(0xFF, 0xBB, 0xC2);
                return (f, b, a);
            }
        }
    }
}
