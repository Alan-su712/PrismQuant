using System.Text.Json;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Layout;
using Avalonia.Media;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Dialogs;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Views;

/// <summary>
/// 预测市场旗舰工作台（PredictionView v8.0，全面对齐并超越网页版 4 标签架构）：
/// - 顶部 4 标签导航（事件盘口与定价 / 账本与活跃持仓 / 多支柱与套利引擎 / 实盘门禁与风控）
/// - 4 张高颜值玻璃 KPI 卡（净值 / Brier 精准度 / 可出手信号 / 实盘解锁 100 笔进度条）
/// - 双列玻璃事件盘口卡片流（市场概率条 + 校准概率圆点 + 扣滑点净 Edge + 绿买 YES / 红买 NO 一键下单）
/// </summary>
public sealed class PredictionView : UserControl, IWorkstationView
{
    private sealed record PredEvent(
        string MarketId, string TitleCn, string TitleEn, string UnderlyingCn, string UnderlyingEn, string Source,
        double YesProb, double CalProb, double EdgePct, string Action,
        double DaysLeft, double IvPct, bool HasClob, string Horizon);

    private sealed record OpenPosRow(string PosId, string MarketId, string Title, string Side, double Stake, double EntryProb, double CurProb, double Pnl);
    private sealed record SettledRow(string Time, string Title, string Side, string Outcome, double Stake, double Pnl, double Brier);
    private sealed record ArbRow(string Title, string Pair, double SpreadPct, double EstProfit, string Status);

    private readonly WorkstationHost _host;
    private string _activeTab = "events";
    private string _filterMode = "all"; // all | edge | options
    private bool _autoEnabled;
    private List<PredEvent> _allEvents = [];
    private List<PredEvent> _deribitEvents = [];
    private OpenPosRow? _selectedOpenPos;

    private readonly Dictionary<string, Button> _tabBtns = new();
    private readonly Dictionary<string, Control> _tabPanes = new();
    private readonly Dictionary<string, Button> _filterBtns = new();

    // 顶栏状态与控制
    private readonly TextBlock _badgeClob;
    private readonly Button _btnAutoToggle;

    // 4 张 KPI 卡片
    private readonly TextBlock _kEqVal, _kEqSub;
    private readonly TextBlock _kBrierVal, _kBrierSub, _kBrierBadge;
    private readonly TextBlock _kSigVal, _kSigSub;
    private readonly TextBlock _kGateVal, _kGateSub;
    private readonly ProgressBar _gateProg;

    // 子页 1：事件盘口与定价
    private readonly TextBlock _txtScanMeta = new() { Text = "等待盘口扫描…", FontSize = 11.5, Classes = { "muted" } };
    private readonly TextBlock _txtRouteStatus = new() { Text = "Route A 多支柱引擎同步中…", FontSize = 11, Classes = { "muted" } };
    private readonly TextBlock _txtIvMeta = new() { Text = "Deribit 实时隐波同步中…", FontSize = 11, Classes = { "caption", "mono" } };
    private readonly TextBox _txtSearch;
    private readonly Grid _cardsGrid = new() { ColumnDefinitions = new ColumnDefinitions("*,*"), ColumnSpacing = 10, RowSpacing = 10 };

    // 子页 2：账本与活跃持仓（含账本盈亏分析图）
    private readonly SkiaMarketGrid _gridOpen = new() { HeaderHeight = 26, RowHeight = 28, EmptyText = "暂无活跃预测持仓" };
    private readonly SkiaMarketGrid _gridSettled = new() { HeaderHeight = 26, RowHeight = 26, EmptyText = "暂无已结算校准记录" };
    private readonly LineChartControl _ledgerPnlChart = new() { EmptyText = "结算后自动绘制累计盈亏与 Brier 轨迹" };
    private readonly TextBlock _txtLedgerStats = new() { Text = "胜率 -- · 已结 -- 笔", FontSize = 11, Classes = { "muted", "mono" } };
    private readonly Button _btnCloseEarly;

    // 子页 3：多支柱与套利引擎
    private readonly SkiaMarketGrid _gridArb = new() { HeaderHeight = 26, RowHeight = 27, EmptyText = "点击上方「扫描套利」检测跨盘口机会" };
    private readonly TextBlock _txtArbMeta = new() { Text = "跨盘套利监测就绪", FontSize = 11, Classes = { "muted" } };
    private readonly StackPanel _pillarDetailSp = new() { Spacing = 8, Margin = new Thickness(12, 10) };
    private readonly SkiaMetricBars _pillarBars = new() { PrimaryLegend = "覆盖规模", EmptyText = "等待多支柱统计数据" };

    // 子页 4：实盘门禁与风控
    private readonly TextBlock _txtGateSummary = new() { Text = "实盘门禁核查：0 / 5 项通过", FontSize = 12, FontWeight = FontWeight.SemiBold };
    private readonly ProgressBar _gateTotalProg = new() { Minimum = 0, Maximum = 5, Value = 0, Height = 6 };
    private readonly Grid _cfgMetricGrid = new() { ColumnDefinitions = new ColumnDefinitions("*,8,*"), RowSpacing = 8 };
    private readonly LineChartControl _brierCurveChart = new() { EmptyText = "累计结算后绘制 Brier 校准精度曲线" };
    private readonly StackPanel _gateListSp = new() { Spacing = 8, Margin = new Thickness(14, 12) };

    public PredictionView(WorkstationHost host)
    {
        _host = host;

        // ─── 1. 顶部 4 子标签导航 + CLOB 状态 + 自动交易开关 ──────────
        var tabBar = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 4, VerticalAlignment = VerticalAlignment.Center };
        foreach (var (k, lbl) in new[]
        {
            ("events", "事件盘口与定价"),
            ("ledger", "账本与活跃持仓"),
            ("pillars", "多支柱与套利引擎"),
            ("gate", "实盘门禁与风控"),
        })
        {
            var b = new Button { Content = lbl, Classes = { k == _activeTab ? "seg-active" : "seg" }, Padding = new Thickness(12, 5) };
            string cap = k;
            b.Click += (_, _) => SwitchTab(cap);
            _tabBtns[k] = b;
            tabBar.Children.Add(b);
        }

        var clobPill = UiFactory.Badge("CLOB 在线 · 0 场", out _badgeClob, "#22C55E", "#2222C55E");
        _btnAutoToggle = new Button { Content = "开启自动交易", Classes = { "ghost" }, Padding = new Thickness(11, 5) };
        _btnAutoToggle.Click += async (_, _) => await ToggleAutoAsync();
        var btnPredSet = new Button { Content = "预测设置", Classes = { "ghost" }, Padding = new Thickness(10, 5) };
        btnPredSet.Click += (_, _) => _host.NavigateToSettingsSection("prediction");

        var topRight = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8, VerticalAlignment = VerticalAlignment.Center };
        topRight.Children.Add(clobPill);
        topRight.Children.Add(_btnAutoToggle);
        topRight.Children.Add(btnPredSet);

        var topGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
        Grid.SetColumn(tabBar, 0); Grid.SetColumn(topRight, 1);
        topGrid.Children.Add(tabBar); topGrid.Children.Add(topRight);
        var topBar = new Border { Classes = { "toolbar" }, Child = topGrid };

        // ─── 2. 顶部 4 张玻璃 KPI 卡片 ──────────────────────────────
        var kpiGrid = new Grid
        {
            ColumnDefinitions = new ColumnDefinitions("*,*,*,*"),
            ColumnSpacing = 10,
            Margin = new Thickness(0, 0, 0, 10),
        };
        var k1 = MakePredKpiCard("模拟账户净值", "Polymarket Paper", "#60A5FA", out _kEqVal, out _kEqSub, out _);
        var k2 = MakePredKpiCard("预测精准度 (Brier)", "0 笔校准", "#A78BFA", out _kBrierVal, out _kBrierSub, out _kBrierBadge);
        var k3 = MakePredKpiCard("当前可出手信号", "走廊 12¢–72¢", "#F59E0B", out _kSigVal, out _kSigSub, out _);

        // 第 4 卡带实盘解锁 100 笔进度条
        _gateProg = new ProgressBar
        {
            Minimum = 0, Maximum = 100, Value = 0, Height = 5,
            CornerRadius = new CornerRadius(3), Margin = new Thickness(0, 5, 0, 5),
            Foreground = new SolidColorBrush(Color.Parse("#22C55E")),
        };
        var k4 = MakePredKpiCard("实盘解锁进度", "EIP-712 Guarded", "#22C55E", out _kGateVal, out _kGateSub, out _, _gateProg);

        Grid.SetColumn(k1, 0); Grid.SetColumn(k2, 1); Grid.SetColumn(k3, 2); Grid.SetColumn(k4, 3);
        kpiGrid.Children.Add(k1); kpiGrid.Children.Add(k2); kpiGrid.Children.Add(k3); kpiGrid.Children.Add(k4);

        // ─── 3. 子页 1：事件盘口与定价 ──────────────────────────────
        var btnScan = new Button { Content = "刷新盘口", Classes = { "primary" }, Padding = new Thickness(12, 5) };
        btnScan.Click += async (_, _) => await RunActionAsync("/api/prediction/scan", new { horizon = "all", use_llm = false }, "盘口已刷新");
        var btnLlmCal = new Button { Content = "LLM 深度校准", Classes = { "ghost" }, Padding = new Thickness(11, 5) };
        btnLlmCal.Click += async (_, _) => await RunActionAsync("/api/prediction/scan", new { horizon = "all", use_llm = true }, "LLM 大模型深度校准完成");
        var btnBestBet = new Button { Content = "一键最优下注", Classes = { "success" }, Padding = new Thickness(11, 5) };
        btnBestBet.Click += async (_, _) => await RunActionAsync("/api/prediction/paper-bet", new { auto_best = true }, "已提交最优 Edge 模拟单");
        var btnPredBt = new Button { Content = "校准回测", Classes = { "ghost" }, Padding = new Thickness(10, 5) };
        btnPredBt.Click += async (_, _) => await RunPredictionBacktestAsync();
        var btnArchiveV2 = new Button { Content = "归档 v2 账本", Classes = { "ghost" }, Padding = new Thickness(10, 5) };
        btnArchiveV2.Click += async (_, _) =>
        {
            if (await PrismDialog.ShowConfirmAsync("归档并开启 v2 洁净账本", "将归档当前预测账本快照并开启 v2 洁净校准账本，确定？", PrismDialogTone.Warning, "确认归档"))
                await RunActionAsync("/api/prediction/ledger/archive-v2", new { note = "Desktop Institutional Archive" }, "已归档并开启 v2 洁净校准账本");
        };
        var btnReset = new Button { Content = "重置", Classes = { "ghost" }, Padding = new Thickness(10, 5) };
        btnReset.Click += async (_, _) =>
        {
            if (await PrismDialog.ShowConfirmAsync("重置预测模拟账本", "确定清空当前预测模拟持仓并将本金重置为初始值吗？", PrismDialogTone.Danger, "确认重置"))
                await RunActionAsync("/api/prediction/reset", null, "预测模拟账本已重置");
        };

        var opRow1 = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
        var opTitleSp = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 10, VerticalAlignment = VerticalAlignment.Center };
        opTitleSp.Children.Add(new TextBlock { Text = "Polymarket 预测市场", FontSize = 13, FontWeight = FontWeight.SemiBold });
        opTitleSp.Children.Add(_txtScanMeta);
        var opBtns = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 6 };
        opBtns.Children.Add(btnScan); opBtns.Children.Add(btnLlmCal); opBtns.Children.Add(btnBestBet); opBtns.Children.Add(btnPredBt); opBtns.Children.Add(btnArchiveV2); opBtns.Children.Add(btnReset);
        Grid.SetColumn(opTitleSp, 0); Grid.SetColumn(opBtns, 1);
        opRow1.Children.Add(opTitleSp); opRow1.Children.Add(opBtns);

        var filterSp = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 4, VerticalAlignment = VerticalAlignment.Center };
        foreach (var (fk, fl) in new[] { ("all", "全部匹配事件"), ("edge", "仅看正 Edge"), ("options", "Deribit 期权曲面") })
        {
            var fb = new Button { Content = fl, Classes = { fk == _filterMode ? "seg-active" : "seg" }, Padding = new Thickness(10, 4) };
            string cap = fk;
            fb.Click += (_, _) => { _filterMode = cap; ApplyFilterStyles(); RenderEventCards(); };
            _filterBtns[fk] = fb;
            filterSp.Children.Add(fb);
        }
        _txtSearch = UiFactory.MakeInput("搜索 BTC / ETH / Fed / 事件关键词…", 240);
        _txtSearch.TextChanged += (_, _) => RenderEventCards();

        var opRow2 = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), Margin = new Thickness(0, 8, 0, 0) };
        Grid.SetColumn(filterSp, 0); Grid.SetColumn(_txtSearch, 1);
        opRow2.Children.Add(filterSp); opRow2.Children.Add(_txtSearch);

        var routeStrip = new Border
        {
            CornerRadius = new CornerRadius(6), BorderThickness = new Thickness(1),
            Padding = new Thickness(10, 6), Margin = new Thickness(0, 8, 0, 0),
            Child = _txtRouteStatus,
        };
        routeStrip.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceSubtleBrush"));
        routeStrip.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));

        var opCardSp = new StackPanel { Margin = new Thickness(12, 10) };
        opCardSp.Children.Add(opRow1); opCardSp.Children.Add(opRow2); opCardSp.Children.Add(routeStrip);
        var opCard = new Border { Classes = { "bento-pane" }, Margin = new Thickness(0, 0, 0, 10), Child = opCardSp };

        var cardsScroll = new ScrollViewer
        {
            Content = new Border { Padding = new Thickness(10), Child = _cardsGrid },
        };
        var eventsListPane = UiFactory.BentoPane("Route A 事件预测实时盘口 · 绿买 YES / 红买 NO · 蓝点为校准概率", _txtIvMeta, cardsScroll);

        var eventsTab = new DockPanel();
        DockPanel.SetDock(opCard, Dock.Top);
        eventsTab.Children.Add(opCard);
        eventsTab.Children.Add(eventsListPane);

        // ─── 4. 子页 2：账本与活跃持仓（左持仓 + 右累计盈亏分析曲线 / 下全宽已结算校准账本，零大片空洞） ──
        _gridOpen.SetColumns(
            new("预测事件", 0, 2.4f),
            new("方向", 54, kind: GridColKind.Badge, align: GridColAlign.Center),
            new("本金", 74, kind: GridColKind.Numeric),
            new("建仓→现价", 104, kind: GridColKind.Numeric),
            new("未实现盈亏", 96, kind: GridColKind.Pnl));
        _gridOpen.SelectionChanged += obj => _selectedOpenPos = obj as OpenPosRow;

        _btnCloseEarly = new Button { Content = "提前平仓选中项", Classes = { "danger" }, Padding = new Thickness(10, 3), FontSize = 11 };
        _btnCloseEarly.Click += async (_, _) =>
        {
            if (_selectedOpenPos == null) { _host.Toast("请先在列表中选中一笔活跃持仓", "warn"); return; }
            await RunActionAsync("/api/prediction/close-early", new { position_id = _selectedOpenPos.PosId, market_id = _selectedOpenPos.MarketId }, "已提交提前平仓");
        };

        _gridSettled.SetColumns(
            new("结算时间", 106, kind: GridColKind.Numeric),
            new("预测事件", 0, 2.3f),
            new("方向", 54, kind: GridColKind.Badge, align: GridColAlign.Center),
            new("结果", 76, kind: GridColKind.Badge, align: GridColAlign.Center),
            new("本金", 74, kind: GridColKind.Numeric),
            new("净盈亏", 94, kind: GridColKind.Pnl),
            new("Brier", 64, kind: GridColKind.Numeric));

        var ledgerTop = new Grid
        {
            ColumnDefinitions = { UiFactory.ColStar(1.45, 420), UiFactory.ColFixed(8), UiFactory.ColStar(1.0, 280) },
        };
        var pOpen = UiFactory.BentoPane("活跃预测持仓", _btnCloseEarly, _gridOpen);
        var pLedCurve = UiFactory.BentoPane("账本累计已实现盈亏走势", _txtLedgerStats, _ledgerPnlChart);
        var spLedTop = UiFactory.BentoSplitCol();
        Grid.SetColumn(pOpen, 0); Grid.SetColumn(spLedTop, 1); Grid.SetColumn(pLedCurve, 2);
        ledgerTop.Children.Add(pOpen); ledgerTop.Children.Add(spLedTop); ledgerTop.Children.Add(pLedCurve);

        var ledgerTab = new Grid
        {
            RowDefinitions = { UiFactory.RowStar(0.95, 200), UiFactory.RowFixed(8), UiFactory.RowStar(1.25, 210) },
        };
        var pSet = UiFactory.BentoPane("已结算校准记录", _gridSettled);
        Grid.SetRow(ledgerTop, 0);
        var spLed = UiFactory.BentoSplitRow(); Grid.SetRow(spLed, 1);
        Grid.SetRow(pSet, 2);
        ledgerTab.Children.Add(ledgerTop); ledgerTab.Children.Add(spLed); ledgerTab.Children.Add(pSet);

        // ─── 5. 子页 3：多支柱与套利引擎（左套利雷达 + 右上三支柱态势 + 右下支柱信号/做市占比柱图，信息饱满零空洞） ──
        _gridArb.SetColumns(
            new("事件 / 标的", 0, 2.0f),
            new("套利路径", 112),
            new("价差", 74, kind: GridColKind.Pnl),
            new("预期收益", 82, kind: GridColKind.Numeric),
            new("状态", 78, kind: GridColKind.Badge, align: GridColAlign.Center));

        var arbRightBtns = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 6, VerticalAlignment = VerticalAlignment.Center };
        var btnArbScan = new Button { Content = "扫描跨盘套利", Classes = { "primary" }, Padding = new Thickness(10, 3), FontSize = 11 };
        btnArbScan.Click += async (_, _) => await RunActionAsync("/api/prediction/arb-scan", null, "套利扫描完成");
        var btnArbExec = new Button { Content = "模拟执行套利", Classes = { "success" }, Padding = new Thickness(10, 3), FontSize = 11 };
        btnArbExec.Click += async (_, _) => await RunActionAsync("/api/prediction/arb-execute", null, "已提交套利模拟单");
        arbRightBtns.Children.Add(_txtArbMeta); arbRightBtns.Children.Add(btnArbScan); arbRightBtns.Children.Add(btnArbExec);

        var pilRightGrid = new Grid
        {
            RowDefinitions = { UiFactory.RowStar(1.25, 210), UiFactory.RowFixed(8), UiFactory.RowStar(0.85, 160) },
        };
        var pPil = UiFactory.BentoPane("多支柱引擎运行态势（Tail Carry & 慢盘 LP 做市）", new ScrollViewer { Content = _pillarDetailSp });
        var pPilChart = UiFactory.BentoPane("三支柱活跃覆盖分布（场次 / 挂单）", _pillarBars);
        var spPilR = UiFactory.BentoSplitRow();
        Grid.SetRow(pPil, 0); Grid.SetRow(spPilR, 1); Grid.SetRow(pPilChart, 2);
        pilRightGrid.Children.Add(pPil); pilRightGrid.Children.Add(spPilR); pilRightGrid.Children.Add(pPilChart);

        var pillarsTab = new Grid
        {
            ColumnDefinitions = { UiFactory.ColStar(1.38, 360), UiFactory.ColFixed(8), UiFactory.ColStar(1, 300) },
        };
        var pArb = UiFactory.BentoPane("套利雷达机会池", arbRightBtns, _gridArb);
        Grid.SetColumn(pArb, 0);
        var spPil = UiFactory.BentoSplitCol(); Grid.SetColumn(spPil, 1);
        Grid.SetColumn(pilRightGrid, 2);
        pillarsTab.Children.Add(pArb); pillarsTab.Children.Add(spPil); pillarsTab.Children.Add(pilRightGrid);

        // ─── 6. 子页 4：实盘门禁与风控（左门禁总览+5关进度卡 | 右上 2×4 风控指标矩阵 + 右下 Brier 校准趋势曲线，零空洞） ──
        var gateLeftDock = new DockPanel { Margin = new Thickness(12, 10) };
        var gateSummaryBox = new StackPanel { Spacing = 6, Margin = new Thickness(0, 0, 0, 10) };
        var gateHdrRow = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
        var btnGoPredCfg = new Button { Content = "配置预测平台与风控 →", Classes = { "primary" }, Padding = new Thickness(10, 4), FontSize = 11 };
        btnGoPredCfg.Click += (_, _) => _host.NavigateToSettingsSection("prediction");
        Grid.SetColumn(_txtGateSummary, 0); Grid.SetColumn(btnGoPredCfg, 1);
        gateHdrRow.Children.Add(_txtGateSummary); gateHdrRow.Children.Add(btnGoPredCfg);
        gateSummaryBox.Children.Add(gateHdrRow);
        gateSummaryBox.Children.Add(_gateTotalProg);
        DockPanel.SetDock(gateSummaryBox, Dock.Top);
        gateLeftDock.Children.Add(gateSummaryBox);
        gateLeftDock.Children.Add(new ScrollViewer { VerticalScrollBarVisibility = Avalonia.Controls.Primitives.ScrollBarVisibility.Hidden, Content = _gateListSp });

        var gateRightGrid = new Grid
        {
            RowDefinitions = { new RowDefinition(GridLength.Auto), UiFactory.RowFixed(8), UiFactory.RowStar(1, 180) },
        };
        var pCfgGrid = UiFactory.BentoPane("风控参数与策略配置快照", new Border { Padding = new Thickness(12, 10), Child = _cfgMetricGrid });
        var pBrierChart = UiFactory.BentoPane("历史结算 Brier Score 校准趋势（越低越准 · 基准 0.25）", _brierCurveChart);
        var spGateR = UiFactory.BentoSplitRow();
        Grid.SetRow(pCfgGrid, 0); Grid.SetRow(spGateR, 1); Grid.SetRow(pBrierChart, 2);
        gateRightGrid.Children.Add(pCfgGrid); gateRightGrid.Children.Add(spGateR); gateRightGrid.Children.Add(pBrierChart);

        var gateTab = new Grid
        {
            ColumnDefinitions = { UiFactory.ColStar(1.15, 360), UiFactory.ColFixed(8), UiFactory.ColStar(1.0, 320) },
        };
        var pGateList = UiFactory.BentoPane("Polymarket / Binance 实盘解锁门禁核查", gateLeftDock);
        Grid.SetColumn(pGateList, 0);
        var spGate = UiFactory.BentoSplitCol(); Grid.SetColumn(spGate, 1);
        Grid.SetColumn(gateRightGrid, 2);
        gateTab.Children.Add(pGateList); gateTab.Children.Add(spGate); gateTab.Children.Add(gateRightGrid);

        _tabPanes["events"] = eventsTab;
        _tabPanes["ledger"] = ledgerTab;
        _tabPanes["pillars"] = pillarsTab;
        _tabPanes["gate"] = gateTab;

        var tabHost = new Grid();
        foreach (var (k, ctrl) in _tabPanes)
        {
            ctrl.IsVisible = k == _activeTab;
            tabHost.Children.Add(ctrl);
        }

        var bodyDock = new DockPanel { Margin = new Thickness(10, 8, 10, 8) };
        DockPanel.SetDock(kpiGrid, Dock.Top);
        bodyDock.Children.Add(kpiGrid);
        bodyDock.Children.Add(tabHost);

        var root = new DockPanel();
        DockPanel.SetDock(topBar, Dock.Top);
        root.Children.Add(topBar);
        root.Children.Add(bodyDock);
        Content = root;
    }

    private static Border MakePredKpiCard(string label, string badge, string badgeHex, out TextBlock valTxt, out TextBlock subTxt, out TextBlock badgeTxt, Control? midExtra = null)
    {
        var head = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
        var tLbl = new TextBlock { Text = label, FontSize = 11.5, Classes = { "muted" }, VerticalAlignment = VerticalAlignment.Center };
        var bg = UiFactory.Badge(badge, out badgeTxt, badgeHex, $"#22{badgeHex.TrimStart('#')}");
        Grid.SetColumn(tLbl, 0); Grid.SetColumn(bg, 1);
        head.Children.Add(tLbl); head.Children.Add(bg);

        valTxt = new TextBlock { Text = "--", FontSize = 20, FontWeight = FontWeight.Bold, Classes = { "mono" }, Margin = new Thickness(0, 4, 0, 2) };
        subTxt = new TextBlock { Text = "等待数据同步…", FontSize = 10.5, Classes = { "caption" }, TextTrimming = TextTrimming.CharacterEllipsis };

        var sp = new StackPanel { Margin = new Thickness(13, 10) };
        sp.Children.Add(head);
        sp.Children.Add(valTxt);
        if (midExtra != null) sp.Children.Add(midExtra);
        sp.Children.Add(subTxt);
        return new Border { Classes = { "bento-pane" }, Child = sp };
    }

    private void SwitchTab(string tab)
    {
        _activeTab = tab;
        foreach (var (k, b) in _tabBtns) UiFactory.SetExclusiveClass(b, "seg-active", "seg", k == tab);
        foreach (var (k, c) in _tabPanes) c.IsVisible = k == tab;
    }

    private void ApplyFilterStyles()
    {
        foreach (var (k, b) in _filterBtns) UiFactory.SetExclusiveClass(b, "seg-active", "seg", k == _filterMode);
    }

    private async Task ToggleAutoAsync()
    {
        await RunActionAsync("/api/prediction/auto-toggle", new { enabled = !_autoEnabled }, _autoEnabled ? "已暂停预测自动交易" : "已开启预测自动巡航");
    }

    private async Task RunActionAsync(string path, object? body, string okMsg)
    {
        _host.SetBusy(true, "执行预测引擎操作…");
        try
        {
            var r = await _host.Api.PostAsync(path, body);
            _host.Toast(r.Ok ? okMsg : $"失败：{r.Error}", r.Ok ? "ok" : "error");
            await RefreshAsync(true);
        }
        finally { _host.SetBusy(false, null); }
    }

    private bool _predHydratedOnce;

    public async Task RefreshAsync(bool silent = false)
    {
        bool hadCache = false;
        if (!_predHydratedOnce && DesktopCacheService.TryGet("pred_overview_v1", out var cOv, out _))
        {
            DesktopCacheService.TryGet("pred_route_a_v1", out var cRa, out _);
            RenderOverview(cOv, cRa);
            _predHydratedOnce = true;
            hadCache = true;
        }
        if (!silent && !hadCache) _host.SetBusy(true, "同步预测市场盘口、账本与 Deribit 期权曲面…");
        try
        {
            bool forceNet = !silent;
            var tOv = _host.Api.GetSwrAsync("/api/prediction/overview", TimeSpan.FromSeconds(20), forceNet, suppressAuthEvent: silent);
            var tRa = _host.Api.GetSwrAsync("/api/prediction/route-a/status", TimeSpan.FromSeconds(25), forceNet, suppressAuthEvent: true);
            await Task.WhenAll(tOv, tRa);
            if (!tOv.Result.Ok) return;
            DesktopCacheService.Set("pred_overview_v1", tOv.Result.Data);
            if (tRa.Result.Ok) DesktopCacheService.Set("pred_route_a_v1", tRa.Result.Data);
            _predHydratedOnce = true;
            RenderOverview(tOv.Result.Data, tRa.Result.Ok ? tRa.Result.Data : default);
        }
        finally
        {
            if (!silent && !hadCache) _host.SetBusy(false, null);
        }
    }

    private void RenderOverview(JsonElement d, JsonElement ra)
    {
        var cfg = d.TryGetProperty("config", out var cEl) && cEl.ValueKind == JsonValueKind.Object ? cEl : default;
        var led = d.TryGetProperty("ledger", out var lEl) && lEl.ValueKind == JsonValueKind.Object ? lEl : default;
        var bg = d.TryGetProperty("brier_guard", out var bEl) && bEl.ValueKind == JsonValueKind.Object ? bEl : default;
        var gate = d.TryGetProperty("live_gate", out var gEl) && gEl.ValueKind == JsonValueKind.Object ? gEl : default;
        var scan = d.TryGetProperty("scan", out var sEl) && sEl.ValueKind == JsonValueKind.Object ? sEl : default;
        var autoSt = d.TryGetProperty("auto_status", out var aEl) && aEl.ValueKind == JsonValueKind.Object ? aEl : default;

        // 1. KPI 卡
        double eq = led.GetDbl("equity_usd", led.GetDbl("equity"));
        double cash = led.GetDbl("cash_usd", led.GetDbl("available_usd"));
        double uPnl = led.GetDbl("unrealized_pnl_usd");
        double rPnl = led.GetDbl("realized_pnl_usd");
        _kEqVal.Text = eq > 0 ? $"${eq:N2}" : "$--";
        _kEqSub.Text = $"可用 ${cash:N2} · 浮盈 {(uPnl >= 0 ? "+" : "")}${uPnl:N2} · 已结 {(rPnl >= 0 ? "+" : "")}${rPnl:N2}";

        double brier = gate.GetPathDbl(0, "significance", "model_brier_mean");
        if (brier <= 0) brier = led.GetDbl("brier_score");
        if (brier <= 0) brier = bg.GetDbl("model_brier", bg.GetDbl("brier_score"));
        double bBase = gate.GetPathDbl(0, "significance", "market_brier_mean");
        if (bBase <= 0) bBase = bg.GetDbl("market_brier_baseline", bg.GetDbl("baseline_brier"));
        int settledCnt = (int)gate.GetPathDbl(0, "significance", "n");
        if (settledCnt <= 0 && led.ValueKind == JsonValueKind.Object && led.TryGetProperty("settled", out var setArr0) && setArr0.ValueKind == JsonValueKind.Array)
            settledCnt = setArr0.GetArrayLength();
        int targetCnt = (int)gate.GetDbl("min_settled_required", 100);
        if (targetCnt <= 0) targetCnt = 100;
        _kBrierVal.Text = brier > 0 ? brier.ToString("F4") : "--";
        _kBrierBadge.Text = $"{settledCnt} 笔校准";
        _kBrierSub.Text = bBase > 0 ? $"市场基线 {bBase:F4} · {(brier <= bBase ? "优于市场" : "待优化")}" : "持续积累结算校准样本";

        _autoEnabled = cfg.GetBool(false, "prediction_auto_enabled");
        _btnAutoToggle.Content = _autoEnabled ? "自动交易运行中 · 暂停" : "开启自动交易";
        UiFactory.SetExclusiveClass(_btnAutoToggle, "success", "ghost", _autoEnabled);

        // 2. 解析事件列表（自动剔除 5m/15m 短线噪音）+ Deribit 期权隐波曲面事件
        _allEvents = [];
        _deribitEvents = [];
        int clobCnt = 0;
        int actionCnt = 0;

        static bool IsClobRow(JsonElement r)
            => r.GetBool(false, "clob_depth_ok", "has_clob_l2")
               || r.GetStr("book_source", "price_source").Contains("CLOB", StringComparison.OrdinalIgnoreCase);

        // 从 /api/prediction/route-a/status 提取 Deribit 期权隐波曲面与 BTC/ETH ATM IV
        double btcIv = 0, ethIv = 0;
        if (ra.ValueKind == JsonValueKind.Object && ra.TryGetProperty("deribit_surface", out var ds) && ds.ValueKind == JsonValueKind.Object)
        {
            btcIv = ds.GetPathDbl(0, "surfaces", "BTC", "atm_iv_pct");
            ethIv = ds.GetPathDbl(0, "surfaces", "ETH", "atm_iv_pct");
            if (ds.TryGetProperty("rows", out var dsRows) && dsRows.ValueKind == JsonValueKind.Array)
            {
                foreach (var r in dsRows.EnumerateArray())
                {
                    string titleEn = r.GetStr("question", "title", "question_zh");
                    string titleCn = TranslateEventTitleCn(r.GetStr("question_zh", "question", "title"));
                    double yesP = r.GetDbl("market_prob_yes", r.GetDbl("yes_price"));
                    double calP = r.GetDbl("calibrated_prob_yes", r.GetDbl("model_prob_yes", yesP));
                    double edge = r.GetDbl("net_edge_pct", r.GetDbl("edge_pct", (calP - yesP) * 100.0));
                    string act = r.GetStr("action", "recommended_action");
                    if (string.IsNullOrEmpty(act)) act = "PASS";
                    string undRaw = r.GetStr("asset", "underlying_symbol", "category");
                    if (string.IsNullOrEmpty(undRaw)) undRaw = "OPT";
                    string undEn = undRaw.Replace("USDT", "");
                    double ivPct = r.GetDbl("deribit_iv_q_pct", r.GetDbl("deribit_iv_p_pct", r.GetDbl("implied_vol_pct")));
                    double dExp = r.GetDbl("expiry_days", r.GetDbl("days_to_expiry"));
                    string pay = r.GetStr("payoff_type");
                    _deribitEvents.Add(new PredEvent(
                        r.GetStr("market_id"),
                        titleCn,
                        titleEn,
                        TranslateCategoryCn(undEn),
                        undEn,
                        string.IsNullOrEmpty(pay) ? "DERIBIT_SURFACE" : $"DERIBIT_{pay}",
                        yesP, calP, edge, act,
                        dExp, ivPct, IsClobRow(r), "options"));
                }
            }
        }

        if (scan.ValueKind == JsonValueKind.Object)
        {
            string ts = scan.GetStr("updated_at", "scanned_at");
            if (ts.Length >= 19) ts = ts[11..19];
            if (btcIv <= 0) btcIv = scan.GetDbl("btc_atm_iv_pct", scan.GetPathDbl(0, "deribit", "btc_atm_iv"));
            if (ethIv <= 0) ethIv = scan.GetDbl("eth_atm_iv_pct", scan.GetPathDbl(0, "deribit", "eth_atm_iv"));
            if (btcIv > 0 || ethIv > 0)
                _txtIvMeta.Text = $"Deribit 隐波: BTC {btcIv:F1}% · ETH {ethIv:F1}%";

            if (scan.TryGetProperty("rows", out var rows) && rows.ValueKind == JsonValueKind.Array)
            {
                foreach (var r in rows.EnumerateArray())
                {
                    string hz = r.GetStr("horizon", "timeframe").ToLowerInvariant();
                    string titleEn = r.GetStr("question", "title", "question_zh");
                    string titleRaw = r.GetStr("question_zh", "question", "title");
                    if (hz is "5m" or "15m" || titleRaw.Contains("5分钟") || titleRaw.Contains("15分钟") || titleEn.Contains("5-minute", StringComparison.OrdinalIgnoreCase))
                        continue;

                    double yesP = r.GetDbl("market_prob_yes", r.GetDbl("yes_price"));
                    double calP = r.GetDbl("calibrated_prob_yes", yesP);
                    double edge = r.GetDbl("net_edge_pct", r.GetDbl("edge_pct", (calP - yesP) * 100.0));
                    string act = r.GetStr("action", "recommended_action");
                    if (string.IsNullOrEmpty(act)) act = "PASS";
                    bool hasClob = IsClobRow(r);
                    if (hasClob) clobCnt++;
                    if (act is "BET_YES" or "BET_NO") actionCnt++;

                    string undRaw = r.GetStr("underlying_symbol", "category");
                    if (string.IsNullOrEmpty(undRaw)) undRaw = "EVENT";
                    string undEn = undRaw.Replace("USDT", "");
                    string src = r.GetStr("model_source", "source");
                    if (string.IsNullOrEmpty(src)) src = "ROUTE_A";

                    _allEvents.Add(new PredEvent(
                        r.GetStr("market_id"),
                        TranslateEventTitleCn(titleRaw),
                        titleEn,
                        TranslateCategoryCn(undEn),
                        undEn,
                        src,
                        yesP, calP, edge, act,
                        r.GetDbl("days_to_expiry", r.GetDbl("days_left")),
                        r.GetDbl("implied_vol_pct", r.GetDbl("deribit_iv_q_pct", r.GetDbl("iv_pct"))),
                        hasClob,
                        hz));
                }
            }
            if (clobCnt == 0) clobCnt = (int)scan.GetDbl("clob_l2_count");
            _txtScanMeta.Text = $"{ts} · {_allEvents.Count} 场事件 · 期权曲面 {_deribitEvents.Count} 场";
        }
        else if (btcIv > 0 || ethIv > 0)
        {
            _txtIvMeta.Text = $"Deribit 隐波: BTC {btcIv:F1}% · ETH {ethIv:F1}%";
        }

        // 实时刷新三个分段按钮上的条数，支持中英双语即时切换
        UpdateFilterButtonsLocale();

        _badgeClob.Text = LocaleService.T($"CLOB 在线 · {Math.Max(clobCnt, _allEvents.Count)} 场", $"CLOB Online · {Math.Max(clobCnt, _allEvents.Count)} mkts");
        _kSigVal.Text = actionCnt.ToString();
        double kelly = cfg.GetDbl("prediction_kelly_fraction", 0.25);
        _kSigSub.Text = LocaleService.T($"匹配 {_allEvents.Count} 场 · CLOB L2 {clobCnt} 场 · {kelly:0.##}x 凯利", $"Matched {_allEvents.Count} · CLOB L2 {clobCnt} · {kelly:0.##}x Kelly");

        _kGateVal.Text = LocaleService.T($"{settledCnt} / {targetCnt} 笔校准", $"{settledCnt} / {targetCnt} calibrated");
        _gateProg.Maximum = targetCnt;
        _gateProg.Value = Math.Min(targetCnt, settledCnt);
        double lossCap = cfg.GetDbl("prediction_daily_loss_cap_pct", 15.0);
        double maxStake = cfg.GetDbl("prediction_max_stake_usd", 50.0);
        _kGateSub.Text = LocaleService.T($"今日 {(uPnl >= 0 ? "+" : "")}${uPnl:N2} · 熔断 -{lossCap:0}% · 单笔 ${maxStake:0}", $"Today {(uPnl >= 0 ? "+" : "")}${uPnl:N2} · Stop -{lossCap:0}% · Cap ${maxStake:0}");

        int cycles = (int)autoSt.GetDbl("cycles", autoSt.GetDbl("run_count"));
        int openCnt = 0;
        if (led.ValueKind == JsonValueKind.Object)
        {
            if (led.TryGetProperty("positions", out var opA) && opA.ValueKind == JsonValueKind.Array) openCnt = opA.GetArrayLength();
            else if (led.TryGetProperty("open_positions", out var opB) && opB.ValueKind == JsonValueKind.Array) openCnt = opB.GetArrayLength();
        }
        _txtRouteStatus.Text = LocaleService.T(
            $"Route A 多支柱模式 · 活跃持仓 {openCnt} 笔 · 累计巡航 {cycles} 轮 · CLOB L2 匹配 {clobCnt} 场",
            $"Route A Multi-Pillar · Open {openCnt} pos · {cycles} cycles · CLOB L2 {clobCnt} mkts");

        RenderEventCards();
        RenderLedger(led);
        RenderPillars(d);
        RenderGatesAndConfig(gate, cfg, d);
    }

    public void OnLocaleChanged()
    {
        UpdateFilterButtonsLocale();
        RenderEventCards();
    }

    private void UpdateFilterButtonsLocale()
    {
        int edgeOnlyCnt = _allEvents.Count(e => e.Action is "BET_YES" or "BET_NO")
            + _deribitEvents.Count(e => e.Action is "BET_YES" or "BET_NO" && _allEvents.All(x => x.MarketId != e.MarketId));
        if (_filterBtns.TryGetValue("all", out var bAll)) bAll.Content = LocaleService.T($"全部匹配事件 ({_allEvents.Count})", $"All Events ({_allEvents.Count})");
        if (_filterBtns.TryGetValue("edge", out var bEdge)) bEdge.Content = LocaleService.T($"仅看正 Edge ({edgeOnlyCnt})", $"Actionable Edge ({edgeOnlyCnt})");
        if (_filterBtns.TryGetValue("options", out var bOpt)) bOpt.Content = LocaleService.T($"Deribit 期权曲面 ({_deribitEvents.Count})", $"Deribit IV Surface ({_deribitEvents.Count})");
    }

    private void RenderEventCards()
    {
        _cardsGrid.Children.Clear();
        _cardsGrid.RowDefinitions.Clear();

        string q = (_txtSearch.Text ?? "").Trim();
        IEnumerable<PredEvent> pool;
        if (_filterMode == "options")
        {
            pool = _deribitEvents.Count > 0
                ? _deribitEvents
                : _allEvents.Where(ev => ev.Source.Contains("DERIBIT", StringComparison.OrdinalIgnoreCase) || ev.IvPct > 0);
        }
        else if (_filterMode == "edge")
        {
            var merged = new List<PredEvent>(_allEvents.Where(ev => ev.Action is "BET_YES" or "BET_NO"));
            foreach (var dEv in _deribitEvents)
                if (dEv.Action is "BET_YES" or "BET_NO" && merged.All(x => x.MarketId != dEv.MarketId))
                    merged.Add(dEv);
            pool = merged;
        }
        else
        {
            pool = _allEvents;
        }

        var filtered = pool.Where(ev =>
        {
            if (!string.IsNullOrEmpty(q)
                && !ev.TitleCn.Contains(q, StringComparison.OrdinalIgnoreCase)
                && !ev.TitleEn.Contains(q, StringComparison.OrdinalIgnoreCase)
                && !ev.UnderlyingCn.Contains(q, StringComparison.OrdinalIgnoreCase)
                && !ev.UnderlyingEn.Contains(q, StringComparison.OrdinalIgnoreCase))
                return false;
            return true;
        }).OrderByDescending(ev => Math.Abs(ev.EdgePct)).Take(36).ToList();

        if (filtered.Count == 0)
        {
            _cardsGrid.RowDefinitions.Add(new RowDefinition(GridLength.Auto));
            var emp = new TextBlock { Text = LocaleService.T("当前筛选条件下暂无匹配事件，请点击「刷新盘口」或放宽筛选", "No matching events under current filter. Click Refresh or relax filters."), FontSize = 12, Classes = { "muted" }, Margin = new Thickness(8, 24), HorizontalAlignment = HorizontalAlignment.Center };
            Grid.SetColumnSpan(emp, 2);
            _cardsGrid.Children.Add(emp);
            return;
        }

        int rows = (filtered.Count + 1) / 2;
        for (int r = 0; r < rows; r++) _cardsGrid.RowDefinitions.Add(new RowDefinition(GridLength.Auto));

        for (int i = 0; i < filtered.Count; i++)
        {
            var card = BuildEventCard(filtered[i]);
            Grid.SetRow(card, i / 2);
            Grid.SetColumn(card, i % 2);
            _cardsGrid.Children.Add(card);
        }
    }

    private Border BuildEventCard(PredEvent ev)
    {
        bool en = LocaleService.IsEnglish;
        bool strong = ev.Action is "BET_YES" or "BET_NO" || Math.Abs(ev.EdgePct) >= 4.0;
        double yesCents = Math.Clamp(ev.YesProb * 100.0, 0.1, 99.9);
        double noCents = Math.Clamp((1.0 - ev.YesProb) * 100.0, 0.1, 99.9);
        double calPct = Math.Clamp(ev.CalProb * 100.0, 0.0, 100.0);
        string dispUnd = en ? (string.IsNullOrEmpty(ev.UnderlyingEn) ? "EVENT" : ev.UnderlyingEn) : (string.IsNullOrEmpty(ev.UnderlyingCn) ? "预测事件" : ev.UnderlyingCn);
        string dispTitle = en ? (string.IsNullOrEmpty(ev.TitleEn) ? ev.TitleCn : ev.TitleEn) : ev.TitleCn;

        // 顶行：标的徽章 + 来源/到期 + Edge 状态
        var topLeft = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 6, VerticalAlignment = VerticalAlignment.Center };
        topLeft.Children.Add(UiFactory.Badge(dispUnd, out _, "#F59E0B", "#24F59E0B"));
        string metaStr = (en ? $"Rem {ev.DaysLeft:0.#}d" : $"剩余 {ev.DaysLeft:0.#}天")
            + (ev.HasClob ? " · CLOB L2" : "")
            + (ev.IvPct > 0 ? $" · IV {ev.IvPct:F1}%" : "");
        topLeft.Children.Add(new TextBlock { Text = metaStr, FontSize = 10.5, Classes = { "caption" }, VerticalAlignment = VerticalAlignment.Center });

        string actionText = ev.Action switch
        {
            "BET_YES" => en ? "Buy YES" : "建议买 YES",
            "BET_NO" => en ? "Buy NO" : "建议买 NO",
            _ => ev.EdgePct >= 0 ? (en ? "Buy YES" : "建议买 YES") : (en ? "Buy NO" : "建议买 NO"),
        };
        var statusBadge = strong
            ? UiFactory.Badge(en ? $"Actionable · {actionText}" : $"可出手 · {actionText}", out _, "#22C55E", "#2422C55E")
            : UiFactory.Badge(en ? "Hold · Low Edge" : "观望 · 优势不足", out _, "#94A3B8", "#1E94A3B8");
        var topRow = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
        Grid.SetColumn(topLeft, 0); Grid.SetColumn(statusBadge, 1);
        topRow.Children.Add(topLeft); topRow.Children.Add(statusBadge);

        // 标题
        var titleTxt = new TextBlock
        {
            Text = dispTitle,
            FontSize = 13, FontWeight = FontWeight.SemiBold,
            TextWrapping = TextWrapping.Wrap, MaxLines = 2,
            Margin = new Thickness(0, 7, 0, 8),
            Tag = "keep_locale",
        };

        // 市场概率 vs 校准概率对比条
        var probHdr = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), Margin = new Thickness(0, 0, 0, 4) };
        var tMkt = new TextBlock { Text = en ? $"Market YES {yesCents:F1}%" : $"市场概率 YES {yesCents:F1}%", FontSize = 11, Classes = { "muted", "mono" }, Tag = "keep_locale" };
        var tCal = new TextBlock
        {
            Text = en ? $"Model Calib {calPct:F1}%" : $"模型校准 {calPct:F1}%",
            FontSize = 11, FontWeight = FontWeight.SemiBold, Classes = { "mono" },
            Foreground = new SolidColorBrush(Color.Parse(ev.CalProb >= ev.YesProb ? "#22C55E" : "#EF4444")),
            Tag = "keep_locale",
        };
        Grid.SetColumn(tMkt, 0); Grid.SetColumn(tCal, 1);
        probHdr.Children.Add(tMkt); probHdr.Children.Add(tCal);

        var barGrid = new Grid { Height = 10, Margin = new Thickness(0, 0, 0, 6) };
        var track = new Border { Height = 5, CornerRadius = new CornerRadius(3), Background = new SolidColorBrush(Color.Parse("#38EF4444")), VerticalAlignment = VerticalAlignment.Center };
        var fillGrid = new Grid
        {
            ColumnDefinitions = new ColumnDefinitions($"{Math.Max(1, yesCents):0.##}*,{Math.Max(1, 100 - yesCents):0.##}*"),
            Height = 5, VerticalAlignment = VerticalAlignment.Center,
        };
        var greenFill = new Border { CornerRadius = new CornerRadius(3, 0, 0, 3), Background = new SolidColorBrush(Color.Parse("#22C55E")) };
        Grid.SetColumn(greenFill, 0);
        fillGrid.Children.Add(greenFill);

        // 校准概率蓝点指示器
        var calDotGrid = new Grid
        {
            ColumnDefinitions = new ColumnDefinitions($"{Math.Max(0.5, calPct):0.##}*,Auto,{Math.Max(0.5, 100 - calPct):0.##}*"),
            VerticalAlignment = VerticalAlignment.Center,
        };
        var calDot = new Avalonia.Controls.Shapes.Ellipse
        {
            Width = 9, Height = 9, Fill = new SolidColorBrush(Color.Parse("#38BDF8")),
            Stroke = Brushes.White, StrokeThickness = 1.5,
        };
        Grid.SetColumn(calDot, 1);
        calDotGrid.Children.Add(calDot);

        barGrid.Children.Add(track);
        barGrid.Children.Add(fillGrid);
        barGrid.Children.Add(calDotGrid);

        // 扣滑点净优势与隐波行
        var edgeRow = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), Margin = new Thickness(0, 0, 0, 10) };
        var tEdge = new TextBlock
        {
            Text = en ? $"Net Edge {(ev.EdgePct >= 0 ? "+" : "")}{ev.EdgePct:F2}%" : $"扣滑点净优势 {(ev.EdgePct >= 0 ? "+" : "")}{ev.EdgePct:F2}%",
            FontSize = 11.5, FontWeight = FontWeight.SemiBold, Classes = { "mono" },
            Foreground = new SolidColorBrush(Color.Parse(Math.Abs(ev.EdgePct) >= 3.0 ? "#22C55E" : "#94A3B8")),
            Tag = "keep_locale",
        };
        string srcLbl = en
            ? (ev.Source.Contains("DERIBIT", StringComparison.OrdinalIgnoreCase) ? "Deribit Options IV" : "Bayes Quant Pricing")
            : TranslateSourceCn(ev.Source);
        string rightHint = ev.IvPct > 0
            ? (en ? $"IV {ev.IvPct:F1}% · {srcLbl}" : $"隐波 {ev.IvPct:F1}% · {srcLbl}")
            : srcLbl;
        var tIv = new TextBlock { Text = rightHint, FontSize = 10.5, Classes = { "caption", "mono" }, Tag = "keep_locale" };
        Grid.SetColumn(tEdge, 0); Grid.SetColumn(tIv, 1);
        edgeRow.Children.Add(tEdge); edgeRow.Children.Add(tIv);

        // 绿买 YES / 红买 NO 一键下注 + CLOB 真实深度预演
        var btnRow = new Grid { ColumnDefinitions = new ColumnDefinitions("*,6,*,6,Auto") };
        var btnYes = new Button
        {
            Content = en ? $"Buy YES  {yesCents:F1}¢" : $"买 YES  {yesCents:F1}¢",
            Classes = { "success" },
            HorizontalAlignment = HorizontalAlignment.Stretch,
            Padding = new Thickness(8, 7),
            FontWeight = FontWeight.SemiBold,
            Tag = "keep_locale",
        };
        btnYes.Click += async (_, _) => await RunActionAsync("/api/prediction/paper-bet", new { market_id = ev.MarketId, side = "YES" }, LocaleService.T($"已模拟买入 YES · {dispUnd}", $"Paper BUY YES submitted · {dispUnd}"));

        var btnNo = new Button
        {
            Content = en ? $"Buy NO  {noCents:F1}¢" : $"买 NO  {noCents:F1}¢",
            Classes = { "danger" },
            HorizontalAlignment = HorizontalAlignment.Stretch,
            Padding = new Thickness(8, 7),
            FontWeight = FontWeight.SemiBold,
            Tag = "keep_locale",
        };
        btnNo.Click += async (_, _) => await RunActionAsync("/api/prediction/paper-bet", new { market_id = ev.MarketId, side = "NO" }, LocaleService.T($"已模拟买入 NO · {dispUnd}", $"Paper BUY NO submitted · {dispUnd}"));

        var btnPreview = new Button
        {
            Content = en ? "CLOB Depth" : "CLOB 预演",
            Classes = { "ghost" },
            Padding = new Thickness(9, 7),
            FontSize = 11,
            Tag = "keep_locale",
        };
        btnPreview.Click += async (_, _) => await ShowClobDepthPreviewAsync(ev);

        Grid.SetColumn(btnYes, 0); Grid.SetColumn(btnNo, 2); Grid.SetColumn(btnPreview, 4);
        btnRow.Children.Add(btnYes); btnRow.Children.Add(btnNo); btnRow.Children.Add(btnPreview);

        var sp = new StackPanel { Margin = new Thickness(14, 12) };
        sp.Children.Add(topRow);
        sp.Children.Add(titleTxt);
        sp.Children.Add(probHdr);
        sp.Children.Add(barGrid);
        sp.Children.Add(edgeRow);
        sp.Children.Add(btnRow);

        var card = new Border { CornerRadius = new CornerRadius(10), BorderThickness = new Thickness(1), Child = sp };
        card.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceSubtleBrush"));
        card.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
        return card;
    }

    private async Task ShowClobDepthPreviewAsync(PredEvent ev)
    {
        string side = ev.EdgePct >= 0 ? "BUY" : "SELL";
        var sb = new System.Text.StringBuilder();
        sb.AppendLine($"事件：{ev.TitleCn}");
        sb.AppendLine($"Market ID: {ev.MarketId} · 市场 YES {ev.YesProb * 100:F1}% · 模型校准 {ev.CalProb * 100:F1}% · 名义 Edge {ev.EdgePct:+0.00;-0.00;0.00}%");
        sb.AppendLine();
        foreach (double stake in new[] { 10.0, 25.0, 50.0 })
        {
            var res = await _host.Api.PostAsync("/api/prediction/clob-preview", new { market_id = ev.MarketId, side, stake_usd = stake }, timeoutSec: 20);
            if (res.Ok)
            {
                var d = res.Data;
                var ord = d.GetObj("order");
                double px = ord.GetNum("price", d.GetNum("limit_price", ev.YesProb));
                double feeBps = ord.GetNum("fee_rate_bps", d.GetNum("fee_rate_bps", 0));
                bool gateOk = d.GetBool(true, "ok");
                double slipPct = Math.Abs(px - ev.YesProb) * 100.0;
                double effEdge = ev.EdgePct - slipPct - feeBps / 100.0;
                sb.AppendLine($"• 下注 ${stake:N0} ({side}): 挂单价 {px * 100:F2}¢ · 费率 {feeBps:0} bps · 预估扣深净 Edge {effEdge:+0.00;-0.00;0.00}% · EIP-712 门禁 {(gateOk ? "PASS" : "BLOCKED")}");
            }
            else
            {
                sb.AppendLine($"• 下注 ${stake:N0}: 预检受限 ({res.Error})");
            }
        }
        await PrismDialog.ShowInfoAsync("Polymarket CLOB 真实深度与 EIP-712 预演", sb.ToString());
    }

    private async Task RunPredictionBacktestAsync()
    {
        await _host.RunBusyAsync("运行预测市场历史校准回测…", async () =>
        {
            var res = await _host.Api.PostAsync("/api/prediction/backtest", new { }, timeoutSec: 45);
            if (!res.Ok)
            {
                _host.Notify($"校准回测失败：{res.Error}", true);
                return;
            }
            var d = res.Data;
            double brier = d.GetNum("brier_score", d.GetObj("summary").GetNum("brier_score", 0));
            double roi = d.GetNum("roi_pct", d.GetObj("summary").GetNum("roi_pct", 0));
            double win = d.GetNum("win_rate_pct", d.GetObj("summary").GetNum("win_rate_pct", 0));
            int n = (int)d.GetNum("total_trades", d.GetObj("summary").GetNum("total_trades", 0));
            await PrismDialog.ShowInfoAsync("预测市场历史校准回测报告",
                $"样本总笔数：{n} 笔\nBrier 精准度：{brier:F4}\n历史胜率：{win:F1}%\n累计模拟 ROI：{roi:+0.00;-0.00;0.00}%\n\n注：完整校准轨迹已同步至「账本与活跃持仓」与「实盘门禁与风控」。");
            await RefreshAsync(true);
        });
    }

    private static string TranslateSourceCn(string raw)
    {
        if (string.IsNullOrWhiteSpace(raw)) return "Route A 多支柱";
        string u = raw.Trim().ToUpperInvariant();
        if (u.Contains("BAYES_QUANT")) return "贝叶斯量化定价";
        if (u.Contains("DERIBIT")) return "Deribit 期权隐波";
        if (u.Contains("LLM") || u.Contains("SUPERFORECAST")) return "AI 预测模型";
        if (u.Contains("TAIL_CARRY")) return "尾部 Carry 定价";
        if (u.Contains("ARB")) return "组合套利雷达";
        if (u.Contains("ROUTE_A")) return "Route A 多支柱";
        return raw;
    }

    private static string TranslateCategoryCn(string raw)
    {
        if (string.IsNullOrWhiteSpace(raw)) return "综合事件";
        var parts = raw.Split([',', '/', '|'], StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries);
        var outTags = new List<string>();
        foreach (var p in parts)
        {
            string lo = p.ToLowerInvariant();
            if (lo.StartsWith("reward") || double.TryParse(lo, out _)) continue;
            string mapped = lo switch
            {
                "iran" => "伊朗",
                "israel" => "以色列",
                "ukraine" => "乌克兰",
                "russia" => "俄罗斯",
                "china" => "中国",
                "us" or "usa" or "united states" => "美国",
                "politics" or "elections" => "国际政治",
                "geopolitics" or "middle east" => "地缘局势",
                "movies" or "film" => "影视",
                "culture" or "pop culture" or "entertainment" => "文娱",
                "sports" => "体育赛事",
                "economy" or "macro" or "finance" => "宏观经济",
                "fed" or "rates" => "美联储利率",
                "crypto" => "加密市场",
                "ai" => "AI 算力",
                "h100" => "H100 GPU",
                "trump" or "trump-machado" => "美洲政局",
                "the odyssey" => "院线电影",
                "event" => "综合事件",
                _ => p,
            };
            if (!outTags.Contains(mapped)) outTags.Add(mapped);
            if (outTags.Count >= 2) break;
        }
        return outTags.Count > 0 ? string.Join(" · ", outTags) : "综合事件";
    }

    private static readonly (string Pattern, string Replacement)[] EventTitleZhRules =
    [
        (@"\bRepublican Presidential Nominee\b", "共和党总统候选人提名"),
        (@"\bDemocratic Presidential Nominee\b", "民主党总统候选人提名"),
        (@"\bFrench Presidential Election Winner\b", "法国总统大选最终胜者"),
        (@"\bFrench Presidential Election\b", "法国总统大选"),
        (@"\bFed Decision\b", "美联储利率决议"),
        (@"\bWhich company has (?:the )?best AI model\b", "哪家公司拥有最强 AI 模型"),
        (@"\bElon Musk # tweets\b|\bElon Musk tweets\b", "马斯克推文发布条数"),
        (@"\bHigher Bracket\b", "高档区间"),
        (@"\bWill (?:the price of )?Bitcoin dip to\b", "比特币是否会跌至"),
        (@"\bWill (?:the price of )?Bitcoin reach\b", "比特币能否触及"),
        (@"\bWill (?:the price of )?Bitcoin be above\b", "比特币是否高于"),
        (@"\bWill (?:the price of )?Bitcoin be below\b", "比特币是否低于"),
        (@"\bWill (?:the price of )?Ethereum dip to\b", "以太坊是否会跌至"),
        (@"\bWill (?:the price of )?Ethereum reach\b", "以太坊能否触及"),
        (@"\bWill (?:the price of )?Ethereum be above\b", "以太坊是否高于"),
        (@"\bWill (?:the price of )?Ethereum be below\b", "以太坊是否低于"),
        (@"\bWill (?:the price of )?Solana dip to\b", "Solana 是否会跌至"),
        (@"\bWill (?:the price of )?Solana reach\b", "Solana 能否触及"),
        (@"\bWill (?:the price of )?Solana be above\b", "Solana 是否高于"),
        (@"\bthe price of\b", ""),
        (@"\bBitcoin\b", "比特币"),
        (@"\bEthereum\b", "以太坊"),
        (@"\bdip to\b", "跌至"),
        (@"\breach\b", "触及"),
        (@"\bbe above\b", "高于"),
        (@"\bbe below\b", "低于"),
        (@"\bIsrael\s*x\s*Iran\b", "以色列与伊朗"),
        (@"\bIran\s*x\s*Israel\b", "伊朗与以色列"),
        (@"\bcontinues through\b", "延续至"),
        (@"\bholds? through\b", "维持至"),
        (@"\bthe average Ornn H100 rental price in\b", "Ornn H100 平均算力租金于"),
        (@"\bthe average\b|\baverage\b", "平均"),
        (@"\bOrnn H100\b", "Ornn H100 算力"),
        (@"\brental price\b", "租金价格"),
        (@"\bSpider-Man:\s*Brand New Day\b", "《蜘蛛侠：崭新之日》"),
        (@"""?Avengers:\s*Doomsday""?", "《复仇者联盟：毁灭日》"),
        (@"\bOpening Weekend Box Office\b", "首周末票房"),
        (@"\bBox Office\b", "票房"),
        (@"\bthe top grossing movie of\b|\btop grossing movie of\b", "年度票房冠军电影"),
        (@"\bNicol[aá]s Maduro\b", "尼古拉斯·马杜罗"),
        (@"\bthe leader of Venezuela\b|\bleader of Venezuela\b", "委内瑞拉最高领导人"),
        (@"\bVenezuela\b", "委内瑞拉"),
        (@"\bby the end of\b|\bend of\b", "底前"),
        (@"\bat least\b", "至少达到"),
        (@"\bmore than\b", "超过"),
        (@"\bless than\b", "低于"),
        (@"\$?(\d+(?:\.\d+)?)m\b", "$1 百万美元"),
        (@"\$?(\d+(?:\.\d+)?)b\b", "$1 十亿美元"),
        (@"\bin December\s+(\d{4})\b", "$1 年 12 月"),
        (@"\bby\s+(\d+\s*月\s*\d+\s*日),?\s*(\d{4})\b", "于 $2 年 $1 前"),
        (@"\bon\s+(\d+\s*月\s*\d+\s*日)\b", "于 $1"),
        (@"\bin\s+(\d+\s*月)\b", "于 $1"),
        (@"\bDecember\s+(\d{1,2})\b", "12 月 $1 日"),
        (@"\bJanuary\s+(\d{1,2})\b", "1 月 $1 日"),
        (@"\bFebruary\s+(\d{1,2})\b", "2 月 $1 日"),
        (@"\bMarch\s+(\d{1,2})\b", "3 月 $1 日"),
        (@"\bApril\s+(\d{1,2})\b", "4 月 $1 日"),
        (@"\bMay\s+(\d{1,2})\b", "5 月 $1 日"),
        (@"\bJune\s+(\d{1,2})\b", "6 月 $1 日"),
        (@"\bJuly\s+(\d{1,2})\b", "7 月 $1 日"),
        (@"\bAugust\s+(\d{1,2})\b", "8 月 $1 日"),
        (@"\bSeptember\s+(\d{1,2})\b", "9 月 $1 日"),
        (@"\bOctober\s+(\d{1,2})\b", "10 月 $1 日"),
        (@"\bNovember\s+(\d{1,2})\b", "11 月 $1 日"),
        (@"\bDecember\b", "12 月"),
        (@"\bJanuary\b", "1 月"),
        (@"\bFebruary\b", "2 月"),
        (@"\bMarch\b", "3 月"),
        (@"\bApril\b", "4 月"),
        (@"\bMay\b", "5 月"),
        (@"\bJune\b", "6 月"),
        (@"\bJuly\b", "7 月"),
        (@"\bAugust\b", "8 月"),
        (@"\bSeptember\b", "9 月"),
        (@"\bOctober\b", "10 月"),
        (@"\bNovember\b", "11 月"),
        (@"\bIsrael\b", "以色列"),
        (@"\bIran\b", "伊朗"),
        (@"\bceasefire\b", "停火协议"),
        (@"\bFederal Reserve\b|\bthe Fed\b", "美联储"),
        (@"\bmovie\b|\bfilm\b", "电影"),
    ];

    private static string TranslateEventTitleCn(string raw)
    {
        if (string.IsNullOrWhiteSpace(raw)) return "预测事件";
        string s = raw;
        foreach (var (pat, rep) in EventTitleZhRules)
            s = System.Text.RegularExpressions.Regex.Replace(s, pat, rep, System.Text.RegularExpressions.RegexOptions.IgnoreCase);
        s = s.Replace("是否会成为/处于", "是否会成为").Replace("?", "？");
        s = System.Text.RegularExpressions.Regex.Replace(s, @"\s{2,}", " ").Trim();
        return s;
    }

    private void RenderLedger(JsonElement led)
    {
        var openList = new List<OpenPosRow>();
        JsonElement oa = default;
        if (led.ValueKind == JsonValueKind.Object)
        {
            if (led.TryGetProperty("positions", out var oa1) && oa1.ValueKind == JsonValueKind.Array) oa = oa1;
            else if (led.TryGetProperty("open_positions", out var oa2) && oa2.ValueKind == JsonValueKind.Array) oa = oa2;
        }
        if (oa.ValueKind == JsonValueKind.Array)
        {
            foreach (var p in oa.EnumerateArray())
            {
                double stake = p.GetDbl("stake_usd", p.GetDbl("cost_usd"));
                double ep = p.GetDbl("entry_prob", p.GetDbl("entry_price", 0.5));
                double cp = p.GetDbl("current_prob", p.GetDbl("mark_price", ep));
                double shares = p.GetDbl("shares");
                double pnl = p.TryGetProperty("unrealized_pnl_usd", out _)
                    ? p.GetDbl("unrealized_pnl_usd")
                    : (p.TryGetProperty("pnl_usd", out _) ? p.GetDbl("pnl_usd") : (shares > 0 ? shares * cp - stake : 0));
                string title = TranslateEventTitleCn(p.GetStr("question_zh", "question", "title"));
                if (string.IsNullOrWhiteSpace(title)) title = p.GetStr("market_id");
                openList.Add(new OpenPosRow(
                    p.GetStr("position_id", "id"),
                    p.GetStr("market_id"),
                    title,
                    p.GetStrOr("side", "YES").ToUpperInvariant(),
                    stake, ep, cp, pnl));
            }
        }
        _gridOpen.SetRows(openList.Select(p => (
            (object)p,
            new[]
            {
                p.Title, p.Side, $"${p.Stake:N2}",
                $"{p.EntryProb * 100:0.0}¢→{p.CurProb * 100:0.0}¢",
                $"{(p.Pnl >= 0 ? "+" : "-")}${Math.Abs(p.Pnl):N2}",
            },
            0.0, p.Pnl >= 0 ? 1 : -1)));

        var setList = new List<SettledRow>();
        JsonElement sa = default;
        if (led.ValueKind == JsonValueKind.Object)
        {
            if (led.TryGetProperty("settled", out var sa1) && sa1.ValueKind == JsonValueKind.Array) sa = sa1;
            else if (led.TryGetProperty("settled_trades", out var sa2) && sa2.ValueKind == JsonValueKind.Array) sa = sa2;
        }
        if (sa.ValueKind == JsonValueKind.Array)
        {
            var chrono = sa.EnumerateArray().ToList();
            var cumPnlVals = new List<double>();
            var cumPnlLbls = new List<string>();
            var brierVals = new List<double>();
            var brierLbls = new List<string>();
            double runPnl = 0;
            int wins = 0;
            int idxC = 0;
            foreach (var s in chrono)
            {
                idxC++;
                double pnl = s.GetDbl("pnl_usd", s.GetDbl("realized_pnl_usd"));
                runPnl += pnl;
                if (pnl > 0) wins++;
                string tsRaw = s.GetStr("settled_at", "closed_at", "updated_at", "opened_at");
                string tsShort = tsRaw.Length >= 16 ? tsRaw[5..16].Replace('T', ' ') : $"#{idxC}";
                cumPnlVals.Add(runPnl);
                cumPnlLbls.Add(tsShort);
                double br = s.GetDbl("model_brier", s.GetDbl("brier_score"));
                if (br > 0) { brierVals.Add(br); brierLbls.Add(tsShort); }
            }
            if (cumPnlVals.Count >= 2)
                _ledgerPnlChart.SetData([new ChartSeries("累计已实现盈亏", Color.Parse(runPnl >= 0 ? "#22C55E" : "#EF4444"), cumPnlVals, true)], cumPnlLbls, prefix: "$");
            else if (cumPnlVals.Count == 1)
                _ledgerPnlChart.SetData([new ChartSeries("累计已实现盈亏", Color.Parse(runPnl >= 0 ? "#22C55E" : "#EF4444"), [0, runPnl], true)], ["初始", cumPnlLbls[0]], prefix: "$");

            double winRate = chrono.Count > 0 ? wins * 100.0 / chrono.Count : 0;
            _txtLedgerStats.Text = $"胜率 {winRate:F1}% ({wins}/{chrono.Count}) · 累计 {(runPnl >= 0 ? "+" : "-")}${Math.Abs(runPnl):N2}";

            if (brierVals.Count >= 2)
                _brierCurveChart.SetData([
                    new ChartSeries("模型 Brier", Color.Parse("#38BDF8"), brierVals, true),
                    new ChartSeries("随机基准 0.25", Color.Parse("#64748B"), Enumerable.Repeat(0.25, brierVals.Count).ToList()),
                ], brierLbls);

            foreach (var s in chrono.AsEnumerable().Reverse().Take(40))
            {
                string ts = s.GetStr("settled_at", "closed_at", "updated_at", "opened_at");
                if (ts.Length >= 16) ts = ts[5..16].Replace('T', ' ');
                if (string.IsNullOrWhiteSpace(ts)) ts = "已结算";
                double pnlV = s.GetDbl("pnl_usd", s.GetDbl("realized_pnl_usd"));
                string rawOut = s.GetStr("outcome", "result", "close_reason").ToUpperInvariant();
                string dispOut = rawOut switch
                {
                    "WIN" or "YES" when pnlV >= 0 => "盈利结算",
                    "LOSS" or "NO" when pnlV < 0 => "亏损结算",
                    "EARLY_CLOSE" or "EARLY_TP" => "提前止盈",
                    "EARLY_SL" or "STOP_LOSS" => "提前止损",
                    _ => pnlV > 0 ? "盈利" : (pnlV < 0 ? "亏损" : "平盘"),
                };
                setList.Add(new SettledRow(
                    ts,
                    TranslateEventTitleCn(s.GetStr("question_zh", "question")),
                    s.GetStr("side").ToUpperInvariant(),
                    dispOut,
                    s.GetDbl("stake_usd"),
                    pnlV,
                    s.GetDbl("model_brier", s.GetDbl("brier_score"))));
            }
        }
        _gridSettled.SetRows(setList.Select(s => (
            (object)s,
            new[]
            {
                s.Time, s.Title, s.Side, s.Outcome,
                $"${s.Stake:N2}", $"{(s.Pnl >= 0 ? "+" : "-")}${Math.Abs(s.Pnl):N2}",
                s.Brier > 0 ? s.Brier.ToString("0.000") : "--",
            },
            0.0, s.Pnl >= 0 ? 1 : -1)));
    }

    private void RenderPillars(JsonElement d)
    {
        var arbList = new List<ArbRow>();
        int actionableArb = 0;
        if (d.TryGetProperty("arb_scan", out var arb) && arb.ValueKind == JsonValueKind.Object && arb.TryGetProperty("opportunities", out var ops) && ops.ValueKind == JsonValueKind.Array)
        {
            foreach (var o in ops.EnumerateArray())
            {
                string pair = o.GetStr("pair", "strategy");
                if (string.IsNullOrEmpty(pair)) pair = "CLOB 跨盘";
                double spPct = o.GetDbl("spread_pct", o.GetDbl("edge_pct"));
                if (spPct >= 0.5) actionableArb++;
                string stRaw = o.GetStrOr("status", "READY").ToUpperInvariant();
                string stCn = spPct >= 0.5 ? "可套利" : (stRaw == "READY" ? "监测中" : stRaw);
                arbList.Add(new ArbRow(
                    TranslateEventTitleCn(o.GetStr("title", "question")),
                    pair,
                    spPct,
                    o.GetDbl("est_profit_usd"),
                    stCn));
            }
        }
        _txtArbMeta.Text = $"扫描 {arbList.Count} 组 · 可套利 {actionableArb} 组";
        _gridArb.SetRows(arbList.Select(a => (
            (object)a,
            new[] { a.Title, a.Pair, $"{a.SpreadPct:+0.00;-0.00}%", $"${a.EstProfit:N2}", a.Status },
            0.0, a.SpreadPct >= 0.5 ? 1 : 0)));

        _pillarDetailSp.Children.Clear();
        void AddPillarBlock(string title, string badgeTxt, string badgeHex, string detail)
        {
            var hdr = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
            var tt = new TextBlock { Text = title, FontSize = 12.5, FontWeight = FontWeight.SemiBold, VerticalAlignment = VerticalAlignment.Center };
            var bg = UiFactory.Badge(badgeTxt, out _, badgeHex, $"#22{badgeHex.TrimStart('#')}");
            Grid.SetColumn(tt, 0); Grid.SetColumn(bg, 1);
            hdr.Children.Add(tt); hdr.Children.Add(bg);

            var sp = new StackPanel { Spacing = 5, Margin = new Thickness(12, 10) };
            sp.Children.Add(hdr);
            sp.Children.Add(new TextBlock { Text = detail, FontSize = 11.5, Classes = { "muted" }, TextWrapping = TextWrapping.Wrap });
            var b = new Border { CornerRadius = new CornerRadius(8), BorderThickness = new Thickness(1), Child = sp };
            b.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceSubtleBrush"));
            b.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
            _pillarDetailSp.Children.Add(b);
        }

        var tc = d.TryGetProperty("tail_carry_scan", out var tcEl) && tcEl.ValueKind == JsonValueKind.Object ? tcEl : default;
        var lp = d.TryGetProperty("slow_lp_state", out var lpEl) && lpEl.ValueKind == JsonValueKind.Object ? lpEl : default;
        int tcCnt = tc.ValueKind == JsonValueKind.Object && tc.TryGetProperty("opportunities", out var tco) && tco.ValueKind == JsonValueKind.Array ? tco.GetArrayLength() : 0;
        int lpActive = (int)lp.GetDbl("active_markets_count");
        int lpTwoSided = (int)lp.GetDbl("two_sided_count");

        AddPillarBlock("支柱 1 · Route A 定向事件套利", $"{_allEvents.Count} 场扫描", "#38BDF8",
            $"Deribit 期权隐波曲面 + 贝叶斯校准，自动屏蔽 5m/15m 短线噪音，严守 [12¢, 72¢] 赔率走廊。");
        AddPillarBlock("支柱 2 · 尾盘高确定性 Carry 雷达", $"{tcCnt} 个机会", tcCnt > 0 ? "#22C55E" : "#94A3B8",
            $"监控临近结算高胜率折价盘口，自动按无风险年化利率折现排序并过滤流动性缺口。");
        AddPillarBlock("支柱 3 · 慢盘 Logit LP 双边做市", $"{lpActive} 场做市", lpActive > 0 ? "#A855F7" : "#94A3B8",
            $"当前活跃做市 {lpActive} 场（双边挂单 {lpTwoSided} 场），实时风控监控库存偏移与单边敞口。");

        _pillarBars.SetItems([
            new MetricBarItem("Route A 盘口", _allEvents.Count, $"{_allEvents.Count} 场"),
            new MetricBarItem("跨盘套利监测", arbList.Count, $"{arbList.Count} 组"),
            new MetricBarItem("慢盘 LP 做市", lpActive, $"{lpActive} 场"),
            new MetricBarItem("LP 双边挂单", lpTwoSided, $"{lpTwoSided} 场"),
            new MetricBarItem("Tail Carry 机会", tcCnt, $"{tcCnt} 笔"),
        ]);
    }

    private void RenderGatesAndConfig(JsonElement gate, JsonElement cfg, JsonElement root)
    {
        _gateListSp.Children.Clear();
        _cfgMetricGrid.Children.Clear();
        _cfgMetricGrid.RowDefinitions.Clear();

        int passCount = 0;
        void AddCheck(string label, bool passed, string note, double progressRatio = -1, string? actionLabel = null, Action? onAction = null)
        {
            if (passed) passCount++;
            var g = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), ColumnSpacing = 8 };
            var l = new StackPanel { Spacing = 3 };
            l.Children.Add(new TextBlock { Text = label, FontSize = 12, FontWeight = FontWeight.SemiBold });
            l.Children.Add(new TextBlock { Text = note, FontSize = 11, Classes = { "muted" }, TextWrapping = TextWrapping.Wrap });
            if (progressRatio >= 0)
                l.Children.Add(new ProgressBar { Minimum = 0, Maximum = 100, Value = Math.Clamp(progressRatio * 100.0, 0, 100), Height = 4, Margin = new Thickness(0, 3, 0, 0) });

            var rightSp = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 6, VerticalAlignment = VerticalAlignment.Center };
            if (!string.IsNullOrEmpty(actionLabel) && onAction != null)
            {
                var ab = new Button { Content = actionLabel, Classes = { "ghost" }, Padding = new Thickness(8, 2), FontSize = 10.5, Height = 24 };
                ab.Click += (_, _) => onAction();
                rightSp.Children.Add(ab);
            }
            rightSp.Children.Add(UiFactory.Badge(passed ? "已通过" : "未达标", out _, passed ? "#22C55E" : "#F59E0B", passed ? "#2222C55E" : "#22F59E0B"));
            Grid.SetColumn(l, 0); Grid.SetColumn(rightSp, 1);
            g.Children.Add(l); g.Children.Add(rightSp);
            var card = new Border { CornerRadius = new CornerRadius(8), BorderThickness = new Thickness(1), Padding = new Thickness(12, 9), Child = g };
            card.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceSubtleBrush"));
            card.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
            _gateListSp.Children.Add(card);
        }

        int settled = (int)gate.GetPathDbl(0, "significance", "n");
        if (settled <= 0 && root.TryGetProperty("ledger", out var lg0) && lg0.TryGetProperty("settled", out var sa0) && sa0.ValueKind == JsonValueKind.Array)
            settled = sa0.GetArrayLength();
        int minReq = (int)gate.GetDbl("min_settled_required", 100);
        if (minReq <= 0) minReq = 100;
        bool liveReady = gate.GetBool(false, "live_unlocked", "ready");
        bool manualAck = !string.IsNullOrEmpty(cfg.GetStr("live_manual_acknowledged_at"));
        bool hasKey = root.TryGetProperty("prediction_credentials", out var pc) && !string.IsNullOrEmpty(pc.GetStr("polymarket_private_key"));

        AddCheck("1. 模拟盘结算样本门禁", settled >= minReq, $"当前已结算 {settled} / {minReq} 笔校准样本", (double)settled / minReq);
        AddCheck("2. Brier 校准精度守护", gate.GetBool(false, "brier_ok"), "要求模型 Brier Score 稳定优于市场基准隐含概率");
        AddCheck("3. EIP-712 金库私钥凭证", hasKey, hasKey ? "Polymarket 签名私钥已安全托管于 PrismVault" : "尚未在设置 → 预测市场平台配置签名私钥",
            actionLabel: hasKey ? null : "去配置", onAction: () => _host.NavigateToSettingsSection("prediction"));
        AddCheck("4. 实盘安全手册确认", manualAck, manualAck ? "已签署实盘风控确认" : "解锁实盘前须阅读并确认风险手册",
            actionLabel: manualAck ? null : "去金库", onAction: () => _host.NavigateToSettingsSection("security-vault"));
        AddCheck("5. 实盘总闸门状态", liveReady, liveReady ? "满足全部条件，可按需开启实盘" : "当前处于模拟盘保护模式，绝不发出真金实盘单");

        _txtGateSummary.Text = $"实盘解锁门禁核查：{passCount} / 5 项已通过";
        _gateTotalProg.Value = passCount;

        var kvItems = new (string K, string V, string? Accent)[]
        {
            ("模拟初始资金", $"${cfg.GetDbl("prediction_paper_capital_usd", 1000):N0}", null),
            ("最小净优势门槛", $"{cfg.GetDbl("prediction_min_edge_pct", 4.0):F1}%", "#38BDF8"),
            ("凯利下注比例", $"{cfg.GetDbl("prediction_kelly_fraction", 0.25):0.##}x", "#A855F7"),
            ("单笔下注上限", $"${cfg.GetDbl("prediction_max_stake_usd", 50):N0}", null),
            ("日内最大亏损熔断", $"-{cfg.GetDbl("prediction_daily_loss_cap_pct", 15):0.#}%", "#EF4444"),
            ("最大同时持仓数", $"{cfg.GetDbl("prediction_auto_max_open", 4):0} 笔", null),
            ("强制 CLOB L2 校验", cfg.GetBool(true, "prediction_require_clob_l2") ? "已开启" : "未开启", "#22C55E"),
            ("主实盘预测轨道", string.Equals(cfg.GetStr("prediction_live_provider"), "binance_prediction", StringComparison.OrdinalIgnoreCase) ? "Binance 预测" : "Polymarket CLOB", "#6366F1"),
        };
        int rows = (kvItems.Length + 1) / 2;
        for (int r = 0; r < rows; r++) _cfgMetricGrid.RowDefinitions.Add(new RowDefinition(GridLength.Auto));
        for (int i = 0; i < kvItems.Length; i++)
        {
            var (k, v, hex) = kvItems[i];
            var cellSp = new StackPanel { Spacing = 3 };
            cellSp.Children.Add(new TextBlock { Text = k, FontSize = 11, Classes = { "muted" } });
            var valTb = new TextBlock { Text = v, FontSize = 14, FontWeight = FontWeight.Bold, Classes = { "mono" } };
            if (!string.IsNullOrEmpty(hex)) valTb.Foreground = new SolidColorBrush(Color.Parse(hex));
            cellSp.Children.Add(valTb);
            var cell = new Border { CornerRadius = new CornerRadius(8), BorderThickness = new Thickness(1), Padding = new Thickness(11, 8), Child = cellSp };
            cell.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceSubtleBrush"));
            cell.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
            Grid.SetRow(cell, i / 2);
            Grid.SetColumn(cell, i % 2 == 0 ? 0 : 2);
            _cfgMetricGrid.Children.Add(cell);
        }
    }
}
