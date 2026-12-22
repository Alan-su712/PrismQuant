using System.Text.Json;
using System.Text.RegularExpressions;
using Avalonia;
using Avalonia.Controls;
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
    private int _dte = 30;
    private bool _isLight;
    private int _loadSeq;

    private readonly Dictionary<int, Button> _dteBtns = new();
    private readonly Dictionary<string, Button> _symBtns = new(StringComparer.OrdinalIgnoreCase);
    private readonly HashSet<string> _snapshotSymbols = new(StringComparer.OrdinalIgnoreCase);
    private readonly List<string> _recentCustomSymbols = [];
    private string _lastChipsSig = string.Empty;

    private readonly WrapPanel _symWrap = new() { Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center };
    private readonly TextBlock _txtSnapLabel = new() { Text = "OPRA 快照", FontSize = 11, Classes = { "muted" }, VerticalAlignment = VerticalAlignment.Center, Margin = new Thickness(0, 0, 6, 0) };

    // 内嵌搜索栏与零闪烁真高斯毛玻璃实时联想面板
    private readonly Border _searchWrap;
    private readonly TextBox _searchBox;
    private readonly Button _btnClearSearch;
    private readonly Border _searchDropCard;
    private readonly Image _dropBlurImg;
    private readonly Border _dropTint;
    private Avalonia.Media.Imaging.WriteableBitmap? _dropBlurBmp;
    private readonly TranslateTransform _dropTranslate = new(0, -6);
    private int _dropAnimGen;
    private readonly StackPanel _searchDropList = new() { Spacing = 2 };
    private readonly List<SearchSuggestion> _activeSuggestions = [];
    private readonly List<Border> _suggestionRows = [];
    private int _highlightIdx = -1;
    private bool _suppressTextChanged;

    private readonly TextBlock _txtHeader = new() { Text = "SPY 期权链 · OPRA 真实报价与 Greeks", FontSize = 13, FontWeight = FontWeight.SemiBold, VerticalAlignment = VerticalAlignment.Center };
    private readonly TextBlock _txtCacheAge = new() { Text = "", FontSize = 10.5, Classes = { "caption", "mono" }, VerticalAlignment = VerticalAlignment.Center };
    private readonly TextBlock _kSpot = MakeKpi();
    private readonly TextBlock _kAtmIv = MakeKpi();
    private readonly TextBlock _kVrp = MakeKpi();
    private readonly TextBlock _kSkew = MakeKpi();
    private readonly SkiaMarketGrid _gridChain = new() { HeaderHeight = 26, RowHeight = 25, EmptyText = "正在加载美股 OPRA 期权链与 Greeks…" };
    private readonly SkiaMetricBars _termBars = new() { PrimaryLegend = "期限结构 IV%", EmptyText = "等待期限结构…" };

    private static TextBlock MakeKpi() => new() { Text = "--", FontSize = 15.5, FontWeight = FontWeight.Bold, Classes = { "mono" } };

    public static string CacheKey(string symbol, int dte) => $"opt_chain_{symbol.Trim().ToUpperInvariant()}_{dte}";

    public OptionsChainPanel(WorkstationHost host)
    {
        _host = host;
        LoadRecentSymbols();

        // ─── 搜索框 + 清空按钮 + 查询按钮 ───────────────────────────────────
        _searchBox = new TextBox
        {
            Watermark = "搜代码/名称，如 TSLA、特斯拉",
            Classes = { "search-bare" },
            FontSize = 11.5,
            BorderThickness = new Thickness(0),
            Background = Brushes.Transparent,
            VerticalContentAlignment = VerticalAlignment.Center,
            VerticalAlignment = VerticalAlignment.Center,
            Padding = new Thickness(2, 0, 2, 0),
            MinHeight = 24,
        };
        _searchBox.GotFocus += (_, _) =>
        {
            if (_searchWrap != null) _searchWrap.BorderBrush = UiFactory.ResBrush("AccentBlueBrush", "#3B82F6");
            OpenSuggestions();
        };
        _searchBox.LostFocus += (_, _) =>
        {
            if (_searchWrap != null) _searchWrap.BorderBrush = UiFactory.ResBrush("BorderSubtleBrush", "#26FFFFFF");
        };
        _searchBox.TextChanged += (_, _) =>
        {
            if (_btnClearSearch != null)
                _btnClearSearch.IsVisible = !string.IsNullOrEmpty(_searchBox.Text);
            if (_suppressTextChanged) return;
            OpenSuggestions();
        };
        _searchBox.KeyDown += SearchBox_KeyDown;

        _btnClearSearch = new Button
        {
            Content = "×",
            Classes = { "icon-btn" },
            Width = 20,
            Height = 20,
            Padding = new Thickness(0),
            FontSize = 12,
            IsVisible = false,
            VerticalAlignment = VerticalAlignment.Center,
        };
        ToolTip.SetTip(_btnClearSearch, "清空输入");
        _btnClearSearch.Click += (_, _) =>
        {
            _suppressTextChanged = true;
            _searchBox.Text = string.Empty;
            _suppressTextChanged = false;
            _btnClearSearch.IsVisible = false;
            _searchBox.Focus();
            OpenSuggestions();
        };

        var btnSearchGo = new Button
        {
            Content = "查询",
            Classes = { "seg-active" },
            Padding = new Thickness(9, 2.5),
            FontSize = 10.5,
            VerticalAlignment = VerticalAlignment.Center,
            Margin = new Thickness(2, 0, 0, 0),
        };
        btnSearchGo.Click += async (_, _) => await SubmitSearchInputAsync();

        var searchInner = new Grid
        {
            ColumnDefinitions = new ColumnDefinitions("Auto,*,Auto,Auto"),
            ColumnSpacing = 4,
            Margin = new Thickness(7, 0, 3, 0),
            VerticalAlignment = VerticalAlignment.Center,
        };
        var searchIcon = UiFactory.MakeIcon("IconSearch", 13);
        searchIcon.VerticalAlignment = VerticalAlignment.Center;
        Grid.SetColumn(searchIcon, 0);
        Grid.SetColumn(_searchBox, 1);
        Grid.SetColumn(_btnClearSearch, 2);
        Grid.SetColumn(btnSearchGo, 3);
        searchInner.Children.Add(searchIcon);
        searchInner.Children.Add(_searchBox);
        searchInner.Children.Add(_btnClearSearch);
        searchInner.Children.Add(btnSearchGo);

        _searchWrap = new Border
        {
            Width = 258,
            Height = 30,
            CornerRadius = new CornerRadius(8),
            BorderThickness = new Thickness(1),
            VerticalAlignment = VerticalAlignment.Center,
            Child = searchInner,
        };
        _searchWrap.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceSubtleBrush"));
        _searchWrap.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));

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
            Padding = new Thickness(6, 5, 11, 5),
            Content = _searchDropList,
        };
        var dropLayerHost = new Grid { ClipToBounds = true };
        dropLayerHost.Children.Add(_dropBlurImg);
        dropLayerHost.Children.Add(_dropTint);
        dropLayerHost.Children.Add(dropScroll);

        var dropClip = new Border
        {
            CornerRadius = new CornerRadius(10),
            ClipToBounds = true,
            Child = dropLayerHost,
        };

        _searchDropCard = new Border
        {
            Width = 318,
            CornerRadius = new CornerRadius(10),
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
        var dteSp = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 4, VerticalAlignment = VerticalAlignment.Center };
        foreach (int d in new[] { 7, 30, 60, 90, 180 })
        {
            int cap = d;
            var b = new Button { Content = $"{d}D", Classes = { d == _dte ? "seg-active" : "seg" }, Padding = new Thickness(9, 3), FontSize = 11 };
            b.Click += async (_, _) =>
            {
                _dte = cap;
                foreach (var (k, btn) in _dteBtns) UiFactory.SetExclusiveClass(btn, "seg-active", "seg", k == _dte);
                await LoadAsync(_symbol);
            };
            _dteBtns[d] = b;
            dteSp.Children.Add(b);
        }
        var bRefresh = new Button { Content = "刷新", Classes = { "ghost" }, Padding = new Thickness(8, 3), FontSize = 11 };
        bRefresh.Click += async (_, _) => await LoadAsync(_symbol, forceNetwork: true);
        dteSp.Children.Add(bRefresh);

        _txtHeader.TextTrimming = TextTrimming.CharacterEllipsis;
        var titleRow = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), ColumnSpacing = 8, VerticalAlignment = VerticalAlignment.Center, ClipToBounds = true };
        Grid.SetColumn(_txtHeader, 0);
        Grid.SetColumn(_txtCacheAge, 1);
        titleRow.Children.Add(_txtHeader);
        titleRow.Children.Add(_txtCacheAge);

        var hdr = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), ColumnSpacing = 10, Margin = new Thickness(10, 6, 10, 4) };
        Grid.SetColumn(titleRow, 0); Grid.SetColumn(dteSp, 1);
        hdr.Children.Add(titleRow); hdr.Children.Add(dteSp);

        // ─── 搜索 + 动态快照/最近标的快切栏（自适应换行零遮挡） ─────────────
        var symBar = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*"), ColumnSpacing = 10, Margin = new Thickness(10, 0, 10, 6) };
        Grid.SetColumn(_searchWrap, 0);
        Grid.SetColumn(_symWrap, 1);
        symBar.Children.Add(_searchWrap);
        symBar.Children.Add(_symWrap);
        RebuildQuickChips();

        // ─── KPI 概览卡 ─────────────────────────────────────────────────────
        var kpis = new Grid { ColumnDefinitions = new ColumnDefinitions("*,8,*,8,*,8,*"), Margin = new Thickness(10, 0, 10, 8) };
        Border Card(string t, TextBlock v)
        {
            var sp = new StackPanel { Spacing = 2 };
            sp.Children.Add(new TextBlock { Text = t, FontSize = 10.5, Classes = { "muted" } });
            sp.Children.Add(v);
            return new Border { Classes = { "bento-pane" }, Padding = new Thickness(10, 6), Child = sp };
        }
        var c1 = Card("标的现价 Spot", _kSpot);
        var c2 = Card("ATM 隐含波动率", _kAtmIv);
        var c3 = Card("VRP (IV - RV20)", _kVrp);
        var c4 = Card("25Δ Put-Call Skew", _kSkew);
        Grid.SetColumn(c1, 0); Grid.SetColumn(c2, 2); Grid.SetColumn(c3, 4); Grid.SetColumn(c4, 6);
        kpis.Children.Add(c1); kpis.Children.Add(c2); kpis.Children.Add(c3); kpis.Children.Add(c4);

        // 比例权重列宽：确保宽窄窗口下 Put 买/卖 与 Gamma / Vega 均无重叠、数值完整呈现
        _gridChain.SetColumns(
            new("Call 买/卖", 0, 1.48f, kind: GridColKind.Numeric),
            new("Call IV", 0, 0.92f, kind: GridColKind.Numeric),
            new("Call Δ", 0, 0.78f, kind: GridColKind.Numeric),
            new("行权价 K", 0, 1.04f, kind: GridColKind.Badge, align: GridColAlign.Center),
            new("Put Δ", 0, 0.78f, kind: GridColKind.Numeric),
            new("Put IV", 0, 0.92f, kind: GridColKind.Numeric),
            new("Put 买/卖", 0, 1.48f, kind: GridColKind.Numeric),
            new("Gamma / Vega", 0, 1.78f, kind: GridColKind.Numeric));

        var body = new Grid { ColumnDefinitions = { UiFactory.ColStar(2.65, 340), UiFactory.ColFixed(8), UiFactory.ColStar(0.95, 150) }, Margin = new Thickness(10, 0, 10, 8) };
        var pChain = UiFactory.BentoPane("T 型期权报价链 (Call | Strike | Put · OPRA 实盘 Greeks)", null, _gridChain);
        var pTerm = UiFactory.BentoPane("波动率期限结构 (Term Structure)", null, _termBars);
        var spCol = UiFactory.BentoSplitCol();
        Grid.SetColumn(pChain, 0); Grid.SetColumn(spCol, 1); Grid.SetColumn(pTerm, 2);
        body.Children.Add(pChain); body.Children.Add(spCol); body.Children.Add(pTerm);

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

        Content = _root;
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
        if (!baseList.Contains(_symbol, StringComparer.OrdinalIgnoreCase) && !customList.Contains(_symbol, StringComparer.OrdinalIgnoreCase))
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
                FontSize = 10.5,
                Margin = new Thickness(0, 1, 4, 1),
            };
            string name = TradeView.LookupTradfiName(s);
            if (!string.IsNullOrEmpty(name))
                ToolTip.SetTip(sb, _snapshotSymbols.Contains(s) ? $"{s} · {name}（已采集本地 OPRA 快照）" : $"{s} · {name}");
            sb.Click += async (_, _) =>
            {
                CloseSuggestions();
                await LoadAsync(cap);
            };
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
                    FontSize = 10.5,
                    Margin = new Thickness(0, 1, 4, 1),
                };
                string name = TradeView.LookupTradfiName(s);
                ToolTip.SetTip(sb, string.IsNullOrEmpty(name) ? $"{s}（自定义查询标的）" : $"{s} · {name}（自定义查询标的）");
                sb.Click += async (_, _) =>
                {
                    CloseSuggestions();
                    await LoadAsync(cap);
                };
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
        if (top == null)
        {
            _searchDropCard.Opacity = open ? 1.0 : 0.0;
            _dropTranslate.Y = 0.0;
            _searchDropCard.IsVisible = open;
            return;
        }

        int gen = ++_dropAnimGen;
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
                ColumnSpacing = 8,
            };
            var symTxt = new TextBlock
            {
                Text = item.Symbol,
                FontSize = 11.5,
                FontWeight = FontWeight.SemiBold,
                Classes = { "mono" },
                VerticalAlignment = VerticalAlignment.Center,
            };
            var nameTxt = new TextBlock
            {
                Text = string.IsNullOrEmpty(item.Name) ? LocaleService.T("美股 / ETF 标的", "US Equity / ETF") : item.Name,
                FontSize = 11,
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
                CornerRadius = new CornerRadius(6),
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
            _gridChain.EmptyText = LocaleService.T("OPRA 期权链仅支持美股 / ETF 标的，请输入如 SPY、TSLA、NVDA、COIN 等美股代码。", "OPRA options chain supports US equities/ETFs only (e.g. SPY, TSLA, NVDA, COIN).");
            _gridChain.SetRows(Array.Empty<OptRow>(), _ => []);
            return;
        }

        if (!UsTickerRegex.IsMatch(raw))
        {
            CloseSuggestions();
            _gridChain.EmptyText = LocaleService.T($"未找到匹配标的「{raw}」，请输入 1~7 位美股代码（如 TSLA、PLTR、BRK.B）。", $"No matching symbol for '{raw}'. Enter a US ticker (e.g. TSLA, PLTR, BRK.B).");
            _gridChain.SetRows(Array.Empty<OptRow>(), _ => []);
            return;
        }

        await SelectSuggestionAsync(raw);
    }

    private async Task SelectSuggestionAsync(string symbol)
    {
        CloseSuggestions();
        _suppressTextChanged = true;
        _searchBox.Text = symbol.ToUpperInvariant();
        _suppressTextChanged = false;
        _btnClearSearch.IsVisible = true;
        RememberSymbol(symbol);
        await LoadAsync(symbol);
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

    public async Task LoadAsync(string symbol, bool forceNetwork = false)
    {
        int seq = ++_loadSeq;
        if (!string.IsNullOrWhiteSpace(symbol)) _symbol = symbol.Trim().ToUpperInvariant();
        RebuildQuickChips();

        string ck = CacheKey(_symbol, _dte);
        bool hadCache = false;
        if (!forceNetwork && DesktopCacheService.TryGet(ck, out var cached, out var savedUtc))
        {
            hadCache = true;
            RenderPayload(cached, DesktopCacheService.FormatAgeBadge(savedUtc));
        }
        else
        {
            _gridChain.EmptyText = $"正在读取 {_symbol} ({_dte}D) OPRA 期权链…";
            _gridChain.InvalidateVisual();
        }

        var res = await _host.Api.GetAsync($"/api/options/chain?symbol={Uri.EscapeDataString(_symbol)}&dte={_dte}", suppressAuthEvent: true, timeoutSec: 20);
        if (seq != _loadSeq) return; // 丢弃快速切换时的过期响应

        if (!res.Ok)
        {
            if (!hadCache)
            {
                _gridChain.EmptyText = $"加载 {_symbol} 期权链失败：{res.Error}";
                _gridChain.SetRows(Array.Empty<OptRow>(), _ => []);
            }
            return;
        }
        if (res.Data.ValueKind == JsonValueKind.Object)
        {
            ApplySymbolSnapshotList(res.Data);
            if (res.Data.GetBool("available"))
            {
                DesktopCacheService.Set(ck, res.Data);
                RememberSymbol(_symbol);
            }
            RenderPayload(res.Data, "实时");
        }
    }

    private void RenderPayload(JsonElement d, string freshness)
    {
        ApplySymbolSnapshotList(d);
        bool avail = d.GetBool("available");
        string sym = d.GetStrOr("symbol", _symbol);
        _txtCacheAge.Text = $"· {freshness}";

        if (!avail)
        {
            string reason = d.GetStrOr("reason", $"暂未采集到 {sym} 的真实 OPRA 期权链快照，可在左上角搜索框输入其他美股代码或点击上方快切标的。");
            _txtHeader.Text = $"{sym} 期权链 · 等待 OPRA 快照";
            _kSpot.Text = d.GetDouble("spot") is double sp && sp > 0 ? $"${sp:N2}" : "--";
            _kAtmIv.Text = "--";
            _kVrp.Text = "--";
            _kSkew.Text = "--";
            _gridChain.EmptyText = reason;
            _gridChain.SetRows(Array.Empty<OptRow>(), _ => []);
            _termBars.SetItems([]);
            return;
        }

        int dteActual = (int)d.GetNum("dte", _dte);
        _txtHeader.Text = $"{sym} 期权链 · 到期 {d.GetStr("expiry")} ({dteActual}D) · {d.GetStrOr("pricing_model", "OPRA")}";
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
            rows.Add(new(
                $"{c.GetNum("call_bid"):F2}/{c.GetNum("call_ask"):F2}",
                $"{c.GetNum("call_iv_pct"):F1}%",
                $"{c.GetNum("call_delta"):F2}",
                atm ? $"★ {c.GetNum("strike"):0.##}" : $"{c.GetNum("strike"):0.##}",
                $"{c.GetNum("put_delta"):F2}",
                $"{c.GetNum("put_iv_pct"):F1}%",
                $"{c.GetNum("put_bid"):F2}/{c.GetNum("put_ask"):F2}",
                $"{c.GetNum("gamma"):F4} / {c.GetNum("vega"):F2}",
                atm));
        }
        _gridChain.EmptyText = "该到期日无期权合约";
        _gridChain.SetRows(rows, r => [r.CallBidAsk, r.CallIv, r.CallDelta, r.Strike, r.PutDelta, r.PutIv, r.PutBidAsk, r.GammaVega], r => (0, r.IsAtm ? 1 : 0));

        var termItems = d.GetArr("term_structure").Select(t =>
        {
            double iv = t.GetNum("iv_pct", 0);
            return new MetricBarItem($"{t.GetNum("dte"):0}D", iv, $"{iv:F1}%");
        }).ToList();
        _termBars.SetItems(termItems);
    }
}
