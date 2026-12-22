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

public enum GridColAlign { Left, Center, Right }
public enum GridColKind { Text, Symbol, Numeric, Pnl, Badge }

public sealed class MarketGridColumn
{
    public string Header { get; set; }
    public float FixedWidth { get; }
    public float Weight { get; }
    public GridColKind Kind { get; }
    public GridColAlign Align { get; }

    public MarketGridColumn(
        string header,
        float fixedWidth = 0,
        float weight = 1,
        GridColKind kind = GridColKind.Text,
        GridColAlign? align = null)
    {
        Header = header;
        FixedWidth = fixedWidth;
        Weight = fixedWidth <= 0 ? (weight <= 0 ? 1f : weight) : 0f;
        Kind = kind;
        Align = align ?? (kind is GridColKind.Numeric or GridColKind.Pnl ? GridColAlign.Right : GridColAlign.Left);
    }
}

/// <summary>
/// Avalonia 11 原生共享 GPU SKCanvas 零拷贝 120fps 金融数据表引擎：
/// - 通过 ISkiaSharpApiLeaseFeature 直接在主 Skia 管线上绘制，零位图拷贝、真 120fps
/// - 物理阻尼平滑滚轮、列头排序、盈亏红绿分色、深度条、截断悬浮提示、透明亚克力融合
/// </summary>
public sealed class SkiaMarketGrid : Control
{
    private static bool _globalLight;
    private static bool _globalGlass = true;
    private static string _globalRenderMode = "smooth";
    private static event Action? GlobalThemeChanged;

    private static SKTypeface UiRegular = SKTypeface.FromFamilyName("Microsoft YaHei UI", SKFontStyleWeight.Normal, SKFontStyleWidth.Normal, SKFontStyleSlant.Upright) ?? SKTypeface.Default;
    private static SKTypeface UiSemiBold = SKTypeface.FromFamilyName("Microsoft YaHei UI", SKFontStyleWeight.SemiBold, SKFontStyleWidth.Normal, SKFontStyleSlant.Upright) ?? SKTypeface.Default;
    private static SKTypeface NumRegular = UiRegular;
    private static SKTypeface NumBold = UiSemiBold;

    private static readonly SKColor GainColor = new(0x22, 0xC5, 0x5E);
    private static readonly SKColor LossColor = new(0xEF, 0x44, 0x44);
    private static readonly SKColor WarnColor = new(0xEA, 0xB3, 0x08);
    private static readonly SKColor AccentBlue = new(0x60, 0xA5, 0xFA);

    /// <summary>按当前语言返回合适字体（日/韩/繁中自动优先对应系统字体，避免缺字豆腐块）。</summary>
    private static SKTypeface ResolveTextFace(bool bold)
    {
        var baseFace = bold ? UiSemiBold : UiRegular;
        return LocaleService.ResolveSkiaTypeface(bold, baseFace);
    }

    public static void SetGlobalTheme(bool isLight, bool isGlass = true)
    {
        if (_globalLight == isLight && _globalGlass == isGlass) return;
        _globalLight = isLight;
        _globalGlass = isGlass;
        GlobalThemeChanged?.Invoke();
    }

    public static void SetGlobalFont(string familyName, string? regularTtfPath, string? boldTtfPath, string renderMode)
    {
        try
        {
            SKTypeface? reg = (!string.IsNullOrEmpty(regularTtfPath) && System.IO.File.Exists(regularTtfPath))
                ? SKTypeface.FromFile(regularTtfPath)
                : SKTypeface.FromFamilyName(familyName, SKFontStyleWeight.Normal, SKFontStyleWidth.Normal, SKFontStyleSlant.Upright);
            SKTypeface? bold = (!string.IsNullOrEmpty(boldTtfPath) && System.IO.File.Exists(boldTtfPath))
                ? SKTypeface.FromFile(boldTtfPath)
                : SKTypeface.FromFamilyName(familyName, SKFontStyleWeight.SemiBold, SKFontStyleWidth.Normal, SKFontStyleSlant.Upright);
            if (reg != null) { UiRegular = reg; NumRegular = reg; }
            if (bold != null) { UiSemiBold = bold; NumBold = bold; }
        }
        catch { }

        _globalRenderMode = renderMode;
        GlobalThemeChanged?.Invoke();
    }

    private sealed class RowEntry
    {
        public required object Data { get; init; }
        public required string[] Cells { get; init; }
        public double DepthPct { get; init; }
        public int DepthDir { get; init; }
    }

    private readonly Stopwatch _clock = Stopwatch.StartNew();
    private readonly DispatcherTimer _animTimer;
    private double _lastFrameSec;

    private List<MarketGridColumn> _columns = [];
    private List<RowEntry> _sourceRows = [];
    private List<RowEntry> _viewRows = [];
    private float[] _colWidths = [];
    private float[] _colStarts = [];

    private float _scrollY;
    private float _targetScrollY;
    private float _hoverY = -100f;
    private float _targetHoverY = -100f;
    private int _hoverRow = -1;
    private int _hoverHeaderCol = -1;
    private int _selectedIndex = -1;

    /// <summary>当前右键/悬停优先或选中行的业务对象，便于 ContextMenu 零点击直取。</summary>
    public object? SelectedData =>
        (_hoverRow >= 0 && _hoverRow < _viewRows.Count) ? _viewRows[_hoverRow].Data
        : (_selectedIndex >= 0 && _selectedIndex < _viewRows.Count ? _viewRows[_selectedIndex].Data : null);
    private int _sortCol = -1;
    private bool _sortAsc = true;
    private DateTime _lastClickAt = DateTime.MinValue;
    private int _lastClickRow = -1;
    private string? _lastTooltip;

    public float HeaderHeight { get; set; } = 30f;
    public float RowHeight { get; set; } = 32f;
    public float CornerRadius { get; set; } = 10f;
    public string EmptyText { get; set; } = "暂无数据";
    public bool AllowSort { get; set; } = true;

    public int RowCount => _viewRows.Count;
    public object? SelectedItem => (_selectedIndex >= 0 && _selectedIndex < _viewRows.Count) ? _viewRows[_selectedIndex].Data : null;

    public event Action<object?>? SelectionChanged;
    public event Action<object>? RowDoubleClicked;

    public SkiaMarketGrid()
    {
        Focusable = true;
        ClipToBounds = true;
        _animTimer = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(16) };
        _animTimer.Tick += OnAnimTick;

        AttachedToVisualTree += (_, _) =>
        {
            GlobalThemeChanged += OnThemeChanged;
            InvalidateVisual();
        };
        DetachedFromVisualTree += (_, _) =>
        {
            GlobalThemeChanged -= OnThemeChanged;
            _animTimer.Stop();
        };
    }

    private void OnThemeChanged() => Dispatcher.UIThread.Post(InvalidateVisual);

    public void SetColumns(params MarketGridColumn[] columns)
    {
        _columns = [.. columns];
        _colWidths = new float[_columns.Count];
        _colStarts = new float[_columns.Count];
        InvalidateVisual();
    }

    public void SetColumnHeaders(params string[] headers)
    {
        for (int i = 0; i < headers.Length && i < _columns.Count; i++)
            _columns[i].Header = headers[i];
        InvalidateVisual();
    }

    public void SetRows<T>(IEnumerable<T> items, Func<T, string[]> cellExtractor, Func<T, (double depthPct, int depthDir)>? depthExtractor = null)
    {
        object? prevSelected = SelectedItem;
        var list = new List<RowEntry>();
        foreach (var item in items)
        {
            if (item == null) continue;
            var cells = cellExtractor(item) ?? [];
            var (dp, dd) = depthExtractor != null ? depthExtractor(item) : (0.0, 0);
            list.Add(new RowEntry { Data = item, Cells = cells, DepthPct = dp, DepthDir = dd });
        }
        _sourceRows = list;
        RebuildViewRows();

        _selectedIndex = prevSelected != null ? _viewRows.FindIndex(r => Equals(r.Data, prevSelected)) : -1;
        float max = MaxScrollY();
        _scrollY = Math.Clamp(_scrollY, 0f, max);
        _targetScrollY = Math.Clamp(_targetScrollY, 0f, max);
        InvalidateVisual();
    }

    public void SetRows(IEnumerable<(object Data, string[] Cells, double DepthPct, int DepthDir)> rows)
    {
        object? prevSelected = SelectedItem;
        var list = new List<RowEntry>();
        foreach (var r in rows)
        {
            if (r.Data == null) continue;
            list.Add(new RowEntry { Data = r.Data, Cells = r.Cells ?? [], DepthPct = r.DepthPct, DepthDir = r.DepthDir });
        }
        _sourceRows = list;
        RebuildViewRows();

        _selectedIndex = prevSelected != null ? _viewRows.FindIndex(r => Equals(r.Data, prevSelected)) : -1;
        float max = MaxScrollY();
        _scrollY = Math.Clamp(_scrollY, 0f, max);
        _targetScrollY = Math.Clamp(_targetScrollY, 0f, max);
        InvalidateVisual();
    }

    public void Clear()
    {
        _sourceRows.Clear();
        _viewRows.Clear();
        _selectedIndex = -1;
        _scrollY = _targetScrollY = 0f;
        InvalidateVisual();
    }

    private void RebuildViewRows()
    {
        if (_sortCol < 0 || _sortCol >= _columns.Count)
        {
            _viewRows = [.. _sourceRows];
            return;
        }
        int col = _sortCol;
        bool asc = _sortAsc;
        _viewRows = [.. _sourceRows];
        _viewRows.Sort((a, b) =>
        {
            string sa = col < a.Cells.Length ? a.Cells[col] : "";
            string sb = col < b.Cells.Length ? b.Cells[col] : "";
            bool na = TryParseNumeric(sa, out double va);
            bool nb = TryParseNumeric(sb, out double vb);
            int cmp = (na && nb) ? va.CompareTo(vb) : string.Compare(sa, sb, StringComparison.OrdinalIgnoreCase);
            return asc ? cmp : -cmp;
        });
    }

    private static bool TryParseNumeric(string s, out double val)
    {
        val = 0;
        if (string.IsNullOrWhiteSpace(s)) return false;
        string clean = s.Replace("$", "").Replace("%", "").Replace(",", "").Replace("+", "").Replace("x", "").Replace("bps", "").Trim();
        return double.TryParse(clean, NumberStyles.Float, CultureInfo.InvariantCulture, out val);
    }

    private float MaxScrollY()
    {
        float contentH = _viewRows.Count * RowHeight;
        float viewH = Math.Max(1f, (float)Bounds.Height - HeaderHeight);
        return Math.Max(0f, contentH - viewH);
    }

    private void EnsureAnimating()
    {
        if (!_animTimer.IsEnabled)
        {
            _lastFrameSec = _clock.Elapsed.TotalSeconds;
            _animTimer.Start();
        }
    }

    private void OnAnimTick(object? sender, EventArgs e)
    {
        // 门禁：控件不可见 / 宿主窗口最小化或隐藏时立刻停表（再次滚动 / 悬停会经 EnsureAnimating 重启）
        if (!IsEffectivelyVisible || (TopLevel.GetTopLevel(this) is Window hw && (!hw.IsVisible || hw.WindowState == WindowState.Minimized)))
        {
            _animTimer.Stop();
            return;
        }
        double now = _clock.Elapsed.TotalSeconds;
        double dt = Math.Clamp(now - _lastFrameSec, 0.001, 0.05);
        _lastFrameSec = now;

        bool moving = false;
        float diffS = _targetScrollY - _scrollY;
        if (MathF.Abs(diffS) > 0.25f)
        {
            _scrollY += diffS * (1f - MathF.Exp((float)(-18.0 * dt)));
            moving = true;
        }
        else if (diffS != 0f)
        {
            _scrollY = _targetScrollY;
            moving = true;
        }

        if (_hoverRow >= 0)
        {
            float diffH = _targetHoverY - _hoverY;
            if (MathF.Abs(diffH) > 0.35f)
            {
                _hoverY += diffH * (1f - MathF.Exp((float)(-26.0 * dt)));
                moving = true;
            }
            else if (diffH != 0f)
            {
                _hoverY = _targetHoverY;
                moving = true;
            }
        }

        InvalidateVisual();
        if (moving) return;
        _animTimer.Stop();
    }

    protected override void OnPointerWheelChanged(PointerWheelEventArgs e)
    {
        base.OnPointerWheelChanged(e);
        float max = MaxScrollY();
        if (max <= 0f) return;
        float step = -(float)e.Delta.Y * RowHeight * 2.4f;
        _targetScrollY = Math.Clamp(_targetScrollY + step, 0f, max);
        e.Handled = true;
        EnsureAnimating();
    }

    protected override void OnPointerMoved(PointerEventArgs e)
    {
        base.OnPointerMoved(e);
        var pos = e.GetPosition(this);
        float mx = (float)pos.X;
        float my = (float)pos.Y;
        ComputeColumnLayout((float)Bounds.Width);

        if (my <= HeaderHeight)
        {
            _hoverRow = -1;
            _hoverHeaderCol = AllowSort ? HitTestColumn(mx) : -1;
            Cursor = _hoverHeaderCol >= 0 ? new Cursor(StandardCursorType.Hand) : Cursor.Default;
            SetTooltipSafe(null);
            InvalidateVisual();
            return;
        }

        _hoverHeaderCol = -1;
        int row = (int)MathF.Floor((my - HeaderHeight + _scrollY) / RowHeight);
        if (row >= 0 && row < _viewRows.Count)
        {
            if (_hoverRow < 0) _hoverY = row * RowHeight;
            _hoverRow = row;
            _targetHoverY = row * RowHeight;
            Cursor = new Cursor(StandardCursorType.Hand);
            UpdateHoverTooltip(row, mx);
            EnsureAnimating();
        }
        else
        {
            _hoverRow = -1;
            Cursor = Cursor.Default;
            SetTooltipSafe(null);
            InvalidateVisual();
        }
    }

    protected override void OnPointerExited(PointerEventArgs e)
    {
        base.OnPointerExited(e);
        _hoverRow = -1;
        _hoverHeaderCol = -1;
        SetTooltipSafe(null);
        InvalidateVisual();
    }

    protected override void OnPointerPressed(PointerPressedEventArgs e)
    {
        base.OnPointerPressed(e);
        Focus();
        var pos = e.GetPosition(this);
        float mx = (float)pos.X;
        float my = (float)pos.Y;
        ComputeColumnLayout((float)Bounds.Width);

        if (my <= HeaderHeight)
        {
            if (AllowSort)
            {
                int c = HitTestColumn(mx);
                if (c >= 0)
                {
                    if (_sortCol == c) _sortAsc = !_sortAsc;
                    else { _sortCol = c; _sortAsc = false; }
                    RebuildViewRows();
                    InvalidateVisual();
                }
            }
            return;
        }

        int row = (int)MathF.Floor((my - HeaderHeight + _scrollY) / RowHeight);
        if (row >= 0 && row < _viewRows.Count)
        {
            _selectedIndex = row;
            SelectionChanged?.Invoke(_viewRows[row].Data);
            InvalidateVisual();

            var now = DateTime.UtcNow;
            if (e.ClickCount >= 2 || (row == _lastClickRow && (now - _lastClickAt).TotalMilliseconds <= 520))
            {
                RowDoubleClicked?.Invoke(_viewRows[row].Data);
                _lastClickRow = -1;
            }
            else
            {
                _lastClickRow = row;
                _lastClickAt = now;
            }
        }
    }

    private void UpdateHoverTooltip(int row, float mx)
    {
        int col = HitTestColumn(mx);
        if (col < 0 || col >= _columns.Count || col >= _viewRows[row].Cells.Length)
        {
            SetTooltipSafe(null);
            return;
        }
        string text = _viewRows[row].Cells[col] ?? "";
        if (string.IsNullOrWhiteSpace(text))
        {
            SetTooltipSafe(null);
            return;
        }
        using var measurePaint = new SKPaint { Typeface = UiRegular, TextSize = 12.2f, IsAntialias = true, SubpixelText = true };
        float maxW = Math.Max(8f, _colWidths[col] - 18f);
        SetTooltipSafe(measurePaint.MeasureText(text) > maxW ? text : null);
    }

    private void SetTooltipSafe(string? tip)
    {
        if (tip == _lastTooltip) return;
        _lastTooltip = tip;
        ToolTip.SetTip(this, tip);
    }

    private int HitTestColumn(float mx)
    {
        for (int i = 0; i < _columns.Count && i < _colStarts.Length; i++)
            if (mx >= _colStarts[i] && mx < _colStarts[i] + _colWidths[i]) return i;
        return -1;
    }

    private void ComputeColumnLayout(float totalW)
    {
        int n = _columns.Count;
        if (n == 0) { _colWidths = []; _colStarts = []; return; }
        if (_colWidths.Length != n) { _colWidths = new float[n]; _colStarts = new float[n]; }

        float usableW = Math.Max(80f, totalW - (MaxScrollY() > 0 ? 7f : 0f));
        float fixedSum = 0f, weightSum = 0f;
        int weightCount = 0;
        for (int i = 0; i < n; i++)
        {
            if (_columns[i].FixedWidth > 0) fixedSum += _columns[i].FixedWidth;
            else { weightSum += Math.Max(0.1f, _columns[i].Weight); weightCount++; }
        }
        float minWeightReserve = weightCount * 54f;
        float fixedScale = (fixedSum > 0 && fixedSum + minWeightReserve > usableW)
            ? Math.Clamp((usableW - minWeightReserve) / fixedSum, 0.52f, 1f)
            : 1f;
        float rem = Math.Max(0f, usableW - fixedSum * fixedScale);

        float x = 0f;
        for (int i = 0; i < n; i++)
        {
            float cw = _columns[i].FixedWidth > 0
                ? Math.Max(34f, _columns[i].FixedWidth * fixedScale)
                : (weightSum > 0 ? Math.Max(44f, rem * (Math.Max(0.1f, _columns[i].Weight) / weightSum)) : 80f);
            _colStarts[i] = x;
            _colWidths[i] = cw;
            x += cw;
        }
        if (x > usableW && x > 1f)
        {
            float shrink = usableW / x;
            float rx = 0f;
            for (int i = 0; i < n; i++)
            {
                _colStarts[i] = rx;
                _colWidths[i] = Math.Max(28f, _colWidths[i] * shrink);
                rx += _colWidths[i];
            }
        }
    }

    public override void Render(DrawingContext context)
    {
        base.Render(context);
        if (Bounds.Width < 4 || Bounds.Height < 4) return;
        context.Custom(new GridDrawOp(this, new Rect(0, 0, Bounds.Width, Bounds.Height)));
    }

    private void PaintOnSkia(SKCanvas canvas, float w, float h)
    {
        bool light = _globalLight;
        bool glass = _globalGlass;

        var bgHeader = glass
            ? (light ? new SKColor(0x0F, 0x17, 0x2A, 0x0B) : new SKColor(0xFF, 0xFF, 0xFF, 0x0B))
            : (light ? new SKColor(0xF3, 0xF5, 0xF8) : new SKColor(0x1E, 0x23, 0x2E));
        var bgZebra = light ? new SKColor(0x0F, 0x17, 0x2A, 0x05) : new SKColor(0xFF, 0xFF, 0xFF, 0x04);
        var bgHover = light ? new SKColor(0x0F, 0x17, 0x2A, 0x0D) : new SKColor(0xFF, 0xFF, 0xFF, 0x0E);
        var bgSelected = light ? new SKColor(0x00, 0x67, 0xC0, 0x16) : new SKColor(0x0A, 0x84, 0xFF, 0x22);
        var bdSelected = light ? new SKColor(0x00, 0x67, 0xC0, 0x42) : new SKColor(0x0A, 0x84, 0xFF, 0x48);
        var lineSubtle = light ? new SKColor(0x0F, 0x17, 0x2A, 0x0D) : new SKColor(0xFF, 0xFF, 0xFF, 0x0B);
        var outerBorder = light ? new SKColor(0x0F, 0x17, 0x2A, 0x12) : new SKColor(0xFF, 0xFF, 0xFF, 0x12);
        var textPrimary = light ? new SKColor(0x18, 0x18, 0x1B) : new SKColor(0xF3, 0xF5, 0xF8);
        var textSecondary = light ? new SKColor(0x52, 0x52, 0x5B) : new SKColor(0xA6, 0xB0, 0xC0);
        var textMuted = light ? new SKColor(0x71, 0x71, 0x7A) : new SKColor(0x82, 0x8E, 0xA2);

        float cr = Math.Clamp(CornerRadius, 0f, 10f);
        float rowInsetX = 4f;
        float rowRadius = 6f;
        float bodyTop = HeaderHeight;

        ComputeColumnLayout(w);

        using var linePaint = new SKPaint { Color = lineSubtle, StrokeWidth = 1f, IsAntialias = true };
        using var fillPaint = new SKPaint { IsAntialias = true, Style = SKPaintStyle.Fill };
        using var strokePaint = new SKPaint { IsAntialias = true, Style = SKPaintStyle.Stroke, StrokeWidth = 1f };
        using var textPaint = new SKPaint { IsAntialias = true, SubpixelText = true, LcdRenderText = false };

        var faceReg = ResolveTextFace(bold: false);
        var faceBold = ResolveTextFace(bold: true);

        // 顶部保持平直紧贴父卡片标题线（绝不产生双层嵌套圆角）；仅温和裁切底部左右两角融入卡片
        canvas.Save();
        using var outerRr = new SKRoundRect();
        outerRr.SetRectRadii(new SKRect(0f, 0f, w, h),
        [
            new SKPoint(0f, 0f),
            new SKPoint(0f, 0f),
            new SKPoint(cr, cr),
            new SKPoint(cr, cr),
        ]);
        canvas.ClipRoundRect(outerRr, SKClipOperation.Intersect, antialias: true);

        // 1. Sticky flat header (matches Web dashboard: full-width, zero pill outline, clean bottom hairline)
        fillPaint.Color = bgHeader;
        canvas.DrawRect(0f, 0f, w, HeaderHeight, fillPaint);
        canvas.DrawLine(0f, HeaderHeight - 0.5f, w, HeaderHeight - 0.5f, linePaint);

        textPaint.Typeface = faceReg;
        textPaint.TextSize = 11.4f;
        float hBase = HeaderHeight * 0.5f + 4f;
        for (int c = 0; c < _columns.Count; c++)
        {
            var col = _columns[c];
            string label = LocaleService.Tr(col.Header);
            if (_sortCol == c) label += _sortAsc ? " ▲" : " ▼";
            float pad = 11f;
            label = Ellipsize(label, textPaint, Math.Max(14f, _colWidths[c] - pad * 2f));
            textPaint.Color = (_hoverHeaderCol == c || _sortCol == c) ? textPrimary : textMuted;
            float tw = textPaint.MeasureText(label);
            float dx = col.Align switch
            {
                GridColAlign.Right => _colStarts[c] + _colWidths[c] - pad - tw,
                GridColAlign.Center => _colStarts[c] + (_colWidths[c] - tw) / 2f,
                _ => _colStarts[c] + pad,
            };
            canvas.DrawText(label, dx, hBase, textPaint);
        }

        // 2. Data rows (flat clip below header; inner hover/selected/depth fills use restrained rounded corners)
        canvas.Save();
        canvas.ClipRect(new SKRect(0f, bodyTop, w, h));

        if (_viewRows.Count == 0)
        {
            textPaint.Typeface = faceReg;
            textPaint.TextSize = 12.2f;
            textPaint.Color = textMuted;
            string emptyDisp = LocaleService.Tr(EmptyText);
            float tw = textPaint.MeasureText(emptyDisp);
            canvas.DrawText(emptyDisp, (w - tw) / 2f, bodyTop + (h - bodyTop) / 2f + 4f, textPaint);
        }
        else
        {
            int first = Math.Max(0, (int)MathF.Floor(_scrollY / RowHeight));
            int last = Math.Min(_viewRows.Count - 1, (int)MathF.Ceiling((_scrollY + h - bodyTop) / RowHeight));

            if (_hoverRow >= 0 && _hoverRow != _selectedIndex)
            {
                float hy = bodyTop + _hoverY - _scrollY;
                fillPaint.Color = bgHover;
                using var hovRr = new SKRoundRect(new SKRect(rowInsetX, hy + 1.5f, w - rowInsetX, hy + RowHeight - 1.5f), rowRadius, rowRadius);
                canvas.DrawRoundRect(hovRr, fillPaint);
            }

            for (int r = first; r <= last; r++)
            {
                var entry = _viewRows[r];
                float y = bodyTop + r * RowHeight - _scrollY;
                var rowRect = new SKRect(rowInsetX, y + 1.5f, w - rowInsetX, y + RowHeight - 1.5f);

                if (r == _selectedIndex)
                {
                    fillPaint.Color = bgSelected;
                    using var selRr = new SKRoundRect(rowRect, rowRadius, rowRadius);
                    canvas.DrawRoundRect(selRr, fillPaint);
                    strokePaint.Color = bdSelected;
                    canvas.DrawRoundRect(selRr, strokePaint);
                }
                else if (r % 2 == 1 && r != _hoverRow)
                {
                    fillPaint.Color = bgZebra;
                    using var zebRr = new SKRoundRect(rowRect, rowRadius, rowRadius);
                    canvas.DrawRoundRect(zebRr, fillPaint);
                }

                // 柔和圆角深度/占比填充条（告别尖锐直角长条）
                if (entry.DepthPct > 0.5 && entry.DepthDir != 0)
                {
                    float maxBarW = Math.Max(8f, rowRect.Width);
                    float barW = maxBarW * (float)Math.Clamp(entry.DepthPct / 100.0, 0.03, 1.0);
                    fillPaint.Color = entry.DepthDir > 0
                        ? new SKColor(0x22, 0xC5, 0x5E, light ? (byte)0x20 : (byte)0x1D)
                        : new SKColor(0xEF, 0x44, 0x44, light ? (byte)0x20 : (byte)0x1D);
                    var barRect = new SKRect(rowRect.Right - barW, rowRect.Top + 1f, rowRect.Right, rowRect.Bottom - 1f);
                    using var barRr = new SKRoundRect(barRect, 6f, 6f);
                    canvas.DrawRoundRect(barRr, fillPaint);
                }

                // 内缩极细分割线（末行不画底线，与 Web 看板一致）
                if (r < _viewRows.Count - 1)
                {
                    canvas.DrawLine(10f, y + RowHeight - 0.5f, w - 10f, y + RowHeight - 0.5f, linePaint);
                }

                float baseline = y + RowHeight * 0.5f + 4.3f;
                for (int c = 0; c < _columns.Count && c < entry.Cells.Length; c++)
                {
                    string raw = entry.Cells[c] ?? "";
                    if (raw.Length == 0) continue;
                    var col = _columns[c];
                    float cx = _colStarts[c];
                    float cw = _colWidths[c];
                    float pad = 11f;

                    if (col.Kind == GridColKind.Badge)
                    {
                        DrawBadge(canvas, LocaleService.Tr(raw), cx, y, cw, RowHeight, col.Align, fillPaint, textPaint, faceBold, light, entry.DepthDir);
                        continue;
                    }

                    textPaint.Typeface = col.Kind is GridColKind.Symbol or GridColKind.Pnl ? faceBold : faceReg;
                    textPaint.TextSize = 12.1f;
                    textPaint.Color = ResolveCellColor(raw, col.Kind, entry.DepthDir, textPrimary, textSecondary);

                    string display = Ellipsize(LocaleService.Tr(raw), textPaint, Math.Max(12f, cw - pad * 2f));
                    float tw = textPaint.MeasureText(display);
                    float dx = col.Align switch
                    {
                        GridColAlign.Right => cx + cw - pad - tw,
                        GridColAlign.Center => cx + (cw - tw) / 2f,
                        _ => cx + pad,
                    };
                    canvas.DrawText(display, dx, baseline, textPaint);
                }
            }
        }
        canvas.Restore();

        // 3. Slim rounded scrollbar (flush inside right edge)
        float maxScroll = MaxScrollY();
        if (maxScroll > 0f)
        {
            float trackH = Math.Max(1f, h - bodyTop - 8f);
            float contentH = Math.Max(1f, _viewRows.Count * RowHeight);
            float thumbH = Math.Clamp(trackH * ((h - bodyTop) / contentH), 24f, trackH);
            float thumbY = bodyTop + 4f + (_scrollY / maxScroll) * Math.Max(0f, trackH - thumbH);
            fillPaint.Color = light ? new SKColor(0x00, 0x00, 0x00, 0x36) : new SKColor(0xFF, 0xFF, 0xFF, 0x2E);
            using var thumbRr = new SKRoundRect(new SKRect(w - 5.5f, thumbY, w - 1.5f, thumbY + thumbH), 2.5f);
            canvas.DrawRoundRect(thumbRr, fillPaint);
        }

        canvas.Restore();
    }

    private static void DrawBadge(
        SKCanvas canvas, string text, float cx, float y, float cw, float rh, GridColAlign align,
        SKPaint fillPaint, SKPaint textPaint, SKTypeface boldFace, bool light, int depthDir)
    {
        var (fg, bg) = ResolveBadgeColors(text, depthDir, light);
        textPaint.Typeface = boldFace;
        textPaint.TextSize = 10.4f;
        string disp = Ellipsize(text, textPaint, Math.Max(20f, cw - 22f));
        float tw = textPaint.MeasureText(disp);
        float bw = tw + 14f;
        float bh = Math.Min(rh - 10f, 20f);
        float bx = align switch
        {
            GridColAlign.Right => cx + cw - 11f - bw,
            GridColAlign.Center => cx + (cw - bw) / 2f,
            _ => cx + 11f,
        };
        float by = y + (rh - bh) / 2f;
        fillPaint.Color = bg;
        float pillR = bh * 0.5f;
        using var badgeRr = new SKRoundRect(new SKRect(bx, by, bx + bw, by + bh), pillR, pillR);
        canvas.DrawRoundRect(badgeRr, fillPaint);
        textPaint.Color = fg;
        canvas.DrawText(disp, bx + 7f, by + bh * 0.5f + 3.7f, textPaint);
    }

    private static (SKColor fg, SKColor bg) ResolveBadgeColors(string s, int depthDir, bool light)
    {
        string u = s.ToUpperInvariant();
        if (depthDir > 0 || u is "BUY" or "LONG" or "买" or "多" or "做多" or "ONLINE" or "OK" or "PASS" or "正常" or "通过" or "已成交" or "低" or "安全" || u.StartsWith("TOP"))
            return (light ? new SKColor(0x16, 0xA3, 0x4A) : GainColor, new SKColor(0x22, 0xC5, 0x5E, 0x24));
        if (depthDir < 0 || u is "SELL" or "SHORT" or "卖" or "空" or "做空" or "FAIL" or "ERROR" or "高" or "熔断" or "告警" or "拒绝")
            return (light ? new SKColor(0xDC, 0x26, 0x26) : LossColor, new SKColor(0xEF, 0x44, 0x44, 0x24));
        if (u is "WARN" or "PENDING" or "中" or "观察" or "加密" or "永续")
            return (light ? new SKColor(0xB4, 0x53, 0x09) : WarnColor, new SKColor(0xEA, 0xB3, 0x08, 0x24));
        if (u is "美股" or "嘉信" or "LIVE" or "实盘")
            return (light ? new SKColor(0x00, 0x67, 0xC0) : AccentBlue, new SKColor(0x3B, 0x82, 0xF6, 0x24));
        return (light ? new SKColor(0x52, 0x52, 0x5B) : new SKColor(0xA1, 0xA1, 0xAA),
            light ? new SKColor(0x00, 0x00, 0x00, 0x10) : new SKColor(0xFF, 0xFF, 0xFF, 0x12));
    }

    private static SKColor ResolveCellColor(string s, GridColKind kind, int depthDir, SKColor primary, SKColor secondary)
    {
        if (kind == GridColKind.Pnl)
        {
            if (depthDir > 0 || s.StartsWith('+')) return GainColor;
            if (depthDir < 0 || s.StartsWith('-')) return LossColor;
        }
        if (kind == GridColKind.Numeric && depthDir != 0)
            return depthDir > 0 ? GainColor : LossColor;
        return kind == GridColKind.Text ? secondary : primary;
    }

    private static string Ellipsize(string s, SKPaint paint, float maxW)
    {
        if (paint.MeasureText(s) <= maxW) return s;
        const string ell = "…";
        int lo = 0, hi = s.Length;
        while (lo < hi)
        {
            int mid = (lo + hi + 1) / 2;
            if (paint.MeasureText(s[..mid] + ell) <= maxW) lo = mid;
            else hi = mid - 1;
        }
        return lo > 0 ? s[..lo] + ell : ell;
    }

    private sealed class GridDrawOp(SkiaMarketGrid owner, Rect bounds) : ICustomDrawOperation
    {
        public Rect Bounds { get; } = bounds;
        public void Dispose() { }
        public bool Equals(ICustomDrawOperation? other) => false;
        public bool HitTest(Point p) => Bounds.Contains(p);

        public void Render(ImmediateDrawingContext context)
        {
            if (Bounds.Width < 16 || Bounds.Height < 16) return;
            var leaseFeature = context.TryGetFeature<ISkiaSharpApiLeaseFeature>();
            if (leaseFeature == null) return;
            using var lease = leaseFeature.Lease();
            var canvas = lease.SkCanvas;
            canvas.Save();
            try { owner.PaintOnSkia(canvas, (float)Bounds.Width, (float)Bounds.Height); }
            catch { }
            finally { canvas.Restore(); }
        }
    }
}

