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
public enum GridColKind { Text, Symbol, Numeric, Pnl, Badge, OrderPrice }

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
        Align = align ?? (kind is GridColKind.Numeric or GridColKind.Pnl or GridColKind.OrderPrice ? GridColAlign.Right : GridColAlign.Left);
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


    /// <summary>按当前语言返回合适字体（日/韩/繁中自动优先对应系统字体，避免缺字豆腐块）。</summary>
    internal static SKTypeface ResolveTextFace(bool bold)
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

    internal static void SetGlobalFont(SKTypeface? reg, SKTypeface? bold, string renderMode)
    {
        if (reg != null) { UiRegular = reg; NumRegular = reg; }
        if (bold != null) { UiSemiBold = bold; NumBold = bold; }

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
    private volatile List<RowEntry> _viewRows = [];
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
    private object? _lastClickItem;
    private string? _lastTooltip;

    public float HeaderHeight { get; set; } = 30f;
    private float _rowHeight = 32f, _preferredHeight = 32f;
    public float RowHeight { get => _rowHeight; set => _preferredHeight = _rowHeight = value; }
    public float? FitRowHeight { get; init; }
    // 伸缩表格默认按整行分配。指定固定高度的盘口由父控件计算档数和行高。
    private bool SnapRows => FitRowHeight.HasValue || double.IsNaN(Height);
    public float CornerRadius { get; set; }
    public float CellPadding { get; set; } = UiScale.Inset;
    public string EmptyText { get; set; } = "暂无数据";
    public bool AllowSort { get; set; } = true;
    internal Func<object, int, string?>? CellTip { get; init; }

    public int RowCount => _viewRows.Count;
    public object? SelectedItem => (_selectedIndex >= 0 && _selectedIndex < _viewRows.Count) ? _viewRows[_selectedIndex].Data : null;

    public event Action<object?>? SelectionChanged;
    public event Action<object>? RowDoubleClicked;
    public event Action<object>? RowContextRequested;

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
        if (_columns.Count != columns.Length) _sortCol = -1;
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
        var list = new List<RowEntry>(items.TryGetNonEnumeratedCount(out int count) ? count : 0);
        foreach (var item in items)
        {
            if (item == null) continue;
            var cells = cellExtractor(item) ?? [];
            var (dp, dd) = depthExtractor != null ? depthExtractor(item) : (0.0, 0);
            list.Add(new RowEntry { Data = item, Cells = cells, DepthPct = dp, DepthDir = dd });
        }
        _sourceRows = list;
        RebuildViewRows();

        float max = MaxScrollY();
        _scrollY = Math.Clamp(_scrollY, 0f, max);
        _targetScrollY = Math.Clamp(_targetScrollY, 0f, max);
        InvalidateVisual();
    }

    public void SetRows(IEnumerable<(object Data, string[] Cells, double DepthPct, int DepthDir)> rows)
    {
        var list = new List<RowEntry>(rows.TryGetNonEnumeratedCount(out int count) ? count : 0);
        foreach (var r in rows)
        {
            if (r.Data == null) continue;
            list.Add(new RowEntry { Data = r.Data, Cells = r.Cells ?? [], DepthPct = r.DepthPct, DepthDir = r.DepthDir });
        }
        _sourceRows = list;
        RebuildViewRows();

        float max = MaxScrollY();
        _scrollY = Math.Clamp(_scrollY, 0f, max);
        _targetScrollY = Math.Clamp(_targetScrollY, 0f, max);
        InvalidateVisual();
    }

    public void Clear()
    {
        _sourceRows = _viewRows = [];
        _selectedIndex = _hoverRow = -1;
        _lastClickItem = null;
        SetTooltipSafe(null);
        _scrollY = _targetScrollY = 0f;
        InvalidateVisual();
    }

    private void RebuildViewRows()
    {
        var selected = SelectedItem;
        // 渲染线程可能仍在读上一批。排序完成后一次性发布，未排序时直接共享源表。
        var rows = _sourceRows;
        if (_sortCol >= 0 && _sortCol < _columns.Count)
        {
            rows = [.. _sourceRows];
            rows.Sort((a, b) =>
            {
                string sa = _sortCol < a.Cells.Length ? a.Cells[_sortCol] : "";
                string sb = _sortCol < b.Cells.Length ? b.Cells[_sortCol] : "";
                bool na = TryParseNumeric(sa, out double va);
                bool nb = TryParseNumeric(sb, out double vb);
                if (na != nb) return na ? -1 : 1;
                int cmp = na ? va.CompareTo(vb) : string.Compare(sa, sb, StringComparison.OrdinalIgnoreCase);
                return _sortAsc ? cmp : -cmp;
            });
        }
        _viewRows = rows;
        _selectedIndex = selected == null ? -1 : rows.FindIndex(r => Equals(r.Data, selected));
    }

    internal void Highlight(object? item)
    {
        _selectedIndex = item == null ? -1 : _viewRows.FindIndex(r => Equals(r.Data, item));
        InvalidateVisual();
    }

    private void RevealSelection()
    {
        if (_selectedIndex < 0) return;
        float y = _selectedIndex * RowHeight;
        float body = Math.Max(RowHeight, (float)Bounds.Height - HeaderHeight);
        _targetScrollY = Math.Clamp(_targetScrollY, Math.Max(0f, y + RowHeight - body), y);
        _targetScrollY = Math.Min(_targetScrollY, MaxScrollY());
        EnsureAnimating();
    }

    protected override void OnKeyDown(KeyEventArgs e)
    {
        base.OnKeyDown(e);
        if (!e.Handled && e.Key == Key.F10 && e.KeyModifiers == KeyModifiers.Shift &&
            SelectedItem is { } selected && RowContextRequested != null)
        {
            e.Handled = true;
            RowContextRequested.Invoke(selected);
            return;
        }
        if (e.Handled || e.KeyModifiers != KeyModifiers.None || _viewRows.Count == 0) return;
        if (e.Key == Key.Enter && SelectedItem is { } current && RowDoubleClicked != null)
        {
            e.Handled = true;
            RowDoubleClicked.Invoke(current);
            return;
        }
        int page = Math.Max(1, (int)Math.Round((Bounds.Height - HeaderHeight) / RowHeight));
        int? index = e.Key switch
        {
            Key.Home => 0, Key.End => _viewRows.Count - 1,
            Key.Down => _selectedIndex + 1, Key.Up => _selectedIndex - 1,
            Key.PageDown => _selectedIndex + page, Key.PageUp => _selectedIndex - page,
            _ => null,
        };
        if (index == null) return;
        e.Handled = true;
        _lastClickItem = null;
        _hoverRow = -1;
        SetTooltipSafe(null);
        _selectedIndex = Math.Clamp(index.Value, 0, _viewRows.Count - 1);
        RevealSelection();
        InvalidateVisual();
        SelectionChanged?.Invoke(SelectedItem);
    }

    private static bool TryParseNumeric(string s, out double val)
    {
        val = 0;
        if (string.IsNullOrWhiteSpace(s)) return false;
        string clean = s.Replace("$", "").Replace("%", "").Replace(",", "").Replace("+", "").Replace("x", "").Replace("bps", "").Trim();
        return double.TryParse(clean, NumberStyles.Float, CultureInfo.InvariantCulture, out val) && double.IsFinite(val);
    }

    protected override void OnSizeChanged(SizeChangedEventArgs e)
    {
        base.OnSizeChanged(e);
        // 尺寸变化时保留首行位置，把可见区域均分成整数行。
        float body = (float)e.NewSize.Height - HeaderHeight;
        if (SnapRows && body >= 18)
        {
            float preferred = FitRowHeight ?? _preferredHeight;
            float first = MathF.Round(_targetScrollY / RowHeight);
            float count = Math.Clamp(MathF.Round(body / preferred), 1, MathF.Floor(body / 18));
            _rowHeight = body / count;
            _scrollY = _targetScrollY = first * RowHeight;
            _hoverRow = -1;
        }
        float max = MaxScrollY();
        _scrollY = Math.Min(_scrollY, max);
        _targetScrollY = Math.Min(_targetScrollY, max);
    }

    private float MaxScrollY() => MaxScrollY(_viewRows.Count);

    private float MaxScrollY(int count)
    {
        float contentH = count * RowHeight;
        float viewH = Math.Max(1f, (float)Bounds.Height - HeaderHeight);
        return contentH - viewH > 0.01f ? contentH - viewH : 0f;
    }

    private void EnsureAnimating()
    {
        if (!MotionEngine.Enabled)
        {
            _animTimer.Stop();
            _scrollY = SnapRows ? Math.Min(MaxScrollY(), MathF.Round(_targetScrollY / RowHeight) * RowHeight) : _targetScrollY;
            _hoverY = _targetHoverY;
            InvalidateVisual();
            return;
        }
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
        // 触控板仍按像素平滑滚动，停止时再吸附到最近的行首。
        if (SnapRows && MathF.Abs(_targetScrollY - _scrollY) <= 0.25f)
            _targetScrollY = Math.Min(MaxScrollY(), MathF.Round(_targetScrollY / RowHeight) * RowHeight);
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
        float next = Math.Clamp(_targetScrollY + step, 0f, max);
        if (next == _targetScrollY) return; // 到达边界后让外层滚动区继续处理滚轮。
        _targetScrollY = next;
        e.Handled = true;
        EnsureAnimating();
    }

    protected override void OnPointerMoved(PointerEventArgs e)
    {
        base.OnPointerMoved(e);
        var pos = e.GetPosition(this);
        float mx = (float)pos.X;
        float my = (float)pos.Y;
        ComputeColumnLayout((float)Bounds.Width, MaxScrollY());

        if (my <= HeaderHeight)
        {
            _hoverRow = -1;
            int column = HitTestColumn(mx);
            _hoverHeaderCol = AllowSort ? column : -1;
            Cursor = _hoverHeaderCol >= 0 ? new Cursor(StandardCursorType.Hand) : Cursor.Default;
            SetTooltipSafe(column < 0 ? null : LocaleService.Tr(_columns[column].Header));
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
        ComputeColumnLayout((float)Bounds.Width, MaxScrollY());

        if (my <= HeaderHeight)
        {
            if (AllowSort && e.GetCurrentPoint(this).Properties.IsLeftButtonPressed)
            {
                int c = HitTestColumn(mx);
                if (c >= 0)
                {
                    if (_sortCol == c) _sortAsc = !_sortAsc;
                    else { _sortCol = c; _sortAsc = false; }
                    _lastClickItem = null;
                    RebuildViewRows();
                    RevealSelection();
                    InvalidateVisual();
                }
            }
            return;
        }

        int row = (int)MathF.Floor((my - HeaderHeight + _scrollY) / RowHeight);
        if (row >= 0 && row < _viewRows.Count)
        {
            _selectedIndex = _hoverRow = row;
            object item = _viewRows[row].Data;
            bool primary = e.GetCurrentPoint(this).Properties.IsLeftButtonPressed;
            bool activate = primary && e.ClickCount == 2 && Equals(_lastClickItem, item);
            _lastClickItem = primary && !activate ? item : null;
            SelectionChanged?.Invoke(item);
            InvalidateVisual();
            if (RowContextRequested != null && e.GetCurrentPoint(this).Properties.IsRightButtonPressed
                && Equals(SelectedItem, item))
            {
                e.Handled = true;
                RowContextRequested.Invoke(item);
            }
            else if (activate && Equals(SelectedItem, item)) RowDoubleClicked?.Invoke(item);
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
        if (CellTip?.Invoke(_viewRows[row].Data, col) is { Length: > 0 } description)
        {
            SetTooltipSafe(description);
            return;
        }
        string text = _viewRows[row].Cells[col] ?? "";
        if (string.IsNullOrWhiteSpace(text))
        {
            SetTooltipSafe(null);
            return;
        }
        using var measurePaint = new SKPaint { Typeface = UiRegular, TextSize = 12.2f, IsAntialias = true, SubpixelText = true };
        float maxW = Math.Max(8f, _colWidths[col] - CellPadding * 2f);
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

    private void ComputeColumnLayout(float totalW, float maxScroll)
    {
        int n = _columns.Count;
        if (n == 0) { _colWidths = []; _colStarts = []; return; }
        if (_colWidths.Length != n) { _colWidths = new float[n]; _colStarts = new float[n]; }

        float usableW = Math.Max(80f, totalW - (maxScroll > 0 ? 7f : 0f));
        float fixedSum = 0f, weightSum = 0f;
        int weightCount = 0;
        for (int i = 0; i < n; i++)
        {
            if (_columns[i].FixedWidth > 0) fixedSum += _columns[i].FixedWidth;
            else { weightSum += Math.Max(0.1f, _columns[i].Weight); weightCount++; }
        }
        float minWeightReserve = weightCount * (32f + 2f * CellPadding);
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
            : WorkstationTheme.Subtle.Ink(light);
        var bgZebra = light ? new SKColor(0x0F, 0x17, 0x2A, 0x05) : new SKColor(0xFF, 0xFF, 0xFF, 0x04);
        var bgHover = light ? new SKColor(0x0F, 0x17, 0x2A, 0x0D) : new SKColor(0xFF, 0xFF, 0xFF, 0x0E);
        var bgSelected = WorkstationTheme.Highlight.Ink(light).WithAlpha(light ? (byte)27 : (byte)48);
        var selectionBar = WorkstationTheme.Accent.Ink(light);
        var textPrimary = WorkstationTheme.Text.Ink(light);
        var textSecondary = WorkstationTheme.Secondary.Ink(light);
        var textMuted = WorkstationTheme.Muted.Ink(light);

        float cr = Math.Clamp(CornerRadius, 0f, 10f);
        float bodyTop = HeaderHeight;

        var rows = _viewRows;
        float maxScroll = MaxScrollY(rows.Count);
        ComputeColumnLayout(w, maxScroll);

        using var fillPaint = new SKPaint { IsAntialias = true, Style = SKPaintStyle.Fill };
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

        textPaint.Typeface = faceReg;
        float hBase = HeaderHeight * 0.5f + 4f;
        for (int c = 0; c < _columns.Count; c++)
        {
            var col = _columns[c];
            string label = LocaleService.Tr(col.Header);
            if (_sortCol == c) label += _sortAsc ? " ▲" : " ▼";
            textPaint.TextSize = (float)UiScale.Caption;
            float pad = CellPadding;
            label = FitCell(label, textPaint, _colWidths[c], ref pad, 10f, out float tw);
            textPaint.Color = (_hoverHeaderCol == c || _sortCol == c) ? textPrimary : textMuted;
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

        if (rows.Count == 0)
        {
            textPaint.Typeface = faceReg;
            textPaint.TextSize = (float)UiScale.Caption;
            textPaint.Color = textMuted;
            string empty = LocaleService.Tr(EmptyText);
            float tw = textPaint.MeasureText(empty);
            string emptyDisp = Ellipsize(empty, textPaint, Math.Max(12f, w - 2 * CellPadding), ref tw);
            canvas.DrawText(emptyDisp, (w - tw) / 2f, bodyTop + (h - bodyTop) / 2f + 4f, textPaint);
        }
        else
        {
            int first = Math.Max(0, (int)MathF.Floor(_scrollY / RowHeight));
            int last = Math.Min(rows.Count - 1, (int)MathF.Ceiling((_scrollY + h - bodyTop) / RowHeight));

            if (_hoverRow >= 0 && _hoverRow != _selectedIndex)
            {
                float hy = bodyTop + _hoverY - _scrollY;
                fillPaint.Color = bgHover;
                canvas.DrawRoundRect(new SKRect(UiScale.Unit, hy, w - UiScale.Unit, hy + RowHeight), UiScale.PanelRadius, UiScale.PanelRadius, fillPaint);
            }

            for (int r = first; r <= last; r++)
            {
                var entry = rows[r];
                float y = bodyTop + r * RowHeight - _scrollY;
                var rowRect = new SKRect(0, y, w, y + RowHeight);

                if (r == _selectedIndex)
                {
                    fillPaint.Color = bgSelected;
                    canvas.DrawRoundRect(new SKRect(UiScale.Unit, y, w - UiScale.Unit, y + RowHeight), UiScale.PanelRadius, UiScale.PanelRadius, fillPaint);
                    fillPaint.Color = selectionBar;
                    canvas.DrawRoundRect(new SKRect(UiScale.Unit, y + UiScale.Unit, UiScale.PanelRadius, y + RowHeight - UiScale.Unit), 1, 1, fillPaint);
                }
                else if (r % 2 == 1 && r != _hoverRow)
                {
                    fillPaint.Color = bgZebra;
                    canvas.DrawRect(rowRect, fillPaint);
                }

                if (entry.DepthPct > 0.5 && entry.DepthDir != 0)
                {
                    float maxBarW = Math.Max(8f, rowRect.Width);
                    float barW = maxBarW * (float)Math.Clamp(entry.DepthPct / 100.0, 0.03, 1.0);
                    fillPaint.Color = entry.DepthDir > 0
                        ? new SKColor(0x22, 0xC5, 0x5E, light ? (byte)0x20 : (byte)0x1D)
                        : new SKColor(0xEF, 0x44, 0x44, light ? (byte)0x20 : (byte)0x1D);
                    var barRect = new SKRect(rowRect.Right - barW, rowRect.Top + 1f, rowRect.Right, rowRect.Bottom - 1f);
                    canvas.DrawRect(barRect, fillPaint);
                }

                float baseline = y + RowHeight * 0.5f + 4.3f;
                for (int c = 0; c < _columns.Count && c < entry.Cells.Length; c++)
                {
                    string raw = entry.Cells[c] ?? "";
                    if (raw.Length == 0) continue;
                    var col = _columns[c];
                    float cx = _colStarts[c];
                    float cw = _colWidths[c];
                    float pad = CellPadding;

                    if (col.Kind == GridColKind.Badge)
                    {
                        DrawBadge(canvas, raw, cx, y, cw, RowHeight, col.Align, fillPaint, textPaint, faceBold, light);
                        continue;
                    }

                    textPaint.Typeface = col.Kind is GridColKind.Symbol or GridColKind.Pnl ? faceBold : faceReg;
                    textPaint.TextSize = (float)UiScale.Caption;
                    textPaint.Color = ResolveCellColor(raw, col.Kind, entry.DepthDir, textPrimary, textSecondary, light);

                    // 行情数字已经按显示精度格式化，无需送入词条与模板匹配。
                    string text = LocaleService.IsDefaultChinese || raw.AsSpan().IndexOfAnyExcept("0123456789.,+-") < 0 ? raw : LocaleService.Tr(raw);
                    bool shrink = col.Kind is GridColKind.Numeric or GridColKind.Pnl or GridColKind.Symbol or GridColKind.OrderPrice;
                    string display = FitCell(text, textPaint, cw, ref pad, shrink ? 9.5f : 0f, out float tw);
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
        if (maxScroll > 0f)
        {
            float trackH = Math.Max(1f, h - bodyTop - 8f);
            float contentH = Math.Max(1f, rows.Count * RowHeight);
            float thumbH = Math.Clamp(trackH * ((h - bodyTop) / contentH), Math.Min(24f, trackH), trackH);
            float thumbY = bodyTop + 4f + (_scrollY / maxScroll) * Math.Max(0f, trackH - thumbH);
            fillPaint.Color = light ? new SKColor(0x00, 0x00, 0x00, 0x36) : new SKColor(0xFF, 0xFF, 0xFF, 0x2E);
            using var thumbRr = new SKRoundRect(new SKRect(w - 5.5f, thumbY, w - 1.5f, thumbY + thumbH), 2.5f);
            canvas.DrawRoundRect(thumbRr, fillPaint);
        }

        canvas.Restore();
    }

    private static void DrawBadge(
        SKCanvas canvas, string text, float cx, float y, float cw, float rh, GridColAlign align,
        SKPaint fillPaint, SKPaint textPaint, SKTypeface boldFace, bool light)
    {
        // 档位只翻译买卖方向，按原始方向决定颜色，避免对每档执行整句翻译。
        bool level = !LocaleService.IsDefaultChinese && text.Length > 1 && (text[0] is '买' or '卖') && text.AsSpan(1).IndexOfAnyExceptInRange('0', '9') < 0;
        var (fg, bg) = ResolveBadgeColors(text, light);
        if (!level) text = LocaleService.Tr(text);
        if (level)
            text = LocaleService.Tr(text[0] == '买' ? "买" : "卖") + " " + text[1..];
        textPaint.Typeface = boldFace;
        textPaint.TextSize = (float)UiScale.Micro;
        float tw = textPaint.MeasureText(text);
        float pad = level ? 3f : 7f;
        string disp = Ellipsize(text, textPaint, Math.Max(22f, cw - 2 * pad - 2f), ref tw);
        float bw = tw + 2 * pad;
        float bh = Math.Clamp(rh - 10f, 14f, 20f);
        float bx = align switch
        {
            GridColAlign.Right => cx + cw - 11f - bw,
            GridColAlign.Center => cx + (cw - bw) / 2f,
            _ => cx + 11f,
        };
        float by = y + (rh - bh) / 2f;
        fillPaint.Color = bg;
        canvas.DrawRoundRect(new SKRect(bx, by, bx + bw, by + bh), bh / 2, bh / 2, fillPaint);
        textPaint.Color = fg;
        canvas.DrawText(disp, bx + pad, by + bh * 0.5f + 3.7f, textPaint);
    }

    private static (SKColor fg, SKColor bg) ResolveBadgeColors(string s, bool light)
    {
        string u = s.ToUpperInvariant();
        if (u is "主买" or "上涨" || u.StartsWith("买") && u.Length > 1 && char.IsDigit(u[1]) || u is "BUY" or "LONG" or "买" or "多" or "做多" or "ONLINE" or "一致" or "限额内" or "OK" or "PASS" or "正常" or "通过" or "已成交" or "低" or "安全" || u.StartsWith("TOP"))
            return (WorkstationTheme.Gain.Ink(light), new SKColor(0x22, 0xC5, 0x5E, 0x24));
        if (u is "主卖" or "下跌" || u.StartsWith("卖") && u.Length > 1 && char.IsDigit(u[1]) || u is "SELL" or "SHORT" or "卖" or "空" or "做空" or "超限" or "有差异" or "FAIL" or "ERROR" or "高" or "熔断" or "告警" or "拒绝")
            return (WorkstationTheme.Loss.Ink(light), new SKColor(0xEF, 0x44, 0x44, 0x24));
        if (u is "偏重" or "关注" or "WARN" or "PENDING" or "中" or "观察" or "加密" or "永续")
            return (WorkstationTheme.Warn.Ink(light), new SKColor(0xEA, 0xB3, 0x08, 0x24));
        if (u is "美股" or "嘉信" or "嘉信理财" or "美股模拟" or "LIVE" or "实盘")
            return (WorkstationTheme.Accent.Ink(light), new SKColor(0x3B, 0x82, 0xF6, 0x24));
        return (WorkstationTheme.Secondary.Ink(light),
            light ? new SKColor(0x00, 0x00, 0x00, 0x10) : new SKColor(0xFF, 0xFF, 0xFF, 0x12));
    }

    private static SKColor ResolveCellColor(string s, GridColKind kind, int direction, SKColor primary, SKColor secondary, bool light)
    {
        if (kind is not (GridColKind.Pnl or GridColKind.OrderPrice)) return kind == GridColKind.Text ? secondary : primary;
        if (s is "—" or "--" or "••••••") return secondary;
        if (kind == GridColKind.Pnl)
        {
            if (s.StartsWith('+')) direction = 1;
            else if (s.StartsWith('-')) direction = -1;
            else if (TryParseNumeric(s, out double value) && double.IsFinite(value)) direction = Math.Sign(value);
        }
        if (direction > 0) return WorkstationTheme.Gain.Ink(light);
        if (direction < 0) return WorkstationTheme.Loss.Ink(light);
        return primary;
    }

    // 盘口每次刷新都要重新排版，缩放、截断和右对齐共用当前字宽。
    private static string FitCell(string text, SKPaint paint, float cell, ref float pad, float minSize, out float width)
    {
        width = paint.MeasureText(text);
        if (minSize > 0 && width > cell - 2 * pad)
        {
            pad = 2;
            paint.TextSize = Math.Clamp(paint.TextSize * (cell - 2 * pad) / width, minSize, (float)UiScale.Caption);
            width = paint.MeasureText(text);
        }
        return Ellipsize(text, paint, Math.Max(12f, cell - 2 * pad), ref width);
    }

    private static string Ellipsize(string s, SKPaint paint, float maxW, ref float width)
    {
        if (width <= maxW) return s;
        const string ell = "…";
        int lo = 0, hi = s.Length;
        while (lo < hi)
        {
            int mid = (lo + hi + 1) / 2;
            if (paint.MeasureText(s[..mid] + ell) <= maxW) lo = mid;
            else hi = mid - 1;
        }
        string result = lo > 0 ? s[..lo] + ell : ell;
        width = paint.MeasureText(result);
        return result;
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

