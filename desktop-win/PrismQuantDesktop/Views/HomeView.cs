using System.Text.Json;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Input;
using Avalonia.Layout;
using Avalonia.Media;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Views;

/// <summary>账户图、市场观察和可切换的执行明细。</summary>
public sealed partial class HomeView : UserControl, IWorkstationView, IDisposable
{
    private sealed record PosRow(string Sym, string Market, double Qty, double Avg, double Px, double? Pnl, double? Wt, double? Value);
    private sealed record SigRow(string Sym, int Rank, double? Score, string Detail);
    private sealed record FillRow(string Time, string Sym, string Side, double? Px, double? Notional);

    private static readonly (string Sym, string Name)[] CompactSectors =
    [
        ("XLK", "科技"), ("SMH", "半导体"), ("XLF", "金融"),
        ("XLV", "医疗"), ("XLY", "消费"), ("XLC", "通信"),
        ("XLI", "工业"), ("XLE", "能源"), ("XLP", "必选"),
        ("XLU", "公用"), ("XLB", "材料"), ("XLRE", "地产"),
    ];

    private static readonly (string Sym, string Name)[] CompactCryptoSectors =
    [
        ("BTCUSDT", "比特币"), ("ETHUSDT", "以太坊"), ("SOLUSDT", "Solana"),
        ("BNBUSDT", "BNB"), ("XRPUSDT", "Ripple"), ("DOGEUSDT", "Doge"),
        ("AVAXUSDT", "Avalanche"), ("LINKUSDT", "Chainlink"), ("ADAUSDT", "Cardano"),
        ("SUIUSDT", "Sui"), ("ARBUSDT", "Arbitrum"), ("OPUSDT", "Optimism"),
    ];

    private readonly WorkstationHost _host;
    private readonly ExecutionModeButton _live;
    private bool _isCryptoMode;
    private string _activeDetail = "positions";
    private JsonElement _lastCryptoOmni, _paperPerps;
    private string _stockIssue = "", _cryptoIssue = "";
    private string StatusIssue => _isCryptoMode ? _cryptoIssue : _stockIssue;

    // 顶部资产与控制
    private readonly WorkspaceTabs _markets;
    private readonly SaltRegion _detailTabs;
    private readonly Border _metrics = new() { Classes = { "bento-pane" }, Margin = new Thickness(0, 0, 0, UiScale.Gap) };
    private readonly Button _btnTradfi;
    private readonly Button _btnCrypto;
    private readonly TextBlock _txtEquity = new() { Text = "--", FontSize = UiScale.Hero, FontWeight = FontWeight.SemiBold, Classes = { "mono" } };
    private readonly TextBlock _txtCash = new() { Text = "--", FontSize = UiScale.Title, FontWeight = FontWeight.SemiBold, Classes = { "mono" } };
    private readonly TextBlock _txtRet = new() { Text = "--", FontSize = UiScale.Title, FontWeight = FontWeight.SemiBold, Classes = { "mono" } };
    private readonly TextBlock _txtRisk = new() { Text = "--", FontSize = UiScale.Body, HorizontalAlignment = HorizontalAlignment.Right };
    private readonly TextBlock _txtMode = new() { Text = "待同步", FontSize = UiScale.Body, FontWeight = FontWeight.SemiBold, VerticalAlignment = VerticalAlignment.Center };
    private readonly Button _venuePillBtn;
    private readonly ContentControl _venueLogoSlot = new() { VerticalAlignment = VerticalAlignment.Center };
    private readonly TextBlock _txtVenueName = new() { Text = "账户渠道", FontSize = UiScale.Caption, FontWeight = FontWeight.Medium, VerticalAlignment = VerticalAlignment.Center };
    private readonly TextBlock _txtRun = new() { Text = "--", FontSize = UiScale.Body, HorizontalAlignment = HorizontalAlignment.Right, FontWeight = FontWeight.SemiBold };
    private readonly Avalonia.Controls.Shapes.Ellipse _latDot = new() { Width = 6, Height = 6, Fill = new SolidColorBrush(Color.Parse("#94A3B8")), VerticalAlignment = VerticalAlignment.Center };
    private readonly TextBlock _txtLatency = new() { Text = "待测", FontSize = UiScale.Caption, FontWeight = FontWeight.SemiBold, Classes = { "mono" }, VerticalAlignment = VerticalAlignment.Center };
    private JsonElement _lastTradfiStatus, _brokerSnapshot;
    private readonly SortedDictionary<DateTimeOffset, double> _brokerEquity = new();
    private DateTime _nextStockRead;
    private string Source => _isCryptoMode ? HomeLayoutService.Current.CryptoSource : HomeLayoutService.Current.StockSource;
    private JsonElement Snapshot => _isCryptoMode ? _host.SpotSnapshot : _brokerSnapshot;
    private bool Spot => _isCryptoMode && Source == "live";
    private bool UsePaperPerps => _isCryptoMode && !Spot && _paperPerps.ValueKind == JsonValueKind.Object;
    private readonly Button _sourceButton = SourceTab("自动");
    private readonly Button _paperSource = SourceTab("模拟盘");
    private readonly Button _liveSource = SourceTab("实盘只读");

    private static Button SourceTab(string text) => new()
    {
        Content = text, Classes = { "seg" }, Padding = UiScale.SegmentPadding, FontSize = UiScale.Label
    };

    private void UpdateSourceTabs()
    {
        foreach (var (tab, key) in new[] { (_sourceButton, "auto"), (_paperSource, "paper"), (_liveSource, "live") })
        {
            tab.Classes.Set("seg-active", Source == key);
            tab.Classes.Set("seg", Source != key);
        }
        _liveSource.Content = _isCryptoMode ? "现货实盘只读" : "实盘只读";
    }

    private void SelectSource(string key)
    {
        if (Source == key) return;
        var layout = HomeLayoutService.Current;
        if (_isCryptoMode) layout.CryptoSource = key;
        else layout.StockSource = key;
        HomeLayoutService.SaveAndNotify();
        foreach (var label in new[] { _txtEquity, _txtCash, _txtRet }) MotionEngine.CancelNumericValue(label);
        _brokerHint = "";
        _nextStockRead = default;
        UpdateSourceTabs();
        RenderActiveStatus();
        UpdateSchedule();
        _host.RefreshOverview();
        _ = RefreshAsync();
        UpdateLatencyBadge();
        _ = ProbeVenueAsync();
        if (Spot && !BrokerOnly) _ = ReadBrokerAsync();
    }
    private string _brokerHint = "";
    private readonly Button _connectBroker = new() { Classes = { "primary" }, Content = "连接券商", IsVisible = false };
    private bool BrokerOnly => !_host.PrivacyMasked && (Spot || !_isCryptoMode && Source != "paper" &&
        (Source == "live" && !IsLive(_lastTradfiStatus) || AccountScope.StockEquity(_lastTradfiStatus) == null))
        && Snapshot.ValueKind == JsonValueKind.Object;
    private readonly Button _readBroker = new() { Classes = { "ghost" }, Content = "读取券商快照" };

    private async Task ReadBrokerAsync()
    {
        var scope = _host.Accounts;
        var session = DesktopCacheService.SessionVersion;
        int version = _homeVersion;
        var timer = System.Diagnostics.Stopwatch.StartNew();
        bool spot = Spot;
        if (_host.PrivacyMasked || _isCryptoMode && !spot || Source == "paper" || !_readBroker.IsEnabled) return;
        _readBroker.IsEnabled = false;
        _readBroker.Content = "读取中…";
        try
        {
            JsonElement snapshot;
            if (spot)
            {
                var result = await _host.Api.PostAsync("/api/refresh-radar", new { venue = scope.Crypto, include_8k = false });
                var radar = result.Data.GetObj("risk_radar");
                snapshot = result.Ok && MarketChannel.Confirmed(result.Data, "ok") &&
                    AccountScope.MatchesRadar(radar, scope.Crypto, true) && radar.GetObj("account").GetDouble("liquidation_value_usd").HasValue ? radar : default;
            }
            else snapshot = await _host.RefreshStockAsync();
            if (session != DesktopCacheService.SessionVersion || scope != _host.Accounts || _host.PrivacyMasked || spot != _isCryptoMode || spot != Spot || Source == "paper") return;
            if (snapshot.ValueKind != JsonValueKind.Object)
            {
                if (spot) _assetReads.Remove(scope.Crypto);
                else _assetReads.Remove(scope.Stock);
                _brokerHint = $"{(spot ? scope.CryptoName : scope.StockName)} 未返回可核实的资产，请检查登录授权、账户权限和节点连接";
                RenderActiveStatus();
                _host.RefreshOverview();
                if (_host.StockReadError != null && !spot) _brokerHint = _host.StockReadError + " · " + _brokerHint;
                _host.Notify(_brokerHint, true);
                return;
            }
            if (!spot && Source == "auto" && _homeVersion != version && _stockIssue != "无匹配账本" && !BrokerOnly) return;
            _brokerHint = "";
            if (spot || scope.Stock == "schwab")
                _assetReads[spot ? scope.Crypto : scope.Stock] = (DateTime.UtcNow, (long)Math.Ceiling(timer.Elapsed.TotalMilliseconds));
            if (spot) _host.SpotSnapshot = snapshot;
            else _brokerSnapshot = snapshot;
            _host.RefreshOverview();
            RenderActiveStatus();
        }
        catch (Exception)
        {
            if (scope == _host.Accounts && session == DesktopCacheService.SessionVersion && !_host.PrivacyMasked)
            {
                _brokerHint = "券商快照读取失败，请检查节点连接。";
                _host.Notify(_brokerHint, true);
            }
        }
        finally
        {
            _readBroker.IsEnabled = true;
            if (scope == _host.Accounts && session == DesktopCacheService.SessionVersion && !_host.PrivacyMasked) RenderActiveStatus();
            UpdateLatencyBadge();
            _readBroker.Content = Spot ? "读取现货快照" : "读取券商快照";
        }
    }
    private JsonElement _lastCryptoStatus, _lastStockResponse, _stockPaper;
    private bool SeparatePaper => !_isCryptoMode && Source == "paper" && _host.Accounts.Stock == "schwab"
        && _stockPaper.ValueKind == JsonValueKind.Object;
    private JsonElement _lastPredOverview;
    private JsonElement _lastAutopilot;
    private DateTime _lastNetRefreshUtc = DateTime.MinValue;
    private readonly Button _latBtn;
    private string Venue
    {
        get
        {
            if (!_isCryptoMode) return _host.ActiveTradfiVenue;
            bool futures = !Spot && (UsePaperPerps || _host.Channel("crypto").Product == "perpetual");
            return futures && _host.ActiveCryptoVenue == "binance" ? "binance_futures" : _host.ActiveCryptoVenue;
        }
    }
    private readonly Dictionary<string, (DateTime At, long Ms, long First)> _probes = new();
    private readonly Dictionary<string, (DateTime At, long Ms)> _assetReads = new();
    private readonly HashSet<string> _probing = new();
    private static readonly object ProbeGate = new();
    private static System.Net.Http.HttpClient? _pingClient;
    private static string? _pingPin;

    private static System.Net.Http.HttpClient PingClient(string pin)
    {
        lock (ProbeGate)
        {
            if (_pingPin == pin && _pingClient != null) return _pingClient;
            _pingClient?.Dispose();
            _pingPin = pin;
            return _pingClient = CreateCryptoPingClient(pin);
        }
    }

    private static System.Net.Http.HttpClient CreateCryptoPingClient(string pin)
    {
        var handler = new System.Net.Http.SocketsHttpHandler
        {
            ConnectTimeout = TimeSpan.FromSeconds(5),
            PooledConnectionLifetime = TimeSpan.FromMinutes(5),
            PooledConnectionIdleTimeout = TimeSpan.FromMinutes(2), UseCookies = false,
            UseProxy = true, Proxy = new System.Net.WebProxy(pin, false), AllowAutoRedirect = false,
        };
        return new System.Net.Http.HttpClient(handler) { Timeout = TimeSpan.FromSeconds(6) };
    }

    // 4 大策略运行监控卡
    private readonly TextBlock _stTradfiVal, _stTradfiSub, _stTradfiBadge;
    private readonly TextBlock _stCryptoVal, _stCryptoSub, _stCryptoBadge;
    private readonly TextBlock _stPredVal, _stPredSub, _stPredBadge;
    private readonly TextBlock _stAutoVal, _stAutoSub, _stAutoBadge;

    private readonly Grid _stratStrip;
    private readonly Border _pChart;
    private readonly Border _pRiskSide;
    private readonly Grid _detailsPanel;
    private readonly Border _weightsPanel = new() { Classes = { "bento-pane" } };
    private readonly Grid _detailsPane = new() { RowDefinitions = new RowDefinitions("40,*") };
    private readonly Grid _detailStack = new();
    private readonly Dictionary<string, (Button Button, Control View)> _details = new();
    private readonly Grid _leftMain;
    private readonly Border _pMarketPulse;
    private readonly Grid _rightCol;
    private readonly GridSplitter _spBody;
    private readonly Grid _bodyGrid;

    // 净值图 + 旁侧风险指标卡
    private readonly LineChartControl _equityChart = new();
    private readonly TextBlock _txtChartMeta = new() { Text = "等待同步…", FontSize = UiScale.Caption, Classes = { "caption", "mono" } };
    private readonly TextBlock _rkExp = new() { Text = "--", FontSize = UiScale.Caption, FontWeight = FontWeight.SemiBold, Classes = { "mono" }, HorizontalAlignment = HorizontalAlignment.Right };
    private readonly TextBlock _rkPosCnt = new() { Text = "--", FontSize = UiScale.Caption, FontWeight = FontWeight.SemiBold, Classes = { "mono" }, HorizontalAlignment = HorizontalAlignment.Right };
    private readonly TextBlock _rkRegime = new() { Text = "--", FontSize = UiScale.Caption, FontWeight = FontWeight.SemiBold, Classes = { "mono" }, HorizontalAlignment = HorizontalAlignment.Right };
    private readonly TextBlock _rkSurv = new() { Text = "--", FontSize = UiScale.Caption, FontWeight = FontWeight.SemiBold, Classes = { "mono" }, HorizontalAlignment = HorizontalAlignment.Right };
    private readonly TextBlock _rkScore = new() { Text = "--", FontSize = UiScale.Caption, FontWeight = FontWeight.SemiBold, Classes = { "mono" }, HorizontalAlignment = HorizontalAlignment.Right };
    private readonly ProgressBar _pbConc = new() { Minimum = 0, Maximum = 100, Value = 0, Height = UiScale.Unit, CornerRadius = UiScale.Small, Foreground = new SolidColorBrush(Color.Parse("#3B82F6")) };
    private readonly TextBlock _lblConc = new() { Text = "--", FontSize = UiScale.Caption, Classes = { "mono", "caption" }, HorizontalAlignment = HorizontalAlignment.Right };
    private readonly ProgressBar _pbDd = new() { Minimum = 0, Maximum = 100, Value = 0, Height = UiScale.Unit, CornerRadius = UiScale.Small, Foreground = new SolidColorBrush(Color.Parse("#22C55E")) };
    private readonly TextBlock _lblDd = new() { Text = "--", FontSize = UiScale.Caption, Classes = { "mono", "caption" }, HorizontalAlignment = HorizontalAlignment.Right };

    // 底部：持仓 + 头寸风险贡献柱图
    private readonly SkiaMarketGrid _gridPos = new() { HeaderHeight = 28, FitRowHeight = 28, CellPadding = UiScale.Section, EmptyText = "等待持仓数据" };
    private readonly TextBlock _txtPosCnt = new() { Text = "--", FontSize = UiScale.Caption, Classes = { "caption", "mono" } };
    private readonly SkiaMetricBars _barsRisk = new() { MinimumScale = 100, PrimaryLegend = "仓位权重%", SecondaryLegend = "集中度占比%", EmptyText = "等待仓位数据" };

    // 右侧：美股/加密双模式动态风向标 + 12 板块紧凑热力图 + 信号/成交双标签
    private readonly TextBlock _pulseTitle = new() { Text = "美股市场", FontSize = UiScale.Body, FontWeight = FontWeight.Medium, VerticalAlignment = VerticalAlignment.Center };
    private readonly TextBlock _posPaneTitle = new() { Text = "美股持仓", FontSize = UiScale.Body, FontWeight = FontWeight.Medium, VerticalAlignment = VerticalAlignment.Center };
    private readonly TextBlock _signalCaption = new();
    private readonly (TextBlock Lbl, TextBlock Px, TextBlock Chg)[] _miniIdxSlots = new (TextBlock, TextBlock, TextBlock)[3];
    private string[] _miniIdxSyms = ["QQQ", "SPY", "DIA"];
    private readonly SkiaMarketHeatmap _miniHeatmap = new() { Columns = 3, CompactMode = true };
    private readonly SkiaMarketGrid _gridSig = new() { HeaderHeight = 28, FitRowHeight = 29, CellPadding = 12, EmptyText = "暂无 H19 基本面优选信号" };
    private readonly SkiaMarketGrid _gridFills = new() { HeaderHeight = 28, FitRowHeight = 29, CellPadding = 12, IsVisible = false, EmptyText = "暂无最近成交记录" };

    public HomeView(WorkstationHost host)
    {
        _host = host;
        _isCryptoMode = host.StartWithCrypto;

        _markets = WorkspaceTabs.Markets(_isCryptoMode, SwitchMarketInstant, out _btnTradfi, out _btnCrypto);

        var venueSp = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Gap };
        venueSp.Children.Add(_venueLogoSlot);
        venueSp.Children.Add(_txtVenueName);
        _venuePillBtn = new Button { Classes = { "ghost" }, Content = venueSp };
        _venuePillBtn.Click += (_, _) => _host.NavigateToSettingsSection(_isCryptoMode ? "crypto-exchange" : "tradfi-broker");
        ToolTip.SetTip(_venuePillBtn, "交易渠道与凭据");
        var latRow = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Gap };
        latRow.Children.Add(_latDot);
        latRow.Children.Add(_txtLatency);
        _latBtn = new Button { Content = latRow, Classes = { "ghost" }, Padding = UiScale.SegmentPadding };
        ToolTip.SetTip(_latBtn, "最近一次延迟采样");
        WatchLatency(_latBtn, () => _host.PublicStreamsEnabled, () => ProbeVenueAsync());
        _latBtn.Click += (_, _) => ShowLatencyBreakdownFlyout(_latBtn);
        UpdateLatencyBadge();

        var leftBar = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Fine };
        leftBar.Children.Add(_markets);
        leftBar.Children.Add(_venuePillBtn);
        var sources = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Unit };
        _sourceButton.Click += (_, _) => SelectSource("auto");
        _paperSource.Click += (_, _) => SelectSource("paper");
        _liveSource.Click += (_, _) => SelectSource("live");
        foreach (var tab in new[] { _sourceButton, _paperSource, _liveSource })
        {
            ToolTip.SetTip(tab, "切换总览数据，交易授权单独管理");
            sources.Children.Add(tab);
        }
        leftBar.Children.Add(sources);
        UpdateSourceTabs();
        leftBar.Children.Add(_latBtn);
        _schedule.Click += async (_, _) => await ScheduleAsync(false);
        _runOnce.Click += async (_, _) => await ScheduleAsync(true);
        var layout = new Button { Content = UiFactory.MakeIcon("IconMarket", 16), Classes = { "icon-btn" } };
        ToolTip.SetTip(layout, "自定义总览布局");
        layout.Click += (_, _) => ShowLayoutCustomizerFlyout(layout);
        var trade = new Button { Content = "图表交易", Classes = { "primary" } };
        trade.Click += (_, _) => _host.OpenSymbolInTrade(_isCryptoMode ? "crypto" : "tradfi", _isCryptoMode ? "BTCUSDT" : "NVDA");
        _live = new ExecutionModeButton(host);
        var actions = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Gap, VerticalAlignment = VerticalAlignment.Center };
        foreach (var action in new[] { layout, _runOnce, _schedule, _live, trade }) actions.Children.Add(action);
        var commandRow = new Grid { VerticalAlignment = VerticalAlignment.Center, RowDefinitions = new RowDefinitions("Auto,Auto"), ColumnDefinitions = new ColumnDefinitions("Auto,*,Auto") };
        commandRow.Children.Add(leftBar);
        actions.HorizontalAlignment = HorizontalAlignment.Right;
        Grid.SetColumn(actions, 2);
        commandRow.Children.Add(actions);
        commandRow.LayoutUpdated += (_, _) =>
        {
            bool compact = commandRow.Bounds.Width < leftBar.DesiredSize.Width + actions.DesiredSize.Width + UiScale.Gap;
            if (Grid.GetRow(actions) == (compact ? 1 : 0)) return;
            Grid.SetRow(actions, compact ? 1 : 0);
            Grid.SetColumn(actions, compact ? 0 : 2);
            Grid.SetColumnSpan(actions, compact ? 3 : 1);
        };
        var topBar = UiFactory.CommandBar(commandRow);

        _stratStrip = new Grid
        {
            ColumnDefinitions = new ColumnDefinitions("*,*"), RowDefinitions = new RowDefinitions("*,*"),
            Margin = new Thickness(12, 8),
        };
        var c1 = MakeStrategyCard("美股多因子", out _stTradfiVal, out _stTradfiSub, out _stTradfiBadge, () => _host.Navigate("research"));
        var c2 = MakeStrategyCard("永续模拟", out _stCryptoVal, out _stCryptoSub, out _stCryptoBadge, () => _host.Navigate("crypto"));
        var c3 = MakeStrategyCard("预测模拟", out _stPredVal, out _stPredSub, out _stPredBadge, () => _host.Navigate("prediction"));
        var c4 = MakeStrategyCard("自动任务", out _stAutoVal, out _stAutoSub, out _stAutoBadge, () => _host.Navigate("engine"));
        Grid.SetColumn(c2, 1);
        Grid.SetColumn(c4, 1);
        Grid.SetRow(c3, 1);
        Grid.SetRow(c4, 1);
        _stratStrip.Children.Add(c1);
        _stratStrip.Children.Add(c2);
        _stratStrip.Children.Add(c3);
        _stratStrip.Children.Add(c4);

        var riskTopSp = new Grid { ColumnDefinitions = new ColumnDefinitions("*,*"), ColumnSpacing = UiScale.Section, RowDefinitions = new RowDefinitions("*,*,*,*,*,*,1.6*"), Margin = new Thickness(UiScale.Section, UiScale.Gap), MinHeight = 140, MaxHeight = 400 };
        Control[] riskRows =
        {
            MakeKvRow("引擎状态", _txtRun, "上次计算"),
            MakeKvRow("风险评级", _txtRisk, "账本轮次"),
            MakeKvRow("市场状态", _rkRegime, "账本更新"),
            MakeKvRow("风控状态", _rkSurv, "回撤熔断"),
            MakeKvRow("风险评分", _rkScore, "当前回撤"),
            MakeKvRow("持仓标的", _rkPosCnt),
            MakeKvRow("当前敞口", _rkExp),
            MakeMiniMeter("最大仓位", _lblConc, _pbConc),
            MakeMiniMeter("最大回撤", _lblDd, _pbDd),
        };
        for (int i = 0; i < riskRows.Length; i++)
        {
            riskRows[i].VerticalAlignment = VerticalAlignment.Center;
            // 较长的状态单独一行，持仓与敞口、两项风险条分别并排。
            if (i < 5) Grid.SetColumnSpan(riskRows[i], 2);
            else Grid.SetColumn(riskRows[i], (i - 5) % 2);
            Grid.SetRow(riskRows[i], i < 5 ? i : 5 + (i - 5) / 2);
            riskTopSp.Children.Add(riskRows[i]);
        }
        var btnToRisk = new Button { Content = "打开风控", Classes = { "ghost" }, Padding = new Thickness(8, 3) };
        btnToRisk.Click += (_, _) => _host.Navigate("risk");
        _pRiskSide = UiFactory.BentoPane("组合风险", btnToRisk, riskTopSp);
        _pChart = BuildPortfolioChart();
        _gridPos.SetColumns(
            new("代码", 0, 0.92f, GridColKind.Symbol),
            new("数量", 0, 0.75f, GridColKind.Numeric),
            new("成本", 0, 1f, GridColKind.Numeric),
            new("现价", 0, 1f, GridColKind.Numeric),
            new("持仓市值", 0, 1.23f, GridColKind.Numeric),
            new("浮动盈亏", 0, 1.12f, GridColKind.Pnl),
            new("仓位占比", 0, 1.05f, GridColKind.Numeric));
        _gridPos.RowDoubleClicked += obj => { if (obj is PosRow p) _host.OpenSymbolInTrade(p.Market, p.Sym); };
        var idxRow = new Grid { RowDefinitions = new RowDefinitions("Auto,Auto,Auto"), Margin = UiScale.SegmentPadding };
        var idxSpecs = new[] { "纳指 QQQ", "标普 SPY", "道指 DIA" };
        for (int i = 0; i < 3; i++)
        {
            var box = MakeMiniIdxTile(i, idxSpecs[i], out var lbl, out var px, out var chg);
            _miniIdxSlots[i] = (lbl, px, chg);
            Grid.SetRow(box, i);
            idxRow.Children.Add(box);
        }
        var btnAllMkt = new Button { Content = "查看市场", Classes = { "ghost" }, Padding = new Thickness(8, 2), FontSize = UiScale.Caption };
        btnAllMkt.Click += (_, _) => _host.Navigate("market");

        _miniHeatmap.TileClicked += sym => _host.OpenSymbolInTrade(_isCryptoMode ? "crypto" : "tradfi", sym);
        var mktPulseBody = new DockPanel();
        DockPanel.SetDock(idxRow, Dock.Top);
        mktPulseBody.Children.Add(idxRow);
        var hmWrap = new Border { Padding = new Thickness(UiScale.Unit, 0, UiScale.Unit, UiScale.Unit), Child = _miniHeatmap };
        mktPulseBody.Children.Add(hmWrap);
        _pMarketPulse = MakeCustomPulsePane(_pulseTitle, btnAllMkt, mktPulseBody);

        _gridSig.SetColumns(
            new("代码", 0, 1, GridColKind.Symbol),
            new("排名", 68, kind: GridColKind.Numeric, align: GridColAlign.Center),
            new("评分", 100, kind: GridColKind.Numeric),
            new("基本面 / 动量", 0, 2.7f, GridColKind.Text));
        _gridSig.RowDoubleClicked += obj => { if (obj is SigRow s) _host.OpenSymbolInTrade(_isCryptoMode ? "crypto" : "tradfi", s.Sym); };
        AttachQuickWatchContextMenu(_gridSig, () => (_gridSig.SelectedData is SigRow s ? s.Sym : null, _isCryptoMode ? "crypto" : "tradfi"));
        AttachQuickWatchContextMenu(_gridPos, () => (_gridPos.SelectedData is PosRow p ? p.Sym : null, _gridPos.SelectedData is PosRow p2 ? p2.Market : (_isCryptoMode ? "crypto" : "tradfi")));

        _gridFills.SetColumns(
            new("时间", 66, kind: GridColKind.Numeric),
            new("代码", 72, kind: GridColKind.Symbol),
            new("方向", 48, kind: GridColKind.Badge, align: GridColAlign.Center),
            new("成交价", 72, kind: GridColKind.Numeric),
            new("成交额", 0, 1, GridColKind.Numeric));

        var tabs = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Gap };
        _detailTabs = new SaltRegion(tabs, "tabs");
        void Tab(string key, object label, Control detail)
        {
            var button = new Button { Content = label, Classes = { "workspace-tab" } };
            _detailTabs.Bind(button, () => SelectDetail(key));
            _details.Add(key, (button, detail));
            tabs.Children.Add(button);
            if (key != "weights") _detailStack.Children.Add(detail);
        }
        Tab("positions", _posPaneTitle, _gridPos);
        Tab("weights", "集中度", _barsRisk);
        Tab("signals", _signalCaption, _gridSig);
        Tab("fills", "最近成交", _gridFills);
        Tab("strategies", "策略状态", _stratStrip);

        var toolbar = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), Margin = new Thickness(UiScale.Unit, 0, UiScale.Section, 0) };
        toolbar.Children.Add(_detailTabs);
        Grid.SetColumn(_txtPosCnt, 1);
        _txtPosCnt.VerticalAlignment = VerticalAlignment.Center;
        toolbar.Children.Add(_txtPosCnt);
        _txtPosCnt.SizeChanged += (_, _) => ArrangeWeights();
        tabs.SizeChanged += (_, _) => ArrangeWeights();
        _detailsPane.Children.Add(toolbar);
        Grid.SetRow(_detailStack, 1);
        _detailsPane.Children.Add(_detailStack);

        Grid Pair(Control a, Control b)
        {
            var panel = new Grid { RowDefinitions = new RowDefinitions($"*,{UiScale.Gap},*") };
            panel.Children.Add(a);
            var divider = UiFactory.BentoSplitRow(UiScale.Gap);
            Grid.SetRow(divider, 1);
            panel.Children.Add(divider);
            Grid.SetRow(b, 2);
            panel.Children.Add(b);
            return panel;
        }
        _detailsPanel = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
        _detailsPanel.Children.Add(new Border { Classes = { "bento-pane" }, Child = _detailsPane });
        _detailsPanel.SizeChanged += (_, _) => ArrangeWeights();
        Grid.SetColumn(_weightsPanel, 1);
        _detailsPanel.Children.Add(_weightsPanel);
        _leftMain = Pair(_pChart, _detailsPanel);
        _rightCol = Pair(_pMarketPulse, _pRiskSide);
        _bodyGrid = new Grid { ColumnDefinitions = new ColumnDefinitions($"*,{UiScale.Gap},*") };
        _bodyGrid.Children.Add(_leftMain);
        _spBody = UiFactory.BentoSplitCol(UiScale.Gap);
        Grid.SetColumn(_spBody, 1);
        _bodyGrid.Children.Add(_spBody);
        Grid.SetColumn(_rightCol, 2);
        _bodyGrid.Children.Add(_rightCol);

        var root = new DockPanel { ClipToBounds = true };
        topBar.Margin = new Thickness(0, 0, 0, UiScale.Gap);
        DockPanel.SetDock(topBar, Dock.Top);
        root.Children.Add(topBar);
        DockPanel.SetDock(_metrics, Dock.Top);
        root.Children.Add(_metrics);
        root.Children.Add(_bodyGrid);
        Content = root;

        ApplyModeStyle();
        ApplyHomeLayout(HomeLayoutService.Current);
        HomeLayoutService.LayoutChanged += OnLayoutChanged;
        AttachedToVisualTree += (_, _) => LocaleService.LanguageChanged += UpdateLanguage;
        DetachedFromVisualTree += (_, _) => LocaleService.LanguageChanged -= UpdateLanguage;
        _host.AccountChanged += OnAccountChanged;
        _host.ChannelChanged += OnChannelChanged;
        DetachedFromVisualTree += (_, _) => _actionVersion++;
        _host.PrivacyMaskChanged += OnPrivacyChanged;
    }

    private void SelectDetail(string key)
    {
        if (!_details.TryGetValue(key, out var chosen) || !chosen.Button.IsVisible) return;
        bool changed = key != _activeDetail;
        _activeDetail = key;
        foreach (var (id, (button, view)) in _details)
        {
            button.Classes.Set("current", key == id);
            view.IsVisible = key == id;
        }
        _detailTabs.Refresh();
        _txtPosCnt.IsVisible = key is "positions" or "weights";
        ArrangeWeights();
        if (changed) MotionEngine.PlayPageEntrance(chosen.View);
    }

    private void ArrangeWeights()
    {
        // 同一份估值既可并排看，也可用集中度页签独占整行。
        double tabsWidth = _details.Values.Sum(pair => pair.Button.DesiredSize.Width) + (_details.Count - 1) * UiScale.Gap;
        bool beside = _activeDetail == "positions" && _detailsPanel.Bounds.Width >= UiScale.Expanded && _barsRisk.ItemCount > 0 &&
            _detailsPanel.Bounds.Width * 2 / 3 - UiScale.Gap >= tabsWidth + _txtPosCnt.DesiredSize.Width + UiScale.Group;
        if (beside && _weightsPanel.Child == null)
        {
            _detailStack.Children.Remove(_barsRisk);
            _weightsPanel.Child = _barsRisk;
        }
        else if (!beside && !_detailStack.Children.Contains(_barsRisk))
        {
            _weightsPanel.Child = null;
            _detailStack.Children.Add(_barsRisk);
        }
        _weightsPanel.IsVisible = beside;
        _detailsPanel.ColumnSpacing = beside ? UiScale.Gap : 0;
        _weightsPanel.Width = beside ? _detailsPanel.Bounds.Width / 3 : double.NaN;
        _barsRisk.IsVisible = beside || _activeDetail == "weights";
    }

    private void ApplyHomeLayout(HomeLayoutConfig cfg)
    {
        _details["positions"].Button.IsVisible = _details["weights"].Button.IsVisible = cfg.ShowPositions;
        _details["signals"].Button.IsVisible = _details["fills"].Button.IsVisible = cfg.ShowSignals;
        _details["strategies"].Button.IsVisible = cfg.ShowStrategies;
        var first = _details.FirstOrDefault(x => x.Value.Button.IsVisible).Key;
        if (first != null) SelectDetail(_details[_activeDetail].Button.IsVisible ? _activeDetail : first);

        bool left = cfg.ShowEquity || first != null;
        bool right = cfg.ShowHeatmap || cfg.ShowRiskCard;
        void Rows(Grid g, Control top, bool showTop, Control bottom, bool showBottom, bool swap, double share, int minTop, int minBottom)
        {
            int a = swap ? 2 : 0, b = 2 - a;
            Grid.SetRow(top, a);
            Grid.SetRow(bottom, b);
            top.IsVisible = showTop;
            bottom.IsVisible = showBottom;
            g.Children[1].IsVisible = showTop && showBottom;
            g.RowDefinitions[a].MinHeight = showTop ? minTop : 0;
            g.RowDefinitions[b].MinHeight = showBottom ? minBottom : 0;
            g.RowDefinitions[a].Height = showTop ? new GridLength(share, GridUnitType.Star) : new GridLength(0);
            g.RowDefinitions[b].Height = showBottom ? new GridLength(1, GridUnitType.Star) : new GridLength(0);
            g.RowDefinitions[1].Height = new GridLength(showTop && showBottom ? UiScale.Gap : 0);
        }
        Rows(_leftMain, _pChart, cfg.ShowEquity || !left && !right, _detailsPanel, first != null, cfg.SwapTopBottom, 1.85, 204, 144);
        Rows(_rightCol, _pMarketPulse, cfg.ShowHeatmap, _pRiskSide, cfg.ShowRiskCard, false, 1.85, 204, 144);
        _metrics.IsVisible = _pChart.IsVisible;
        _leftMain.IsVisible = left || !right;
        _rightCol.IsVisible = right;
        _spBody.IsVisible = left && right;
        int l = cfg.SwapLeftRight ? 2 : 0, r = 2 - l;
        Grid.SetColumn(_leftMain, l);
        Grid.SetColumn(_rightCol, r);
        _bodyGrid.ColumnDefinitions[l].MinWidth = _leftMain.IsVisible ? 590 : 0;
        _bodyGrid.ColumnDefinitions[r].MinWidth = right ? 314 : 0;
        _bodyGrid.ColumnDefinitions[l].Width = _leftMain.IsVisible ? new GridLength(16, GridUnitType.Star) : new GridLength(0);
        _bodyGrid.ColumnDefinitions[1].Width = new GridLength(left && right ? UiScale.Gap : 0);
        _bodyGrid.ColumnDefinitions[r].Width = right ? new GridLength(8, GridUnitType.Star) : new GridLength(0);
    }


    private void ShowLatencyBreakdownFlyout(Control anchor)
    {
        var snap = _host.Api.LatestTelemetry;
        var sp = new StackPanel { Spacing = UiScale.Gap, Width = 362 };
        var hdr = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
        hdr.Children.Add(new TextBlock { Text = "连接诊断", FontSize = UiScale.Label, FontWeight = FontWeight.SemiBold, VerticalAlignment = VerticalAlignment.Center });
        var badge = UiFactory.Badge(BackendEndpointService.IsLocalManaged ? "本机" : "远程", out _, "#609EFF", "#223B82F6");
        Grid.SetColumn(badge, 1); hdr.Children.Add(badge);
        sp.Children.Add(hdr);

        TextBlock RowMetric(string label, string val, string hex)
        {
            var g = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
            g.Children.Add(new TextBlock { Text = label, FontSize = UiScale.Caption, Classes = { "muted" }, VerticalAlignment = VerticalAlignment.Center });
            var tb = new TextBlock { Text = val, FontSize = UiScale.Caption, FontWeight = FontWeight.SemiBold, Classes = { "mono" }, Foreground = new SolidColorBrush(Color.Parse(hex)), VerticalAlignment = VerticalAlignment.Center };
            Grid.SetColumn(tb, 1); g.Children.Add(tb);
            sp.Children.Add(g);
            return tb;
        }

        string ColFor(long ms, long ok, long warn) => ms <= 0 ? "#94A3B8" : (ms <= ok ? "#22C55E" : (ms <= warn ? "#F59E0B" : "#EF4444"));
        string TimeText(long t) => t > 0 ? $"{t} ms" : "—";
        var tbEng = RowMetric("引擎往返  ·  最近一次 / 中位数", $"{TimeText(snap.EngineRttMs)} / {TimeText(snap.EngineP50Ms)}", ColFor(snap.EngineRttMs, 30, 120));
        long ms = ProbeMs;
        string endpoint = _isCryptoMode ? "交易所公开接口" : Venue == "schwab" ? "嘉信匿名接口" : "券商接口";
        endpoint += " · " + LocaleService.Tr("预热后中位数");
        var latency = RowMetric(endpoint, TimeText(ms), ColFor(ms, 100, 500));
        var first = RowMetric("首个请求", _probes.TryGetValue(Venue, out var previous) ? TimeText(previous.First) : "—", "#94A3B8");
        _ = ProbeVenueAsync(latency, first);
        RowMetric("资产读取", TimeText(AssetMs), ColFor(AssetMs, 1000, 3000));
        RowMetric("行情请求", TimeText(snap.MarketFeedMs), ColFor(snap.MarketFeedMs, 500, 1500));
        RowMetric("下单与预检请求", TimeText(snap.VenueExecMs), ColFor(snap.VenueExecMs, 500, 1500));
        RowMetric("研究请求", TimeText(snap.LastResearchMs), ColFor(snap.LastResearchMs, 1000, 5000));

        var slaHint = new Border
        {
            CornerRadius = UiScale.Small,
            Padding = new Thickness(9, 6),
            Background = new SolidColorBrush(Color.Parse("#183B82F6")),
            Child = new TextBlock
            {
                Text = "首次请求单列，随后三次取中位数。嘉信匿名请求可能返回 401。资产读取和下单单独计时。",
                FontSize = UiScale.Micro,
                Classes = { "muted" },
                TextWrapping = TextWrapping.Wrap,
                LineHeight = 15,
            },
        };
        sp.Children.Add(slaHint);

        var benchOut = new TextBlock { Text = "外部测速由当前引擎访问已支持的交易渠道", FontSize = UiScale.Caption, Classes = { "caption" }, TextWrapping = TextWrapping.Wrap };
        var btnRow = new Grid { ColumnDefinitions = new ColumnDefinitions("*,6,*") };
        var bPing = new Button { Content = "测试引擎", Classes = { "ghost" }, Padding = UiScale.SegmentPadding, FontSize = UiScale.Caption, HorizontalAlignment = HorizontalAlignment.Stretch };
        bPing.Click += async (_, _) =>
        {
            var r = await _host.Api.GetAsync("/api/ping", suppressAuthEvent: true, timeoutSec: 5);
            if (r.Ok) tbEng.Text = $"{TimeText(r.LatencyMs)} / {TimeText(_host.Api.LatestTelemetry.EngineP50Ms)}";
            benchOut.Text = r.Ok ? $"引擎已响应  ·  {TimeText(r.LatencyMs)}" : "引擎未返回有效响应";
        };
        var bBench = new Button { Content = "测试外部渠道", Classes = { "primary" }, Padding = UiScale.SegmentPadding, FontSize = UiScale.Caption, HorizontalAlignment = HorizontalAlignment.Stretch };
        Grid.SetColumn(bPing, 0); Grid.SetColumn(bBench, 2);
        btnRow.Children.Add(bPing); btnRow.Children.Add(bBench);
        sp.Children.Add(btnRow);
        sp.Children.Add(benchOut);

        var card = new Border { CornerRadius = UiScale.Medium, BorderThickness = new Thickness(0), Padding = new Thickness(14, 12), Child = sp };
        card.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfacePopupGlassBrush"));

        var theme = new Avalonia.Styling.ControlTheme(typeof(FlyoutPresenter));
        theme.Setters.Add(new Avalonia.Styling.Setter(FlyoutPresenter.BackgroundProperty, Brushes.Transparent));
        theme.Setters.Add(new Avalonia.Styling.Setter(FlyoutPresenter.BorderThicknessProperty, new Thickness(0)));
        theme.Setters.Add(new Avalonia.Styling.Setter(FlyoutPresenter.PaddingProperty, new Thickness(0)));
        var fl = new Flyout { VerticalOffset = UiScale.Unit, Placement = PlacementMode.BottomEdgeAlignedLeft, FlyoutPresenterTheme = theme, Content = card };
        fl.Opened += (_, _) => NativeWindowChrome.ApplyWin11PopupAcrylic(card);
        bBench.Click += (_, _) =>
        {
            fl.Hide();
            _host.NavigateToSettingsSection("market-timing");
        };
        fl.ShowAt(anchor);
    }

    private void ShowLayoutCustomizerFlyout(Control anchor)
    {
        var cfg = HomeLayoutService.Current;
        var sp = new StackPanel { Spacing = UiScale.Gap, Width = 286 };
        sp.Children.Add(new TextBlock { Text = "总览布局", FontSize = UiScale.Body, FontWeight = FontWeight.SemiBold });

        var presetRow = new Grid { ColumnDefinitions = new ColumnDefinitions("*,6,*,6,*") };
        Button PresetBtn(string lbl, string key)
        {
            var b = new Button { Content = lbl, Classes = { cfg.Preset == key ? "primary" : "ghost" }, Padding = new Thickness(6, 4), FontSize = UiScale.Caption, HorizontalAlignment = HorizontalAlignment.Stretch };
            b.Click += (_, _) => { HomeLayoutService.ApplyPreset(key); _host.Toast($"已切换工作区预设：{lbl}", "ok"); };
            return b;
        }
        var bP1 = PresetBtn("标准", "all_in_one");
        var bP2 = PresetBtn("盘中", "intraday_radar");
        var bP3 = PresetBtn("净值", "clean_equity");
        Grid.SetColumn(bP1, 0); Grid.SetColumn(bP2, 2); Grid.SetColumn(bP3, 4);
        presetRow.Children.Add(bP1); presetRow.Children.Add(bP2); presetRow.Children.Add(bP3);
        sp.Children.Add(presetRow);

        var sep = new Border { Height = 1, Margin = new Thickness(0, 2) };
        sep.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
        sp.Children.Add(sep);

        CheckBox MakeModChk(string label, bool val, Action<bool> setter)
        {
            var cb = new CheckBox { Content = label, IsChecked = val, FontSize = UiScale.Caption };
            cb.IsCheckedChanged += (_, _) => { setter(cb.IsChecked == true); HomeLayoutService.SaveAndNotify(); };
            return cb;
        }
        sp.Children.Add(MakeModChk("策略与任务", cfg.ShowStrategies, v => cfg.ShowStrategies = v));
        sp.Children.Add(MakeModChk("组合净值走势曲线", cfg.ShowEquity, v => cfg.ShowEquity = v));
        sp.Children.Add(MakeModChk("风险指标与红线余量", cfg.ShowRiskCard, v => cfg.ShowRiskCard = v));
        sp.Children.Add(MakeModChk("持仓明细与风险贡献", cfg.ShowPositions, v => cfg.ShowPositions = v));
        sp.Children.Add(MakeModChk("三大指数与 12 板块热力图", cfg.ShowHeatmap, v => cfg.ShowHeatmap = v));
        sp.Children.Add(MakeModChk("优选信号与最近成交", cfg.ShowSignals, v => cfg.ShowSignals = v));

        var sep2 = new Border { Height = 1, Margin = new Thickness(0, 2) };
        sep2.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
        sp.Children.Add(sep2);

        sp.Children.Add(MakeModChk("左右主副工作区互换", cfg.SwapLeftRight, v => cfg.SwapLeftRight = v));
        sp.Children.Add(MakeModChk("净值区与持仓区上下互换", cfg.SwapTopBottom, v => cfg.SwapTopBottom = v));

        var card = new Border
        {
            CornerRadius = UiScale.Medium,
            BorderThickness = new Thickness(0),
            Padding = new Thickness(14, 12),
            Child = sp,
        };
        card.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfacePopupGlassBrush"));

        var theme = new Avalonia.Styling.ControlTheme(typeof(FlyoutPresenter));
        theme.Setters.Add(new Avalonia.Styling.Setter(FlyoutPresenter.BackgroundProperty, Brushes.Transparent));
        theme.Setters.Add(new Avalonia.Styling.Setter(FlyoutPresenter.BorderThicknessProperty, new Thickness(0)));
        theme.Setters.Add(new Avalonia.Styling.Setter(FlyoutPresenter.PaddingProperty, new Thickness(0)));

        var fly = new Flyout { VerticalOffset = UiScale.Unit, Placement = PlacementMode.BottomEdgeAlignedRight, FlyoutPresenterTheme = theme, Content = card };
        fly.Opened += (_, _) => NativeWindowChrome.ApplyWin11PopupAcrylic(card);
        fly.ShowAt(anchor);
    }

    private void AttachQuickWatchContextMenu(Control target, Func<(string? Sym, string Market)> pick)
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
                if (inWatch) { WatchlistService.Remove(mkt, sym); _host.Toast($"已从自选栏移除 {sym}", "info"); }
                else { WatchlistService.AddOrPin(mkt, sym, pin: false); _host.Toast($"已加入自选栏：{sym}", "ok"); }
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

    private readonly List<(TextBlock Label, string Stock, string Contract)> _riskLabels = [];

    private Grid MakeKvRow(string k, TextBlock v, string? contract = null)
    {
        var g = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*") };
        var tk = new TextBlock { Text = k, FontSize = UiScale.Body, Classes = { "muted" }, VerticalAlignment = VerticalAlignment.Center };
        if (contract != null) _riskLabels.Add((tk, k, contract));
        Grid.SetColumn(tk, 0); Grid.SetColumn(v, 1);
        g.Children.Add(tk); g.Children.Add(v);
        return g;
    }

    private static StackPanel MakeMiniMeter(string label, TextBlock valTxt, ProgressBar bar)
    {
        var sp = new StackPanel { Spacing = UiScale.Unit, Margin = new Thickness(0, 1, 0, 3) };
        var row = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
        row.Children.Add(new TextBlock { Text = label, FontSize = UiScale.Caption, Classes = { "caption" } });
        Grid.SetColumn(valTxt, 1);
        row.Children.Add(valTxt);
        sp.Children.Add(row);
        // 预留轨道高度，隐藏其中一条时两边的数值仍在同一基线上。
        bar.MinWidth = 0;
        sp.Children.Add(new Border { Height = UiScale.Unit, Child = bar });
        return sp;
    }

    private static Button MakeStrategyCard(string title, out TextBlock valTxt, out TextBlock subTxt, out TextBlock badgeTxt, Action onClick)
    {
        var grid = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), RowDefinitions = new RowDefinitions("Auto,Auto"), RowSpacing = UiScale.Unit, ColumnSpacing = UiScale.Gap };
        grid.Children.Add(new TextBlock { Text = title, FontSize = UiScale.Caption, FontWeight = FontWeight.SemiBold });
        badgeTxt = new TextBlock { Text = "待同步", FontSize = UiScale.Caption, Classes = { "caption" }, HorizontalAlignment = HorizontalAlignment.Right };
        Grid.SetColumn(badgeTxt, 1);
        grid.Children.Add(badgeTxt);
        valTxt = new TextBlock { Text = "--", FontSize = UiScale.Body, Classes = { "mono" }, FontWeight = FontWeight.SemiBold };
        subTxt = new TextBlock { Text = "等待数据", FontSize = UiScale.Caption, Classes = { "muted" }, TextTrimming = TextTrimming.CharacterEllipsis, VerticalAlignment = VerticalAlignment.Center };
        var body = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*"), ColumnSpacing = UiScale.Gap };
        Grid.SetColumn(subTxt, 1);
        body.Children.Add(valTxt);
        body.Children.Add(subTxt);
        Grid.SetRow(body, 1);
        Grid.SetColumnSpan(body, 2);
        grid.Children.Add(body);
        var card = new Button
        {
            Classes = { "ghost" }, HorizontalAlignment = HorizontalAlignment.Stretch,
            HorizontalContentAlignment = HorizontalAlignment.Stretch,
            Padding = UiScale.TabPadding, Content = grid,
        };
        card.Click += (_, _) => onClick();
        return card;
    }

    private static Border MakeCustomPulsePane(TextBlock titleTb, Control rightCtrl, Control body)
    {
        var g = new Grid { RowDefinitions = new RowDefinitions("36,*") };
        var hg = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), VerticalAlignment = VerticalAlignment.Center };
        Grid.SetColumn(titleTb, 0);
        rightCtrl.VerticalAlignment = VerticalAlignment.Center;
        Grid.SetColumn(rightCtrl, 1);
        hg.Children.Add(titleTb); hg.Children.Add(rightCtrl);
        var hdr = new Border { Classes = { "pane-header" }, Child = hg };
        Grid.SetRow(hdr, 0); Grid.SetRow(body, 1);
        g.Children.Add(hdr); g.Children.Add(body);
        return new Border { Classes = { "bento-pane" }, Child = g };
    }

    private Border MakeMiniIdxTile(int slotIdx, string label, out TextBlock lblTxt, out TextBlock pxTxt, out TextBlock chgTxt)
    {
        lblTxt = new TextBlock { Text = label, FontSize = UiScale.Caption, Classes = { "caption" } };
        pxTxt = new TextBlock { Text = "--", FontSize = UiScale.Label, FontWeight = FontWeight.SemiBold, Classes = { "mono" } };
        chgTxt = new TextBlock { Text = "--", FontSize = UiScale.Caption, FontWeight = FontWeight.SemiBold, Classes = { "mono", "muted" } };
        var sp = new Grid { ColumnDefinitions = new ColumnDefinitions("1.2*,*,0.8*"), ColumnSpacing = UiScale.Unit };
        Grid.SetColumn(pxTxt, 1);
        Grid.SetColumn(chgTxt, 2);
        pxTxt.HorizontalAlignment = chgTxt.HorizontalAlignment = HorizontalAlignment.Right;
        lblTxt.VerticalAlignment = pxTxt.VerticalAlignment = chgTxt.VerticalAlignment = VerticalAlignment.Center;
        sp.Children.Add(lblTxt);
        sp.Children.Add(pxTxt);
        sp.Children.Add(chgTxt);

        var btn = new Button
        {
            Content = sp,
            Background = Brushes.Transparent,
            BorderThickness = new Thickness(0),
            Height = UiScale.DenseRow,
            Padding = UiScale.SegmentPadding,
            HorizontalAlignment = HorizontalAlignment.Stretch,
            HorizontalContentAlignment = HorizontalAlignment.Stretch,
            Cursor = new Avalonia.Input.Cursor(Avalonia.Input.StandardCursorType.Hand),
        };
        btn.Click += (_, _) => _host.OpenSymbolInTrade(_isCryptoMode ? "crypto" : "tradfi", _miniIdxSyms[slotIdx]);

        return new Border { Child = btn };
    }

    public void ApplyTheme(bool isLight, bool isGlass = true)
    {
        _equityChart.IsGlassBackdrop = isGlass;
        _equityChart.IsLightTheme = isLight;
        _miniHeatmap.IsGlassBackdrop = isGlass;
        _miniHeatmap.IsLightTheme = isLight;
        _barsRisk.IsLightTheme = isLight;
        ApplyModeStyle();
    }

    public void ApplyFont(string cssFont) => _equityChart.ApplyFont(cssFont);

    private void UpdateLanguage(string language)
    {
        if (Avalonia.Threading.Dispatcher.UIThread.CheckAccess()) OnLocaleChanged();
        else Avalonia.Threading.Dispatcher.UIThread.Post(OnLocaleChanged);
    }

    public void OnLocaleChanged()
    {
        ApplyModeStyle();
        UpdateLatencyBadge();
        LocaleService.ApplyToTree(this);
        RenderActiveMarketPulse();
        UpdateLatencyBadge();
        _miniHeatmap.InvalidateVisual();
        _equityChart.InvalidateVisual();
        _barsRisk.InvalidateVisual();
        _gridPos.InvalidateVisual();
        _gridSig.InvalidateVisual();
        _gridFills.InvalidateVisual();
    }

    private void SwitchMarketInstant(bool cryptoMode)
    {
        if (_isCryptoMode == cryptoMode) return;
        _isCryptoMode = cryptoMode;
        _brokerHint = "";
        _actionVersion++;
        _pulseVersion++;
        _pulse = null;
        UpdateSchedule();
        ApplyModeStyle();
        // 取消上一市场的滚动数值，防止在两个账户之间插值。
        MotionEngine.CancelNumericValue(_txtEquity);
        MotionEngine.CancelNumericValue(_txtCash);
        MotionEngine.CancelNumericValue(_txtRet);
        if (!_homeHydratedOnce) HydrateFromCacheSync();
        RenderActiveStatus();
        RenderActiveMarketPulse();
        RenderStrategyCards(_lastTradfiStatus, _lastPredOverview, _lastAutopilot);
        UpdateLatencyBadge();
        _ = ProbeVenueAsync();
        if (Spot && !BrokerOnly) _ = ReadBrokerAsync();
        MotionEngine.PlayTabCrossFade(_bodyGrid, cryptoMode ? 10 : -10);
        // 15s 新鲜度节流：若双域刚同步过，切来切去 0 网络开销；过期则后台静默拉取最新
        if (!cryptoMode && _stockIssue == "无匹配账本" || (DateTime.UtcNow - _lastNetRefreshUtc) >= TimeSpan.FromSeconds(15))
            _ = RefreshAsync(silent: true);
        else if (TopLevel.GetTopLevel(this) != null)
            _ = RefreshMarketPulseAsync(true);
    }

    private long AssetMs => _assetReads.TryGetValue(_isCryptoMode ? _host.Accounts.Crypto : _host.Accounts.Stock, out var read) &&
        DateTime.UtcNow - read.At < TimeSpan.FromMinutes(2) ? read.Ms : -1;

    private long ProbeMs => _probes.TryGetValue(Venue, out var sample) && DateTime.UtcNow - sample.At < TimeSpan.FromMinutes(2) ? sample.Ms : -1;

    private void UpdateLatencyBadge()
    {
        DisplayLatency(_latDot, _txtLatency, ProbeMs, _isCryptoMode);
        ToolTip.SetTip(_latBtn, LocaleService.Tr(Venue == "schwab" ? "嘉信匿名接口 · 可能返回 401" : "点击复测接口往返耗时"));
    }

    internal static void DisplayLatency(Avalonia.Controls.Shapes.Ellipse dot, TextBlock text, long ms, bool crypto, bool book = false)
    {
        dot.Fill = text.Foreground = UiFactory.ResBrush(ms <= 0 ? "TextSecondaryBrush" :
            ms < 300 ? "GainBrush" : "WarnBrush", "#94A3B8");
        string source = LocaleService.Tr(book ? "行情" : crypto ? "交易所接口" : "券商接口");
        text.Text = source + (ms > 0 ? $" {ms} ms" : " —");
    }

    internal static void WatchLatency(Button button, Func<bool> enabled, Func<Task> sample)
    {
        var timer = new Avalonia.Threading.DispatcherTimer { Interval = TimeSpan.FromMilliseconds(500) };
        timer.Tick += (_, _) =>
        {
            if (enabled() && UiActivityGate.IsHostShown(button)) _ = sample();
        };
        button.AttachedToVisualTree += (_, _) => timer.Start();
        button.DetachedFromVisualTree += (_, _) => timer.Stop();
    }

    private async Task ProbeVenueAsync(TextBlock? label = null, TextBlock? first = null)
    {
        var venue = Venue;
        if (!_host.PublicStreamsEnabled) return;
        if (label == null && _probes.TryGetValue(venue, out var sample) &&
            sample.Ms <= 0 && DateTime.UtcNow - sample.At < TimeSpan.FromSeconds(5)) return;
        if (!_probing.Add(venue)) return;
        if (label != null) label.Text = "测速中";
        UpdateLatencyBadge();
        try
        {
            long initial = -1;
            var elapsed = label == null ? await MeasureVenueAsync(venue) : await MeasureVenueAsync(venue, ms =>
            {
                initial = ms;
                if (first != null) first.Text = ms > 0 ? $"{ms} ms" : "—";
            });
            if (!_host.PublicStreamsEnabled) return;
            _probes[venue] = (DateTime.UtcNow, elapsed, label == null ? _probes.GetValueOrDefault(venue).First : initial);
            if (label != null) label.Text = elapsed > 0 ? $"{elapsed} ms" : "未测得";
        }
        finally { _probing.Remove(venue); UpdateLatencyBadge(); }
    }

    internal static async Task<long> MeasureVenueAsync(string venue, Action<long>? first = null)
    {
        string? url = venue switch
        {
            "schwab" => "https://api.schwabapi.com/marketdata/v1/markets",
            "okx" => "https://www.okx.com/api/v5/public/time",
            "bybit" => "https://api.bybit.com/v5/market/time",
            "bitget" => "https://api.bitget.com/api/v2/public/time",
            "gateio" => "https://api.gateio.ws/api/v4/spot/time",
            "kucoin" => "https://api.kucoin.com/api/v1/timestamp",
            "hyperliquid" => "https://api.hyperliquid.xyz/info",
            "binance_futures" => "https://fapi.binance.com/fapi/v1/ping",
            "polymarket" => "https://clob.polymarket.com/time",
            "binance" => "https://api.binance.com/api/v3/ping",
            _ => null,
        };
        if (url == null) return -1;
        // 首次请求包含连接协商，后续三次用于测量已有连接的往返。
        var initial = await ProbeOnceAsync(venue, url);
        if (first == null) return initial;
        first(initial);
        if (initial <= 0) return -1;
        var times = new List<long>(3);
        for (int i = 0; i < 3; i++)
        {
            var elapsed = await ProbeOnceAsync(venue, url);
            if (elapsed <= 0) return -1;
            times.Add(elapsed);
        }
        times.Sort();
        return times[1];
    }

    private static async Task<long> ProbeOnceAsync(string venue, string url)
    {
        try
        {
            using var request = new System.Net.Http.HttpRequestMessage(System.Net.Http.HttpMethod.Get, url);
            request.Headers.CacheControl = new() { NoCache = true, NoStore = true };
            if (venue == "hyperliquid")
            {
                request.Method = System.Net.Http.HttpMethod.Post;
                request.Content = new System.Net.Http.StringContent("{\"type\":\"meta\"}", System.Text.Encoding.UTF8, "application/json");
            }
            var sw = System.Diagnostics.Stopwatch.StartNew();
            string pin = MarketProxy.Read();
            using var response = await PingClient(pin).SendAsync(request, System.Net.Http.HttpCompletionOption.ResponseHeadersRead);
            if (pin != MarketProxy.Read()) return -1;
            if (response.Headers.Age > TimeSpan.Zero) return -1;
            if (response.IsSuccessStatusCode || venue == "schwab" && response.StatusCode == System.Net.HttpStatusCode.Unauthorized)
                return (long)Math.Ceiling(sw.Elapsed.TotalMilliseconds);
        }
        catch (Exception ex) when (ex is System.Net.Http.HttpRequestException or OperationCanceledException or System.IO.IOException or ObjectDisposedException) { }
        return -1;
    }

    private JsonElement GetActiveDomainStatus()
    {
        var status = _isCryptoMode ? _lastCryptoStatus : _lastTradfiStatus;
        return Spot || Source != "auto" && Source != AccountScope.StockMode(status) ? default : status;
    }

    private void RenderActiveStatus() => RenderStatus(GetActiveDomainStatus(), _lastCryptoOmni);

    private void ApplyModeStyle()
    {
        UpdateSourceTabs();
        _markets.Select(_isCryptoMode ? "crypto" : "stocks");
        _detailTabs.Refresh();
        _pulseTitle.Text = _isCryptoMode ? "主流币种" : "指数基金与板块";
        _posPaneTitle.Text = _isCryptoMode
            ? LocaleService.T("加密持仓", "Crypto Holdings · Dbl-Click")
            : LocaleService.T("美股持仓", "US Portfolio Holdings · Dbl-Click");
        _signalCaption.Text = _isCryptoMode ? "加密信号" : "多因子信号";
    }

    private bool _homeHydratedOnce;
    private int _homeVersion, _pulseVersion;
    private QuoteBatch? _pulse;

    public void HydrateFromCacheSync()
    {
        if (_homeHydratedOnce) return;
        // 验证会话和渠道前只画空状态。账户只由后续匹配的响应填充。
        RenderActiveStatus();
        RenderActiveMarketPulse();
        RenderStrategyCards(_lastTradfiStatus, _lastPredOverview, _lastAutopilot);
        UpdateSchedule();
    }

    internal void ResetAccounts()
    {
        _live.Update(default);
        _homeVersion++;
        _actionVersion++;
        _pulseVersion++;
        _brokerEquity.Clear();
        _assetReads.Clear();
        _nextStockRead = default;
        _stockPaper = _lastStockResponse = default;
        _brokerHint = _stockIssue = _cryptoIssue = "";
        _brokerSnapshot = _paperPerps = _lastTradfiStatus = _lastCryptoStatus = _lastCryptoOmni = _lastPredOverview = _lastAutopilot = default;
        _lastNetRefreshUtc = DateTime.MinValue;
        _probes.Clear();
        _pulse = null;
        _homeHydratedOnce = false;
        HydrateFromCacheSync();
        UpdateLatencyBadge();
    }

    public async Task RefreshAsync(bool silent = false)
    {
        int version = ++_homeVersion;
        var accounts = _host.Accounts;
        bool Current() => _homeVersion == version && accounts == _host.Accounts;
        async Task<JsonElement> Read(string path, int seconds = 6)
        {
            var response = await _host.Api.GetSwrAsync(path, TimeSpan.FromSeconds(seconds), !silent, suppressAuthEvent: true, timeoutSec: 12);
            return response.Ok && response.Data.GetBool("ok", true) ? response.Data : default;
        }

        async Task LoadStock()
        {
            var data = await Read(accounts.StatusUrl());
            if (!Current()) return;
            var paper = _host.PrivacyMasked ? default : await accounts.ReadPaperAsync(_host.Api, data, !silent);
            if (!Current()) return;
            _stockPaper = _host.PrivacyMasked ? default : paper;
            _lastStockResponse = data;
            _stockIssue = accounts.StatusIssue(data);
            _lastTradfiStatus = _stockIssue.Length == 0 ? data : default;
            // 券商快照单独展示，不交给策略、调度或交易授权。
            bool sameVenue = MarketChannel.Normalize(data.GetObj("system").GetStr("venue")) == accounts.Stock;
            _brokerSnapshot = sameVenue && _stockIssue is "" or "无匹配账本"
                ? _host.ReadStock(data) : default;
            var health = data.GetObj("system").GetObj("schwab_token_health");
            bool missing = sameVenue && accounts.Stock == "schwab" && HomeLayoutService.Current.StockSource != "paper"
                && (_stockIssue == "无匹配账本" || HomeLayoutService.Current.StockSource == "live" && !IsLive(_lastTradfiStatus))
                && _brokerSnapshot.ValueKind != JsonValueKind.Object && data.GetObj("risk_radar").ValueKind != JsonValueKind.Object;
            bool stale = sameVenue && accounts.Stock == "schwab" && BrokerOnly &&
                DateTimeOffset.TryParse(_brokerSnapshot.GetStr("generated_utc"), out var stamp) && DateTimeOffset.UtcNow - stamp > TimeSpan.FromMinutes(1);
            bool expiring = health.GetStr("status") == "expiring_soon" && health.GetDouble("hours_remaining") > 0;
            if (_isCryptoMode) { UpdateSchedule(); return; }
            if (missing && AccountScope.StockIssue(data) == "未授权")
                _brokerHint = "嘉信理财尚未授权，请先连接券商";
            else if (missing && AccountScope.StockIssue(data) == "需重新授权")
                _brokerHint = "嘉信理财需要重新登录，请在券商设置中完成授权";
            else if ((missing || stale) && !_host.PrivacyMasked && _readBroker.IsEnabled &&
                MarketChannel.Confirmed(health, "configured") && (expiring || ExecutionAuthorization.Flag(health, "needs_reauth") == false) &&
                health.GetDouble("hours_remaining") > 0 && DateTime.UtcNow >= _nextStockRead)
            {
                _nextStockRead = DateTime.UtcNow.AddMinutes(1);
                _brokerHint = "正在读取嘉信理财只读持仓…";
                _ = ReadBrokerAsync();
            }
            RenderActiveStatus();
            UpdateSchedule();
        }

        async Task LoadCrypto()
        {
            var result = await Task.WhenAll(Read(accounts.StatusUrl(true)), Read(accounts.CryptoUrl), Read("/api/settings"));
            if (!Current()) return;
            var config = result[2].GetObj("config");
            _live.Update(config);
            _cryptoIssue = accounts.StatusIssue(result[0], true);
            _lastCryptoStatus = _cryptoIssue.Length == 0 ? result[0] : default;
            _lastCryptoOmni = accounts.MatchesCrypto(result[1]) ? result[1] : default;

            // 永续模拟独立记账。只接受本轮同渠道的模拟快照，排除未运行的默认初始金额。
            var paper = _lastCryptoOmni.GetObj("alpha_x");
            bool SamePaper(JsonElement cfg) => MarketChannel.Normalize(cfg.GetStr("venue")) == accounts.Crypto
                && cfg.GetStr("execution_mode") == "paper";
            bool paperStatus = AccountScope.StockMode(result[0]) == "paper"
                && (accounts.MatchesStatus(result[0], true) || result[0].GetStr("account_source") == "unavailable"
                    && SamePaper(result[0].GetObj("system")));
            _paperPerps = paperStatus && SamePaper(config) && SamePaper(_lastCryptoOmni.GetObj("config"))
                && SamePaper(paper) && paper.GetDouble("equity_usd").HasValue ? paper : default;
            if (_isCryptoMode) { RenderActiveStatus(); UpdateLatencyBadge(); }
            UpdateSchedule();
        }

        async Task LoadSummary()
        {
            var result = await Task.WhenAll(Read("/api/prediction/overview", 20), Read("/api/autopilot/center"));
            if (!Current()) return;
            _lastPredOverview = result[0];
            _lastAutopilot = result[1];
            UpdateSchedule();
        }

        if (Spot && !BrokerOnly && !_homeHydratedOnce) _ = ReadBrokerAsync();
        _ = ProbeVenueAsync();
        var pulse = RefreshMarketPulseAsync(silent);
        await Task.WhenAll(LoadStock(), LoadCrypto(), LoadSummary());
        if (Current())
        {
            _homeHydratedOnce = true;
            _lastNetRefreshUtc = DateTime.UtcNow;
            RenderStrategyCards(_lastTradfiStatus, _lastPredOverview, _lastAutopilot);
        }
        await pulse;
    }

    private async Task RefreshMarketPulseAsync(bool silent)
    {
        int version = ++_pulseVersion;
        var source = _host.Channel(Domain);
        var symbols = _isCryptoMode ? CompactCryptoSectors.Select(p => p.Sym)
            : CompactSectors.Select(p => p.Sym).Concat(["QQQ", "SPY", "DIA"]);
        var batch = await QuoteBatch.LoadAsync(_host, Domain, symbols, silent ? TimeSpan.FromSeconds(10) : TimeSpan.Zero);
        if (version != _pulseVersion || source != _host.Channel(Domain)) return;
        _pulse = batch;
        RenderActiveMarketPulse();
    }

    private void RenderActiveMarketPulse()
    {
        var source = _host.Channel(Domain);
        _pulseTitle.Tag = "keep_locale";
        _pulseTitle.Text = LocaleService.Tr(_isCryptoMode ? "主流币种" : "指数基金与板块") + "  ·  " + LocaleService.Tr(source.Name);
        if (source.Product is "spot" or "perpetual")
            _pulseTitle.Text += " " + LocaleService.Tr(source.Product == "spot" ? "现货" : "永续");
        if (_pulse?.FromCache == true) _pulseTitle.Text += "  ·  " + LocaleService.Tr("缓存");
        (double Px, double? Pct) Quote(string symbol) => _pulse?.Quotes.GetValueOrDefault(symbol) ?? default;
        _miniIdxSyms = _isCryptoMode ? ["BTCUSDT", "ETHUSDT", "SOLUSDT"] : ["QQQ", "SPY", "DIA"];
        string[] labels = _isCryptoMode ? ["比特币 BTC", "以太坊 ETH", "索拉纳 SOL"] : ["纳指 QQQ", "标普 SPY", "道指 DIA"];
        for (int i = 0; i < _miniIdxSyms.Length; i++)
        {
            var item = _miniIdxSlots[i];
            item.Lbl.Text = labels[i];
            var (price, change) = Quote(_miniIdxSyms[i]);
            MotionEngine.CancelNumericValue(item.Px);
            MotionEngine.CancelNumericValue(item.Chg);
            item.Px.Text = price > 0 ? (_isCryptoMode ? "" : "$") + QuoteDisplay.Price(price) : "—";
            item.Chg.Text = price > 0 ? QuoteDisplay.Change(change) : "—";
            item.Chg.Foreground = UiFactory.ResBrush(change switch { > 0 => "GainBrush", < 0 => "LossBrush", _ => "TextSecondaryBrush" });
        }
        _miniHeatmap.SetTiles((_isCryptoMode ? CompactCryptoSectors : CompactSectors).Select(entry =>
        {
            var (price, change) = Quote(entry.Sym);
            return new HeatmapTile(entry.Sym, LocaleService.Tr(entry.Name), price, change ?? 0, HasChange: price > 0 && change.HasValue);
        }));
    }

    private void RenderStrategyCards(JsonElement st, JsonElement pred, JsonElement auto)
    {
        if (HomeLayoutService.Current.StockSource is "live" or "paper" && HomeLayoutService.Current.StockSource != AccountScope.StockMode(st)) st = default;
        static string Dollars(double value) => $"${value:N2}";
        bool live = IsLive(st);
        bool killed = st.GetBool(false, "kill_switch") || st.GetPathBool(false, "status", "kill_switch");
        double? equity = live ? st.GetObj("live_ledger").GetDouble("equity") :
            st.GetObj("status").GetDouble("equity") ?? st.GetObj("paper_ledger").GetDouble("equity");
        ShowAmount(_stTradfiVal, equity, Dollars);
        int watch = st.GetObj("h19_watchlist").GetArr("holdings").Count;
        _stTradfiSub.Text = watch > 0 ? $"观察 {watch} 只" : "暂无观察名单";
        _stTradfiBadge.Text = killed ? "已停止" : live ? "实盘" : equity != null ? "模拟盘" : "待同步";
        _stTradfiBadge.Foreground = UiFactory.ResBrush(killed || live ? "LossBrush" : "TextSecondaryBrush", "#94A3B8");

        var ax = HomeLayoutService.Current.CryptoSource == "live" ? default : _paperPerps;
        ShowAmount(_stCryptoVal, ax.GetDouble("equity", "equity_usd"), Dollars);
        int? countOpen = ax.TryProp("positions", out var pos) ? pos.ValueKind switch
        {
            JsonValueKind.Object => pos.EnumerateObject().Count(), JsonValueKind.Array => pos.GetArrayLength(), _ => null,
        } : null;
        _stCryptoSub.Text = _host.PrivacyMasked ? "已隐匿" : countOpen != null ? $"持仓 {countOpen} 项" : "暂无持仓数据";
        _stCryptoBadge.Text = !_host.PrivacyMasked && ax.GetDouble("current_drawdown_pct") is double dd ? $"模拟回撤 {dd:0.00}%" : ax.ValueKind == JsonValueKind.Object ? "模拟盘" : "待同步";

        if (!_host.PrivacyMasked && AccountScope.PaperCheck(ax) is { Warn: true } warning)
            _stCryptoBadge.Text = warning.Label.EndsWith("滞后") ? "计算滞后" : warning.Label;

        var ledger = pred.GetObj("ledger");
        var stats = pred.GetObj("live_gate").GetObj("significance");
        double? brier = stats.GetDouble("model_brier_mean") ?? ledger.GetDouble("brier_score") ?? pred.GetObj("brier_guard").GetDouble("model_brier");
        double? count = stats.GetDouble("n");
        if (count == null && ledger.ValueKind == JsonValueKind.Object && ledger.TryGetProperty("settled", out var settled) && settled.ValueKind == JsonValueKind.Array)
            count = settled.GetArrayLength();
        ShowAmount(_stPredVal, ledger.GetDouble("equity_usd"), Dollars);
        _stPredSub.Text = brier != null ? $"布赖尔评分 {brier:F4}" : "等待评分";
        _stPredBadge.Text = pred.GetPathStr("", "config", "prediction_auto_enabled").ToLowerInvariant() switch
        {
            "true" => "自动", "false" => "手动", _ => "待同步",
        };
        if (count != null) _stPredBadge.Text += $"  ·  {count:0} 样本";
        _stAutoVal.Text = auto.TryProp("jobs", out var jobs) && jobs.ValueKind == JsonValueKind.Array
            ? $"{jobs.EnumerateArray().Count(job => job.GetStr("domain") == Domain)} 项任务" : "--";
        _stAutoSub.Text = _isCryptoMode ? "加密" : "美股";
        _stAutoBadge.Text = Switch(auto, "global_paused") == true ? "全局暂停" : Paused(auto) switch
        {
            true => "分区暂停", false when Switch(auto, "running") == true => "调度中", _ => "待同步",
        };
    }

    private static bool IsLive(JsonElement data) =>
        data.GetPathStr("", "system", "execution_mode").Trim().Equals("live", StringComparison.OrdinalIgnoreCase)
        || data.GetPathStr("", "status", "mode").Trim().Equals("live", StringComparison.OrdinalIgnoreCase);

    private void ShowAmount(TextBlock target, double? value, Func<double, string> format)
    {
        if (!_host.PrivacyMasked && value is double amount)
            MotionEngine.AnimateNumericValue(target, amount, format);
        else
        {
            MotionEngine.CancelNumericValue(target);
            target.Text = _host.MaskAmount("--");
        }
    }

    private void RenderStatus(JsonElement d, JsonElement cr)
    {
        if (BrokerOnly) d = default;
        bool isLive = IsLive(d);
        bool liveAuto = d.GetPathBool(false, "system", "live_auto_trade_enabled");
        // 实盘只认明确返回的实盘账本，策略的独立模拟资金也不能覆盖账户。
        bool perps = UsePaperPerps && !isLive;
        var ledger = SeparatePaper ? _stockPaper : perps ? _paperPerps : d.GetObj(isLive ? "live_ledger" : "paper_ledger");
        var status = isLive || perps || SeparatePaper ? ledger : d.GetObj("status");
        double? balance = perps ? ledger.GetDouble("equity_usd") : status.GetDouble("equity") ?? ledger.GetDouble("equity");
        double? cash = perps ? ledger.GetDouble("available_balance_usd") : status.GetDouble("cash_available", "cash") ?? ledger.GetDouble("cash");
        if (BrokerOnly)
        {
            status = Snapshot;
            ledger = default;
            balance = status.GetObj("account").GetDouble("liquidation_value_usd");
            cash = status.GetObj("account").GetDouble("cash_balance_usd");
        }
        _returnLabel.Text = BrokerOnly ? "持仓浮盈率" : "累计收益率";
        double? retPct = BrokerOnly ? status.GetObj("account").GetDouble("total_open_pnl_pct") : ledger.GetDouble("total_return_pct");
        if (retPct == null && balance is double current && ledger.GetDouble(perps ? "initial_capital_usd" : "initial_capital") is double initial && initial > 0)
            retPct = (current - initial) / initial * 100.0;
        double? maxDd = ledger.GetDouble("max_drawdown_pct");
        var radar = BrokerOnly ? Snapshot : isLive || perps ? ledger.GetObj("risk_radar") : d.GetObj("risk_radar");
        string riskGrade = radar.GetStr("grade");
        double? riskScore = radar.GetDouble("score");
        string regime = d.GetPathStr("--", "status", "market_regime");
        string surv = d.GetPathStr("--", "survival_discipline", "status");
        bool killed = d.GetBool(false, "kill_switch") || d.GetPathBool(false, "status", "kill_switch");
        string Amount(double v) => _isCryptoMode && !perps && !Spot ? $"{v:N2} USDT" : $"${v:N2}";
        ShowAmount(_txtEquity, balance, Amount);
        ShowAmount(_txtCash, cash, Amount);
        if (retPct is double ret && double.IsFinite(ret) && !_host.PrivacyMasked)
        {
            var brush = UiFactory.ResBrush(ret >= 0 ? "GainBrush" : "LossBrush", ret >= 0 ? "#22C55E" : "#EF4444");
            MotionEngine.AnimateNumericValue(_txtRet, ret, v => $"{v:+0.00;-0.00;0.00}%", brush);
        }
        else
        {
            MotionEngine.CancelNumericValue(_txtRet);
            _txtRet.Text = _host.MaskAmount("--");
            _txtRet.ClearValue(TextBlock.ForegroundProperty);
        }
        _txtRisk.Text = riskGrade.ToUpperInvariant() switch
        {
            "OK" => "正常", "WARN" or "WARNING" => "关注", "DANGER" or "CRITICAL" => "高风险",
            _ => riskGrade.Length > 0 ? riskGrade : riskScore?.ToString("0") ?? "--",
        };
        _txtRisk.Foreground = UiFactory.ResBrush(riskGrade.ToUpperInvariant() switch
        {
            "OK" => "GainBrush", "DANGER" or "CRITICAL" => "LossBrush", _ => "TextPrimaryBrush",
        }, "#94A3B8");

        bool hasMode = isLive || d.GetPathStr("", "system", "execution_mode") == "paper"
            || ledger.ValueKind == JsonValueKind.Object || d.GetPathStr("", "status", "mode") == "paper";
        _txtMode.Text = BrokerOnly ? "实盘只读" : isLive ? liveAuto ? "实盘自动" : "实盘账户" : perps ? "永续模拟" : hasMode ? "模拟盘" : StatusIssue.Length > 0 ? StatusIssue : "待同步";
        if (Source != "auto") _txtMode.Text = SeparatePaper && ledger.GetStr("market") == "tradfi" ? "终端模拟盘" : Source == "paper" ? "仅模拟盘" :
            !balance.HasValue && !_host.PrivacyMasked ? "实盘未接入" : Spot ? "现货实盘只读" : "实盘只读";
        if (!balance.HasValue && !_host.PrivacyMasked && !perps && !hasMode && !_isCryptoMode && Source != "paper")
            _txtMode.Text = _host.ReadingStock ? "读取中" : AccountScope.StockIssue(_lastStockResponse) ?? _host.StockReadError ?? (Source == "live" ? "实盘未接入" : _txtMode.Text);
        if (_readBroker.IsEnabled) _readBroker.Content = Spot ? "读取现货快照" : "读取券商快照";
        UpdateLatencyBadge();
        var follow = _txtMode.Text switch
        {
            "实盘只读" or "实盘自动" or "实盘账户" => "实盘",
            "模拟盘" or "永续模拟" => "模拟",
            _ => _txtMode.Text
        };
        _sourceButton.Content = Source == "auto" ? LocaleService.Tr("自动") + " · " + LocaleService.Tr(follow) : "自动";
        _txtMode.Foreground = UiFactory.ResBrush(isLive || BrokerOnly || Source == "live" ? "LossBrush" : "AccentBlueTextBrush", "#60A5FA");

        string venueId = d.GetPathStr(_isCryptoMode ? _host.ActiveCryptoVenue : _host.ActiveTradfiVenue, "system", "venue");
        var metaList = _isCryptoMode ? VenueBrandLogos.CryptoExchanges : VenueBrandLogos.UsBrokers;
        var matched = metaList.FirstOrDefault(m => string.Equals(m.Id, venueId, StringComparison.OrdinalIgnoreCase));
        _venueLogoSlot.Content = matched == null ? null : VenueBrandLogos.CreateBadge(matched, 18);
        string shortVenue = _isCryptoMode ? _host.Accounts.CryptoName : _host.Accounts.StockName;
        _txtVenueName.Text = shortVenue;
        ToolTip.SetTip(_venuePillBtn, !BrokerOnly && isLive && ledger.ValueKind != JsonValueKind.Object ? "账户不可用" : "交易渠道与凭据");

        string running = d.GetPathStr("", "status", "running").ToLowerInvariant();
        _txtRun.Text = killed ? "已紧急停止" : running switch { "true" => "运行中", "false" => "已暂停", _ => "--" };
        _txtRun.Foreground = UiFactory.ResBrush(killed ? "LossBrush" : running == "true" ? "GainBrush" : "TextSecondaryBrush", "#94A3B8");
        // 1. 净值曲线
        var vals = new List<double>();
        var lbls = new List<string>();
        void ReadPts(JsonElement arr)
        {
            foreach (var pt in arr.EnumerateArray())
            {
                double v = pt.ValueKind == JsonValueKind.Number ? pt.GetDouble() : pt.GetDouble("equity", "equity_usd", "value", "y") ?? double.NaN;
                vals.Add(v);
                string t = pt.GetStr("ts", "date", "t");
                if (DisplayClock.Parse(t) is { } instant)
                    t = instant.AtDisplayZone().ToString("MM-dd HH:mm");
                else if (t.Length >= 10 && t[4] == '-') t = t.Length >= 16 ? t[5..16].Replace('T', ' ') : t[5..10];
                lbls.Add(t);
            }
        }
        if (!BrokerOnly && !isLive && !perps && d.GetObj("curves").ValueKind == JsonValueKind.Object)
        {
            var curves = d.GetObj("curves");
            if (curves.TryGetProperty("paper_equity", out var pe) && pe.ValueKind == JsonValueKind.Array) ReadPts(pe);
            else if (curves.TryGetProperty("equity", out var ce) && ce.ValueKind == JsonValueKind.Array) ReadPts(ce);
        }
        if (vals.Count == 0 && ledger.ValueKind == JsonValueKind.Object &&
            ledger.TryGetProperty("equity_curve", out var points) && points.ValueKind == JsonValueKind.Array) ReadPts(points);
        if (!vals.Any(double.IsFinite)) { vals.Clear(); lbls.Clear(); }
        string updated = status.GetStr("updated_at", "updated_utc", "generated_utc");
        string stamp = DateTimeOffset.TryParse(updated, out var dt) ? dt.AtDisplayZone().ToString("MM-dd HH:mm") : "";
        if (_host.PrivacyMasked || !_isCryptoMode && _brokerSnapshot.ValueKind != JsonValueKind.Object) _brokerEquity.Clear();
        else if (Spot && balance is double spotNav) { vals.Add(spotNav); lbls.Add(stamp); }
        else if (BrokerOnly && balance is double nav && DateTimeOffset.TryParse(updated, out var observed))
        {
            _brokerEquity[observed] = nav;
            if (_brokerEquity.Count > 512) _brokerEquity.Remove(_brokerEquity.Keys.First());
            vals.AddRange(_brokerEquity.Values);
            lbls.AddRange(_brokerEquity.Keys.Select(t => t.AtDisplayZone().ToString("HH:mm:ss")));
        }
        if (SeparatePaper && vals.Count == 0 && balance is double paperNav)
        {
            vals.Add(paperNav);
            lbls.Add(stamp);
        }
        _values = _host.PrivacyMasked ? [] : vals;
        _dates = _host.PrivacyMasked ? [] : lbls;
        _updated = stamp;
        if (SeparatePaper && ledger.GetStr("market") == "tradfi") _updated = LocaleService.Tr("终端模拟 · 其他持仓按成本估值");
        _connectBroker.IsVisible = !_isCryptoMode && Source != "paper" && !_host.PrivacyMasked && !BrokerOnly && balance == null;
        _readBroker.IsVisible = (Spot || !_isCryptoMode && Source != "paper") && !_host.PrivacyMasked && (BrokerOnly || balance == null);
        DrawPerformance();

        // 2. 持仓明细（严格按当前 美股 / 加密 市场域隔离，绝不混入跨市场仓位）
        var posList = new List<PosRow>();
        if (!status.TryProp("positions", out var posMap)) ledger.TryProp("positions", out posMap);
        bool known = !_host.PrivacyMasked && (posMap.ValueKind == JsonValueKind.Object || (perps || BrokerOnly || SeparatePaper) && posMap.ValueKind == JsonValueKind.Array);
        _gridPos.SetColumnHeaders("代码", "数量", "成本", perps ? "标记价" : "现价", perps ? "名义价值" : "持仓市值", "浮动盈亏", "仓位占比");
        bool priced = known && balance > 0;
        if (known)
        {
            IEnumerable<(string Name, JsonElement Item)> holdings = posMap.ValueKind == JsonValueKind.Object
                ? posMap.EnumerateObject().Select(p => (p.Name, p.Value))
                : posMap.EnumerateArray().Select(p => (p.GetStr("symbol", "ticker"), p));
            foreach (var (name, item) in holdings)
            {
                if (perps && item.GetStrOr("venue", _host.ActiveCryptoVenue) != _host.ActiveCryptoVenue) continue;
                string symbol = perps ? item.GetStrOr("symbol", name) : name;
                bool crypto = Spot || symbol.EndsWith("USDT", StringComparison.OrdinalIgnoreCase) || symbol.EndsWith("USDC", StringComparison.OrdinalIgnoreCase);
                if (_isCryptoMode != crypto) continue;
                var qty = item.ValueKind == JsonValueKind.Number && item.TryGetDouble(out var n) ? n : item.GetDouble("qty", "quantity");
                if (qty is not double size || !double.IsFinite(size) || Math.Abs(size) <= 1e-8) continue;
                if (perps && item.GetStr("side", "direction").ToUpperInvariant() is "SHORT" or "SELL") size = -Math.Abs(size);
                var avg = item.GetDouble("avg_price", "entry_price");
                var px = perps ? item.GetDouble("mark_price") : item.GetDouble("last_price", "market_price", "price", "mark_price");
                var mv = item.GetDouble(perps ? "notional_usd" : BrokerOnly ? "market_value_usd" : "market_value") ?? size * px;
                var pnl = item.GetDouble("open_pnl_usd", "unrealized_pnl_usd", "unrealized_pnl", "pnl") ?? (BrokerOnly ? null : (px - avg) * size);
                double? weight = balance > 0 && mv != null ? Math.Abs(mv.Value) / balance.Value * 100.0 : null;
                if (weight == null) priced = false;
                posList.Add(new PosRow(symbol, crypto ? "crypto" : "tradfi", size,
                    avg ?? 0, px ?? 0, pnl, weight, mv));
            }
        }
        _gridPos.EmptyText = _host.PrivacyMasked ? "持仓已隐匿" : !known ? "暂无持仓数据" :
            perps && posList.Count == 0 ? AccountScope.EmptyPaperPositions(ledger) : "当前无持仓";
        _barsRisk.EmptyText = _host.PrivacyMasked ? "持仓已隐匿" : known && posList.Count == 0 ? "当前无持仓" : "等待持仓估值";
        _txtPosCnt.Text = known ? $"{LocaleService.Tr(_txtMode.Text)}  ·  {posList.Count}" : _txtMode.Text;
        _gridPos.SetRows(posList.Select(p => (
            (object)p,
            new[]
            {
                p.Sym, _host.MaskAmount(p.Qty.ToString("0.####")),
                p.Avg > 0 ? p.Avg.ToString("N2") : "--",
                p.Px > 0 ? p.Px.ToString("N2") : "--",
                _host.MaskAmount(p.Value is double value ? Math.Abs(value).ToString("N2") : "--"),
                _host.MaskAmount(p.Pnl?.ToString("+0.00;-0.00;0.00") ?? "--"),
                _host.MaskAmount(p.Wt?.ToString("0.0'%'") ?? "--"),
            },
            _host.PrivacyMasked ? 0 : Math.Min(100.0, p.Wt ?? 0),
            0)));

        double totalWt = posList.Sum(p => p.Wt ?? 0);
        double maxPosWt = posList.Count > 0 ? posList.Max(p => p.Wt ?? 0) : 0;
        _rkExp.Text = priced ? $"{totalWt:F1}%" : "--";
        _rkPosCnt.Text = known ? posList.Count.ToString() : "--";
        _rkRegime.Text = regime.ToUpperInvariant();
        _rkSurv.Text = surv.ToUpperInvariant();
        _rkSurv.Foreground = UiFactory.ResBrush(surv == "healthy" ? "GainBrush" : "TextSecondaryBrush", "#94A3B8");
        _rkScore.Text = riskScore?.ToString("0.##") ?? "--";
        ToolTip.SetTip(_txtRun, perps ? AccountScope.PaperHint : null);
        _balanceLabel.Text = BrokerOnly ? "自有现金" : perps ? "可用余额" : "可用现金";
        foreach (var (label, stock, contract) in _riskLabels) label.Text = perps ? contract : stock;
        if (perps)
        {
            var check = AccountScope.PaperCheck(ledger);
            _txtRun.Text = killed ? "已紧急停止" : check?.Label ?? "未核实";
            _txtRun.Foreground = UiFactory.ResBrush(killed || check is { Warn: true } ? "LossBrush" : "TextSecondaryBrush");
            _txtRisk.Text = ledger.GetDouble("cycles_run")?.ToString("N0") ?? "--";
            _rkRegime.Text = stamp.Length > 0 ? stamp : "--";
            ledger.TryProp("dd_circuit_latched", out var latched);
            _rkSurv.Text = latched.ValueKind switch { JsonValueKind.True => "已触发", JsonValueKind.False => "未触发", _ => "未核实" };
            _rkSurv.Foreground = UiFactory.ResBrush(latched.ValueKind == JsonValueKind.True ? "LossBrush" : "TextSecondaryBrush");
            _rkScore.Text = _host.MaskAmount(ledger.GetDouble("current_drawdown_pct")?.ToString("0.00'%'") ?? "--");
        }
        _pbConc.IsVisible = priced && maxPosWt > 0;
        _pbConc.Value = priced ? Math.Clamp(maxPosWt, 0, 100) : 0;
        _lblConc.Text = priced ? $"{maxPosWt:F1}%" : "--";
        if (_host.PrivacyMasked) maxDd = null;
        _pbDd.IsVisible = maxDd is not null and not 0;
        _pbDd.Value = Math.Clamp(Math.Abs(maxDd ?? 0), 0, 100);
        _lblDd.Text = maxDd is double dd ? $"{dd:F2}%" : "--";
        double sumSq = posList.Sum(p => Math.Pow(p.Wt ?? 0, 2));
        _barsRisk.SetItems(!priced || sumSq <= 0 ? [] : posList.OrderByDescending(p => p.Wt).Take(6).Select(p =>
        {
            double weight = p.Wt ?? 0;
            double portion = weight * weight / sumSq * 100.0;
            return new MetricBarItem(p.Sym, weight, $"{weight:F1}% / {portion:F0}%", portion);
        }));
        ArrangeWeights();

        // 3. 优选信号（美股模式显示 H19 基本面，加密模式自动切为 Alpha-X 加密扫描榜）
        var fills = new List<FillRow>();
        if (!_host.PrivacyMasked)
        {
            foreach (var f in ledger.GetArr(perps ? "closed_trades" : "fills").AsEnumerable().Reverse().Take(30))
            {
                if (perps)
                {
                    string closed = DisplayClock.Parse(f.GetStr("closed_utc"))?.AtDisplayZone().ToString("HH:mm:ss") ?? "—";
                    string side = f.GetStr("side").ToUpperInvariant() switch { "LONG" => "平多", "SHORT" => "平空", _ => "平仓" };
                    // 累计平仓额包含之前的分批平仓，这里只列最后一笔。
                    var amount = f.GetDouble("exit_notional_usd") - (f.GetDouble("partial_exit_notional_usd") ?? 0);
                    fills.Add(new FillRow(closed, f.GetStr("symbol"), side, f.GetDouble("exit_price"), amount is > 0 ? amount : null));
                    continue;
                }
                string time = f.GetStr("ts", "timestamp");
                if (DateTimeOffset.TryParse(time, out var tick)) time = tick.AtDisplayZone().ToString("HH:mm:ss");
                var qty = f.GetDouble("qty", "quantity");
                var px = f.GetDouble("price");
                double? notional = f.GetDouble("notional", "notional_usd") ?? (px * qty is double n ? Math.Abs(n) : null);
                fills.Add(new FillRow(time, f.GetStr("symbol"), f.GetStr("side").ToUpperInvariant(), px, notional));
            }
        }
        var signals = new List<SigRow>();
        static string Metric(double? n, string format, string unit = "") => n.HasValue ? n.Value.ToString(format) + unit : "—";
        var scan = cr.GetObj("scan");
        var venue = _host.ActiveCryptoVenue;
        bool same = _host.Accounts.MatchesCrypto(cr) && new[] { cr.GetStr("effective_feed_venue"),
            scan.GetStr("venue"), scan.GetStr("effective_feed_venue") }
            .All(origin => origin.Length == 0 || MarketChannel.Normalize(origin) == venue);
        var rows = _isCryptoMode ? scan.GetArr("rows").Take(20) : d.GetObj("h19_watchlist").GetArr("holdings");
        foreach (var row in rows)
        {
            string symbol = row.GetStr("symbol");
            if (symbol.Length == 0) continue;
            if (_isCryptoMode && (!same || MarketChannel.Normalize(row.GetStrOr("venue", _host.ActiveCryptoVenue)) != _host.ActiveCryptoVenue)) continue;
            var score = _isCryptoMode ? row.GetDouble("score", "alpha_score") : row.GetDouble("score");
            string description = _isCryptoMode
                ? $"24 小时 {Metric(row.GetDouble("change_24h_pct", "ret_24h_pct"), "+0.00;-0.00;0.00", "%")}  ·  费率 {Metric(row.GetDouble("funding_rate_pct"), "0.000", "%")}"
                : $"权重 {Metric(row.GetDouble("weight_pct") ?? row.GetDouble("weight") * 100, "0.0", "%")}  ·  质量 {Metric(row.GetDouble("quality", "quality_score"), "0.00")}  ·  动量 {Metric(row.GetDouble("momentum", "momentum_score"), "0.00")}";
            signals.Add(new SigRow(symbol, signals.Count + 1, score, description));
        }
        _gridSig.SetColumnHeaders("代码", "排名", "评分", _isCryptoMode ? "永续  ·  涨跌与费率" : "权重与因子");
        _gridSig.EmptyText = _isCryptoMode ? "暂无同渠道扫描信号" : "暂无多因子观察名单";
        _gridSig.SetRows(signals, s => [s.Sym.Replace("USDT", ""), $"#{s.Rank}", Metric(s.Score, "0.000"), s.Detail]);
        _gridFills.EmptyText = _host.PrivacyMasked ? "成交已隐匿" : "暂无成交记录";
        _gridFills.SetRows(fills, f => [f.Time, f.Sym, f.Side, f.Px is > 0 ? QuoteDisplay.Price(f.Px.Value) : "—",
            f.Notional is double size ? Amount(size) : "—"]);
    }

    private void OnLayoutChanged(HomeLayoutConfig cfg) => Avalonia.Threading.Dispatcher.UIThread.Post(() => ApplyHomeLayout(cfg));

    private void OnAccountChanged()
    {
        ResetAccounts();
        if (IsEffectivelyVisible && TopLevel.GetTopLevel(this) != null) _ = RefreshAsync();
    }

    private void OnChannelChanged(string market)
    {
        if (market != Domain) return;
        _pulse = null;
        _pulseVersion++;
        RenderActiveMarketPulse();
        if (IsEffectivelyVisible && TopLevel.GetTopLevel(this) != null) _ = RefreshMarketPulseAsync(false);
    }

    private void OnPrivacyChanged(bool masked)
    {
        MotionEngine.PlayPrivacyMaskMorph(_txtEquity);
        MotionEngine.PlayPrivacyMaskMorph(_txtCash);
        foreach (var card in new[] { _stTradfiVal, _stCryptoVal, _stPredVal })
        {
            MotionEngine.PlayPrivacyMaskMorph(card);
            card.Text = masked ? "••••••" : "--";
        }
        if (masked)
        {
            _brokerSnapshot = default;
            _nextStockRead = default;
            _txtEquity.Text = "••••••";
            _txtCash.Text = "••••••";
            _equityChart.SetData([]);
            _gridPos.Clear();
            _gridFills.Clear();
        }
        RenderActiveStatus();
        RenderStrategyCards(_lastTradfiStatus, _lastPredOverview, _lastAutopilot);
    }

    public void Dispose()
    {
        _homeVersion++;
        _actionVersion++;
        _pulseVersion++;
        HomeLayoutService.LayoutChanged -= OnLayoutChanged;
        _host.AccountChanged -= OnAccountChanged;
        _host.ChannelChanged -= OnChannelChanged;
        _host.PrivacyMaskChanged -= OnPrivacyChanged;
    }
}
