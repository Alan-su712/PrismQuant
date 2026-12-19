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
        GlobalFontChanged += OnFontChanged;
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

            if (items.Count == 0)
            {
                using var emp = KlineChartControl.MakeTextPaint(UiRegular, 11.5f, isLight ? new SKColor(0x64, 0x74, 0x8B) : new SKColor(0x88, 0x92, 0xA2), SKTextAlign.Center);
                c.DrawText(LocaleService.Tr("正在同步美股 12 大板块实时行情…"), (float)bounds.Width * 0.5f, (float)bounds.Height * 0.5f + 4f, emp);
                return;
            }

            using var symP = KlineChartControl.MakeTextPaint(UiSemiBold, compact ? 11.5f : 13.5f, SKColors.White);
            using var nameP = KlineChartControl.MakeTextPaint(UiRegular, compact ? 10.2f : 11.5f, isLight ? new SKColor(0x1E, 0x29, 0x3B) : new SKColor(0xE2, 0xE8, 0xF0));
            using var pctP = KlineChartControl.MakeTextPaint(UiSemiBold, compact ? 11.2f : 14f, SKColors.White);
            using var subP = KlineChartControl.MakeTextPaint(UiRegular, 10.5f, isLight ? new SKColor(0x47, 0x55, 0x69) : new SKColor(0xCB, 0xD5, 0xE1));

            for (int i = 0; i < items.Count; i++)
            {
                var (rect, tile) = items[i];
                bool hover = i == hoverIdx;
                bool live = tile.Price > 0;
                double pct = tile.ChangePct;

                var (fillCol, bdCol, accentCol) = ResolveTilePalette(pct, live, isLight, isGlass, hover);
                float radius = compact ? 6f : 8f;

                using var bgPaint = new SKPaint { Color = fillCol, Style = SKPaintStyle.Fill, IsAntialias = true };
                using var bdPaint = new SKPaint { Color = bdCol, Style = SKPaintStyle.Stroke, StrokeWidth = hover ? 1.5f : 1f, IsAntialias = true };
                c.DrawRoundRect(rect, radius, radius, bgPaint);
                c.DrawRoundRect(rect, radius, radius, bdPaint);

                float padX = compact ? 8f : 12f;
                float padY = compact ? 7f : 10f;
                string pctStr = live ? $"{(pct >= 0 ? "+" : "")}{pct:0.00}%" : "--";

                string tileName = LocaleService.Tr(tile.Name);
                if (compact)
                {
                    symP.Color = isLight ? new SKColor(0x0F, 0x17, 0x2A) : new SKColor(0xF8, 0xFA, 0xFC);
                    symP.TextAlign = SKTextAlign.Left;
                    c.DrawText(tileName, rect.Left + padX, rect.Top + padY + 9f, symP);

                    pctP.Color = accentCol;
                    pctP.TextAlign = SKTextAlign.Left;
                    c.DrawText(pctStr, rect.Left + padX, rect.Bottom - padY - 1f, pctP);

                    subP.TextAlign = SKTextAlign.Right;
                    c.DrawText(tile.Symbol, rect.Right - padX, rect.Top + padY + 9f, subP);
                }
                else
                {
                    // 全幅模式：左上板块名 + 右上代码，中间醒目涨跌幅，底部现价与龙头提示
                    symP.Color = isLight ? new SKColor(0x0F, 0x17, 0x2A) : new SKColor(0xF8, 0xFA, 0xFC);
                    symP.TextAlign = SKTextAlign.Left;
                    c.DrawText(tileName, rect.Left + padX, rect.Top + padY + 11f, symP);

                    subP.TextAlign = SKTextAlign.Right;
                    c.DrawText(tile.Symbol, rect.Right - padX, rect.Top + padY + 11f, subP);

                    pctP.Color = accentCol;
                    pctP.TextAlign = SKTextAlign.Left;
                    float midY = rect.MidY + 6f;
                    c.DrawText(pctStr, rect.Left + padX, midY, pctP);

                    string botLeft = live ? $"${tile.Price.ToString("0.00", CultureInfo.InvariantCulture)}" : LocaleService.Tr("同步中…");
                    nameP.TextAlign = SKTextAlign.Left;
                    c.DrawText(botLeft, rect.Left + padX, rect.Bottom - padY, nameP);

                    if (!string.IsNullOrWhiteSpace(tile.SubHint) && rect.Width >= 120f)
                    {
                        subP.TextAlign = SKTextAlign.Right;
                        c.DrawText(LocaleService.Tr(tile.SubHint), rect.Right - padX, rect.Bottom - padY, subP);
                    }
                }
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
                byte alpha = (byte)(glass ? (42 + intensity * 86) : (64 + intensity * 110));
                if (hover) alpha = (byte)Math.Min(230, alpha + 28);
                var f = light ? new SKColor(0x16, 0xA3, 0x4A, alpha) : new SKColor(0x10, 0xB9, 0x81, alpha);
                var b = new SKColor(0x22, 0xC5, 0x5E, hover ? (byte)0xE8 : (byte)0x68);
                var a = light ? new SKColor(0x14, 0x53, 0x2D) : new SKColor(0x6E, 0xE7, 0xB7);
                return (f, b, a);
            }
            else
            {
                byte alpha = (byte)(glass ? (42 + intensity * 86) : (64 + intensity * 110));
                if (hover) alpha = (byte)Math.Min(230, alpha + 28);
                var f = light ? new SKColor(0xDC, 0x26, 0x26, alpha) : new SKColor(0xEF, 0x44, 0x44, alpha);
                var b = new SKColor(0xF8, 0x71, 0x71, hover ? (byte)0xE8 : (byte)0x68);
                var a = light ? new SKColor(0x7F, 0x1D, 0x1D) : new SKColor(0xFC, 0xA5, 0xA5);
                return (f, b, a);
            }
        }
    }
}
