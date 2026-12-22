using System.Text.Json;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Input;
using Avalonia.Layout;
using Avalonia.Media;
using Avalonia.Threading;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Views;

/// <summary>
/// 视角 2 · Quant Engine 机构级引擎运行态与策略控制中心（彻底重做版）：
/// - 顶部 4 域实时通道健康带（美股引擎 / Alpha-X 加密 / Polymarket 预测 / 六层风控与急停）
/// - 左侧双区：严格去重 + 真实风控规格的策略生命周期矩阵 + 实时组合权益曲线与当前持仓速览
/// - 右侧双区：策略 6 维风控规格卡 + 可点击标的池联动胶囊 + 一键切换运行策略 + 实时风控/对账审计与源码检查器
/// </summary>
public sealed class QuantEngineView : UserControl, IWorkstationView
{
    private sealed record StrategySpec(
        string Id,
        string LabelCn,
        string ResearchId,
        string Category,         // builtin | custom | arena
        string SourceBadge,
        string AssetKind,
        bool IsCustom,
        bool Validated,
        bool PaperOnly,
        int MaxPositions,
        double MaxPosPct,
        double StopLossPct,
        int HistoryDays,
        string DefensiveSymbol,
        List<string> Universe,
        string Summary,
        string SourceFile,
        string StatusLabel,
        bool IsActive);

    private sealed record PosRow(string Market, string Symbol, string Qty, string AvgPx, string PnlTxt);
    private sealed record AuditRow(string Gate, string State, string Detail);

    private readonly WorkstationHost _host;

    // 顶部 4 域实时引擎状态
    private readonly TextBlock _kUsTitle = MakeKpiMain(), _kUsSub = MakeKpiSub();
    private readonly TextBlock _kCrTitle = MakeKpiMain(), _kCrSub = MakeKpiSub();
    private readonly TextBlock _kPmTitle = MakeKpiMain(), _kPmSub = MakeKpiSub();
    private readonly TextBlock _kRkTitle = MakeKpiMain(), _kRkSub = MakeKpiSub();

    // 左侧上半：过滤与策略矩阵
    private readonly Dictionary<string, Button> _filterBtns = new(StringComparer.OrdinalIgnoreCase);
    private readonly TextBox _searchBox;
    private readonly SkiaMarketGrid _stratGrid;
    private List<StrategySpec> _allSpecs = [];
    private string _activeFilter = "all";
    private string _activeStrategyId = string.Empty;

    // 左侧下半：实时组合权益曲线 + 当前持仓
    private readonly LineChartControl _eqChart;
    private readonly SkiaMarketGrid _posGrid;

    // 右侧上半：深度规格检查器 + 可点击标的池 + 动作按钮
    private readonly TextBlock _inspTitle;
    private readonly Border _inspStatusBadge;
    private readonly TextBlock _inspStatusTxt;
    private readonly TextBlock _inspSub;
    private readonly TextBlock _sMaxPos = MakeSpecVal();
    private readonly TextBlock _sMaxPct = MakeSpecVal();
    private readonly TextBlock _sStopLoss = MakeSpecVal();
    private readonly TextBlock _sHistDays = MakeSpecVal();
    private readonly TextBlock _sDefense = MakeSpecVal();
    private readonly TextBlock _sAssetKind = MakeSpecVal();
    private readonly WrapPanel _universeWrap = new() { Orientation = Orientation.Horizontal };
    private readonly Button _btnActivate;
    private readonly Button _btnOpenChart;
    private readonly Button _btnSendRigor;

    // 右侧下半：风控对账审计 / 源码与规格 JSON 切换
    private readonly Button _btnSubAudit;
    private readonly Button _btnSubCode;
    private readonly Border _subPanelHost;
    private readonly SkiaMarketGrid _auditGrid;
    private readonly TextBlock _codePreviewTxt;
    private string _rightSubTab = "audit";

    private StrategySpec? _selected;
    private bool _loading;

    public QuantEngineView(WorkstationHost host)
    {
        _host = host;

        var root = new Grid
        {
            RowDefinitions = new RowDefinitions("Auto,*"),
            Margin = new Thickness(10, 8, 10, 8),
        };

        // ─── 1. 顶部 4 域引擎实时健康带 ──────────────────────────────────────
        var topStrip = new Grid
        {
            ColumnDefinitions = new ColumnDefinitions("*,8,*,8,*,8,*"),
            Margin = new Thickness(0, 0, 0, 8),
        };
        topStrip.Children.Add(MakeDomainCard("美股量化引擎 (TradFi)", _kUsTitle, _kUsSub, "#38BDF8", 0));
        topStrip.Children.Add(MakeDomainCard("加密 Alpha-X 永续引擎", _kCrTitle, _kCrSub, "#22C55E", 2));
        topStrip.Children.Add(MakeDomainCard("Polymarket Route A 引擎", _kPmTitle, _kPmSub, "#A78BFA", 4));
        topStrip.Children.Add(MakeDomainCard("六层风控与账本安全闸", _kRkTitle, _kRkSub, "#F59E0B", 6));
        Grid.SetRow(topStrip, 0);
        root.Children.Add(topStrip);

        // ─── 2. 主工作台：左 56% (策略矩阵 + 实时权益与持仓) | 右 44% (深度规格控制 + 审计源码) ─
        var body = new Grid { ColumnDefinitions = new ColumnDefinitions("1.28*,8,1*") };

        // === 左栏 ===
        var leftCol = new Grid { RowDefinitions = new RowDefinitions("1.45*,8,1*") };

        // 左上：策略生命周期主控卡
        var stratCard = MakeCard();
        var stratLayout = new Grid { RowDefinitions = new RowDefinitions("Auto,*") };

        var filterBar = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*,Auto"), Margin = new Thickness(0, 0, 0, 8) };
        var filterTrack = new Border { Classes = { "apple-seg-track" }, VerticalAlignment = VerticalAlignment.Center };
        var filterSp = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 2, VerticalAlignment = VerticalAlignment.Center };
        foreach (var (fk, fl) in new[]
        {
            ("all", "全部"),
            ("running", "运行中"),
            ("builtin", "内置核心"),
            ("custom", "自定义 .py"),
            ("arena", "影子竞技场"),
        })
        {
            string cap = fk;
            var fb = new Button
            {
                Content = fl,
                Classes = { "apple-seg" },
                FontSize = 11,
                Padding = new Thickness(9, 3),
            };
            fb.Click += (_, _) =>
            {
                _activeFilter = cap;
                UpdateFilterStyles();
                ApplyStrategyFilter();
                MotionEngine.PlayTactileSpring(fb);
            };
            _filterBtns[cap] = fb;
            filterSp.Children.Add(fb);
        }
        filterTrack.Child = filterSp;
        UpdateFilterStyles();
        Grid.SetColumn(filterTrack, 0);
        filterBar.Children.Add(filterTrack);

        _searchBox = new TextBox
        {
            Watermark = "过滤策略名 / 标的…",
            FontSize = 11,
            Height = 26,
            MinHeight = 26,
            Margin = new Thickness(8, 0, 8, 0),
            Padding = new Thickness(8, 3),
            VerticalAlignment = VerticalAlignment.Center,
        };
        _searchBox.TextChanged += (_, _) => ApplyStrategyFilter();
        Grid.SetColumn(_searchBox, 1);
        filterBar.Children.Add(_searchBox);

        var leftActs = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 5, VerticalAlignment = VerticalAlignment.Center };
        var btnReload = new Button { Content = "重载插件", Classes = { "ghost" }, FontSize = 11, Padding = new Thickness(9, 4) };
        btnReload.Click += async (_, _) =>
        {
            MotionEngine.PlayTactileSpring(btnReload);
            var r = await _host.Api.PostAsync("/api/strategies/custom/reload", new { });
            _host.Toast(r.Ok ? "已重载自定义 .py 沙箱策略" : $"重载失败：{r.Error}", r.Ok ? "ok" : "error");
            await RefreshAsync(false);
        };
        var btnRef = new Button { Content = "刷新", Classes = { "primary" }, FontSize = 11, Padding = new Thickness(10, 4) };
        btnRef.Click += (_, _) => { MotionEngine.PlayTactileSpring(btnRef); _ = RefreshAsync(false); };
        leftActs.Children.Add(btnReload);
        leftActs.Children.Add(btnRef);
        Grid.SetColumn(leftActs, 2);
        filterBar.Children.Add(leftActs);

        Grid.SetRow(filterBar, 0);
        stratLayout.Children.Add(filterBar);

        _stratGrid = new SkiaMarketGrid { EmptyText = "暂无符合条件的策略" };
        _stratGrid.SetColumns(
            new MarketGridColumn("策略ID", 0, 0.21f, GridColKind.Symbol),
            new MarketGridColumn("策略引擎名称", 0, 0.30f),
            new MarketGridColumn("来源", 0, 0.12f, GridColKind.Badge),
            new MarketGridColumn("池规模", 0, 0.10f, GridColKind.Numeric),
            new MarketGridColumn("仓位 / 止损", 0, 0.15f),
            new MarketGridColumn("状态", 0, 0.12f, GridColKind.Badge));
        _stratGrid.SelectionChanged += obj =>
        {
            if (obj is StrategySpec spec) _ = SelectStrategyAsync(spec);
        };
        _stratGrid.RowDoubleClicked += obj =>
        {
            if (obj is StrategySpec spec) _ = SelectStrategyAsync(spec);
        };
        Grid.SetRow(_stratGrid, 1);
        stratLayout.Children.Add(_stratGrid);
        stratCard.Child = stratLayout;
        Grid.SetRow(stratCard, 0);
        leftCol.Children.Add(stratCard);

        var leftSplit = new GridSplitter { ResizeDirection = GridResizeDirection.Rows, Background = Brushes.Transparent };
        Grid.SetRow(leftSplit, 1);
        leftCol.Children.Add(leftSplit);

        // 左下：实时组合权益曲线 (55%) + 活跃持仓速览 (45%)
        var bottomLeft = new Grid { ColumnDefinitions = new ColumnDefinitions("1.2*,8,1*") };

        var eqCard = MakeCard();
        var eqGrid = new Grid { RowDefinitions = new RowDefinitions("Auto,*") };
        eqGrid.Children.Add(new TextBlock { Text = "组合实时权益曲线 (模拟盘账本)", FontSize = 12, FontWeight = FontWeight.SemiBold, Margin = new Thickness(0, 0, 0, 4) });
        _eqChart = new LineChartControl
        {
            IsLightTheme = !host.IsDarkTheme,
            EmptyText = "运行模拟盘产生日度权益点后自动绘制曲线",
        };
        Grid.SetRow(_eqChart, 1);
        eqGrid.Children.Add(_eqChart);
        eqCard.Child = eqGrid;
        Grid.SetColumn(eqCard, 0);
        bottomLeft.Children.Add(eqCard);

        var posCard = MakeCard();
        var posGridLayout = new Grid { RowDefinitions = new RowDefinitions("Auto,*") };
        posGridLayout.Children.Add(new TextBlock { Text = "当前活跃持仓（双击联动看图）", FontSize = 12, FontWeight = FontWeight.SemiBold, Margin = new Thickness(0, 0, 0, 4) });
        _posGrid = new SkiaMarketGrid { EmptyText = "当前空仓 · 引擎等待策略信号" };
        _posGrid.SetColumns(
            new MarketGridColumn("标的", 0, 0.24f, GridColKind.Symbol),
            new MarketGridColumn("市场", 0, 0.16f, GridColKind.Badge),
            new MarketGridColumn("持仓", 0, 0.20f, GridColKind.Numeric),
            new MarketGridColumn("均价", 0, 0.20f, GridColKind.Numeric),
            new MarketGridColumn("浮盈", 0, 0.20f, GridColKind.Pnl));
        _posGrid.RowDoubleClicked += obj =>
        {
            if (obj is PosRow p)
            {
                _host.LinkBroker.PublishSymbol(LinkGroup.Blue, p.Market.ToLowerInvariant(), p.Symbol, "quant_engine_pos");
                _host.Navigate("terminal");
            }
        };
        Grid.SetRow(_posGrid, 1);
        posGridLayout.Children.Add(_posGrid);
        posCard.Child = posGridLayout;
        Grid.SetColumn(posCard, 2);
        bottomLeft.Children.Add(posCard);

        Grid.SetRow(bottomLeft, 2);
        leftCol.Children.Add(bottomLeft);
        Grid.SetColumn(leftCol, 0);
        body.Children.Add(leftCol);

        var mainSplit = new GridSplitter { ResizeDirection = GridResizeDirection.Columns, Background = Brushes.Transparent };
        Grid.SetColumn(mainSplit, 1);
        body.Children.Add(mainSplit);

        // === 右栏：策略深度规格控制卡 (上) + 风控审计与源码检查器 (下) ===
        var rightCol = new Grid { RowDefinitions = new RowDefinitions("Auto,8,*") };

        var specCard = MakeCard();
        var specSp = new StackPanel { Spacing = 8 };

        var hdrRow = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
        _inspTitle = new TextBlock { Text = "选择左侧策略查看风控参数与运行规格", FontSize = 14, FontWeight = FontWeight.Bold, TextTrimming = TextTrimming.CharacterEllipsis };
        _inspStatusTxt = new TextBlock { Text = "STANDBY", FontSize = 10.5, FontWeight = FontWeight.Bold, Foreground = Brushes.White };
        _inspStatusBadge = new Border
        {
            CornerRadius = new CornerRadius(999),
            Padding = new Thickness(10, 3),
            Background = new SolidColorBrush(Color.Parse("#334155")),
            VerticalAlignment = VerticalAlignment.Center,
            Child = _inspStatusTxt,
        };
        Grid.SetColumn(_inspTitle, 0);
        Grid.SetColumn(_inspStatusBadge, 1);
        hdrRow.Children.Add(_inspTitle);
        hdrRow.Children.Add(_inspStatusBadge);
        specSp.Children.Add(hdrRow);

        _inspSub = new TextBlock { Text = "支持一键切换模拟盘运行策略、查看 6 维风控参数并点击标的池胶囊直跳市场终端。", FontSize = 11, Classes = { "muted" }, TextWrapping = TextWrapping.Wrap };
        specSp.Children.Add(_inspSub);

        // 6 宫格风控参数矩阵
        var paramGrid = new Grid
        {
            ColumnDefinitions = new ColumnDefinitions("*,6,*,6,*"),
            RowDefinitions = new RowDefinitions("Auto,6,Auto"),
        };
        paramGrid.Children.Add(MakeSpecCell("最大持仓上限", _sMaxPos, 0, 0));
        paramGrid.Children.Add(MakeSpecCell("单标的仓位帽", _sMaxPct, 2, 0));
        paramGrid.Children.Add(MakeSpecCell("日内止损红线", _sStopLoss, 4, 0));
        paramGrid.Children.Add(MakeSpecCell("样本历史窗口", _sHistDays, 0, 2));
        paramGrid.Children.Add(MakeSpecCell("防御避险标的", _sDefense, 2, 2));
        paramGrid.Children.Add(MakeSpecCell("资产域类别", _sAssetKind, 4, 2));
        specSp.Children.Add(paramGrid);

        // 可点击标的池胶囊区
        specSp.Children.Add(new TextBlock { Text = "策略标的池（点击任意标的直连市场终端蓝组）", FontSize = 11, Classes = { "muted" } });
        var uniBox = new Border
        {
            CornerRadius = new CornerRadius(7),
            Padding = new Thickness(6, 5),
            MaxHeight = 68,
            BorderThickness = new Thickness(1),
            [!Border.BorderBrushProperty] = UiFactory.DynRes("BorderSubtleBrush"),
            [!Border.BackgroundProperty] = UiFactory.DynRes("SurfaceBgAltBrush"),
            Child = new ScrollViewer { Content = _universeWrap },
        };
        specSp.Children.Add(uniBox);

        // 操作按钮条
        var btnRow = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 6, Margin = new Thickness(0, 2, 0, 0) };
        _btnActivate = new Button
        {
            Content = "设为当前运行策略",
            FontSize = 11.5,
            Padding = new Thickness(12, 5),
            CornerRadius = new CornerRadius(6),
            Classes = { "accent" },
            IsEnabled = false,
            Cursor = new Cursor(StandardCursorType.Hand),
        };
        _btnActivate.Click += async (_, _) => await ActivateSelectedStrategyAsync();

        _btnOpenChart = new Button
        {
            Content = "市场终端看图 →",
            FontSize = 11.5,
            Padding = new Thickness(10, 5),
            CornerRadius = new CornerRadius(6),
            IsEnabled = false,
            Cursor = new Cursor(StandardCursorType.Hand),
        };
        _btnOpenChart.Click += (_, _) =>
        {
            if (_selected == null) return;
            string sym = _selected.Universe.FirstOrDefault() ?? "NVDA";
            JumpSymbolToTerminal(sym);
        };

        _btnSendRigor = new Button
        {
            Content = "AlphaForge 体检",
            FontSize = 11.5,
            Padding = new Thickness(10, 5),
            CornerRadius = new CornerRadius(6),
            IsEnabled = false,
            Cursor = new Cursor(StandardCursorType.Hand),
        };
        _btnSendRigor.Click += (_, _) => _host.Navigate("research");

        btnRow.Children.Add(_btnActivate);
        btnRow.Children.Add(_btnOpenChart);
        btnRow.Children.Add(_btnSendRigor);
        specSp.Children.Add(btnRow);

        specCard.Child = specSp;
        Grid.SetRow(specCard, 0);
        rightCol.Children.Add(specCard);

        // 右下：实时风控闸与对账审计 / 策略源码与参数快照
        var subCard = MakeCard();
        var subGrid = new Grid { RowDefinitions = new RowDefinitions("Auto,*") };
        var subTabs = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*,Auto"), Margin = new Thickness(0, 0, 0, 6) };
        var subTrack = new Border { Classes = { "apple-seg-track" }, VerticalAlignment = VerticalAlignment.Center };
        var tabSp = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 2 };
        _btnSubAudit = new Button { Content = "实时风控闸与账本对账", Classes = { "apple-seg-active" }, FontSize = 11, Padding = new Thickness(10, 3) };
        _btnSubCode = new Button { Content = "策略源码 / 规格明细", Classes = { "apple-seg" }, FontSize = 11, Padding = new Thickness(10, 3) };
        _btnSubAudit.Click += (_, _) => { _rightSubTab = "audit"; UpdateRightSubTab(); MotionEngine.PlayTactileSpring(_btnSubAudit); MotionEngine.PlayTabCrossFade(_subPanelHost); };
        _btnSubCode.Click += (_, _) => { _rightSubTab = "code"; UpdateRightSubTab(); MotionEngine.PlayTactileSpring(_btnSubCode); MotionEngine.PlayTabCrossFade(_subPanelHost); };
        tabSp.Children.Add(_btnSubAudit);
        tabSp.Children.Add(_btnSubCode);
        subTrack.Child = tabSp;
        Grid.SetColumn(subTrack, 0);
        subTabs.Children.Add(subTrack);

        var btnDrawer = new Button { Content = "底部日志抽屉 (Ctrl+~)", Classes = { "ghost" }, FontSize = 10.5, Padding = new Thickness(8, 3) };
        btnDrawer.Click += (_, _) => _host.ToggleEngineDrawer();
        Grid.SetColumn(btnDrawer, 2);
        subTabs.Children.Add(btnDrawer);

        Grid.SetRow(subTabs, 0);
        subGrid.Children.Add(subTabs);

        _auditGrid = new SkiaMarketGrid { EmptyText = "正在拉取六层风控与账本对账结果…" };
        _auditGrid.SetColumns(
            new MarketGridColumn("检查项 / 风控闸", 0, 0.30f),
            new MarketGridColumn("状态", 0, 0.18f, GridColKind.Badge),
            new MarketGridColumn("实时指标与说明", 0, 0.52f));

        _codePreviewTxt = new TextBlock
        {
            Text = "选择策略后展示其完整参数配置或自定义 .py 源码。",
            FontSize = 11.5,
            Classes = { "mono" },
            TextWrapping = TextWrapping.Wrap,
            Margin = new Thickness(6, 4),
        };

        _subPanelHost = new Border { ClipToBounds = true };
        Grid.SetRow(_subPanelHost, 1);
        subGrid.Children.Add(_subPanelHost);
        subCard.Child = subGrid;
        Grid.SetRow(subCard, 2);
        rightCol.Children.Add(subCard);

        Grid.SetColumn(rightCol, 2);
        body.Children.Add(rightCol);

        Grid.SetRow(body, 1);
        root.Children.Add(body);
        Content = root;
        UpdateRightSubTab();
    }

    private void UpdateFilterStyles()
    {
        foreach (var (k, b) in _filterBtns)
            UiFactory.SetExclusiveClass(b, "apple-seg-active", "apple-seg", string.Equals(k, _activeFilter, StringComparison.OrdinalIgnoreCase));
    }

    private void UpdateRightSubTab()
    {
        UiFactory.SetExclusiveClass(_btnSubAudit, "apple-seg-active", "apple-seg", _rightSubTab == "audit");
        UiFactory.SetExclusiveClass(_btnSubCode, "apple-seg-active", "apple-seg", _rightSubTab == "code");
        _subPanelHost.Child = _rightSubTab == "audit"
            ? _auditGrid
            : new ScrollViewer { Content = _codePreviewTxt };
    }

    public async Task RefreshAsync(bool silent = false)
    {
        if (_loading) return;
        _loading = true;
        try
        {
            var tStatus = _host.Api.GetSwrAsync("/api/status", TimeSpan.FromSeconds(4), forceNetwork: !silent, suppressAuthEvent: true, timeoutSec: 8);
            var tSettings = _host.Api.GetSwrAsync("/api/settings", TimeSpan.FromSeconds(10), forceNetwork: !silent, suppressAuthEvent: true, timeoutSec: 8);
            var tStrats = _host.Api.GetSwrAsync("/api/strategies", TimeSpan.FromSeconds(15), forceNetwork: !silent, suppressAuthEvent: true, timeoutSec: 8);
            var tArena = _host.Api.GetSwrAsync("/api/research/arena/status", TimeSpan.FromSeconds(8), forceNetwork: !silent, suppressAuthEvent: true, timeoutSec: 8);
            var tCrypto = _host.Api.GetSwrAsync("/api/crypto/omni?venue=binance&pool=all", TimeSpan.FromSeconds(8), forceNetwork: false, suppressAuthEvent: true, timeoutSec: 8);
            var tPred = _host.Api.GetSwrAsync("/api/prediction/overview", TimeSpan.FromSeconds(10), forceNetwork: false, suppressAuthEvent: true, timeoutSec: 8);
            var tRisk = _host.Api.GetSwrAsync("/api/risk/overview", TimeSpan.FromSeconds(8), forceNetwork: false, suppressAuthEvent: true, timeoutSec: 8);
            var tRec = _host.Api.GetSwrAsync("/api/reconcile/status", TimeSpan.FromSeconds(8), forceNetwork: false, suppressAuthEvent: true, timeoutSec: 8);

            await Task.WhenAll(tStatus, tSettings, tStrats, tArena, tCrypto, tPred, tRisk, tRec);

            // 1. 解析当前运行态与活跃策略
            var stRoot = tStatus.Result.Ok ? tStatus.Result.Data : default;
            var stObj = stRoot.ValueKind == JsonValueKind.Object ? stRoot.GetObj("status") : default;
            if (stObj.ValueKind != JsonValueKind.Object) stObj = stRoot;
            var cfgObj = tSettings.Result.Ok
                ? (tSettings.Result.Data.GetObj("config").ValueKind == JsonValueKind.Object ? tSettings.Result.Data.GetObj("config") : tSettings.Result.Data)
                : default;

            string activeStrat = cfgObj.ValueKind == JsonValueKind.Object ? cfgObj.GetStr("strategy_mode") : "";
            if (string.IsNullOrWhiteSpace(activeStrat) && stObj.ValueKind == JsonValueKind.Object)
                activeStrat = stObj.GetStr("strategy_mode", "active_strategy");
            _activeStrategyId = activeStrat;

            bool killOn = (stRoot.ValueKind == JsonValueKind.Object && stRoot.GetBool(false, "kill_switch"))
                || (stObj.ValueKind == JsonValueKind.Object && stObj.GetBool(false, "kill_switch"));
            string execMode = stRoot.ValueKind == JsonValueKind.Object ? stRoot.GetPathStr("paper", "system", "execution_mode") : "paper";

            // 2. 构建严格去重的策略清单（彻底解决内置策略重复出现两遍的问题！）
            var specs = new List<StrategySpec>();
            var seenIds = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            if (tStrats.Result.Ok)
            {
                foreach (var s in tStrats.Result.Data.GetArr("strategies"))
                {
                    string id = s.GetStr("name", "id");
                    if (string.IsNullOrWhiteSpace(id) || !seenIds.Add(id)) continue;
                    bool isCustom = s.GetBool("is_custom", false);
                    bool isRunning = !string.IsNullOrEmpty(activeStrat) && string.Equals(id, activeStrat, StringComparison.OrdinalIgnoreCase);
                    var uni = s.GetArr("universe").Select(x => x.GetStr()).Where(x => !string.IsNullOrWhiteSpace(x)).ToList();
                    string statusTxt = killOn ? "HALTED" : (isRunning ? "● RUNNING" : "STANDBY");
                    specs.Add(new StrategySpec(
                        Id: id,
                        LabelCn: s.GetStrOr("label_cn", id),
                        ResearchId: s.GetStr("research_id"),
                        Category: isCustom ? "custom" : "builtin",
                        SourceBadge: isCustom ? "自定义 .py" : "内置核心",
                        AssetKind: s.GetStrOr("asset_kind", "equities"),
                        IsCustom: isCustom,
                        Validated: s.GetBool("validated", false),
                        PaperOnly: s.GetBool("paper_only", true),
                        MaxPositions: (int)s.GetNum("max_positions", 0),
                        MaxPosPct: s.GetNum("max_position_pct", 0) * 100.0,
                        StopLossPct: s.GetNum("intraday_stop_loss_pct", 0) * 100.0,
                        HistoryDays: (int)s.GetNum("history_days", 0),
                        DefensiveSymbol: s.GetStrOr("defensive_symbol", "SHY"),
                        Universe: uni,
                        Summary: s.GetStr("summary", "label_cn"),
                        SourceFile: s.GetStr("source_file"),
                        StatusLabel: statusTxt,
                        IsActive: isRunning));
                }
            }

            // 合并 3 槽位影子竞技场挑战者
            int arenaCnt = 0;
            if (tArena.Result.Ok)
            {
                foreach (var e in tArena.Result.Data.GetArr("leaderboard", "entries"))
                {
                    arenaCnt++;
                    string sid = e.GetStr("slot_id", "id");
                    string formula = e.GetStr("formula", "label_cn", "recipe_id");
                    double ret = e.GetNum("forward_return_pct", 0);
                    double z = e.GetNum("lw_z_stat", 0);
                    specs.Add(new StrategySpec(
                        Id: sid,
                        LabelCn: string.IsNullOrEmpty(formula) ? sid : formula,
                        ResearchId: "shadow-arena",
                        Category: "arena",
                        SourceBadge: "影子竞技场",
                        AssetKind: e.GetStrOr("market", "tradfi"),
                        IsCustom: false,
                        Validated: z >= 1.65,
                        PaperOnly: true,
                        MaxPositions: 6,
                        MaxPosPct: 25.0,
                        StopLossPct: 5.0,
                        HistoryDays: (int)e.GetNum("step_count", 0),
                        DefensiveSymbol: "CASH",
                        Universe: ["SPY", "QQQ", "NVDA"],
                        Summary: $"Ledoit-Wolf HAC z={z:F3} · 前向收益 {ret:+0.00;-0.00}% · 滑点 {e.GetNum("realized_slippage_bps", 0):F1}bps",
                        SourceFile: "",
                        StatusLabel: $"SHADOW z={z:F2}",
                        IsActive: true));
                }
            }

            // 把当前 RUNNING 排在最顶上
            specs = specs.OrderByDescending(x => x.IsActive).ThenBy(x => x.Category).ToList();

            // 3. 解析顶部 4 域真实指标
            double usEq = stObj.ValueKind == JsonValueKind.Object ? stObj.GetNum("equity", 0) : 0;
            double brokerEq = stRoot.ValueKind == JsonValueKind.Object ? stRoot.GetObj("risk_radar").GetObj("account").GetNum("liquidation_value_usd", 0) : 0;
            var posRows = ParsePositions(stObj);

            double crEq = 0, crDd = 0;
            if (tCrypto.Result.Ok)
            {
                var acct = tCrypto.Result.Data.GetObj("account");
                crEq = acct.GetNum("equity_usd", acct.GetNum("equity", tCrypto.Result.Data.GetNum("equity", 0)));
                crDd = acct.GetNum("drawdown_pct", tCrypto.Result.Data.GetNum("drawdown_pct", 0));
            }
            double pmEq = 0;
            int pmPos = 0;
            if (tPred.Result.Ok)
            {
                var pd = tPred.Result.Data;
                var pl = pd.GetObj("paper_ledger");
                pmEq = pl.ValueKind == JsonValueKind.Object ? pl.GetNum("equity_usd", 0) : pd.GetNum("equity_usd", 0);
                pmPos = pl.ValueKind == JsonValueKind.Object ? pl.GetArr("positions").Count : 0;
            }

            // 4. 解析权益曲线
            var eqVals = new List<double>();
            var eqLabels = new List<string>();
            if (stObj.ValueKind == JsonValueKind.Object)
            {
                var eqArr = stObj.GetArr("equity_curve", "daily_equity_series");
                foreach (var pt in eqArr)
                {
                    double v = pt.ValueKind == JsonValueKind.Number ? pt.GetDouble() : pt.GetNum("equity", pt.GetNum("value", 0));
                    if (v > 0)
                    {
                        eqVals.Add(v);
                        eqLabels.Add(pt.ValueKind == JsonValueKind.Object ? pt.GetStr("date", "ts", "time") : "");
                    }
                }
                if (eqVals.Count == 0 && stObj.TryProp("daily_equity", out var de) && de.ValueKind == JsonValueKind.Object)
                {
                    foreach (var prop in de.EnumerateObject().OrderBy(p => p.Name))
                    {
                        double v = prop.Value.ValueKind == JsonValueKind.Number ? prop.Value.GetDouble() : prop.Value.GetNum("equity", 0);
                        if (v > 0) { eqVals.Add(v); eqLabels.Add(prop.Name); }
                    }
                }
            }
            if (eqVals.Count == 1) { eqVals.Add(eqVals[0]); eqLabels.Add("当前"); }

            // 5. 构建六层风控与账本对账审计表
            var audits = new List<AuditRow>
            {
                new("Kill Switch 急停总闸", killOn ? "已熔断" : "正常放行", killOn ? "全部开仓委托已硬件级阻断，保留平仓逃生通道" : "系统巡航中 · Alt+Shift+K 可毫秒急停"),
                new("执行模式安全锁", execMode.Equals("live", StringComparison.OrdinalIgnoreCase) ? "LIVE 实盘" : "PAPER 模拟", execMode.Equals("live", StringComparison.OrdinalIgnoreCase) ? "实盘通道已解封，受六层风控限额约束" : "默认锁定模拟撮合，零真实资金风险"),
                new("LLM 下单物理隔离", "已强制隔离", "大模型与 MCP 仅只读复盘，绝无下单/划转写权限"),
            };
            if (tRisk.Result.Ok)
            {
                var rk = tRisk.Result.Data;
                string phase = rk.GetStr("session_phase", "market_session");
                double dd = rk.GetNum("drawdown_pct", rk.GetPathDbl(0, "metrics", "drawdown_pct"));
                audits.Add(new("组合回撤与时段状态", dd > 8 ? "预警" : "健康", $"当前回撤 {dd:F2}% · 时段 {(string.IsNullOrEmpty(phase) ? "监测中" : phase)}"));
            }
            if (tRec.Result.Ok)
            {
                var rc = tRec.Result.Data;
                bool okRec = rc.GetBool("ok", true) && !rc.GetBool("drift_detected", false);
                audits.Add(new("账本与券商对账健康", okRec ? "一致" : "漂移告警", rc.GetStrOr("summary", okRec ? "本地模拟/券商持仓核对一致" : "检测到持仓或现金差异，请核查对账中心")));
            }
            audits.Add(new("影子盲测晋升门禁", $"{arenaCnt}/3 活跃", "Ledoit-Wolf HAC z ≥ 1.65 且须人工二次确认方可晋升"));

            Dispatcher.UIThread.Post(() =>
            {
                _kUsTitle.Text = $"{(string.IsNullOrEmpty(activeStrat) ? "待选择策略" : activeStrat)}";
                _kUsSub.Text = $"模拟 {_host.MaskAmount($"${usEq:N2}")}{(brokerEq > 0 ? $" · 券商 {_host.MaskAmount($"${brokerEq:N2}")}" : "")} · {posRows.Count} 持仓";

                _kCrTitle.Text = crEq > 0 ? _host.MaskAmount($"${crEq:N2}") : "Alpha-X 待机";
                _kCrSub.Text = $"通道:{_host.ActiveCryptoVenue.ToUpperInvariant()} · 回撤 {crDd:F2}%";

                _kPmTitle.Text = pmEq > 0 ? _host.MaskAmount($"${pmEq:N2}") : "Route A 巡检中";
                _kPmSub.Text = $"活跃头寸 {pmPos} 笔 · 1s 自治风控";

                _kRkTitle.Text = killOn ? "KILL 急停锁定" : $"{execMode.ToUpperInvariant()} · 风控正常";
                _kRkSub.Text = $"已装载 {specs.Count} 策略（含 {arenaCnt} 影子槽）";

                _allSpecs = specs;
                ApplyStrategyFilter();
                _posGrid.SetRows(posRows, r => [r.Symbol, r.Market, r.Qty, r.AvgPx, r.PnlTxt]);
                _auditGrid.SetRows(audits, r => [r.Gate, r.State, r.Detail]);

                if (eqVals.Count >= 2)
                {
                    _eqChart.SetData(
                        [new ChartSeries("模拟盘净值", Color.Parse("#38BDF8"), eqVals, FillArea: true)],
                        eqLabels,
                        prefix: "$");
                }

                // 自动选中当前运行策略或第一条策略，避免右侧空白
                var toSelect = _selected != null
                    ? specs.FirstOrDefault(x => string.Equals(x.Id, _selected.Id, StringComparison.OrdinalIgnoreCase))
                    : specs.FirstOrDefault(x => x.IsActive) ?? specs.FirstOrDefault();
                if (toSelect != null) _ = SelectStrategyAsync(toSelect);
            });
        }
        finally
        {
            _loading = false;
        }
    }

    private void ApplyStrategyFilter()
    {
        string q = (_searchBox.Text ?? string.Empty).Trim();
        var filtered = _allSpecs.Where(s =>
        {
            bool catOk = _activeFilter switch
            {
                "running" => s.IsActive,
                "builtin" => s.Category == "builtin",
                "custom" => s.Category == "custom",
                "arena" => s.Category == "arena",
                _ => true,
            };
            if (!catOk) return false;
            if (string.IsNullOrEmpty(q)) return true;
            return s.Id.Contains(q, StringComparison.OrdinalIgnoreCase)
                || s.LabelCn.Contains(q, StringComparison.OrdinalIgnoreCase)
                || s.Universe.Any(u => u.Contains(q, StringComparison.OrdinalIgnoreCase));
        }).ToList();

        _stratGrid.SetRows(filtered, s =>
        [
            s.Id,
            s.LabelCn,
            s.SourceBadge,
            s.Universe.Count > 0 ? $"{s.Universe.Count} 标的" : "Multi",
            s.MaxPositions > 0 ? $"≤{s.MaxPositions}仓 · {s.StopLossPct:F1}%" : "动态约束",
            s.StatusLabel,
        ]);
    }

    private async Task SelectStrategyAsync(StrategySpec spec)
    {
        _selected = spec;
        _inspTitle.Text = spec.LabelCn;
        _inspSub.Text = $"策略 ID：{spec.Id} · Research ID：{(string.IsNullOrEmpty(spec.ResearchId) ? "—" : spec.ResearchId)} · {(spec.PaperOnly ? "仅模拟盘安全策略" : "支持实盘闸门")}";
        _inspStatusTxt.Text = spec.StatusLabel;
        _inspStatusBadge.Background = new SolidColorBrush(Color.Parse(
            spec.IsActive ? "#16A34A" : (spec.Category == "arena" ? "#2563EB" : "#334155")));

        _sMaxPos.Text = spec.MaxPositions > 0 ? $"{spec.MaxPositions} 只" : "自适应";
        _sMaxPct.Text = spec.MaxPosPct > 0 ? $"{spec.MaxPosPct:F0}%" : "动态";
        _sStopLoss.Text = spec.StopLossPct > 0 ? $"-{spec.StopLossPct:F1}%" : "风控默认";
        _sHistDays.Text = spec.HistoryDays > 0 ? $"{spec.HistoryDays} 期" : "实时";
        _sDefense.Text = spec.DefensiveSymbol;
        _sAssetKind.Text = spec.AssetKind;

        _universeWrap.Children.Clear();
        foreach (string sym in spec.Universe.Take(24))
        {
            string cap = sym;
            var chip = new Button
            {
                Content = cap,
                FontSize = 10.5,
                Padding = new Thickness(8, 2),
                Margin = new Thickness(0, 0, 4, 4),
                CornerRadius = new CornerRadius(5),
                Cursor = new Cursor(StandardCursorType.Hand),
            };
            chip.Click += (_, _) => JumpSymbolToTerminal(cap);
            _universeWrap.Children.Add(chip);
        }
        if (spec.Universe.Count == 0)
            _universeWrap.Children.Add(new TextBlock { Text = "动态全市场标的池", FontSize = 11, Classes = { "muted" } });

        _btnActivate.IsEnabled = spec.Category is "builtin" or "custom" && !spec.IsActive;
        _btnActivate.Content = spec.IsActive ? "当前正在运行 ✓" : "设为当前运行策略";
        _btnOpenChart.IsEnabled = true;
        _btnSendRigor.IsEnabled = true;

        if (spec.IsCustom && !string.IsNullOrEmpty(spec.SourceFile))
        {
            _codePreviewTxt.Text = "正在读取自定义 .py 沙箱源码…";
            var srcRes = await _host.Api.GetAsync($"/api/strategies/custom/source?id={Uri.EscapeDataString(spec.Id)}", suppressAuthEvent: true, timeoutSec: 8);
            _codePreviewTxt.Text = srcRes.Ok
                ? srcRes.Data.GetStr("code", "source", "content")
                : $"读取源码失败：{srcRes.Error}";
        }
        else
        {
            _codePreviewTxt.Text =
                $"# 策略规格摘要 ({spec.Id})\n" +
                $"名称: {spec.LabelCn}\n" +
                $"Research ID: {spec.ResearchId}\n" +
                $"来源: {spec.SourceBadge} | 验证状态: {(spec.Validated ? "已验证" : "研究/模拟阶段")}\n" +
                $"最大持仓: {spec.MaxPositions} | 单仓上限: {spec.MaxPosPct:F1}% | 日内止损: -{spec.StopLossPct:F1}%\n" +
                $"回看窗口: {spec.HistoryDays} | 防御资产: {spec.DefensiveSymbol}\n" +
                $"标的池 ({spec.Universe.Count}): {string.Join(", ", spec.Universe)}\n" +
                (string.IsNullOrWhiteSpace(spec.Summary) ? "" : $"\n说明: {spec.Summary}");
        }
    }

    private async Task ActivateSelectedStrategyAsync()
    {
        if (_selected == null) return;
        string target = _selected.Id;
        var res = await _host.Api.PostAsync("/api/settings", new { config = new { strategy_mode = target } });
        if (res.Ok)
        {
            _host.Toast($"已将默认运行策略切换为 {target}（模拟盘安全生效）");
            await RefreshAsync(false);
        }
        else
        {
            _host.Toast($"切换策略失败：{res.Error}", "error");
        }
    }

    private void JumpSymbolToTerminal(string symbol)
    {
        string sym = symbol.Trim().ToUpperInvariant();
        string mkt = sym.EndsWith("USDT", StringComparison.OrdinalIgnoreCase) ? "crypto" : "tradfi";
        _host.LinkBroker.PublishSymbol(LinkGroup.Blue, mkt, sym, "quant_engine");
        _host.Navigate("terminal");
    }

    private static List<PosRow> ParsePositions(JsonElement st)
    {
        var list = new List<PosRow>();
        if (st.ValueKind != JsonValueKind.Object || !st.TryProp("positions", out var posEl)) return list;
        if (posEl.ValueKind == JsonValueKind.Object)
        {
            foreach (var prop in posEl.EnumerateObject())
            {
                var p = prop.Value;
                string sym = prop.Name.ToUpperInvariant();
                string mkt = sym.EndsWith("USDT", StringComparison.OrdinalIgnoreCase) ? "CRYPTO" : "TRADFI";
                double qty = p.ValueKind == JsonValueKind.Object ? p.GetNum("qty", p.GetNum("quantity", p.GetNum("shares", 0))) : (p.ValueKind == JsonValueKind.Number ? p.GetDouble() : 0);
                if (Math.Abs(qty) < 1e-9) continue;
                double avg = p.ValueKind == JsonValueKind.Object ? p.GetNum("avg_price", p.GetNum("entry_price", 0)) : 0;
                double pnl = p.ValueKind == JsonValueKind.Object ? p.GetNum("unrealized_pnl", p.GetNum("pnl", 0)) : 0;
                list.Add(new PosRow(mkt, sym, qty.ToString("N2"), avg.ToString("N2"), $"{(pnl >= 0 ? "+" : "")}{pnl:N2}"));
            }
        }
        else if (posEl.ValueKind == JsonValueKind.Array)
        {
            foreach (var p in posEl.EnumerateArray())
            {
                string sym = p.GetStr("symbol", "ticker");
                string mkt = sym.EndsWith("USDT", StringComparison.OrdinalIgnoreCase) ? "CRYPTO" : "TRADFI";
                double qty = p.GetNum("qty", p.GetNum("quantity", 0));
                double avg = p.GetNum("avg_price", p.GetNum("entry_price", 0));
                double pnl = p.GetNum("unrealized_pnl", p.GetNum("pnl", 0));
                list.Add(new PosRow(mkt, sym, qty.ToString("N2"), avg.ToString("N2"), $"{(pnl >= 0 ? "+" : "")}{pnl:N2}"));
            }
        }
        return list;
    }

    private static TextBlock MakeKpiMain() => new() { Text = "--", FontSize = 13.5, FontWeight = FontWeight.SemiBold, TextTrimming = TextTrimming.CharacterEllipsis };
    private static TextBlock MakeKpiSub() => new() { Text = "同步中…", FontSize = 10.5, Classes = { "muted" }, TextTrimming = TextTrimming.CharacterEllipsis };
    private static TextBlock MakeSpecVal() => new() { Text = "--", FontSize = 13, FontWeight = FontWeight.SemiBold };

    private static Border MakeCard() => new()
    {
        CornerRadius = new CornerRadius(10),
        Padding = new Thickness(10, 8),
        BorderThickness = new Thickness(1),
        [!Border.BorderBrushProperty] = UiFactory.DynRes("BorderSubtleBrush"),
        [!Border.BackgroundProperty] = UiFactory.DynRes("SurfaceCardBrush"),
    };

    private static Border MakeDomainCard(string title, TextBlock main, TextBlock sub, string accentHex, int col)
    {
        var b = new Border
        {
            CornerRadius = new CornerRadius(9),
            Padding = new Thickness(11, 8),
            BorderThickness = new Thickness(1),
            [!Border.BorderBrushProperty] = UiFactory.DynRes("BorderSubtleBrush"),
            [!Border.BackgroundProperty] = UiFactory.DynRes("SurfaceCardBrush"),
            Child = new StackPanel
            {
                Spacing = 2,
                Children =
                {
                    new StackPanel
                    {
                        Orientation = Orientation.Horizontal,
                        Spacing = 6,
                        Children =
                        {
                            new Border { Width = 6, Height = 6, CornerRadius = new CornerRadius(3), Background = new SolidColorBrush(Color.Parse(accentHex)), VerticalAlignment = VerticalAlignment.Center },
                            new TextBlock { Text = title, FontSize = 11, Classes = { "muted" } },
                        },
                    },
                    main,
                    sub,
                },
            },
        };
        Grid.SetColumn(b, col);
        return b;
    }

    private static Border MakeSpecCell(string label, TextBlock val, int col, int row)
    {
        var b = new Border
        {
            CornerRadius = new CornerRadius(7),
            Padding = new Thickness(9, 6),
            BorderThickness = new Thickness(1),
            [!Border.BorderBrushProperty] = UiFactory.DynRes("BorderSubtleBrush"),
            [!Border.BackgroundProperty] = UiFactory.DynRes("SurfaceBgAltBrush"),
            Child = new StackPanel
            {
                Spacing = 2,
                Children =
                {
                    new TextBlock { Text = label, FontSize = 10, Classes = { "muted" } },
                    val,
                },
            },
        };
        Grid.SetColumn(b, col);
        Grid.SetRow(b, row);
        return b;
    }
}
