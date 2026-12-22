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
public sealed class MarketView : UserControl, IWorkstationView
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

    private sealed record SectorRow(string Symbol, string Name, double Price, double ChangePct, string Hint, string Market);
    private sealed record RadarRow(string Symbol, string Market, int Rank, double Score, double ColA, double ColB, double WeightPct, string Extra);

    private readonly WorkstationHost _host;
    private bool _isCryptoMode;
    private bool _sortByChange = true;
    private string _activeIdxSym = "SPY";
    private List<SectorRow> _usRows = [];
    private List<SectorRow> _cryptoRows = [];
    private JsonElement _lastMtmTradfi;
    private JsonElement _lastMtmCrypto;
    private JsonElement _lastStatus;
    private JsonElement _lastCryptoOmni;
    private readonly Dictionary<string, (double Px, double Pct)> _klineFallbackQuotes = new(StringComparer.OrdinalIgnoreCase);

    private readonly Button _btnMktUs;
    private readonly Button _btnMktCr;
    private readonly (Border Card, TextBlock Title, TextBlock Px, TextBlock Chg, TextBlock Sub)[] _topCards = new (Border, TextBlock, TextBlock, TextBlock, TextBlock)[6];
    private string[] _topCardSyms = ["QQQ", "SPY", "DIA", "GLD", "TLT", "BTCUSDT"];

    private readonly TextBlock _hmTitle = new() { Text = "美股 12 大行业板块热力图 · 点击直达 K 线", FontSize = 12, FontWeight = FontWeight.Medium, VerticalAlignment = VerticalAlignment.Center };
    private readonly Grid _breadthBar = new() { Width = 136, Height = 7, ClipToBounds = true, VerticalAlignment = VerticalAlignment.Center };
    private readonly TextBlock _txtBreadth = new() { Text = "涨 -- / 跌 --", FontSize = 11, Classes = { "mono", "muted" }, VerticalAlignment = VerticalAlignment.Center };
    private readonly TextBlock _txtSectorSummary = new() { Text = "正在同步实时行情…", FontSize = 11.5, Classes = { "muted" } };
    private readonly Button _btnSortToggle;
    private readonly SkiaMarketHeatmap _heatmap = new() { Columns = 4, CompactMode = false };
    private readonly SkiaMarketGrid _gridSectors = new() { HeaderHeight = 26, RowHeight = 25, EmptyText = "正在加载板块排行…" };
    private readonly SkiaMetricBars _barsContrib = new() { Bidirectional = true, EmptyText = "等待涨跌幅数据…" };

    private readonly StackPanel _idxSeg = new() { Orientation = Orientation.Horizontal, Spacing = 3 };
    private readonly Dictionary<string, Button> _idxChartBtns = new(StringComparer.OrdinalIgnoreCase);
    private readonly LineChartControl _idxChart = new() { EmptyText = "正在加载指数走势…" };
    private readonly TextBlock _radarTitle = new() { Text = "美股基本面 + 动量 20 强 (H19)", FontSize = 12, FontWeight = FontWeight.Medium, VerticalAlignment = VerticalAlignment.Center };
    private readonly TextBlock _txtRadarMeta = new() { Text = "质量 + 动量", FontSize = 11, Classes = { "muted" } };
    private readonly SkiaMarketGrid _gridRadar = new() { HeaderHeight = 26, RowHeight = 26, EmptyText = "暂无雷达数据" };

    public MarketView(WorkstationHost host)
    {
        _host = host;

        // ─── 0. 顶栏市场切换胶囊 ────────────────────────────────────
        var segTrack = new Border { CornerRadius = new CornerRadius(14), BorderThickness = new Thickness(1), Padding = new Thickness(2) };
        segTrack.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceSubtleBrush"));
        segTrack.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
        var segSp = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 2 };
        _btnMktUs = new Button { Content = "美股市场", CornerRadius = new CornerRadius(12), Padding = new Thickness(12, 3), FontSize = 11.5, FontWeight = FontWeight.SemiBold, BorderThickness = new Thickness(0), Cursor = new Avalonia.Input.Cursor(Avalonia.Input.StandardCursorType.Hand) };
        _btnMktCr = new Button { Content = "加密市场", CornerRadius = new CornerRadius(12), Padding = new Thickness(12, 3), FontSize = 11.5, FontWeight = FontWeight.SemiBold, BorderThickness = new Thickness(0), Cursor = new Avalonia.Input.Cursor(Avalonia.Input.StandardCursorType.Hand) };
        _btnMktUs.Click += (_, _) => SwitchMarketMode(false);
        _btnMktCr.Click += (_, _) => SwitchMarketMode(true);
        segSp.Children.Add(_btnMktUs); segSp.Children.Add(_btnMktCr);
        segTrack.Child = segSp;

        var topHdrLeft = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 10, VerticalAlignment = VerticalAlignment.Center };
        topHdrLeft.Children.Add(segTrack);
        topHdrLeft.Children.Add(new Border { CornerRadius = new CornerRadius(4), ClipToBounds = true, Child = _breadthBar });
        topHdrLeft.Children.Add(_txtBreadth);
        topHdrLeft.Children.Add(_txtSectorSummary);

        var topHdrRight = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 6, VerticalAlignment = VerticalAlignment.Center };
        _btnSortToggle = new Button { Content = "按涨跌幅排序", Classes = { "ghost" }, Padding = new Thickness(10, 4), FontSize = 11 };
        _btnSortToggle.Click += (_, _) =>
        {
            _sortByChange = !_sortByChange;
            _btnSortToggle.Content = _sortByChange ? "按涨跌幅排序" : "按默认板块";
            RenderActiveMarket();
        };
        var btnRefresh = new Button { Content = "刷新行情", Classes = { "primary" }, Padding = new Thickness(11, 4), FontSize = 11 };
        btnRefresh.Click += (_, _) => _ = RefreshAsync(false);
        topHdrRight.Children.Add(_btnSortToggle);
        topHdrRight.Children.Add(btnRefresh);

        var topBarGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
        Grid.SetColumn(topHdrLeft, 0); Grid.SetColumn(topHdrRight, 1);
        topBarGrid.Children.Add(topHdrLeft); topBarGrid.Children.Add(topHdrRight);
        var topBar = new Border { Classes = { "toolbar" }, Child = topBarGrid };

        // ─── 1. 6 张核心指数/龙头实时卡片带 ─────────────────────────
        var idxGrid = new Grid
        {
            ColumnDefinitions = new ColumnDefinitions("*,*,*,*,*,*"),
            ColumnSpacing = 8,
            Margin = new Thickness(0, 0, 0, 8),
        };
        for (int i = 0; i < 6; i++)
        {
            int capIdx = i;
            var card = MakeIndexCard(capIdx, out var tTitle, out var tPx, out var tChg, out var tSub);
            _topCards[i] = (card, tTitle, tPx, tChg, tSub);
            Grid.SetColumn(card, i);
            idxGrid.Children.Add(card);
        }

        // ─── 2. 左侧主区：12 板块交互热力图 + 排行表 + 涨跌贡献瀑布 ──
        _heatmap.TileClicked += sym => _host.OpenSymbolInTrade(_isCryptoMode ? "crypto" : "tradfi", sym);
        var hmPane = MakeCustomHeaderPane(_hmTitle, null, _heatmap);

        _gridSectors.SetColumns(
            new("板块 / 资产", 96),
            new("代码", 72, kind: GridColKind.Symbol),
            new("最新价", 78, kind: GridColKind.Numeric),
            new("涨跌幅", 0, 1, GridColKind.Pnl));
        _gridSectors.RowDoubleClicked += o => { if (o is SectorRow r) _host.OpenSymbolInTrade(r.Market, r.Symbol); };
        AttachMarketWatchMenu(_gridSectors, () => _gridSectors.SelectedData is SectorRow sr ? (sr.Symbol, sr.Market) : (null, _isCryptoMode ? "crypto" : "tradfi"));

        var secBottomGrid = new Grid
        {
            ColumnDefinitions = { UiFactory.ColStar(1.08, 220), UiFactory.ColFixed(8), UiFactory.ColStar(0.92, 200) },
        };
        var pSecTbl = UiFactory.BentoPane("表现排行 · 双击看 K 线", null, _gridSectors);
        var pSecBar = UiFactory.BentoPane("涨跌贡献瀑布", new TextBlock { Text = "涨跌幅 (%)", FontSize = 11, Classes = { "caption" }, VerticalAlignment = VerticalAlignment.Center }, _barsContrib);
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
        var pIdxChart = UiFactory.BentoPane("核心指数 / 龙头走势（日线）", _idxSeg, _idxChart);

        _gridRadar.SetColumns(
            new("排名", 44, kind: GridColKind.Badge, align: GridColAlign.Center),
            new("代码", 72, kind: GridColKind.Symbol),
            new("质量/24h", 68, kind: GridColKind.Numeric),
            new("动量/费率", 70, kind: GridColKind.Numeric),
            new("权重/方向", 74, kind: GridColKind.Badge, align: GridColAlign.Center),
            new("综合分", 0, 1, GridColKind.Pnl));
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
        var pRadar = MakeCustomHeaderPane(_radarTitle, _txtRadarMeta, _gridRadar);

        var rightGrid = new Grid
        {
            RowDefinitions = { UiFactory.RowStar(0.96, 185), UiFactory.RowFixed(8), UiFactory.RowStar(1.24, 210) },
        };
        Grid.SetRow(pIdxChart, 0);
        var spRightH = UiFactory.BentoSplitRow(); Grid.SetRow(spRightH, 1);
        Grid.SetRow(pRadar, 2);
        rightGrid.Children.Add(pIdxChart);
        rightGrid.Children.Add(spRightH);
        rightGrid.Children.Add(pRadar);

        var mainGrid = new Grid
        {
            ColumnDefinitions = { UiFactory.ColStar(1.45, 460), UiFactory.ColFixed(8), UiFactory.ColStar(1, 350) },
        };
        Grid.SetColumn(leftGrid, 0);
        var spMain = UiFactory.BentoSplitCol(); Grid.SetColumn(spMain, 1);
        Grid.SetColumn(rightGrid, 2);
        mainGrid.Children.Add(leftGrid);
        mainGrid.Children.Add(spMain);
        mainGrid.Children.Add(rightGrid);

        var bodyDock = new DockPanel { Margin = new Thickness(10, 8, 10, 8) };
        DockPanel.SetDock(idxGrid, Dock.Top);
        bodyDock.Children.Add(idxGrid);
        bodyDock.Children.Add(mainGrid);

        var root = new DockPanel();
        DockPanel.SetDock(topBar, Dock.Top);
        root.Children.Add(topBar);
        root.Children.Add(bodyDock);
        Content = root;

        ApplyModeVisuals();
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

    private void UpdateBreadthBar(int up, int down)
    {
        _txtBreadth.Text = $"涨 {up} / 跌 {down}";
        _breadthBar.ColumnDefinitions.Clear();
        _breadthBar.Children.Clear();
        _breadthBar.ColumnDefinitions.Add(new ColumnDefinition(Math.Max(0.25, up), GridUnitType.Star));
        _breadthBar.ColumnDefinitions.Add(new ColumnDefinition(Math.Max(0.25, down), GridUnitType.Star));
        var bUp = new Border { Background = UiFactory.ResBrush("GainBrush", "#22C55E") };
        var bDn = new Border { Background = UiFactory.ResBrush("LossBrush", "#EF4444") };
        Grid.SetColumn(bUp, 0); Grid.SetColumn(bDn, 1);
        _breadthBar.Children.Add(bUp); _breadthBar.Children.Add(bDn);
    }

    private static Border MakeCustomHeaderPane(TextBlock titleTb, Control? rightCtrl, Control body)
    {
        var g = new Grid { RowDefinitions = new RowDefinitions("34,*") };
        var hg = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), VerticalAlignment = VerticalAlignment.Center };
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
        titleTxt = new TextBlock { Text = "--", FontSize = 11.5, FontWeight = FontWeight.SemiBold };
        chgTxt = new TextBlock { Text = "--", FontSize = 11.5, FontWeight = FontWeight.SemiBold, Classes = { "mono", "muted" } };
        Grid.SetColumn(titleTxt, 0); Grid.SetColumn(chgTxt, 1);
        head.Children.Add(titleTxt); head.Children.Add(chgTxt);

        pxTxt = new TextBlock { Text = "--", FontSize = 17, FontWeight = FontWeight.Bold, Classes = { "mono" }, Margin = new Thickness(0, 3, 0, 2) };
        subTxt = new TextBlock { Text = "--", FontSize = 10.5, Classes = { "caption" }, TextTrimming = TextTrimming.CharacterEllipsis };

        var sp = new StackPanel();
        sp.Children.Add(head); sp.Children.Add(pxTxt); sp.Children.Add(subTxt);

        var btn = new Button
        {
            Content = sp,
            Background = Brushes.Transparent,
            BorderThickness = new Thickness(0),
            Padding = new Thickness(12, 9),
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
        return new Border { Classes = { "bento-pane" }, Child = btn };
    }

    private void RebuildIdxCurveButtons()
    {
        _idxSeg.Children.Clear();
        _idxChartBtns.Clear();
        var syms = _isCryptoMode ? new[] { "BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT" } : new[] { "SPY", "QQQ", "DIA", "TLT", "BTCUSDT" };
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

    private void SwitchMarketMode(bool crypto)
    {
        if (_isCryptoMode == crypto) return;
        _isCryptoMode = crypto;
        ApplyModeVisuals();
        RebuildIdxCurveButtons();
        RenderActiveMarket();
        _ = LoadIndexCurveAsync(_activeIdxSym);
    }

    private void ApplyModeVisuals()
    {
        _btnMktUs.Background = !_isCryptoMode ? UiFactory.ResBrush("AccentBlueBrush", "#3B82F6") : Brushes.Transparent;
        _btnMktUs.Foreground = !_isCryptoMode ? Brushes.White : UiFactory.ResBrush("TextSecondaryBrush", "#A1A1AA");
        _btnMktCr.Background = _isCryptoMode ? new SolidColorBrush(Color.Parse("#D97706")) : Brushes.Transparent;
        _btnMktCr.Foreground = _isCryptoMode ? Brushes.White : UiFactory.ResBrush("TextSecondaryBrush", "#A1A1AA");
        _hmTitle.Text = _isCryptoMode
            ? "加密 12 大主流永续赛道热力图 · 点击币种直达 K 线"
            : "美股 12 大行业板块热力图 · 点击板块直达 K 线";
        _radarTitle.Text = _isCryptoMode
            ? "Alpha-X 加密全市场多空雷达"
            : "美股基本面 + 动量 20 强 (H19)";
    }

    public void ApplyTheme(bool isLight, bool isGlass = true)
    {
        _heatmap.IsLightTheme = isLight;
        _heatmap.IsGlassBackdrop = isGlass;
        _barsContrib.IsLightTheme = isLight;
        _idxChart.IsLightTheme = isLight;
        _idxChart.IsGlassBackdrop = isGlass;
        ApplyModeVisuals();
    }

    public void ApplyFont(string cssFont) => _idxChart.ApplyFont(cssFont);

    public async Task RefreshAsync(bool silent = false)
    {
        // SWR 0ms 秒开：切页先从两级持久化缓存秒渲染全部全球指数与板块热力图，再后台静默拉取最新实时数据
        bool hydrated = false;
        if (_lastMtmTradfi.ValueKind != JsonValueKind.Object)
        {
            if (DesktopCacheService.TryGet("mkt_mtm_tradfi_v1", out var c1, out _)) { _lastMtmTradfi = c1; hydrated = true; }
            if (DesktopCacheService.TryGet("mkt_mtm_crypto_v1", out var c2, out _)) { _lastMtmCrypto = c2; hydrated = true; }
            if (DesktopCacheService.TryGet("mkt_status_v1", out var c3, out _)) { _lastStatus = c3; hydrated = true; }
            if (DesktopCacheService.TryGet("cr_omni_binance_all", out var c4, out _)) { _lastCryptoOmni = c4; hydrated = true; }
            if (hydrated)
            {
                BuildCachedSectorLists();
                RenderActiveMarket();
            }
        }

        if (!silent && !hydrated) _host.SetBusy(true, "同步全球指数、美股 12 板块与加密市场行情…");
        try
        {
            bool forceNet = !silent;
            var ttl = TimeSpan.FromSeconds(15);
            var tMtm = _host.Api.GetSwrAsync("/api/realtime/mtm?domain=tradfi", ttl, forceNet, suppressAuthEvent: silent);
            var tMtmCr = _host.Api.GetSwrAsync("/api/realtime/mtm?domain=crypto", ttl, forceNet, suppressAuthEvent: true);
            var tSt = _host.Api.GetSwrAsync("/api/status", ttl, forceNet, suppressAuthEvent: silent);
            var tCr = _host.Api.GetSwrAsync("/api/crypto/omni", ttl, forceNet, suppressAuthEvent: silent);
            await Task.WhenAll(tMtm, tMtmCr, tSt, tCr);

            if (tMtm.Result.Ok) { _lastMtmTradfi = tMtm.Result.Data; DesktopCacheService.Set("mkt_mtm_tradfi_v1", tMtm.Result.Data); }
            if (tMtmCr.Result.Ok) { _lastMtmCrypto = tMtmCr.Result.Data; DesktopCacheService.Set("mkt_mtm_crypto_v1", tMtmCr.Result.Data); }
            if (tSt.Result.Ok) { _lastStatus = tSt.Result.Data; DesktopCacheService.Set("mkt_status_v1", tSt.Result.Data); }
            if (tCr.Result.Ok) { _lastCryptoOmni = tCr.Result.Data; DesktopCacheService.Set("cr_omni_binance_all", tCr.Result.Data); }

            BuildCachedSectorLists();
            RenderActiveMarket();

            // 对 TLT / GLD 若 MTM 尚未覆盖则并发用日线收盘价精准兜底（绝不显示 --）
            var missing = new[] { "TLT", "GLD" }.Where(s => !HasMtmQuote(_lastMtmTradfi, s)).ToList();
            var fallbackTasks = missing.Select(FetchKlineFallbackQuoteAsync).ToList();
            var curveTask = LoadIndexCurveAsync(_activeIdxSym, silent: true);
            await Task.WhenAll(fallbackTasks.Append(curveTask));
            if (missing.Count > 0) RenderActiveMarket();
        }
        finally
        {
            if (!silent) _host.SetBusy(false, null);
        }
    }

    private static bool HasMtmQuote(JsonElement root, string sym)
    {
        if (root.ValueKind != JsonValueKind.Object) return false;
        var mtm = root.TryGetProperty("mtm", out var mEl) && mEl.ValueKind == JsonValueKind.Object ? mEl : root;
        if (mtm.TryGetProperty("quotes", out var q1) && q1.ValueKind == JsonValueKind.Object && q1.TryGetProperty(sym, out var v1) && v1.GetDbl("price") > 0) return true;
        if (root.TryGetProperty("quotes", out var q2) && q2.ValueKind == JsonValueKind.Object && q2.TryGetProperty(sym, out var v2) && v2.GetDbl("price") > 0) return true;
        return false;
    }

    private async Task FetchKlineFallbackQuoteAsync(string sym)
    {
        var r = await _host.Api.GetSwrAsync($"/api/terminal/klines?market=tradfi&symbol={sym}&interval=1d&limit=5", TimeSpan.FromMinutes(5), forceNetwork: false, suppressAuthEvent: true);
        if (!r.Ok) return;
        var ko = r.Data.GetObj("klines");
        var arr = ko.GetArr("candles");
        if (arr.Count == 0) arr = r.Data.GetArr("candles");
        if (arr.Count == 0) return;
        double last = arr[^1].GetDbl("close", arr[^1].GetDbl("c"));
        double prev = arr.Count >= 2 ? arr[^2].GetDbl("close", arr[^2].GetDbl("c")) : arr[^1].GetDbl("open", arr[^1].GetDbl("o"));
        double pct = prev > 0 ? (last - prev) / prev * 100.0 : 0;
        if (last > 0) _klineFallbackQuotes[sym] = (last, pct);
    }

    private void BuildCachedSectorLists()
    {
        // 1. 美股 12 板块
        _usRows = [];
        var mtm = _lastMtmTradfi.ValueKind == JsonValueKind.Object && _lastMtmTradfi.TryGetProperty("mtm", out var mEl) && mEl.ValueKind == JsonValueKind.Object ? mEl : _lastMtmTradfi;
        var quotes = mtm.ValueKind == JsonValueKind.Object && mtm.TryGetProperty("quotes", out var mq) && mq.ValueKind == JsonValueKind.Object ? mq : default;
        var secMap = new Dictionary<string, JsonElement>(StringComparer.OrdinalIgnoreCase);
        if (mtm.ValueKind == JsonValueKind.Object && mtm.TryGetProperty("sectors", out var sArr) && sArr.ValueKind == JsonValueKind.Array)
            foreach (var s in sArr.EnumerateArray()) { string sym = s.GetStr("symbol"); if (!string.IsNullOrEmpty(sym)) secMap[sym] = s; }

        foreach (var (sym, name, hint) in DefaultUsSectors)
        {
            double px = 0, pct = 0;
            if (secMap.TryGetValue(sym, out var se)) { px = se.GetDbl("price"); pct = se.GetDbl("change_pct"); }
            if (px <= 0 && quotes.ValueKind == JsonValueKind.Object && quotes.TryGetProperty(sym, out var q)) { px = q.GetDbl("price"); pct = q.GetDbl("change_pct"); }
            _usRows.Add(new SectorRow(sym, name, px, pct, hint, "tradfi"));
        }

        // 2. 加密 12 主流永续资产
        _cryptoRows = [];
        var crScanMap = new Dictionary<string, JsonElement>(StringComparer.OrdinalIgnoreCase);
        if (_lastCryptoOmni.ValueKind == JsonValueKind.Object && _lastCryptoOmni.TryGetProperty("scan", out var scan) && scan.TryGetProperty("rows", out var rows) && rows.ValueKind == JsonValueKind.Array)
            foreach (var r in rows.EnumerateArray()) { string sym = r.GetStr("symbol"); if (!string.IsNullOrEmpty(sym)) crScanMap[sym] = r; }

        var crMtmQuotes = _lastMtmCrypto.ValueKind == JsonValueKind.Object && _lastMtmCrypto.TryGetProperty("quotes", out var cq) && cq.ValueKind == JsonValueKind.Object ? cq : default;

        var usedSyms = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        foreach (var (sym, name, sec) in DefaultCryptoAssets)
        {
            double px = 0, pct = 0;
            if (crScanMap.TryGetValue(sym, out var r))
            {
                px = r.GetDbl("mark_price", r.GetDbl("price", r.GetDbl("last_price")));
                pct = r.GetDbl("change_24h_pct", r.GetDbl("ret_24h_pct", r.GetDbl("change_pct")));
            }
            if (px <= 0 && crMtmQuotes.ValueKind == JsonValueKind.Object && crMtmQuotes.TryGetProperty(sym, out var q))
            {
                px = q.GetDbl("price");
                pct = q.GetDbl("change_pct");
            }
            if (px > 0)
            {
                _cryptoRows.Add(new SectorRow(sym, name, px, pct, sec, "crypto"));
                usedSyms.Add(sym);
            }
        }
        // 若默认清单中有未返回报价的币种（如 ARB/OP 暂不在扫描池），自动用真实在线扫描到的永续合约补满 12 格，消灭空白「同步中…」
        foreach (var kv in crScanMap)
        {
            if (_cryptoRows.Count >= 12) break;
            if (usedSyms.Contains(kv.Key)) continue;
            var r = kv.Value;
            double px = r.GetDbl("mark_price", r.GetDbl("price", r.GetDbl("last_price")));
            double pct = r.GetDbl("change_24h_pct", r.GetDbl("ret_24h_pct", r.GetDbl("change_pct")));
            if (px <= 0) continue;
            string dispName = r.GetStrOr("cn_name", kv.Key.Replace("USDT", ""));
            string hint = r.GetStr("asset_class") == "TRADFI_PERP" ? "传统映射" : "永续合约";
            _cryptoRows.Add(new SectorRow(kv.Key, dispName, px, pct, hint, "crypto"));
            usedSyms.Add(kv.Key);
        }
        // 极端断网兜底仍保留默认清单
        if (_cryptoRows.Count == 0)
        {
            foreach (var (sym, name, sec) in DefaultCryptoAssets)
                _cryptoRows.Add(new SectorRow(sym, name, 0, 0, sec, "crypto"));
        }
    }

    private void RenderActiveMarket()
    {
        if (!_isCryptoMode) RenderTopCardsUs();
        else RenderTopCardsCrypto();

        var sourceRows = _isCryptoMode ? _cryptoRows : _usRows;
        var live = sourceRows.Where(r => r.Price > 0).ToList();
        if (live.Count == 0)
        {
            _txtSectorSummary.Text = _isCryptoMode ? "正在同步加密永续 12 赛道行情…" : "正在同步美股 12 大板块行情…";
        }
        else
        {
            int up = live.Count(r => r.ChangePct > 0.01);
            int dn = live.Count(r => r.ChangePct < -0.01);
            UpdateBreadthBar(up, dn);
            var ord = live.OrderByDescending(r => r.ChangePct).ToList();
            var lead = ord.First();
            var lag = ord.Last();
            _txtSectorSummary.Text = $"领涨 {lead.Name} ({lead.ChangePct:+0.00;-0.00}%) · 领跌 {lag.Name} ({lag.ChangePct:+0.00;-0.00}%)";
        }

        var display = _sortByChange && live.Count > 0
            ? sourceRows.OrderByDescending(r => r.Price > 0 ? r.ChangePct : -999).ToList()
            : sourceRows;

        _heatmap.SetTiles(display.Select(r => new HeatmapTile(r.Symbol.Replace("USDT", ""), r.Name, r.Price, r.ChangePct, r.Hint)));

        _gridSectors.SetRows(display.Select(r => (
            (object)r,
            new[]
            {
                r.Name,
                r.Symbol.Replace("USDT", ""),
                r.Price > 0 ? (r.Price >= 1 ? $"${r.Price:N2}" : $"${r.Price:0.0000}") : "--",
                r.Price > 0 ? $"{(r.ChangePct >= 0 ? "+" : "")}{r.ChangePct:F2}%" : "--",
            },
            Math.Min(100.0, Math.Abs(r.ChangePct) * 28.0),
            r.Price > 0 ? (r.ChangePct >= 0 ? 1 : -1) : 0)));

        _barsContrib.SetItems(display.Where(r => r.Price > 0).Take(10)
            .Select(r => new MetricBarItem(r.Name, r.ChangePct, $"{(r.ChangePct >= 0 ? "+" : "")}{r.ChangePct:F2}%")));

        RenderRadarTable();
    }

    private void RenderTopCardsUs()
    {
        _topCardSyms = ["QQQ", "SPY", "DIA", "GLD", "TLT", "BTCUSDT"];
        var titles = new[] { ("纳斯达克 100", "nasdaq", "QQQ · 美股科技"), ("标普 500", "sp500", "SPY · 美股大盘"), ("道琼斯工业", "dow", "DIA · 蓝筹基准"), ("黄金 ETF", "", "GLD · 避险宏观"), ("20年+美债", "", "TLT · 利率风向"), ("比特币 BTC", "", "加密市场风向标") };

        var mtm = _lastMtmTradfi.ValueKind == JsonValueKind.Object && _lastMtmTradfi.TryGetProperty("mtm", out var mEl) && mEl.ValueKind == JsonValueKind.Object ? mEl : _lastMtmTradfi;
        var quotes = mtm.ValueKind == JsonValueKind.Object && mtm.TryGetProperty("quotes", out var mq) && mq.ValueKind == JsonValueKind.Object ? mq : default;
        var indices = mtm.ValueKind == JsonValueKind.Object && mtm.TryGetProperty("indices", out var idxArr) && idxArr.ValueKind == JsonValueKind.Array ? idxArr : default;

        for (int i = 0; i < 6; i++)
        {
            var (_, tTitle, tPx, tChg, tSub) = _topCards[i];
            string sym = _topCardSyms[i];
            tTitle.Text = titles[i].Item1;
            tSub.Text = titles[i].Item3;

            double px = 0, pct = 0, net = 0, etfPx = 0;
            if (sym == "BTCUSDT")
            {
                var btc = _cryptoRows.FirstOrDefault(x => x.Symbol == "BTCUSDT");
                if (btc != null) { px = btc.Price; pct = btc.ChangePct; }
            }
            else
            {
                if (!string.IsNullOrEmpty(titles[i].Item2) && indices.ValueKind == JsonValueKind.Array)
                {
                    foreach (var it in indices.EnumerateArray())
                        if (string.Equals(it.GetStr("id"), titles[i].Item2, StringComparison.OrdinalIgnoreCase))
                        {
                            px = it.GetDbl("price");
                            pct = it.GetDbl("display_change_pct", it.GetDbl("etf_change_pct", it.GetDbl("change_pct")));
                            net = it.GetDbl("implied_net_change", it.GetDbl("net_change"));
                            etfPx = it.GetDbl("etf_price");
                            break;
                        }
                }
                if (px <= 0 && quotes.ValueKind == JsonValueKind.Object && quotes.TryGetProperty(sym, out var q))
                { px = q.GetDbl("price"); pct = q.GetDbl("change_pct"); }
                if (px <= 0 && _klineFallbackQuotes.TryGetValue(sym, out var fb))
                { px = fb.Px; pct = fb.Pct; tSub.Text = $"{sym} · 日线最新收盘"; }
            }

            if (px > 0)
            {
                var chgBrush = UiFactory.ResBrush(pct >= 0 ? "GainBrush" : "LossBrush", pct >= 0 ? "#22C55E" : "#EF4444");
                MotionEngine.AnimateNumericValue(tPx, px, v => v >= 1000 ? v.ToString("N2") : $"${v:N2}");
                MotionEngine.AnimateNumericValue(tChg, pct, v => $"{(v >= 0 ? "+" : "")}{v:F2}%", chgBrush);
                if (etfPx > 0) tSub.Text = $"{sym} ${etfPx:N2} · {(net >= 0 ? "+" : "")}{net:F2}";
            }
            else
            {
                tPx.Text = "--"; tChg.Text = "--";
            }
        }
    }

    private void RenderTopCardsCrypto()
    {
        _topCardSyms = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "DOGEUSDT"];
        for (int i = 0; i < 6; i++)
        {
            var (_, tTitle, tPx, tChg, tSub) = _topCards[i];
            var row = _cryptoRows.FirstOrDefault(x => x.Symbol == _topCardSyms[i]);
            tTitle.Text = row?.Name ?? _topCardSyms[i];
            tSub.Text = $"{_topCardSyms[i].Replace("USDT", "/USDT")} · {row?.Hint ?? "永续"}";
            if (row != null && row.Price > 0)
            {
                var chgBrush = UiFactory.ResBrush(row.ChangePct >= 0 ? "GainBrush" : "LossBrush", row.ChangePct >= 0 ? "#22C55E" : "#EF4444");
                MotionEngine.AnimateNumericValue(tPx, row.Price, v => v >= 1 ? $"${v:N2}" : $"${v:0.0000}");
                MotionEngine.AnimateNumericValue(tChg, row.ChangePct, v => $"{(v >= 0 ? "+" : "")}{v:F2}%", chgBrush);
            }
            else { tPx.Text = "--"; tChg.Text = "--"; }
        }
    }

    private void RenderRadarTable()
    {
        var list = new List<RadarRow>();
        if (!_isCryptoMode)
        {
            _gridRadar.SetColumnHeaders("排名", "代码", "质量", "动量", "权重", "综合分");
            if (_lastStatus.ValueKind == JsonValueKind.Object && _lastStatus.TryGetProperty("h19_watchlist", out var h19) && h19.ValueKind == JsonValueKind.Object)
            {
                string asof = h19.GetStr("asof_date", "generated_at");
                _txtRadarMeta.Text = string.IsNullOrEmpty(asof) ? "质量 + 动量 20 强" : $"质量+动量 20 强 · {asof[..Math.Min(10, asof.Length)]}";
                if (h19.TryGetProperty("holdings", out var arr) && arr.ValueKind == JsonValueKind.Array)
                {
                    int rk = 1;
                    foreach (var it in arr.EnumerateArray())
                    {
                        double wt = it.GetDbl("weight_pct", it.GetDbl("weight") * 100.0);
                        list.Add(new RadarRow(
                            it.GetStr("symbol"), "tradfi", rk++,
                            it.GetDbl("score"),
                            it.GetDbl("quality", it.GetDbl("quality_score")),
                            it.GetDbl("momentum", it.GetDbl("momentum_score")),
                            wt, ""));
                    }
                }
            }
            _gridRadar.SetRows(list.Select(r => (
                (object)r,
                new[] { $"#{r.Rank}", r.Symbol, r.ColA.ToString("F2"), r.ColB.ToString("F2"), $"{r.WeightPct:F1}%", $"{(r.Score >= 0 ? "+" : "")}{r.Score:F3}" },
                Math.Min(100.0, r.WeightPct * 7.0),
                r.Score >= 0 ? 1 : -1)));
        }
        else
        {
            _gridRadar.SetColumnHeaders("排名", "合约", "24h涨跌", "费率", "方向", "综合分");
            _txtRadarMeta.Text = "Alpha-X 永续扫描 · 双击看 K 线";
            if (_lastCryptoOmni.ValueKind == JsonValueKind.Object && _lastCryptoOmni.TryGetProperty("scan", out var scan) && scan.TryGetProperty("rows", out var rows) && rows.ValueKind == JsonValueKind.Array)
            {
                int rk = 1;
                foreach (var it in rows.EnumerateArray().Take(25))
                {
                    double chg = it.GetDbl("change_24h_pct", it.GetDbl("ret_24h_pct"));
                    double fund = it.GetDbl("funding_rate_pct");
                    double sc = it.GetDbl("direction_score", it.GetDbl("score", it.GetDbl("alpha_score")));
                    string dir = it.GetStrOr("signal", it.GetStrOr("direction", sc >= 0 ? "LONG" : "SHORT")).ToUpperInvariant();
                    list.Add(new RadarRow(it.GetStr("symbol"), "crypto", rk++, sc, chg, fund, 0, dir));
                }
            }
            _gridRadar.SetRows(list.Select(r => (
                (object)r,
                new[] { $"#{r.Rank}", r.Symbol.Replace("USDT", ""), $"{(r.ColA >= 0 ? "+" : "")}{r.ColA:F2}%", $"{r.ColB:F3}%", r.Extra, $"{(r.Score >= 0 ? "+" : "")}{r.Score:F2}" },
                Math.Min(100.0, Math.Abs(r.ColA) * 14.0),
                r.Score >= 0 ? 1 : -1)));
        }
    }

    private async Task LoadIndexCurveAsync(string sym, bool silent = false)
    {
        _activeIdxSym = sym;
        foreach (var (k, b) in _idxChartBtns)
            UiFactory.SetExclusiveClass(b, "seg-active", "seg", string.Equals(k, sym, StringComparison.OrdinalIgnoreCase));

        string ck = $"mkt_curve_{sym.ToUpperInvariant()}";
        bool showedCache = false;
        if (DesktopCacheService.TryGet(ck, out var cachedCurve, out _))
        {
            RenderIndexCurvePayload(sym, cachedCurve);
            showedCache = true;
        }
        if (!silent && !showedCache) _idxChart.SetLoading(true, $"加载 {sym} 走势…");
        string mkt = sym.EndsWith("USDT", StringComparison.OrdinalIgnoreCase) ? "crypto" : "tradfi";
        var res = await _host.Api.GetSwrAsync(
            $"/api/terminal/klines?market={mkt}&symbol={sym}&interval=1d&limit=120",
            TimeSpan.FromMinutes(2),
            forceNetwork: !silent && !showedCache,
            suppressAuthEvent: true);
        if (!res.Ok)
        {
            if (!showedCache) _idxChart.SetLoading(false);
            return;
        }
        DesktopCacheService.Set(ck, res.Data);
        if (string.Equals(_activeIdxSym, sym, StringComparison.OrdinalIgnoreCase))
            RenderIndexCurvePayload(sym, res.Data);
    }

    private void RenderIndexCurvePayload(string sym, JsonElement payload)
    {
        var ko = payload.GetObj("klines");
        var arr = ko.GetArr("candles");
        if (arr.Count == 0) arr = payload.GetArr("candles");

        var vals = new List<double>();
        var lbls = new List<string>();
        foreach (var c in arr)
        {
            double cl = c.GetDbl("close", c.GetDbl("c"));
            long ts = (long)c.GetDbl("time", c.GetDbl("ts", c.GetDbl("t")));
            if (cl <= 0) continue;
            vals.Add(cl);
            long sec = ts > 100_000_000_000L ? ts / 1000L : ts;
            lbls.Add(sec > 0 ? DateTimeOffset.FromUnixTimeSeconds(sec).ToLocalTime().ToString("MM-dd") : "");
        }
        if (vals.Count == 0) return;
        Color col = vals.Count >= 2 && vals[^1] >= vals[0] ? Color.Parse("#22C55E") : Color.Parse("#38BDF8");
        string name = sym.EndsWith("USDT", StringComparison.OrdinalIgnoreCase) ? sym.Replace("USDT", "/USDT") : sym;
        _idxChart.SetData([new ChartSeries(name, col, vals, true)], lbls, prefix: "$");
    }
}
