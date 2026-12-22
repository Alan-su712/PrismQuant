using System.IO;
using System.Text;
using System.Text.Json;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Input;
using Avalonia.Layout;
using Avalonia.Media;
using Avalonia.Platform.Storage;
using Avalonia.Threading;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Dialogs;
using PrismQuantDesktop.Services;
using PrismQuantDesktop.Views.Research;

namespace PrismQuantDesktop.Views;

/// <summary>
/// 旗舰级量化研究工作台 v7.2（Win11 Bento 圆角悬浮玻璃卡片 · 6 大全功能模块 · 真亚克力 TradingView v5 图表 · 磨砂加载动画 + 参数级缓存）。
/// </summary>
public sealed class ResearchView : UserControl, IWorkstationView, IDisposable
{
    private readonly WorkstationHost _host;
    private string _activeTab = "rigor";
    private readonly Dictionary<string, Button> _tabBtns = new();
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
    ];

    // 参数级内存缓存
    private readonly Dictionary<string, JsonElement> _csCache = new();
    private readonly Dictionary<string, JsonElement> _facCache = new();
    private readonly Dictionary<string, JsonElement> _simCache = new();
    private readonly Dictionary<string, JsonElement> _regCache = new();
    private readonly Dictionary<string, JsonElement> _fpCache = new();
    private readonly Dictionary<string, JsonElement> _featCache = new();
    private readonly Dictionary<string, JsonElement> _whCache = new();
    private JsonElement? _lastCsData, _lastFacEval, _lastCtaData;
    private bool _savedFacLoaded, _stratLoaded, _llmLoaded, _suppressReload;
    private int _loaderDepth;

    // 全局参数栏与加载遮罩
    private readonly ComboBox _cmbMarket;
    private readonly ComboBox _cmbSym;
    private readonly ComboBox _cmbInterval;
    private readonly ComboBox _cmbLimit;
    private readonly TextBlock _txtWhBadge = new() { Text = "DuckDB 检测中…", FontSize = 11, Classes = { "muted", "mono" }, VerticalAlignment = VerticalAlignment.Center };
    private readonly Border _loaderOverlay;
    private readonly TextBlock _loaderTxt;

    // ─── Tab 1: 截面 ─────────────────────────────────────────────────
    private readonly ComboBox _cmbCsFactor;
    private readonly ComboBox _cmbCsHorizon;
    private readonly TextBlock _csIc = KpiVal(), _csIsIc = KpiSub();
    private readonly TextBlock _csSharpe = KpiVal(), _csPosRate = KpiSub();
    private readonly TextBlock _csRet = KpiVal(), _csTurn = KpiSub();
    private readonly TextBlock _csGrade = KpiVal(), _csSource = KpiSub();
    private readonly TextBlock _txtCsGuide = new() { Text = "加载截面研究资金配置建议…", FontSize = 11.5, Classes = { "muted" }, TextWrapping = TextWrapping.Wrap };
    private readonly LineChartControl _csChart = new() { EmptyText = "点击「运行截面」计算 20% OOS 样本外收益曲线" };
    private readonly LineChartControl _csIcChart = new() { EmptyText = "等待滚动截面 IC 与累计 IC 曲线…" };
    private readonly SkiaMetricBars _csScoreBars = new() { Bidirectional = true, EmptyText = "等待截面得分分布…" };
    private readonly SkiaMarketGrid _gridCsRanks = new() { EmptyText = "暂无截面因子排行" };
    private readonly SkiaMarketGrid _gridCsLeader = new() { EmptyText = "暂无截面因子榜单" };

    // ─── Tab 2: 因子实验室（100% 对标网页版 Research OS 2.0 全部图表与 4 维体检）───
    private readonly TextBox _txtFacName;
    private readonly TextBox _txtFacFormula;
    private readonly TextBlock _facCompassScore = new() { Text = "--", FontSize = 24, FontWeight = FontWeight.Bold, Classes = { "mono" } };
    private readonly Border _facCompassBadge;
    private readonly TextBlock _facCompassBadgeTxt;
    private readonly SkiaRadarChart _facRadar = new();
    private readonly TextBlock _facM_Ic = KpiVal(), _facM_RankIc = KpiVal(), _facM_Icir = KpiVal(), _facM_Neff = KpiVal();
    private readonly TextBlock _facM_Auto = KpiVal(), _facM_HitMono = KpiVal(), _facM_HitSpread = KpiVal(), _facM_LsBps = KpiVal();
    private readonly WrapPanel _facRegimePills = new() { Orientation = Orientation.Horizontal, Margin = new Thickness(0, 6, 0, 0) };
    // 4 维诊断卡内容容器
    private readonly StackPanel _facRecBody = new() { Spacing = 8 };
    private readonly StackPanel _facLifeBody = new() { Spacing = 8 };
    private readonly StackPanel _facRiskBody = new() { Spacing = 8 };
    private readonly StackPanel _facCorrPeersBody = new() { Spacing = 6 };
    private readonly Border _facRecBadge; private readonly TextBlock _facRecBadgeTxt;
    private readonly Border _facLifeBadge; private readonly TextBlock _facLifeBadgeTxt;
    private readonly Border _facRiskBadge; private readonly TextBlock _facRiskBadgeTxt;
    private readonly Border _facOrthBadge; private readonly TextBlock _facOrthBadgeTxt;
    // 24 柱直方图 + 6 分位 + 2 诊断 + PSI + ACF
    private readonly SkiaHistogramChart _facDistHist = new() { UseSignColor = false, ShowBarValues = false, EmptyText = "点击「评测因子」生成 24 柱数值分布直方图" };
    private readonly Grid _facQuantileStrip = new() { ColumnDefinitions = new ColumnDefinitions("*,6,*,6,*,6,*,6,*,6,*") };
    private readonly TextBlock _facShapeTitle = new() { Text = "--", FontSize = 12, FontWeight = FontWeight.SemiBold };
    private readonly TextBlock _facShapeDesc = new() { Text = "等待分布形态审计…", FontSize = 11, Classes = { "muted" }, TextWrapping = TextWrapping.Wrap };
    private readonly TextBlock _facScaleTitle = new() { Text = "--", FontSize = 12, FontWeight = FontWeight.SemiBold };
    private readonly TextBlock _facScaleDesc = new() { Text = "等待合成量纲审计…", FontSize = 11, Classes = { "muted" }, TextWrapping = TextWrapping.Wrap };
    private readonly TextBlock _facPsiMed = new() { Text = "--", FontSize = 20, FontWeight = FontWeight.Bold, Classes = { "mono" } };
    private readonly TextBlock _facPsiMax = new() { Text = "--", FontSize = 14, FontWeight = FontWeight.SemiBold, Classes = { "mono" } };
    private readonly StackPanel _facPsiSegs = new() { Spacing = 5 };
    private readonly SkiaHistogramChart _facAcfChart = new() { EmptyText = "暂无多滞后自相关衰减曲线" };
    private readonly TextBlock _facAcfCadence = new() { Text = "--", FontSize = 11, Classes = { "muted" } };
    // 双图层滚动预测力 (绿红柱 + 累计蓝线) & Q1-Q5 收益柱 + 橙色上涨概率折线
    private readonly TextBlock _txtFacCurveMeta = new() { Text = "--", FontSize = 11, Classes = { "caption", "mono" } };
    private readonly SkiaHistogramChart _facRollingChart = new() { ShowBarValues = false, EmptyText = "点击「评测因子」生成滚动 RankIC 绿红柱 + 累计蓝线" };
    private readonly SkiaHistogramChart _facQHist = new() { ValueSuffix = "bp", EmptyText = "暂无 Q1–Q5 分组收益与上涨概率" };
    private readonly SkiaMatrixHeatmap _facCorrMatrix = new() { CorrelationMode = true, EmptyText = "点击「相关性检验」生成多因子相关性热力矩阵" };
    private readonly SkiaMarketGrid _gridSavedFac = new() { EmptyText = "暂无已保存因子" };
    private ScrollViewer? _facScrollViewer;
    private readonly TextBlock _txtFacDiag = new() { Text = "输入公式或点击上方预设胶囊评测全维体检罗盘、分布直方图与滚动 RankIC", FontSize = 11.5, Classes = { "muted" }, TextWrapping = TextWrapping.Wrap };
    private readonly LineChartControl _facChart = new() { IsVisible = false };

    // ─── Tab 3: 回测 ─────────────────────────────────────────────────
    private readonly TextBox _txtSimFormula;
    private readonly TextBox _txtSimEntry;
    private readonly TextBox _txtSimExit;
    private readonly TextBox _txtSimDd;
    private readonly PrismDatePicker _dpSimStart;
    private readonly PrismDatePicker _dpSimEnd;
    private readonly TextBlock _simA = KpiVal(), _simB = KpiVal(), _simCost = KpiSub(), _simSh = KpiVal(), _simDd = KpiSub(), _simGate = KpiVal();
    private readonly TextBlock _txtSimDiag = new() { Text = "支持 Stage A 理论收益 vs Stage B 高保真仿真对比、Reality Gap 成本拆解与 Walk-Forward 折验", FontSize = 11.5, Classes = { "muted" }, TextWrapping = TextWrapping.Wrap };
    private readonly SkiaMetricBars _simWaterfallBars = new() { Bidirectional = true, EmptyText = "暂无 Reality Gap 摩擦瀑布" };
    private readonly SkiaHistogramChart _simFoldHist = new() { ValueSuffix = "%", EmptyText = "暂无 Walk-Forward 各折收益" };
    private readonly TextBlock _txtSimCurveMeta = new() { Text = "--", FontSize = 11, Classes = { "caption", "mono" } };
    private readonly LineChartControl _simChart = new() { EmptyText = "点击「运行回测」生成 Stage A vs Stage B 净值对比曲线" };
    private readonly SkiaMarketGrid _gridSimWf = new() { EmptyText = "暂无 Reality Gap 成本拆解" };
    private readonly SkiaMarketGrid _gridSimFolds = new() { EmptyText = "暂无 Walk-Forward 折验记录" };

    // ─── Tab 4: 状态与筹码 ───────────────────────────────────────────
    private readonly Border _badgeRegState;
    private readonly TextBlock _txtRegName = new() { Text = "待识别", FontSize = 15, FontWeight = FontWeight.Bold };
    private readonly TextBlock _txtRegProb = new() { Text = "--%", FontSize = 12, Classes = { "mono" } };
    private readonly ProgressBar _progRegProb = new() { Minimum = 0, Maximum = 100, Height = 5 };
    private readonly TextBlock _txtRegNote = new() { Text = "因果 HMM 市场体制推断", FontSize = 11.5, Classes = { "muted" } };
    private readonly TextBlock _kRegVol = KpiVal(), _kRegRv = KpiVal(), _kRegDur = KpiVal(), _kRegRet = KpiVal();
    private readonly SkiaMarketGrid _gridRegStats = new() { EmptyText = "暂无体制历史表现" };
    private readonly SkiaMarketGrid _gridRegMat = new() { EmptyText = "暂无 HMM 4×4 转移矩阵" };
    private readonly TextBlock _txtFpMeta = new() { Text = "--", FontSize = 11, Classes = { "caption", "mono" } };
    private readonly LineChartControl _fpChart = new() { EmptyText = "加载筹码分布 Footprint 曲线…" };
    private readonly SkiaMarketGrid _gridFp = new() { EmptyText = "暂无筹码柱明细" };

    // ─── Tab 5: 策略与 CTA ───────────────────────────────────────────
    private readonly ComboBox _cmbCtaRebal;
    private readonly ComboBox _cmbCtaTrend;
    private readonly TextBlock _ctaRet = KpiVal(), _ctaSh = KpiVal(), _ctaDd = KpiVal(), _ctaTurn = KpiVal();
    private readonly StackPanel _ctaIs80Card = new() { Spacing = 8 };
    private readonly StackPanel _ctaOos20Card = new() { Spacing = 8 };
    private readonly StackPanel _ctaThreeTierBox = new() { Spacing = 8 };
    private readonly StackPanel _ctaBenchBox = new() { Spacing = 8 };
    private readonly StackPanel _ctaCostPillarsBox = new() { Spacing = 8 };
    private readonly StackPanel _ctaRegimeBox = new() { Spacing = 8 };
    private readonly TextBlock _ctaLlmDiagTxt = new() { Text = "点击右侧按钮，调用已配置的 LLM（或内置统计审稿专家）对当前 CTA 盲测与摩擦拆解输出只读复盘诊断书。", FontSize = 11.5, Classes = { "muted" }, TextWrapping = TextWrapping.Wrap, LineHeight = 19 };
    private readonly SkiaMarketGrid _gridStrats = new() { EmptyText = "暂无已注册策略" };
    private bool _ctaAutoRan;

    // ─── Tab 6: AI 调度与影子盘（全面重构：横向 7 阶段流程轨 + 4 联 KPI + 置顶 AI 战报 + 真实不公平因子池） ───
    private readonly Border _badgeDispState;
    private readonly TextBlock _txtDispState = new() { Text = "待命", FontSize = 12, FontWeight = FontWeight.SemiBold };
    private readonly TextBlock _txtDispMode = new() { Text = "--", FontSize = 11.5, Classes = { "muted" } };
    private readonly TextBlock _txtDispGen = new() { Text = "第 0 代", FontSize = 16, FontWeight = FontWeight.Bold, Classes = { "mono" } };
    private readonly TextBlock _txtDispTrials = new() { Text = "累计 0 次试验", FontSize = 11, Classes = { "caption", "mono" } };
    private readonly TextBlock _txtDispEdfs = new() { Text = "EDFS 待同步", FontSize = 14, FontWeight = FontWeight.Bold, Classes = { "mono" } };
    private readonly TextBlock _txtDispEdfsSub = new() { Text = "今日 L1 0/50 · 累计分母 N=0", FontSize = 10.5, Classes = { "caption", "mono" } };
    private readonly TextBlock _txtCtaAudit = new() { Text = "OOS --", FontSize = 16, FontWeight = FontWeight.Bold, Classes = { "mono" } };
    private readonly TextBlock _txtCtaAuditSub = new() { Text = "盲测夏普 --", FontSize = 10.5, Classes = { "caption", "mono" } };
    private readonly TextBlock _txtAsymSummary = new() { Text = "精英 0 · 挑战 0 · 观察 0 · 淘汰 0", FontSize = 11.5, Classes = { "muted", "mono" } };
    private readonly Button _btnDispAuto = new() { Content = "7×24 自动巡航", Classes = { "ghost" }, Padding = new Thickness(10, 4) };
    private bool _dispAutoOn;
    private readonly Grid _asymBarGrid = new() { Height = 6, ClipToBounds = true };
    private readonly Grid _stageRailGrid = new() { ColumnDefinitions = new ColumnDefinitions("*,6,*,6,*,6,*,6,*,6,*,6,*") };
    private readonly TextBlock _stageDetailTag = new() { Text = "7 阶段闭环详情", FontSize = 11.5, FontWeight = FontWeight.SemiBold };
    private readonly TextBlock _stageDetailTxt = new() { Text = "点击上方任意流程节点查看该步详细摘要与耗时", FontSize = 11.5, Classes = { "muted" }, TextWrapping = TextWrapping.Wrap };
    private readonly SkiaMarketGrid _gridAsymFactors = new() { HeaderHeight = 26, RowHeight = 27, EmptyText = "暂无不公平 4 梯队因子池数据" };
    private readonly StackPanel _dispCardsPanel = new() { Spacing = 8, Margin = new Thickness(10, 8) };
    private readonly TextBlock _txtShadowRecipe = new() { Text = "未部署配方", FontSize = 13, FontWeight = FontWeight.SemiBold };
    private readonly TextBlock _txtShadowEq = KpiVal(), _txtShadowRet = KpiVal(), _txtShadowSteps = KpiSub(), _txtShadowDecay = KpiVal();
    private readonly TextBlock _txtShadowMeta = new() { Text = "滑点实测 -- · 持仓：空仓待信号", FontSize = 11, Classes = { "muted" }, TextWrapping = TextWrapping.Wrap };
    private readonly TextBlock _txtShadowUpd = new() { Text = "--", FontSize = 11, Classes = { "caption", "mono" } };
    private readonly LineChartControl _shadowEqChart = new() { EmptyText = "推演影子盘后展示前向净值与一致性曲线" };
    private readonly SkiaMetricBars _asymTierBars = new() { PrimaryLegend = "算力占比%", EmptyText = "暂无 4 梯队算力分配" };
    private readonly SkiaMarketGrid _gridShadowCands = new() { HeaderHeight = 26, RowHeight = 26, EmptyText = "暂无实盘候选包" };
    private CandRow? _selectedShadowCand;
    private DispatcherTimer? _dispPollTimer;
    private sealed record AsymFacRow(string Id, string Name, string Tier, string TierRaw, string Slot, string Budget, string IcIcir, string PsiHl, string Reason, double RawIc, bool ManualOverride);

    // Row records
    private sealed record CsRankRow(string Rank, string Sym, string Score, string Tsmom, string Ofi, string Price, double RawScore);
    private sealed record CsLeaderRow(string Name, string IsIc, string OosIc, string Win, double RawOos);
    private sealed record SavedFacRow(string Id, string Name, string Formula);
    private sealed record FacQRow(string Bucket, string Count, string MeanBps, string Win, double RawBps);
    private sealed record FacDiagRow(string Item, string Metric, string Detail);
    private sealed record WfRow(string Item, string Drag, double Raw);
    private sealed record FoldRow(string Name, string Ret, string Sharpe, string MaxDd, double RawRet);
    private sealed record RegStatRow(string Name, string Share, string Vol, string AnnRet, string Win, double RawRet);
    private sealed record RegMatRow(string From, string Up, string Down, string Range, string HighVol);
    private sealed record FpRow(string Time, string Close, string Poc, string Delta, double RawDelta);
    private sealed record StratRow(string Id, string Name, string Source, bool IsCustom, string Desc);
    private sealed record StageRow(string Stage, string Status, string Summary);
    private sealed record CandRow(string Id, string Name, string Metric, string Status, string RawJson);

    // ─── Tab 4: 状态与筹码 ───────────────────────────────────────────
    private readonly SkiaMatrixHeatmap _regMatrixHeatmap = new() { CorrelationMode = false, ShowPercent = true, EmptyText = "暂无 HMM 状态转移矩阵" };
    private readonly SkiaMetricBars _vpBars = new() { Bidirectional = false, EmptyText = "加载 Volume Profile 筹码分布…" };
    private readonly TextBlock _txtVpMeta = new() { Text = "VAH -- · POC -- · VAL --", FontSize = 11, Classes = { "caption", "mono" } };

    // ─── Tab 5: 策略库额外曲线 ───────────────────────────────────────
    private readonly LineChartControl _ctaChart = new() { EmptyText = "点击上方「运行 CTA 组合回测」生成样本外组合净值曲线" };
    private readonly InstitutionalResearchPanel _instPanel;
    private readonly LumenTimeMachineControl _timeMachine;
    private readonly MonteCarloLabPanel _mcPanel;
    private readonly AlphaForgeRigorPanel _rigorPanel;

    private static TextBlock KpiVal(string init = "--") => new() { Text = init, FontSize = 16, FontWeight = FontWeight.Bold, Classes = { "mono" } };
    private static TextBlock KpiSub(string init = "") => new() { Text = init, FontSize = 10.5, Classes = { "caption", "mono" } };

    public ResearchView(WorkstationHost host)
    {
        _host = host;

        // ─── 1. 顶部全局参数条 + DuckDB 仓胶囊 ────────────────────────
        _cmbMarket = UiFactory.MakeCombo([("美股 50 宽池 (L3)", "tradfi_50"), ("美股 12 龙头池", "tradfi"), ("加密 12 币订单流", "crypto")], 170, 0);
        _cmbSym = UiFactory.MakeCombo([], 110, 0);
        _cmbInterval = UiFactory.MakeCombo([("1d 日线", "1d"), ("1h 小时", "1h"), ("15m 分钟", "15m")], 116, 0);
        _cmbLimit = UiFactory.MakeCombo([("3000 根", "3000"), ("1500 根", "1500"), ("5000 根", "5000"), ("500 根", "500")], 118, 0);
        PopulateSymbols();

        _cmbMarket.SelectionChanged += (_, _) =>
        {
            if (_suppressReload) return;
            _suppressReload = true;
            try { PopulateSymbols(); } finally { _suppressReload = false; }
            _ = LoadActiveTabAsync(forceRefresh: false);
        };
        _cmbSym.SelectionChanged += (_, _) => { if (!_suppressReload && _activeTab is "factors" or "backtest" or "status") _ = LoadActiveTabAsync(false); };
        _cmbInterval.SelectionChanged += (_, _) => { if (!_suppressReload) _ = LoadActiveTabAsync(false); };
        _cmbLimit.SelectionChanged += (_, _) => { if (!_suppressReload && _activeTab is "cross" or "factors" or "backtest" or "status") _ = LoadActiveTabAsync(false); };

        var whPill = new Border { CornerRadius = new CornerRadius(12), BorderThickness = new Thickness(1), Padding = new Thickness(10, 3), Margin = new Thickness(4, 0, 0, 0), Child = _txtWhBadge };
        whPill.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceSubtleBrush"));
        whPill.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));

        var topLeft = new WrapPanel { Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center };
        foreach (Control c in new Control[] { _cmbMarket, _cmbSym, _cmbInterval, _cmbLimit })
        {
            c.Margin = new Thickness(0, 0, 6, 0);
            topLeft.Children.Add(c);
        }
        topLeft.Children.Add(whPill);

        var topRight = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 6, VerticalAlignment = VerticalAlignment.Center };
        var bSync = new Button { Content = "同步数据仓库", Classes = { "ghost" }, Padding = new Thickness(10, 4) };
        bSync.Click += async (_, _) => await SyncWarehouseAsync();
        var bRun = new Button { Content = "重新计算", Classes = { "primary" }, Padding = new Thickness(11, 4) };
        bRun.Click += async (_, _) => await LoadActiveTabAsync(forceRefresh: true);
        topRight.Children.Add(bSync); topRight.Children.Add(bRun);

        var topGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
        Grid.SetColumn(topLeft, 0); Grid.SetColumn(topRight, 1);
        topGrid.Children.Add(topLeft); topGrid.Children.Add(topRight);
        var topBar = new Border { Classes = { "toolbar" }, Child = topGrid };

        // ─── 2. 左侧机构级科研模块专轨（告别顶部挤成一排小字） ────────
        var sideNavStack = new StackPanel { Spacing = 3, Margin = new Thickness(8, 10, 8, 8) };
        sideNavStack.Children.Add(new TextBlock { Text = "量化研究模块", FontSize = 11, FontWeight = FontWeight.SemiBold, Classes = { "caption" }, Margin = new Thickness(8, 0, 0, 6) });
        foreach (var (k, lbl, icoKey) in new[]
        {
            ("rigor", "防过拟合实验室", "IconShield"),
            ("cross", "截面与轮动", "IconMarket"),
            ("factors", "因子实验室", "IconResearch"),
            ("backtest", "高保真回测", "IconTrade"),
            ("status", "体制与筹码", "IconShield"),
            ("strategies", "策略与 CTA", "IconCode"),
            ("ai", "AI 调度影子盘", "IconBrain"),
            ("institutional", "机构治理与 TCA", "IconBank"),
            ("montecarlo", "蒙特卡洛压力室", "IconSpark"),
            ("timemachine", "逐帧复盘影院", "IconTimer"),
        })
        {
            var row = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8, VerticalAlignment = VerticalAlignment.Center };
            row.Children.Add(UiFactory.MakeIcon(icoKey, 15));
            row.Children.Add(new TextBlock { Text = lbl, FontSize = 12.5, VerticalAlignment = VerticalAlignment.Center });
            var tb = new Button { Content = row, Classes = { k == _activeTab ? "set-nav-active" : "set-nav" } };
            string ck = k;
            tb.Click += (_, _) => SwitchTab(ck);
            _tabBtns[k] = tb;
            sideNavStack.Children.Add(tb);
        }
        var sideRail = new Border { Width = 172, BorderThickness = new Thickness(0, 0, 1, 0), Child = sideNavStack };
        sideRail.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceSidebarBrush"));
        sideRail.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));

        // ─── 3. 构建 6 大全功能 Bento 玻璃子页 ────────────────────────
        // Tab 1: 截面研究
        _cmbCsFactor = UiFactory.MakeCombo([("波动率调整动量 (CSMOM)", "csmom_vol_adj"), ("多期动量复合", "mom_blend"), ("质量 + 低波复合", "quality_lowvol"), ("订单流微观动量", "ofi_mom")], 196, 0);
        _cmbCsHorizon = UiFactory.MakeCombo([("前瞻 8 期", "8"), ("前瞻 4 期", "4"), ("前瞻 12 期", "12"), ("前瞻 20 期", "20")], 102, 0);
        _cmbCsFactor.SelectionChanged += (_, _) => { if (!_suppressReload && _activeTab == "cross") _ = LoadCsAsync(false); };
        _cmbCsHorizon.SelectionChanged += (_, _) => { if (!_suppressReload && _activeTab == "cross") _ = LoadCsAsync(false); };
        _tabPanes["cross"] = BuildCrossSectionalPane();

        // Tab 2: 因子研究
        _txtFacName = UiFactory.MakeInput("因子名称（保存用）", 156);
        _txtFacFormula = UiFactory.MakeInput("输入因子公式，如 clip(ts_ret(close, 12) / (rv_14 + 0.0005), -4.0, 4.0)", mono: true);
        _txtFacFormula.Text = FactorPresets[0].Formula;
        _facCompassBadge = UiFactory.Badge("待评测", out _facCompassBadgeTxt, "#94A3B8", "#2294A3B8");
        _facRecBadge = UiFactory.Badge("纳入观察", out _facRecBadgeTxt, "#60A5FA", "#2260A5FA");
        _facLifeBadge = UiFactory.Badge("孵化中", out _facLifeBadgeTxt, "#94A3B8", "#2294A3B8");
        _facRiskBadge = UiFactory.Badge("风险审计", out _facRiskBadgeTxt, "#F59E0B", "#22F59E0B");
        _facOrthBadge = UiFactory.Badge("正交度", out _facOrthBadgeTxt, "#22C55E", "#2222C55E");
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

        // Tab 4: 市场状态与筹码
        _badgeRegState = new Border { CornerRadius = new CornerRadius(8), Padding = new Thickness(12, 5), Background = new SolidColorBrush(Color.Parse("#2238BDF8")), Child = _txtRegName };
        _tabPanes["status"] = BuildRegimeAndFootprintPane();

        // Tab 5: 策略库
        _cmbCtaRebal = UiFactory.MakeCombo([("GP-2013 动态换手", "gp_dynamic"), ("周频再平衡", "weekly"), ("日频再平衡", "daily")], 156, 0);
        _cmbCtaTrend = UiFactory.MakeCombo([("钟形响应 (Bell)", "bell_response"), ("线性趋势", "linear"), ("截断饱和", "tanh")], 146, 0);
        _tabPanes["strategies"] = BuildStrategiesPane();

        // Tab 6: AI 调度与影子盘
        _badgeDispState = new Border { CornerRadius = new CornerRadius(8), Padding = new Thickness(10, 4), Background = new SolidColorBrush(Color.Parse("#2238BDF8")), Child = _txtDispState };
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

        // ─── 4. 容器与全局磨砂加载遮罩 ────────────────────────────────
        _loaderOverlay = UiFactory.MakeLoaderOverlay(out _loaderTxt);
        var contentHost = new Grid();
        foreach (var (k, pane) in _tabPanes)
        {
            pane.IsVisible = k == _activeTab;
            contentHost.Children.Add(pane);
        }
        contentHost.Children.Add(_loaderOverlay);

        var workGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*") };
        Grid.SetColumn(sideRail, 0); Grid.SetColumn(contentHost, 1);
        workGrid.Children.Add(sideRail); workGrid.Children.Add(contentHost);

        var root = new Grid { RowDefinitions = new RowDefinitions("Auto,*") };
        Grid.SetRow(topBar, 0); Grid.SetRow(workGrid, 1);
        root.Children.Add(topBar); root.Children.Add(workGrid);
        Content = root;
    }

    // ═══════════════════════════════════════════════════════════════════
    // 6 大 Bento 悬浮圆角玻璃子页构建
    // ═══════════════════════════════════════════════════════════════════

    private Control BuildCrossSectionalPane()
    {
        var ctrlRow = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,8,Auto,8,*,Auto") };
        var bRunCs = new Button { Content = "运行截面分析", Classes = { "primary" }, Padding = new Thickness(12, 5) };
        bRunCs.Click += async (_, _) => await LoadCsAsync(true);
        var guideBox = new Border { Classes = { "bento-pane" }, Padding = new Thickness(11, 6), Child = _txtCsGuide };
        Grid.SetColumn(_cmbCsFactor, 0); Grid.SetColumn(_cmbCsHorizon, 2); Grid.SetColumn(guideBox, 4); Grid.SetColumn(bRunCs, 5);
        bRunCs.Margin = new Thickness(8, 0, 0, 0);
        ctrlRow.Children.Add(_cmbCsFactor); ctrlRow.Children.Add(_cmbCsHorizon); ctrlRow.Children.Add(guideBox); ctrlRow.Children.Add(bRunCs);

        var kpis = FourKpiRow(
            UiFactory.KpiGlassCard("样本外 OOS IC", _csIc, _csIsIc),
            UiFactory.KpiGlassCard("OOS 夏普比率", _csSharpe, _csPosRate),
            UiFactory.KpiGlassCard("多空 / CTA Top", _csRet, _csTurn),
            UiFactory.KpiGlassCard("截面覆盖与源", _csGrade, _csSource));

        _gridCsRanks.SetColumns(
            new("排名", 56, kind: GridColKind.Badge, align: GridColAlign.Center),
            new("代码", 82, kind: GridColKind.Symbol),
            new("截面分", 78, kind: GridColKind.Pnl),
            new("TSMOM", 78, kind: GridColKind.Pnl),
            new("订单流 OFI", 82, kind: GridColKind.Pnl),
            new("最新价", 0, 1, GridColKind.Numeric));
        _gridCsRanks.RowDoubleClicked += obj => { if (obj is CsRankRow r) _host.OpenTrade(Market == "crypto" ? "crypto" : "tradfi", r.Sym); };

        _gridCsLeader.SetColumns(
            new("内置截面因子", 0, 1, GridColKind.Text),
            new("IS IC", 72, kind: GridColKind.Pnl),
            new("OOS IC", 72, kind: GridColKind.Pnl),
            new("OOS 胜率", 76, kind: GridColKind.Numeric));

        var bottomTables = new Grid
        {
            ColumnDefinitions = { UiFactory.ColStar(44, 240), UiFactory.ColFixed(8), UiFactory.ColStar(28, 180), UiFactory.ColFixed(8), UiFactory.ColStar(28, 200) },
        };
        var pRanks = UiFactory.BentoPane("最新截面打分排行（双击看图）", null, _gridCsRanks);
        var pScoreBar = UiFactory.BentoPane("截面多空得分分布", null, _csScoreBars);
        var pLead = UiFactory.BentoPane("截面因子多周期榜单", null, _gridCsLeader);
        var spV1 = UiFactory.BentoSplitCol(8);
        var spV2 = UiFactory.BentoSplitCol(8);
        Grid.SetColumn(pRanks, 0); Grid.SetColumn(spV1, 1); Grid.SetColumn(pScoreBar, 2); Grid.SetColumn(spV2, 3); Grid.SetColumn(pLead, 4);
        bottomTables.Children.Add(pRanks); bottomTables.Children.Add(spV1); bottomTables.Children.Add(pScoreBar); bottomTables.Children.Add(spV2); bottomTables.Children.Add(pLead);

        var topCharts = new Grid
        {
            ColumnDefinitions = { UiFactory.ColStar(58, 300), UiFactory.ColFixed(8), UiFactory.ColStar(42, 240) },
        };
        var pChart = UiFactory.BentoPane("GP-2013 多空 / 标准多空 / CTA Top 样本外收益曲线", null, _csChart);
        var pIcChart = UiFactory.BentoPane("滚动截面 IC 与累计 IC 轨迹", null, _csIcChart);
        var spTop = UiFactory.BentoSplitCol(8);
        Grid.SetColumn(pChart, 0); Grid.SetColumn(spTop, 1); Grid.SetColumn(pIcChart, 2);
        topCharts.Children.Add(pChart); topCharts.Children.Add(spTop); topCharts.Children.Add(pIcChart);

        var mainSplit = new Grid
        {
            RowDefinitions = { UiFactory.RowStar(50, 180), UiFactory.RowFixed(8), UiFactory.RowStar(50, 180) },
        };
        var spH = UiFactory.BentoSplitRow(8);
        Grid.SetRow(topCharts, 0); Grid.SetRow(spH, 1); Grid.SetRow(bottomTables, 2);
        mainSplit.Children.Add(topCharts); mainSplit.Children.Add(spH); mainSplit.Children.Add(bottomTables);

        var root = new Grid { RowDefinitions = new RowDefinitions("Auto,8,Auto,8,*"), Margin = new Thickness(8) };
        Grid.SetRow(ctrlRow, 0); Grid.SetRow(kpis, 2); Grid.SetRow(mainSplit, 4);
        root.Children.Add(ctrlRow); root.Children.Add(kpis); root.Children.Add(mainSplit);
        return root;
    }

    private Control BuildFactorPane()
    {
        // 预设因子一键胶囊条
        var presetRow = new WrapPanel { Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center };
        presetRow.Children.Add(new TextBlock { Text = "一键预设：", FontSize = 11.5, Classes = { "muted" }, VerticalAlignment = VerticalAlignment.Center, Margin = new Thickness(0, 0, 6, 0) });
        foreach (var (lbl, f) in FactorPresets)
        {
            var pb = new Button { Content = lbl, Classes = { "ghost" }, Padding = new Thickness(9, 3), FontSize = 11.5, Margin = new Thickness(0, 0, 6, 2) };
            string capF = f;
            pb.Click += async (_, _) =>
            {
                _txtFacFormula.Text = capF;
                _txtSimFormula.Text = capF;
                await EvaluateFactorAsync(true);
            };
            presetRow.Children.Add(pb);
        }

        // 公式 + 操作条
        var inputGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("*,6,Auto,6,Auto,6,Auto,6,Auto") };
        var bEval = new Button { Content = "评测因子", Classes = { "primary" }, Padding = new Thickness(12, 5) };
        bEval.Click += async (_, _) => await EvaluateFactorAsync(true);
        var bCorr = new Button { Content = "相关性检验", Classes = { "ghost" }, Padding = new Thickness(10, 5) };
        bCorr.Click += async (_, _) => await CheckFactorCorrAsync();
        var bSave = new Button { Content = "保存入库", Classes = { "success" }, Padding = new Thickness(10, 5) };
        bSave.Click += async (_, _) => await SaveFactorAsync();
        Grid.SetColumn(_txtFacFormula, 0); Grid.SetColumn(_txtFacName, 2); Grid.SetColumn(bEval, 4); Grid.SetColumn(bCorr, 6); Grid.SetColumn(bSave, 8);
        inputGrid.Children.Add(_txtFacFormula); inputGrid.Children.Add(_txtFacName); inputGrid.Children.Add(bEval); inputGrid.Children.Add(bCorr); inputGrid.Children.Add(bSave);

        // Row 1：综合体检罗盘 (0-100) 雷达图 + 核心体检成绩单 8 格大卡 & 4 市场体制预测力徽章
        var compassTop = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), Margin = new Thickness(12, 10, 12, 0) };
        var scoreStack = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 4, VerticalAlignment = VerticalAlignment.Bottom };
        scoreStack.Children.Add(_facCompassScore);
        scoreStack.Children.Add(new TextBlock { Text = "/100", FontSize = 12, Classes = { "muted", "mono" }, Margin = new Thickness(0, 0, 0, 3) });
        Grid.SetColumn(scoreStack, 0); Grid.SetColumn(_facCompassBadge, 1);
        compassTop.Children.Add(scoreStack); compassTop.Children.Add(_facCompassBadge);
        var compassDock = new DockPanel();
        DockPanel.SetDock(compassTop, Dock.Top);
        compassDock.Children.Add(compassTop);
        _facRadar.Height = 205;
        compassDock.Children.Add(_facRadar);
        var pCompass = UiFactory.BentoPane("综合体检罗盘 (0-100)", null, compassDock);

        var mGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("*,8,*,8,*,8,*"), RowDefinitions = new RowDefinitions("Auto,8,Auto") };
        Border MakeMetricBox(string label, TextBlock val)
        {
            var sp = new StackPanel { Spacing = 3 };
            sp.Children.Add(new TextBlock { Text = label, FontSize = 11, Classes = { "muted" } });
            val.FontSize = 16;
            sp.Children.Add(val);
            var b = new Border { CornerRadius = new CornerRadius(7), BorderThickness = new Thickness(1), Padding = new Thickness(11, 8), Child = sp };
            b.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceSubtleBrush"));
            b.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
            return b;
        }
        var mb0 = MakeMetricBox("IC (Pearson)", _facM_Ic); Grid.SetRow(mb0, 0); Grid.SetColumn(mb0, 0);
        var mb1 = MakeMetricBox("RankIC (时序严格 ≥0.05)", _facM_RankIc); Grid.SetRow(mb1, 0); Grid.SetColumn(mb1, 2);
        var mb2 = MakeMetricBox("RankICIR", _facM_Icir); Grid.SetRow(mb2, 0); Grid.SetColumn(mb2, 4);
        var mb3 = MakeMetricBox("自相关修正 Neff t 值", _facM_Neff); Grid.SetRow(mb3, 0); Grid.SetColumn(mb3, 6);
        var mb4 = MakeMetricBox("自相关 (持久度)", _facM_Auto); Grid.SetRow(mb4, 2); Grid.SetColumn(mb4, 0);
        var mb5 = MakeMetricBox("上涨概率单调性", _facM_HitMono); Grid.SetRow(mb5, 2); Grid.SetColumn(mb5, 2);
        var mb6 = MakeMetricBox("Q5-Q1 上涨概率差", _facM_HitSpread); Grid.SetRow(mb6, 2); Grid.SetColumn(mb6, 4);
        var mb7 = MakeMetricBox("多空组差 (bps)", _facM_LsBps); Grid.SetRow(mb7, 2); Grid.SetColumn(mb7, 6);
        mGrid.Children.Add(mb0); mGrid.Children.Add(mb1); mGrid.Children.Add(mb2); mGrid.Children.Add(mb3);
        mGrid.Children.Add(mb4); mGrid.Children.Add(mb5); mGrid.Children.Add(mb6); mGrid.Children.Add(mb7);

        var scoreCardStack = new StackPanel { Spacing = 8, Margin = new Thickness(12, 10) };
        scoreCardStack.Children.Add(new TextBlock { Text = "多维评估因子预测效度、统计显著性与跨市场体制稳健性", FontSize = 11.5, Classes = { "muted" } });
        scoreCardStack.Children.Add(mGrid);
        scoreCardStack.Children.Add(new TextBlock { Text = "按 4 种市场状态拆分预测力 (RankIC)", FontSize = 11, Classes = { "muted" }, Margin = new Thickness(0, 4, 0, 0) });
        scoreCardStack.Children.Add(_facRegimePills);
        var pScoreCard = UiFactory.BentoPane("核心体检成绩单 & 不同行情下的表现", null, scoreCardStack);

        var rowCompass = new Grid { ColumnDefinitions = new ColumnDefinitions("280,10,*") };
        Grid.SetColumn(pCompass, 0); Grid.SetColumn(pScoreCard, 2);
        rowCompass.Children.Add(pCompass); rowCompass.Children.Add(pScoreCard);

        // Row 2：2×2 四维深度诊断卡（推荐质量总评 / 因子生命周期追踪 / 因子风控层审计 / 库内相关性与正交度）
        var pRec = UiFactory.BentoPane("推荐质量总评", _facRecBadge, new Border { Padding = new Thickness(12, 10), Child = _facRecBody });
        var pLife = UiFactory.BentoPane("因子生命周期追踪", _facLifeBadge, new Border { Padding = new Thickness(12, 10), Child = _facLifeBody });
        var pRisk = UiFactory.BentoPane("因子风控层审计", _facRiskBadge, new Border { Padding = new Thickness(12, 10), Child = _facRiskBody });
        var pOrth = UiFactory.BentoPane("库内相关性与正交度", _facOrthBadge, new Border { Padding = new Thickness(12, 10), Child = _facCorrPeersBody });

        var rowDiag4D = new Grid { ColumnDefinitions = new ColumnDefinitions("*,10,*"), RowDefinitions = new RowDefinitions("Auto,10,Auto") };
        Grid.SetRow(pRec, 0); Grid.SetColumn(pRec, 0);
        Grid.SetRow(pLife, 0); Grid.SetColumn(pLife, 2);
        Grid.SetRow(pRisk, 2); Grid.SetColumn(pRisk, 0);
        Grid.SetRow(pOrth, 2); Grid.SetColumn(pOrth, 2);
        rowDiag4D.Children.Add(pRec); rowDiag4D.Children.Add(pLife); rowDiag4D.Children.Add(pRisk); rowDiag4D.Children.Add(pOrth);

        // Row 3：24 柱数值分布直方图 + 6 分位卡 + 双诊断卡（左） | 跨期 PSI 漂移审计 + 多滞后 ACF 0.5 半衰期曲线（右）
        var distLeft = new StackPanel { Spacing = 8, Margin = new Thickness(10, 8) };
        _facDistHist.Height = 195;
        distLeft.Children.Add(_facDistHist);
        distLeft.Children.Add(_facQuantileStrip);
        var shapeDiagGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("*,8,*") };
        Border MakeDiagSub(string k, TextBlock t, TextBlock d)
        {
            var sp = new StackPanel { Spacing = 3 };
            sp.Children.Add(new TextBlock { Text = k, FontSize = 10.5, Classes = { "caption" } });
            sp.Children.Add(t);
            sp.Children.Add(d);
            var b = new Border { CornerRadius = new CornerRadius(7), BorderThickness = new Thickness(1), Padding = new Thickness(10, 8), Child = sp };
            b.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceSubtleBrush"));
            b.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
            return b;
        }
        var sd1 = MakeDiagSub("形态与去极值诊断", _facShapeTitle, _facShapeDesc); Grid.SetColumn(sd1, 0);
        var sd2 = MakeDiagSub("量纲与多因子合成兼容", _facScaleTitle, _facScaleDesc); Grid.SetColumn(sd2, 2);
        shapeDiagGrid.Children.Add(sd1); shapeDiagGrid.Children.Add(sd2);
        distLeft.Children.Add(shapeDiagGrid);
        var pDist = UiFactory.BentoPane("24 柱数值分布直方图 (P01-P99 截尾)", null, distLeft);

        var psiTop = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
        var psiL = new StackPanel { Spacing = 2 };
        psiL.Children.Add(new TextBlock { Text = "中位 PSI 漂移", FontSize = 10.5, Classes = { "caption" } });
        psiL.Children.Add(_facPsiMed);
        var psiR = new StackPanel { Spacing = 2, HorizontalAlignment = HorizontalAlignment.Right };
        psiR.Children.Add(new TextBlock { Text = "峰值 PSI", FontSize = 10.5, Classes = { "caption" }, HorizontalAlignment = HorizontalAlignment.Right });
        psiR.Children.Add(_facPsiMax);
        Grid.SetColumn(psiL, 0); Grid.SetColumn(psiR, 1);
        psiTop.Children.Add(psiL); psiTop.Children.Add(psiR);
        var psiStack = new StackPanel { Spacing = 8, Margin = new Thickness(12, 10) };
        psiStack.Children.Add(psiTop);
        psiStack.Children.Add(_facPsiSegs);
        var pPsi = UiFactory.BentoPane("跨期分布稳定性 (PSI 漂移审计)", null, psiStack);

        var acfStack = new StackPanel { Spacing = 6, Margin = new Thickness(10, 8) };
        _facAcfChart.Height = 148;
        acfStack.Children.Add(_facAcfChart);
        acfStack.Children.Add(_facAcfCadence);
        var pAcf = UiFactory.BentoPane("多滞后自相关与 0.5 半衰期衰减曲线", null, acfStack);

        var distRight = new StackPanel { Spacing = 10 };
        distRight.Children.Add(pPsi);
        distRight.Children.Add(pAcf);

        var rowDist = new Grid { ColumnDefinitions = new ColumnDefinitions("56*,10,44*") };
        Grid.SetColumn(pDist, 0); Grid.SetColumn(distRight, 2);
        rowDist.Children.Add(pDist); rowDist.Children.Add(distRight);

        // Row 4：滚动预测力趋势 (绿红柱 + 蓝线累计 IC) | 5 档分组收益单调性 & 上涨概率双轴检验 (Q1 → Q5)
        _facRollingChart.Height = 225;
        _facQHist.Height = 225;
        var pRolling = UiFactory.BentoPane("滚动预测力趋势 (Rolling RankIC)", _txtFacCurveMeta, _facRollingChart);
        var pQuant = UiFactory.BentoPane("5 档分组收益单调性 & 上涨概率递增检验 (Q1 → Q5)", null, _facQHist);
        var rowRolling = new Grid { ColumnDefinitions = new ColumnDefinitions("50*,10,50*") };
        Grid.SetColumn(pRolling, 0); Grid.SetColumn(pQuant, 2);
        rowRolling.Children.Add(pRolling); rowRolling.Children.Add(pQuant);

        // Row 5：多因子相关性热力矩阵 | 已保存因子库（双击评测）
        _facCorrMatrix.Height = 230;
        _gridSavedFac.Height = 230;
        _gridSavedFac.SetColumns(new("名称", 112, kind: GridColKind.Symbol), new("公式表达式", 0, 1, GridColKind.Text));
        _gridSavedFac.RowDoubleClicked += obj =>
        {
            if (obj is SavedFacRow r && !string.IsNullOrWhiteSpace(r.Formula))
            {
                _txtFacName.Text = r.Name;
                _txtFacFormula.Text = r.Formula;
                _txtSimFormula.Text = r.Formula;
                _facScrollViewer?.ScrollToHome();
                _host.Notify($"已载入因子「{r.Name}」，正在执行全维体检评测…");
                _ = EvaluateFactorAsync(true);
            }
        };
        var bDel = new Button { Content = "删除", Classes = { "icon-btn" }, FontSize = 11, Padding = new Thickness(6, 2) };
        bDel.Click += async (_, _) => await DeleteSavedFactorAsync();
        var pCorrMat = UiFactory.BentoPane("多因子相关性热力矩阵", null, _facCorrMatrix);
        var pSaved = UiFactory.BentoPane("内置与历史因子库（双击评测）", bDel, _gridSavedFac);
        var rowBottom = new Grid { ColumnDefinitions = new ColumnDefinitions("54*,10,46*") };
        Grid.SetColumn(pCorrMat, 0); Grid.SetColumn(pSaved, 2);
        rowBottom.Children.Add(pCorrMat); rowBottom.Children.Add(pSaved);

        var contentStack = new StackPanel { Spacing = 10, Margin = new Thickness(8, 8, 12, 14) };
        contentStack.Children.Add(presetRow);
        contentStack.Children.Add(inputGrid);
        contentStack.Children.Add(new Border { Classes = { "bento-pane" }, Padding = new Thickness(12, 7), Child = _txtFacDiag });
        contentStack.Children.Add(rowCompass);
        contentStack.Children.Add(rowDiag4D);
        contentStack.Children.Add(rowDist);
        contentStack.Children.Add(rowRolling);
        contentStack.Children.Add(rowBottom);

        _facScrollViewer = new ScrollViewer { Content = contentStack };
        return _facScrollViewer;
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
        var dateGroup = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 6, VerticalAlignment = VerticalAlignment.Center };
        dateGroup.Children.Add(new TextBlock { Text = "回测区间", FontSize = 11.5, Classes = { "muted" }, VerticalAlignment = VerticalAlignment.Center });
        dateGroup.Children.Add(_dpSimStart);
        dateGroup.Children.Add(new TextBlock { Text = "至", FontSize = 11, Classes = { "caption" }, VerticalAlignment = VerticalAlignment.Center });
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
            var qb = new Button { Content = lbl, Classes = { "ghost" }, Padding = new Thickness(8, 4), FontSize = 11 };
            int? cm = m; bool cy = ytd;
            qb.Click += (_, _) => ApplyQuickRange(cm, cy);
            dateGroup.Children.Add(qb);
        }

        var actGroup = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 6, VerticalAlignment = VerticalAlignment.Center };
        var bRun = new Button { Content = "运行两阶段回测", Classes = { "primary" }, Padding = new Thickness(12, 5) };
        bRun.Click += async (_, _) => await RunQuickSimAsync(true);
        var bAiDiag = new Button { Content = "AI 深度诊断", Classes = { "ghost" }, Padding = new Thickness(10, 5) };
        bAiDiag.Click += async (_, _) => await RunLlmDiagnoseAsync();
        var bDeploy = new Button { Content = "部署至影子盘", Classes = { "success" }, Padding = new Thickness(10, 5) };
        bDeploy.Click += async (_, _) => await DeployShadowAsync();
        actGroup.Children.Add(bRun); actGroup.Children.Add(bAiDiag); actGroup.Children.Add(bDeploy);

        var row2 = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
        Grid.SetColumn(dateGroup, 0); Grid.SetColumn(actGroup, 1);
        row2.Children.Add(dateGroup); row2.Children.Add(actGroup);

        var paramCard = new Border
        {
            Classes = { "bento-pane" },
            Padding = new Thickness(12, 9),
            Child = new StackPanel { Spacing = 8, Children = { row1, row2 } },
        };

        var kpis = FourKpiRow(
            UiFactory.KpiGlassCard("Stage A 理论无摩擦", _simA),
            UiFactory.KpiGlassCard("Stage B 实盘仿真", _simB, _simCost),
            UiFactory.KpiGlassCard("仿真夏普 / 回撤", _simSh, _simDd),
            UiFactory.KpiGlassCard("实盘准入门禁", _simGate));

        var diagCard = new Border { Classes = { "bento-pane" }, Padding = new Thickness(12, 7), Child = _txtSimDiag };

        _gridSimWf.SetColumns(new("摩擦成本项", 0, 1, GridColKind.Text), new("收益拖累", 94, kind: GridColKind.Pnl));
        _gridSimFolds.SetColumns(
            new("折次 / 市场状态", 0, 1, GridColKind.Symbol),
            new("收益", 74, kind: GridColKind.Pnl),
            new("夏普", 60, kind: GridColKind.Pnl),
            new("最大回撤", 68, kind: GridColKind.Numeric));

        var tables = new Grid
        {
            ColumnDefinitions = { UiFactory.ColStar(34, 200), UiFactory.ColFixed(8), UiFactory.ColStar(30, 190), UiFactory.ColFixed(8), UiFactory.ColStar(36, 220) },
        };
        var pWfBar = UiFactory.BentoPane("Reality Gap 摩擦成本双向瀑布", null, _simWaterfallBars);
        var pFoldHist = UiFactory.BentoPane("Walk-Forward 样本外折验柱图 (%)", null, _simFoldHist);
        var pFolds = UiFactory.BentoPane("折验与市场体制拆解明细", null, _gridSimFolds);
        var spT1 = UiFactory.BentoSplitCol(8);
        var spT2 = UiFactory.BentoSplitCol(8);
        Grid.SetColumn(pWfBar, 0); Grid.SetColumn(spT1, 1); Grid.SetColumn(pFoldHist, 2); Grid.SetColumn(spT2, 3); Grid.SetColumn(pFolds, 4);
        tables.Children.Add(pWfBar); tables.Children.Add(spT1); tables.Children.Add(pFoldHist); tables.Children.Add(spT2); tables.Children.Add(pFolds);

        var body = new Grid
        {
            RowDefinitions = { UiFactory.RowStar(52, 190), UiFactory.RowFixed(8), UiFactory.RowStar(48, 180) },
        };
        var pChart = UiFactory.BentoPane("Stage A 理论净值 vs Stage B 高保真仿真曲线", _txtSimCurveMeta, _simChart);
        var spB = UiFactory.BentoSplitRow(8);
        Grid.SetRow(pChart, 0); Grid.SetRow(spB, 1); Grid.SetRow(tables, 2);
        body.Children.Add(pChart); body.Children.Add(spB); body.Children.Add(tables);

        var root = new Grid { RowDefinitions = new RowDefinitions("Auto,8,Auto,6,Auto,8,*"), Margin = new Thickness(8) };
        Grid.SetRow(paramCard, 0); Grid.SetRow(kpis, 2); Grid.SetRow(diagCard, 4); Grid.SetRow(body, 6);
        root.Children.Add(paramCard); root.Children.Add(kpis); root.Children.Add(diagCard); root.Children.Add(body);
        return root;
    }

    private Control BuildRegimeAndFootprintPane()
    {
        // 左栏：HMM 体制 Hero + 4 指标 + 4 体制表 + 4x4 矩阵
        var heroTop = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,12,*,Auto") };
        var midInfo = new StackPanel { Spacing = 4, VerticalAlignment = VerticalAlignment.Center };
        midInfo.Children.Add(_txtRegNote);
        midInfo.Children.Add(_progRegProb);
        var bReg = new Button { Content = "重新识别", Classes = { "ghost" }, Padding = new Thickness(10, 4) };
        bReg.Click += async (_, _) => await LoadRegimeAsync(true);
        Grid.SetColumn(_badgeRegState, 0); Grid.SetColumn(midInfo, 2); Grid.SetColumn(bReg, 3);
        bReg.Margin = new Thickness(10, 0, 0, 0);
        heroTop.Children.Add(_badgeRegState); heroTop.Children.Add(midInfo); heroTop.Children.Add(bReg);

        var regKpis = FourKpiRow(
            UiFactory.KpiGlassCard("当前体制置信度", _txtRegProb),
            UiFactory.KpiGlassCard("年化波动 / RV", _kRegVol, _kRegRv),
            UiFactory.KpiGlassCard("平均持续根数", _kRegDur),
            UiFactory.KpiGlassCard("历史年化收益", _kRegRet));

        var heroBox = new StackPanel { Spacing = 8 };
        heroBox.Children.Add(new Border { Classes = { "bento-pane" }, Padding = new Thickness(12, 10), Child = heroTop });
        heroBox.Children.Add(regKpis);

        _gridRegStats.SetColumns(
            new("市场体制", 86, kind: GridColKind.Symbol),
            new("占比", 64, kind: GridColKind.Numeric),
            new("年化波动", 72, kind: GridColKind.Numeric),
            new("年化收益", 0, 1, GridColKind.Pnl),
            new("单根胜率", 68, kind: GridColKind.Numeric));

        _gridRegMat.SetColumns(
            new("当前 \\ 下期", 84, kind: GridColKind.Symbol),
            new("上升", 0, 1, GridColKind.Numeric),
            new("下跌", 0, 1, GridColKind.Numeric),
            new("震荡", 0, 1, GridColKind.Numeric),
            new("高波", 0, 1, GridColKind.Numeric));

        var leftCol = new Grid
        {
            RowDefinitions = { new RowDefinition(GridLength.Auto), UiFactory.RowFixed(8), UiFactory.RowStar(48, 150), UiFactory.RowFixed(8), UiFactory.RowStar(52, 160) },
        };
        var pStats = UiFactory.BentoPane("4 体制历史表现对比", null, _gridRegStats);
        var pMat = UiFactory.BentoPane("HMM 4×4 状态转移概率热力矩阵", null, _regMatrixHeatmap);
        var spL = UiFactory.BentoSplitRow(8);
        Grid.SetRow(heroBox, 0); Grid.SetRow(pStats, 2); Grid.SetRow(spL, 3); Grid.SetRow(pMat, 4);
        leftCol.Children.Add(heroBox); leftCol.Children.Add(pStats); leftCol.Children.Add(spL); leftCol.Children.Add(pMat);

        // 右栏：上 Footprint 收盘价 vs POC 曲线 + 下 Volume Profile 筹码柱图 & 筹码明细双联
        _gridFp.SetColumns(
            new("时间", 104, kind: GridColKind.Text),
            new("收盘价", 82, kind: GridColKind.Numeric),
            new("POC", 82, kind: GridColKind.Numeric),
            new("净 Delta", 0, 1, GridColKind.Pnl));

        var rightBot = new Grid
        {
            ColumnDefinitions = { UiFactory.ColStar(46, 180), UiFactory.ColFixed(8), UiFactory.ColStar(54, 200) },
        };
        var pVp = UiFactory.BentoPane("Volume Profile 筹码分布", _txtVpMeta, _vpBars);
        var pFpTbl = UiFactory.BentoPane("最新 24 根筹码柱明细", null, _gridFp);
        var spRb = UiFactory.BentoSplitCol(8);
        Grid.SetColumn(pVp, 0); Grid.SetColumn(spRb, 1); Grid.SetColumn(pFpTbl, 2);
        rightBot.Children.Add(pVp); rightBot.Children.Add(spRb); rightBot.Children.Add(pFpTbl);

        var rightCol = new Grid
        {
            RowDefinitions = { UiFactory.RowStar(50, 180), UiFactory.RowFixed(8), UiFactory.RowStar(50, 180) },
        };
        var pFpChart = UiFactory.BentoPane("筹码分布 Footprint（收盘价 vs POC 筹码峰）", _txtFpMeta, _fpChart);
        var spR = UiFactory.BentoSplitRow(8);
        Grid.SetRow(pFpChart, 0); Grid.SetRow(spR, 1); Grid.SetRow(rightBot, 2);
        rightCol.Children.Add(pFpChart); rightCol.Children.Add(spR); rightCol.Children.Add(rightBot);

        var body = new Grid
        {
            ColumnDefinitions = { UiFactory.ColStar(50, 340), UiFactory.ColFixed(8), UiFactory.ColStar(50, 340) },
            Margin = new Thickness(8),
        };
        var spC = UiFactory.BentoSplitCol(8);
        Grid.SetColumn(leftCol, 0); Grid.SetColumn(spC, 1); Grid.SetColumn(rightCol, 2);
        body.Children.Add(leftCol); body.Children.Add(spC); body.Children.Add(rightCol);
        return body;
    }

    private Control BuildStrategiesPane()
    {
        // 顶栏参数控制 + 一键运行 CTA
        var ctaCtrl = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8, VerticalAlignment = VerticalAlignment.Center };
        ctaCtrl.Children.Add(new TextBlock { Text = "再平衡机制", FontSize = 11.5, Classes = { "muted" }, VerticalAlignment = VerticalAlignment.Center });
        ctaCtrl.Children.Add(_cmbCtaRebal);
        ctaCtrl.Children.Add(new TextBlock { Text = "趋势响应函数", FontSize = 11.5, Classes = { "muted" }, VerticalAlignment = VerticalAlignment.Center });
        ctaCtrl.Children.Add(_cmbCtaTrend);
        var bCta = new Button { Content = "运行 CTA 组合回测", Classes = { "primary" }, Padding = new Thickness(12, 5) };
        bCta.Click += async (_, _) => await RunCtaAsync();
        ctaCtrl.Children.Add(bCta);
        var ctaToolbar = new Border { Classes = { "bento-pane" }, Padding = new Thickness(12, 8), Child = ctaCtrl };

        // Row 1：前 80% 样本内研发区 vs 后 20% 硬锁样本外盲测 OOS 双主卡（1:1 复刻图 5 顶部）
        var row8020 = new Grid { ColumnDefinitions = new ColumnDefinitions("*,10,*") };
        var pIs80 = new Border { Classes = { "bento-pane" }, Padding = new Thickness(14, 12), Child = _ctaIs80Card };
        var pOos20 = new Border { Classes = { "bento-pane" }, Padding = new Thickness(14, 12), Child = _ctaOos20Card };
        Grid.SetColumn(pIs80, 0); Grid.SetColumn(pOos20, 2);
        row8020.Children.Add(pIs80); row8020.Children.Add(pOos20);

        // Row 2：专业 vs 业余鸿沟三级对照表 | 单标的 vs 多资产 vs 联合全池实证对照表（复刻图 5 下半）
        var rowCompare = new Grid { ColumnDefinitions = new ColumnDefinitions("*,10,*") };
        var pTier = UiFactory.BentoPane("专业 vs 业余鸿沟：裸信号 → 数学风险桥 → 实盘仿真（三级对照）", null, new Border { Padding = new Thickness(12, 10), Child = _ctaThreeTierBox });
        var pBench = UiFactory.BentoPane("单标的 vs 多资产 vs 截面×CTA 联合全池（实证对照）", null, new Border { Padding = new Thickness(12, 10), Child = _ctaBenchBox });
        Grid.SetColumn(pTier, 0); Grid.SetColumn(pBench, 2);
        rowCompare.Children.Add(pTier); rowCompare.Children.Add(pBench);

        // Row 3：纯数学 CTA 三级净值曲线（黄线=裸信号 · 绿线=+数学风险桥 · 蓝线=+实盘仿真 · 右侧淡影=20% 盲测 OOS）
        _ctaChart.Height = 250;
        var pCtaChart = UiFactory.BentoPane("纯数学 CTA 三级净值曲线（黄=裸信号 · 绿=+数学风险桥 · 蓝=+实盘仿真 · 阴影=20% OOS）", null, _ctaChart);

        // Row 4：LLM 大模型科研审稿官诊断书卡片（复刻图 6 中部）
        var btnLlmBook = new Button { Content = "生成 / 刷新 LLM 大模型诊断书", Classes = { "primary" }, Padding = new Thickness(12, 5), FontSize = 11.5 };
        btnLlmBook.Click += async (_, _) => await GenerateCtaLlmReviewAsync();
        var pLlmBook = UiFactory.BentoPane("LLM 大模型科研审稿官诊断书（只读辅助分析 · 严禁替代数学下单）", btnLlmBook, new Border { Padding = new Thickness(14, 10), Child = _ctaLlmDiagTxt });

        // Row 5：实盘损耗拆解 & 四大支柱卡 | 4 种市场状态分账表 + 4 格结论卡（复刻图 7）
        var rowBottomAudit = new Grid { ColumnDefinitions = new ColumnDefinitions("*,10,*") };
        var pCost = UiFactory.BentoPane("实盘损耗拆解 & 四大数学风控支柱", null, new Border { Padding = new Thickness(12, 10), Child = _ctaCostPillarsBox });
        var pReg = UiFactory.BentoPane("纯数学 CTA · 4 种市场状态分账表", null, new Border { Padding = new Thickness(12, 10), Child = _ctaRegimeBox });
        Grid.SetColumn(pCost, 0); Grid.SetColumn(pReg, 2);
        rowBottomAudit.Children.Add(pCost); rowBottomAudit.Children.Add(pReg);

        // Row 6：全量策略目录（内置数学策略 + 自定义 .py 插件）
        _gridStrats.Height = 260;
        _gridStrats.SetColumns(
            new("策略 ID", 200, kind: GridColKind.Symbol),
            new("策略名称", 220, kind: GridColKind.Text),
            new("来源", 92, kind: GridColKind.Badge, align: GridColAlign.Center),
            new("说明", 0, 1, GridColKind.Text));

        var stratBtns = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 6 };
        var bTpl = new Button { Content = "标准模板", Classes = { "icon-btn" }, FontSize = 11, Padding = new Thickness(7, 2) };
        bTpl.Click += async (_, _) => { var r = await _host.Api.GetAsync("/api/strategies/custom/template"); if (r.Ok) _host.ShowCode("标准 .py 策略模板", r.Data.GetStr("template", "code")); };
        var bSrc = new Button { Content = "查看源码", Classes = { "icon-btn" }, FontSize = 11, Padding = new Thickness(7, 2) };
        bSrc.Click += async (_, _) => await ViewStrategySourceAsync();
        var bUp = new Button { Content = "上传 .py 策略", Classes = { "primary" }, FontSize = 11, Padding = new Thickness(9, 2) };
        bUp.Click += async (_, _) => await UploadStrategyAsync();
        var bDel = new Button { Content = "删除自定义", Classes = { "danger" }, FontSize = 11, Padding = new Thickness(8, 2) };
        bDel.Click += async (_, _) => await DeleteStrategyAsync();
        stratBtns.Children.Add(bTpl); stratBtns.Children.Add(bSrc); stratBtns.Children.Add(bUp); stratBtns.Children.Add(bDel);
        var pStrat = UiFactory.BentoPane("全量策略目录（内置数学策略 + 自定义 .py 插件）", stratBtns, _gridStrats);

        var stack = new StackPanel { Spacing = 10, Margin = new Thickness(8, 8, 12, 14) };
        stack.Children.Add(ctaToolbar);
        stack.Children.Add(row8020);
        stack.Children.Add(rowCompare);
        stack.Children.Add(pCtaChart);
        stack.Children.Add(pLlmBook);
        stack.Children.Add(rowBottomAudit);
        stack.Children.Add(pStrat);
        return new ScrollViewer { Content = stack };
    }

    private Control BuildAiDispatcherPane()
    {
        // ─── Row 1：顶部主控制条 + 横向可视化 7 阶段流程步骤轨（彻底告别干瘪黑表格） ───
        var ctrlLeft = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 10, VerticalAlignment = VerticalAlignment.Center };
        ctrlLeft.Children.Add(_badgeDispState);
        ctrlLeft.Children.Add(_txtDispMode);
        var ctrlRight = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 6, VerticalAlignment = VerticalAlignment.Center };
        _btnDispAuto.Click += async (_, _) => await ToggleDispatcherAutoAsync();
        var bDiag = new Button { Content = "模型诊断", Classes = { "ghost" }, Padding = new Thickness(10, 4) };
        bDiag.Click += async (_, _) => await LlmDiagnoseAsync();
        var bRunAi = new Button { Content = "触发一轮 AI 调度", Classes = { "primary" }, Padding = new Thickness(12, 4) };
        bRunAi.Click += async (_, _) => await RunDispatcherNowAsync();
        ctrlRight.Children.Add(_btnDispAuto); ctrlRight.Children.Add(bDiag); ctrlRight.Children.Add(bRunAi);
        var topHdr = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
        Grid.SetColumn(ctrlLeft, 0); Grid.SetColumn(ctrlRight, 1);
        topHdr.Children.Add(ctrlLeft); topHdr.Children.Add(ctrlRight);

        var detailStrip = new Border
        {
            CornerRadius = new CornerRadius(7),
            BorderThickness = new Thickness(1),
            Padding = new Thickness(10, 7),
            Child = new StackPanel { Spacing = 2, Children = { _stageDetailTag, _stageDetailTxt } },
        };
        detailStrip.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceSubtleBrush"));
        detailStrip.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));

        var railCard = new Border
        {
            Classes = { "bento-pane" },
            Padding = new Thickness(14, 11),
            Child = new StackPanel { Spacing = 10, Children = { topHdr, _stageRailGrid, detailStrip } },
        };

        // ─── Row 2：4 联宽松玻璃 KPI 卡（零截断） ──────────────────────
        var rowKpis = FourKpiRow(
            UiFactory.KpiGlassCard("进化代数与试验", _txtDispGen, _txtDispTrials),
            UiFactory.KpiGlassCard("20% 样本外盲测", _txtCtaAudit, _txtCtaAuditSub),
            UiFactory.KpiGlassCard("EDFS 过拟合检验", _txtDispEdfs, _txtDispEdfsSub),
            UiFactory.KpiGlassCard("影子盘前向追踪", _txtShadowEq, _txtShadowSteps));

        // ─── Row 3：视觉主焦区 —— 左 策略巡检简报/假设/风控审计 | 右 模拟盘净值曲线 & 控制 ───
        var pCards = UiFactory.BentoPane("自动化策略巡检简报 · 研究假设 · 风控审计", null, _dispCardsPanel);

        var shBtns = new WrapPanel { Orientation = Orientation.Horizontal };
        Button MakeShBtn(string lbl, string cls, Func<Task> fn)
        {
            var b = new Button { Content = lbl, Classes = { cls }, Padding = new Thickness(9, 4), FontSize = 11.5, Margin = new Thickness(0, 0, 6, 4) };
            b.Click += async (_, _) => await fn();
            return b;
        }
        shBtns.Children.Add(MakeShBtn("推演一步", "ghost", () => PostShadowAsync("/api/research/shadow/step", new { }, "推演影子盘…")));
        shBtns.Children.Add(MakeShBtn("一致性审计", "ghost", () => PostShadowAsync("/api/research/shadow/parity-audit", new { }, "执行一致性检查…")));
        shBtns.Children.Add(MakeShBtn("导出候选包", "success", () => PostShadowAsync("/api/research/shadow/promote-candidate", new { note = "Desktop Export", force = false }, "导出实盘候选包…")));
        shBtns.Children.Add(MakeShBtn("暂停 / 恢复", "ghost", () => PostShadowAsync("/api/research/shadow/toggle", new { }, "切换影子盘运行状态…")));

        var shHdr = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), ColumnSpacing = 10 };
        var shLeftInfo = new WrapPanel { Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center };
        _txtShadowRecipe.Margin = new Thickness(0, 0, 8, 2);
        _txtShadowRet.Margin = new Thickness(0, 0, 8, 2);
        _txtShadowDecay.Margin = new Thickness(0, 0, 0, 2);
        shLeftInfo.Children.Add(_txtShadowRecipe);
        shLeftInfo.Children.Add(_txtShadowRet);
        shLeftInfo.Children.Add(_txtShadowDecay);
        Grid.SetColumn(shLeftInfo, 0); Grid.SetColumn(_txtShadowUpd, 1);
        shHdr.Children.Add(shLeftInfo); shHdr.Children.Add(_txtShadowUpd);

        _shadowEqChart.Height = 205;
        var shadowBody = new StackPanel { Spacing = 8, Margin = new Thickness(12, 10) };
        shadowBody.Children.Add(shHdr);
        shadowBody.Children.Add(_txtShadowMeta);
        shadowBody.Children.Add(_shadowEqChart);
        shadowBody.Children.Add(shBtns);
        var pShadow = UiFactory.BentoPane("模拟盘前向净值与一致性检验", null, shadowBody);

        var rowHero = new Grid { ColumnDefinitions = new ColumnDefinitions("54*,10,46*") };
        Grid.SetColumn(pCards, 0); Grid.SetColumn(pShadow, 2);
        rowHero.Children.Add(pCards); rowHero.Children.Add(pShadow);

        // ─── Row 4：左 动态 4 梯队因子进化（自动撑满卡片零留白，右键置顶/剔除/复活） | 右 算力占比 + 实盘候选队列 ───
        _gridAsymFactors.MinHeight = 320;
        _gridAsymFactors.VerticalAlignment = VerticalAlignment.Stretch;
        _gridAsymFactors.SetColumns(
            new("因子名称", 136, kind: GridColKind.Symbol),
            new("梯队", 56, kind: GridColKind.Badge, align: GridColAlign.Center),
            new("配额 / 权", 104, kind: GridColKind.Numeric),
            new("IS RankIC / IR", 112, kind: GridColKind.Pnl),
            new("PSI / HL", 94, kind: GridColKind.Numeric),
            new("调度诊断（右键干预）", 0, 1, GridColKind.Text));
        AttachAsymFactorMenu();

        var asymGrid = new Grid { RowDefinitions = new RowDefinitions("Auto,Auto,*"), RowSpacing = 6, Margin = new Thickness(10, 8) };
        var asymTopRow = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
        asymTopRow.Children.Add(_txtAsymSummary);
        var asymBarBox = new Border { CornerRadius = new CornerRadius(3), ClipToBounds = true, Child = _asymBarGrid };
        Grid.SetRow(asymTopRow, 0);
        Grid.SetRow(asymBarBox, 1);
        Grid.SetRow(_gridAsymFactors, 2);
        asymGrid.Children.Add(asymTopRow);
        asymGrid.Children.Add(asymBarBox);
        asymGrid.Children.Add(_gridAsymFactors);
        var pAsym = UiFactory.BentoPane("动态 4 梯队因子演化池（右键可干预梯队）", null, asymGrid);

        _asymTierBars.Height = 132;
        var pTierBars = UiFactory.BentoPane("4 梯队算力占比分配", null, _asymTierBars);

        _gridShadowCands.MinHeight = 160;
        _gridShadowCands.VerticalAlignment = VerticalAlignment.Stretch;
        _gridShadowCands.SetColumns(
            new("实盘候选包", 0, 1, GridColKind.Text),
            new("前向收益", 78, kind: GridColKind.Pnl),
            new("审批状态", 110, kind: GridColKind.Badge, align: GridColAlign.Center));
        _gridShadowCands.SelectionChanged += obj => _selectedShadowCand = obj as CandRow;
        _gridShadowCands.RowDoubleClicked += obj => { if (obj is CandRow cr) _ = InspectShadowCandidateAsync(cr); };

        var candHdrBtns = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 5, VerticalAlignment = VerticalAlignment.Center };
        var bCandInspect = new Button { Content = "查看配方", Classes = { "ghost" }, Padding = new Thickness(8, 2), FontSize = 11 };
        bCandInspect.Click += async (_, _) =>
        {
            if (_selectedShadowCand == null) { _host.Notify("请先在下方列表单击选中一条候选包", true); return; }
            await InspectShadowCandidateAsync(_selectedShadowCand);
        };
        var bCandApprove = new Button { Content = "审批通过", Classes = { "success" }, Padding = new Thickness(9, 2), FontSize = 11 };
        bCandApprove.Click += async (_, _) => await DecideSelectedShadowCandidateAsync("approve");
        var bCandReject = new Button { Content = "驳回", Classes = { "danger" }, Padding = new Thickness(8, 2), FontSize = 11 };
        bCandReject.Click += async (_, _) => await DecideSelectedShadowCandidateAsync("reject");
        candHdrBtns.Children.Add(bCandInspect); candHdrBtns.Children.Add(bCandApprove); candHdrBtns.Children.Add(bCandReject);
        var pCands = UiFactory.BentoPane("影子盘晋级实盘候选队列（选中或双击审批）", candHdrBtns, _gridShadowCands);

        var rightBotGrid = new Grid { RowDefinitions = new RowDefinitions("Auto,10,*") };
        Grid.SetRow(pTierBars, 0);
        Grid.SetRow(pCands, 2);
        rightBotGrid.Children.Add(pTierBars);
        rightBotGrid.Children.Add(pCands);

        var rowBottom = new Grid { ColumnDefinitions = new ColumnDefinitions("62*,10,38*") };
        Grid.SetColumn(pAsym, 0); Grid.SetColumn(rightBotGrid, 2);
        rowBottom.Children.Add(pAsym); rowBottom.Children.Add(rightBotGrid);

        var stack = new StackPanel { Spacing = 10, Margin = new Thickness(8, 8, 12, 14) };
        stack.Children.Add(railCard);
        stack.Children.Add(rowKpis);
        stack.Children.Add(rowHero);
        stack.Children.Add(rowBottom);
        return new ScrollViewer { Content = stack };
    }

    private void AttachAsymFactorMenu()
    {
        var menu = new ContextMenu();
        menu.Opening += (_, _) =>
        {
            menu.Items.Clear();
            if (_gridAsymFactors.SelectedData is not AsymFacRow f) return;
            void AddAct(string hdr, string act)
            {
                var mi = new MenuItem { Header = hdr };
                mi.Click += async (_, _) => await PostAsymActionAsync(f.Id, act);
                menu.Items.Add(mi);
            }
            if (f.TierRaw == "pruned") AddAct($"复活因子至观察池 ({f.Name})", "revive");
            else
            {
                if (f.TierRaw != "elite") AddAct($"置顶为精英因子 ({f.Name})", "pin_elite");
                AddAct($"剔除因子（算力降 0%）({f.Name})", "prune");
            }
            if (f.ManualOverride) AddAct($"恢复 AI 自动调度 ({f.Name})", "clear");
        };
        _gridAsymFactors.ContextMenu = menu;
        _gridAsymFactors.PointerReleased += (_, e) =>
        {
            if (e.InitialPressMouseButton == MouseButton.Right)
            {
                menu.Open(_gridAsymFactors);
                e.Handled = true;
            }
        };
    }

    private async Task PostAsymActionAsync(string factorId, string action)
    {
        await WithLoaderAsync("提交不公平因子池人工干预…", async () =>
        {
            var res = await _host.Api.PostAsync("/api/research/dispatcher/asymmetric/override", new { factor_id = factorId, action });
            _host.Notify(res.Ok ? "已更新因子梯队干预" : res.Error, !res.Ok);
            await LoadAiDispatcherAsync(true);
        });
    }

    private static Grid FourKpiRow(Border a, Border b, Border c, Border d)
    {
        var g = new Grid { ColumnDefinitions = new ColumnDefinitions("*,8,*,8,*,8,*") };
        Grid.SetColumn(a, 0); Grid.SetColumn(b, 2); Grid.SetColumn(c, 4); Grid.SetColumn(d, 6);
        g.Children.Add(a); g.Children.Add(b); g.Children.Add(c); g.Children.Add(d);
        return g;
    }

    private static StackPanel TinyParam(string label, Control box)
    {
        var sp = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 4, VerticalAlignment = VerticalAlignment.Center, Margin = new Thickness(0, 0, 8, 0) };
        sp.Children.Add(new TextBlock { Text = label, FontSize = 11, Classes = { "caption" }, VerticalAlignment = VerticalAlignment.Center });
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
        return DateTimeOffset.FromUnixTimeSeconds(sec).ToLocalTime().ToString(includeTime ? "MM-dd HH:mm" : "MM-dd");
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
                "cs" => [_csChart, _csIcChart],
                "factor" => [_facChart],
                "sim" => [_simChart],
                "regime" => [_fpChart],
                "cta" => [_ctaChart],
                _ => [],
            };
        foreach (var ch in activeTargets) ch.SetLoading(true, dispText);
        if (activeTargets.Length == 0 && _activeTab is "strategies" or "ai") _loaderOverlay.IsVisible = true;
        _host.SetBusyAction(true, dispText);
        try { await work(); }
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

    private void SwitchTab(string key)
    {
        _activeTab = key;
        foreach (var (k, b) in _tabBtns) UiFactory.SetExclusiveClass(b, "set-nav-active", "set-nav", k == key);
        foreach (var (k, p) in _tabPanes) p.IsVisible = k == key;
        if (_tabPanes.TryGetValue(key, out var pane))
        {
            if (pane is Control c) MotionEngine.PlayTabCrossFade(c, 10);
            if (pane is Visual pVis) LocaleService.ApplyToTree(pVis);
        }
        _ = LoadActiveTabAsync(forceRefresh: false);
    }

    public void ApplyTheme(bool isLight, bool isGlass = true)
    {
        foreach (var ch in new[] { _csChart, _csIcChart, _facChart, _simChart, _fpChart, _ctaChart, _shadowEqChart })
        {
            ch.IsGlassBackdrop = isGlass;
            ch.IsLightTheme = isLight;
        }
        _csScoreBars.IsLightTheme = isLight;
        _facRadar.IsLightTheme = isLight;
        _facRollingChart.IsLightTheme = isLight;
        _facQHist.IsLightTheme = isLight;
        _facDistHist.IsLightTheme = isLight;
        _facAcfChart.IsLightTheme = isLight;
        _facCorrMatrix.IsLightTheme = isLight;
        _simWaterfallBars.IsLightTheme = isLight;
        _simFoldHist.IsLightTheme = isLight;
        _regMatrixHeatmap.IsLightTheme = isLight;
        _vpBars.IsLightTheme = isLight;
        _asymTierBars.IsLightTheme = isLight;
        _instPanel.ApplyTheme(isLight);
        _timeMachine.ApplyTheme(isLight, isGlass);
        _mcPanel.ApplyTheme(isLight);
    }

    public void ApplyFont(string cssFont)
    {
        foreach (var ch in new[] { _csChart, _csIcChart, _facChart, _simChart, _fpChart, _ctaChart, _shadowEqChart }) ch.ApplyFont(cssFont);
    }

    public Task RefreshAsync(bool silent = false) => LoadActiveTabAsync(forceRefresh: !silent);

    private async Task LoadActiveTabAsync(bool forceRefresh)
    {
        _ = RefreshWarehouseBadgeAsync(forceRefresh);
        switch (_activeTab)
        {
            case "rigor": await _rigorPanel.RefreshAsync(forceRefresh); break;
            case "cross": await LoadCsAsync(forceRefresh); break;
            case "factors":
                await LoadSavedFactorsAsync(forceRefresh);
                await EvaluateFactorAsync(forceRefresh);
                break;
            case "backtest": await RunQuickSimAsync(forceRefresh); break;
            case "status":
                await LoadRegimeAsync(forceRefresh);
                await LoadFootprintAsync(forceRefresh);
                await LoadFeaturesVpAsync(forceRefresh);
                break;
            case "strategies":
                await LoadStrategiesAsync(forceRefresh);
                if (forceRefresh || !_ctaAutoRan) { _ctaAutoRan = true; await RunCtaAsync(); }
                break;
            case "ai": await LoadAiDispatcherAsync(forceRefresh); break;
            case "institutional": await _instPanel.RefreshAsync(forceRefresh); break;
            case "montecarlo": await _mcPanel.RefreshAsync(forceRefresh); break;
            case "timemachine": await _timeMachine.LoadHistoryAsync(autoPlay: false); break;
        }
    }

    // ═══════════════════════════════════════════════════════════════════
    // 数据拉取与渲染（100% 对齐真实后端 JSON 契约）
    // ═══════════════════════════════════════════════════════════════════

    private async Task RefreshWarehouseBadgeAsync(bool force)
    {
        string key = $"{Market}|{Interval}";
        if (!force && _whCache.TryGetValue(key, out var cached)) { RenderWhBadge(cached); return; }
        var res = await _host.Api.GetAsync($"/api/research/warehouse/status?market={Uri.EscapeDataString(Market)}&interval={Uri.EscapeDataString(Interval)}");
        if (!res.Ok) return;
        var snap = res.Data.Clone();
        _whCache[key] = snap;
        RenderWhBadge(snap);
    }

    private void RenderWhBadge(JsonElement d)
    {
        string rows = d.GetStr("total_rows", "row_count");
        double? mb = d.GetDouble("db_size_mb");
        var ds = d.GetArr("datasets");
        _txtWhBadge.Text = ds.Count > 0
            ? $"DuckDB · {ds.Count} 标的 · {rows} 行 ({JsonExt.FmtNum(mb, 1)} MB)"
            : $"DuckDB · {rows} 行 ({JsonExt.FmtNum(mb, 1)} MB)";
    }

    private async Task SyncWarehouseAsync()
    {
        await WithLoaderAsync($"正在同步 {Market}/{Interval} 行情数据仓…", async () =>
        {
            var res = await _host.Api.PostAsync("/api/research/warehouse/sync", new { market = Market, interval = Interval, target_bars = Limit, include_derivatives = true });
            _host.Notify(res.Ok ? "数据仓库同步完成" : $"同步失败：{res.Error}", !res.Ok);
            _whCache.Clear(); _csCache.Clear(); _facCache.Clear(); _simCache.Clear(); _regCache.Clear(); _fpCache.Clear();
            DesktopCacheService.ClearByPrefix("res_");
            await RefreshWarehouseBadgeAsync(true);
        });
    }

    private async Task LoadCsAsync(bool force)
    {
        string fid = UiFactory.GetComboTag(_cmbCsFactor, "csmom_vol_adj");
        int hz = int.TryParse(UiFactory.GetComboTag(_cmbCsHorizon, "8"), out int h) ? h : 8;
        string key = $"{Market}|{Interval}|{Limit}|{fid}|{hz}";
        string diskKey = BackgroundWarmupService.ResearchCsKey(Market, Interval, Limit, fid, hz);
        if (!force && _csCache.TryGetValue(key, out var cached)) { RenderCs(cached); return; }

        // 优先从两级持久化缓存秒开上一轮截面分析结果（零坐牢）
        bool renderedStale = false;
        if (!force && DesktopCacheService.TryGet(diskKey, out var diskSnap, out var savedUtc))
        {
            _csCache[key] = diskSnap;
            _lastCsData = diskSnap;
            RenderCs(diskSnap);
            renderedStale = true;
            if ((DateTime.UtcNow - savedUtc) < TimeSpan.FromMinutes(15))
                return;
            _txtCsGuide.Text = $"{DesktopCacheService.FormatAgeBadge(savedUtc)} · " + LocaleService.T("后台静默更新中…", "Refreshing in background...");
        }

        async Task FetchAsync()
        {
            var res = await _host.Api.PostAsync("/api/research/cross-sectional", new { market = Market, interval = Interval, limit = Limit, factor_id = fid, forward_horizon = hz, oos_ratio = 0.2 }, timeoutSec: 120);
            if (!res.Ok)
            {
                if (!renderedStale) _txtCsGuide.Text = LocaleService.T($"截面计算失败：{res.Error}", $"Cross-section failed: {res.Error}");
                return;
            }
            var snap = res.Data.Clone();
            _csCache[key] = snap;
            _lastCsData = snap;
            DesktopCacheService.Set(diskKey, snap);
            RenderCs(snap);
        }

        if (renderedStale) _ = FetchAsync();
        else await WithLoaderAsync("计算截面因子与 20% OOS 收益曲线…", FetchAsync, _csChart, _csIcChart);
    }

    private void RenderCs(JsonElement d)
    {
        var sum = d.GetObj("summary");
        var meta = d.GetObj("data_meta");
        double? oosIc = sum.GetDouble("oos_mean_ic");
        double? oosSh = sum.GetDouble("ls_sharpe_oos");
        _csIc.Text = JsonExt.FmtNum(oosIc, 4);
        _csIc.Foreground = new SolidColorBrush(Color.Parse((oosIc ?? 0) >= 0 ? "#22C55E" : "#EF4444"));
        _csIsIc.Text = $"IS {JsonExt.FmtNum(sum.GetDouble("is_mean_ic"), 4)} · t={JsonExt.FmtNum(sum.GetDouble("is_t_stat"), 2)}";
        _csSharpe.Text = JsonExt.FmtNum(oosSh, 2);
        _csSharpe.Foreground = new SolidColorBrush(Color.Parse((oosSh ?? 0) >= 0 ? "#22C55E" : "#EF4444"));
        _csPosRate.Text = $"OOS 胜率 {JsonExt.FmtNum(sum.GetDouble("oos_pos_rate_pct"), 1)}%";
        _csRet.Text = $"{JsonExt.FmtPct(sum.GetDouble("ls_total_ret_pct"))} / {JsonExt.FmtPct(sum.GetDouble("cta_top_total_ret_pct"))}";
        _csTurn.Text = $"换手 {JsonExt.FmtNum((sum.GetDouble("cta_top_avg_turnover") ?? 0) * 100, 1)}%";
        _csGrade.Text = $"{d.GetStr("universe_size")} 标的 · {d.GetStr("direction")}";
        _csSource.Text = meta.GetStrOr("source", "DuckDB L3");
        string guide = d.GetStr("capital_guidance_cn");
        if (!string.IsNullOrEmpty(guide)) _txtCsGuide.Text = guide;

        var curves = d.GetArr("curves");
        var gpVals = new List<double>(curves.Count);
        var lsVals = new List<double>(curves.Count);
        var ctaVals = new List<double>(curves.Count);
        var lbls = new List<string>(curves.Count);
        int oosIdx = -1;
        for (int i = 0; i < curves.Count; i++)
        {
            var pt = curves[i];
            if (oosIdx < 0 && pt.GetBool(false, "is_oos")) oosIdx = i;
            lsVals.Add(pt.GetDouble("ls_eq") ?? 1.0);
            gpVals.Add(pt.GetDouble("gp_ls_eq") ?? pt.GetDouble("ls_eq") ?? 1.0);
            ctaVals.Add(pt.GetDouble("cta_top_eq") ?? 1.0);
            lbls.Add(FmtUnix(pt.GetDouble("t"), Interval != "1d"));
        }
        _csChart.SetData(curves.Count >= 2 ? [
            new ChartSeries("GP-2013 多空", Color.Parse("#38BDF8"), gpVals, FillArea: true),
            new ChartSeries("标准多空", Color.Parse("#22C55E"), lsVals),
            new ChartSeries("CTA Top", Color.Parse("#EAB308"), ctaVals),
        ] : [], lbls, oosIdx);

        // 滚动截面 IC 与累计 IC 双曲线（对齐后端 rolling_cs_ic 字段，兼容 ic_series）
        var icSer = d.GetArr("rolling_cs_ic");
        if (icSer.Count == 0) icSer = d.GetArr("ic_series");
        var icVals = new List<double>(icSer.Count);
        var cumIcVals = new List<double>(icSer.Count);
        var icLbls = new List<string>(icSer.Count);
        int icOos = -1;
        for (int i = 0; i < icSer.Count; i++)
        {
            var pt = icSer[i];
            if (icOos < 0 && pt.GetBool(false, "is_oos")) icOos = i;
            icVals.Add(pt.GetDouble("ic") ?? 0);
            cumIcVals.Add(pt.GetDouble("cum_ic") ?? 0);
            icLbls.Add(FmtUnix(pt.GetDouble("t"), Interval != "1d"));
        }
        _csIcChart.SetData(icSer.Count >= 2 ? [
            new ChartSeries("累计 IC", Color.Parse("#38BDF8"), cumIcVals, FillArea: true),
            new ChartSeries("单期 IC", Color.Parse("#22C55E"), icVals),
        ] : [], icLbls, icOos);

        var ranks = d.GetArr("latest_ranking").Select((r, idx) =>
        {
            double sc = r.GetDouble("factor_score") ?? 0;
            return new CsRankRow($"#{idx + 1}", r.GetStr("symbol"), JsonExt.FmtNum(sc, 3),
                JsonExt.FmtNum(r.GetDouble("tsmom"), 3), JsonExt.FmtNum(r.GetDouble("ofi"), 3), JsonExt.FmtPx(r.GetDouble("last_price")), sc);
        }).ToList();
        _gridCsRanks.SetRows(ranks, r => [r.Rank, r.Sym, r.Score, r.Tsmom, r.Ofi, r.Price], r => (0, r.RawScore >= 0 ? 1 : -1));

        // 截面 Top5 + Bottom5 多空得分双向柱图
        var barList = ranks.Take(5).Concat(ranks.Count > 5 ? ranks.TakeLast(Math.Min(5, ranks.Count - 5)) : [])
            .Select(r => new MetricBarItem(r.Sym, r.RawScore, r.Score)).ToList();
        _csScoreBars.SetItems(barList);

        var leads = d.GetArr("leaderboard").Select(r =>
        {
            double oic = r.GetDouble("oos_mean_ic") ?? 0;
            return new CsLeaderRow(r.GetStr("name_cn", "id"), JsonExt.FmtNum(r.GetDouble("is_mean_ic"), 4),
                JsonExt.FmtNum(oic, 4), $"{JsonExt.FmtNum(r.GetDouble("oos_pos_rate_pct"), 1)}%", oic);
        }).ToList();
        _gridCsLeader.SetRows(leads, r => [r.Name, r.IsIc, r.OosIc, r.Win], r => (0, r.RawOos >= 0 ? 1 : -1));
    }

    private async Task EvaluateFactorAsync(bool force)
    {
        string formula = (_txtFacFormula.Text ?? "").Trim();
        if (string.IsNullOrEmpty(formula)) return;
        string key = $"{Market}|{Symbol}|{Interval}|{Limit}|{formula}";
        string diskKey = BackgroundWarmupService.ResearchFacKey(Market, Symbol, Interval, Limit, formula, 8);
        if (!force && _facCache.TryGetValue(key, out var cached)) { RenderFactorEval(cached); return; }

        bool renderedStale = false;
        if (!force && DesktopCacheService.TryGet(diskKey, out var diskSnap, out var savedUtc))
        {
            _facCache[key] = diskSnap;
            _lastFacEval = diskSnap;
            RenderFactorEval(diskSnap);
            renderedStale = true;
            if ((DateTime.UtcNow - savedUtc) < TimeSpan.FromMinutes(15))
                return;
        }

        async Task FetchAsync()
        {
            var res = await _host.Api.PostAsync("/api/research/factor/evaluate", new { market = Market, symbol = Symbol, interval = Interval, formula, limit = Limit }, timeoutSec: 120);
            if (!res.Ok) { if (!renderedStale) _txtFacDiag.Text = LocaleService.T($"因子评测失败：{res.Error}", $"Factor eval failed: {res.Error}"); return; }
            var snap = res.Data.Clone();
            _facCache[key] = snap;
            _lastFacEval = snap;
            DesktopCacheService.Set(diskKey, snap);
            RenderFactorEval(snap);
        }

        if (renderedStale) _ = FetchAsync();
        else
        {
            _txtFacDiag.Text = LocaleService.T("正在评测因子 RankIC、五分位单调性与跨市场体制稳健性…", "Evaluating Factor RankIC, Quintiles & Regime Robustness...");
            await WithLoaderAsync("评测因子 RankIC / 五分位与分域体检…", FetchAsync);
        }
    }

    private void RenderFactorEval(JsonElement d)
    {
        var met = d.GetObj("metrics");
        var comp = d.GetObj("compass");
        var rec = d.GetObj("recommendation");
        var life = d.GetObj("lifecycle");
        var risk = d.GetObj("risk_layer");
        var corr = d.GetObj("correlation_profile");

        // 1. 综合体检罗盘 (0-100) 雷达图
        double compScore = comp.GetDouble("score") ?? rec.GetDouble("quality_score") ?? d.GetDouble("overall_score") ?? 0;
        _facCompassScore.Text = $"{compScore:F1}";
        string verdict = comp.GetStrOr("verdict_cn", rec.GetStrOr("action_label_cn", "已评测"));
        string vHex = compScore >= 65 ? "#22C55E" : (compScore >= 45 ? "#F59E0B" : "#EF4444");
        _facCompassBadgeTxt.Text = verdict;
        _facCompassBadgeTxt.Foreground = new SolidColorBrush(Color.Parse(vHex));
        _facCompassBadge.Background = new SolidColorBrush(Color.Parse("#22" + vHex[1..]));

        var radarAxes = new List<RadarAxisItem>();
        foreach (var ax in comp.GetArr("axes"))
            radarAxes.Add(new RadarAxisItem(ax.GetStr("label_cn", "label_en", "key"), ax.GetDouble("score") ?? 0));
        if (radarAxes.Count == 0)
        {
            radarAxes.AddRange([
                new("预测力", Math.Min(100, Math.Abs(met.GetDouble("rank_ic") ?? 0) * 1200)),
                new("稳定性", Math.Min(100, Math.Abs(met.GetDouble("rank_ic_ir") ?? 0) * 60)),
                new("胜率一致", Math.Clamp((met.GetDouble("hit_rate_monotonicity") ?? 0.5) * 100, 0, 100)),
                new("分层单调", Math.Clamp(Math.Abs(met.GetDouble("long_short_bps") ?? 0) * 5, 0, 100)),
                new("低换手度", Math.Clamp(100 - (risk.GetDouble("estimated_turnover_pct") ?? 50), 0, 100)),
                new("抗极端性", Math.Clamp(100 - Math.Abs(risk.GetDouble("tail_kurtosis") ?? 3) * 10, 0, 100)),
            ]);
        }
        _facRadar.SetData(radarAxes, compScore);

        // 2. 核心体检成绩单 8 格 + 4 市场状态徽章
        double ic = met.GetDouble("ic") ?? 0;
        double rankIc = met.GetDouble("rank_ic", "ic") ?? d.GetDouble("rank_ic", "ic") ?? 0;
        double icir = met.GetDouble("rank_ic_ir", "ic_ir") ?? 0;
        double neffT = met.GetDouble("neff_t_stat", "t_stat") ?? d.GetDouble("neff_t", "t_stat") ?? 0;
        int neffN = (int)(met.GetDouble("neff", "effective_n") ?? d.GetNum("sample_count", 0));
        double auto1 = met.GetDouble("autocorr_lag1", "autocorr") ?? 0;
        double hitMono = met.GetDouble("hit_rate_monotonicity", "monotonicity") ?? 0;
        double hitSpread = met.GetDouble("hit_rate_spread_pct") ?? 0;
        double lsBps = met.GetDouble("long_short_bps") ?? 0;

        _facM_Ic.Text = $"{(ic >= 0 ? "+" : "")}{ic:F4}";
        _facM_RankIc.Text = $"{(rankIc >= 0 ? "+" : "")}{rankIc:F4}";
        if (rankIc >= 0.03) _facM_RankIc.Foreground = UiFactory.ResBrush("GainBrush", "#22C55E");
        else if (rankIc <= -0.03) _facM_RankIc.Foreground = UiFactory.ResBrush("LossBrush", "#EF4444");
        else _facM_RankIc.ClearValue(TextBlock.ForegroundProperty);
        _facM_Icir.Text = $"{icir:F3}";
        _facM_Neff.Text = neffN > 0 ? $"{neffT:F2} (N={neffN})" : $"{neffT:F2}";
        _facM_Auto.Text = $"{auto1:F3}";
        _facM_HitMono.Text = $"{hitMono:F3}";
        _facM_HitSpread.Text = $"{(hitSpread >= 0 ? "+" : "")}{hitSpread:F1}%";
        _facM_LsBps.Text = $"{(lsBps >= 0 ? "+" : "")}{lsBps:F2} bps";
        _facM_LsBps.Foreground = new SolidColorBrush(Color.Parse(lsBps >= 0 ? "#22C55E" : "#EF4444"));

        _facRegimePills.Children.Clear();
        foreach (var rg in d.GetArr("regime_ic"))
        {
            string rKey = rg.GetStr("regime");
            double ric = rg.GetDouble("rank_ic", "ic") ?? 0;
            int cnt = (int)rg.GetNum("count", 0);
            string dotHex = rKey switch { "trend_up" => "#22C55E", "trend_down" => "#EF4444", "high_vol" => "#F59E0B", _ => "#60A5FA" };
            var pillSp = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 5, VerticalAlignment = VerticalAlignment.Center };
            pillSp.Children.Add(new Avalonia.Controls.Shapes.Ellipse { Width = 6, Height = 6, Fill = new SolidColorBrush(Color.Parse(dotHex)), VerticalAlignment = VerticalAlignment.Center });
            pillSp.Children.Add(new TextBlock { Text = $"{RegimeNameCn(rKey)} {(ric >= 0 ? "+" : "")}{ric:F3} ({cnt})", FontSize = 11, Classes = { "mono" } });
            var pill = new Border { CornerRadius = new CornerRadius(12), BorderThickness = new Thickness(1), Padding = new Thickness(9, 4), Margin = new Thickness(0, 0, 6, 4), Child = pillSp };
            pill.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceSubtleBrush"));
            pill.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
            _facRegimePills.Children.Add(pill);
        }

        // 顶部摘要条
        var sb = new StringBuilder();
        if (!string.IsNullOrEmpty(rec.GetStr("action_label_cn"))) sb.Append($"[{rec.GetStr("action_label_cn")}] ");
        if (!string.IsNullOrEmpty(rec.GetStr("summary_cn"))) sb.Append(rec.GetStr("summary_cn"));
        if (life.GetDouble("half_life_bars") is double hl0) sb.Append($"  |  半衰期 {hl0:F1} 根");
        if (corr.GetDouble("max_abs_corr") is double mc0) sb.Append($"  |  库内最大 |r|={mc0:F2}");
        _txtFacDiag.Text = sb.Length > 0 ? sb.ToString() : "因子全维体检已完成";

        // 3. 四维深度诊断卡（推荐质量总评 / 因子生命周期 / 风控层审计 / 库内正交度）
        Border MiniCell(string k, string v, string? hex = null)
        {
            var sp = new StackPanel { Spacing = 2 };
            sp.Children.Add(new TextBlock { Text = k, FontSize = 10.5, Classes = { "caption" } });
            var vt = new TextBlock { Text = v, FontSize = 13.5, FontWeight = FontWeight.Bold, Classes = { "mono" } };
            if (!string.IsNullOrEmpty(hex)) vt.Foreground = new SolidColorBrush(Color.Parse(hex));
            sp.Children.Add(vt);
            var b = new Border { CornerRadius = new CornerRadius(6), BorderThickness = new Thickness(1), Padding = new Thickness(9, 6), Child = sp };
            b.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceSubtleBrush"));
            b.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
            return b;
        }
        Grid FourCells((string K, string V, string? H) a, (string K, string V, string? H) b, (string K, string V, string? H) c, (string K, string V, string? H) dd)
        {
            var g = new Grid { ColumnDefinitions = new ColumnDefinitions("*,6,*,6,*,6,*") };
            var c0 = MiniCell(a.K, a.V, a.H); Grid.SetColumn(c0, 0);
            var c1 = MiniCell(b.K, b.V, b.H); Grid.SetColumn(c1, 2);
            var c2 = MiniCell(c.K, c.V, c.H); Grid.SetColumn(c2, 4);
            var c3 = MiniCell(dd.K, dd.V, dd.H); Grid.SetColumn(c3, 6);
            g.Children.Add(c0); g.Children.Add(c1); g.Children.Add(c2); g.Children.Add(c3);
            return g;
        }

        // 3.1 推荐质量总评
        _facRecBody.Children.Clear();
        string recTier = rec.GetStrOr("tier", "C").ToUpperInvariant();
        string actLbl = rec.GetStrOr("action_label_cn", "纳入观察");
        _facRecBadgeTxt.Text = $"{recTier} 级 · {actLbl}";
        double qScore = rec.GetDouble("quality_score") ?? compScore;
        double dsrPct = rec.GetDouble("dsr_proxy_pct") ?? 0;
        double retPct = rec.GetDouble("is_oos_retention_pct") ?? 0;
        double orthScore = corr.GetDouble("orthogonality_score") ?? 0;
        _facRecBody.Children.Add(FourCells(
            ("综合推荐分", $"{qScore:F1} / 100", qScore >= 68 ? "#22C55E" : null),
            ("DSR 置信度", $"{dsrPct:F1}%", dsrPct >= 85 ? "#22C55E" : null),
            ("早期→近端保持", $"{retPct:F1}%", retPct >= 60 ? "#22C55E" : "#EF4444"),
            ("库内正交度", $"{orthScore:F1} / 100", orthScore >= 35 ? "#22C55E" : "#EF4444")));
        if (!string.IsNullOrEmpty(rec.GetStr("summary_cn")))
            _facRecBody.Children.Add(new TextBlock { Text = rec.GetStr("summary_cn"), FontSize = 11.5, Classes = { "muted" }, TextWrapping = TextWrapping.Wrap });

        // 3.2 因子生命周期追踪（5 阶段进度条 + 4 格指标 + 4 项门槛检查）
        _facLifeBody.Children.Clear();
        string curStage = life.GetStrOr("stage", "incubating").ToLowerInvariant();
        _facLifeBadgeTxt.Text = life.GetStrOr("stage_label_cn", curStage);
        string stHex = curStage == "promoted" ? "#22C55E" : (curStage is "decaying" or "retired" ? "#EF4444" : "#F59E0B");
        _facLifeBadgeTxt.Foreground = new SolidColorBrush(Color.Parse(stHex));
        _facLifeBadge.Background = new SolidColorBrush(Color.Parse("#22" + stHex[1..]));

        var stagesBar = new Grid { ColumnDefinitions = new ColumnDefinitions("*,4,*,4,*,4,*,4,*") };
        var stageDefs = new[] { ("incubating", "孵化"), ("crowded", "拥挤观察"), ("promoted", "核心晋升"), ("decaying", "衰减告警"), ("retired", "淘汰") };
        for (int i = 0; i < stageDefs.Length; i++)
        {
            bool active = stageDefs[i].Item1 == curStage;
            var sbPill = new Border
            {
                CornerRadius = new CornerRadius(5),
                Padding = new Thickness(4, 4),
                Background = active ? new SolidColorBrush(Color.Parse("#33" + stHex[1..])) : Brushes.Transparent,
                BorderThickness = new Thickness(1),
                BorderBrush = active ? new SolidColorBrush(Color.Parse(stHex)) : UiFactory.ResBrush("BorderSubtleBrush", "#27272A"),
                Child = new TextBlock { Text = stageDefs[i].Item2, FontSize = 11, HorizontalAlignment = HorizontalAlignment.Center, FontWeight = active ? FontWeight.SemiBold : FontWeight.Normal, Foreground = active ? new SolidColorBrush(Color.Parse(stHex)) : UiFactory.ResBrush("TextMutedBrush", "#94A3B8") }
            };
            Grid.SetColumn(sbPill, i * 2);
            stagesBar.Children.Add(sbPill);
        }
        _facLifeBody.Children.Add(stagesBar);
        double earlyIc = life.GetDouble("early_rank_ic") ?? 0;
        double recentIc = life.GetDouble("recent_rank_ic") ?? 0;
        double decRatio = life.GetDouble("decay_ratio") ?? 0;
        double hlBars = life.GetDouble("half_life_bars") ?? 0;
        _facLifeBody.Children.Add(FourCells(
            ("前半段 RankIC", $"{(earlyIc >= 0 ? "+" : "")}{earlyIc:F4}", null),
            ("近半段 RankIC", $"{(recentIc >= 0 ? "+" : "")}{recentIc:F4}", decRatio >= 0.6 ? "#22C55E" : "#EF4444"),
            ("衰减保持比", $"{decRatio:F2}×", decRatio >= 0.6 ? "#22C55E" : "#EF4444"),
            ("信号半衰期", $"{hlBars:F1} 根", null)));
        var gates = life.GetObj("gates");
        var gateWrap = new WrapPanel { Orientation = Orientation.Horizontal };
        void AddGate(bool ok, string txt)
        {
            string gh = ok ? "#22C55E" : "#94A3B8";
            var b = UiFactory.Badge($"{(ok ? "✓" : "·")} {txt}", out _, gh, "#20" + gh[1..]);
            b.Margin = new Thickness(0, 0, 6, 2);
            gateWrap.Children.Add(b);
        }
        AddGate(gates.GetBool(false, "abs_ic_pass"), "|RankIC| ≥ 0.03");
        AddGate(gates.GetBool(false, "neff_t_pass"), "Neff t ≥ 1.6");
        AddGate(gates.GetBool(false, "decay_pass"), "保持率 ≥ 0.6");
        AddGate(gates.GetBool(false, "mono_pass"), "胜率单调 ≥ 0.6");
        _facLifeBody.Children.Add(gateWrap);

        // 3.3 因子风控层审计
        _facRiskBody.Children.Clear();
        string rGrade = risk.GetStrOr("risk_grade", "medium").ToLowerInvariant();
        string rHex = rGrade == "low" ? "#22C55E" : (rGrade == "high" ? "#EF4444" : "#F59E0B");
        _facRiskBadgeTxt.Text = rGrade == "low" ? "低风险耐受" : (rGrade == "high" ? "高摩擦/肥尾警示" : "中等风险");
        _facRiskBadgeTxt.Foreground = new SolidColorBrush(Color.Parse(rHex));
        _facRiskBadge.Background = new SolidColorBrush(Color.Parse("#22" + rHex[1..]));
        double turnPct = risk.GetDouble("estimated_turnover_pct") ?? 0;
        double beBps = risk.GetDouble("break_even_cost_bps") ?? 0;
        double icDd = risk.GetDouble("max_ic_drawdown") ?? 0;
        double kurt = risk.GetDouble("tail_kurtosis") ?? 0;
        _facRiskBody.Children.Add(FourCells(
            ("估算单期换手", $"{turnPct:F1}%", turnPct >= 55 ? "#EF4444" : null),
            ("盈亏平衡摩擦", $"{beBps:F2} bps", beBps >= 8 ? "#22C55E" : null),
            ("累计 IC 最大回撤", $"{icDd:F3}", icDd >= 1.2 ? "#EF4444" : null),
            ("尾部分布峰度", $"{kurt:F2}", kurt >= 6 ? "#EF4444" : null)));
        string wReg = RegimeNameCn(risk.GetStrOr("worst_regime", "range"));
        double wIc = risk.GetDouble("worst_regime_ic") ?? 0;
        _facRiskBody.Children.Add(new TextBlock { Text = $"最弱市场体制：{wReg} ({(wIc >= 0 ? "+" : "")}{wIc:F3}) · {risk.GetStr("risk_note_cn")}", FontSize = 11.5, Classes = { "muted" }, TextWrapping = TextWrapping.Wrap });

        // 3.4 库内相关性与正交度条形图
        _facCorrPeersBody.Children.Clear();
        bool redundant = corr.GetBool(false, "is_redundant");
        double maxAbsC = corr.GetDouble("max_abs_corr") ?? 0;
        string oHex = redundant ? "#EF4444" : "#22C55E";
        _facOrthBadgeTxt.Text = redundant ? $"高相关冗余 (|r|={maxAbsC:F2})" : $"正交独立 (|r|max={maxAbsC:F2})";
        _facOrthBadgeTxt.Foreground = new SolidColorBrush(Color.Parse(oHex));
        _facOrthBadge.Background = new SolidColorBrush(Color.Parse("#22" + oHex[1..]));
        var peers = corr.GetArr("peers");
        foreach (var peer in peers.Take(5))
        {
            double cv = peer.GetDouble("corr") ?? 0;
            string pName = peer.GetStr("name_cn", "name_en", "id");
            string pHex = Math.Abs(cv) >= 0.7 ? "#EF4444" : (cv >= 0 ? "#3B82F6" : "#22C55E");
            var row = new Grid { ColumnDefinitions = new ColumnDefinitions("150,*,52"), ColumnSpacing = 8 };
            row.Children.Add(new TextBlock { Text = pName, FontSize = 11.5, VerticalAlignment = VerticalAlignment.Center, TextTrimming = TextTrimming.CharacterEllipsis });
            var pb = new ProgressBar { Minimum = 0, Maximum = 100, Value = Math.Clamp(Math.Abs(cv) * 100, 3, 100), Height = 6, CornerRadius = new CornerRadius(3), Foreground = new SolidColorBrush(Color.Parse(pHex)), VerticalAlignment = VerticalAlignment.Center };
            Grid.SetColumn(pb, 1); row.Children.Add(pb);
            var vt = new TextBlock { Text = $"{(cv >= 0 ? "+" : "")}{cv:F2}", FontSize = 11.5, FontWeight = FontWeight.SemiBold, Classes = { "mono" }, HorizontalAlignment = HorizontalAlignment.Right, VerticalAlignment = VerticalAlignment.Center };
            if (Math.Abs(cv) >= 0.7) vt.Foreground = UiFactory.ResBrush("LossBrush", "#EF4444");
            Grid.SetColumn(vt, 2); row.Children.Add(vt);
            _facCorrPeersBody.Children.Add(row);
        }
        if (peers.Count == 0)
            _facCorrPeersBody.Children.Add(new TextBlock { Text = "暂无可对比内置预置因子", FontSize = 11.5, Classes = { "muted" } });

        // 4. 24 柱直方图 + 6 分位卡 + 双诊断 + PSI 漂移 + ACF 半衰期衰减曲线
        var distAudit = d.GetObj("distribution_audit");
        if (distAudit.ValueKind == JsonValueKind.Object)
        {
            var st = distAudit.GetObj("stats");
            var psi = distAudit.GetObj("psi");
            var pers = distAudit.GetObj("persistence");

            double p01 = st.GetDouble("p01") ?? 0, p05 = st.GetDouble("p05") ?? 0, p25 = st.GetDouble("p25") ?? 0;
            double p50 = st.GetDouble("p50") ?? 0, p75 = st.GetDouble("p75") ?? 0, p99 = st.GetDouble("p99") ?? 0;
            double iqr = Math.Max(0, p75 - p25);
            double skew = st.GetDouble("skewness") ?? 0, kurtD = st.GetDouble("excess_kurtosis") ?? 0;
            double meanV = st.GetDouble("mean") ?? 0, stdV = st.GetDouble("std") ?? 0;

            var hist = distAudit.GetObj("histogram");
            var counts = hist.GetArr("counts");
            var edges = hist.GetArr("edges");
            if (counts.Count > 0)
            {
                var hBars = new List<HistogramBar>(counts.Count);
                int medIdx = counts.Count / 2;
                double bestDiff = double.MaxValue;
                for (int i = 0; i < counts.Count; i++)
                {
                    double cnt = counts[i].TryGetDouble(out double cv) ? cv : 0;
                    double edgeVal = i < edges.Count && edges[i].TryGetDouble(out double ev) ? ev : i;
                    if (Math.Abs(edgeVal - p50) < bestDiff) { bestDiff = Math.Abs(edgeVal - p50); medIdx = i; }
                    string el = i < edges.Count && edges[i].TryGetDouble(out double ev2) ? ev2.ToString("0.00") : $"{i + 1}";
                    hBars.Add(new HistogramBar(el, cnt, cnt.ToString("0"), Color.Parse("#4F86F7")));
                }
                _facDistHist.SetDistribution(hBars, medIdx, $"P50 {p50:F2}");
            }

            _facQuantileStrip.Children.Clear();
            var qCells = new[] { ("P01", $"{p01:F3}"), ("P05", $"{p05:F3}"), ("P25", $"{p25:F3}"), ("P75", $"{p75:F3}"), ("P99", $"{p99:F3}"), ("IQR", $"{iqr:F3}") };
            for (int i = 0; i < qCells.Length; i++)
            {
                var cell = MiniCell(qCells[i].Item1, qCells[i].Item2);
                Grid.SetColumn(cell, i * 2);
                _facQuantileStrip.Children.Add(cell);
            }

            if (Math.Abs(kurtD) >= 3.0 || Math.Abs(skew) >= 1.2)
            {
                _facShapeTitle.Text = "尖峰厚尾 / 显著偏态"; _facShapeTitle.Foreground = new SolidColorBrush(Color.Parse("#EF4444"));
                _facShapeDesc.Text = "尾部极值集中，建议实盘合成前叠加 ts_rank 或 ±3σ Winsorize 截尾。";
            }
            else if (Math.Abs(kurtD) >= 1.2 || Math.Abs(skew) >= 0.6)
            {
                _facShapeTitle.Text = "轻度偏态 / 适中尾厚"; _facShapeTitle.Foreground = new SolidColorBrush(Color.Parse("#F59E0B"));
                _facShapeDesc.Text = "分布略有偏斜，建议结合滚动 Z-Score 维持多空对称。";
            }
            else
            {
                _facShapeTitle.Text = "近对称健康分布"; _facShapeTitle.Foreground = new SolidColorBrush(Color.Parse("#22C55E"));
                _facShapeDesc.Text = "偏度与尾厚均在温和区间，可直接做截面排序或线性打分，无需暴力截尾。";
            }
            double span98 = Math.Max(0, p99 - p01);
            bool centered = Math.Abs(meanV) <= Math.Max(0.25, stdV * 0.35);
            _facScaleTitle.Text = centered ? "零均值居中 · 易直接合成" : "非零均值偏置 · 需去均值";
            _facScaleDesc.Text = centered
                ? $"P01–P99 跨度 {span98:F2}，IQR {iqr:F3}，与多因子等权/IC 加权天然兼容。"
                : $"均值 {meanV:F3} 偏离零轴（跨度 {span98:F2}），融合前建议套用 ts_zscore。";

            // PSI 跨期漂移审计
            double psiMed = psi.GetDouble("psi_median") ?? 0;
            double psiMax = psi.GetDouble("psi_max") ?? 0;
            string psiSt = psi.GetStrOr("status", "stable");
            _facPsiMed.Text = $"{psiMed:F4}";
            _facPsiMed.Foreground = new SolidColorBrush(Color.Parse(psiSt == "stable" ? "#22C55E" : (psiSt == "severe_drift" ? "#EF4444" : "#F59E0B")));
            _facPsiMax.Text = $"{psiMax:F4}";
            _facPsiSegs.Children.Clear();
            foreach (var sg in psi.GetArr("series"))
            {
                double pv = sg.GetDouble("psi") ?? 0;
                string segCol = pv < 0.10 ? "#22C55E" : (pv < 0.25 ? "#F59E0B" : "#EF4444");
                var row = new Grid { ColumnDefinitions = new ColumnDefinitions("34,*,54"), ColumnSpacing = 8 };
                row.Children.Add(new TextBlock { Text = sg.GetStr("segment"), FontSize = 11, Classes = { "mono", "muted" }, VerticalAlignment = VerticalAlignment.Center });
                var pb = new ProgressBar { Minimum = 0, Maximum = 100, Value = Math.Clamp(pv / 0.35 * 100, 4, 100), Height = 6, CornerRadius = new CornerRadius(3), Foreground = new SolidColorBrush(Color.Parse(segCol)), VerticalAlignment = VerticalAlignment.Center };
                Grid.SetColumn(pb, 1); row.Children.Add(pb);
                var vt = new TextBlock { Text = $"{pv:F4}", FontSize = 11, Classes = { "mono" }, HorizontalAlignment = HorizontalAlignment.Right, VerticalAlignment = VerticalAlignment.Center };
                Grid.SetColumn(vt, 2); row.Children.Add(vt);
                _facPsiSegs.Children.Add(row);
            }

            // ACF 多滞后自相关衰减曲线
            var lags = pers.GetArr("lags");
            var acfVals = pers.GetArr("acf");
            if (lags.Count > 0)
            {
                var pts = new List<HistogramBar> { new("0", 1.0) };
                for (int i = 0; i < lags.Count && i < acfVals.Count; i++)
                {
                    double lg = lags[i].TryGetDouble(out double lv) ? lv : i + 1;
                    double av = acfVals[i].TryGetDouble(out double a2) ? a2 : 0;
                    pts.Add(new($"{lg:0}b", av));
                }
                double hlAcf = pers.GetDouble("half_life_bars") ?? hlBars;
                _facAcfChart.SetDecayLine(pts, 0.5, hlAcf > 0 ? $"HL = {hlAcf:F1}b" : "0.5");
                _facAcfCadence.Text = pers.GetStrOr("cadence_cn", $"半衰期 {hlAcf:F1} 根");
            }
        }

        // 5. 滚动预测力趋势（绿红柱 + 蓝线累计 IC）
        var rolling = d.GetArr("rolling_ic");
        var rBars = new List<HistogramBar>();
        var cumOverlay = new List<double>();
        int rStep = Math.Max(1, rolling.Count / 140);
        for (int i = 0; i < rolling.Count; i += rStep)
        {
            var pt = rolling[i];
            double rIc = pt.GetDouble("rank_ic", "ic") ?? 0;
            double cIc = pt.GetDouble("cum_rank_ic") ?? 0;
            rBars.Add(new HistogramBar(FmtUnix(pt.GetDouble("t"), Interval != "1d"), rIc));
            cumOverlay.Add(cIc);
        }
        _txtFacCurveMeta.Text = $"{rolling.Count:N0} 期滚动 · 样本 {d.GetNum("sample_count"):N0}";
        _facRollingChart.SetBarsWithOverlay(rBars, cumOverlay, Color.Parse("#38BDF8"), "蓝线=累计 RankIC", "", "", false);

        // 6. 5 档分组收益单调性（红绿柱体 bps）+ 橙色上涨概率折线（Hit Rate %）
        var qArr = d.GetArr("quantiles");
        var qBars = new List<HistogramBar>();
        var qHits = new List<double>();
        foreach (var q in qArr)
        {
            double bps = q.GetDouble("mean_ret_bps") ?? 0;
            double wr = q.GetDouble("win_rate_pct") ?? 50;
            qBars.Add(new HistogramBar(q.GetStr("bucket"), bps, $"{bps:+0.0;-0.0;0.0}bp"));
            qHits.Add(wr);
        }
        _facQHist.SetBarsWithOverlay(qBars, qHits, Color.Parse("#F59E0B"), "橙线=上涨概率%", "bp", "%", true);
    }

    private async Task LoadSavedFactorsAsync(bool force)
    {
        if (!force && _savedFacLoaded) return;
        var rows = new List<SavedFacRow>();
        var seenFormulas = new HashSet<string>(StringComparer.OrdinalIgnoreCase);

        var res = await _host.Api.GetAsync("/api/research/saved-runs", suppressAuthEvent: true, timeoutSec: 15);
        if (res.Ok)
        {
            var list = res.Data.GetArr("runs");
            if (list.Count == 0) list = res.Data.GetArr("items");
            foreach (var r in list)
            {
                string f = r.GetStr("formula").Trim();
                if (string.IsNullOrEmpty(f) || !seenFormulas.Add(f)) continue;
                rows.Add(new SavedFacRow(r.GetStr("run_id", "id"), r.GetStrOr("name", r.GetStr("run_id")), f));
            }
        }

        // 合并展示内置高频经典因子与 AI 推荐基线因子（去重，双击即刻评测）
        foreach (var (presetName, presetFormula) in FactorPresets)
        {
            if (seenFormulas.Add(presetFormula.Trim()))
                rows.Add(new SavedFacRow($"builtin_{presetName}", $"[内置经典] {presetName}", presetFormula));
        }
        foreach (var (extraName, extraFormula) in new[]
        {
            ("[AI精选] 价量背离反转", "clip(-ts_zscore(close, 20) * (volume / (ts_mean(volume, 20) + 1e-8)), -3.0, 3.0)"),
            ("[AI精选] 波动率压缩突破", "clip(ts_ret(close, 8) / (rv_14 + 0.001) - ts_ret(close, 30) * 0.35, -3.5, 3.5)"),
        })
        {
            if (seenFormulas.Add(extraFormula.Trim()))
                rows.Add(new SavedFacRow($"ai_{extraName}", extraName, extraFormula));
        }

        _gridSavedFac.SetRows(rows, r => [r.Name, r.Formula]);
        _savedFacLoaded = true;
    }

    private async Task SaveFactorAsync()
    {
        string nm = string.IsNullOrWhiteSpace(_txtFacName.Text) ? $"factor_{DateTime.Now:HHmmss}" : _txtFacName.Text.Trim();
        await WithLoaderAsync("保存因子入库…", async () =>
        {
            var payload = new Dictionary<string, object?> { ["name"] = nm, ["formula"] = (_txtFacFormula.Text ?? "").Trim(), ["market"] = Market == "tradfi_50" ? "tradfi" : Market, ["symbol"] = Symbol, ["interval"] = Interval };
            if (_lastFacEval is JsonElement ev && ev.ValueKind == JsonValueKind.Object)
            {
                payload["metrics"] = ev.GetObj("metrics");
                payload["compass_score"] = ev.GetObj("compass").GetDouble("score") ?? 0;
                payload["verdict"] = ev.GetObj("compass").GetStr("verdict");
            }
            var res = await _host.Api.PostAsync("/api/research/factor/save", payload);
            _host.Notify(res.Ok ? $"已保存因子「{nm}」" : res.Error, !res.Ok);
            await LoadSavedFactorsAsync(true);
        });
    }

    private async Task DeleteSavedFactorAsync()
    {
        if (_gridSavedFac.SelectedItem is not SavedFacRow r) { _host.Notify("请先在左侧选中要删除的因子", true); return; }
        var res = await _host.Api.PostAsync("/api/research/factor/delete", new { run_id = r.Id });
        _host.Notify(res.Ok ? "已删除因子" : res.Error, !res.Ok);
        await LoadSavedFactorsAsync(true);
    }

    private async Task CheckFactorCorrAsync()
    {
        await WithLoaderAsync("计算与基准因子库相关性矩阵…", async () =>
        {
            var formulas = new List<string> { (_txtFacFormula.Text ?? "").Trim() };
            foreach (var (_, f) in FactorPresets) if (!formulas.Contains(f, StringComparer.OrdinalIgnoreCase)) formulas.Add(f);
            var res = await _host.Api.PostAsync("/api/research/factor/correlation", new { market = Market, symbol = Symbol, interval = Interval, formulas, limit = Limit });
            if (!res.Ok) { _host.Notify(res.Error, true); return; }
            double maxAbs = 0;
            var mat = res.Data.GetArr("matrix");
            var facs = res.Data.GetArr("factors");
            int n = mat.Count;
            if (n > 0)
            {
                var labels = new string[n];
                var mVals = new double[n, n];
                for (int i = 0; i < n; i++)
                {
                    labels[i] = i < facs.Count ? facs[i].GetStrOr("name", $"F{i + 1}") : $"F{i + 1}";
                    if (mat[i].ValueKind == JsonValueKind.Array)
                    {
                        int j = 0;
                        foreach (var c in mat[i].EnumerateArray())
                        {
                            if (j >= n) break;
                            double v = c.TryGetDouble(out double dv) ? dv : 0;
                            mVals[i, j] = v;
                            if (i == 0 && j > 0) maxAbs = Math.Max(maxAbs, Math.Abs(v));
                            j++;
                        }
                    }
                }
                _facCorrMatrix.SetMatrix(labels, labels.Select((_, idx) => $"F{idx + 1}").ToArray(), mVals);
            }
            string note = $"相关性矩阵已生成：与基准池最大 |r| = {maxAbs:F3} · 冗余对 {res.Data.GetArr("redundant_pairs").Count} 组";
            _txtFacDiag.Text = note;
            _host.Notify(note);
        });
    }

    private async Task RunQuickSimAsync(bool force)
    {
        string formula = (_txtSimFormula.Text ?? "").Trim();
        if (string.IsNullOrEmpty(formula)) return;
        double ez = double.TryParse(_txtSimEntry.Text, out double vEz) ? vEz : 0.85;
        double xz = double.TryParse(_txtSimExit.Text, out double vXz) ? vXz : 0.15;
        double dd = double.TryParse(_txtSimDd.Text, out double vDd) ? vDd : 12.0;
        string sD = _dpSimStart.IsoDateText, eD = _dpSimEnd.IsoDateText;
        string key = $"{Market}|{Symbol}|{Interval}|{Limit}|{formula}|{ez}|{xz}|{dd}|{sD}|{eD}";
        string diskKey = BackgroundWarmupService.ResearchSimKey(Market, Symbol, Interval, Limit, formula, ez, xz, dd, sD, eD);
        if (!force && _simCache.TryGetValue(key, out var cached)) { RenderQuickSim(cached); return; }

        bool renderedStale = false;
        if (!force && DesktopCacheService.TryGet(diskKey, out var diskSnap, out var savedUtc))
        {
            _simCache[key] = diskSnap;
            RenderQuickSim(diskSnap);
            renderedStale = true;
            if ((DateTime.UtcNow - savedUtc) < TimeSpan.FromMinutes(15))
                return;
        }

        async Task FetchAsync()
        {
            var payload = new Dictionary<string, object?> { ["market"] = Market, ["symbol"] = Symbol, ["interval"] = Interval, ["limit"] = Limit, ["formula"] = formula, ["entry_z"] = ez, ["exit_z"] = xz, ["max_dd_halt_pct"] = dd };
            if (!string.IsNullOrEmpty(sD)) payload["start_date"] = sD;
            if (!string.IsNullOrEmpty(eD)) payload["end_date"] = eD;
            var res = await _host.Api.PostAsync("/api/research/simulate", payload, timeoutSec: 120);
            if (!res.Ok) { if (!renderedStale) _txtSimDiag.Text = LocaleService.T($"回测失败：{res.Error}", $"Backtest failed: {res.Error}"); return; }
            var snap = res.Data.Clone();
            _simCache[key] = snap;
            DesktopCacheService.Set(diskKey, snap);
            RenderQuickSim(snap);
        }

        if (renderedStale) _ = FetchAsync();
        else await WithLoaderAsync("执行 Stage A / Stage B 高保真两阶段回测…", FetchAsync, _simChart);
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
        bool pass = sb.GetBool(false, "passed_gate") || d.GetBool(false, "passed_gate");

        _simA.Text = JsonExt.FmtPct(retA);
        _simA.Foreground = new SolidColorBrush(Color.Parse((retA ?? 0) >= 0 ? "#22C55E" : "#EF4444"));
        _simB.Text = JsonExt.FmtPct(retB);
        _simB.Foreground = new SolidColorBrush(Color.Parse((retB ?? 0) >= 0 ? "#22C55E" : "#EF4444"));
        _simCost.Text = $"摩擦 {exec.GetDouble("total_cost_pct") ?? rg.GetDouble("cost_drag_pct") ?? 0:F2}% · 成交率 {JsonExt.FmtNum(exec.GetDouble("queue_fill_rate_pct"), 1)}%";
        _simSh.Text = JsonExt.FmtNum(shB, 2);
        _simSh.Foreground = new SolidColorBrush(Color.Parse((shB ?? 0) >= 0 ? "#22C55E" : "#EF4444"));
        _simDd.Text = $"MaxDD {JsonExt.FmtNum(sbMet.GetDouble("max_drawdown_pct"), 2)}%";
        _simGate.Text = pass ? "PASS · 通过" : "BLOCK · 拦截";
        _simGate.Foreground = new SolidColorBrush(Color.Parse(pass ? "#22C55E" : "#EF4444"));
        _txtSimDiag.Text = sb.GetStrOr("gate_verdict_cn", $"Reality Gap 收益落差 {JsonExt.FmtPct(rg.GetDouble("return_gap_pct"))} · 夏普落差 {JsonExt.FmtNum(rg.GetDouble("sharpe_gap"), 2)}");

        var curves = d.GetArr("curves");
        var simEq = new List<double>(curves.Count);
        var fastEq = new List<double>(curves.Count);
        var lbls = new List<string>(curves.Count);
        foreach (var pt in curves)
        {
            simEq.Add(pt.GetDouble("sim_eq") ?? 1.0);
            fastEq.Add(pt.GetDouble("fast_eq") ?? 1.0);
            lbls.Add(FmtUnix(pt.GetDouble("t"), Interval != "1d"));
        }
        var dr = d.GetObj("date_range");
        _txtSimCurveMeta.Text = !string.IsNullOrEmpty(dr.GetStr("start_date")) ? $"{dr.GetStr("start_date")} ~ {dr.GetStr("end_date")} · {d.GetNum("sample_bars"):N0} 根" : $"{curves.Count} 点";
        _simChart.SetData(curves.Count >= 2 ? [
            new ChartSeries("Stage B 实盘仿真", Color.Parse("#38BDF8"), simEq, FillArea: true),
            new ChartSeries("Stage A 理论无摩擦", Color.Parse("#22C55E"), fastEq),
        ] : [], lbls);

        var wfRows = rg.GetArr("waterfall").Select(w =>
        {
            double drag = w.GetDouble("drag_pct") ?? 0;
            return new WfRow(w.GetStr("label_cn", "key"), $"{drag:+0.00;-0.00;0.00}%", drag);
        }).ToList();
        _gridSimWf.SetRows(wfRows, r => [r.Item, r.Drag], r => (0, r.Raw >= 0 ? 1 : -1));
        _simWaterfallBars.SetItems(wfRows.Select(r => new MetricBarItem(r.Item, r.Raw, r.Drag)));

        var foldRows = new List<FoldRow>();
        var foldBars = new List<HistogramBar>();
        foreach (var f in d.GetObj("walk_forward").GetArr("folds"))
        {
            double r = f.GetDouble("return_pct") ?? 0;
            int fid = (int)f.GetNum("fold");
            foldRows.Add(new($"WF 第 {fid} 折 ({f.GetNum("sample_days"):0}天)", JsonExt.FmtPct(r), JsonExt.FmtNum(f.GetDouble("sharpe"), 2), $"{JsonExt.FmtNum(f.GetDouble("max_drawdown_pct"), 1)}%", r));
            foldBars.Add(new HistogramBar($"折 {fid}", r, $"{r:+0.0;-0.0;0.0}%"));
        }
        _simFoldHist.SetBars(foldBars, "%");
        foreach (var rb in sb.GetArr("regime_breakdown"))
        {
            double r = rb.GetDouble("cum_return_pct") ?? 0;
            foldRows.Add(new($"状态 · {rb.GetStr("label_cn", "regime")}", JsonExt.FmtPct(r), JsonExt.FmtNum(rb.GetDouble("sharpe"), 2), $"{JsonExt.FmtNum(rb.GetDouble("max_drawdown_pct"), 1)}%", r));
        }
        _gridSimFolds.SetRows(foldRows, r => [r.Name, r.Ret, r.Sharpe, r.MaxDd], r => (0, r.RawRet >= 0 ? 1 : -1));
    }

    private async Task RunLlmDiagnoseAsync()
    {
        await WithLoaderAsync("调用 AI 投研大脑深度诊断因子与回测表现…", async () =>
        {
            var res = await _host.Api.PostAsync("/api/research/llm/diagnose", new
            {
                market = Market, symbol = Symbol, interval = Interval,
                formula = (_txtSimFormula.Text ?? "").Trim(),
                cross_sectional_summary = _lastCsData is JsonElement cs ? cs.GetObj("summary") : default,
            });
            if (!res.Ok) { _host.Notify($"AI 诊断失败：{res.Error}", true); return; }
            string summary = res.Data.GetStr("diagnosis_cn", "summary_cn", "diagnosis", "analysis", "report");
            if (string.IsNullOrWhiteSpace(summary)) summary = res.RawText;
            _txtSimDiag.Text = summary.Length > 260 ? summary[..260] + "…" : summary;
            _host.ShowCode($"AI 投研深度诊断 · {Symbol}", summary);
        });
    }

    private async Task DeployShadowAsync()
    {
        await WithLoaderAsync("部署因子配方至影子盘…", async () =>
        {
            var res = await _host.Api.PostAsync("/api/research/shadow/deploy-factor", new
            {
                market = Market, symbol = Symbol, interval = Interval, formula = (_txtSimFormula.Text ?? "").Trim(),
                entry_z = double.TryParse(_txtSimEntry.Text, out double ez) ? ez : 0.85,
                exit_z = double.TryParse(_txtSimExit.Text, out double xz) ? xz : 0.15,
                max_dd_halt_pct = double.TryParse(_txtSimDd.Text, out double dd) ? dd : 12.0,
            });
            _host.Notify(res.Ok ? "已部署至影子盘" : res.Error, !res.Ok);
            _llmLoaded = false;
        });
    }

    private async Task LoadRegimeAsync(bool force)
    {
        string key = $"{Market}|{Symbol}|{Interval}|{Limit}";
        string diskKey = BackgroundWarmupService.ResearchRegKey(Market, Symbol, Interval, Limit);
        if (!force && _regCache.TryGetValue(key, out var cached)) { RenderRegime(cached); return; }

        bool renderedStale = false;
        if (!force && DesktopCacheService.TryGet(diskKey, out var diskSnap, out var savedUtc))
        {
            _regCache[key] = diskSnap;
            RenderRegime(diskSnap);
            renderedStale = true;
            if ((DateTime.UtcNow - savedUtc) < TimeSpan.FromMinutes(15)) return;
        }

        async Task FetchAsync()
        {
            var res = await _host.Api.PostAsync("/api/research/regime", new { market = Market, symbol = Symbol, interval = Interval, limit = Limit }, timeoutSec: 90);
            if (!res.Ok) return;
            var snap = res.Data.Clone();
            _regCache[key] = snap;
            DesktopCacheService.Set(diskKey, snap);
            RenderRegime(snap);
        }

        if (renderedStale) _ = FetchAsync();
        else await WithLoaderAsync("因果 HMM 识别市场体制…", FetchAsync);
    }

    private void RenderRegime(JsonElement d)
    {
        string code = d.GetStr("current_regime", "regime_label");
        string cn = d.GetStrOr("current_regime_cn", RegimeNameCn(code));
        double prob = d.GetDouble("current_prob", "confidence") ?? 0;
        if (prob <= 1.0) prob *= 100.0;

        string hex = code.ToLowerInvariant() switch { "trend_up" => "#22C55E", "trend_down" => "#EF4444", "high_vol" => "#EAB308", _ => "#38BDF8" };
        _txtRegName.Text = cn;
        _txtRegName.Foreground = new SolidColorBrush(Color.Parse(hex));
        _badgeRegState.Background = new SolidColorBrush(Color.Parse("#22" + hex[1..]));
        _txtRegProb.Text = $"{prob:F1}%";
        _progRegProb.Value = Math.Clamp(prob, 0, 100);
        _txtRegNote.Text = d.GetObj("data_meta").GetStrOr("note", $"{Symbol} · {Interval} · 因果 HMM 市场状态推断");

        var stats = d.GetArr("regime_stats");
        foreach (var st in stats)
        {
            if (string.Equals(st.GetStr("regime"), code, StringComparison.OrdinalIgnoreCase))
            {
                _kRegVol.Text = $"{JsonExt.FmtNum(st.GetDouble("ann_vol_pct"), 1)}%";
                _kRegRv.Text = $"RV {JsonExt.FmtNum(st.GetDouble("avg_rv_bps"), 1)} bp";
                _kRegDur.Text = $"{JsonExt.FmtNum(st.GetDouble("avg_duration_bars"), 1)} 根";
                double? ar = st.GetDouble("ann_ret_pct");
                _kRegRet.Text = JsonExt.FmtPct(ar);
                _kRegRet.Foreground = new SolidColorBrush(Color.Parse((ar ?? 0) >= 0 ? "#22C55E" : "#EF4444"));
                break;
            }
        }

        var statRows = stats.Select(st =>
        {
            double r = st.GetDouble("ann_ret_pct") ?? 0;
            return new RegStatRow(st.GetStr("label_cn", "regime"), $"{JsonExt.FmtNum(st.GetDouble("share_pct"), 1)}%",
                $"{JsonExt.FmtNum(st.GetDouble("ann_vol_pct"), 1)}%", JsonExt.FmtPct(r), $"{JsonExt.FmtNum(st.GetDouble("bar_win_rate_pct"), 1)}%", r);
        }).ToList();
        _gridRegStats.SetRows(statRows, r => [r.Name, r.Share, r.Vol, r.AnnRet, r.Win], r => (0, r.RawRet >= 0 ? 1 : -1));

        var tm = d.GetObj("transition_matrix");
        var matRows = new List<RegMatRow>();
        string[] rkKeys = ["trend_up", "trend_down", "range", "high_vol"];
        string[] rkLbls = ["上升", "下跌", "震荡", "高波"];
        var matGrid = new double[4, 4];
        bool hasMat = false;
        if (tm.ValueKind == JsonValueKind.Object)
        {
            if (tm.TryProp("matrix", out var mArr) && mArr.ValueKind == JsonValueKind.Array)
            {
                int rIdx = 0;
                foreach (var rowEl in mArr.EnumerateArray())
                {
                    if (rIdx >= 4) break;
                    int cIdx = 0;
                    foreach (var cell in rowEl.EnumerateArray())
                    {
                        if (cIdx >= 4) break;
                        double v = cell.TryGetDouble(out double dv) ? dv : 0;
                        matGrid[rIdx, cIdx] = v > 1.0 ? v / 100.0 : v;
                        hasMat = true;
                        cIdx++;
                    }
                    rIdx++;
                }
            }
            else
            {
                for (int rIdx = 0; rIdx < 4; rIdx++)
                {
                    if (!tm.TryProp(rkKeys[rIdx], out var row) || row.ValueKind != JsonValueKind.Object) continue;
                    for (int cIdx = 0; cIdx < 4; cIdx++)
                    {
                        double v = row.GetDouble(rkKeys[cIdx]) ?? 0;
                        matGrid[rIdx, cIdx] = v > 1.0 ? v / 100.0 : v;
                        hasMat = true;
                    }
                }
            }
            static string P(JsonElement o, string k) => o.GetDouble(k) is double v ? $"{(v <= 1.0 ? v * 100 : v):F1}%" : "--";
            foreach (string fk in rkKeys)
                if (tm.TryProp(fk, out var row) && row.ValueKind == JsonValueKind.Object)
                    matRows.Add(new(RegimeNameCn(fk), P(row, "trend_up"), P(row, "trend_down"), P(row, "range"), P(row, "high_vol")));
        }
        _gridRegMat.SetRows(matRows, r => [r.From, r.Up, r.Down, r.Range, r.HighVol]);
        if (hasMat) _regMatrixHeatmap.SetMatrix(rkLbls, rkLbls, matGrid);
    }

    private async Task LoadFeaturesVpAsync(bool force)
    {
        string key = $"{Market}|{Symbol}|{Interval}|{Limit}";
        string diskKey = BackgroundWarmupService.ResearchFeatKey(Market, Symbol, Interval, Limit);
        if (!force && _featCache.TryGetValue(key, out var cached)) { RenderVolumeProfile(cached); return; }
        if (!force && DesktopCacheService.TryGet(diskKey, out var diskSnap, out var savedUtc))
        {
            _featCache[key] = diskSnap;
            RenderVolumeProfile(diskSnap);
            if ((DateTime.UtcNow - savedUtc) < TimeSpan.FromMinutes(15)) return;
        }
        var res = await _host.Api.PostAsync("/api/research/features", new { market = Market, symbol = Symbol, interval = Interval, limit = Limit }, timeoutSec: 90);
        if (!res.Ok) return;
        var snap = res.Data.Clone();
        _featCache[key] = snap;
        DesktopCacheService.Set(diskKey, snap);
        RenderVolumeProfile(snap);
    }

    private void RenderVolumeProfile(JsonElement d)
    {
        var vp = d.GetObj("volume_profile");
        if (vp.ValueKind != JsonValueKind.Object) return;
        double vah = vp.GetDouble("vah") ?? 0, poc = vp.GetDouble("poc") ?? 0, val = vp.GetDouble("val") ?? 0;
        _txtVpMeta.Text = $"VAH {JsonExt.FmtPx(vah)} · POC {JsonExt.FmtPx(poc)} · VAL {JsonExt.FmtPx(val)}";
        var bins = vp.GetArr("bins");
        if (bins.Count == 0) return;
        int stride = Math.Max(1, bins.Count / 12);
        var items = new List<MetricBarItem>();
        for (int i = bins.Count - 1; i >= 0; i -= stride)
        {
            var b = bins[i];
            double mid = b.GetDouble("price_mid", "price") ?? 0;
            double vol = b.GetDouble("volume", "total_volume") ?? 0;
            bool isPoc = poc > 0 && Math.Abs(mid - poc) / Math.Max(1e-6, poc) < 0.008;
            bool inVa = mid >= val && mid <= vah;
            Color col = isPoc ? Color.Parse("#F59E0B") : (inVa ? Color.Parse("#38BDF8") : Color.Parse("#64748B"));
            items.Add(new MetricBarItem(JsonExt.FmtPx(mid), vol, vol >= 1_000_000 ? $"{vol / 1_000_000:F1}M" : $"{vol / 1000:F0}K", Accent: col));
        }
        _vpBars.SetItems(items);
    }

    private async Task LoadFootprintAsync(bool force)
    {
        string key = $"{Market}|{Symbol}|{Limit}";
        if (!force && _fpCache.TryGetValue(key, out var cached)) { RenderFootprint(cached); return; }
        await WithLoaderAsync("加载筹码分布 Footprint…", async () =>
        {
            var res = await _host.Api.PostAsync("/api/research/footprint", new { market = Market, symbol = Symbol, limit = Limit, num_bars = 24 });
            if (!res.Ok) return;
            var snap = res.Data.Clone();
            _fpCache[key] = snap;
            RenderFootprint(snap);
        });
    }

    private void RenderFootprint(JsonElement d)
    {
        var bars = d.GetArr("footprint_bars");
        if (bars.Count == 0) bars = d.GetArr("bars");
        var cV = new List<double>();
        var pV = new List<double>();
        var xL = new List<string>();
        foreach (var b in bars)
        {
            double? c = b.GetDouble("c", "close"), poc = b.GetDouble("poc", "poc_price");
            if (c > 0 && poc > 0)
            {
                cV.Add(c.Value); pV.Add(poc.Value);
                string tm = b.GetStr("time", "ts");
                if (string.IsNullOrEmpty(tm)) tm = FmtUnix(b.GetDouble("t_start", "t_end"), true);
                xL.Add(tm);
            }
        }
        _txtFpMeta.Text = $"{cV.Count} 根筹码柱";
        _fpChart.SetData(cV.Count >= 2 ? [
            new ChartSeries("收盘价", Color.Parse("#38BDF8"), cV, FillArea: true),
            new ChartSeries("POC 筹码峰", Color.Parse("#EAB308"), pV),
        ] : [], xL, prefix: "$");

        var rows = bars.TakeLast(24).Reverse().Select(b =>
        {
            string tm = b.GetStr("time", "ts");
            if (string.IsNullOrEmpty(tm)) tm = FmtUnix(b.GetDouble("t_start", "t_end"), true);
            double delta = b.GetDouble("delta") ?? 0;
            return new FpRow(tm, JsonExt.FmtPx(b.GetDouble("c", "close")), JsonExt.FmtPx(b.GetDouble("poc", "poc_price")), JsonExt.FmtNum(delta, 2), delta);
        }).ToList();
        _gridFp.SetRows(rows, r => [r.Time, r.Close, r.Poc, r.Delta], r => (0, r.RawDelta >= 0 ? 1 : -1));
    }

    private async Task RunCtaAsync(bool force = false)
    {
        string rebal = UiFactory.GetComboTag(_cmbCtaRebal, "gp_dynamic");
        string trend = UiFactory.GetComboTag(_cmbCtaTrend, "bell_response");
        string diskKey = $"{BackgroundWarmupService.ResearchCtaKey(Market, Interval, Limit)}|{rebal}|{trend}";
        bool renderedStale = false;
        if (!force && DesktopCacheService.TryGet(diskKey, out var diskSnap, out var savedUtc))
        {
            _lastCtaData = diskSnap;
            RenderCtaFullDashboard(diskSnap);
            renderedStale = true;
            if ((DateTime.UtcNow - savedUtc) < TimeSpan.FromMinutes(15))
                return;
        }

        async Task FetchAsync()
        {
            var res = await _host.Api.PostAsync("/api/research/cta/run", new
            {
                market = Market, interval = Interval, limit = Limit,
                rebalance_mode = rebal,
                trend_response_mode = trend,
            }, timeoutSec: 120);
            if (!res.Ok) { if (!renderedStale) _host.Notify($"CTA 回测失败：{res.Error}", true); return; }
            var data = res.Data.Clone();
            _lastCtaData = data;
            DesktopCacheService.Set(diskKey, data);
            RenderCtaFullDashboard(data);
        }

        if (renderedStale) _ = FetchAsync();
        else await WithLoaderAsync("运行 CTA 多标的组合仿真与三维实证对照…", FetchAsync, _ctaChart);
    }

    private void RenderCtaFullDashboard(JsonElement data)
    {
        Border MakeSmallMetric(string k, string v, string? hex = null)
        {
            var sp = new StackPanel { Spacing = 2 };
            sp.Children.Add(new TextBlock { Text = k, FontSize = 10.5, Classes = { "caption" } });
            var vt = new TextBlock { Text = v, FontSize = 13.5, FontWeight = FontWeight.Bold, Classes = { "mono" } };
            if (!string.IsNullOrEmpty(hex)) vt.Foreground = new SolidColorBrush(Color.Parse(hex));
            sp.Children.Add(vt);
            var b = new Border { CornerRadius = new CornerRadius(6), BorderThickness = new Thickness(1), Padding = new Thickness(9, 6), Child = sp };
            b.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceSubtleBrush"));
            b.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
            return b;
        }
        Grid FiveKpis((string K, string V, string? H)[] items)
        {
            var g = new Grid { ColumnDefinitions = new ColumnDefinitions("*,6,*,6,*,6,*,6,*") };
            for (int i = 0; i < items.Length && i < 5; i++)
            {
                var c = MakeSmallMetric(items[i].K, items[i].V, items[i].H);
                Grid.SetColumn(c, i * 2);
                g.Children.Add(c);
            }
            return g;
        }

        var is80 = data.GetObj("stage_b_in_sample_80");
        var oos20 = data.GetObj("stage_b_oos_20");
        var fastA = data.GetObj("stage_a_fast");
        var audit = data.GetObj("oos_audit");

        // 1. 80/20 双主卡（清爽双层标题 + 独立间距收益率徽标，杜绝胶囊紧贴数字）
        static Grid BuildCtaHeroHeader(string pillText, string pillFg, string pillBg, string titleText, double retPct)
        {
            var g = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), ColumnSpacing = 14 };
            var left = new StackPanel { Spacing = 4, VerticalAlignment = VerticalAlignment.Center };
            var pill = UiFactory.Badge(pillText, out _, pillFg, pillBg);
            pill.HorizontalAlignment = HorizontalAlignment.Left;
            left.Children.Add(pill);
            left.Children.Add(new TextBlock
            {
                Text = titleText,
                FontSize = 12.5,
                FontWeight = FontWeight.SemiBold,
                TextTrimming = TextTrimming.CharacterEllipsis,
            });

            string retHex = retPct >= 0 ? "#22C55E" : "#EF4444";
            string retBgHex = retPct >= 0 ? "#1C22C55E" : "#1CEF4444";
            var retPill = new Border
            {
                CornerRadius = new CornerRadius(8),
                Padding = new Thickness(12, 6),
                Background = new SolidColorBrush(Color.Parse(retBgHex)),
                BorderBrush = new SolidColorBrush(Color.Parse(retPct >= 0 ? "#3822C55E" : "#38EF4444")),
                BorderThickness = new Thickness(1),
                VerticalAlignment = VerticalAlignment.Center,
                Child = new TextBlock
                {
                    Text = $"{(retPct >= 0 ? "+" : "")}{retPct:F2}%",
                    FontSize = 19,
                    FontWeight = FontWeight.Bold,
                    Classes = { "mono" },
                    Foreground = new SolidColorBrush(Color.Parse(retHex)),
                    VerticalAlignment = VerticalAlignment.Center,
                },
            };
            Grid.SetColumn(left, 0);
            Grid.SetColumn(retPill, 1);
            g.Children.Add(left);
            g.Children.Add(retPill);
            return g;
        }

        _ctaIs80Card.Children.Clear();
        double isRet = is80.GetDouble("total_return_pct") ?? 0;
        int isBars = (int)data.GetNum("in_sample_bars", 0);
        _ctaIs80Card.Children.Add(BuildCtaHeroHeader(
            $"IS 80% · {isBars} 根", "#F59E0B", "#22F59E0B",
            "前 80% 样本内研发区 · 实盘微结构仿真", isRet));
        double fastRet = fastA.GetDouble("total_return_pct") ?? 0;
        _ctaIs80Card.Children.Add(new TextBlock
        {
            Text = $"对照组 Stage A 快速粗筛全样本收益：{(fastRet >= 0 ? "+" : "")}{fastRet:F2}% (Sharpe {fastA.GetDouble("sharpe") ?? 0:F2})",
            FontSize = 11.5,
            Classes = { "muted" },
            Margin = new Thickness(0, 2, 0, 2),
        });
        _ctaIs80Card.Children.Add(FiveKpis([
            ("80% 夏普", $"{is80.GetDouble("sharpe") ?? 0:F2}", null),
            ("最大回撤", $"-{is80.GetDouble("max_drawdown_pct") ?? 0:F2}%", "#EF4444"),
            ("胜率", $"{is80.GetDouble("win_rate_pct") ?? 0:F1}%", null),
            ("换手", $"{is80.GetDouble("turnover") ?? 0:F1}x", null),
            ("DSR 置信", $"{Math.Round((is80.GetDouble("dsr_prob") ?? 0) * 100):0}%", null),
        ]));

        _ctaOos20Card.Children.Clear();
        double oosRet = oos20.GetDouble("total_return_pct") ?? 0;
        bool passOos = audit.GetBool(false, "passed_oos_gate");
        int oosBars = (int)data.GetNum("oos_bars", 0);
        _ctaOos20Card.Children.Add(BuildCtaHeroHeader(
            $"OOS 20% · {oosBars} 根",
            passOos ? "#22C55E" : "#EF4444",
            passOos ? "#2222C55E" : "#22EF4444",
            "后 20% 硬锁样本外盲测", oosRet));
        string vTxt = $"{(passOos ? "✓ " : "✗ ")}{audit.GetStrOr("verdict_cn", passOos ? "通过 20% 样本外盲测门槛" : "未通过 20% 样本外盲测门槛")}（夏普保持率 {audit.GetDouble("sharpe_retention_pct") ?? 0:F1}%）";
        _ctaOos20Card.Children.Add(new TextBlock
        {
            Text = vTxt,
            FontSize = 11.5,
            Foreground = new SolidColorBrush(Color.Parse(passOos ? "#22C55E" : "#EF4444")),
            TextWrapping = TextWrapping.Wrap,
            Margin = new Thickness(0, 2, 0, 2),
        });
        _ctaOos20Card.Children.Add(FiveKpis([
            ("盲测夏普", $"{oos20.GetDouble("sharpe") ?? 0:F2}", null),
            ("盲测回撤", $"-{oos20.GetDouble("max_drawdown_pct") ?? 0:F2}%", "#EF4444"),
            ("盲测胜率", $"{oos20.GetDouble("win_rate_pct") ?? 0:F1}%", null),
            ("回撤熔断", $"{(int)audit.GetNum("dd_halt_bars", 0)} bars", null),
            ("DSR 置信", $"{Math.Round((oos20.GetDouble("dsr_prob") ?? 0) * 100):0}%", null),
        ]));

        // 2. 三级风险桥对照表
        _ctaThreeTierBox.Children.Clear();
        var tb = data.GetObj("three_tier_bridge");
        if (tb.ValueKind == JsonValueKind.Object)
        {
            if (!string.IsNullOrEmpty(tb.GetStr("note_cn")))
                _ctaThreeTierBox.Children.Add(new TextBlock { Text = tb.GetStr("note_cn"), FontSize = 11, Classes = { "muted" }, TextWrapping = TextWrapping.Wrap });
            var gridTier = new SkiaMarketGrid { Height = 124, HeaderHeight = 24, RowHeight = 30, AllowSort = false };
            gridTier.SetColumns(
                new("递进层级", 148, kind: GridColKind.Symbol),
                new("全段收益", 72, kind: GridColKind.Pnl),
                new("全段 SR", 60, kind: GridColKind.Numeric),
                new("最大回撤", 72, kind: GridColKind.Numeric),
                new("换手", 58, kind: GridColKind.Numeric),
                new("OOS 收益", 72, kind: GridColKind.Pnl),
                new("OOS SR", 0, 1, GridColKind.Pnl));
            var tList = new List<(object, string[], double, int)>();
            var tSpecs = new[] { ("tier1_raw_strategy", "Tier 1 · 裸信号满仓"), ("tier2_math_risk_bridge", "Tier 2 · 数学风险桥"), ("tier3_hifi_simulation", "Tier 3 · 实盘微结构") };
            foreach (var (tk, tl) in tSpecs)
            {
                var tr = tb.GetObj(tk);
                if (tr.ValueKind != JsonValueKind.Object) continue;
                var f = tr.GetObj("full");
                var o = tr.GetObj("oos_20");
                double fr = f.GetDouble("total_return_pct") ?? 0, or2 = o.GetDouble("total_return_pct") ?? 0;
                tList.Add((tk, [tl, $"{(fr >= 0 ? "+" : "")}{fr:F2}%", $"{f.GetDouble("sharpe") ?? 0:F2}", $"-{f.GetDouble("max_drawdown_pct") ?? 0:F2}%", $"{f.GetDouble("turnover") ?? 0:F1}x", $"{(or2 >= 0 ? "+" : "")}{or2:F2}%", $"{o.GetDouble("sharpe") ?? 0:F2}"], 0, or2 >= 0 ? 1 : -1));
            }
            gridTier.SetRows(tList);
            _ctaThreeTierBox.Children.Add(gridTier);

            double ddRed = tb.GetDouble("dd_reduction_by_bridge_pct") ?? 0;
            double toRed = tb.GetDouble("turnover_reduction_by_bridge_pct") ?? 0;
            var foot3 = new Grid { ColumnDefinitions = new ColumnDefinitions("*,8,*,8,*") };
            var f0 = MakeSmallMetric("风险桥降回撤", $"{(ddRed >= 0 ? "-" : "+")}{Math.Abs(ddRed):F2}%", "#22C55E"); Grid.SetColumn(f0, 0);
            var f1 = MakeSmallMetric("风险桥降换手", $"-{toRed:F1}%", "#22C55E"); Grid.SetColumn(f1, 2);
            var f2 = MakeSmallMetric("死区过滤交易", $"{(int)tb.GetNum("band_skipped_trades", 0)} 笔", null); Grid.SetColumn(f2, 4);
            foot3.Children.Add(f0); foot3.Children.Add(f1); foot3.Children.Add(f2);
            _ctaThreeTierBox.Children.Add(foot3);
        }

        // 3. 单标的 vs 多资产 vs 联合全池实证对照表
        _ctaBenchBox.Children.Clear();
        var bb = data.GetObj("btc_vs_universe_benchmark");
        if (bb.ValueKind == JsonValueKind.Object)
        {
            if (!string.IsNullOrEmpty(bb.GetStr("note_cn")))
                _ctaBenchBox.Children.Add(new TextBlock { Text = bb.GetStr("note_cn"), FontSize = 11, Classes = { "muted" }, TextWrapping = TextWrapping.Wrap });
            var bRows = bb.GetArr("rows");
            var gridBench = new SkiaMarketGrid { Height = 124, HeaderHeight = 24, RowHeight = 30, AllowSort = false };
            gridBench.SetColumns(
                new("对照实验组", 168, kind: GridColKind.Symbol),
                new("标的", 44, kind: GridColKind.Numeric, align: GridColAlign.Center),
                new("全段收益", 72, kind: GridColKind.Pnl),
                new("OOS 收益", 72, kind: GridColKind.Pnl),
                new("OOS SR", 60, kind: GridColKind.Pnl),
                new("最大回撤", 0, 1, GridColKind.Numeric));
            var blist = bRows.Select(r =>
            {
                double fr = r.GetDouble("full_ret_pct") ?? 0, or2 = r.GetDouble("oos_ret_pct") ?? 0;
                return ((object)r, new[] { r.GetStr("label_cn", "label", "name"), $"{(int)r.GetNum("assets", 1)}", $"{(fr >= 0 ? "+" : "")}{fr:F2}%", $"{(or2 >= 0 ? "+" : "")}{or2:F2}%", $"{r.GetDouble("oos_sharpe") ?? 0:F2}", $"-{r.GetDouble("max_dd_pct") ?? 0:F2}%" }, 0.0, or2 >= 0 ? 1 : -1);
            }).ToList();
            gridBench.SetRows(blist);
            _ctaBenchBox.Children.Add(gridBench);
            if (bRows.Count >= 2)
            {
                double retDiff = (bRows[^1].GetDouble("oos_ret_pct") ?? 0) - (bRows[0].GetDouble("oos_ret_pct") ?? 0);
                double srDiff = (bRows[^1].GetDouble("oos_sharpe") ?? 0) - (bRows[0].GetDouble("oos_sharpe") ?? 0);
                var footB = new Grid { ColumnDefinitions = new ColumnDefinitions("*,8,*,8,*") };
                var b0 = MakeSmallMetric("全池 vs 单标的 OOS 差", $"{(retDiff >= 0 ? "+" : "")}{retDiff:F2}%", retDiff >= 0 ? "#22C55E" : "#EF4444"); Grid.SetColumn(b0, 0);
                var b1 = MakeSmallMetric("全池夏普增益", $"{(srDiff >= 0 ? "+" : "")}{srDiff:F2}", srDiff >= 0 ? "#22C55E" : "#EF4444"); Grid.SetColumn(b1, 2);
                var b2 = MakeSmallMetric("多资产分散结论", srDiff >= 0 ? "分散显著增效" : "弱分散需减冗余", srDiff >= 0 ? "#22C55E" : "#F59E0B"); Grid.SetColumn(b2, 4);
                footB.Children.Add(b0); footB.Children.Add(b1); footB.Children.Add(b2);
                _ctaBenchBox.Children.Add(footB);
            }
        }

        // 4. 三级净值曲线（准确解包 fast_eq / bridge_eq / hifi_eq / is_oos）
        var curves = data.GetArr("curves");
        var eqFast = new List<double>(curves.Count);
        var eqBridge = new List<double>(curves.Count);
        var eqHifi = new List<double>(curves.Count);
        var lbls = new List<string>(curves.Count);
        int oosIdx = -1;
        for (int i = 0; i < curves.Count; i++)
        {
            var pt = curves[i];
            if (oosIdx < 0 && pt.GetBool(false, "is_oos")) oosIdx = i;
            eqFast.Add(pt.GetDouble("fast_eq", "stage_a_eq") ?? 1.0);
            eqBridge.Add(pt.GetDouble("bridge_eq", "tier2_eq") ?? (pt.GetDouble("hifi_eq") ?? 1.0));
            eqHifi.Add(pt.GetDouble("hifi_eq", "stage_b_eq", "equity") ?? 1.0);
            lbls.Add(FmtUnix(pt.GetDouble("t"), Interval != "1d"));
        }
        _ctaChart.SetData(curves.Count >= 2 ? [
            new ChartSeries("Tier1 裸信号", Color.Parse("#F59E0B"), eqFast),
            new ChartSeries("Tier2 +数学风险桥", Color.Parse("#22C55E"), eqBridge),
            new ChartSeries("Tier3 +实盘仿真", Color.Parse("#38BDF8"), eqHifi, FillArea: true),
        ] : [], lbls, oosIdx);

        // 5. 实盘损耗拆解进度条 + 四大支柱卡
        _ctaCostPillarsBox.Children.Clear();
        var costs = data.GetArr("cost_breakdown");
        double maxCost = Math.Max(0.2, costs.Select(x => Math.Abs(x.GetDouble("drag_pct") ?? 0)).DefaultIfEmpty(0.2).Max());
        foreach (var c in costs)
        {
            double v = c.GetDouble("drag_pct") ?? 0;
            var row = new Grid { ColumnDefinitions = new ColumnDefinitions("128,*,64"), ColumnSpacing = 8 };
            row.Children.Add(new TextBlock { Text = c.GetStr("label_cn", "name", "item"), FontSize = 11.5, VerticalAlignment = VerticalAlignment.Center });
            var pb = new ProgressBar { Minimum = 0, Maximum = 100, Value = Math.Clamp(Math.Abs(v) / maxCost * 100, 4, 100), Height = 7, CornerRadius = new CornerRadius(3), Foreground = new SolidColorBrush(Color.Parse("#EF4444")), VerticalAlignment = VerticalAlignment.Center };
            Grid.SetColumn(pb, 1); row.Children.Add(pb);
            var vt = new TextBlock { Text = $"{v:F2}%", FontSize = 11.5, FontWeight = FontWeight.SemiBold, Classes = { "mono" }, HorizontalAlignment = HorizontalAlignment.Right, Foreground = new SolidColorBrush(Color.Parse("#EF4444")) };
            Grid.SetColumn(vt, 2); row.Children.Add(vt);
            _ctaCostPillarsBox.Children.Add(row);
        }
        var riskL = data.GetObj("portfolio_risk_layer");
        var carryL = data.GetObj("orthogonal_carry_attribution");
        var execL = data.GetObj("execution_optimization");
        Border MakePillar(string t, string desc, Control? extra = null)
        {
            var sp = new StackPanel { Spacing = 4 };
            sp.Children.Add(new TextBlock { Text = t, FontSize = 11.5, FontWeight = FontWeight.SemiBold });
            if (!string.IsNullOrEmpty(desc)) sp.Children.Add(new TextBlock { Text = desc, FontSize = 11, Classes = { "muted" }, TextWrapping = TextWrapping.Wrap });
            if (extra != null) sp.Children.Add(extra);
            var b = new Border { CornerRadius = new CornerRadius(7), BorderThickness = new Thickness(1), Padding = new Thickness(10, 8), Child = sp };
            b.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceSubtleBrush"));
            b.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
            return b;
        }
        string oppMkt = Market == "crypto" ? "tradfi" : "crypto";
        string oppLbl = Market == "crypto" ? "美股 TradFi" : "加密 Crypto";
        var btnCm = new Button { Content = $"冻结参数直投 {oppLbl} 盲测", Classes = { "ghost" }, Padding = new Thickness(9, 4), FontSize = 11 };
        btnCm.Click += async (_, _) => await RunCrossMarketBlindAsync(oppMkt);
        var pilGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("*,8,*"), RowDefinitions = new RowDefinitions("Auto,8,Auto"), Margin = new Thickness(0, 4, 0, 0) };
        var pA = MakePillar("组合聚类降权 (Pillar A)", $"独立押注 N_eff={riskL.GetDouble("avg_effective_n_bets") ?? 0:F2} · 去拥挤降权 {riskL.GetDouble("avg_crowding_haircut_pct") ?? 0:F1}% · 极端高波减仓 {(int)riskL.GetNum("extreme_vol_triggers", 0)} 次");
        var pB = MakePillar("经济学正交 Carry 腿 (Pillar B)", $"源：{carryL.GetStrOr("carry_source", "off")} · 与动量相关 r={carryL.GetDouble("momentum_vs_carry_corr") ?? 0:F2} · 震荡供血 {(int)carryL.GetNum("range_active_bars", 0)} 根");
        var pD = MakePillar("执行层确定性省磨损 (Pillar D)", $"Maker/TWAP 均省 {execL.GetDouble("avg_saved_per_turn_bps") ?? 0:F1} bp/次 · 累计省 {execL.GetDouble("deterministic_saved_pct") ?? 0:F2}% · 插针避险 {(int)execL.GetNum("pin_windows_guarded", 0)} 次");
        var pC = MakePillar("跨市场零调参空间盲测 (Pillar C)", "", btnCm);
        Grid.SetRow(pA, 0); Grid.SetColumn(pA, 0); Grid.SetRow(pB, 0); Grid.SetColumn(pB, 2);
        Grid.SetRow(pD, 2); Grid.SetColumn(pD, 0); Grid.SetRow(pC, 2); Grid.SetColumn(pC, 2);
        pilGrid.Children.Add(pA); pilGrid.Children.Add(pB); pilGrid.Children.Add(pD); pilGrid.Children.Add(pC);
        _ctaCostPillarsBox.Children.Add(pilGrid);

        // 6. 4 种市场状态分账表 + 4 格结论卡
        _ctaRegimeBox.Children.Clear();
        var regArr = data.GetArr("regime_breakdown");
        var gridReg = new SkiaMarketGrid { Height = 148, HeaderHeight = 24, RowHeight = 28, AllowSort = false };
        gridReg.SetColumns(
            new("市场状态", 96, kind: GridColKind.Symbol),
            new("K线数", 64, kind: GridColKind.Numeric),
            new("CTA 收益", 78, kind: GridColKind.Pnl),
            new("Sharpe", 64, kind: GridColKind.Pnl),
            new("MaxDD", 74, kind: GridColKind.Numeric),
            new("胜率", 0, 1, GridColKind.Numeric));
        var regRows = regArr.Select(r =>
        {
            double cr = r.GetDouble("cum_return_pct") ?? 0;
            return ((object)r, new[] { RegimeNameCn(r.GetStr("regime")), $"{(int)r.GetNum("bars", 0)}", $"{(cr >= 0 ? "+" : "")}{cr:F2}%", $"{r.GetDouble("sharpe") ?? 0:F2}", $"-{r.GetDouble("max_drawdown_pct") ?? 0:F2}%", $"{r.GetDouble("win_rate_pct") ?? 0:F1}%" }, 0.0, cr >= 0 ? 1 : -1);
        }).ToList();
        gridReg.SetRows(regRows);
        _ctaRegimeBox.Children.Add(gridReg);
        if (regArr.Count > 0)
        {
            var best = regArr.OrderByDescending(x => x.GetDouble("cum_return_pct") ?? -999).First();
            var worst = regArr.OrderBy(x => x.GetDouble("cum_return_pct") ?? 999).First();
            int posCnt = regArr.Count(x => (x.GetDouble("cum_return_pct") ?? 0) > 0);
            int totBars = regArr.Sum(x => (int)x.GetNum("bars", 0));
            double wWin = totBars > 0 ? regArr.Sum(x => (x.GetDouble("win_rate_pct") ?? 50) * x.GetNum("bars", 0)) / totBars : 50;
            var rFoot = new Grid { ColumnDefinitions = new ColumnDefinitions("*,8,*"), RowDefinitions = new RowDefinitions("Auto,8,Auto") };
            var rf0 = MakeSmallMetric("主力利润池", $"{RegimeNameCn(best.GetStr("regime"))} ({(best.GetDouble("cum_return_pct") ?? 0):+0.00;-0.00}%)", "#22C55E");
            var rf1 = MakeSmallMetric("主要磨损失血区", $"{RegimeNameCn(worst.GetStr("regime"))} ({(worst.GetDouble("cum_return_pct") ?? 0):+0.00;-0.00}%)", "#EF4444");
            var rf2 = MakeSmallMetric("体制覆盖与加权胜率", $"{posCnt}/{regArr.Count} 正收益 · {wWin:F1}%");
            var rf3 = MakeSmallMetric("体制自适应调优建议", $"「{RegimeNameCn(worst.GetStr("regime"))}」承压：建议抬高门控过滤衰退趋势");
            Grid.SetRow(rf0, 0); Grid.SetColumn(rf0, 0); Grid.SetRow(rf1, 0); Grid.SetColumn(rf1, 2);
            Grid.SetRow(rf2, 2); Grid.SetColumn(rf2, 0); Grid.SetRow(rf3, 2); Grid.SetColumn(rf3, 2);
            rFoot.Children.Add(rf0); rFoot.Children.Add(rf1); rFoot.Children.Add(rf2); rFoot.Children.Add(rf3);
            _ctaRegimeBox.Children.Add(rFoot);
        }
    }

    private async Task GenerateCtaLlmReviewAsync()
    {
        await WithLoaderAsync("生成 LLM 大模型科研审稿官诊断书…", async () =>
        {
            var payload = new Dictionary<string, object?> { ["use_llm"] = true, ["market"] = Market, ["interval"] = Interval, ["data_richness"] = _txtWhBadge.Text };
            if (_lastCtaData is JsonElement cta && cta.ValueKind == JsonValueKind.Object) payload["cta_summary"] = cta.GetObj("stage_b_oos_20");
            var res = await _host.Api.PostAsync("/api/research/llm/diagnose", payload);
            if (!res.Ok) { _ctaLlmDiagTxt.Text = $"诊断失败：{res.Error}"; return; }
            var d = res.Data;
            var aud = d.GetObj("audit");
            if (aud.ValueKind != JsonValueKind.Object) aud = d;
            var lines = new List<string>();
            if (!string.IsNullOrEmpty(aud.GetStr("headline"))) lines.Add($"【{aud.GetStrOr("grade", "AI 审稿")}】{aud.GetStr("headline")}");
            if (!string.IsNullOrEmpty(aud.GetStr("edge_diagnosis"))) lines.Add($"• 边际诊断：{aud.GetStr("edge_diagnosis")}");
            if (!string.IsNullOrEmpty(aud.GetStr("overfit_and_cost"))) lines.Add($"• 过拟合与摩擦：{aud.GetStr("overfit_and_cost")}");
            if (!string.IsNullOrEmpty(aud.GetStr("regime_advice"))) lines.Add($"• 体制建议：{aud.GetStr("regime_advice")}");
            _ctaLlmDiagTxt.Text = lines.Count > 0 ? string.Join("\n", lines) : JsonSerializer.Serialize(d, new JsonSerializerOptions { WriteIndented = true });
        });
    }

    private async Task RunCrossMarketBlindAsync(string targetMarket)
    {
        await WithLoaderAsync($"冻结参数直投 {targetMarket.ToUpperInvariant()} 零调参空间盲测…", async () =>
        {
            var res = await _host.Api.PostAsync("/api/research/cta/cross-market-blind", new
            {
                source_market = Market,
                target_market = targetMarket,
                interval = Interval,
                limit = Limit,
                rebalance_mode = UiFactory.GetComboTag(_cmbCtaRebal, "gp_dynamic"),
                trend_response_mode = UiFactory.GetComboTag(_cmbCtaTrend, "bell_response"),
            });
            if (!res.Ok) { _host.Notify($"跨市场盲测失败：{res.Error}", true); return; }
            var d = res.Data;
            bool pass = d.GetBool(false, "cross_market_passed");
            var sm = d.GetObj("source_metrics");
            var tm = d.GetObj("target_metrics");
            _host.Notify($"{(pass ? "✓ 跨市场盲测通过" : "✗ 单市场过拟合拦截")} · 源 SR {sm.GetDouble("full_sharpe") ?? 0:F2} → 目标 SR {tm.GetDouble("full_sharpe") ?? 0:F2}", !pass);
        });
    }

    private async Task LoadStrategiesAsync(bool force)
    {
        if (!force && _stratLoaded) return;
        await WithLoaderAsync("加载策略目录…", async () =>
        {
            var tAll = _host.Api.GetAsync("/api/strategies");
            var tCust = _host.Api.GetAsync("/api/strategies/custom");
            await Task.WhenAll(tAll, tCust);
            var custIds = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            if (tCust.Result.Ok) foreach (var x in tCust.Result.Data.GetArr("loaded")) custIds.Add(x.GetStr("id", "strategy_id", "name"));

            var all = tAll.Result.Ok ? tAll.Result.Data.GetArr("strategies") : [];
            var rows = all.Select(s =>
            {
                string id = s.GetStr("id", "strategy_id", "name");
                bool isCust = s.GetBool(false, "is_custom", "custom") || custIds.Contains(id);
                return new StratRow(id, s.GetStr("label_cn", "label", "title", "name"), isCust ? "自定义 .py" : "内置数学", isCust, s.GetStr("description", "summary"));
            }).ToList();
            _gridStrats.SetRows(rows, r => [r.Id, r.Name, r.Source, r.Desc]);
            _stratLoaded = true;
        });
    }

    private async Task ViewStrategySourceAsync()
    {
        if (_gridStrats.SelectedItem is not StratRow r || !r.IsCustom) { _host.Notify("请先选中一条自定义 .py 策略", true); return; }
        var res = await _host.Api.GetAsync($"/api/strategies/custom/source?id={Uri.EscapeDataString(r.Id)}");
        if (res.Ok) _host.ShowCode($"策略源码 · {r.Id}", res.Data.GetStr("source", "code"));
        else _host.Notify(res.Error, true);
    }

    private async Task DeleteStrategyAsync()
    {
        if (_gridStrats.SelectedItem is not StratRow r || !r.IsCustom) { _host.Notify("仅支持删除自定义 .py 策略", true); return; }
        var res = await _host.Api.PostAsync("/api/strategies/custom/delete", new { strategy_id = r.Id });
        _host.Notify(res.Ok ? $"已删除 {r.Id}" : res.Error, !res.Ok);
        await LoadStrategiesAsync(true);
    }

    private async Task UploadStrategyAsync()
    {
        var top = TopLevel.GetTopLevel(this);
        if (top?.StorageProvider == null) return;
        var files = await top.StorageProvider.OpenFilePickerAsync(new FilePickerOpenOptions
        {
            Title = "选择自定义 .py 策略文件",
            AllowMultiple = false,
            FileTypeFilter = [new FilePickerFileType("Python 策略文件") { Patterns = ["*.py"] }],
        });
        if (files.Count == 0) return;
        string? localPath = files[0].TryGetLocalPath();
        if (string.IsNullOrEmpty(localPath)) return;
        await WithLoaderAsync($"安全校验并上传 {Path.GetFileName(localPath)}…", async () =>
        {
            string code = await File.ReadAllTextAsync(localPath);
            var res = await _host.Api.PostAsync("/api/strategies/custom/upload", new { filename = Path.GetFileName(localPath), code });
            _host.Notify(res.Ok && res.Data.GetBool(true, "ok") ? "策略上传并通过 AST 安全校验" : $"上传失败：{res.Error}", !res.Ok);
            await LoadStrategiesAsync(true);
        });
    }

    private async Task LoadAiDispatcherAsync(bool force)
    {
        if (!force && _llmLoaded) return;

        // 优先 0ms 秒开两级持久化缓存快照，彻底告别进 AI 调度台坐牢等待
        bool renderedCache = false;
        if (!force)
        {
            bool hasD = DesktopCacheService.TryGet(BackgroundWarmupService.AiDispatcherKey, out var cD, out _);
            bool hasS = DesktopCacheService.TryGet(BackgroundWarmupService.AiShadowKey, out var cS, out _);
            bool hasC = DesktopCacheService.TryGet(BackgroundWarmupService.AiCandsKey, out var cC, out _);
            if (hasD || hasS || hasC)
            {
                if (hasD) ApplyDispatcherStatusPayload(cD);
                if (hasS) ApplyShadowStatusPayload(cS);
                if (hasC) ApplyShadowCandsPayload(cC);
                renderedCache = true;
                _llmLoaded = true;
            }
        }

        async Task FetchAsync()
        {
            var tD = _host.Api.GetAsync("/api/research/dispatcher/status", suppressAuthEvent: true, timeoutSec: 25);
            var tS = _host.Api.GetAsync("/api/research/shadow/status", suppressAuthEvent: true, timeoutSec: 25);
            var tC = _host.Api.GetAsync("/api/research/shadow/live-candidates", suppressAuthEvent: true, timeoutSec: 25);
            await Task.WhenAll(tD, tS, tC);

            if (tD.Result.Ok)
            {
                DesktopCacheService.Set(BackgroundWarmupService.AiDispatcherKey, tD.Result.Data);
                ApplyDispatcherStatusPayload(tD.Result.Data);
            }
            if (tS.Result.Ok)
            {
                DesktopCacheService.Set(BackgroundWarmupService.AiShadowKey, tS.Result.Data);
                ApplyShadowStatusPayload(tS.Result.Data);
            }
            if (tC.Result.Ok)
            {
                DesktopCacheService.Set(BackgroundWarmupService.AiCandsKey, tC.Result.Data);
                ApplyShadowCandsPayload(tC.Result.Data);
            }
            _llmLoaded = true;
        }

        if (renderedCache) _ = FetchAsync();
        else await WithLoaderAsync("加载 7 阶段 AI 调度台与影子盘…", FetchAsync);
    }

    private void ApplyDispatcherStatusPayload(JsonElement d)
    {
        var cfg = d.GetObj("config");
        var evo = d.GetObj("evolution");
        var asymRoot = d.GetObj("asymmetric");
        var latest = d.GetObj("latest_report");
        if (asymRoot.GetArr("factors").Count == 0) asymRoot = latest.GetObj("asymmetric_dispatch");
        var asym = asymRoot.GetObj("counts");
        var alloc = asymRoot.GetObj("budget_allocation");
        var active = d.GetObj("active_run");
        var edfs = d.GetObj("edfs");
        bool running = d.GetBool(false, "running");
        bool autoOn = cfg.GetBool(false, "auto_enabled");
        _dispAutoOn = autoOn;
        _btnDispAuto.Content = autoOn ? "巡航已开" : "7×24 自动巡航";
        UiFactory.SetExclusiveClass(_btnDispAuto, "success", "ghost", autoOn);

        _txtDispState.Text = running ? "运行中" : (autoOn ? "自动值守" : "待命");
        string stHex = running ? "#38BDF8" : (autoOn ? "#22C55E" : "#A1A1AA");
        _txtDispState.Foreground = new SolidColorBrush(Color.Parse(stHex));
        _badgeDispState.Background = new SolidColorBrush(Color.Parse("#22" + stHex[1..]));
        EnsureDispatcherProgressPolling(running);
        _txtDispGen.Text = $"第 {(int)evo.GetNum("generation", 0)} 代";
        _txtDispMode.Text = $"{cfg.GetStrOr("market_mode", "both").ToUpperInvariant()} · {cfg.GetStrOr("interval", "1h")} · 7 阶段自主闭环";
        _txtDispTrials.Text = $"累计试验 {(int)evo.GetNum("cumulative_trials", 0):N0} 次";
        if (edfs.ValueKind == JsonValueKind.Object)
        {
            _txtDispEdfs.Text = edfs.GetStrOr("state", "SLEEPING");
            _txtDispEdfsSub.Text = $"今日 L1 {(int)edfs.GetNum("daily_l1_trials", 0)}/{(int)edfs.GetNum("max_daily_l1_trials", 50)} · 累计分母 N={edfs.GetDouble("cumulative_effective_n") ?? 0:F1}";
        }

        var ctaOpt = latest.GetObj("cta_optimization");
        double oosR = ctaOpt.GetDouble("oos_return_pct") ?? 0;
        _txtCtaAudit.Text = $"{(oosR >= 0 ? "+" : "")}{oosR:F2}%";
        _txtCtaAudit.Foreground = new SolidColorBrush(Color.Parse(oosR >= 0 ? "#22C55E" : "#EF4444"));
        _txtCtaAuditSub.Text = $"盲测夏普 {ctaOpt.GetDouble("oos_sharpe") ?? 0:F2}";

        int nE = (int)asym.GetNum("elite", 0), nC = (int)asym.GetNum("challenger", 0), nP = (int)asym.GetNum("probation", 0), nX = (int)asym.GetNum("pruned", 0);
        _txtAsymSummary.Text = $"精英 {nE} · 挑战 {nC} · 观察 {nP} · 淘汰 {nX}";
        RenderAsymBar(nE, nC, nP, nX);

        double ePct = alloc.GetDouble("elite_pct") ?? (nE > 0 ? 50 : 0);
        double cPct = alloc.GetDouble("challenger_pct") ?? (nC > 0 ? 30 : 0);
        double pPct = alloc.GetDouble("probation_pct") ?? (nP > 0 ? 20 : 0);
        _asymTierBars.SetItems([
            new MetricBarItem($"精英 ({nE})", ePct, $"{ePct:F0}%"),
            new MetricBarItem($"挑战 ({nC})", cPct, $"{cPct:F0}%"),
            new MetricBarItem($"观察 ({nP})", pPct, $"{pPct:F0}%"),
            new MetricBarItem($"淘汰 ({nX})", 0, "0%"),
        ]);

        var fRows = asymRoot.GetArr("factors").Select(f =>
        {
            string fid = f.GetStr("id");
            string tierRaw = f.GetStrOr("tier", "probation").ToLowerInvariant();
            string tierLbl = tierRaw switch { "elite" => "精英", "challenger" => "挑战", "probation" => "观察", _ => "淘汰" };
            string slotRaw = f.GetStrOr("regime_slot", f.GetStrOr("slot", "universal")).ToLowerInvariant();
            string slotLbl = slotRaw switch { "trend" => "趋势槽", "defensive" => "防守槽", _ => "通用槽" };
            double bShare = f.GetDouble("budget_share_pct", "budget_pct") ?? 0;
            double sWt = f.GetDouble("strategy_weight_pct", "weight_pct") ?? 0;
            double isIc = f.GetDouble("is_rank_ic", "rank_ic", "oos_rank_ic") ?? 0;
            double isIcir = f.GetDouble("is_rank_icir", "icir") ?? 0;
            double psiV = f.GetDouble("psi_median") ?? 0;
            double hlV = f.GetDouble("half_life_bars") ?? 0;
            string reason = f.GetStr("reason_cn", "reason_en");
            bool manual = f.GetBool(false, "manual_override");
            return new AsymFacRow(
                fid,
                f.GetStr("name_cn", "name", "id"),
                tierLbl,
                tierRaw,
                slotLbl,
                $"{bShare:F1}% / {sWt:F1}%",
                $"{(isIc >= 0 ? "+" : "")}{isIc:F3} / {isIcir:F2}",
                $"{psiV:F3} · {hlV:F1}b",
                string.IsNullOrEmpty(reason) ? slotLbl : reason,
                isIc,
                manual);
        }).ToList();
        _gridAsymFactors.SetRows(fRows, r => [r.Name, r.Tier, r.Budget, r.IcIcir, r.PsiHl, r.Reason], r => (0, r.RawIc >= 0 ? 1 : -1));

        var stages = (running && active.GetArr("stages").Count > 0) ? active.GetArr("stages") : latest.GetArr("stages");
        RenderStagePipelineRail(stages);
        RenderAiCards(latest);
    }

    private void ApplyShadowStatusPayload(JsonElement s)
    {
        bool decay = s.GetObj("live_promotion").GetObj("alpha_decay").GetBool(false, "decay_alert");
        double? fwd = s.GetDouble("forward_return_pct", "total_return_pct");
        double eqUsd = s.GetDouble("equity_usd", "equity") ?? 10000;
        int steps = (int)s.GetNum("step_count", 0);
        _txtShadowRecipe.Text = s.GetObj("recipe").GetStrOr("label_cn", s.GetStrOr("deployment_id", "未部署配方"));
        _txtShadowEq.Text = JsonExt.FmtUsd(eqUsd);
        _txtShadowRet.Text = JsonExt.FmtPct(fwd);
        _txtShadowRet.Foreground = new SolidColorBrush(Color.Parse((fwd ?? 0) >= 0 ? "#22C55E" : "#EF4444"));
        _txtShadowSteps.Text = $"前向 {JsonExt.FmtPct(fwd)} · 累计 {steps:N0} 步";
        _txtShadowDecay.Text = decay ? "衰减告警" : "状态正常";
        _txtShadowDecay.Foreground = new SolidColorBrush(Color.Parse(decay ? "#EF4444" : "#22C55E"));
        _txtShadowUpd.Text = s.GetStrOr("last_step_utc", "--");

        var gap = s.GetObj("reality_gap");
        var posArr = s.GetArr("positions").Take(4).Select(p => $"{p.GetStr("symbol")} {p.GetDouble("weight_pct") ?? 0:F1}%").ToList();
        string posTxt = posArr.Count > 0 ? string.Join(" · ", posArr) : "空仓待信号";
        var par = s.GetObj("last_parity_audit");
        string parTxt = par.ValueKind == JsonValueKind.Object && !string.IsNullOrEmpty(par.GetStr("verdict"))
            ? $" · 一致性 {par.GetStr("verdict")} ({par.GetDouble("signal_agreement_pct") ?? 0:F1}%)" : "";
        _txtShadowMeta.Text = $"滑点实测 {gap.GetDouble("realized_slippage_bps") ?? 0:F1}bp / 预期 {gap.GetDouble("expected_slippage_bps") ?? 3.0:F1}bp{parTxt} · 持仓：{posTxt}";

        var curveArr = s.GetArr("equity_curve");
        var eqVals = new List<double>();
        var eqLbls = new List<string>();
        foreach (var pt in curveArr)
        {
            double v = pt.GetDouble("equity_usd", "equity", "value") ?? 0;
            if (v <= 0) continue;
            eqVals.Add(v);
            string ts = pt.GetStr("ts", "utc", "t");
            eqLbls.Add(ts.Length >= 16 ? ts[5..16].Replace('T', ' ') : $"#{eqVals.Count}");
        }
        if (eqVals.Count < 2)
        {
            eqVals = [10000.0, eqUsd];
            eqLbls = ["初始", "当前"];
        }
        _shadowEqChart.SetData([new ChartSeries("影子盘净值", Color.Parse("#22C55E"), eqVals, true)], eqLbls, prefix: "$");
    }

    private void ApplyShadowCandsPayload(JsonElement data)
    {
        var cands = data.GetArr("live_candidates");
        if (cands.Count == 0) cands = data.GetArr("candidates");
        var rows = cands.Select(c =>
        {
            string fp = c.GetStr("fingerprint_sha256");
            string fpShort = fp.Length >= 8 ? $" · #{fp[..8]}" : "";
            string rawSt = c.GetStrOr("status", "ready").ToLowerInvariant();
            string dispSt = rawSt switch
            {
                "pending_human_approval" or "pending_approval" => "待人工审批",
                "approved" => "已批准",
                "rejected" => "已驳回",
                "deployed" => "已部署",
                _ => "就绪",
            };
            return new CandRow(
                c.GetStr("candidate_id", "id"),
                c.GetStr("label_cn", "name", "candidate_id") + fpShort,
                JsonExt.FmtPct(c.GetObj("shadow_metrics").GetDouble("forward_return_pct")),
                dispSt,
                JsonSerializer.Serialize(c, new JsonSerializerOptions { WriteIndented = true }));
        }).ToList();
        _gridShadowCands.SetRows(rows, r => [r.Name, r.Metric, r.Status]);
        if (_selectedShadowCand == null && rows.Count > 0) _selectedShadowCand = rows[0];
        else if (_selectedShadowCand != null) _selectedShadowCand = rows.FirstOrDefault(r => r.Id == _selectedShadowCand.Id) ?? rows.FirstOrDefault();
    }

    private void EnsureDispatcherProgressPolling(bool running)
    {
        if (running)
        {
            if (_dispPollTimer == null)
            {
                _dispPollTimer = new DispatcherTimer { Interval = TimeSpan.FromSeconds(3) };
                _dispPollTimer.Tick += async (_, _) =>
                {
                    if (!IsVisible || _activeTab != "ai") { _dispPollTimer?.Stop(); return; }
                    await LoadAiDispatcherAsync(true);
                };
            }
            if (!_dispPollTimer.IsEnabled) _dispPollTimer.Start();
        }
        else
        {
            _dispPollTimer?.Stop();
        }
    }

    private async Task InspectShadowCandidateAsync(CandRow cr)
    {
        bool approve = await PrismDialog.ShowConfirmAsync(
            $"人工审批实盘候选包 · {cr.Name}",
            $"候选 ID：{cr.Id}\n当前状态：{cr.Status} · 前向收益：{cr.Metric}\n\n确认批准该候选包通过人工门禁吗？（批准仅解锁人工审核标记，绝不会自动发送真金实盘委托；点击取消可查看完整配方源码）",
            PrismDialogTone.Info,
            "批准晋级",
            "查看配方");
        if (approve)
        {
            _selectedShadowCand = cr;
            await DecideSelectedShadowCandidateAsync("approve");
        }
        else
        {
            _host.ShowCode($"实盘候选策略包详情 · {cr.Name}", cr.RawJson);
        }
    }

    private async Task DecideSelectedShadowCandidateAsync(string decision)
    {
        if (_selectedShadowCand == null)
        {
            _host.Notify("请先在候选队列中选择一条策略包", true);
            return;
        }
        var target = _selectedShadowCand;
        bool isApprove = decision == "approve";
        await WithLoaderAsync(isApprove ? "提交人工审批通过…" : "提交人工驳回…", async () =>
        {
            var res = await _host.Api.PostAsync("/api/research/shadow/decide-candidate", new
            {
                candidate_id = target.Id,
                decision,
                note = isApprove ? "桌面端人工审核通过" : "桌面端人工审核驳回",
            });
            if (res.Ok)
            {
                _host.PushAlert(
                    isApprove ? "实盘候选已人工批准" : "实盘候选已驳回",
                    $"{target.Name}（{target.Id}）状态已更新。",
                    "risk",
                    isApprove ? "ok" : "warn");
                await LoadAiDispatcherAsync(true);
            }
            else
            {
                _host.Notify($"审批操作失败：{res.Error}", true);
            }
        });
    }

    private async Task ToggleDispatcherAutoAsync()
    {
        await WithLoaderAsync(_dispAutoOn ? "暂停 7×24 自动巡航…" : "开启 7×24 自动巡航…", async () =>
        {
            var res = await _host.Api.PostAsync("/api/research/dispatcher/config", new { auto_enabled = !_dispAutoOn });
            _host.Notify(res.Ok ? (!_dispAutoOn ? "已开启 7×24 AI 自动巡航" : "已暂停 AI 自动巡航") : res.Error, !res.Ok);
            await LoadAiDispatcherAsync(true);
        });
    }

    private void RenderStagePipelineRail(IReadOnlyList<JsonElement> stages)
    {
        _stageRailGrid.Children.Clear();
        string[] shortNames = ["数据仓自检", "截面赛马", "高频筹码", "不公平进化", "HMM 体制", "跨市场盲测", "红队审讯"];
        int count = Math.Min(7, stages.Count);
        int focusIdx = -1;
        for (int k = 0; k < count; k++)
            if (string.Equals(stages[k].GetStrOr("status", ""), "running", StringComparison.OrdinalIgnoreCase)) { focusIdx = k; break; }
        if (focusIdx < 0)
        {
            for (int k = count - 1; k >= 0; k--)
                if (string.Equals(stages[k].GetStrOr("status", ""), "done", StringComparison.OrdinalIgnoreCase)) { focusIdx = k; break; }
        }
        if (focusIdx < 0) focusIdx = 0;

        for (int i = 0; i < count; i++)
        {
            var st = stages[i];
            string status = st.GetStrOr("status", "pending").ToLowerInvariant();
            string lbl = st.GetStrOr("label_cn", shortNames[i]);
            string sum = st.GetStr("summary_cn");
            double ms = st.GetDouble("elapsed_ms") ?? 0;
            string meta = status == "done" ? (ms > 0 ? $"{ms / 1000.0:F1}s" : "OK")
                : (status == "running" ? "执行中" : (status == "warn" ? "跳过" : "待命"));
            string hex = status == "done" ? "#22C55E" : (status == "running" ? "#38BDF8" : (status == "warn" ? "#F59E0B" : "#94A3B8"));

            var inner = new StackPanel { Spacing = 3, HorizontalAlignment = HorizontalAlignment.Center };
            var dotRow = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 5, HorizontalAlignment = HorizontalAlignment.Center };
            dotRow.Children.Add(new Border
            {
                Width = 18, Height = 18, CornerRadius = new CornerRadius(9),
                Background = new SolidColorBrush(Color.Parse("#2A" + hex[1..])),
                BorderBrush = new SolidColorBrush(Color.Parse(hex)),
                BorderThickness = new Thickness(1),
                Child = new TextBlock { Text = status == "done" ? "✓" : $"{i + 1}", FontSize = 10, FontWeight = FontWeight.Bold, Foreground = new SolidColorBrush(Color.Parse(hex)), HorizontalAlignment = HorizontalAlignment.Center, VerticalAlignment = VerticalAlignment.Center },
            });
            dotRow.Children.Add(new TextBlock { Text = meta, FontSize = 10.5, Classes = { "mono" }, Foreground = new SolidColorBrush(Color.Parse(hex)), VerticalAlignment = VerticalAlignment.Center });
            inner.Children.Add(dotRow);
            inner.Children.Add(new TextBlock { Text = shortNames[i], FontSize = 11.5, FontWeight = FontWeight.SemiBold, HorizontalAlignment = HorizontalAlignment.Center, TextTrimming = TextTrimming.CharacterEllipsis });

            var nodeBtn = new Button
            {
                Content = inner,
                Classes = { "ghost" },
                Padding = new Thickness(6, 7),
                CornerRadius = new CornerRadius(8),
                HorizontalAlignment = HorizontalAlignment.Stretch,
                Cursor = new Cursor(StandardCursorType.Hand),
            };
            string capLbl = lbl, capSum = sum, capMeta = meta;
            nodeBtn.Click += (_, _) =>
            {
                _stageDetailTag.Text = $"{capLbl} · {capMeta}";
                _stageDetailTxt.Text = string.IsNullOrEmpty(capSum) ? "该阶段已就绪" : capSum;
            };
            Grid.SetColumn(nodeBtn, i * 2);
            _stageRailGrid.Children.Add(nodeBtn);

            if (i == focusIdx)
            {
                _stageDetailTag.Text = $"{lbl} · {meta}";
                _stageDetailTxt.Text = string.IsNullOrEmpty(sum)
                    ? (status == "running" ? "正在后台执行该阶段计算（每 3 秒自动同步最新进度）…" : "7 阶段全自动闭环运行就绪")
                    : sum;
            }
        }
    }

    private void RenderAsymBar(int e, int c, int p, int x)
    {
        _asymBarGrid.ColumnDefinitions.Clear();
        _asymBarGrid.Children.Clear();
        var parts = new[] { (Math.Max(0.2, (double)e), "#22C55E"), (Math.Max(0.2, (double)c), "#3B82F6"), (Math.Max(0.2, (double)p), "#EAB308"), (Math.Max(0.2, (double)x), "#71717A") };
        for (int i = 0; i < parts.Length; i++)
        {
            _asymBarGrid.ColumnDefinitions.Add(new ColumnDefinition(parts[i].Item1, GridUnitType.Star));
            var b = new Border { Background = new SolidColorBrush(Color.Parse(parts[i].Item2)) };
            Grid.SetColumn(b, i);
            _asymBarGrid.Children.Add(b);
        }
    }

    private void RenderAiCards(JsonElement latest)
    {
        _dispCardsPanel.Children.Clear();
        void AddCard(string tag, string title, string body, string hex)
        {
            if (string.IsNullOrWhiteSpace(body) && string.IsNullOrWhiteSpace(title)) return;
            var sp = new StackPanel { Spacing = 6 };
            var hdr = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*"), ColumnSpacing = 8 };
            var badge = UiFactory.Badge(tag, out _, hex, "#22" + hex[1..]);
            badge.VerticalAlignment = VerticalAlignment.Top;
            badge.Margin = new Thickness(0, 1, 0, 0);
            var titleTb = new TextBlock
            {
                Text = title,
                FontSize = 12.5,
                FontWeight = FontWeight.SemiBold,
                TextWrapping = TextWrapping.Wrap,
                LineHeight = 18,
                VerticalAlignment = VerticalAlignment.Center,
            };
            Grid.SetColumn(badge, 0);
            Grid.SetColumn(titleTb, 1);
            hdr.Children.Add(badge);
            hdr.Children.Add(titleTb);
            sp.Children.Add(hdr);
            if (!string.IsNullOrWhiteSpace(body))
                sp.Children.Add(new TextBlock { Text = body, FontSize = 11.5, Classes = { "muted" }, TextWrapping = TextWrapping.Wrap, LineHeight = 19 });
            _dispCardsPanel.Children.Add(new Border { Classes = { "bento-pane" }, Padding = new Thickness(12, 10), Child = sp });
        }

        var brief = latest.GetObj("plain_brief");
        var bullets = brief.GetArr("bullets_cn").Where(x => x.ValueKind == JsonValueKind.String).Select(x => $"• {x.GetString()}").ToList();
        if (bullets.Count > 0 || !string.IsNullOrEmpty(brief.GetStr("headline_cn")))
            AddCard("托管结论", brief.GetStrOr("headline_cn", "24h 调度摘要"), string.Join("\n", bullets), "#38BDF8");

        var audit = latest.GetObj("ai_audit");
        if (audit.ValueKind == JsonValueKind.Object)
        {
            var lines = new List<string>();
            if (!string.IsNullOrEmpty(audit.GetStr("edge_diagnosis"))) lines.Add($"边际诊断：{audit.GetStr("edge_diagnosis")}");
            if (!string.IsNullOrEmpty(audit.GetStr("overfit_and_cost"))) lines.Add($"过拟合与摩擦：{audit.GetStr("overfit_and_cost")}");
            if (!string.IsNullOrEmpty(audit.GetStr("regime_advice"))) lines.Add($"体制建议：{audit.GetStr("regime_advice")}");
            if (lines.Count > 0) AddCard(audit.GetStrOr("grade", "AI 评审"), audit.GetStrOr("headline", "盲测评审"), string.Join("\n", lines), "#22C55E");

            var hyps = audit.GetArr("next_math_hypotheses").Where(x => x.ValueKind == JsonValueKind.String).Select(x => $"• {x.GetString()}").ToList();
            if (hyps.Count > 0) AddCard("数学假设", $"下轮演进建议 ({hyps.Count})", string.Join("\n", hyps), "#EAB308");

            var reds = audit.GetArr("red_team_interrogation").Where(x => x.ValueKind == JsonValueKind.String).Select(x => $"• {x.GetString()}").ToList();
            if (reds.Count > 0) AddCard("红队质询", $"对抗风控审查 ({reds.Count})", string.Join("\n", reds), "#EF4444");
        }

        if (_dispCardsPanel.Children.Count == 0)
            _dispCardsPanel.Children.Add(new TextBlock { Text = "点击右上角「触发一轮 AI 调度」生成结构化托管结论、数学假设与红队质询卡片", FontSize = 12, Classes = { "caption" }, Margin = new Thickness(6, 12) });
    }

    private async Task RunDispatcherNowAsync()
    {
        await WithLoaderAsync("触发 AI 7 阶段自动进化调度…", async () =>
        {
            var res = await _host.Api.PostAsync("/api/research/dispatcher/run-now", new { market = Market, interval = Interval, use_llm = true });
            _host.Notify(res.Ok ? "AI 调度已触发" : res.Error, !res.Ok);
            await LoadAiDispatcherAsync(true);
        });
    }

    private async Task LlmDiagnoseAsync()
    {
        await WithLoaderAsync("调用大模型深度诊断…", async () =>
        {
            var payload = new Dictionary<string, object?> { ["use_llm"] = true, ["market"] = Market, ["interval"] = Interval, ["data_richness"] = _txtWhBadge.Text };
            if (_lastCsData is JsonElement cs && cs.ValueKind == JsonValueKind.Object) payload["cross_sectional_summary"] = cs.GetObj("summary");
            if (_lastCtaData is JsonElement cta && cta.ValueKind == JsonValueKind.Object) payload["cta_summary"] = cta.GetObj("stage_b_oos_20");
            if (_lastFacEval is JsonElement fv && fv.ValueKind == JsonValueKind.Object) payload["factor_summary"] = fv.GetObj("metrics");
            var res = await _host.Api.PostAsync("/api/research/llm/diagnose", payload);
            if (res.Ok) _host.ShowCode("大模型实时深度诊断报告", JsonSerializer.Serialize(res.Data, new JsonSerializerOptions { WriteIndented = true }));
            else _host.Notify(res.Error, true);
        });
    }

    private async Task PostShadowAsync(string route, object body, string msg)
    {
        await WithLoaderAsync(msg, async () =>
        {
            var res = await _host.Api.PostAsync(route, body);
            _host.Notify(res.Ok ? "执行完成" : res.Error, !res.Ok);
            await LoadAiDispatcherAsync(true);
        });
    }

    public void Dispose()
    {
        _dispPollTimer?.Stop();
        _dispPollTimer = null;
    }
}
