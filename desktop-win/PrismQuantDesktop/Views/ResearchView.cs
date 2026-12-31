using System.Text.Json;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Layout;
using Avalonia.Media;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Dialogs;
using PrismQuantDesktop.Services;
using PrismQuantDesktop.Views.Research;

namespace PrismQuantDesktop.Views;

/// <summary>研究台的样本选择、页面切换和研究结果展示。</summary>
public sealed partial class ResearchView : UserControl, IWorkstationView, IDisposable
{
    private readonly WorkstationHost _host;
    private string _activeTab = "cross";
    private readonly WorkspaceTabs _tabs;
    private readonly Border _dataTools;
    private readonly Button _runActive, _syncWarehouse;
    private int _csVersion, _whVersion;
    private readonly Dictionary<string, Control> _tabPanes = new();

    private static readonly Dictionary<string, string[]> SymPresets = new()
    {
        ["tradfi_50"] = ["NVDA", "SPY", "QQQ", "AAPL", "MSFT", "AMZN", "GOOGL", "META", "TSLA", "AVGO", "JPM", "LLY", "V", "WMT"],
        ["tradfi"] = ["SPY", "QQQ", "NVDA", "AAPL", "MSFT", "TSLA", "AMZN", "META", "AVGO", "TLT", "GLD"],
        ["crypto"] = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "DOGEUSDT", "AVAXUSDT", "LINKUSDT"],
    };

    private static readonly (string Label, string Formula)[] FactorPresets =
    [
        ("动量波动比", "clip(ts_ret(close, 12) / (rv_14 + 0.0005), -4.0, 4.0)"),
        ("订单流 EMA", "ts_zscore(ts_ema(orderflow_imbalance, 6), 20)"),
        ("VWAP 均值回归", "-ts_zscore(vwap_dist, 24) * (1.0 - kaufman_er)"),
        ("RSI × 买压", "ts_zscore((50.0 - rsi(close, 14)) * (buy_ratio - 0.5), 20)"),
        ("价量背离反转", "clip(-ts_zscore(close, 20) * (volume / (ts_mean(volume, 20) + 1e-8)), -3.0, 3.0)"),
        ("波动率压缩突破", "clip(ts_ret(close, 8) / (rv_14 + 0.001) - ts_ret(close, 30) * 0.35, -3.5, 3.5)"),
    ];

    // 参数级内存缓存
    private readonly Dictionary<string, JsonElement> _whCache = new();
    private JsonElement? _lastCsData, _lastFacEval, _lastCtaData;
    internal string? FactorEvidence()
    {
        if (_lastCsData is not { } data) return null;
        var s = data.GetObj("summary");
        if (s.GetDouble("is_mean_ic") is not double inside || s.GetDouble("oos_mean_ic") is not double outside) return null;
        return $"截面轮动 · 样本内相关系数 {inside:F4}，样本外 {outside:F4}，变化 {outside-inside:F4}。" +
            $"样本外期数 {JsonExt.FmtNum(s.GetDouble("ls_rets_oos_count"), 0)}，正值率 {JsonExt.FmtNum(s.GetDouble("oos_pos_rate_pct"), 2)}%。";
    }
    private bool _savedFacLoaded, _stratLoaded, _suppressReload;
    private int _loaderDepth;

    // 全局参数栏与加载遮罩
    private readonly ComboBox _cmbMarket;
    private readonly ComboBox _cmbSym;
    private readonly ComboBox _cmbInterval;
    private readonly ComboBox _cmbLimit;
    private readonly TextBlock _txtWhBadge = new() { Text = "读取样本…", FontSize = UiScale.Caption, MaxWidth = 160, TextTrimming = TextTrimming.CharacterEllipsis, Classes = { "muted", "mono" }, VerticalAlignment = VerticalAlignment.Center };
    private readonly Border _loaderOverlay;
    private readonly TextBlock _loaderTxt;

    // ─── Tab 1: 截面 ─────────────────────────────────────────────────
    internal static readonly (string Label, string Tag)[] CrossFactors =
    [
        ("波动率调整动量", "csmom_vol_adj"), ("多周期时序动量", "tsmom_multi"),
        ("订单流动量", "orderflow_momentum"), ("残差动量", "residual_momentum"), ("成交脉冲", "micro_entropy_pulse"),
    ];
    internal static readonly (string, string)[] Horizons = [("前瞻 8 期", "8"), ("前瞻 4 期", "4"), ("前瞻 12 期", "12"), ("前瞻 20 期", "20")];
    internal static readonly (string, string)[] Rebalances = [("动态调仓", "gp_dynamic"), ("静态优化", "qp_static")];
    internal static readonly (string, string)[] Trends = [("钟形响应", "man_ahl_bell"), ("双曲正切", "tanh")];
    internal static readonly (string, string)[] BarSteps = [("每 1 根", "1"), ("每 5 根", "5"), ("每 6 根", "6"), ("每 12 根", "12"), ("每 24 根", "24")];
    private readonly ComboBox _cmbCsFactor;
    private readonly ComboBox _cmbCsHorizon;
    private readonly TextBlock _csIc = KpiVal(), _csIsIc = KpiSub();
    private readonly TextBlock _csSharpe = KpiVal(), _csPosRate = KpiSub();
    private readonly TextBlock _csRet = KpiVal(), _csTurn = KpiSub();
    private readonly TextBlock _csGrade = KpiVal(), _csSource = KpiSub();
    private readonly TextBlock _txtCsGuide = new() { Text = "等待截面样本", FontSize = UiScale.Caption, Classes = { "muted" }, VerticalAlignment = VerticalAlignment.Center, TextTrimming = TextTrimming.CharacterEllipsis };
    private readonly LineChartControl _csChart = new() { EmptyText = "暂无可比较的净值序列" };
    private readonly LineChartControl _csIcChart = new() { EmptyText = "暂无信息系数序列" };
    private bool _cumulativeIc;
    private readonly SkiaMetricBars _csScoreBars = new() { Bidirectional = true, EmptyText = "暂无截面得分" };
    private readonly SkiaMarketGrid _gridCsRanks = new() { FitRowHeight = 26, HeaderHeight = 26, CellPadding = 6, EmptyText = "暂无截面因子排行" };
    private readonly SkiaMarketGrid _gridCsLeader = new()
    {
        CellTip = (item, col) => col == 0 && item is CsLeaderRow row ? row.Detail : null,
        FitRowHeight = 26, HeaderHeight = 26, CellPadding = 6, EmptyText = "暂无截面因子榜单",
    };

    // ─── Tab 3: 回测 ─────────────────────────────────────────────────
    private readonly TextBox _txtSimFormula;
    private readonly TextBox _txtSimEntry;
    private readonly TextBox _txtSimExit;
    private readonly TextBox _txtSimDd;
    private readonly PrismDatePicker _dpSimStart;
    private readonly PrismDatePicker _dpSimEnd;
    private readonly TextBlock _simA = KpiVal(), _simB = KpiVal(), _simCost = KpiSub(), _simSh = KpiVal(), _simDd = KpiSub(), _simGate = KpiVal();
    private readonly ComboBox _simDirection = UiFactory.MakeCombo([("仅做多", "long"), ("多空双向", "both")], 110);
    private readonly TextBlock _txtSimDiag = new() { FontSize = UiScale.Caption, Classes = { "muted" }, TextTrimming = TextTrimming.CharacterEllipsis,
        Margin = new Thickness(10, 0), VerticalAlignment = VerticalAlignment.Center, HorizontalAlignment = HorizontalAlignment.Right };
    private readonly SkiaMetricBars _simWaterfallBars = new() { Bidirectional = true, EmptyText = "暂无成本拆解" };
    private readonly SkiaHistogramChart _simFoldHist = new() { ValueSuffix = "%", EmptyText = "暂无分段收益" };
    private readonly TextBlock _txtSimCurveMeta = KpiSub();
    private readonly LineChartControl _simChart = new() { EmptyText = "运行回测后查看净值对照" };
    private readonly SkiaMarketGrid _gridSimWf = Table(), _gridSimFolds = Table(), _simRegimes = Table();

    private readonly long _researchSession = DesktopCacheService.SessionVersion;
    private bool _researchClosed;
    private bool ResearchCurrent => !_researchClosed && DesktopCacheService.SessionVersion == _researchSession;

    // Row records
    private sealed record CsRankRow(string Rank, string Sym, string Score, string Tsmom, string Ofi, string Price, double RawScore);
    private sealed record CsLeaderRow(string Name, string Detail, string IsIc, string OosIc, string Win, double RawOos);
    private sealed record SavedFacRow(string Id, string Name, string Formula, bool Stored);
    private sealed record FacQRow(string Bucket, string Count, string MeanBps, string Win, double RawBps);
    private sealed record FacDiagRow(string Item, string Metric, string Detail);
    // ─── Tab 5: 策略库额外曲线 ───────────────────────────────────────
    private readonly LineChartControl _ctaChart = new() { EmptyText = "运行组合回测后查看净值曲线" };
    private readonly InstitutionalResearchPanel _instPanel;
    private readonly LumenTimeMachineControl _timeMachine;
    private readonly MonteCarloLabPanel _mcPanel;
    private readonly ResearchLabPanel _lab;
    private readonly AlphaForgeRigorPanel _rigorPanel;

    private static TextBlock KpiVal(string init = "--") => new() { Text = init, TextTrimming = TextTrimming.CharacterEllipsis, FontSize = UiScale.Heading, FontWeight = FontWeight.Bold, Classes = { "mono" } };
    private static TextBlock KpiSub(string init = "") => new() { VerticalAlignment = VerticalAlignment.Center, Text = init, TextTrimming = TextTrimming.CharacterEllipsis, FontSize = UiScale.Micro, Classes = { "caption", "mono" } };

    public ResearchView(WorkstationHost host)
    {
        _host = host;

        // ─── 1. 顶部全局参数条 + DuckDB 仓胶囊 ────────────────────────
        _cmbMarket = UiFactory.MakeCombo([("美股宽基池", "tradfi_50"), ("美股核心池", "tradfi"), ("加密资产池", "crypto")], 132, 0);
        _cmbSym = UiFactory.MakeCombo([], 110, 0);
        _cmbInterval = UiFactory.MakeCombo([("1d 日线", "1d"), ("1h 小时", "1h"), ("15m 分钟", "15m")], 108, 0);
        _cmbLimit = UiFactory.MakeCombo([("3000 根", "3000"), ("1500 根", "1500"), ("5000 根", "5000"), ("500 根", "500")], 108, 0);
        var options = (host.OwnerWindow as MainWindow)?.Options ?? new MainWindow.LocalOptions();
        var defaults = (options.ResearchMarket, options.ResearchInterval, options.ResearchLimit);
        UiFactory.SelectComboTag(_cmbMarket, defaults.ResearchMarket);
        UiFactory.SelectComboTag(_cmbInterval, defaults.ResearchInterval);
        UiFactory.SelectComboTag(_cmbLimit, defaults.ResearchLimit);
        PopulateSymbols();

        _cmbMarket.SelectionChanged += (_, _) =>
        {
            if (_suppressReload) return;
            _lastCsData = null;
            ClearFactor();
            ClearSimulation();
            ClearCta();
            _suppressReload = true;
            try { PopulateSymbols(); } finally { _suppressReload = false; }
            _ = LoadActiveTabAsync(forceRefresh: false);
        };
        _cmbSym.SelectionChanged += (_, _) =>
        {
            if (_suppressReload) return;
            ClearFactor();
            ClearSimulation();
            if (_activeTab is "factors" or "backtest" or "status") _ = LoadActiveTabAsync(false);
        };
        void DataChanged(bool reload = true)
        {
            if (_suppressReload) return;
            _lastCsData = null;
            ClearFactor();
            ClearSimulation();
            ClearCta();
            if (reload) _ = LoadActiveTabAsync(false);
        }
        _cmbInterval.SelectionChanged += (_, _) => DataChanged();
        _cmbLimit.SelectionChanged += (_, _) => DataChanged();
        AttachedToVisualTree += (_, _) =>
        {
            var next = (options.ResearchMarket, options.ResearchInterval, options.ResearchLimit);
            if (next == defaults) return;
            _suppressReload = true;
            try
            {
                if (defaults.ResearchMarket != next.ResearchMarket)
                {
                    UiFactory.SelectComboTag(_cmbMarket, next.ResearchMarket);
                    PopulateSymbols();
                }
                if (defaults.ResearchInterval != next.ResearchInterval) UiFactory.SelectComboTag(_cmbInterval, next.ResearchInterval);
                if (defaults.ResearchLimit != next.ResearchLimit) UiFactory.SelectComboTag(_cmbLimit, next.ResearchLimit);
                defaults = next;
            }
            finally { _suppressReload = false; }
            DataChanged(reload: false);
        };

        _cmbCsFactor = UiFactory.MakeCombo(CrossFactors, 154, 0);
        _cmbCsHorizon = UiFactory.MakeCombo(Horizons, 114, 0);
        // 仅应用修改过的默认值，保留研究台内临时选择。
        void BindDefault(ComboBox box, Func<string> read)
        {
            string previous = read();
            UiFactory.SelectComboTag(box, previous);
            AttachedToVisualTree += (_, _) =>
            {
                string next = read();
                if (next == previous) return;
                previous = next;
                _suppressReload = true;
                try { UiFactory.SelectComboTag(box, next); }
                finally { _suppressReload = false; }
                if (box == _cmbCsFactor || box == _cmbCsHorizon) _lastCsData = null;
            };
        }
        BindDefault(_cmbCsFactor, () => options.CrossFactor);
        BindDefault(_cmbCsHorizon, () => options.Horizon);
        BindDefault(_cmbCtaRebal, () => options.Rebalance);
        BindDefault(_cmbCtaTrend, () => options.Trend);
        BindDefault(_cmbCtaBars, () => options.RebalanceBars);
        _cmbCsFactor.SelectionChanged += (_, _) => { if (!_suppressReload && _activeTab == "cross") _ = LoadCsAsync(false); };
        _cmbCsHorizon.SelectionChanged += (_, _) => { if (!_suppressReload && _activeTab == "cross") _ = LoadCsAsync(false); };

        var topLeft = new WrapPanel { Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center };
        foreach (Control c in new Control[] { _cmbMarket, _cmbSym, _cmbInterval, _cmbLimit, _cmbCsFactor, _cmbCsHorizon })
        {
            c.MinWidth = c.Width;
            c.Width = double.NaN;
            c.Margin = new Thickness(0, 0, UiScale.Gap, 0);
            topLeft.Children.Add(c);
        }
        _txtWhBadge.Margin = new Thickness(UiScale.Gap, 0, 0, 0);
        topLeft.Children.Add(_txtWhBadge);
        topLeft.Children.Add(_btnDispOnce);
        topLeft.Children.Add(_btnDispReview);

        var topRight = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Gap, VerticalAlignment = VerticalAlignment.Center };
        _syncWarehouse = new Button { Content = "同步样本", Classes = { "ghost" }, Padding = new Thickness(10, 4) };
        _syncWarehouse.Click += async (_, _) => await SyncWarehouseAsync();
        _runActive = new Button { Content = "重新计算", Classes = { "primary" }, Padding = new Thickness(11, 4) };
        _runActive.Click += async (_, _) => await LoadActiveTabAsync(forceRefresh: true);
        topRight.Children.Add(_btnDispAuto);
        topRight.Children.Add(_syncWarehouse); topRight.Children.Add(_runActive);

        var topGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
        Grid.SetColumn(topLeft, 0); Grid.SetColumn(topRight, 1);
        topGrid.Children.Add(topLeft); topGrid.Children.Add(topRight);
        _dataTools = UiFactory.CommandBar(topGrid);
        var topBar = _dataTools;
        topBar.Padding = new Thickness(UiScale.Inset, 0);
        topBar.Margin = new Thickness(0, UiScale.Gap, 0, 0);

        _tabs = new WorkspaceTabs([
            ("cross", "截面轮动"), ("factors", "因子研究"), ("backtest", "策略回测"),
            ("status", "市场状态"), ("strategies", "策略库"), ("rigor", "稳健性检验"),
            ("montecarlo", "压力模拟"), ("timemachine", "历史回放"),
            ("institutional", "组合治理"), ("ai", "研究调度"), ("lab", "实验室")
        ], _activeTab, SwitchTab, ["IconSector", "IconResearch", "IconTrade", "IconCandles", "IconMarket",
            "IconShield", "IconLeverage", "IconTimer", "IconBank", "IconEngine", "IconSpark"]);

        _tabPanes["cross"] = BuildCrossSectionalPane();

        _tabPanes["factors"] = BuildFactorPane();

        // Tab 3: 快速回测
        _txtSimFormula = UiFactory.MakeInput("回测因子表达式", mono: true);
        _txtSimFormula.Text = FactorPresets[0].Formula;
        _txtSimEntry = UiFactory.MakeInput("0.85", 64, mono: true); _txtSimEntry.Text = "0.85";
        _txtSimExit = UiFactory.MakeInput("0.15", 64, mono: true); _txtSimExit.Text = "0.15";
        _txtSimDd = UiFactory.MakeInput("12", 60, mono: true); _txtSimDd.Text = "12";
        _dpSimStart = new PrismDatePicker("起始日期", 124);
        _dpSimEnd = new PrismDatePicker("结束日期", 124);
        _tabPanes["backtest"] = BuildBacktestPane();
        foreach (var field in new[] { _txtSimFormula, _txtSimEntry, _txtSimExit, _txtSimDd })
            field.PropertyChanged += (_, e) => { if (e.Property == TextBox.TextProperty) ClearSimulation(); };
        _dpSimStart.DateChanged += _ => ClearSimulation();
        _dpSimEnd.DateChanged += _ => ClearSimulation();
        _host.PrivacyMaskChanged += OnPrivacyChanged;

        _tabPanes["status"] = BuildRegimeAndFootprintPane();

        // Tab 5: 策略库
        _tabPanes["strategies"] = BuildStrategiesPane();

        DetachedFromVisualTree += (_, _) => LeaveDispatcher();
        _tabPanes["ai"] = BuildAiDispatcherPane();

        // Tab 7: 机构治理、Multi-Pod、假说注册表、Execution Alpha/TCA 与双轨漂移
        _instPanel = new InstitutionalResearchPanel(_host);
        _tabPanes["institutional"] = _instPanel;

        // Tab 8: Lumen Time-Machine 60fps 策略逐帧复盘影院
        _timeMachine = new LumenTimeMachineControl(_host);
        _tabPanes["timemachine"] = _timeMachine;

        // Tab 0: AlphaForge 防过拟合、零未来函数安检仪与 3 槽位影子竞技场
        _rigorPanel = new AlphaForgeRigorPanel(_host);
        _tabPanes["rigor"] = _rigorPanel;

        // Tab 9: Lumen OS 2.0 蒙特卡洛经验块自助压力测试室
        _mcPanel = new MonteCarloLabPanel(_host);
        _tabPanes["montecarlo"] = _mcPanel;
        _lab = new ResearchLabPanel(() => ResearchCurrent && !_host.PrivacyMasked);
        _tabPanes["lab"] = _lab;

        // ─── 4. 容器与全局磨砂加载遮罩 ────────────────────────────────
        _loaderOverlay = UiFactory.MakeLoaderOverlay(out _loaderTxt);
        var contentHost = new Grid { Margin = new Thickness(0, UiScale.Gap, 0, 0) };
        foreach (var (k, pane) in _tabPanes)
        {
            pane.IsVisible = k == _activeTab;
            contentHost.Children.Add(pane);
        }
        contentHost.Children.Add(_loaderOverlay);

        var work = new Grid { RowDefinitions = new RowDefinitions("Auto,*") };
        Grid.SetRow(contentHost, 1);
        work.Children.Add(topBar);
        work.Children.Add(contentHost);
        using var logo = Avalonia.Platform.AssetLoader.Open(new Uri("avares://PrismQuant/Assets/lumen.png"));
        var signature = new StackPanel
        {
            Margin = new Thickness(0, UiScale.Section), Spacing = UiScale.Gap,
            HorizontalAlignment = HorizontalAlignment.Center, IsHitTestVisible = false,
            Children =
            {
                new Image { Source = new Avalonia.Media.Imaging.Bitmap(logo), Width = UiScale.TitleBar, Height = UiScale.TitleBar },
                new StackPanel { HorizontalAlignment = HorizontalAlignment.Center, Spacing = UiScale.Fine, Children = {
                    new TextBlock { Text = "Designed by", TextAlignment = TextAlignment.Center, FontSize = UiScale.Micro, Classes = { "muted" }, Tag = "keep_locale" },
                    new TextBlock { Text = "Lumen OS 2.0", FontWeight = FontWeight.SemiBold, FontSize = UiScale.Label, Tag = "keep_locale" }
                } }
            }
        };
        DockPanel.SetDock(signature, Dock.Bottom);
        var menu = new Border { Classes = { "bento-pane" }, Child = new DockPanel { Children = { signature, _tabs } } };
        var root = new DockPanel { Children = { menu, work } };
        void ArrangeMenu(bool wide)
        {
            _tabs.SetSidebar(wide);
            DockPanel.SetDock(menu, wide ? Dock.Left : Dock.Top);
            menu.Margin = wide ? new Thickness(0, 0, UiScale.Gap, 0) : default;
            topBar.Margin = wide ? default : new Thickness(0, UiScale.Gap, 0, 0);
        }
        signature.IsVisible = false;
        ArrangeMenu(false);
        root.SizeChanged += (_, e) =>
        {
            bool wide = e.NewSize.Width >= UiScale.Wide && e.NewSize.Height >= UiScale.Compact;
            signature.IsVisible = wide && e.NewSize.Height >= UiScale.Compact;
            if (wide != (DockPanel.GetDock(menu) == Dock.Left)) ArrangeMenu(wide);
        };
        Content = root;
        UpdateTools();
    }

    private Control BuildCrossSectionalPane()
    {
        var ctrlRow = new Border { Child = _txtCsGuide, CornerRadius = UiScale.Medium, Padding = UiScale.ButtonPadding,
            [!Border.BackgroundProperty] = UiFactory.DynRes("SurfaceGroupBrush") };

        var kpis = UiFactory.KpiStrip(
            UiFactory.KpiGlassCard("样本外信息系数", _csIc, _csIsIc),
            UiFactory.KpiGlassCard("样本外夏普比率", _csSharpe, _csPosRate),
            UiFactory.KpiGlassCard("全期净收益 · 多空 / 趋势", _csRet, _csTurn),
            UiFactory.KpiGlassCard("样本覆盖", _csGrade, _csSource));

        _gridCsRanks.SetColumns(
            new("排名", 48, kind: GridColKind.Badge, align: GridColAlign.Center),
            new("代码", 74, kind: GridColKind.Symbol),
            new("截面分", 72, kind: GridColKind.Pnl),
            new("时序动量", 78, kind: GridColKind.Pnl),
            new("订单流", 82, kind: GridColKind.Pnl),
            new("最新价", 0, 1, GridColKind.Numeric));
        _gridCsRanks.RowDoubleClicked += obj => { if (obj is CsRankRow r) _host.OpenTrade(Market == "crypto" ? "crypto" : "tradfi", r.Sym); };

        _gridCsLeader.SetColumns(
            new("内置截面因子", 0, 1, GridColKind.Text),
            new("样本内", 59, kind: GridColKind.Pnl),
            new("样本外", 59, kind: GridColKind.Pnl),
            new("正值率", 60, kind: GridColKind.Numeric));

        var bottomTables = new Grid
        {
            ColumnDefinitions = { UiFactory.ColStar(46, 430), UiFactory.ColFixed(8), UiFactory.ColStar(23, 185), UiFactory.ColFixed(8), UiFactory.ColStar(31, 275) },
        };
        var pRanks = UiFactory.BentoPane("截面排名", null, _gridCsRanks);
        var pScoreBar = UiFactory.BentoPane("得分分布", null, _csScoreBars);
        var pLead = UiFactory.BentoPane("因子对照 · 信息系数", null, _gridCsLeader);
        var spV1 = UiFactory.BentoSplitCol(8);
        var spV2 = UiFactory.BentoSplitCol(8);
        Grid.SetColumn(pRanks, 0); Grid.SetColumn(spV1, 1); Grid.SetColumn(pScoreBar, 2); Grid.SetColumn(spV2, 3); Grid.SetColumn(pLead, 4);
        bottomTables.Children.Add(pRanks); bottomTables.Children.Add(spV1); bottomTables.Children.Add(pScoreBar); bottomTables.Children.Add(spV2); bottomTables.Children.Add(pLead);

        var topCharts = new Grid
        {
            ColumnDefinitions = { UiFactory.ColStar(62, 300), UiFactory.ColFixed(8), UiFactory.ColStar(38, 240) },
        };
        var pChart = UiFactory.BentoPane("组合净值 · 样本内与样本外", null, _csChart);
        var modes = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Fine };
        var period = new Button { Content = "单期", Classes = { "apple-seg-active" } };
        var total = new Button { Content = "累计", Classes = { "apple-seg" } };
        void SetMode(bool cumulative)
        {
            if (_cumulativeIc == cumulative) return;
            _cumulativeIc = cumulative;
            UiFactory.SetExclusiveClass(period, "apple-seg-active", "apple-seg", !cumulative);
            UiFactory.SetExclusiveClass(total, "apple-seg-active", "apple-seg", cumulative);
            if (_lastCsData.HasValue) RenderIc(_lastCsData.Value);
            MotionEngine.PlayTabCrossFade(_csIcChart);
        }
        period.Click += (_, _) => SetMode(false);
        total.Click += (_, _) => SetMode(true);
        modes.Children.Add(period);
        modes.Children.Add(total);
        var pIcChart = UiFactory.BentoPane("信息系数", modes, _csIcChart);
        var spTop = UiFactory.BentoSplitCol(8);
        Grid.SetColumn(pChart, 0); Grid.SetColumn(spTop, 1); Grid.SetColumn(pIcChart, 2);
        topCharts.Children.Add(pChart); topCharts.Children.Add(spTop); topCharts.Children.Add(pIcChart);

        var mainSplit = new Grid
        {
            RowDefinitions = { UiFactory.RowStar(58, 147), UiFactory.RowFixed(8), UiFactory.RowStar(42, 127) },
        };
        var spH = UiFactory.BentoSplitRow(8);
        Grid.SetRow(topCharts, 0); Grid.SetRow(spH, 1); Grid.SetRow(bottomTables, 2);
        mainSplit.Children.Add(topCharts); mainSplit.Children.Add(spH); mainSplit.Children.Add(bottomTables);

        var root = new Grid { RowDefinitions = new RowDefinitions("Auto,Auto,*"), RowSpacing = UiScale.Gap };
        Grid.SetRow(ctrlRow, 1); Grid.SetRow(kpis, 0); Grid.SetRow(mainSplit, 2);
        root.Children.Add(kpis); root.Children.Add(ctrlRow); root.Children.Add(mainSplit);
        return root;
    }

    private Control BuildBacktestPane()
    {
        // 第 1 行：因子公式 + 核心交易阈值参数（宽松对齐，零挤压）
        var row1 = new Grid { ColumnDefinitions = new ColumnDefinitions("*,10,Auto,8,Auto,8,Auto") };
        Grid.SetColumn(_txtSimFormula, 0);
        var pEz = TinyParam("入场 Z", _txtSimEntry); Grid.SetColumn(pEz, 2);
        var pXz = TinyParam("出场 Z", _txtSimExit); Grid.SetColumn(pXz, 4);
        var pDd = TinyParam("熔断 %", _txtSimDd); Grid.SetColumn(pDd, 6);
        row1.Children.Add(_txtSimFormula); row1.Children.Add(pEz); row1.Children.Add(pXz); row1.Children.Add(pDd);

        // 第 2 行：独立毛玻璃日历日期系统 + 一键快捷回测区间 + 主操作按钮（绝对齐平不换行）
        var dateGroup = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Unit, VerticalAlignment = VerticalAlignment.Center };
        dateGroup.Children.Add(new TextBlock { Text = "回测区间", FontSize = UiScale.Caption, Classes = { "muted" }, VerticalAlignment = VerticalAlignment.Center });
        dateGroup.Children.Add(_dpSimStart);
        dateGroup.Children.Add(new TextBlock { Text = "至", FontSize = UiScale.Caption, Classes = { "caption" }, VerticalAlignment = VerticalAlignment.Center });
        dateGroup.Children.Add(_dpSimEnd);

        void ApplyQuickRange(int? months, bool ytd = false)
        {
            if (ytd)
            {
                _dpSimStart.SelectedDate = new DateTime(DateTime.Today.Year, 1, 1);
                _dpSimEnd.SelectedDate = DateTime.Today;
            }
            else if (months.HasValue)
            {
                _dpSimStart.SelectedDate = DateTime.Today.AddMonths(-months.Value);
                _dpSimEnd.SelectedDate = DateTime.Today;
            }
            else
            {
                _dpSimStart.SelectedDate = null;
                _dpSimEnd.SelectedDate = null;
            }
        }
        foreach (var (lbl, m, ytd) in new (string, int?, bool)[] { ("3M", 3, false), ("6M", 6, false), ("1Y", 12, false), ("3Y", 36, false), ("YTD", null, true), ("全部", null, false) })
        {
            var qb = new Button { Content = lbl, Classes = { "ghost" }, Padding = UiScale.SegmentPadding, FontSize = UiScale.Caption };
            int? cm = m; bool cy = ytd;
            qb.Click += (_, _) => ApplyQuickRange(cm, cy);
            dateGroup.Children.Add(qb);
        }

        var actGroup = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Unit, VerticalAlignment = VerticalAlignment.Center };
        var bRun = new Button { Content = "运行两阶段回测", Classes = { "primary" }, Padding = new Thickness(12, 5) };
        bRun.Click += async (_, _) => await RunQuickSimAsync(true);
        var bDeploy = new Button { Content = "部署至影子盘", Classes = { "ghost" }, Padding = new Thickness(10, 5) };
        bDeploy.Click += async (_, _) => await DeployShadowAsync();
        _simDirection.SelectionChanged += (_, _) =>
        {
            ClearSimulation();
            bDeploy.IsEnabled = UiFactory.GetComboTag(_simDirection) == "long";
            bDeploy.Content = bDeploy.IsEnabled ? "部署至影子盘" : "影子盘仅做多";
        };
        actGroup.Children.Add(_simDirection);
        actGroup.Children.Add(bRun);
        actGroup.Children.Add(bDeploy);

        var row2 = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
        Grid.SetColumn(dateGroup, 0); Grid.SetColumn(actGroup, 1);
        row2.Children.Add(dateGroup); row2.Children.Add(actGroup);

        var paramCard = new Border
        {
            Classes = { "bento-pane" },
            Padding = new Thickness(12, 9),
            Child = new StackPanel { Spacing = UiScale.Gap, Children = { row1, row2 } },
        };

        var kpis = UiFactory.KpiStrip(
            UiFactory.KpiGlassCard("理论收益 · 未计成本", _simA),
            UiFactory.KpiGlassCard("仿真净收益 · 含成本", _simB, _simCost),
            UiFactory.KpiGlassCard("仿真夏普 / 回撤", _simSh, _simDd),
            UiFactory.KpiGlassCard("仿真检验", _simGate));

        _gridSimWf.SetColumns(new("成交与风控", 0, 1, GridColKind.Text), new("仿真结果", 0, 1, GridColKind.Numeric));
        _gridSimFolds.SetColumns(new("样本外区间", 0, 1.45f, GridColKind.Symbol), new("收益", kind: GridColKind.Pnl),
            new("夏普", kind: GridColKind.Pnl), new("最大回撤", kind: GridColKind.Numeric));
        _simRegimes.SetColumns(new("状态", kind: GridColKind.Symbol), new("根数", kind: GridColKind.Numeric),
            new("参与根数", kind: GridColKind.Numeric), new("累计收益", kind: GridColKind.Pnl), new("夏普", kind: GridColKind.Pnl),
            new("最大回撤", kind: GridColKind.Numeric), new("胜率", kind: GridColKind.Numeric));
        var costs = SideBySide(_simWaterfallBars, _gridSimWf, 1);
        var folds = SideBySide(_simFoldHist, _gridSimFolds, 1);
        var detail = new ContentControl { Content = costs, HorizontalContentAlignment = HorizontalAlignment.Stretch,
            VerticalContentAlignment = VerticalAlignment.Stretch };
        WorkspaceTabs tabs = null!;
        tabs = new WorkspaceTabs([("costs", "成本与成交"), ("folds", "分段验证"), ("regime", "市场状态")], "costs", key =>
        {
            tabs.Select(key);
            detail.Content = key switch { "regime" => _simRegimes, "folds" => folds, _ => costs };
        });
        var header = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*") };
        Grid.SetColumn(_txtSimDiag, 1);
        header.Children.Add(tabs);
        header.Children.Add(_txtSimDiag);
        var study = SplitReport(UiFactory.BentoPane("理论与仿真净值", _txtSimCurveMeta, _simChart),
            Rows("Auto,*", header, detail), 1.4);
        return Rows("Auto,Auto,*", paramCard, kpis, study);
    }

    private static Grid Rows(string rows, params Control[] items)
    {
        var grid = new Grid { RowDefinitions = new RowDefinitions(rows), RowSpacing = UiScale.Gap };
        foreach (var item in items) { Grid.SetRow(item, grid.Children.Count); grid.Children.Add(item); }
        return grid;
    }
    private static Grid SplitReport(Control upper, Control lower, double ratio = 1.6)
    {
        var grid = Rows("*,6,*", upper, UiFactory.BentoSplitRow(6), lower);
        grid.RowDefinitions[0].Height = new GridLength(ratio, GridUnitType.Star);
        grid.RowDefinitions[0].MinHeight = grid.RowDefinitions[2].MinHeight = 100;
        return grid;
    }
    private static Grid SideBySide(Control left, Control right, double ratio)
    {
        var grid = new Grid { ColumnDefinitions = { UiFactory.ColStar(ratio, 300), UiFactory.ColFixed(6), UiFactory.ColStar(1, 244) } };
        var split = UiFactory.BentoSplitCol(6);
        Grid.SetColumn(split, 1);
        Grid.SetColumn(right, 2);
        grid.Children.Add(left);
        grid.Children.Add(split);
        grid.Children.Add(right);
        return grid;
    }

    private static StackPanel TinyParam(string label, Control box)
    {
        var sp = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Unit, VerticalAlignment = VerticalAlignment.Center, Margin = new Thickness(0, 0, 8, 0) };
        sp.Children.Add(new TextBlock { Text = label, FontSize = UiScale.Caption, Classes = { "caption" }, VerticalAlignment = VerticalAlignment.Center });
        sp.Children.Add(box);
        return sp;
    }

    // ═══════════════════════════════════════════════════════════════════
    // 公共参数、缓存与磨砂加载动画协同
    // ═══════════════════════════════════════════════════════════════════

    private string Market => UiFactory.GetComboTag(_cmbMarket, "tradfi_50");
    private string Symbol => UiFactory.GetComboTag(_cmbSym, "NVDA");
    private string Interval => UiFactory.GetComboTag(_cmbInterval, "1d");
    private int Limit => int.TryParse(UiFactory.GetComboTag(_cmbLimit, "3000"), out int v) ? v : 3000;

    private void PopulateSymbols()
    {
        var list = SymPresets.TryGetValue(Market, out var arr) ? arr : SymPresets["tradfi_50"];
        _cmbSym.SelectedIndex = -1;
        _cmbSym.Items.Clear();
        foreach (var s in list) _cmbSym.Items.Add(new ComboBoxItem { Content = s, Tag = s });
        if (_cmbSym.Items.Count > 0) _cmbSym.SelectedIndex = 0;
    }

    private static string FmtUnix(double? unix, bool includeTime)
    {
        if (!unix.HasValue || unix.Value <= 1_000_000_000) return "";
        long sec = unix.Value > 100_000_000_000 ? (long)(unix.Value / 1000.0) : (long)unix.Value;
        if (sec is < 0 or > 253402300799) return "";
        var timestamp = DateTimeOffset.FromUnixTimeSeconds(sec);
        return includeTime ? timestamp.AtDisplayZone().ToString("MM-dd HH:mm") : timestamp.ToString("MM-dd");
    }

    private static string RegimeNameCn(string raw) => raw.ToLowerInvariant() switch
    {
        "trend_up" => "上升趋势",
        "trend_down" => "下跌趋势",
        "range" => "窄幅震荡",
        "high_vol" => "高波剧震",
        _ => string.IsNullOrWhiteSpace(raw) ? "--" : raw,
    };

    private async Task WithLoaderAsync(string text, Func<Task> work, params LineChartControl[] targets)
    {
        string dispText = LocaleService.Tr(text);
        _loaderDepth++;
        _loaderTxt.Text = dispText;
        LineChartControl[] activeTargets = targets.Length > 0
            ? targets
            : _activeTab switch
            {
                "cross" => [_csChart, _csIcChart],
                "factors" => [_facChart],
                "backtest" => [_simChart],
                "status" => [_statePage == "flow" ? _fpChart : _stateChart],
                "strategies" => [_ctaChart],
                _ => [],
            };
        var tab = _activeTab;
        if (_loaderDepth == 1) _host.SetBusyAction(true, dispText);
        try
        {
            var request = work();
            if (!request.IsCompleted && await Task.WhenAny(request, Task.Delay(160)) != request && tab == _activeTab)
            {
                foreach (var ch in activeTargets) ch.SetLoading(true, dispText);
                if (activeTargets.Length == 0 && tab is "strategies" or "ai") _loaderOverlay.IsVisible = true;
            }
            await request;
        }
        finally
        {
            foreach (var ch in activeTargets) ch.SetLoading(false);
            _loaderDepth = Math.Max(0, _loaderDepth - 1);
            if (_loaderDepth == 0)
            {
                _loaderOverlay.IsVisible = false;
                _host.SetBusyAction(false, null);
                LocaleService.ApplyToTree(this);
            }
        }
    }

    public void OpenSubTab(string key) => SwitchTab(key);

    private void UpdateTools()
    {
        bool cross = _activeTab == "cross";
        _cmbSym.IsVisible = _activeTab is "factors" or "backtest" or "status";
        _cmbCsFactor.IsVisible = _cmbCsHorizon.IsVisible = cross;
        _cmbMarket.IsVisible = _cmbInterval.IsVisible =
            _activeTab is "cross" or "factors" or "backtest" or "status" or "strategies" or "ai";
        _cmbLimit.IsVisible = _txtWhBadge.IsVisible = _syncWarehouse.IsVisible = _cmbMarket.IsVisible && _activeTab != "ai";
        _dataTools.IsVisible = _cmbMarket.IsVisible;
        _runActive.IsVisible = _activeTab is "cross" or "status" or "ai";
        _btnDispOnce.IsVisible = _btnDispReview.IsVisible = _btnDispAuto.IsVisible = _activeTab == "ai";
        UiFactory.SetExclusiveClass(_runActive, "primary", "ghost", _activeTab != "ai");
        _runActive.Content = _activeTab switch
        {
            "cross" => "运行截面分析", "status" => "刷新分析", _ => "刷新状态",
        };
    }

    private void SwitchTab(string key)
    {
        if (key == _activeTab || !_tabPanes.TryGetValue(key, out var target)) return;
        if (_activeTab == "lab") _lab.HideReport();
        if (_activeTab == "ai") LeaveDispatcher();
        if (_activeTab == "timemachine") _timeMachine.Deactivate();
        if (_activeTab == "rigor") _rigorPanel.Deactivate();
        if (_activeTab == "institutional") _instPanel.Deactivate();
        _tabPanes[_activeTab].IsVisible = false;
        _activeTab = key;
        _tabs.Select(key);
        UpdateTools();
        _loaderOverlay.IsVisible = false;
        target.IsVisible = true;
        MotionEngine.PlayTabCrossFade(target, _tabs.Direction * UiScale.Section);
        LocaleService.ApplyToTree(target);
        _ = LoadActiveTabAsync(forceRefresh: false);
    }

    public void ApplyTheme(bool isLight, bool isGlass = true)
    {
        foreach (var ch in new[] { _csChart, _csIcChart, _facChart, _simChart, _stateChart, _fpChart, _ctaChart, _shadowEqChart })
        {
            ch.IsGlassBackdrop = isGlass;
            ch.IsLightTheme = isLight;
        }
        _csScoreBars.IsLightTheme = isLight;
        _facRadar.IsLightTheme = isLight;
        _facQHist.IsLightTheme = isLight;
        _facDistHist.IsLightTheme = isLight;
        _facAcfChart.IsLightTheme = isLight;
        _facCorrMatrix.IsLightTheme = isLight;
        _simWaterfallBars.IsLightTheme = isLight;
        _simFoldHist.IsLightTheme = isLight;
        _regMatrixHeatmap.IsLightTheme = isLight;
        _asymTierBars.IsLightTheme = isLight;
        _rigorPanel.ApplyTheme(isLight);
        _instPanel.ApplyTheme(isLight);
        _timeMachine.ApplyTheme(isLight, isGlass);
        _mcPanel.ApplyTheme(isLight);
    }

    public void ApplyFont(string cssFont)
    {
        foreach (var ch in new[] { _csChart, _csIcChart, _facChart, _simChart, _stateChart, _fpChart, _ctaChart, _shadowEqChart }) ch.ApplyFont(cssFont);
    }

    public Task RefreshAsync(bool silent = false) => LoadActiveTabAsync(forceRefresh: !silent);

    private async Task LoadActiveTabAsync(bool forceRefresh)
    {
        if (!ResearchCurrent) { _lab.HideReport(); return; }
        if (_txtWhBadge.IsVisible) _ = RefreshWarehouseBadgeAsync(forceRefresh);
        switch (_activeTab)
        {
            case "lab": await _lab.LoadAsync(forceRefresh); break;
            case "rigor": await _rigorPanel.RefreshAsync(forceRefresh); break;
            case "cross": await LoadCsAsync(forceRefresh); break;
            case "factors":
                await Task.WhenAll(LoadSavedFactorsAsync(forceRefresh), EvaluateFactorAsync(forceRefresh));
                break;
            case "backtest": await RunQuickSimAsync(forceRefresh); break;
            case "status": await LoadMarketStateAsync(forceRefresh); break;
            case "strategies":
                await Task.WhenAll(LoadStrategiesAsync(forceRefresh), forceRefresh || !_ctaAutoRan ? RunCtaAsync(forceRefresh) : Task.CompletedTask);
                break;
            case "ai": await LoadAiDispatcherAsync(forceRefresh); break;
            case "institutional": await _instPanel.RefreshAsync(forceRefresh); break;
            case "montecarlo": await _mcPanel.RefreshAsync(forceRefresh); break;
            case "timemachine": await _timeMachine.ResumeAsync(forceRefresh); break;
        }
    }

    // ═══════════════════════════════════════════════════════════════════
    // 数据拉取与渲染（100% 对齐真实后端 JSON 契约）
    // ═══════════════════════════════════════════════════════════════════

    private async Task RefreshWarehouseBadgeAsync(bool force)
    {
        int version = ++_whVersion;
        string key = $"{Market}|{Interval}";
        if (!force && _whCache.TryGetValue(key, out var cached)) { RenderWhBadge(cached); return; }
        _txtWhBadge.Text = "读取样本…";
        var res = await _host.Api.GetAsync($"/api/research/warehouse/status?market={Uri.EscapeDataString(Market)}&interval={Uri.EscapeDataString(Interval)}");
        if (!ResearchCurrent || version != _whVersion) return;
        if (!res.Ok) { _txtWhBadge.Text = "样本库未连接"; return; }
        _whCache[key] = res.Data;
        RenderWhBadge(res.Data);
    }

    private void RenderWhBadge(JsonElement d)
    {
        var rows = d.GetDouble("total_rows", "row_count");
        var sets = d.GetArr("datasets");
        _txtWhBadge.Text = rows.HasValue ? $"样本库  {rows:N0} 行" : sets.Count > 0 ? $"样本库  {sets.Count} 组" : "样本库待同步";
        ToolTip.SetTip(_txtWhBadge, d.GetDouble("db_size_mb") is double mb ? $"{_txtWhBadge.Text} · {mb:0.0} MB" : _txtWhBadge.Text);
    }

    private async Task SyncWarehouseAsync()
    {
        if (!ResearchCurrent || !_syncWarehouse.IsEnabled || _host.PrivacyMasked) return;
        string market = Market, interval = Interval;
        int limit = Limit;
        _syncWarehouse.IsEnabled = false;
        try
        {
            await WithLoaderAsync($"正在同步 {ResearchPool(market)} {interval} 样本…", async () =>
            {
                var res = await _host.Api.PostAsync("/api/research/warehouse/sync",
                    new { market, interval, target_bars = limit, include_derivatives = true }, timeoutSec: 180);
                if (!ResearchCurrent) return;
                var d = res.Data;
                if (!res.Ok || !MarketChannel.Confirmed(d, "ok") || d.GetStr("interval") != interval ||
                    d.GetStr("market") != (market.StartsWith("crypto") ? "crypto" : "tradfi") || d.GetDouble("target_bars") != limit ||
                    d.GetDouble("synced_count") is not double done || d.GetDouble("requested_count") is not double total ||
                    done <= 0 || done > total || total != Math.Truncate(total) || done != Math.Truncate(done))
                {
                    _host.Notify("未核实样本同步结果，请刷新样本库。", true);
                    return;
                }
                _whCache.Clear();
                DesktopCacheService.ClearByPrefix("res_");
                if (market != Market || interval != Interval || limit != Limit || _host.PrivacyMasked) return;
                _host.Notify($"{ResearchPool(market)} {interval}  已同步 {done:0} / {total:0} 个标的", done != total);
                await RefreshWarehouseBadgeAsync(true);
                if (_activeTab == "cross" && market == Market && interval == Interval && limit == Limit) await LoadCsAsync(true);
            });
        }
        finally { _syncWarehouse.IsEnabled = true; }
    }

    private async Task LoadCsAsync(bool force)
    {
        int version = ++_csVersion;
        string market = Market, interval = Interval;
        int limit = Limit;
        string factor = UiFactory.GetComboTag(_cmbCsFactor, "csmom_vol_adj");
        int horizon = int.TryParse(UiFactory.GetComboTag(_cmbCsHorizon, "8"), out int h) ? h : 8;
        string key = BackgroundWarmupService.ResearchCsKey(market, interval, limit, factor, horizon);
        bool Matches(JsonElement data) => data.GetBool("ok") && data.GetStr("market") == market
            && data.GetStr("interval") == interval && data.GetStr("factor_id") == factor
            && data.GetDouble("forward_horizon") == horizon && data.GetObj("summary").ValueKind == JsonValueKind.Object;

        bool hasCache = DesktopCacheService.TryGet(key, out var cached, out var savedAt) && savedAt <= DateTime.UtcNow && !Synthetic(cached) && Matches(cached);
        if (hasCache)
        {
            RenderCs(cached);
            _txtCsGuide.Text = $"缓存 {savedAt.AtDisplayZone():MM-dd HH:mm}   ·   {_txtCsGuide.Text}";
            if (!force && DateTime.UtcNow - savedAt < TimeSpan.FromMinutes(15)) return;
        }
        else
        {
            RenderCs(default);
            _txtCsGuide.Text = "对齐标的与样本时间…";
        }

        async Task Fetch()
        {
            var result = await _host.Api.PostAsync("/api/research/cross-sectional",
                new { market, interval, limit, factor_id = factor, forward_horizon = horizon, oos_ratio = 0.2 }, timeoutSec: 120);
            if (!ResearchCurrent || version != _csVersion || market != Market || interval != Interval || limit != Limit) return;
            if (!result.Ok || !Matches(result.Data))
            {
                _txtCsGuide.Text = hasCache ? $"更新失败，保留 {savedAt.AtDisplayZone():MM-dd HH:mm} 的同条件结果" :
                    result.Ok ? "返回值与本次研究参数不一致，已忽略" : "截面分析未完成，请检查本地样本或重新计算";
                return;
            }
            if (!Synthetic(result.Data)) DesktopCacheService.SetForSession(key, result.Data, _researchSession);
            RenderCs(result.Data);
        }
        if (hasCache) await Fetch();
        else await WithLoaderAsync("计算样本外净值和信息系数…", Fetch, _csChart, _csIcChart);
    }

    private void SetResearchChart(LineChartControl chart, List<JsonElement> points, params (string Key, string Name, string Color)[] fields)
    {
        var lines = new List<ChartSeries>();
        foreach (var field in fields)
        {
            var values = points.Select(p => p.GetDouble(field.Key) ?? double.NaN).ToList();
            if (values.Count(double.IsFinite) < 2) continue;
            lines.Add(new ChartSeries(field.Name, Color.Parse(field.Color), values, FillArea: lines.Count == 0));
        }
        chart.SetData(lines, points.Select(p => FmtUnix(p.GetDouble("t"), Interval != "1d")).ToList(),
            points.FindIndex(p => p.GetBool("is_oos")));
    }

    private void RenderIc(JsonElement d)
    {
        var points = d.GetArr("rolling_cs_ic");
        SetResearchChart(_csIcChart, points.Count > 0 ? points : d.GetArr("ic_series"),
            _cumulativeIc ? ("cum_ic", "累计", "#5795F9") : ("ic", "单期", "#22B39A"));
    }

    private static string Rate(double? value) => value.HasValue ? $"{value:0.0}%" : "--";

    private void RenderCs(JsonElement d)
    {
        var sum = d.GetObj("summary");
        _lastCsData = sum.ValueKind == JsonValueKind.Object ? d : null;
        var ic = sum.GetDouble("oos_mean_ic");
        var sharpe = sum.GetDouble("ls_sharpe_oos");
        static void Display(TextBlock field, double? value, int decimals)
        {
            field.Text = JsonExt.FmtNum(value, decimals);
            field.Foreground = UiFactory.ResBrush(value > 0 ? "GainBrush" : value < 0 ? "LossBrush" : "TextPrimaryBrush", "#8798AC");
        }
        Display(_csIc, ic, 4);
        Display(_csSharpe, sharpe, 2);
        _csIsIc.Text = $"样本内 {JsonExt.FmtNum(sum.GetDouble("is_mean_ic"), 4)}  ·  正值率 {Rate(sum.GetDouble("oos_pos_rate_pct"))}";
        _csPosRate.Text = $"样本外 {JsonExt.FmtNum(sum.GetDouble("ls_rets_oos_count"), 0)} 期";
        _csRet.Text = $"{JsonExt.FmtPct(sum.GetDouble("ls_total_ret_pct"))} / {JsonExt.FmtPct(sum.GetDouble("cta_top_total_ret_pct"))}";
        _csTurn.Text = $"趋势组合平均换手 {Rate(sum.GetDouble("cta_top_avg_turnover") * 100)}";
        _csGrade.Text = d.GetDouble("universe_size") is double count ? $"{count:0} 个标的" : "--";
        _csSource.Text = _lastCsData.HasValue ? ResearchSource(d) : "来源未标明";
        ToolTip.SetTip(_csSource, _csSource.Text);
        string direction = d.GetStr("direction") switch { "reversal" => "反转", "momentum" => "动量", _ => "--" };
        string warning = d.GetStr("horizon_warning");
        string restriction = sum.TryProp("short_leg_executable", out var leg) && leg.ValueKind == JsonValueKind.False
            ? "   ·   空头腿仅供研究" : "";
        _txtCsGuide.Text = _lastCsData.HasValue ?
            $"样本对齐 {JsonExt.FmtNum(d.GetDouble("aligned_bars"), 0)} 根   ·   样本外 {Rate(d.GetDouble("oos_ratio") * 100)}   ·   方向 {direction}{restriction}"
            + (warning.Length > 0 ? $"   ·   {warning}" : "") : "暂无截面结果";
        ToolTip.SetTip(_txtCsGuide, _txtCsGuide.Text);

        SetResearchChart(_csChart, d.GetArr("curves"), ("ls_eq", "多空", "#5795F9"),
            ("gp_ls_eq", "优化多空", "#27BAA8"), ("cta_top_eq", "趋势", "#DB9B30"));
        RenderIc(d);

        var ranks = d.GetArr("latest_ranking").Where(r => r.GetDouble("factor_score").HasValue && r.GetStr("symbol").Length > 0)
            .Select((r, idx) =>
            {
                double score = r.GetNum("factor_score");
                return new CsRankRow($"{idx + 1}", r.GetStr("symbol"), JsonExt.FmtNum(score, 3),
                    JsonExt.FmtNum(r.GetDouble("tsmom"), 3), JsonExt.FmtNum(r.GetDouble("ofi"), 3),
                    JsonExt.FmtPx(r.GetDouble("last_price") is double px && px > 0 ? px : null), score);
            }).ToList();
        _gridCsRanks.SetRows(ranks, r => [r.Rank, r.Sym, r.Score, r.Tsmom, r.Ofi, r.Price], r => (0, Math.Sign(r.RawScore)));
        _csScoreBars.SetItems(ranks.Take(5).Concat(ranks.Skip(Math.Max(5, ranks.Count - 5)))
            .Select(r => new MetricBarItem(r.Sym, r.RawScore, r.Score)));

        var leads = d.GetArr("leaderboard").Where(r => r.GetBool("applicable", true)).Select(r =>
        {
            double? oic = r.GetDouble("oos_mean_ic");
            string detail = r.GetStr("name_cn", "id");
            string label = r.GetStr("id") switch
            {
                "oi_price_divergence_slow" => "持仓与价格背离",
                "oi_funding_momentum" => "持仓与费率动量",
                "funding_carry_slow" => "资金费率套息",
                var id => CrossFactors.FirstOrDefault(f => f.Tag == id).Label ?? detail,
            };
            return new CsLeaderRow(label, detail, JsonExt.FmtNum(r.GetDouble("is_mean_ic"), 4),
                JsonExt.FmtNum(oic, 4), Rate(r.GetDouble("oos_pos_rate_pct")), oic ?? 0);
        }).ToList();
        _gridCsLeader.SetRows(leads, r => [r.Name, r.IsIc, r.OosIc, r.Win], r => (0, Math.Sign(r.RawOos)));
    }

    private void RenderQuickSim(JsonElement d)
    {
        var saMet = d.GetObj("stage_a_fast").GetObj("metrics");
        var sb = d.GetObj("stage_b_simulation");
        var sbMet = sb.GetObj("metrics");
        var exec = sb.GetObj("execution_diagnostics");
        var rg = d.GetObj("reality_gap");

        double? retA = saMet.GetDouble("total_return_pct");
        double? retB = sbMet.GetDouble("total_return_pct");
        double? shB = sbMet.GetDouble("sharpe");
        bool? pass = sb.TryProp("passed_gate", out var verdict) || d.TryProp("passed_gate", out verdict)
            ? verdict.ValueKind switch { JsonValueKind.True => true, JsonValueKind.False => false, _ => null } : null;

        _simA.Text = JsonExt.FmtPct(retA);
        _simA.Foreground = UiFactory.ResBrush(retA > 0 ? "GainBrush" : retA < 0 ? "LossBrush" : "TextPrimaryBrush", "#8798AC");
        _simB.Text = JsonExt.FmtPct(retB);
        _simB.Foreground = UiFactory.ResBrush(retB > 0 ? "GainBrush" : retB < 0 ? "LossBrush" : "TextPrimaryBrush", "#8798AC");
        _simCost.Text = $"摩擦 {Rate(exec.GetDouble("total_cost_pct") ?? rg.GetDouble("cost_drag_pct"))}  ·  成交率 {Rate(exec.GetDouble("queue_fill_rate_pct"))}";
        _simSh.Text = JsonExt.FmtNum(shB, 2);
        _simSh.Foreground = UiFactory.ResBrush(shB > 0 ? "GainBrush" : shB < 0 ? "LossBrush" : "TextPrimaryBrush", "#8798AC");
        _simDd.Text = $"最大回撤 {Rate(sbMet.GetDouble("max_drawdown_pct"))}";
        _simGate.Text = pass.HasValue ? pass.Value ? "通过" : "未通过" : "未评估";
        _simGate.Foreground = UiFactory.ResBrush(!pass.HasValue ? "TextSecondaryBrush" : pass.Value ? "GainBrush" : "LossBrush", "#8798AC");
        string direction = UiFactory.GetComboTag(_simDirection) == "both" ? "多空双向" : "仅做多";
        _txtSimDiag.Text = $"{ResearchSource(d)}   ·   {direction}   ·   收益差 {Metric(rg, "return_gap_pct", "+0.00;-0.00;0.00", " 个百分点")}   ·   夏普差 {Metric(rg, "sharpe_gap", "0.00")}";
        var dr = d.GetObj("date_range");
        _txtSimCurveMeta.Text = dr.GetStr("start_date") is { Length: > 0 } start && dr.GetStr("end_date") is { Length: > 0 } end
            ? $"{start} 至 {end}  ·  {Metric(d, "sample_bars", "N0", " 根")}" : $"样本 {Metric(d, "sample_bars", "N0", " 根")}";
        SetResearchChart(_simChart, d.GetArr("curves"), ("sim_eq", "仿真", "#448DF4"), ("fast_eq", "理论", "#18AFA0"));

        var bars = new List<MetricBarItem>();
        foreach (var cost in rg.GetArr("waterfall"))
        {
            if (cost.GetDouble("drag_pct") is not double impact) continue;
            string name = cost.GetStr("key") switch
            {
                "fees" => "手续费", "impact" => "点差和滑点", "queue" => "排队和追价",
                "funding" => "资金和借券", "risk_guard" => "风控影响", _ => cost.GetStr("label_cn", "key"),
            };
            bars.Add(new MetricBarItem(name, impact, $"{impact:+0.00;-0.00;0.00}%"));
        }
        _simWaterfallBars.SetItems(bars);
        _gridSimWf.SetRows(new[]
        {
            ("排队尝试 / 未成交", $"{Metric(exec, "queue_attempts", "N0")} / {Metric(exec, "queue_misses", "N0")}"),
            ("成交次数", Metric(sbMet, "trade_count", "N0")), ("回撤暂停次数", Metric(exec, "dd_halt_triggers", "N0")),
            ("回撤暂停根数", Metric(exec, "dd_halt_bars", "N0")), ("最短持仓限制触发", Metric(exec, "min_hold_suppressed_bars", "N0")),
            ("利润因子", Metric(sbMet, "profit_factor", "0.00")), ("胜率", Rate(sbMet.GetDouble("win_rate_pct"))),
        }, row => [row.Item1, row.Item2]);
        var folds = d.GetObj("walk_forward").GetArr("folds");
        _simFoldHist.SetBars(folds.Where(f => f.GetDouble("return_pct").HasValue).Select(f =>
            new HistogramBar($"第 {Metric(f, "fold", "0")} 段", f.GetDouble("return_pct")!.Value,
                Metric(f, "return_pct", "+0.0;-0.0;0.0", "%"))).ToList(), "%");
        _gridSimFolds.SetRows(folds, f => [$"第 {Metric(f, "fold", "0")} 段 · {Metric(f, "sample_days", "0")} 天",
            JsonExt.FmtPct(f.GetDouble("return_pct")), Metric(f, "sharpe", "0.00"), Rate(f.GetDouble("max_drawdown_pct"))]);
        _simRegimes.SetRows(sb.GetArr("regime_breakdown"), row => [RegimeNameCn(row.GetStr("regime")), Metric(row, "bars", "0"),
            Metric(row, "active_bars", "0"), JsonExt.FmtPct(row.GetDouble("cum_return_pct")), Metric(row, "sharpe", "0.00"),
            Rate(row.GetDouble("max_drawdown_pct")), Rate(row.GetDouble("win_rate_pct"))]);
    }

    private void OnPrivacyChanged(bool masked)
    {
        if (masked)
        {
            LeaveDispatcher();
            ApplyDispatcherStatusPayload(default);
            ApplyShadowStatusPayload(default);
            ApplyShadowCandsPayload(default);
        }
        else if (_activeTab == "ai") _ = LoadAiDispatcherAsync(true);
        if (_activeTab == "lab") _ = _lab.LoadAsync(true);
        else if (masked) _lab.HideReport();
        _rigorPanel.MaskChanged(masked);
        _instPanel.MaskChanged(masked);
        UpdateStrategyActions();
        _ctaReportRevision++;
        if (masked) _ctaNote.Text = "复核内容已隐藏。";
        _reviewCta.IsEnabled = _compareCta.IsEnabled = !masked && _lastCtaData is JsonElement d && !Synthetic(d);
    }

    public void Dispose()
    {
        _researchClosed = true;
        _lab.HideReport();
        _ctaRevision++;
        _ctaReportRevision++;
        _csVersion++;
        _whVersion++;
        _factorVersion++;
        _libraryVersion++;
        _correlationVersion++;
        _simulationRevision++;
        _dispatchRevision++;
        _host.PrivacyMaskChanged -= OnPrivacyChanged;
        _host.ChannelChanged -= OnFlowChannelChanged;
        _timeMachine.Dispose();
        _rigorPanel.Deactivate();
        _instPanel.Dispose();
        _mcPanel.Dispose();
        _dispPollTimer?.Stop();
        _dispPollTimer = null;
    }
}
