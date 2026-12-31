using System.Globalization;
using System.Text.Json;
using System.Text.RegularExpressions;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Controls.Primitives;
using Avalonia.Input;
using Avalonia.Layout;
using Avalonia.Media;
using Avalonia.VisualTree;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Views.Trade;

/// <summary>
/// 美股期权链与 Greeks / IV Skew / VRP 波动率曲面专业工作台：
/// - 消费后端 GET /api/options/chain（优先读本地嘉信真实 OPRA 快照，缺失时只读实时调用嘉信 get_option_chain）
/// - 内置任意美股代码 / 中文名实时搜索与联想面板（零 Win32 Popup 闪烁，支持上下键选择、回车直查、最近搜索持久化）
/// - 动态合并后端返回的 available_symbols 快照标的与最近搜索标的快切胶囊
/// - 内置 DesktopCacheService 两级 SWR 持久化缓存（0ms 秒开 + 后台静默更新）
/// </summary>
public sealed class OptionsChainPanel : UserControl
{
    private const string RecentSymbolsCacheKey = "opt_recent_syms_v1";
    private const int MaxRecentCustom = 5;
    private static readonly string[] DefaultQuickSymbols = ["SPY", "QQQ", "NVDA", "AAPL", "MSFT", "GOOGL", "AVGO", "MU", "IWM"];
    private static readonly string[] PopularOptionSymbols = ["TSLA", "META", "AMZN", "AMD", "PLTR", "COIN", "MSTR", "NFLX", "JPM", "SMH", "TLT", "GLD"];
    private static readonly Regex UsTickerRegex = new(@"^[A-Z][A-Z0-9.\-]{0,6}$", RegexOptions.Compiled);

    private sealed record SearchSuggestion(string Symbol, string Name, string Badge, bool IsSnapshot, bool IsRecent);

    private sealed record OptRow(
        string CallBidAsk, string CallIv, string CallDelta, string Strike,
        string PutDelta, string PutIv, string PutBidAsk, string GammaVega, bool IsAtm);

    private readonly WorkstationHost _host;
    private readonly Grid _root;
    private string _symbol = "SPY";
    internal string CurrentSymbol => _symbol;
    internal event Action<string>? SymbolChosen;
    private int _dte = 30;
    private bool _isLight;
    private int _loadSeq;

    private readonly Dictionary<int, Button> _dteBtns = new();
    private readonly Dictionary<string, Button> _symBtns = new(StringComparer.OrdinalIgnoreCase);
    private readonly HashSet<string> _snapshotSymbols = new(StringComparer.OrdinalIgnoreCase);
    private readonly List<string> _recentCustomSymbols = [];
    private string _lastChipsSig = string.Empty;

    private readonly WrapPanel _symWrap = new() { Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center };
    private readonly TextBlock _txtSnapLabel = new() { Text = "OPRA 快照", FontSize = UiScale.Caption, Classes = { "muted" }, VerticalAlignment = VerticalAlignment.Center, Margin = new Thickness(0, 0, 6, 0) };

    // 内嵌搜索栏与零闪烁真高斯毛玻璃实时联想面板
    private readonly Border _searchWrap;
    private readonly TextBox _searchBox;
    private readonly Border _searchDropCard;
    private readonly Image _dropBlurImg;
    private readonly Border _dropTint;
    private Avalonia.Media.Imaging.WriteableBitmap? _dropBlurBmp;
    private readonly TranslateTransform _dropTranslate = new(0, -6);
    private int _dropAnimGen;
    private readonly StackPanel _searchDropList = new() { Spacing = UiScale.Fine };
    private readonly List<SearchSuggestion> _activeSuggestions = [];
    private readonly List<Border> _suggestionRows = [];
    private int _highlightIdx = -1;
    private bool _suppressTextChanged;

    private readonly TextBlock _txtHeader = new() { Text = "SPY 期权链 · OPRA 真实报价与 Greeks", FontSize = UiScale.Body, FontWeight = FontWeight.SemiBold, VerticalAlignment = VerticalAlignment.Center };
    private readonly TextBlock _txtCacheAge = new() { Text = "", FontSize = UiScale.Micro, Classes = { "caption", "mono" }, VerticalAlignment = VerticalAlignment.Center };
    private readonly TextBlock _kSpot = MakeKpi();
    private readonly TextBlock _kAtmIv = MakeKpi();
    private readonly TextBlock _kVrp = MakeKpi();
    private readonly TextBlock _kSkew = MakeKpi();
    private readonly SkiaMarketGrid _gridChain = new() { HeaderHeight = 24, FitRowHeight = 25, CellPadding = 4, EmptyText = "正在加载美股 OPRA 期权链与 Greeks…" };
    private readonly SkiaMetricBars _termBars = new() { PrimaryLegend = "期限结构 IV%", EmptyText = "等待期限结构…" };

    private static TextBlock MakeKpi() => new() { Text = "--", FontSize = UiScale.Heading, FontWeight = FontWeight.Bold, Classes = { "mono" } };

    public static string CacheKey(string symbol, int dte) => $"opt_chain_{symbol.Trim().ToUpperInvariant()}_{dte}";

    public OptionsChainPanel(WorkstationHost host)
    {
        _host = host;
        LoadRecentSymbols();

        // ─── 搜索框 + 清空按钮 + 查询按钮 ───────────────────────────────────
        var btnSearchGo = new Button
        {
            Content = "查询", Classes = { "seg-active" }, Padding = new Thickness(UiScale.Gap, 0),
            FontSize = UiScale.Caption, MinHeight = 0, Height = UiScale.CompactControl,
            VerticalAlignment = VerticalAlignment.Center,
        };
        btnSearchGo.Click += async (_, _) => await SubmitSearchInputAsync();
        _searchBox = UiFactory.MakeSearch("代码或名称", height: UiScale.DenseRow, action: btnSearchGo);
        _searchBox.GotFocus += (_, _) => OpenSuggestions();
        // 程序回填时同步判定，避免延迟触发的输入事件再次展开候选列表。
        _searchBox.TextChanging += (_, _) =>
        {
            if (_suppressTextChanged) return;
            OpenSuggestions();
        };
        _searchBox.KeyDown += SearchBox_KeyDown;

        _searchWrap = new Border { Width = 256, VerticalAlignment = VerticalAlignment.Center, Child = _searchBox };

        // ─── 零闪烁真高斯毛玻璃内嵌联想下拉卡片（复用 FrostedGlassCapture，零 RenderTargetBitmap / 零 PopupRoot 闪烁） ─
        _dropBlurImg = new Image
        {
            Width = 316,
            Height = 304,
            HorizontalAlignment = HorizontalAlignment.Left,
            VerticalAlignment = VerticalAlignment.Top,
            Stretch = Stretch.Fill,
            IsHitTestVisible = false,
        };
        _dropTint = new Border { IsHitTestVisible = false };
        var dropScroll = new ScrollViewer
        {
            MaxHeight = 304,
            Padding = UiScale.CompactPadding,
            Content = _searchDropList,
        };
        var dropLayerHost = new Grid { ClipToBounds = true };
        dropLayerHost.Children.Add(_dropBlurImg);
        dropLayerHost.Children.Add(_dropTint);
        dropLayerHost.Children.Add(dropScroll);

        var dropClip = new Border
        {
            CornerRadius = UiScale.Medium,
            ClipToBounds = true,
            Child = dropLayerHost,
        };

        _searchDropCard = new Border
        {
            Width = 320,
            CornerRadius = UiScale.Medium,
            BorderThickness = new Thickness(1),
            HorizontalAlignment = HorizontalAlignment.Left,
            VerticalAlignment = VerticalAlignment.Top,
            ZIndex = 80,
            IsVisible = false,
            Opacity = 0.0,
            RenderTransform = _dropTranslate,
            Child = dropClip,
        };
        ApplySearchDropTheme(isLight: false);

        // ─── 期限切换 + 刷新 ────────────────────────────────────────────────
        var dteSp = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Unit, VerticalAlignment = VerticalAlignment.Center };
        foreach (int d in new[] { 7, 30, 60, 90, 180 })
        {
            int cap = d;
            var b = new Button { Content = $"{d}D", Classes = { d == _dte ? "seg-active" : "seg" }, Padding = new Thickness(9, 3), FontSize = UiScale.Caption };
            b.Click += async (_, _) =>
            {
                _dte = cap;
                foreach (var (k, btn) in _dteBtns) UiFactory.SetExclusiveClass(btn, "seg-active", "seg", k == _dte);
                await LoadAsync(_symbol);
            };
            _dteBtns[d] = b;
            dteSp.Children.Add(b);
        }
        var bRefresh = new Button { Content = "刷新", Classes = { "ghost" }, Padding = new Thickness(8, 3), FontSize = UiScale.Caption };
        bRefresh.Click += async (_, _) => await LoadAsync(_symbol, forceNetwork: true);
        var switchTable = new Button { Content = "期限结构", Classes = { "ghost" }, Padding = new Thickness(7, 3), FontSize = UiScale.Caption };
        dteSp.Children.Add(switchTable);
        dteSp.Children.Add(bRefresh);

        _txtHeader.TextTrimming = TextTrimming.CharacterEllipsis;
        var titleRow = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), ColumnSpacing = UiScale.Gap, VerticalAlignment = VerticalAlignment.Center, ClipToBounds = true };
        Grid.SetColumn(_txtHeader, 0);
        Grid.SetColumn(_txtCacheAge, 1);
        titleRow.Children.Add(_txtHeader);
        titleRow.Children.Add(_txtCacheAge);

        var hdr = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), RowDefinitions = new RowDefinitions("Auto,Auto"), ColumnSpacing = UiScale.Gap, Margin = new Thickness(10, 6, 10, 4) };
        Grid.SetColumn(titleRow, 0); Grid.SetColumn(dteSp, 1);
        hdr.Children.Add(titleRow); hdr.Children.Add(dteSp);

        // ─── 搜索 + 动态快照/最近标的快切栏（自适应换行零遮挡） ─────────────
        var symBar = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*"), ColumnSpacing = UiScale.Gap, Margin = new Thickness(10, 0, 0, 6) };
        Grid.SetColumn(_searchWrap, 0);
        var symbols = new ScrollViewer { Content = _symWrap, MaxHeight = UiScale.DenseRow * 2,
            Padding = new Thickness(0, 0, UiScale.Section, 0) };
        Grid.SetColumn(symbols, 1);
        symBar.Children.Add(_searchWrap);
        symBar.Children.Add(symbols);
        RebuildQuickChips();

        // ─── KPI 概览卡 ─────────────────────────────────────────────────────
        var kpis = new Grid { ColumnDefinitions = new ColumnDefinitions("*,8,*,8,*,8,*"), Margin = new Thickness(10, 0, 10, 8) };
        Border Card(string t, TextBlock v)
        {
            var sp = new StackPanel();
            sp.Children.Add(new TextBlock { Text = t, FontSize = UiScale.Micro, Classes = { "muted" } });
            sp.Children.Add(v);
            return new Border { Padding = new Thickness(6, 2), Child = sp };
        }
        var c1 = Card("标的现价", _kSpot);
        var c2 = Card("平值隐波", _kAtmIv);
        var c3 = Card("波动率溢价", _kVrp);
        var c4 = Card("25Δ 偏斜", _kSkew);
        Grid.SetColumn(c1, 0); Grid.SetColumn(c2, 2); Grid.SetColumn(c3, 4); Grid.SetColumn(c4, 6);
        kpis.Children.Add(c1); kpis.Children.Add(c2); kpis.Children.Add(c3); kpis.Children.Add(c4);

        _gridChain.SetColumns(
            new("认购买卖", 0, 1.6f, GridColKind.Numeric),
            new("购 IV", 0, 0.95f, GridColKind.Numeric),
            new("购 Δ", 0, 0.8f, GridColKind.Numeric),
            new("行权价", 0, 1.1f, GridColKind.Badge, GridColAlign.Center),
            new("沽 Δ", 0, 0.8f, GridColKind.Numeric),
            new("沽 IV", 0, 0.95f, GridColKind.Numeric),
            new("认沽买卖", 0, 1.6f, GridColKind.Numeric),
            new("Γ / Vega", 0, 1.9f, GridColKind.Numeric));

        var body = new Grid { ColumnDefinitions = { UiFactory.ColStar(3, 0), UiFactory.ColFixed(8), UiFactory.ColStar(1, 0) }, Margin = new Thickness(10, 0, 10, 8) };
        var pTerm = UiFactory.BentoPane("隐含波动率期限结构", null, _termBars);
        var spCol = UiFactory.BentoSplitCol();
        Grid.SetColumn(spCol, 1);
        body.Children.Add(_gridChain);
        body.Children.Add(spCol);
        body.Children.Add(pTerm);

        // 窄面板一次显示一张表，给八列报价和希腊值留出实际绘制空间。
        bool showTerm = false;
        void ArrangeTables()
        {
            bool compact = body.Bounds.Width < 750;
            switchTable.IsVisible = compact;
            switchTable.Content = showTerm ? "报价链" : "期限结构";
            spCol.IsVisible = !compact;
            body.ColumnDefinitions[2].MinWidth = compact ? 0 : 160;
            _gridChain.IsVisible = !compact || !showTerm;
            pTerm.IsVisible = !compact || showTerm;
            Grid.SetColumnSpan(_gridChain, compact ? 3 : 1);
            Grid.SetColumn(pTerm, compact ? 0 : 2);
            Grid.SetColumnSpan(pTerm, compact ? 3 : 1);
        }
        body.SizeChanged += (_, _) => ArrangeTables();
        switchTable.Click += (_, _) =>
        {
            showTerm = !showTerm;
            ArrangeTables();
            MotionEngine.PlayTabCrossFade(showTerm ? pTerm : _gridChain, 0);
        };

        _root = new Grid { RowDefinitions = new RowDefinitions("Auto,Auto,Auto,*") };
        Grid.SetRow(hdr, 0); Grid.SetRow(symBar, 1); Grid.SetRow(kpis, 2); Grid.SetRow(body, 3);
        Grid.SetRowSpan(_searchDropCard, 4);
        _root.Children.Add(hdr);
        _root.Children.Add(symBar);
        _root.Children.Add(kpis);
        _root.Children.Add(body);
        _root.Children.Add(_searchDropCard);

        // 点击空白区域自动收起联想面板
        _root.AddHandler(PointerPressedEvent, (_, e) =>
        {
            if (!_searchDropCard.IsVisible) return;
            if (e.Source is Visual v && (IsDescendantOf(v, _searchWrap) || IsDescendantOf(v, _searchDropCard)))
                return;
            CloseSuggestions();
        }, Avalonia.Interactivity.RoutingStrategies.Tunnel);

        // 分屏缩到不足一行报价时，保留可滚动的最小画布。
        var viewport = new ScrollViewer { Content = _root, AllowAutoHide = false,
            HorizontalScrollBarVisibility = ScrollBarVisibility.Auto, VerticalScrollBarVisibility = ScrollBarVisibility.Auto };
        viewport.SizeChanged += (_, e) =>
        {
            bool narrow = e.NewSize.Width < 560;
            _root.Width = Math.Max(420, e.NewSize.Width);
            _root.Height = Math.Max(narrow ? 224 : 194, e.NewSize.Height);
            Grid.SetRow(dteSp, narrow ? 1 : 0);
            Grid.SetColumn(dteSp, narrow ? 0 : 1);
            hdr.RowSpacing = narrow ? UiScale.Unit : 0;
            _searchWrap.Width = narrow ? 192 : 256;
            _kSpot.FontSize = _kAtmIv.FontSize = _kVrp.FontSize = _kSkew.FontSize = narrow ? UiScale.Body : UiScale.Heading;
        };
        Content = viewport;
    }

    internal void DismissTransientOverlays() => CloseSuggestions();

    public void ApplyTheme(bool isLight)
    {
        _isLight = isLight;
        _termBars.IsLightTheme = isLight;
        ApplySearchDropTheme(isLight);
        if (_searchDropCard.IsVisible)
            RenderSuggestionRows();
    }

    private void ApplySearchDropTheme(bool isLight)
    {
        if (isLight)
        {
            _searchDropCard.Background = new SolidColorBrush(Color.FromArgb(0xEC, 0xF6, 0xF9, 0xFD));
            _searchDropCard.BorderBrush = new SolidColorBrush(Color.FromArgb(0x2E, 0x0F, 0x17, 0x2A));
            _searchDropCard.BoxShadow = BoxShadows.Parse("0 12 28 0 #280F172A");
            _dropTint.Background = new LinearGradientBrush
            {
                StartPoint = new RelativePoint(0, 0, RelativeUnit.Relative),
                EndPoint = new RelativePoint(0, 1, RelativeUnit.Relative),
                GradientStops =
                {
                    new GradientStop(Color.FromArgb(0x98, 0xF4, 0xF7, 0xFC), 0.0),
                    new GradientStop(Color.FromArgb(0xB4, 0xE7, 0xEE, 0xF7), 1.0),
                },
            };
        }
        else
        {
            _searchDropCard.Background = new SolidColorBrush(Color.FromArgb(0xE0, 0x10, 0x16, 0x22));
            _searchDropCard.BorderBrush = new SolidColorBrush(Color.FromArgb(0x36, 0xFF, 0xFF, 0xFF));
            _searchDropCard.BoxShadow = BoxShadows.Parse("0 16 38 0 #7E000000");
            _dropTint.Background = new LinearGradientBrush
            {
                StartPoint = new RelativePoint(0, 0, RelativeUnit.Relative),
                EndPoint = new RelativePoint(0, 1, RelativeUnit.Relative),
                GradientStops =
                {
                    new GradientStop(Color.FromArgb(0x8A, 0x13, 0x19, 0x26), 0.0),
                    new GradientStop(Color.FromArgb(0xA8, 0x0D, 0x12, 0x1C), 1.0),
                },
            };
        }
    }

    private static bool IsDescendantOf(Visual node, Visual ancestor)
    {
        for (Visual? cur = node; cur != null; cur = cur.GetVisualParent())
            if (ReferenceEquals(cur, ancestor)) return true;
        return false;
    }

    private void LoadRecentSymbols()
    {
        try
        {
            if (DesktopCacheService.TryGet(RecentSymbolsCacheKey, out var el, out _, maxAge: TimeSpan.FromDays(90))
                && el.ValueKind == JsonValueKind.Array)
            {
                _recentCustomSymbols.Clear();
                foreach (var item in el.EnumerateArray())
                {
                    if (item.ValueKind != JsonValueKind.String) continue;
                    string sym = (item.GetString() ?? "").Trim().ToUpperInvariant();
                    if (!string.IsNullOrEmpty(sym) && UsTickerRegex.IsMatch(sym) && !_recentCustomSymbols.Contains(sym, StringComparer.OrdinalIgnoreCase))
                        _recentCustomSymbols.Add(sym);
                    if (_recentCustomSymbols.Count >= MaxRecentCustom) break;
                }
            }
        }
        catch { }
    }

    private void SaveRecentSymbols()
    {
        try
        {
            var el = JsonSerializer.SerializeToElement(_recentCustomSymbols);
            DesktopCacheService.Set(RecentSymbolsCacheKey, el);
        }
        catch { }
    }

    private void RememberSymbol(string sym)
    {
        string clean = sym.Trim().ToUpperInvariant();
        if (string.IsNullOrEmpty(clean) || !UsTickerRegex.IsMatch(clean)) return;
        if (DefaultQuickSymbols.Contains(clean, StringComparer.OrdinalIgnoreCase) || _snapshotSymbols.Contains(clean))
            return;

        _recentCustomSymbols.RemoveAll(x => string.Equals(x, clean, StringComparison.OrdinalIgnoreCase));
        _recentCustomSymbols.Insert(0, clean);
        if (_recentCustomSymbols.Count > MaxRecentCustom)
            _recentCustomSymbols.RemoveRange(MaxRecentCustom, _recentCustomSymbols.Count - MaxRecentCustom);
        SaveRecentSymbols();
        RebuildQuickChips();
    }

    private void RebuildQuickChips()
    {
        var baseList = _snapshotSymbols.Count > 0
            ? DefaultQuickSymbols.Where(_snapshotSymbols.Contains)
                .Concat(_snapshotSymbols.OrderBy(x => x, StringComparer.OrdinalIgnoreCase))
                .Distinct(StringComparer.OrdinalIgnoreCase)
                .ToList()
            : DefaultQuickSymbols.ToList();

        var customList = _recentCustomSymbols
            .Where(s => !baseList.Contains(s, StringComparer.OrdinalIgnoreCase))
            .ToList();
        if (_symbol.Length > 0 && !baseList.Contains(_symbol, StringComparer.OrdinalIgnoreCase) && !customList.Contains(_symbol, StringComparer.OrdinalIgnoreCase))
            customList.Insert(0, _symbol);

        string sig = $"{string.Join(',', baseList)}|{string.Join(',', customList)}|{_snapshotSymbols.Count}";
        if (sig == _lastChipsSig)
        {
            UpdateChipSelectionHighlight();
            return;
        }
        _lastChipsSig = sig;

        _symWrap.Children.Clear();
        _symBtns.Clear();

        _txtSnapLabel.Text = _snapshotSymbols.Count > 0
            ? LocaleService.T($"OPRA 快照 ({_snapshotSymbols.Count})", $"OPRA ({_snapshotSymbols.Count})")
            : LocaleService.T("OPRA 快照", "OPRA Chain");
        _symWrap.Children.Add(_txtSnapLabel);

        foreach (string s in baseList)
        {
            string cap = s;
            var sb = new Button
            {
                Content = s,
                Classes = { string.Equals(s, _symbol, StringComparison.OrdinalIgnoreCase) ? "seg-active" : "seg" },
                Padding = new Thickness(8, 2.5),
                FontSize = UiScale.Micro,
                Margin = new Thickness(0, 1, 4, 1),
            };
            string name = TradeView.LookupTradfiName(s);
            if (!string.IsNullOrEmpty(name))
                ToolTip.SetTip(sb, _snapshotSymbols.Contains(s) ? $"{s} · {name}（已采集本地 OPRA 快照）" : $"{s} · {name}");
            sb.Click += async (_, _) => await SelectSuggestionAsync(cap);
            _symBtns[s] = sb;
            _symWrap.Children.Add(sb);
        }

        if (customList.Count > 0)
        {
            var sep = new Border
            {
                Width = 1,
                Height = 14,
                Margin = new Thickness(3, 0, 7, 0),
                VerticalAlignment = VerticalAlignment.Center,
            };
            sep.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
            _symWrap.Children.Add(sep);

            foreach (string s in customList)
            {
                string cap = s;
                var sb = new Button
                {
                    Content = s,
                    Classes = { string.Equals(s, _symbol, StringComparison.OrdinalIgnoreCase) ? "seg-active" : "seg" },
                    Padding = new Thickness(8, 2.5),
                    FontSize = UiScale.Micro,
                    Margin = new Thickness(0, 1, 4, 1),
                };
                string name = TradeView.LookupTradfiName(s);
                ToolTip.SetTip(sb, string.IsNullOrEmpty(name) ? $"{s}（自定义查询标的）" : $"{s} · {name}（自定义查询标的）");
                sb.Click += async (_, _) => await SelectSuggestionAsync(cap);
                _symBtns[s] = sb;
                _symWrap.Children.Add(sb);
            }
        }
    }

    private void UpdateChipSelectionHighlight()
    {
        foreach (var (k, btn) in _symBtns)
            UiFactory.SetExclusiveClass(btn, "seg-active", "seg", string.Equals(k, _symbol, StringComparison.OrdinalIgnoreCase));
    }

    private (double Left, double Top) PositionSuggestions()
    {
        double left = 10, top = 72;
        var pt = _searchWrap.TranslatePoint(new Point(0, _searchWrap.Bounds.Height), _root);
        if (pt.HasValue)
        {
            left = pt.Value.X;
            top = pt.Value.Y + 5;
        }
        _searchDropCard.MaxHeight = Math.Max(72, _root.Bounds.Height - top - 4);
        _searchDropCard.Margin = new Thickness(left, top, 0, 0);
        return (left, top);
    }

    private void RefreshDropBlur(double left, double top)
    {
        if (_searchDropCard.IsVisible) return;
        if (TopLevel.GetTopLevel(this) is not Window win) return;
        double rootH = _root.Bounds.Height > 0 ? _root.Bounds.Height : 420;
        double capH = Math.Min(304, Math.Max(120, rootH - top - 4));
        var wb = FrostedGlassCapture.CaptureBlurredRegion(win, _root, left + 1, top + 1, 316, capH, blurRadius: 5, maxSampleSide: 160);
        if (wb != null)
        {
            _dropBlurImg.Height = capH;
            var old = _dropBlurBmp;
            _dropBlurBmp = wb;
            _dropBlurImg.Source = wb;
            old?.Dispose();
        }
    }

    private void RunDropTransition(bool open)
    {
        var top = TopLevel.GetTopLevel(this);
        int gen = ++_dropAnimGen;
        if (top == null || !MotionEngine.Enabled)
        {
            _searchDropCard.Opacity = open ? 1.0 : 0.0;
            _dropTranslate.Y = 0.0;
            _searchDropCard.IsVisible = open;
            return;
        }

        double startOp = _searchDropCard.Opacity;
        double startY = _dropTranslate.Y;
        double endOp = open ? 1.0 : 0.0;
        double endY = open ? 0.0 : -5.0;
        double dur = open ? 140.0 : 95.0;
        var sw = System.Diagnostics.Stopwatch.StartNew();

        void Step(TimeSpan _)
        {
            if (gen != _dropAnimGen) return;
            double raw = Math.Clamp(sw.Elapsed.TotalMilliseconds / dur, 0.0, 1.0);
            double ease = open ? 1.0 - Math.Pow(1.0 - raw, 3.0) : raw * raw;
            _searchDropCard.Opacity = startOp + (endOp - startOp) * ease;
            _dropTranslate.Y = startY + (endY - startY) * ease;
            if (raw < 1.0) top.RequestAnimationFrame(Step);
            else if (!open) _searchDropCard.IsVisible = false;
        }

        top.RequestAnimationFrame(Step);
    }

    private void OpenSuggestions()
    {
        string raw = (_searchBox.Text ?? string.Empty).Trim();
        BuildSuggestions(raw);
        if (_activeSuggestions.Count == 0)
        {
            CloseSuggestions();
            return;
        }
        bool wasHidden = !_searchDropCard.IsVisible;
        var (left, top) = PositionSuggestions();
        RenderSuggestionRows();
        if (wasHidden)
        {
            _searchDropCard.Opacity = 0.0;
            _dropTranslate.Y = -6.0;
            RefreshDropBlur(left, top);
            _searchDropCard.IsVisible = true;
            RunDropTransition(open: true);
        }
    }

    private void CloseSuggestions()
    {
        _highlightIdx = -1;
        if (!_searchDropCard.IsVisible) return;
        RunDropTransition(open: false);
    }

    private void BuildSuggestions(string raw)
    {
        _activeSuggestions.Clear();
        string q = raw.Trim();
        string upper = q.ToUpperInvariant();

        if (string.IsNullOrEmpty(q))
        {
            // 空搜索时展示：本地快照标的 + 最近查询 + 热门期权标的
            var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            foreach (string s in _snapshotSymbols.OrderBy(x => x, StringComparer.OrdinalIgnoreCase).Take(6))
            {
                if (!seen.Add(s)) continue;
                _activeSuggestions.Add(new(s, TradeView.LookupTradfiName(s), "OPRA 快照", true, false));
            }
            foreach (string s in _recentCustomSymbols)
            {
                if (!seen.Add(s)) continue;
                _activeSuggestions.Add(new(s, TradeView.LookupTradfiName(s), "最近", false, true));
            }
            foreach (string s in PopularOptionSymbols)
            {
                if (!seen.Add(s)) continue;
                bool isSnap = _snapshotSymbols.Contains(s);
                _activeSuggestions.Add(new(s, TradeView.LookupTradfiName(s), isSnap ? "OPRA 快照" : "实时查询", isSnap, false));
                if (_activeSuggestions.Count >= 12) break;
            }
            _highlightIdx = _activeSuggestions.Count > 0 ? 0 : -1;
            return;
        }

        // 汇总可检索池：快照标的 + 最近标的 + 全量美股/ETF 目录
        var catalog = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        foreach (var kv in TradeView.GetTradfiSymbolCatalog())
            catalog[kv.Key] = kv.Value;
        foreach (string s in _snapshotSymbols)
            catalog.TryAdd(s, string.Empty);
        foreach (string s in _recentCustomSymbols)
            catalog.TryAdd(s, string.Empty);

        var scored = new List<(int Score, SearchSuggestion Item)>();
        foreach (var (sym, name) in catalog)
        {
            int score = 0;
            if (sym.Equals(upper, StringComparison.OrdinalIgnoreCase)) score = 1000;
            else if (sym.StartsWith(upper, StringComparison.OrdinalIgnoreCase)) score = 700 - sym.Length;
            else if (!string.IsNullOrEmpty(name) && name.Contains(q, StringComparison.OrdinalIgnoreCase)) score = 600;
            else if (sym.Contains(upper, StringComparison.OrdinalIgnoreCase)) score = 400 - sym.Length;
            if (score <= 0) continue;

            bool isSnap = _snapshotSymbols.Contains(sym);
            bool isRecent = _recentCustomSymbols.Contains(sym, StringComparer.OrdinalIgnoreCase);
            if (isSnap) score += 25;
            else if (isRecent) score += 10;

            string badge = isSnap ? "OPRA 快照" : (isRecent ? "最近" : "实时查询");
            scored.Add((score, new(sym.ToUpperInvariant(), name, badge, isSnap, isRecent)));
        }

        foreach (var entry in scored.OrderByDescending(x => x.Score).ThenBy(x => x.Item.Symbol, StringComparer.OrdinalIgnoreCase).Take(10))
            _activeSuggestions.Add(entry.Item);

        bool looksLikeCrypto = upper.EndsWith("USDT", StringComparison.OrdinalIgnoreCase) || upper.EndsWith("USDC", StringComparison.OrdinalIgnoreCase);
        if (!looksLikeCrypto && UsTickerRegex.IsMatch(upper) && !_activeSuggestions.Any(x => x.Symbol.Equals(upper, StringComparison.OrdinalIgnoreCase)))
        {
            bool isSnap = _snapshotSymbols.Contains(upper);
            _activeSuggestions.Insert(0, new(upper, "按代码实时查询嘉信 OPRA 期权链", isSnap ? "OPRA 快照" : "实时查询", isSnap, false));
        }

        _highlightIdx = _activeSuggestions.Count > 0 ? 0 : -1;
    }

    private void RenderSuggestionRows()
    {
        _searchDropList.Children.Clear();
        _suggestionRows.Clear();

        for (int i = 0; i < _activeSuggestions.Count; i++)
        {
            int idx = i;
            var item = _activeSuggestions[i];
            var rowGrid = new Grid
            {
                ColumnDefinitions = new ColumnDefinitions("Auto,*,Auto"),
                ColumnSpacing = UiScale.Gap,
            };
            var symTxt = new TextBlock
            {
                Text = item.Symbol,
                FontSize = UiScale.Caption,
                FontWeight = FontWeight.SemiBold,
                Classes = { "mono" },
                VerticalAlignment = VerticalAlignment.Center,
            };
            var nameTxt = new TextBlock
            {
                Text = string.IsNullOrEmpty(item.Name) ? LocaleService.T("美股 / ETF 标的", "US Equity / ETF") : item.Name,
                FontSize = UiScale.Caption,
                Classes = { "muted" },
                TextTrimming = TextTrimming.CharacterEllipsis,
                VerticalAlignment = VerticalAlignment.Center,
            };
            string bFg = item.IsSnapshot ? "#22C55E" : (item.IsRecent ? "#60A5FA" : "#94A3B8");
            string bBg = item.IsSnapshot ? "#2022C55E" : (item.IsRecent ? "#203B82F6" : "#1C94A3B8");
            var badge = UiFactory.Badge(item.Badge, out _, bFg, bBg);
            Grid.SetColumn(symTxt, 0);
            Grid.SetColumn(nameTxt, 1);
            Grid.SetColumn(badge, 2);
            rowGrid.Children.Add(symTxt);
            rowGrid.Children.Add(nameTxt);
            rowGrid.Children.Add(badge);

            var rowBorder = new Border
            {
                CornerRadius = UiScale.Small,
                Padding = new Thickness(9, 6),
                Cursor = new Cursor(StandardCursorType.Hand),
                Child = rowGrid,
            };
            rowBorder.PointerEntered += (_, _) =>
            {
                _highlightIdx = idx;
                UpdateSuggestionHighlight();
            };
            rowBorder.PointerPressed += async (_, e) =>
            {
                e.Handled = true;
                await SelectSuggestionAsync(item.Symbol);
            };
            _suggestionRows.Add(rowBorder);
            _searchDropList.Children.Add(rowBorder);
        }

        UpdateSuggestionHighlight();
    }

    private void UpdateSuggestionHighlight()
    {
        var hiBg = new SolidColorBrush(_isLight ? Color.FromArgb(0x22, 0x25, 0x63, 0xEB) : Color.FromArgb(0x36, 0x3B, 0x82, 0xF6));
        for (int i = 0; i < _suggestionRows.Count; i++)
            _suggestionRows[i].Background = i == _highlightIdx ? hiBg : Brushes.Transparent;
    }

    private async void SearchBox_KeyDown(object? sender, KeyEventArgs e)
    {
        if (e.Key == Key.Escape)
        {
            CloseSuggestions();
            e.Handled = true;
            return;
        }
        if (e.Key == Key.Down && _activeSuggestions.Count > 0)
        {
            if (!_searchDropCard.IsVisible) OpenSuggestions();
            _highlightIdx = (_highlightIdx + 1) % _activeSuggestions.Count;
            UpdateSuggestionHighlight();
            e.Handled = true;
            return;
        }
        if (e.Key == Key.Up && _activeSuggestions.Count > 0)
        {
            if (!_searchDropCard.IsVisible) OpenSuggestions();
            _highlightIdx = (_highlightIdx - 1 + _activeSuggestions.Count) % _activeSuggestions.Count;
            UpdateSuggestionHighlight();
            e.Handled = true;
            return;
        }
        if (e.Key == Key.Enter)
        {
            e.Handled = true;
            await SubmitSearchInputAsync();
        }
    }

    private async Task SubmitSearchInputAsync()
    {
        if (_searchDropCard.IsVisible && _highlightIdx >= 0 && _highlightIdx < _activeSuggestions.Count)
        {
            await SelectSuggestionAsync(_activeSuggestions[_highlightIdx].Symbol);
            return;
        }

        string raw = (_searchBox.Text ?? string.Empty).Trim().ToUpperInvariant();
        if (string.IsNullOrEmpty(raw))
        {
            OpenSuggestions();
            return;
        }

        // 若用户输入中文名，优先取匹配第一项
        BuildSuggestions(raw);
        if (_activeSuggestions.Count > 0 && !UsTickerRegex.IsMatch(raw))
        {
            await SelectSuggestionAsync(_activeSuggestions[0].Symbol);
            return;
        }

        if (raw.EndsWith("USDT", StringComparison.OrdinalIgnoreCase) || raw.EndsWith("USDC", StringComparison.OrdinalIgnoreCase))
        {
            CloseSuggestions();
            ShowUnsupported(raw);
            return;
        }

        if (!UsTickerRegex.IsMatch(raw))
        {
            CloseSuggestions();
            _loadSeq++;
            ClearQuotes("输入无效", "请输入美股代码，如 NVDA");
            return;
        }

        await SelectSuggestionAsync(raw);
    }

    private void SetSearchText(string text)
    {
        _suppressTextChanged = true;
        try { _searchBox.Text = text; }
        finally { _suppressTextChanged = false; }
    }

    private async Task SelectSuggestionAsync(string symbol)
    {
        CloseSuggestions();
        SetSearchText(symbol.ToUpperInvariant());
        var loading = LoadAsync(symbol);
        SymbolChosen?.Invoke(_symbol);
        await loading;
    }

    public void ApplySymbolSnapshotList(JsonElement d)
    {
        bool changed = false;
        foreach (var el in d.GetArr("available_symbols"))
        {
            if (el.ValueKind != JsonValueKind.String) continue;
            string s = (el.GetString() ?? "").Trim().ToUpperInvariant();
            if (!string.IsNullOrEmpty(s) && _snapshotSymbols.Add(s))
                changed = true;
        }
        if (changed) RebuildQuickChips();
    }

    internal void ShowUnsupported(string symbol)
    {
        _loadSeq++;
        _symbol = "";
        CloseSuggestions();
        SetSearchText(string.Empty);
        RebuildQuickChips();
        ClearQuotes(symbol, "仅支持美股及 ETF 期权");
    }

    private void ClearQuotes(string title, string message)
    {
        _txtHeader.Text = title;
        ToolTip.SetTip(_txtHeader, message);
        _txtCacheAge.Text = "";
        _kSpot.Text = _kAtmIv.Text = _kVrp.Text = _kSkew.Text = "—";
        _kVrp.ClearValue(TextBlock.ForegroundProperty);
        _gridChain.EmptyText = _termBars.EmptyText = message;
        _gridChain.Clear();
        _termBars.SetItems([]);
    }

    public async Task LoadAsync(string symbol, bool forceNetwork = false)
    {
        if (string.IsNullOrWhiteSpace(symbol)) return;
        int seq = ++_loadSeq;
        string next = symbol.Trim().ToUpperInvariant();
        if (_symbol != next)
        {
            CloseSuggestions();
            if (_searchBox.Text != next) SetSearchText(string.Empty);
        }
        _symbol = next;
        RebuildQuickChips();
        var channel = _host.Channel("tradfi");
        if (!channel.SupportsOptions)
        {
            ClearQuotes($"{_symbol} · {channel.Name}", "当前来源未接入美股期权链");
            return;
        }
        string ck = CacheKey(_symbol, _dte);
        bool Matches(JsonElement data) => data.ValueKind == JsonValueKind.Object
            && string.Equals(data.GetStr("symbol"), _symbol, StringComparison.OrdinalIgnoreCase)
            && (!data.GetBool("available") || data.GetStr("source") is "schwab_opra_live" or "schwab_opra_snapshot")
            && data.GetStrOr("venue", "schwab") == "schwab";
        bool hadCache = false;
        if (!forceNetwork && DesktopCacheService.TryGet(ck, out var cached, out var savedUtc) && Matches(cached))
        {
            hadCache = true;
            RenderPayload(cached, DesktopCacheService.FormatAgeBadge(savedUtc));
        }
        else ClearQuotes($"{_symbol} · {_dte} 天", "正在加载期权链…");

        var res = await _host.Api.GetAsync($"/api/options/chain?symbol={Uri.EscapeDataString(_symbol)}&dte={_dte}&venue=schwab", suppressAuthEvent: true, timeoutSec: 20);
        if (seq != _loadSeq || channel != _host.Channel("tradfi")) return;
        if (!res.Ok || !Matches(res.Data))
        {
            if (!hadCache) ClearQuotes($"{_symbol} · {_dte} 天", "期权快照不可用");
            return;
        }
        if (res.Data.GetBool("available"))
        {
            DesktopCacheService.Set(ck, res.Data);
            RememberSymbol(_symbol);
        }
        RenderPayload(res.Data, res.Data.GetStr("source") == "schwab_opra_live" ? "嘉信实时" : "嘉信快照");
    }

    private void RenderPayload(JsonElement d, string freshness)
    {
        ApplySymbolSnapshotList(d);
        bool avail = d.GetBool("available");
        string sym = d.GetStrOr("symbol", _symbol);
        _txtCacheAge.Text = avail ? freshness : "";

        if (!avail)
        {
            string reason = d.GetStrOr("reason", $"暂未采集到 {sym} 的真实 OPRA 期权链快照，可在左上角搜索框输入其他美股代码或点击上方快切标的。");
            ClearQuotes($"{sym} · 等待期权快照", "暂无该标的的期权快照");
            ToolTip.SetTip(_txtHeader, reason);
            if (d.GetDouble("spot") is double sp && sp > 0) _kSpot.Text = $"${sp:N2}";
            return;
        }

        int dteActual = (int)d.GetNum("dte", _dte);
        _txtHeader.Text = $"{sym} · {d.GetStr("expiry")} · {dteActual} 天";
        ToolTip.SetTip(_txtHeader, d.GetStrOr("pricing_model", "OPRA"));
        _kSpot.Text = d.GetDouble("spot") is double spot && spot > 0 ? $"${spot:N2}" : "--";
        _kAtmIv.Text = d.GetDouble("atm_iv_pct") is double aiv ? $"{aiv:F2}%" : "--";

        if (d.GetDouble("vrp_pts") is double vrp)
        {
            _kVrp.Text = $"{(vrp >= 0 ? "+" : "")}{vrp:F2} pts";
            _kVrp.Foreground = new SolidColorBrush(Color.Parse(vrp >= 0 ? "#22C55E" : "#EF4444"));
        }
        else
        {
            _kVrp.Text = "--";
            _kVrp.ClearValue(TextBlock.ForegroundProperty);
        }

        _kSkew.Text = d.GetDouble("skew_25d_pts") is double sk ? $"{sk:+0.00;-0.00;0.00} pts" : "--";

        var rows = new List<OptRow>();
        foreach (var c in d.GetArr("chain"))
        {
            bool atm = c.GetBool("is_atm");
            string Value(string field, string format = "F2", string unit = "") =>
                c.GetDouble(field) is double value ? value.ToString(format, CultureInfo.InvariantCulture) + unit : "—";
            rows.Add(new(
                $"{Value("call_bid")}/{Value("call_ask")}",
                Value("call_iv_pct", "F1", "%"),
                Value("call_delta"),
                (atm ? "★ " : "") + Value("strike", "0.##"),
                Value("put_delta"),
                Value("put_iv_pct", "F1", "%"),
                $"{Value("put_bid")}/{Value("put_ask")}",
                $"{Value("gamma", "F4")} / {Value("vega")}",
                atm));
        }
        _gridChain.EmptyText = "该到期日无期权合约";
        _gridChain.SetRows(rows, r => [r.CallBidAsk, r.CallIv, r.CallDelta, r.Strike, r.PutDelta, r.PutIv, r.PutBidAsk, r.GammaVega], r => (0, r.IsAtm ? 1 : 0));

        var termItems = new List<MetricBarItem>();
        foreach (var t in d.GetArr("term_structure"))
            if (t.GetDouble("iv_pct") is double iv && t.GetDouble("dte") is double days)
                termItems.Add(new MetricBarItem($"{days:0}D", iv, $"{iv:F1}%"));
        _termBars.EmptyText = "暂无期限结构";
        _termBars.SetItems(termItems);
    }
}
