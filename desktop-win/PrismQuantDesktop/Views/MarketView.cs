using System.Text.Json;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Input;
using Avalonia.Layout;
using Avalonia.Media;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Views;

/// <summary>
/// 市场总览与行业热力分析工作台（MarketView v8.2 · 美股/加密双市场全量联动）：
/// - 顶栏美股/加密双市场一键切换 + 6 大核心指数/宏观/龙头实时卡片带（含 TLT/GLD 日线兜底永不显示 --）
/// - 120fps 纯 Skia 12 大板块交互热力图（美股 12 GICS 板块 / 加密 12 主流永续赛道，点击直跳 K 线）
/// - 行业/资产表现排行表 + 涨跌贡献双向瀑布 + 指数/龙头日线走势（修正 klines.candles 解包）+ H19 基本面 / Alpha-X 信号雷达
/// </summary>
public sealed class MarketView : UserControl, IWorkstationView, IDisposable
{
    private static readonly (string Sym, string Name, string Hint)[] DefaultUsSectors =
    [
        ("XLK", "信息技术", "AAPL / NVDA / MSFT"),
        ("SMH", "半导体", "NVDA / TSM / AVGO"),
        ("XLF", "金融", "JPM / V / MA"),
        ("XLV", "医疗保健", "LLY / UNH / JNJ"),
        ("XLY", "可选消费", "AMZN / TSLA / HD"),
        ("XLC", "通信服务", "META / GOOGL / NFLX"),
        ("XLI", "工业", "GE / CAT / UBER"),
        ("XLE", "能源", "XOM / CVX / COP"),
        ("XLP", "必选消费", "WMT / COST / PG"),
        ("XLU", "公用事业", "NEE / SO / CEG"),
        ("XLB", "原材料", "LIN / SHW / FCX"),
        ("XLRE", "房地产", "PLD / AMT / EQIX"),
    ];

    private static readonly (string Sym, string Name, string Sector)[] DefaultCryptoAssets =
    [
        ("BTCUSDT", "比特币 BTC", "公链龙头"),
        ("ETHUSDT", "以太坊 ETH", "智能合约"),
        ("SOLUSDT", "Solana", "高速公链"),
        ("BNBUSDT", "BNB", "平台生态"),
        ("XRPUSDT", "Ripple", "跨境支付"),
        ("DOGEUSDT", "Dogecoin", "Meme 龙头"),
        ("AVAXUSDT", "Avalanche", "子网公链"),
        ("LINKUSDT", "Chainlink", "预言机"),
        ("ADAUSDT", "Cardano", "PoS 公链"),
        ("SUIUSDT", "Sui", "Move 公链"),
        ("ARBUSDT", "Arbitrum", "Layer 2"),
        ("OPUSDT", "Optimism", "Layer 2"),
    ];

    private static readonly (string Sym, string Name, string Hint)[] Benchmarks =
    [
        ("QQQ", "纳斯达克 100", "大型成长"), ("SPY", "标普 500", "大盘股"),
        ("DIA", "道琼斯工业", "蓝筹股"), ("IWM", "罗素 2000", "小盘股"),
        ("GLD", "黄金", "贵金属"), ("TLT", "长期美债", "利率债"),
    ];

    private sealed record SectorRow(string Symbol, string Name, double Price, double? ChangePct, string Hint, string Market);
    private sealed record RadarRow(string Symbol, string Market);

    private readonly WorkstationHost _host;
    private bool _isCryptoMode;
    private bool _sortByChange = true;
    private string _activeIdxSym = "SPY";
    private string Market => _isCryptoMode ? "crypto" : "tradfi";
    private readonly MarketChannelPicker _feedPicker;
    private readonly List<double> _daily = [];
    private QuoteBatch _quotes = new([], false, false);
    private JsonElement _strategy;
    private int _quoteVersion, _curveVersion;
    private bool _refreshing, _showSignals;
    private readonly TextBlock _relativeTitle = new() { FontSize = UiScale.Caption, FontWeight = FontWeight.Medium };
    private readonly TextBlock _coverage = new() { VerticalAlignment = VerticalAlignment.Center, FontSize = UiScale.Body, Classes = { "caption" } };

    private readonly WorkspaceTabs _markets;
    private readonly Button _btnMktUs;
    private readonly Button _btnMktCr;
    private readonly (Border Card, TextBlock Title, TextBlock Px, TextBlock Chg, TextBlock Sub)[] _topCards = new (Border, TextBlock, TextBlock, TextBlock, TextBlock)[6];
    private string[] _topCardSyms = Benchmarks.Select(b => b.Sym).ToArray();

    private readonly TextBlock _hmTitle = new() { FontSize = UiScale.Caption, FontWeight = FontWeight.Medium, VerticalAlignment = VerticalAlignment.Center };
    private readonly Grid _breadthBar = new() { Width = 110, Height = 5, ClipToBounds = true, VerticalAlignment = VerticalAlignment.Center };
    private readonly TextBlock _txtBreadth = new() { Text = "涨 -- / 跌 --", FontSize = UiScale.Caption, Classes = { "mono", "muted" }, VerticalAlignment = VerticalAlignment.Center };
    private readonly TextBlock _txtSectorSummary = new() { TextTrimming = TextTrimming.CharacterEllipsis, VerticalAlignment = VerticalAlignment.Center, FontSize = UiScale.Caption, Classes = { "muted" } };
    private readonly Button _btnSortToggle;
    private readonly SkiaMarketHeatmap _heatmap = new() { Columns = 4, CompactMode = false };
    private readonly SkiaMarketGrid _gridSectors = new() { HeaderHeight = 26, RowHeight = 25, EmptyText = "正在加载板块排行…" };
    private readonly SkiaMetricBars _barsContrib = new() { Bidirectional = true, EmptyText = "等待基准和同源涨跌幅" };

    private readonly StackPanel _idxSeg = new() { Orientation = Orientation.Horizontal, Spacing = UiScale.Unit };
    private readonly Dictionary<string, Button> _idxChartBtns = new(StringComparer.OrdinalIgnoreCase);
    private readonly LineChartControl _idxChart = new() { EmptyText = "正在加载指数走势…" };
    private readonly TextBlock _radarTitle = new() { FontSize = UiScale.Caption, FontWeight = FontWeight.Medium, VerticalAlignment = VerticalAlignment.Center };
    private readonly Button _signalToggle = new() { Classes = { "ghost" }, Padding = new Thickness(8, 2), FontSize = UiScale.Caption };
    private readonly SkiaMarketGrid _gridRadar = new() { HeaderHeight = 26, RowHeight = 26, EmptyText = "暂无雷达数据" };

    public MarketView(WorkstationHost host)
    {
        _host = host;
        _feedPicker = new MarketChannelPicker(host, Market);
        _host.ChannelChanged += OnSourceChanged;
        _signalToggle.Click += (_, _) =>
        {
            _showSignals = !_showSignals;
            RenderRadarTable();
            MotionEngine.PlayTabCrossFade(_gridRadar, 0);
        };

        // ─── 0. 顶栏市场切换胶囊 ────────────────────────────────────
        _markets = WorkspaceTabs.Markets(_isCryptoMode, SwitchMarketMode, out _btnMktUs, out _btnMktCr);

        var topHdrLeft = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Gap, VerticalAlignment = VerticalAlignment.Center };
        topHdrLeft.Children.Add(_markets);
        topHdrLeft.Children.Add(_feedPicker);
        topHdrLeft.Children.Add(new Border { CornerRadius = UiScale.Small, ClipToBounds = true, Child = _breadthBar });
        topHdrLeft.Children.Add(_txtBreadth);

        var topHdrRight = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Unit, VerticalAlignment = VerticalAlignment.Center };
        _btnSortToggle = new Button { Content = "按板块排列", Classes = { "ghost" }, Padding = new Thickness(10, 4), FontSize = UiScale.Caption };
        _btnSortToggle.Click += (_, _) =>
        {
            _sortByChange = !_sortByChange;
            _btnSortToggle.Content = _sortByChange ? "按板块排列" : "按涨跌幅排列";
            RenderActiveMarket();
        };
        var btnRefresh = new Button { Content = "刷新行情", Classes = { "primary" }, Padding = new Thickness(11, 4), FontSize = UiScale.Caption };
        btnRefresh.Click += (_, _) => _ = RefreshAsync(false);
        topHdrRight.Children.Add(_btnSortToggle);
        topHdrRight.Children.Add(btnRefresh);

        var topBarGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*,Auto"), ColumnSpacing = UiScale.Inset };
        Grid.SetColumn(_txtSectorSummary, 1);
        Grid.SetColumn(topHdrRight, 2);
        topBarGrid.Children.Add(topHdrLeft);
        topBarGrid.Children.Add(_txtSectorSummary);
        topBarGrid.Children.Add(topHdrRight);
        var topBar = UiFactory.CommandBar(topBarGrid);

        // 指数整行共用背景，保留每个标的的独立点击与提示。
        for (int i = 0; i < _topCards.Length; i++)
        {
            int capIdx = i;
            var card = MakeIndexCard(capIdx, out var tTitle, out var tPx, out var tChg, out var tSub);
            _topCards[i] = (card, tTitle, tPx, tChg, tSub);
        }

        // ─── 2. 左侧主区：12 板块交互热力图 + 排行表 + 涨跌贡献瀑布 ──
        _heatmap.TileClicked += sym => _host.OpenSymbolInTrade(Market, sym);
        var edit = new Button { Content = "自定义", Classes = { "ghost" }, Height = UiScale.DenseRow };
        var tools = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Gap, Children = { _coverage, edit } };
        edit.Click += (_, _) => EditHeatmap();
        var hmPane = MakeCustomHeaderPane(_hmTitle, tools, new Grid { Children = { _heatmap, _editor } });
        LoadHeatmap();

        _gridSectors.SetColumns(
            new("板块 / 资产", 0, 1.1f),
            new("代码", 0, .77f, GridColKind.Symbol),
            new("最新价", 0, 1.05f, GridColKind.Numeric),
            new("涨跌幅", 0, .95f, GridColKind.Pnl));
        _gridSectors.RowDoubleClicked += o => { if (o is SectorRow r) _host.OpenSymbolInTrade(r.Market, r.Symbol); };
        AttachMarketWatchMenu(_gridSectors, () => _gridSectors.SelectedData is SectorRow sr ? (sr.Symbol, sr.Market) : (null, _isCryptoMode ? "crypto" : "tradfi"));

        var secBottomGrid = new Grid
        {
            ColumnDefinitions = { UiFactory.ColStar(1.08, 220), UiFactory.ColFixed(8), UiFactory.ColStar(0.92, 200) },
        };
        var pSecTbl = UiFactory.BentoPane("市场表现", new TextBlock { Text = "双击打开图表", FontSize = UiScale.Caption, Classes = { "caption" } }, _gridSectors);
        var pSecBar = MakeCustomHeaderPane(_relativeTitle, null, _barsContrib);
        ToolTip.SetTip(_relativeTitle, "与基准涨幅之差，取绝对差最大的六项");
        Grid.SetColumn(pSecTbl, 0);
        var spBot = UiFactory.BentoSplitCol(); Grid.SetColumn(spBot, 1);
        Grid.SetColumn(pSecBar, 2);
        secBottomGrid.Children.Add(pSecTbl);
        secBottomGrid.Children.Add(spBot);
        secBottomGrid.Children.Add(pSecBar);

        var leftGrid = new Grid
        {
            RowDefinitions = { UiFactory.RowStar(1.24, 240), UiFactory.RowFixed(8), UiFactory.RowStar(0.96, 175) },
        };
        Grid.SetRow(hmPane, 0);
        var spLeftH = UiFactory.BentoSplitRow(); Grid.SetRow(spLeftH, 1);
        Grid.SetRow(secBottomGrid, 2);
        leftGrid.Children.Add(hmPane);
        leftGrid.Children.Add(spLeftH);
        leftGrid.Children.Add(secBottomGrid);

        // ─── 3. 右侧分析栏：核心指数/龙头走势 + H19 / Alpha-X 雷达 ───
        RebuildIdxCurveButtons();
        var pIdxChart = UiFactory.BentoPane("基准日线", _idxSeg, _idxChart);

        _gridRadar.SetColumns(
            new("区间", 76, kind: GridColKind.Numeric, align: GridColAlign.Right),
            new("起始", 0, 1, GridColKind.Numeric),
            new("最低", 0, 1, GridColKind.Numeric),
            new("最高", 0, 1, GridColKind.Numeric),
            new("涨跌", 0, .95f, GridColKind.Pnl),
            new("最大回撤", 0, 1.08f, GridColKind.Pnl));
        _gridRadar.RowDoubleClicked += o => { if (o is RadarRow r) _host.OpenSymbolInTrade(r.Market, r.Symbol); };
        var radarMenu = new ContextMenu();
        radarMenu.Opening += (_, _) =>
        {
            radarMenu.Items.Clear();
            if (_gridRadar.SelectedData is not RadarRow rr) return;
            bool inWatch = WatchlistService.Contains(rr.Market, rr.Symbol);
            bool pinned = WatchlistService.IsPinned(rr.Market, rr.Symbol);
            var miPin = new MenuItem { Header = pinned ? $"取消置顶 {rr.Symbol}" : $"固定 {rr.Symbol} 到自选顶部" };
            miPin.Click += (_, _) =>
            {
                bool nowPin = WatchlistService.TogglePin(rr.Market, rr.Symbol);
                _host.Toast(nowPin ? $"已固定 {rr.Symbol} 到自选栏顶部" : $"已取消 {rr.Symbol} 置顶", "ok");
            };
            var miAdd = new MenuItem { Header = inWatch ? $"移出自选栏 ({rr.Symbol})" : $"加入自选栏 ({rr.Symbol})" };
            miAdd.Click += (_, _) =>
            {
                if (inWatch) { WatchlistService.Remove(rr.Market, rr.Symbol); _host.Toast($"已移出自选：{rr.Symbol}", "info"); }
                else { WatchlistService.AddOrPin(rr.Market, rr.Symbol, pin: false); _host.Toast($"已加入自选：{rr.Symbol}", "ok"); }
            };
            var miOpen = new MenuItem { Header = $"打开 {rr.Symbol} K 线图表" };
            miOpen.Click += (_, _) => _host.OpenSymbolInTrade(rr.Market, rr.Symbol);
            radarMenu.Items.Add(miPin);
            radarMenu.Items.Add(miAdd);
            radarMenu.Items.Add(new Separator());
            radarMenu.Items.Add(miOpen);
        };
        _gridRadar.ContextMenu = radarMenu;
        _gridRadar.PointerReleased += (_, e) =>
        {
            if (e.InitialPressMouseButton == MouseButton.Right)
            {
                radarMenu.Open(_gridRadar);
                e.Handled = true;
            }
        };
        var pRadar = MakeCustomHeaderPane(_radarTitle, _signalToggle, _gridRadar);

        var rightGrid = new Grid
        {
            RowDefinitions = { UiFactory.RowStar(1.12, 185), UiFactory.RowFixed(8), UiFactory.RowStar(1.08, 210) },
        };
        Grid.SetRow(pIdxChart, 0);
        var spRightH = UiFactory.BentoSplitRow(); Grid.SetRow(spRightH, 1);
        Grid.SetRow(pRadar, 2);
        rightGrid.Children.Add(pIdxChart);
        rightGrid.Children.Add(spRightH);
        rightGrid.Children.Add(pRadar);

        var mainGrid = new Grid
        {
            ColumnDefinitions = { UiFactory.ColStar(1.29, 460), UiFactory.ColFixed(8), UiFactory.ColStar(1, 405) },
        };
        Grid.SetColumn(leftGrid, 0);
        var spMain = UiFactory.BentoSplitCol(); Grid.SetColumn(spMain, 1);
        Grid.SetColumn(rightGrid, 2);
        mainGrid.Children.Add(leftGrid);
        mainGrid.Children.Add(spMain);
        mainGrid.Children.Add(rightGrid);

        var bodyDock = UiFactory.MonitorLayout(mainGrid, _topCards.Select(c => c.Card).ToArray());
        bodyDock.Margin = new Thickness(0, UiScale.Gap, 0, 0);

        var root = new DockPanel();
        DockPanel.SetDock(topBar, Dock.Top);
        root.Children.Add(topBar);
        root.Children.Add(bodyDock);
        Content = root;

        ApplyModeVisuals();
        RenderActiveMarket();
    }

    private void AttachMarketWatchMenu(Control target, Func<(string? Sym, string Market)> pick)
    {
        var menu = new ContextMenu();
        menu.Opening += (_, _) =>
        {
            menu.Items.Clear();
            var (sym, mkt) = pick();
            if (string.IsNullOrWhiteSpace(sym)) return;
            bool inWatch = WatchlistService.Contains(mkt, sym);
            bool pinned = WatchlistService.IsPinned(mkt, sym);
            var miPin = new MenuItem { Header = pinned ? $"取消置顶 {sym}" : $"固定 {sym} 到自选顶部" };
            miPin.Click += (_, _) =>
            {
                bool nowPin = WatchlistService.TogglePin(mkt, sym);
                _host.Toast(nowPin ? $"已固定 {sym} 到自选栏顶部" : $"已取消 {sym} 置顶", "ok");
            };
            var miAdd = new MenuItem { Header = inWatch ? $"移出自选栏 ({sym})" : $"加入自选栏 ({sym})" };
            miAdd.Click += (_, _) =>
            {
                if (inWatch) { WatchlistService.Remove(mkt, sym); _host.Toast($"已移出自选：{sym}", "info"); }
                else { WatchlistService.AddOrPin(mkt, sym, pin: false); _host.Toast($"已加入自选：{sym}", "ok"); }
            };
            var miOpen = new MenuItem { Header = $"打开 {sym} K 线图表" };
            miOpen.Click += (_, _) => _host.OpenSymbolInTrade(mkt, sym);
            menu.Items.Add(miPin);
            menu.Items.Add(miAdd);
            menu.Items.Add(new Separator());
            menu.Items.Add(miOpen);
        };
        target.ContextMenu = menu;
        target.PointerReleased += (_, e) =>
        {
            if (e.InitialPressMouseButton == MouseButton.Right)
            {
                menu.Open(target);
                e.Handled = true;
            }
        };
    }

    private void UpdateBreadthBar(int up, int down, int flat)
    {
        _txtBreadth.Text = up + down + flat > 0 ? $"涨 {up}   平 {flat}   跌 {down}" : "暂无可比行情";
        _breadthBar.IsVisible = up + down + flat > 0;
        _breadthBar.ColumnDefinitions.Clear();
        _breadthBar.Children.Clear();
        foreach (var (count, key) in new[] { (up, "GainBrush"), (flat, "BorderHoverBrush"), (down, "LossBrush") })
        {
            var part = new Border { Background = UiFactory.ResBrush(key) };
            Grid.SetColumn(part, _breadthBar.ColumnDefinitions.Count);
            _breadthBar.ColumnDefinitions.Add(new ColumnDefinition(count, GridUnitType.Star));
            _breadthBar.Children.Add(part);
        }
    }

    private static Border MakeCustomHeaderPane(TextBlock titleTb, Control? rightCtrl, Control body)
    {
        var g = new Grid { RowDefinitions = new RowDefinitions("34,*") };
        var hg = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), VerticalAlignment = VerticalAlignment.Center };
        titleTb.TextTrimming = TextTrimming.CharacterEllipsis;
        Grid.SetColumn(titleTb, 0);
        hg.Children.Add(titleTb);
        if (rightCtrl != null)
        {
            rightCtrl.VerticalAlignment = VerticalAlignment.Center;
            Grid.SetColumn(rightCtrl, 1);
            hg.Children.Add(rightCtrl);
        }
        var hdr = new Border { Classes = { "pane-header" }, Child = hg };
        Grid.SetRow(hdr, 0); Grid.SetRow(body, 1);
        g.Children.Add(hdr); g.Children.Add(body);
        return new Border { Classes = { "bento-pane" }, Child = g };
    }

    private Border MakeIndexCard(int slotIdx, out TextBlock titleTxt, out TextBlock pxTxt, out TextBlock chgTxt, out TextBlock subTxt)
    {
        var head = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
        titleTxt = new TextBlock { TextTrimming = TextTrimming.CharacterEllipsis, FontSize = UiScale.Caption, FontWeight = FontWeight.SemiBold };
        chgTxt = new TextBlock { Text = "--", FontSize = UiScale.Caption, FontWeight = FontWeight.SemiBold, Classes = { "mono", "muted" } };
        Grid.SetColumn(titleTxt, 0); Grid.SetColumn(chgTxt, 1);
        head.Children.Add(titleTxt); head.Children.Add(chgTxt);

        pxTxt = new TextBlock { Text = "--", FontSize = UiScale.Heading, FontWeight = FontWeight.Bold, Classes = { "mono" }, Margin = new Thickness(0, 3, 0, 2) };
        subTxt = new TextBlock { Text = "--", FontSize = UiScale.Micro, Classes = { "caption" }, TextTrimming = TextTrimming.CharacterEllipsis };

        var sp = new StackPanel();
        sp.Children.Add(head); sp.Children.Add(pxTxt); sp.Children.Add(subTxt);

        var btn = new Button
        {
            Content = sp,
            Background = Brushes.Transparent,
            BorderThickness = new Thickness(0),
            Padding = UiScale.TabPadding,
            HorizontalAlignment = HorizontalAlignment.Stretch,
            HorizontalContentAlignment = HorizontalAlignment.Stretch,
            Cursor = new Avalonia.Input.Cursor(Avalonia.Input.StandardCursorType.Hand),
        };
        btn.Click += (_, _) =>
        {
            string sym = _topCardSyms[slotIdx];
            string mkt = sym.EndsWith("USDT", StringComparison.OrdinalIgnoreCase) ? "crypto" : "tradfi";
            _host.OpenSymbolInTrade(mkt, sym);
        };
        return new Border { Child = btn };
    }

    private void RebuildIdxCurveButtons()
    {
        _idxSeg.Children.Clear();
        _idxChartBtns.Clear();
        var syms = _isCryptoMode ? new[] { "BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT" } : new[] { "SPY", "QQQ", "IWM", "TLT" };
        if (!syms.Contains(_activeIdxSym, StringComparer.OrdinalIgnoreCase)) _activeIdxSym = syms[0];
        foreach (var sym in syms)
        {
            string lbl = sym.Replace("USDT", "");
            var b = new Button { Content = lbl, Classes = { string.Equals(sym, _activeIdxSym, StringComparison.OrdinalIgnoreCase) ? "seg-active" : "seg" }, Padding = new Thickness(7, 2) };
            string cap = sym;
            b.Click += (_, _) => _ = LoadIndexCurveAsync(cap);
            _idxChartBtns[sym] = b;
            _idxSeg.Children.Add(b);
        }
    }

    private sealed record MapOptions(string[] Symbols, int Columns);
    private string MapFile => $"heatmap-{Market}.json";
    private (string Sym, string Name, string Hint)[] Defaults => _isCryptoMode ? DefaultCryptoAssets : DefaultUsSectors;
    private (string Sym, string Name, string Hint)[] _groups = [];
    private bool _customMap;
    private readonly ScrollViewer _editor = new() { IsVisible = false, Padding = UiScale.PanelPadding };

    private string[] ParseSymbols(string text)
    {
        var symbols = text.ToUpperInvariant().Split([',', '，', ' ', '、', '\n', '\r', '\t'], StringSplitOptions.RemoveEmptyEntries)
            .Select(x => _isCryptoMode && !x.EndsWith("USDT") ? x + "USDT" : x).Distinct().ToArray();
        return symbols.Length is > 0 and <= 12 && symbols.All(x => x.Length <= 20 &&
            (_isCryptoMode ? x.Length > 4 && x.All(char.IsAsciiLetterOrDigit) :
                char.IsAsciiLetter(x[0]) && x.All(c => char.IsAsciiLetterOrDigit(c) || c is '.' or '-'))) ? symbols : [];
    }

    private void LoadHeatmap()
    {
        _editor.IsVisible = false;
        _heatmap.IsVisible = true;
        var map = DesktopPaths.ReadJson<MapOptions>(MapFile);
        string[] symbols = map?.Symbols is { Length: > 0 } ? ParseSymbols(string.Join(" ", map.Symbols)) : [];
        _customMap = symbols.Length > 0 && !symbols.SequenceEqual(Defaults.Select(x => x.Sym));
        _groups = !_customMap ? Defaults : symbols.Select(code =>
            Defaults.FirstOrDefault(x => x.Item1 == code, (code, _isCryptoMode ? code[..^4] : code, "自选"))).ToArray();
        _heatmap.Columns = Math.Min(_groups.Length, map?.Columns is >= 2 and <= 4 ? map.Columns : 4);
    }

    private void EditHeatmap()
    {
        if (_editor.IsVisible) { LoadHeatmap(); return; }
        var symbols = UiFactory.MakeInput("输入标的代码", mono: true);
        symbols.Height = UiScale.Control;
        symbols.IsVisible = false;
        var batch = new Button { Content = "批量编辑", Classes = { "ghost" } };
        var selected = new Avalonia.Controls.Primitives.UniformGrid { Columns = Math.Max(2, _heatmap.Columns) };
        var suggestions = new WrapPanel();
        var countText = new TextBlock { TextWrapping = TextWrapping.Wrap, VerticalAlignment = VerticalAlignment.Center, FontWeight = FontWeight.SemiBold };
        void Preview()
        {
            var codes = ParseSymbols(symbols.Text ?? "");
            countText.Text = codes.Length == 0 && !string.IsNullOrWhiteSpace(symbols.Text)
                ? "代码格式有误或超过 12 项" : $"已选  {codes.Length} / 12";
            selected.Children.Clear();
            suggestions.Children.Clear();
            void Chip(string code, bool chosen)
            {
                var chip = new Button { Content = $"+  {code}",
                    Margin = UiScale.Tight, Classes = { chosen ? "workspace-tab" : "ghost" } };
                if (chosen) chip.Classes.Add("current");
                ToolTip.SetTip(chip, (chosen ? "移除 " : "添加 ") + code);
                chip.Click += (_, _) =>
                {
                    symbols.Text = string.Join("  ", chosen ? codes.Where(x => x != code) : codes.Append(code));
                    symbols.CaretIndex = symbols.Text.Length;
                };
                if (chosen)
                {
                    var name = Defaults.FirstOrDefault(x => x.Sym == code).Name;
                    var line = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), ColumnSpacing = UiScale.Unit };
                    line.Children.Add(new TextBlock { Text = _isCryptoMode || string.IsNullOrEmpty(name) ? code : $"{code}   {name}",
                        TextWrapping = TextWrapping.Wrap, FontSize = UiScale.Caption });
                    var remove = new TextBlock { Text = "×" };
                    Grid.SetColumn(remove, 1);
                    line.Children.Add(remove);
                    chip.HorizontalAlignment = chip.HorizontalContentAlignment = HorizontalAlignment.Stretch;
                    chip.Content = line;
                    selected.Children.Add(chip);
                }
                else suggestions.Children.Add(chip);
            }
            foreach (var code in codes) Chip(code, true);
            if (codes.Length < 12 && (codes.Length > 0 || string.IsNullOrWhiteSpace(symbols.Text)))
                foreach (var code in Defaults.Select(x => x.Sym).Except(codes)) Chip(code, false);
            suggestions.IsVisible = suggestions.Children.Count > 0;
        }
        symbols.TextChanged += (_, _) => Preview();
        symbols.Text = string.Join("  ", _groups.Select(x => x.Sym));
        Preview();
        var columns = UiFactory.MakeCombo([("两列", "2"), ("三列", "3"), ("四列", "4")], UiScale.BrandIcon, Math.Max(0, _heatmap.Columns - 2));
        columns.SelectionChanged += (_, _) => selected.Columns = columns.SelectedIndex + 2;
        var hint = new TextBlock { Classes = { "muted" }, TextWrapping = TextWrapping.Wrap,
            Text = "最多 12 个代码，用空格或逗号分隔。" + (_isCryptoMode ? "币种自动补全 USDT。" : "支持股票和交易所交易基金。") };
        hint.IsVisible = false;
        batch.Click += (_, _) =>
        {
            symbols.IsVisible = hint.IsVisible = !symbols.IsVisible;
            batch.Content = symbols.IsVisible ? "收起编辑" : "批量编辑";
            if (symbols.IsVisible) { symbols.Focus(); symbols.CaretIndex = symbols.Text?.Length ?? 0; }
        };
        var save = new Button { Content = "应用", Classes = { "primary" } };
        var reset = new Button { Content = "恢复默认", Classes = { "ghost" } };
        var cancel = new Button { Content = "取消", Classes = { "ghost" } };
        reset.Click += (_, _) => { symbols.Text = string.Join("  ", Defaults.Select(x => x.Sym)); columns.SelectedIndex = 2; };
        cancel.Click += (_, _) => LoadHeatmap();
        save.Click += (_, _) =>
        {
            var codes = ParseSymbols(symbols.Text ?? "");
            if (codes.Length == 0) { hint.IsVisible = symbols.IsVisible = true; hint.Text = "请填写 1 至 12 个有效代码，检查分隔符和市场。"; return; }
            int count = columns.SelectedIndex + 2;
            DesktopPaths.WriteJsonAtomic(MapFile, new MapOptions(codes, count));
            var saved = DesktopPaths.ReadJson<MapOptions>(MapFile);
            if (saved?.Columns != count || saved.Symbols?.SequenceEqual(codes) != true) { hint.IsVisible = true; hint.Text = "保存失败，请检查本机配置目录。"; return; }
            LoadHeatmap();
            ApplyModeVisuals();
            OnSourceChanged(Market);
        };
        var options = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto,Auto,Auto,Auto,Auto"), ColumnSpacing = UiScale.Unit };
        foreach (var option in new Control[] { countText, columns, batch, reset, cancel, save })
        {
            Grid.SetColumn(option, options.Children.Count);
            options.Children.Add(option);
        }
        _editor.Content = new StackPanel { Spacing = UiScale.Gap, Children =
        {
            options, symbols, hint, selected, suggestions
        } };
        _heatmap.IsVisible = false;
        _editor.IsVisible = true;
        _editor.Offset = default;
        batch.Focus();
    }

    private void SwitchMarketMode(bool crypto)
    {
        if (_isCryptoMode == crypto) return;
        _isCryptoMode = crypto;
        LoadHeatmap();
        ApplyModeVisuals();
        RebuildIdxCurveButtons();
        OnSourceChanged(Market);
        MotionEngine.PlayTabCrossFade(_heatmap, 0);
    }

    private void ApplyModeVisuals()
    {
        _markets.Select(_isCryptoMode ? "crypto" : "stocks");
        _hmTitle.Text = _customMap ? (_isCryptoMode ? "自选加密资产  ·  24 小时涨跌" : "自选美股  ·  当日涨跌") : _isCryptoMode ? "加密资产  ·  24 小时涨跌  ·  USDT" : "行业 ETF  ·  当日涨跌  ·  美元";
        _topCardSyms = (_isCryptoMode ? DefaultCryptoAssets : Benchmarks).Take(6).Select(x => x.Sym).ToArray();
    }

    public void ApplyTheme(bool isLight, bool isGlass = true)
    {
        _heatmap.IsLightTheme = isLight;
        _heatmap.IsGlassBackdrop = isGlass;
        _barsContrib.IsLightTheme = isLight;
        _idxChart.IsLightTheme = isLight;
        _idxChart.IsGlassBackdrop = isGlass;
        ApplyModeVisuals();
        RenderActiveMarket();
    }

    public void ApplyFont(string cssFont) => _idxChart.ApplyFont(cssFont);

    private void OnSourceChanged(string market)
    {
        if (market != Market) return;
        _refreshing = false;
        _feedPicker.Sync(Market);
        _quoteVersion++;
        _curveVersion++;
        _quotes = new([], false, false);
        _strategy = default;
        _showSignals = false;
        _daily.Clear();
        _idxChart.SetData([]);
        RenderActiveMarket();
        if (TopLevel.GetTopLevel(this) != null) _ = RefreshAsync(false);
    }

    public async Task RefreshAsync(bool silent = false)
    {
        if (silent && _refreshing) return;
        int version = ++_quoteVersion;
        var channel = _host.Channel(Market);
        var accounts = _host.Accounts;
        _refreshing = true;
        _coverage.Text = "更新中";
        try
        {
            var groups = _groups;
            var requested = groups.Select(x => x.Sym).Concat(_topCardSyms);
            var prices = QuoteBatch.LoadAsync(_host, Market, requested, silent ? TimeSpan.FromSeconds(10) : TimeSpan.Zero);
            var curve = LoadIndexCurveAsync(_activeIdxSym, silent);
            var signals = ReadStrategyAsync(channel, accounts);
            var batch = await prices;
            if (version != _quoteVersion || channel != _host.Channel(Market)) return;
            _quotes = batch;
            RenderActiveMarket();
            var strategy = await signals;
            if (version != _quoteVersion || channel != _host.Channel(Market)) return;
            _strategy = strategy;
            RenderRadarTable();
            await curve;
        }
        finally
        {
            if (version == _quoteVersion) _refreshing = false;
        }
    }

    private async Task<JsonElement> ReadStrategyAsync(MarketChannel channel, AccountScope accounts)
    {
        bool stock = channel.IsEquity && !channel.Explicit;
        bool perpetual = channel.Product == "perpetual" && channel.Venue == accounts.Crypto && accounts.Crypto is "binance" or "bybit";
        if (!stock && !perpetual) return default;
        var result = await _host.Api.GetSwrAsync(stock ? accounts.StatusUrl() : accounts.CryptoUrl,
            TimeSpan.FromSeconds(30), suppressAuthEvent: true);
        if (!result.Ok || accounts != _host.Accounts) return default;
        if (stock && accounts.MatchesStatus(result.Data)) return result.Data.GetObj("h19_watchlist");
        var scan = result.Data.GetObj("scan");
        return perpetual && accounts.MatchesCrypto(result.Data) && scan.GetStr("venue") == channel.Venue
            && scan.GetStrOr("effective_feed_venue", channel.Venue) == channel.Venue ? scan : default;
    }

    private void RenderActiveMarket()
    {
        var cards = _isCryptoMode ? DefaultCryptoAssets.Take(6).ToArray() : Benchmarks;
        for (int i = 0; i < cards.Length; i++)
        {
            var (symbol, name, hint) = cards[i];
            var item = _topCards[i];
            var (price, change) = _quotes.Quotes.GetValueOrDefault(symbol);
            item.Title.Text = name;
            item.Sub.Text = $"{symbol}   ·   {hint}";
            item.Px.Text = price > 0 ? (_isCryptoMode ? "" : "$") + QuoteDisplay.Price(price) : "—";
            item.Chg.Text = price > 0 ? QuoteDisplay.Change(change) : "—";
            item.Chg.Foreground = UiFactory.ResBrush(price <= 0 ? "TextSecondaryBrush" : change switch
            {
                > 0 => "GainBrush", < 0 => "LossBrush", _ => "TextSecondaryBrush",
            });
            ToolTip.SetTip(item.Card, $"{symbol} · {_host.Channel(Market).Label} · 打开图表");
        }

        var groups = _groups;
        var rows = groups.Select(group =>
        {
            var (price, change) = _quotes.Quotes.GetValueOrDefault(group.Sym);
            return new SectorRow(group.Sym, group.Name, price, price > 0 ? change : null, group.Item3, Market);
        }).ToList();
        var valid = rows.Where(x => x.ChangePct.HasValue).OrderByDescending(x => x.ChangePct).ToList();
        var up = valid.Count(r => r.ChangePct > 0);
        var down = valid.Count(r => r.ChangePct < 0);
        UpdateBreadthBar(up, down, valid.Count - up - down);
        _coverage.Text = valid.Count == 0 ? "暂无可比涨幅" : $"{(_quotes.FromCache ? "缓存  ·  " : "")}{valid.Count} / {rows.Count}  有效涨幅";
        _txtSectorSummary.Text = string.Join("    ", new[] {
            up > 0 ? $"领涨  {valid[0].Name}  {QuoteDisplay.Change(valid[0].ChangePct)}" : "",
            down > 0 ? $"领跌  {valid[^1].Name}  {QuoteDisplay.Change(valid[^1].ChangePct)}" : "",
        }.Where(s => s.Length > 0));
        if (_sortByChange) rows = rows.OrderByDescending(r => r.ChangePct).ToList();
        _heatmap.SetTiles(rows.Select(r => new HeatmapTile(r.Symbol, r.Name, r.Price, r.ChangePct ?? 0, r.Hint, r.ChangePct.HasValue)));
        _gridSectors.SetRows(rows, r => [r.Hint == "自选" ? "自选" : r.Name, r.Symbol.Replace("USDT", ""), QuoteDisplay.Price(r.Price), QuoteDisplay.Change(r.ChangePct)],
            r => (Math.Min(100, Math.Abs(r.ChangePct ?? 0) * 22), Math.Sign(r.ChangePct ?? 0)));

        string benchmark = _isCryptoMode ? "BTCUSDT" : "SPY";
        var baseline = _quotes.Quotes.GetValueOrDefault(benchmark);
        _relativeTitle.Text = $"相对 {benchmark.Replace("USDT", "")}  ·  百分点";
        var excess = valid.Where(r => r.Symbol != benchmark && baseline is { Px: > 0, Pct: not null })
            .Select(r => (r.Name, Value: r.ChangePct!.Value - baseline.Pct!.Value))
            .OrderByDescending(r => Math.Abs(r.Value)).Take(6).OrderByDescending(r => r.Value);
        _barsContrib.SetItems(excess.Select(r => new MetricBarItem(r.Name, r.Value, r.Value.ToString("+0.00;-0.00;0.00"))));
        RenderRadarTable();
    }

    private void RenderRadarTable()
    {
        var signals = _strategy.GetArr(_isCryptoMode ? "rows" : "holdings").Where(r => r.GetStr("symbol").Length > 0).Take(25).ToList();
        _signalToggle.IsVisible = signals.Count > 0;
        _showSignals &= signals.Count > 0;
        _signalToggle.Content = _showSignals ? "区间统计" : _isCryptoMode ? "合约信号" : "策略评分";
        if (!_showSignals)
        {
            _radarTitle.Text = $"{_activeIdxSym}  ·  日线区间统计";
            ToolTip.SetTip(_radarTitle, "按所选日线的连续收盘价计算，最新一根可能尚未收盘。回撤为区间内相对在先最高收盘价的最大跌幅。");
            _gridRadar.EmptyText = "同一来源至少需要两根日线";
            _gridRadar.SetColumnHeaders("区间", "起始", "最低", "最高", "涨跌", "最大回撤");
            var periods = new[] { 1, 3, 5, 10, 20, 30, 60, 90 }.Where(n => _daily.Count > n);
            static string RangePrice(double px) => px >= 1 ? px.ToString("F2") : px.ToString("G5");
            _gridRadar.SetRows(periods.Select(n =>
            {
                var slice = _daily.GetRange(_daily.Count - n - 1, n + 1);
                double peak = slice[0], drawdown = 0;
                foreach (var price in slice)
                {
                    peak = Math.Max(peak, price);
                    drawdown = Math.Min(drawdown, 100 * (price / peak - 1));
                }
                double change = 100 * (slice[^1] / slice[0] - 1);
                return ((object)new RadarRow(_activeIdxSym, Market), new[] { $"{n} 根", RangePrice(slice[0]),
                    RangePrice(slice.Min()), RangePrice(slice.Max()), QuoteDisplay.Change(change), QuoteDisplay.Change(drawdown) },
                    0d, 0);
            }));
            return;
        }
        string asOf = _strategy.GetStr("asof_date", "generated_at");
        _radarTitle.Text = (_isCryptoMode ? "永续策略信号" : "质量与动量 · H19") + (asOf.Length >= 10 ? "  " + asOf[..10] : "");
        ToolTip.SetTip(_radarTitle, "策略计算快照，与市场成交报价分开显示");
        if (_isCryptoMode) _gridRadar.SetColumnHeaders("排名", "合约", "24h 涨跌", "费率", "方向", "综合分");
        else _gridRadar.SetColumnHeaders("排名", "代码", "质量", "动量", "权重", "综合分");
        static string Num(double? value, string fmt = "F2", string suffix = "") =>
            value.HasValue ? value.Value.ToString(fmt) + suffix : "—";
        _gridRadar.SetRows(signals.Select((it, i) =>
        {
            string symbol = it.GetStr("symbol");
            string[] cells = _isCryptoMode
                ? [$"#{i + 1}", symbol.Replace("USDT", ""), QuoteDisplay.Change(it.GetDouble("change_24h_pct", "ret_24h_pct")),
                    Num(it.GetDouble("funding_rate_pct"), "F3", "%"), it.GetStr("signal", "direction").ToUpperInvariant() switch
                    { "LONG" => "多", "SHORT" => "空", "FLAT" => "中性", _ => "—" }, Num(it.GetDouble("direction_score", "score", "alpha_score"))]
                : [$"#{i + 1}", symbol, Num(it.GetDouble("quality", "quality_score")), Num(it.GetDouble("momentum", "momentum_score")),
                    Num(it.GetDouble("weight_pct") ?? it.GetDouble("weight") * 100, "F1", "%"), Num(it.GetDouble("score"), "F3")];
            return ((object)new RadarRow(symbol, Market), cells, 0d, 0);
        }));
    }

    private async Task LoadIndexCurveAsync(string sym, bool silent = false)
    {
        int version = ++_curveVersion;
        var channel = _host.Channel(Market);
        if (_activeIdxSym != sym || _daily.Count == 0)
        {
            _daily.Clear();
            _idxChart.SetData([]);
            _idxChart.SetLoading(true, $"正在读取 {sym} 日线");
        }
        _activeIdxSym = sym;
        foreach (var (k, b) in _idxChartBtns)
            UiFactory.SetExclusiveClass(b, "seg-active", "seg", k == sym);
        RenderRadarTable();
        var res = await _host.Api.GetSwrAsync(channel.CandleUrl(sym, "1d", 120),
            TimeSpan.FromMinutes(2), forceNetwork: !silent, suppressAuthEvent: true);
        if (version != _curveVersion || channel != _host.Channel(Market)) return;
        var bars = res.Data.GetObj("klines");
        if (bars.ValueKind != JsonValueKind.Object) bars = res.Data;
        _daily.Clear();
        var labels = new List<string>();
        if (res.Ok && channel.AcceptsCandles(res.Data, sym, "1d"))
        {
            long prior = 0;
            foreach (var candle in bars.GetArr("candles"))
            {
                long t = (long)candle.GetNum("time", candle.GetNum("ts", candle.GetNum("t")));
                if (t > 100_000_000_000L) t /= 1000L;
                if (t <= prior || t > 253402300799 || candle.GetDouble("close", "c") is not double close || close <= 0)
                {
                    _daily.Clear();
                    labels.Clear();
                    continue;
                }
                prior = t;
                _daily.Add(close);
                labels.Add(DateTimeOffset.FromUnixTimeSeconds(t).ToString("MM-dd"));
            }
        }
        _idxChart.EmptyText = $"{channel.Label} · 暂无 {sym} 日线";
        var name = sym.Replace("USDT", "/USDT") + (res.FromCache ? " · 缓存" : "");
        if (_daily.Count == 0) _idxChart.SetData([]);
        else
        {
            var color = _daily[^1] >= _daily[0] ? Color.Parse("#16B78C") : Color.Parse("#EA5369");
            _idxChart.SetData([new ChartSeries(name, color, _daily.ToArray(), true)], labels, prefix: _isCryptoMode ? "" : "$");
        }
        RenderRadarTable();
    }

    public void Dispose()
    {
        _quoteVersion++;
        _curveVersion++;
        _host.ChannelChanged -= OnSourceChanged;
    }
}
