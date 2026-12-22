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
/// 机构级投资工作台与策略监控驾驶舱（HomeView v8.0）：
/// - 顶部核心资产与引擎控制条 + 4 大跨市场策略运行监控卡（美股多因子 / Alpha-X / 预测 Route A / AI 巡航）
/// - 左主区：组合净值走势 + 旁侧风险指标明细卡 + 底部持仓明细与头寸风险贡献柱图
/// - 右市场脉搏：美股三大指数实时条 + 美股 12 板块紧凑热力图（点击直跳 K 线）+ H19 基本面优选与最近成交双标签
/// </summary>
public sealed class HomeView : UserControl, IWorkstationView
{
    private sealed record PosRow(string Sym, string Market, string Account, double Qty, double Avg, double Px, double Pnl, double Wt);
    private sealed record SigRow(string Sym, int Rank, double Score, double Wt, double Qual, double Mom);
    private sealed record FillRow(string Time, string Sym, string Side, double Qty, double Px, double Notional);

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
    private bool _isCryptoMode;
    private string _rightTab = "signals";
    private JsonElement _lastMtmTradfi;
    private JsonElement _lastMtmCrypto;
    private JsonElement _lastCryptoOmni;
    private JsonElement _lastStatus;

    // 顶部资产与控制
    private readonly Button _btnTradfi;
    private readonly Button _btnCrypto;
    private readonly TextBlock _txtEquity = new() { Text = "$--", FontSize = 15, FontWeight = FontWeight.Bold, Classes = { "mono" } };
    private readonly TextBlock _txtCash = new() { Text = "--", FontSize = 12, Classes = { "mono" } };
    private readonly TextBlock _txtRet = new() { Text = "--", FontSize = 12.5, FontWeight = FontWeight.SemiBold, Classes = { "mono" } };
    private readonly TextBlock _txtRisk = new() { Text = "--", FontSize = 12, Classes = { "mono" } };
    private readonly Border _modePillBorder;
    private readonly TextBlock _txtMode = new() { Text = "模拟盘 · PAPER", FontSize = 11, FontWeight = FontWeight.SemiBold, Classes = { "mono" }, VerticalAlignment = VerticalAlignment.Center };
    private readonly Button _venuePillBtn;
    private readonly ContentControl _venueLogoSlot = new() { VerticalAlignment = VerticalAlignment.Center };
    private readonly TextBlock _txtVenueName = new() { Text = "Charles Schwab 嘉信", FontSize = 11.5, FontWeight = FontWeight.Medium, VerticalAlignment = VerticalAlignment.Center };
    private readonly TextBlock _txtRun = new() { Text = "运行中", FontSize = 12, FontWeight = FontWeight.SemiBold };
    private readonly Avalonia.Controls.Shapes.Ellipse _latDot = new() { Width = 6, Height = 6, Fill = new SolidColorBrush(Color.Parse("#22C55E")), VerticalAlignment = VerticalAlignment.Center };
    private readonly TextBlock _txtLatency = new() { Text = "-- ms", FontSize = 11, FontWeight = FontWeight.SemiBold, Classes = { "mono" }, VerticalAlignment = VerticalAlignment.Center };
    private JsonElement _lastTradfiStatus;
    private JsonElement _lastCryptoStatus;
    private JsonElement _lastPredOverview;
    private JsonElement _lastAutopilot;
    private DateTime _lastNetRefreshUtc = DateTime.MinValue;
    private readonly Button _latBtn;
    private long _lastEngineRttMs = -1;
    private long _lastEngineP50Ms = -1;
    private long _cryptoVenueRttMs = -1;
    private string _cryptoVenueRttSource = "";
    private DateTime _lastCryptoPingUtc = DateTime.MinValue;
    private bool _cryptoPingInFlight;
    private static readonly System.Net.Http.HttpClient CryptoPingClient = CreateCryptoPingClient();

    private static System.Net.Http.HttpClient CreateCryptoPingClient()
    {
        var handler = new System.Net.Http.SocketsHttpHandler
        {
            ConnectTimeout = TimeSpan.FromSeconds(2),
            PooledConnectionLifetime = TimeSpan.FromMinutes(3),
            UseProxy = true,
        };
        return new System.Net.Http.HttpClient(handler) { Timeout = TimeSpan.FromSeconds(3) };
    }

    // 4 大策略运行监控卡
    private readonly TextBlock _stTradfiVal, _stTradfiSub, _stTradfiBadge;
    private readonly TextBlock _stCryptoVal, _stCryptoSub, _stCryptoBadge;
    private readonly TextBlock _stPredVal, _stPredSub, _stPredBadge;
    private readonly TextBlock _stAutoVal, _stAutoSub, _stAutoBadge;

    private readonly Grid _stratStrip;
    private readonly Border _pChart;
    private readonly Border _pRiskSide;
    private readonly GridSplitter _spLt;
    private readonly Grid _leftTopGrid;
    private readonly Grid _leftBotGrid;
    private readonly GridSplitter _spLm;
    private readonly Grid _leftMain;
    private readonly Border _pMarketPulse;
    private readonly Border _pRightBot;
    private readonly GridSplitter _spRc;
    private readonly Grid _rightCol;
    private readonly GridSplitter _spBody;
    private readonly Grid _bodyGrid;

    // 净值图 + 旁侧风险指标卡
    private readonly LineChartControl _equityChart = new();
    private readonly TextBlock _txtChartMeta = new() { Text = "等待同步…", FontSize = 11, Classes = { "caption", "mono" } };
    private readonly TextBlock _rkDd = new() { Text = "--", FontSize = 12, FontWeight = FontWeight.SemiBold, Classes = { "mono" }, HorizontalAlignment = HorizontalAlignment.Right };
    private readonly TextBlock _rkExp = new() { Text = "--", FontSize = 12, FontWeight = FontWeight.SemiBold, Classes = { "mono" }, HorizontalAlignment = HorizontalAlignment.Right };
    private readonly TextBlock _rkPosCnt = new() { Text = "--", FontSize = 12, FontWeight = FontWeight.SemiBold, Classes = { "mono" }, HorizontalAlignment = HorizontalAlignment.Right };
    private readonly TextBlock _rkRegime = new() { Text = "--", FontSize = 12, FontWeight = FontWeight.SemiBold, Classes = { "mono" }, HorizontalAlignment = HorizontalAlignment.Right };
    private readonly TextBlock _rkSurv = new() { Text = "--", FontSize = 12, FontWeight = FontWeight.SemiBold, Classes = { "mono" }, HorizontalAlignment = HorizontalAlignment.Right };
    private readonly TextBlock _rkScore = new() { Text = "--", FontSize = 12, FontWeight = FontWeight.SemiBold, Classes = { "mono" }, HorizontalAlignment = HorizontalAlignment.Right };
    private readonly ProgressBar _pbConc = new() { Minimum = 0, Maximum = 100, Value = 0, Height = 5, CornerRadius = new CornerRadius(3), Foreground = new SolidColorBrush(Color.Parse("#3B82F6")) };
    private readonly TextBlock _lblConc = new() { Text = "0.0% / 58%", FontSize = 10.5, Classes = { "mono", "caption" }, HorizontalAlignment = HorizontalAlignment.Right };
    private readonly ProgressBar _pbDd = new() { Minimum = 0, Maximum = 100, Value = 0, Height = 5, CornerRadius = new CornerRadius(3), Foreground = new SolidColorBrush(Color.Parse("#22C55E")) };
    private readonly TextBlock _lblDd = new() { Text = "0.0% / 8%", FontSize = 10.5, Classes = { "mono", "caption" }, HorizontalAlignment = HorizontalAlignment.Right };
    private readonly ProgressBar _pbCal = new() { Minimum = 0, Maximum = 100, Value = 0, Height = 5, CornerRadius = new CornerRadius(3), Foreground = new SolidColorBrush(Color.Parse("#A78BFA")) };
    private readonly TextBlock _lblCal = new() { Text = "0 / 100", FontSize = 10.5, Classes = { "mono", "caption" }, HorizontalAlignment = HorizontalAlignment.Right };

    // 底部：持仓 + 头寸风险贡献柱图
    private readonly SkiaMarketGrid _gridPos = new() { HeaderHeight = 26, RowHeight = 27, EmptyText = "当前空仓（现金 100%）" };
    private readonly TextBlock _txtPosCnt = new() { Text = "0 项", FontSize = 11, Classes = { "caption", "mono" } };
    private readonly SkiaMetricBars _barsRisk = new() { PrimaryLegend = "仓位权重%", SecondaryLegend = "风险贡献%", EmptyText = "当前空仓 · 零敞口风险" };

    // 右侧：美股/加密双模式动态风向标 + 12 板块紧凑热力图 + 信号/成交双标签
    private readonly TextBlock _pulseTitle = new() { Text = "美股三大指数 & 12 板块热力图", FontSize = 12, FontWeight = FontWeight.Medium, VerticalAlignment = VerticalAlignment.Center };
    private readonly TextBlock _posPaneTitle = new() { Text = "美股组合持仓 · 双击看 K 线", FontSize = 12, FontWeight = FontWeight.Medium, VerticalAlignment = VerticalAlignment.Center };
    private readonly TextBlock _riskPaneTitle = new() { Text = "美股风险贡献分析", FontSize = 12, FontWeight = FontWeight.Medium, VerticalAlignment = VerticalAlignment.Center };
    private readonly (TextBlock Lbl, TextBlock Px, TextBlock Chg)[] _miniIdxSlots = new (TextBlock, TextBlock, TextBlock)[3];
    private string[] _miniIdxSyms = ["QQQ", "SPY", "DIA"];
    private readonly SkiaMarketHeatmap _miniHeatmap = new() { Columns = 3, CompactMode = true };
    private readonly Button _btnTabSig;
    private readonly Button _btnTabFills;
    private readonly SkiaMarketGrid _gridSig = new() { HeaderHeight = 25, RowHeight = 25, EmptyText = "暂无 H19 基本面优选信号" };
    private readonly SkiaMarketGrid _gridFills = new() { HeaderHeight = 25, RowHeight = 25, IsVisible = false, EmptyText = "暂无最近成交记录" };

    public HomeView(WorkstationHost host)
    {
        _host = host;

        // ─── 1. 顶部资产与控制条 ────────────────────────────────────
        var segTrack = new Border { CornerRadius = new CornerRadius(14), BorderThickness = new Thickness(1), Padding = new Thickness(2), Margin = new Thickness(0, 0, 12, 0) };
        segTrack.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceSubtleBrush"));
        segTrack.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
        var segSp = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 2 };
        _btnTradfi = new Button { Content = "美股", CornerRadius = new CornerRadius(12), Padding = new Thickness(12, 3), FontSize = 11.5, FontWeight = FontWeight.SemiBold, BorderThickness = new Thickness(0), Cursor = new Avalonia.Input.Cursor(Avalonia.Input.StandardCursorType.Hand) };
        _btnCrypto = new Button { Content = "加密", CornerRadius = new CornerRadius(12), Padding = new Thickness(12, 3), FontSize = 11.5, FontWeight = FontWeight.SemiBold, BorderThickness = new Thickness(0), Cursor = new Avalonia.Input.Cursor(Avalonia.Input.StandardCursorType.Hand) };
        // 美股 ⇄ 加密 0ms 瞬间切换：先用内存缓存秒绘全部净值、持仓、热力图与信号，后台静默刷新，彻底告别切换坐牢！
        _btnTradfi.Click += (_, _) => SwitchMarketInstant(false);
        _btnCrypto.Click += (_, _) => SwitchMarketInstant(true);
        segSp.Children.Add(_btnTradfi); segSp.Children.Add(_btnCrypto);
        segTrack.Child = segSp;

        _modePillBorder = new Border
        {
            CornerRadius = new CornerRadius(10),
            BorderThickness = new Thickness(1),
            Padding = new Thickness(8, 2.5),
            Background = new SolidColorBrush(Color.Parse("#223B82F6")),
            BorderBrush = new SolidColorBrush(Color.Parse("#663B82F6")),
            VerticalAlignment = VerticalAlignment.Center,
            Child = _txtMode,
        };
        _txtMode.Foreground = new SolidColorBrush(Color.Parse("#60A5FA"));

        var venueSp = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 6, VerticalAlignment = VerticalAlignment.Center };
        _venueLogoSlot.Content = VenueBrandLogos.CreateBadge(VenueBrandLogos.UsBrokers[0], 18);
        venueSp.Children.Add(_venueLogoSlot);
        venueSp.Children.Add(_txtVenueName);
        _venuePillBtn = new Button
        {
            Content = venueSp,
            Classes = { "ghost" },
            Padding = new Thickness(8, 3),
            CornerRadius = new CornerRadius(10),
            BorderThickness = new Thickness(1),
            Cursor = new Avalonia.Input.Cursor(Avalonia.Input.StandardCursorType.Hand),
        };
        _venuePillBtn.Bind(Button.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
        _venuePillBtn.Click += (_, _) => _host.NavigateToSettingsSection(_isCryptoMode ? "crypto-exchange" : "tradfi-broker");
        ToolTip.SetTip(_venuePillBtn, "点击切换或配置当前交易平台凭据");

        var latRow = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 5, VerticalAlignment = VerticalAlignment.Center };
        latRow.Children.Add(_latDot);
        latRow.Children.Add(_txtLatency);
        var latBtn = new Button
        {
            Content = latRow,
            Classes = { "ghost" },
            CornerRadius = new CornerRadius(10),
            BorderThickness = new Thickness(1),
            Padding = new Thickness(8, 2.5),
            VerticalAlignment = VerticalAlignment.Center,
            Cursor = new Avalonia.Input.Cursor(Avalonia.Input.StandardCursorType.Hand),
        };
        _latBtn = latBtn;
        latBtn.Bind(Button.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceSubtleBrush"));
        latBtn.Bind(Button.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
        ToolTip.SetTip(latBtn, "点击展开延迟监测（美股: 本地引擎/券商链路 · 加密: 当前交易所实时 RTT）");
        latBtn.Click += (_, _) => ShowLatencyBreakdownFlyout(latBtn);

        _host.Api.OnTelemetryUpdated += snap => Avalonia.Threading.Dispatcher.UIThread.Post(() =>
        {
            long ms = snap.EngineRttMs > 0 ? snap.EngineRttMs : snap.EngineP50Ms;
            if (ms <= 0) return;
            _lastEngineRttMs = ms;
            _lastEngineP50Ms = snap.EngineP50Ms > 0 ? snap.EngineP50Ms : ms;
            UpdateLatencyBadge();
        });
        _ = _host.Api.GetAsync("/api/ping", suppressAuthEvent: true, timeoutSec: 4);

        // 响应式防重叠顶栏（窄窗自动平滑折行，彻底杜绝总净值与右侧按钮叠字！）
        var leftBar = new WrapPanel { Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center };
        foreach (Control c in new Control[]
        {
            segTrack, _modePillBorder, _venuePillBtn,
            InlineMetric("总净值", _txtEquity),
            InlineMetric("现金", _txtCash),
            InlineMetric("累计收益", _txtRet),
            InlineMetric("风控", _txtRisk),
            InlineMetric("引擎", _txtRun),
            latBtn,
        })
        {
            c.Margin = new Thickness(0, 2, 8, 2);
            leftBar.Children.Add(c);
        }

        var rightBar = new WrapPanel { Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center };
        var btnStart = new Button { Content = "启动", Classes = { "success" }, Padding = new Thickness(9, 4) };
        btnStart.Click += async (_, _) => await RunEngineActionAsync("/api/resume", "已恢复自动巡航");
        var btnPause = new Button { Content = "暂停", Classes = { "ghost" }, Padding = new Thickness(9, 4) };
        btnPause.Click += async (_, _) => await RunEngineActionAsync("/api/autopilot/control", "已暂停自动任务", new { enabled = false });
        var btnRunOnce = new Button { Content = "运行一轮", Classes = { "ghost" }, Padding = new Thickness(9, 4) };
        btnRunOnce.Click += async (_, _) => await RunEngineActionAsync("/api/autopilot/run", "已触发单轮执行", new { job_id = _isCryptoMode ? "crypto_alpha_x" : "tradfi_h19_watchlist" });
        var btnHolo3D = new Button { Content = "3D 全息星仪", Classes = { "ghost" }, Padding = new Thickness(9, 4) };
        btnHolo3D.Click += (_, _) => _host.Navigate("mission");
        var btnMarket = new Button { Content = "市场分析 →", Classes = { "ghost" }, Padding = new Thickness(9, 4) };
        btnMarket.Click += (_, _) => _host.Navigate("market");
        var btnLayout = new Button { Content = "布局定制", Classes = { "ghost" }, Padding = new Thickness(9, 4) };
        btnLayout.Click += (_, _) => ShowLayoutCustomizerFlyout(btnLayout);
        var btnGoTrade = new Button { Content = "图表交易 →", Classes = { "primary" }, Padding = new Thickness(10, 4) };
        btnGoTrade.Click += (_, _) => _host.OpenSymbolInTrade(_isCryptoMode ? "crypto" : "tradfi", _isCryptoMode ? "BTCUSDT" : "NVDA");
        foreach (Control c in new Control[] { btnStart, btnPause, btnRunOnce, btnHolo3D, btnLayout, btnMarket, btnGoTrade })
        {
            c.Margin = new Thickness(0, 2, 6, 2);
            rightBar.Children.Add(c);
        }

        // 防碰撞流式双区顶栏：宽屏左右分列，窄窗右区自动下沉折行，物理上绝不与总净值/盈亏重叠
        var topFlow = new Grid
        {
            ColumnDefinitions = new ColumnDefinitions("*,Auto"),
            RowDefinitions = new RowDefinitions("Auto,Auto"),
            ColumnSpacing = 10,
            RowSpacing = 4,
        };
        Grid.SetColumn(leftBar, 0); Grid.SetRow(leftBar, 0);
        Grid.SetColumn(rightBar, 1); Grid.SetRow(rightBar, 0);
        topFlow.Children.Add(leftBar);
        topFlow.Children.Add(rightBar);
        topFlow.PropertyChanged += (_, ev) =>
        {
            if (ev.Property != BoundsProperty) return;
            bool stacked = topFlow.Bounds.Width > 0 && topFlow.Bounds.Width < 1340;
            if (stacked)
            {
                Grid.SetColumn(leftBar, 0); Grid.SetColumnSpan(leftBar, 2); Grid.SetRow(leftBar, 0);
                Grid.SetColumn(rightBar, 0); Grid.SetColumnSpan(rightBar, 2); Grid.SetRow(rightBar, 1);
            }
            else
            {
                Grid.SetColumn(leftBar, 0); Grid.SetColumnSpan(leftBar, 1); Grid.SetRow(leftBar, 0);
                Grid.SetColumn(rightBar, 1); Grid.SetColumnSpan(rightBar, 1); Grid.SetRow(rightBar, 0);
            }
        };
        var topBar = new Border { Classes = { "toolbar" }, ClipToBounds = true, Child = topFlow };

        // ─── 2. 4 大策略运行监控卡条（带 3D 指针流光全息边框） ────────────
        _stratStrip = new Grid
        {
            ColumnDefinitions = new ColumnDefinitions("*,*,*,*"),
            ColumnSpacing = 8,
            Margin = new Thickness(0, 0, 0, 8),
        };
        var c1 = MakeStrategyCard("美股多因子精选 · H19", "#3B82F6", out _stTradfiVal, out _stTradfiSub, out _stTradfiBadge, () => _host.Navigate("research"));
        var c2 = MakeStrategyCard("Alpha-X 加密永续", "#F59E0B", out _stCryptoVal, out _stCryptoSub, out _stCryptoBadge, () => _host.Navigate("crypto"));
        var c3 = MakeStrategyCard("Polymarket Route A 预测", "#22C55E", out _stPredVal, out _stPredSub, out _stPredBadge, () => _host.Navigate("prediction"));
        var c4 = MakeStrategyCard("AI 进化与自动巡航", "#A78BFA", out _stAutoVal, out _stAutoSub, out _stAutoBadge, () => _host.Navigate("risk"));
        Grid.SetColumn(c1, 0); Grid.SetColumn(c2, 1); Grid.SetColumn(c3, 2); Grid.SetColumn(c4, 3);
        _stratStrip.Children.Add(c1); _stratStrip.Children.Add(c2); _stratStrip.Children.Add(c3); _stratStrip.Children.Add(c4);

        // ─── 3. 左侧主区：净值曲线 + 风险指标与限额监控卡 / 持仓 + 风险贡献柱图 ──
        var riskTopSp = new StackPanel { Spacing = 5, Margin = new Thickness(12, 8, 12, 6) };
        riskTopSp.Children.Add(MakeKvRow("最大回撤", _rkDd));
        riskTopSp.Children.Add(MakeKvRow("当前敞口", _rkExp));
        riskTopSp.Children.Add(MakeKvRow("活跃头寸", _rkPosCnt));
        riskTopSp.Children.Add(MakeKvRow("市场体制", _rkRegime));
        riskTopSp.Children.Add(MakeKvRow("生存纪律", _rkSurv));
        riskTopSp.Children.Add(MakeKvRow("综合评分", _rkScore));

        var riskSep = new Border { Height = 1, Margin = new Thickness(0, 4, 0, 4) };
        riskSep.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
        riskTopSp.Children.Add(riskSep);
        riskTopSp.Children.Add(new TextBlock { Text = "风控红线余量", FontSize = 11, FontWeight = FontWeight.SemiBold, Classes = { "muted" }, Margin = new Thickness(0, 0, 0, 1) });
        riskTopSp.Children.Add(MakeMiniMeter("单仓集中度", _lblConc, _pbConc));
        riskTopSp.Children.Add(MakeMiniMeter("日亏熔断线", _lblDd, _pbDd));
        riskTopSp.Children.Add(MakeMiniMeter("预测实盘解锁", _lblCal, _pbCal));

        var btnToRisk = new Button { Content = "组合风险归因 →", Classes = { "ghost" }, HorizontalAlignment = HorizontalAlignment.Stretch, Padding = new Thickness(8, 5), FontSize = 11 };
        btnToRisk.Click += (_, _) => _host.Navigate("risk");

        var riskDock = new DockPanel();
        DockPanel.SetDock(btnToRisk, Dock.Bottom);
        btnToRisk.Margin = new Thickness(12, 4, 12, 10);
        riskDock.Children.Add(btnToRisk);
        // 隐藏悬空白色滚动条（仍支持鼠标滚轮顺滑滚动），彻底消除图 1 滚动条遮挡数字的问题
        riskDock.Children.Add(new ScrollViewer { VerticalScrollBarVisibility = Avalonia.Controls.Primitives.ScrollBarVisibility.Hidden, Content = riskTopSp });

        _pChart = UiFactory.BentoPane("组合净值走势", _txtChartMeta, _equityChart);
        _pRiskSide = UiFactory.BentoPane("风险指标与红线", riskDock);

        _leftTopGrid = new Grid
        {
            ColumnDefinitions = { UiFactory.ColStar(1, 200), UiFactory.ColFixed(8), new ColumnDefinition(216, GridUnitType.Pixel) { MinWidth = 180, MaxWidth = 320 } },
        };
        Grid.SetColumn(_pChart, 0);
        _spLt = UiFactory.BentoSplitCol(); Grid.SetColumn(_spLt, 1);
        Grid.SetColumn(_pRiskSide, 2);
        _leftTopGrid.Children.Add(_pChart); _leftTopGrid.Children.Add(_spLt); _leftTopGrid.Children.Add(_pRiskSide);

        _gridPos.SetColumns(
            new("代码", 0, 0.95f, GridColKind.Symbol),
            new("账户", 0, 0.90f, GridColKind.Badge, GridColAlign.Center),
            new("数量", 0, 0.85f, GridColKind.Numeric),
            new("成本", 0, 0.90f, GridColKind.Numeric),
            new("现价", 0, 0.90f, GridColKind.Numeric),
            new("盈亏 / 占比", 0, 1.55f, GridColKind.Pnl));
        _gridPos.RowDoubleClicked += obj => { if (obj is PosRow p) _host.OpenSymbolInTrade(p.Market, p.Sym); };
        var pPos = MakeCustomPulsePane(_posPaneTitle, _txtPosCnt, _gridPos);
        var pRiskBars = MakeCustomPulsePane(_riskPaneTitle, new TextBlock { Text = "" }, _barsRisk);

        _leftBotGrid = new Grid
        {
            ColumnDefinitions = { UiFactory.ColStar(1.35, 200), UiFactory.ColFixed(8), UiFactory.ColStar(0.85, 140) },
        };
        Grid.SetColumn(pPos, 0);
        var spLb = UiFactory.BentoSplitCol(); Grid.SetColumn(spLb, 1);
        Grid.SetColumn(pRiskBars, 2);
        _leftBotGrid.Children.Add(pPos); _leftBotGrid.Children.Add(spLb); _leftBotGrid.Children.Add(pRiskBars);

        _leftMain = new Grid
        {
            RowDefinitions = { UiFactory.RowStar(1.18, 170), UiFactory.RowFixed(8), UiFactory.RowStar(0.92, 130) },
        };
        Grid.SetRow(_leftTopGrid, 0);
        _spLm = UiFactory.BentoSplitRow(); Grid.SetRow(_spLm, 1);
        Grid.SetRow(_leftBotGrid, 2);
        _leftMain.Children.Add(_leftTopGrid); _leftMain.Children.Add(_spLm); _leftMain.Children.Add(_leftBotGrid);

        // ─── 4. 右侧市场脉搏区：美股/加密动态风向标 + 12 板块热力图 + 信号/成交 ──
        var idxRow = new Grid { ColumnDefinitions = new ColumnDefinitions("*,*,*"), ColumnSpacing = 6, Margin = new Thickness(8, 8) };
        var idxSpecs = new[] { "纳指 QQQ", "标普 SPY", "道指 DIA" };
        for (int i = 0; i < 3; i++)
        {
            var box = MakeMiniIdxTile(i, idxSpecs[i], out var lbl, out var px, out var chg);
            _miniIdxSlots[i] = (lbl, px, chg);
            Grid.SetColumn(box, i);
            idxRow.Children.Add(box);
        }
        var btnAllMkt = new Button { Content = "完整市场分析 →", Classes = { "ghost" }, Padding = new Thickness(8, 2), FontSize = 10.5 };
        btnAllMkt.Click += (_, _) => _host.Navigate("market");

        _miniHeatmap.TileClicked += sym => _host.OpenSymbolInTrade(_isCryptoMode ? "crypto" : "tradfi", sym);
        var mktPulseBody = new DockPanel();
        DockPanel.SetDock(idxRow, Dock.Top);
        mktPulseBody.Children.Add(idxRow);
        var hmWrap = new Border { Padding = new Thickness(6, 0, 6, 6), Child = _miniHeatmap };
        mktPulseBody.Children.Add(hmWrap);
        _pMarketPulse = MakeCustomPulsePane(_pulseTitle, btnAllMkt, mktPulseBody);

        // 右下：H19 基本面优选 & 最近成交双标签
        var tabRow = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 4 };
        _btnTabSig = new Button { Content = "H19 基本面优选", Classes = { "seg-active" }, Padding = new Thickness(8, 2), FontSize = 11 };
        _btnTabFills = new Button { Content = "最近成交", Classes = { "seg" }, Padding = new Thickness(8, 2), FontSize = 11 };
        _btnTabSig.Click += (_, _) => SwitchRightTab("signals");
        _btnTabFills.Click += (_, _) => SwitchRightTab("fills");
        tabRow.Children.Add(_btnTabSig); tabRow.Children.Add(_btnTabFills);

        _gridSig.SetColumns(
            new("代码", 62, kind: GridColKind.Symbol),
            new("排名", 48, kind: GridColKind.Badge, align: GridColAlign.Center),
            new("评分", 54, kind: GridColKind.Numeric),
            new("基本面 / 动量", 0, 1, GridColKind.Text));
        _gridSig.RowDoubleClicked += obj => { if (obj is SigRow s) _host.OpenSymbolInTrade(_isCryptoMode ? "crypto" : "tradfi", s.Sym); };
        AttachQuickWatchContextMenu(_gridSig, () => (_gridSig.SelectedData is SigRow s ? s.Sym : null, _isCryptoMode ? "crypto" : "tradfi"));
        AttachQuickWatchContextMenu(_gridPos, () => (_gridPos.SelectedData is PosRow p ? p.Sym : null, _gridPos.SelectedData is PosRow p2 ? p2.Market : (_isCryptoMode ? "crypto" : "tradfi")));

        _gridFills.SetColumns(
            new("时间", 66, kind: GridColKind.Numeric),
            new("代码", 72, kind: GridColKind.Symbol),
            new("方向", 48, kind: GridColKind.Badge, align: GridColAlign.Center),
            new("成交价", 72, kind: GridColKind.Numeric),
            new("成交额", 0, 1, GridColKind.Numeric));

        var sigFillsGrid = new Grid();
        sigFillsGrid.Children.Add(_gridSig);
        sigFillsGrid.Children.Add(_gridFills);
        _pRightBot = UiFactory.BentoPane("信号与执行", tabRow, sigFillsGrid);

        _rightCol = new Grid
        {
            RowDefinitions = { UiFactory.RowStar(1.08, 165), UiFactory.RowFixed(8), UiFactory.RowStar(1.02, 140) },
        };
        Grid.SetRow(_pMarketPulse, 0);
        _spRc = UiFactory.BentoSplitRow(); Grid.SetRow(_spRc, 1);
        Grid.SetRow(_pRightBot, 2);
        _rightCol.Children.Add(_pMarketPulse); _rightCol.Children.Add(_spRc); _rightCol.Children.Add(_pRightBot);

        // ─── 5. 全局拼装（支持自由拼装布局引擎实时重排 · 安全缩小时绝不溢出崩溃） ──
        _bodyGrid = new Grid
        {
            ColumnDefinitions = { UiFactory.ColStar(1.55, 360), UiFactory.ColFixed(8), UiFactory.ColStar(1, 260) },
        };
        Grid.SetColumn(_leftMain, 0);
        _spBody = UiFactory.BentoSplitCol(); Grid.SetColumn(_spBody, 1);
        Grid.SetColumn(_rightCol, 2);
        _bodyGrid.Children.Add(_leftMain); _bodyGrid.Children.Add(_spBody); _bodyGrid.Children.Add(_rightCol);

        var contentDock = new DockPanel { Margin = new Thickness(10, 8, 10, 8) };
        DockPanel.SetDock(_stratStrip, Dock.Top);
        contentDock.Children.Add(_stratStrip);
        contentDock.Children.Add(_bodyGrid);

        var root = new DockPanel { ClipToBounds = true };
        DockPanel.SetDock(topBar, Dock.Top);
        root.Children.Add(topBar);
        root.Children.Add(contentDock);
        Content = root;

        ApplyModeStyle();
        ApplyHomeLayout(HomeLayoutService.Current);
        HomeLayoutService.LayoutChanged += cfg => Avalonia.Threading.Dispatcher.UIThread.Post(() => ApplyHomeLayout(cfg));
        _host.PrivacyMaskChanged += masked => Avalonia.Threading.Dispatcher.UIThread.Post(() =>
        {
            MotionEngine.PlayPrivacyMaskMorph(_txtEquity);
            MotionEngine.PlayPrivacyMaskMorph(_txtCash);
            if (masked)
            {
                _txtEquity.Text = "••••••";
                _txtCash.Text = "••••••";
            }
            else if (_lastStatus.ValueKind == JsonValueKind.Object)
            {
                RenderStatus(_lastStatus, _lastCryptoOmni);
            }
        });
    }

    private void ApplyHomeLayout(HomeLayoutConfig cfg)
    {
        _stratStrip.IsVisible = cfg.ShowStrategies;

        // 净值与风险红线区
        _pChart.IsVisible = cfg.ShowEquity;
        _pRiskSide.IsVisible = cfg.ShowRiskCard;
        _spLt.IsVisible = cfg.ShowEquity && cfg.ShowRiskCard;
        _leftTopGrid.ColumnDefinitions[0].Width = cfg.ShowEquity ? new GridLength(1, GridUnitType.Star) : new GridLength(0);
        _leftTopGrid.ColumnDefinitions[0].MinWidth = cfg.ShowEquity ? 240 : 0;
        _leftTopGrid.ColumnDefinitions[1].Width = (cfg.ShowEquity && cfg.ShowRiskCard) ? new GridLength(8) : new GridLength(0);
        _leftTopGrid.ColumnDefinitions[2].Width = cfg.ShowRiskCard ? new GridLength(228) : new GridLength(0);
        _leftTopGrid.ColumnDefinitions[2].MinWidth = cfg.ShowRiskCard ? 212 : 0;

        bool hasLeftTop = cfg.ShowEquity || cfg.ShowRiskCard;
        bool hasLeftBot = cfg.ShowPositions;
        _leftTopGrid.IsVisible = hasLeftTop;
        _leftBotGrid.IsVisible = hasLeftBot;
        _spLm.IsVisible = hasLeftTop && hasLeftBot;

        int topRow = cfg.SwapTopBottom ? 2 : 0;
        int botRow = cfg.SwapTopBottom ? 0 : 2;
        Grid.SetRow(_leftTopGrid, topRow);
        Grid.SetRow(_leftBotGrid, botRow);
        _leftMain.RowDefinitions[topRow].Height = hasLeftTop ? new GridLength(1.18, GridUnitType.Star) : new GridLength(0);
        _leftMain.RowDefinitions[topRow].MinHeight = hasLeftTop ? 200 : 0;
        _leftMain.RowDefinitions[1].Height = (hasLeftTop && hasLeftBot) ? new GridLength(8) : new GridLength(0);
        _leftMain.RowDefinitions[botRow].Height = hasLeftBot ? new GridLength(0.92, GridUnitType.Star) : new GridLength(0);
        _leftMain.RowDefinitions[botRow].MinHeight = hasLeftBot ? 160 : 0;

        // 右侧热力图与信号区
        _pMarketPulse.IsVisible = cfg.ShowHeatmap;
        _pRightBot.IsVisible = cfg.ShowSignals;
        _spRc.IsVisible = cfg.ShowHeatmap && cfg.ShowSignals;
        _rightCol.RowDefinitions[0].Height = cfg.ShowHeatmap ? new GridLength(1.08, GridUnitType.Star) : new GridLength(0);
        _rightCol.RowDefinitions[0].MinHeight = cfg.ShowHeatmap ? 180 : 0;
        _rightCol.RowDefinitions[1].Height = (cfg.ShowHeatmap && cfg.ShowSignals) ? new GridLength(8) : new GridLength(0);
        _rightCol.RowDefinitions[2].Height = cfg.ShowSignals ? new GridLength(1.02, GridUnitType.Star) : new GridLength(0);
        _rightCol.RowDefinitions[2].MinHeight = cfg.ShowSignals ? 160 : 0;

        bool hasLeft = hasLeftTop || hasLeftBot;
        bool hasRight = cfg.ShowHeatmap || cfg.ShowSignals;
        _leftMain.IsVisible = hasLeft;
        _rightCol.IsVisible = hasRight;
        _spBody.IsVisible = hasLeft && hasRight;

        int lCol = cfg.SwapLeftRight ? 2 : 0;
        int rCol = cfg.SwapLeftRight ? 0 : 2;
        Grid.SetColumn(_leftMain, lCol);
        Grid.SetColumn(_rightCol, rCol);
        _bodyGrid.ColumnDefinitions[lCol].Width = hasLeft ? new GridLength(1.55, GridUnitType.Star) : new GridLength(0);
        _bodyGrid.ColumnDefinitions[lCol].MinWidth = hasLeft ? 340 : 0;
        _bodyGrid.ColumnDefinitions[1].Width = (hasLeft && hasRight) ? new GridLength(8) : new GridLength(0);
        _bodyGrid.ColumnDefinitions[rCol].Width = hasRight ? new GridLength(1, GridUnitType.Star) : new GridLength(0);
        _bodyGrid.ColumnDefinitions[rCol].MinWidth = hasRight ? 280 : 0;
    }

    private void ShowLatencyBreakdownFlyout(Control anchor)
    {
        var snap = _host.Api.LatestTelemetry;
        var sp = new StackPanel { Spacing = 8, Width = 362 };
        var hdr = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
        hdr.Children.Add(new TextBlock { Text = LocaleService.T("通道延迟与交易所 SLA 实时监测", "Channel Latency & Venue SLA Monitor"), FontSize = 13, FontWeight = FontWeight.SemiBold, VerticalAlignment = VerticalAlignment.Center });
        var badge = UiFactory.Badge("TCP_NODELAY", out _, "#22C55E", "#2222C55E");
        Grid.SetColumn(badge, 1); hdr.Children.Add(badge);
        sp.Children.Add(hdr);

        TextBlock RowMetric(string label, string val, string hex)
        {
            var g = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
            g.Children.Add(new TextBlock { Text = label, FontSize = 11.5, Classes = { "muted" }, VerticalAlignment = VerticalAlignment.Center });
            var tb = new TextBlock { Text = val, FontSize = 12, FontWeight = FontWeight.SemiBold, Classes = { "mono" }, Foreground = new SolidColorBrush(Color.Parse(hex)), VerticalAlignment = VerticalAlignment.Center };
            Grid.SetColumn(tb, 1); g.Children.Add(tb);
            sp.Children.Add(g);
            return tb;
        }

        string ColFor(long ms, long ok, long warn) => ms <= 0 ? "#94A3B8" : (ms <= ok ? "#22C55E" : (ms <= warn ? "#F59E0B" : "#EF4444"));
        var tbEng = RowMetric(LocaleService.T("① 本地引擎 IPC (当前 / P50 · 目标<30ms)", "① Local Engine IPC (Cur / P50 · <30ms)"), snap.EngineRttMs > 0 ? $"{snap.EngineRttMs}ms / {snap.EngineP50Ms}ms" : "--", ColFor(snap.EngineP50Ms > 0 ? snap.EngineP50Ms : snap.EngineRttMs, 30, 100));
        if (_isCryptoMode)
        {
            string crV = string.IsNullOrWhiteSpace(_host.ActiveCryptoVenue) ? "Binance" : _host.ActiveCryptoVenue.ToUpperInvariant();
            RowMetric(LocaleService.T($"★ 当前加密所 ({crV} · 目标<100ms)", $"★ Active Crypto ({crV} · <100ms)"), _cryptoVenueRttMs > 0 ? $"{_cryptoVenueRttMs}ms" : LocaleService.T("测速中…", "Probing..."), ColFor(_cryptoVenueRttMs, 100, 220));
        }
        RowMetric(LocaleService.T("② 实时行情通道 (MTM / 盘口)", "② Market Data Feed (MTM / Book)"), snap.MarketFeedMs > 0 ? $"{snap.MarketFeedMs}ms" : LocaleService.T("待采样", "Idle"), ColFor(snap.MarketFeedMs, 250, 600));
        RowMetric(LocaleService.T("③ 交易执行通道 (下单 / 预检)", "③ Order Execution (EMS / Preview)"), snap.VenueExecMs > 0 ? $"{snap.VenueExecMs}ms" : LocaleService.T("待发单", "Idle"), ColFor(snap.VenueExecMs, 350, 800));
        RowMetric(LocaleService.T("④ 重算研究 / AI（已完全隔离）", "④ Research / AI (Isolated)"), snap.LastResearchMs > 0 ? $"{snap.LastResearchMs}ms" : LocaleService.T("空闲", "Idle"), "#94A3B8");

        var slaHint = new Border
        {
            CornerRadius = new CornerRadius(6),
            Padding = new Thickness(9, 6),
            Background = new SolidColorBrush(Color.Parse("#183B82F6")),
            Child = new TextBlock
            {
                Text = LocaleService.T(
                    "SLA 基准：美股券商 (嘉信/IBKR) 300~500ms 属正常；加密交易所 (Binance/OKX/Bybit) 需控制在 <100ms（超标建议启用东京/新加坡云端执行节点）。",
                    "SLA Targets: US Brokers (Schwab/IBKR) 300–500ms normal; Crypto Venues (Binance/OKX/Bybit) target <100ms (use Tokyo/SG Cloud Executor if higher)."),
                FontSize = 10.5,
                Classes = { "muted" },
                TextWrapping = TextWrapping.Wrap,
                LineHeight = 15,
            },
        };
        sp.Children.Add(slaHint);

        var venueListSp = new StackPanel { Spacing = 4 };
        sp.Children.Add(venueListSp);

        var benchOut = new TextBlock { Text = LocaleService.T("点击下方按钮可一键实测本地极速 Ping 与外网全交易所 SLA", "Click below to probe local IPC ping or live external venue SLAs"), FontSize = 11, Classes = { "caption", "mono" }, TextWrapping = TextWrapping.Wrap };
        var btnRow = new Grid { ColumnDefinitions = new ColumnDefinitions("*,6,*") };
        var bPing = new Button { Content = LocaleService.T("极速 Ping 引擎", "Ping Engine"), Classes = { "ghost" }, Padding = new Thickness(8, 4), FontSize = 11, HorizontalAlignment = HorizontalAlignment.Stretch };
        bPing.Click += async (_, _) =>
        {
            var r = await _host.Api.GetAsync("/api/ping", suppressAuthEvent: true, timeoutSec: 5);
            if (!r.Ok) r = await _host.Api.GetAsync("/api/auth/status", suppressAuthEvent: true, timeoutSec: 5);
            tbEng.Text = $"{r.LatencyMs}ms / {_host.Api.LatestTelemetry.EngineP50Ms}ms";
            benchOut.Text = LocaleService.T($"本地引擎直连实测：{r.LatencyMs}ms（已绕过系统代理）", $"Local engine loopback: {r.LatencyMs}ms (proxy bypassed)");
        };
        var bBench = new Button { Content = LocaleService.T("实测外网交易所 SLA", "Benchmark Venue SLA"), Classes = { "primary" }, Padding = new Thickness(8, 4), FontSize = 11, HorizontalAlignment = HorizontalAlignment.Stretch };
        bBench.Click += async (_, _) =>
        {
            bBench.IsEnabled = false;
            venueListSp.Children.Clear();
            benchOut.Text = LocaleService.T("正在并发测速 Schwab / Binance / OKX / Bybit / Polymarket…", "Probing Schwab / Binance / OKX / Bybit / Polymarket...");
            var res = await _host.Api.PostAsync("/api/cloud/net-bench", new { }, suppressAuthEvent: true, timeoutSec: 25);
            bBench.IsEnabled = true;
            if (res.Ok)
            {
                int cnt = 0;
                foreach (var it in res.Data.GetArr("results").Take(6))
                {
                    string v = it.GetStrOr("venue", it.GetStr("name"));
                    double rtt = it.GetNum("rtt_ms", it.GetNum("latency_ms", -1));
                    bool isUs = v.Contains("schwab", StringComparison.OrdinalIgnoreCase) || v.Contains("ibkr", StringComparison.OrdinalIgnoreCase) || v.Contains("alpaca", StringComparison.OrdinalIgnoreCase) || v.Contains("moomoo", StringComparison.OrdinalIgnoreCase) || v.Contains("tradfi", StringComparison.OrdinalIgnoreCase);
                    long okLim = isUs ? 500 : 100;
                    long warnLim = isUs ? 900 : 220;
                    string cHex = rtt < 0 ? "#EF4444" : ColFor((long)Math.Round(rtt), okLim, warnLim);
                    string slaTag = rtt < 0 ? "TIMEOUT" : (rtt <= okLim ? (isUs ? "OK (≤500ms)" : "OK (<100ms)") : (isUs ? "SLOW" : "HIGH (>100ms)"));
                    var rg = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
                    rg.Children.Add(new TextBlock { Text = v, FontSize = 11, Classes = { "muted" } });
                    var rv = new TextBlock { Text = rtt >= 0 ? $"{rtt:0}ms · {slaTag}" : slaTag, FontSize = 11, FontWeight = FontWeight.SemiBold, Classes = { "mono" }, Foreground = new SolidColorBrush(Color.Parse(cHex)) };
                    Grid.SetColumn(rv, 1); rg.Children.Add(rv);
                    venueListSp.Children.Add(rg);
                    cnt++;
                }
                benchOut.Text = cnt > 0 ? LocaleService.T("实测完成（美股 ≤500ms 绿灯 · 加密 <100ms 绿灯）", "Benchmark done (US ≤500ms green · Crypto <100ms green)") : LocaleService.T("测速完成", "Benchmark complete");
            }
            else benchOut.Text = LocaleService.T($"外网测速失败：{res.Error}", $"Benchmark failed: {res.Error}");
        };
        Grid.SetColumn(bPing, 0); Grid.SetColumn(bBench, 2);
        btnRow.Children.Add(bPing); btnRow.Children.Add(bBench);
        sp.Children.Add(btnRow);
        sp.Children.Add(benchOut);

        var card = new Border { CornerRadius = new CornerRadius(8), BorderThickness = new Thickness(0), Padding = new Thickness(14, 12), Child = sp };
        card.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfacePopupGlassBrush"));

        var theme = new Avalonia.Styling.ControlTheme(typeof(FlyoutPresenter));
        theme.Setters.Add(new Avalonia.Styling.Setter(FlyoutPresenter.BackgroundProperty, Brushes.Transparent));
        theme.Setters.Add(new Avalonia.Styling.Setter(FlyoutPresenter.BorderThicknessProperty, new Thickness(0)));
        theme.Setters.Add(new Avalonia.Styling.Setter(FlyoutPresenter.PaddingProperty, new Thickness(0)));
        var fl = new Flyout { Placement = PlacementMode.BottomEdgeAlignedLeft, FlyoutPresenterTheme = theme, Content = card };
        fl.Opened += (_, _) => NativeWindowChrome.ApplyWin11PopupAcrylic(card);
        fl.ShowAt(anchor);
    }

    private void ShowLayoutCustomizerFlyout(Control anchor)
    {
        var cfg = HomeLayoutService.Current;
        var sp = new StackPanel { Spacing = 8, Width = 286 };
        sp.Children.Add(new TextBlock { Text = "总览工作台 · 自由拼装布局", FontSize = 13, FontWeight = FontWeight.SemiBold });

        var presetRow = new Grid { ColumnDefinitions = new ColumnDefinitions("*,6,*,6,*") };
        Button PresetBtn(string lbl, string key)
        {
            var b = new Button { Content = lbl, Classes = { cfg.Preset == key ? "primary" : "ghost" }, Padding = new Thickness(6, 4), FontSize = 11, HorizontalAlignment = HorizontalAlignment.Stretch };
            b.Click += (_, _) => { HomeLayoutService.ApplyPreset(key); _host.Toast($"已切换工作区预设：{lbl}", "ok"); };
            return b;
        }
        var bP1 = PresetBtn("全能研究台", "all_in_one");
        var bP2 = PresetBtn("盘中盯盘流", "intraday_radar");
        var bP3 = PresetBtn("极简净值舱", "clean_equity");
        Grid.SetColumn(bP1, 0); Grid.SetColumn(bP2, 2); Grid.SetColumn(bP3, 4);
        presetRow.Children.Add(bP1); presetRow.Children.Add(bP2); presetRow.Children.Add(bP3);
        sp.Children.Add(presetRow);

        var sep = new Border { Height = 1, Margin = new Thickness(0, 2) };
        sep.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
        sp.Children.Add(sep);

        CheckBox MakeModChk(string label, bool val, Action<bool> setter)
        {
            var cb = new CheckBox { Content = label, IsChecked = val, FontSize = 12 };
            cb.IsCheckedChanged += (_, _) => { setter(cb.IsChecked == true); HomeLayoutService.SaveAndNotify(); };
            return cb;
        }
        sp.Children.Add(MakeModChk("4 大策略状态卡条", cfg.ShowStrategies, v => cfg.ShowStrategies = v));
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
            CornerRadius = new CornerRadius(8),
            BorderThickness = new Thickness(0),
            Padding = new Thickness(14, 12),
            Child = sp,
        };
        card.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfacePopupGlassBrush"));

        var theme = new Avalonia.Styling.ControlTheme(typeof(FlyoutPresenter));
        theme.Setters.Add(new Avalonia.Styling.Setter(FlyoutPresenter.BackgroundProperty, Brushes.Transparent));
        theme.Setters.Add(new Avalonia.Styling.Setter(FlyoutPresenter.BorderThicknessProperty, new Thickness(0)));
        theme.Setters.Add(new Avalonia.Styling.Setter(FlyoutPresenter.PaddingProperty, new Thickness(0)));

        var fly = new Flyout { Placement = PlacementMode.BottomEdgeAlignedRight, FlyoutPresenterTheme = theme, Content = card };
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

    private void SwitchRightTab(string tab)
    {
        _rightTab = tab;
        _gridSig.IsVisible = tab == "signals";
        _gridFills.IsVisible = tab == "fills";
        UiFactory.SetExclusiveClass(_btnTabSig, "seg-active", "seg", tab == "signals");
        UiFactory.SetExclusiveClass(_btnTabFills, "seg-active", "seg", tab == "fills");
    }

    private static StackPanel InlineMetric(string label, TextBlock val)
    {
        var sp = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 4, VerticalAlignment = VerticalAlignment.Center };
        sp.Children.Add(new TextBlock { Text = label, FontSize = 11.5, Classes = { "caption" }, VerticalAlignment = VerticalAlignment.Center });
        val.VerticalAlignment = VerticalAlignment.Center;
        sp.Children.Add(val);
        return sp;
    }

    private static Grid MakeKvRow(string k, TextBlock v)
    {
        var g = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*") };
        var tk = new TextBlock { Text = k, FontSize = 11.5, Classes = { "muted" }, VerticalAlignment = VerticalAlignment.Center };
        Grid.SetColumn(tk, 0); Grid.SetColumn(v, 1);
        g.Children.Add(tk); g.Children.Add(v);
        return g;
    }

    private static StackPanel MakeMiniMeter(string label, TextBlock valTxt, ProgressBar bar)
    {
        var sp = new StackPanel { Spacing = 3, Margin = new Thickness(0, 1, 0, 3) };
        var row = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
        row.Children.Add(new TextBlock { Text = label, FontSize = 10.5, Classes = { "caption" } });
        Grid.SetColumn(valTxt, 1);
        row.Children.Add(valTxt);
        sp.Children.Add(row);
        sp.Children.Add(bar);
        return sp;
    }

    private static Border MakeStrategyCard(string title, string dotHex, out TextBlock valTxt, out TextBlock subTxt, out TextBlock badgeTxt, Action onClick)
    {
        var dot = new Avalonia.Controls.Shapes.Ellipse { Width = 7, Height = 7, Fill = new SolidColorBrush(Color.Parse(dotHex)), VerticalAlignment = VerticalAlignment.Center };
        var tTitle = new TextBlock { Text = title, FontSize = 11.5, FontWeight = FontWeight.SemiBold, VerticalAlignment = VerticalAlignment.Center, TextTrimming = TextTrimming.CharacterEllipsis };
        var left = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 6 };
        left.Children.Add(dot); left.Children.Add(tTitle);

        var badge = UiFactory.Badge("待命", out badgeTxt, "#94A3B8", "#2094A3B8");
        var hdr = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
        Grid.SetColumn(left, 0); Grid.SetColumn(badge, 1);
        hdr.Children.Add(left); hdr.Children.Add(badge);

        valTxt = new TextBlock { Text = "--", FontSize = 15.5, FontWeight = FontWeight.Bold, Classes = { "mono" }, Margin = new Thickness(0, 4, 0, 2) };
        subTxt = new TextBlock { Text = "等待策略状态同步…", FontSize = 10.5, Classes = { "caption" }, TextTrimming = TextTrimming.CharacterEllipsis };

        var sp = new StackPanel { Margin = new Thickness(12, 9) };
        sp.Children.Add(hdr); sp.Children.Add(valTxt); sp.Children.Add(subTxt);
        var card = new Border
        {
            Classes = { "bento-pane" },
            Cursor = new Avalonia.Input.Cursor(Avalonia.Input.StandardCursorType.Hand),
            Child = sp,
        };
        card.PointerPressed += (_, e) => { if (e.GetCurrentPoint(card).Properties.IsLeftButtonPressed) onClick(); };
        return card;
    }

    private static Border MakeCustomPulsePane(TextBlock titleTb, Control rightCtrl, Control body)
    {
        var g = new Grid { RowDefinitions = new RowDefinitions("34,*") };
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
        lblTxt = new TextBlock { Text = label, FontSize = 10.5, Classes = { "caption" } };
        pxTxt = new TextBlock { Text = "--", FontSize = 12.5, FontWeight = FontWeight.Bold, Classes = { "mono" } };
        chgTxt = new TextBlock { Text = "--", FontSize = 10.5, FontWeight = FontWeight.SemiBold, Classes = { "mono", "muted" } };
        var sp = new StackPanel { Spacing = 1 };
        sp.Children.Add(lblTxt);
        sp.Children.Add(pxTxt);
        sp.Children.Add(chgTxt);

        var btn = new Button
        {
            Content = sp,
            Background = Brushes.Transparent,
            BorderThickness = new Thickness(0),
            Padding = new Thickness(8, 5),
            HorizontalAlignment = HorizontalAlignment.Stretch,
            HorizontalContentAlignment = HorizontalAlignment.Left,
            Cursor = new Avalonia.Input.Cursor(Avalonia.Input.StandardCursorType.Hand),
        };
        btn.Click += (_, _) => _host.OpenSymbolInTrade(_isCryptoMode ? "crypto" : "tradfi", _miniIdxSyms[slotIdx]);

        var b = new Border { CornerRadius = new CornerRadius(7), BorderThickness = new Thickness(1), Child = btn };
        b.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceSubtleBrush"));
        b.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
        return b;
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

    public void OnLocaleChanged()
    {
        ApplyModeStyle();
        LocaleService.ApplyToTree(this);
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
        ApplyModeStyle();
        // 0ms 瞬时重绘：直接切换独立常驻的双域内存/磁盘缓存，绝不卡顿或清空界面
        if (!_homeHydratedOnce) HydrateFromCacheSync();
        var activeStatus = GetActiveDomainStatus();
        if (activeStatus.ValueKind == JsonValueKind.Object || _lastCryptoOmni.ValueKind == JsonValueKind.Object)
            RenderStatus(activeStatus.ValueKind == JsonValueKind.Object ? activeStatus : _lastStatus, _lastCryptoOmni);
        RenderActiveMarketPulse();
        UpdateLatencyBadge();
        if (cryptoMode) _ = ProbeCryptoVenueLatencyAsync(force: true);
        MotionEngine.PlayTabCrossFade(_bodyGrid, cryptoMode ? 10 : -10);
        // 15s 新鲜度节流：若双域刚同步过，切来切去 0 网络开销；过期则后台静默拉取最新
        if ((DateTime.UtcNow - _lastNetRefreshUtc) >= TimeSpan.FromSeconds(15))
            _ = RefreshAsync(silent: true);
    }

    private void UpdateLatencyBadge()
    {
        if (_isCryptoMode)
        {
            string venue = string.IsNullOrWhiteSpace(_host.ActiveCryptoVenue) ? "binance" : _host.ActiveCryptoVenue.Trim().ToUpperInvariant();
            long ms = _cryptoVenueRttMs;
            if (ms <= 0 && _lastCryptoOmni.ValueKind == JsonValueKind.Object)
            {
                double wsMs = _lastCryptoOmni.GetPathDbl(0, "ws_status", "avg_latency_ms");
                if (wsMs > 0)
                {
                    ms = (long)Math.Round(wsMs);
                    _cryptoVenueRttSource = $"{venue} WS";
                }
            }
            if (ms > 0)
            {
                // 加密交易所外网 SLA：<100ms 绿 · 100~220ms 黄 · >220ms 红
                string col = ms < 100 ? "#22C55E" : (ms < 220 ? "#F59E0B" : "#EF4444");
                _latDot.Fill = new SolidColorBrush(Color.Parse(col));
                _txtLatency.Foreground = new SolidColorBrush(Color.Parse(col));
                _txtLatency.Text = $"{ms}ms";
                string src = string.IsNullOrEmpty(_cryptoVenueRttSource) ? venue : _cryptoVenueRttSource;
                ToolTip.SetTip(_latBtn, $"{src} 实时延迟：{ms}ms（目标 <100ms）· 点击查看完整链路");
            }
            else
            {
                _latDot.Fill = new SolidColorBrush(Color.Parse("#94A3B8"));
                _txtLatency.Foreground = new SolidColorBrush(Color.Parse("#94A3B8"));
                _txtLatency.Text = "测速中";
                ToolTip.SetTip(_latBtn, $"正在探测 {venue} 实时连接延迟…");
            }
        }
        else
        {
            long ms = _lastEngineRttMs > 0 ? _lastEngineRttMs : _lastEngineP50Ms;
            if (ms <= 0) return;
            string col = ms < 30 ? "#22C55E" : (ms < 100 ? "#F59E0B" : "#EF4444");
            _latDot.Fill = new SolidColorBrush(Color.Parse(col));
            _txtLatency.Foreground = new SolidColorBrush(Color.Parse(col));
            _txtLatency.Text = $"{ms}ms";
            ToolTip.SetTip(_latBtn, $"美股 / 本地引擎 IPC 延迟：{ms}ms（P50 {_lastEngineP50Ms}ms · 目标 <30ms）· 点击查看完整链路");
        }
    }

    private async Task ProbeCryptoVenueLatencyAsync(bool force = false)
    {
        if (_cryptoPingInFlight) return;
        if (!force && (DateTime.UtcNow - _lastCryptoPingUtc).TotalSeconds < 8) return;
        _cryptoPingInFlight = true;
        _lastCryptoPingUtc = DateTime.UtcNow;
        try
        {
            string venue = (string.IsNullOrWhiteSpace(_host.ActiveCryptoVenue) ? "binance" : _host.ActiveCryptoVenue).Trim().ToLowerInvariant();
            string url = venue switch
            {
                "okx" => "https://www.okx.com/api/v5/public/time",
                "bybit" => "https://api.bybit.com/v5/market/time",
                "bitget" => "https://api.bitget.com/api/v2/public/time",
                "gateio" => "https://api.gateio.ws/api/v4/spot/time",
                "kucoin" => "https://api.kucoin.com/api/v1/timestamp",
                "hyperliquid" => "https://api.hyperliquid.xyz/info",
                _ => "https://api.binance.com/api/v3/ping",
            };
            var sw = System.Diagnostics.Stopwatch.StartNew();
            using var resp = venue == "hyperliquid"
                ? await CryptoPingClient.PostAsync(url, new System.Net.Http.StringContent("{\"type\":\"meta\"}", System.Text.Encoding.UTF8, "application/json"))
                : await CryptoPingClient.GetAsync(url);
            sw.Stop();
            if (resp.IsSuccessStatusCode)
            {
                _cryptoVenueRttMs = sw.ElapsedMilliseconds;
                _cryptoVenueRttSource = $"{venue.ToUpperInvariant()} 直连";
            }
            else
            {
                // 若直连受限，回退读后端 WS 实时平均延迟
                double wsMs = _lastCryptoOmni.ValueKind == JsonValueKind.Object ? _lastCryptoOmni.GetPathDbl(0, "ws_status", "avg_latency_ms") : 0;
                if (wsMs > 0)
                {
                    _cryptoVenueRttMs = (long)Math.Round(wsMs);
                    _cryptoVenueRttSource = $"{venue.ToUpperInvariant()} WS";
                }
            }
        }
        catch
        {
            double wsMs = _lastCryptoOmni.ValueKind == JsonValueKind.Object ? _lastCryptoOmni.GetPathDbl(0, "ws_status", "avg_latency_ms") : 0;
            if (wsMs > 0)
            {
                string venue = (string.IsNullOrWhiteSpace(_host.ActiveCryptoVenue) ? "binance" : _host.ActiveCryptoVenue).Trim().ToUpperInvariant();
                _cryptoVenueRttMs = (long)Math.Round(wsMs);
                _cryptoVenueRttSource = $"{venue} WS";
            }
        }
        finally
        {
            _cryptoPingInFlight = false;
            Avalonia.Threading.Dispatcher.UIThread.Post(UpdateLatencyBadge);
        }
    }

    private JsonElement GetActiveDomainStatus()
        => _isCryptoMode
            ? (_lastCryptoStatus.ValueKind == JsonValueKind.Object ? _lastCryptoStatus : _lastStatus)
            : (_lastTradfiStatus.ValueKind == JsonValueKind.Object ? _lastTradfiStatus : _lastStatus);

    private void ApplyModeStyle()
    {
        _btnTradfi.Background = !_isCryptoMode ? UiFactory.ResBrush("AccentBlueBrush", "#3B82F6") : Brushes.Transparent;
        _btnTradfi.Foreground = !_isCryptoMode ? Brushes.White : UiFactory.ResBrush("TextSecondaryBrush", "#A1A1AA");
        _btnCrypto.Background = _isCryptoMode ? new SolidColorBrush(Color.Parse("#D97706")) : Brushes.Transparent;
        _btnCrypto.Foreground = _isCryptoMode ? Brushes.White : UiFactory.ResBrush("TextSecondaryBrush", "#A1A1AA");
        _pulseTitle.Text = _isCryptoMode
            ? LocaleService.T("加密龙头 & 12 大主流永续热力图", "Crypto Leaders & 12 Perps Heatmap")
            : LocaleService.T("美股三大指数 & 12 板块热力图", "US Indices & 12 Sector Heatmap");
        _posPaneTitle.Text = _isCryptoMode
            ? LocaleService.T("加密组合持仓 · 双击看 K 线", "Crypto Holdings · Dbl-Click")
            : LocaleService.T("美股组合持仓 · 双击看 K 线", "US Portfolio Holdings · Dbl-Click");
        _riskPaneTitle.Text = _isCryptoMode
            ? LocaleService.T("加密风险贡献分析", "Crypto Risk Contribution")
            : LocaleService.T("美股风险贡献分析", "US Risk Contribution");
        _btnTabSig.Content = _isCryptoMode
            ? LocaleService.T("Alpha-X 加密信号", "Alpha-X Signals")
            : LocaleService.T("H19 基本面优选", "H19 Fundamentals");
    }

    private async Task RunEngineActionAsync(string path, string okMsg, object? body = null)
    {
        _host.SetBusy(true, "执行引擎指令…");
        try
        {
            var r = await _host.Api.PostAsync(path, body);
            _host.Toast(r.Ok ? okMsg : $"操作失败：{r.Error}", r.Ok ? "ok" : "error");
            if (r.Ok) await RefreshAsync(true);
        }
        finally { _host.SetBusy(false, null); }
    }

    private bool _homeHydratedOnce;

    /// <summary>冷启首帧 0ms 瞬时缓存注水：双市场域独立快照并行注水，零白屏等待。</summary>
    public void HydrateFromCacheSync()
    {
        if (_homeHydratedOnce) return;
        bool hasAny = false;
        if (DesktopCacheService.TryGet("home_status_tradfi_v1", out var cUs, out _)
            || DesktopCacheService.TryGet("home_status_v1", out cUs, out _))
        {
            _lastTradfiStatus = cUs;
            if (!_isCryptoMode) _lastStatus = cUs;
            hasAny = true;
        }
        if (DesktopCacheService.TryGet("home_status_crypto_v1", out var cCrSt, out _))
        {
            _lastCryptoStatus = cCrSt;
            if (_isCryptoMode) _lastStatus = cCrSt;
            hasAny = true;
        }
        if (DesktopCacheService.TryGet("cr_omni_binance_all", out var cCr, out _)) { _lastCryptoOmni = cCr; hasAny = true; }
        if (DesktopCacheService.TryGet("mkt_mtm_tradfi_v1", out var cMtm, out _)) { _lastMtmTradfi = cMtm; hasAny = true; }
        if (DesktopCacheService.TryGet("mkt_mtm_crypto_v1", out var cMtmCr, out _)) { _lastMtmCrypto = cMtmCr; hasAny = true; }
        if (DesktopCacheService.TryGet("pred_overview_v1", out var cPred, out _)) _lastPredOverview = cPred;
        if (DesktopCacheService.TryGet("home_autopilot_v1", out var cAuto, out _)) _lastAutopilot = cAuto;
        if (!hasAny) return;
        _homeHydratedOnce = true;
        var active = GetActiveDomainStatus();
        if (active.ValueKind == JsonValueKind.Object || _lastCryptoOmni.ValueKind == JsonValueKind.Object)
            RenderStatus(active.ValueKind == JsonValueKind.Object ? active : _lastStatus, _lastCryptoOmni);
        RenderActiveMarketPulse();
        RenderStrategyCards(
            _lastTradfiStatus.ValueKind == JsonValueKind.Object ? _lastTradfiStatus : _lastStatus,
            _lastCryptoOmni,
            _lastPredOverview,
            _lastAutopilot);
    }

    public async Task RefreshAsync(bool silent = false)
    {
        if (!_homeHydratedOnce) HydrateFromCacheSync();
        bool forceNet = !silent;
        var swrTtl = TimeSpan.FromSeconds(14);
        if (!silent && !_homeHydratedOnce) _host.SetBusy(true, "同步工作台、策略监控与美股板块…");
        try
        {
            string usVenue = string.IsNullOrWhiteSpace(_host.ActiveTradfiVenue) ? "schwab" : _host.ActiveTradfiVenue;
            string crVenue = string.IsNullOrWhiteSpace(_host.ActiveCryptoVenue) ? "binance" : _host.ActiveCryptoVenue;

            // 渐进式独立子面板并发拉取：谁先回来谁先渲染，彻底消除 Task.WhenAll 木桶效应！
            var tUsSt = _host.Api.GetSwrAsync($"/api/status?venue={Uri.EscapeDataString(usVenue)}", swrTtl, forceNet, suppressAuthEvent: silent);
            var tCrSt = _host.Api.GetSwrAsync($"/api/status?venue={Uri.EscapeDataString(crVenue)}", swrTtl, forceNet, suppressAuthEvent: true);
            var tCr = _host.Api.GetSwrAsync("/api/crypto/omni", swrTtl, forceNet, suppressAuthEvent: silent);
            var tMtm = _host.Api.GetSwrAsync("/api/realtime/mtm?domain=tradfi", swrTtl, forceNet, suppressAuthEvent: true);
            var tMtmCr = _host.Api.GetSwrAsync("/api/realtime/mtm?domain=crypto", swrTtl, forceNet, suppressAuthEvent: true);
            var tPred = _host.Api.GetSwrAsync("/api/prediction/overview", TimeSpan.FromSeconds(30), forceNet, suppressAuthEvent: true);
            var tAuto = _host.Api.GetSwrAsync("/api/autopilot/center", TimeSpan.FromSeconds(25), forceNet, suppressAuthEvent: true);

            async Task HandleMtmAsync()
            {
                await Task.WhenAll(tMtm, tMtmCr);
                bool dirty = false;
                if (tMtm.Result.Ok) { _lastMtmTradfi = tMtm.Result.Data; DesktopCacheService.Set("mkt_mtm_tradfi_v1", tMtm.Result.Data); dirty = true; }
                if (tMtmCr.Result.Ok) { _lastMtmCrypto = tMtmCr.Result.Data; DesktopCacheService.Set("mkt_mtm_crypto_v1", tMtmCr.Result.Data); dirty = true; }
                if (dirty) RenderActiveMarketPulse();
            }

            async Task HandleMainStatusAsync()
            {
                await Task.WhenAll(tUsSt, tCr);
                if (tUsSt.Result.Ok)
                {
                    _lastTradfiStatus = tUsSt.Result.Data;
                    DesktopCacheService.Set("home_status_tradfi_v1", tUsSt.Result.Data);
                    DesktopCacheService.Set("home_status_v1", tUsSt.Result.Data);
                }
                if (tCr.Result.Ok)
                {
                    _lastCryptoOmni = tCr.Result.Data;
                    DesktopCacheService.Set("cr_omni_binance_all", tCr.Result.Data);
                }
                if (!_isCryptoMode && tUsSt.Result.Ok)
                {
                    _lastStatus = _lastTradfiStatus;
                    _homeHydratedOnce = true;
                    RenderStatus(_lastStatus, _lastCryptoOmni);
                }
                else if (_isCryptoMode && tCr.Result.Ok)
                {
                    _homeHydratedOnce = true;
                    RenderStatus(GetActiveDomainStatus(), _lastCryptoOmni);
                }
            }

            async Task HandleCryptoStatusAsync()
            {
                var r = await tCrSt;
                if (r.Ok)
                {
                    _lastCryptoStatus = r.Data;
                    DesktopCacheService.Set("home_status_crypto_v1", r.Data);
                    if (_isCryptoMode)
                    {
                        _lastStatus = _lastCryptoStatus;
                        _homeHydratedOnce = true;
                        RenderStatus(_lastStatus, _lastCryptoOmni);
                    }
                }
            }

            async Task HandleStrategyCardsAsync()
            {
                await Task.WhenAll(tUsSt, tCr, tPred, tAuto);
                if (tPred.Result.Ok) { _lastPredOverview = tPred.Result.Data; DesktopCacheService.Set("pred_overview_v1", tPred.Result.Data); }
                if (tAuto.Result.Ok) { _lastAutopilot = tAuto.Result.Data; DesktopCacheService.Set("home_autopilot_v1", tAuto.Result.Data); }
                RenderStrategyCards(
                    _lastTradfiStatus.ValueKind == JsonValueKind.Object ? _lastTradfiStatus : _lastStatus,
                    _lastCryptoOmni,
                    _lastPredOverview,
                    _lastAutopilot);
            }

            await Task.WhenAll(HandleMtmAsync(), HandleMainStatusAsync(), HandleCryptoStatusAsync(), HandleStrategyCardsAsync());
            if (_isCryptoMode) _ = ProbeCryptoVenueLatencyAsync(force: false);
            _lastNetRefreshUtc = DateTime.UtcNow;
            _homeHydratedOnce = true;
        }
        finally
        {
            if (!silent) _host.SetBusy(false, null);
        }
    }

    private void RenderActiveMarketPulse()
    {
        if (!_isCryptoMode)
        {
            _miniIdxSyms = ["QQQ", "SPY", "DIA"];
            var root = _lastMtmTradfi;
            var mtm = root.ValueKind == JsonValueKind.Object && root.TryGetProperty("mtm", out var mEl) && mEl.ValueKind == JsonValueKind.Object ? mEl : root;
            var quotes = mtm.ValueKind == JsonValueKind.Object && mtm.TryGetProperty("quotes", out var mqEl) && mqEl.ValueKind == JsonValueKind.Object ? mqEl : default;
            var indices = mtm.ValueKind == JsonValueKind.Object && mtm.TryGetProperty("indices", out var iEl) && iEl.ValueKind == JsonValueKind.Array ? iEl : default;

            var specs = new[] { ("QQQ", "纳指 QQQ", "nasdaq"), ("SPY", "标普 SPY", "sp500"), ("DIA", "道指 DIA", "dow") };
            for (int i = 0; i < 3; i++)
            {
                var (sym, lbl, idxId) = specs[i];
                var ui = _miniIdxSlots[i];
                ui.Lbl.Text = lbl;
                double px = 0, pct = 0;
                if (indices.ValueKind == JsonValueKind.Array)
                {
                    foreach (var it in indices.EnumerateArray())
                        if (string.Equals(it.GetStr("id"), idxId, StringComparison.OrdinalIgnoreCase))
                        { px = it.GetDbl("price"); pct = it.GetDbl("display_change_pct", it.GetDbl("etf_change_pct", it.GetDbl("change_pct"))); break; }
                }
                if (px <= 0 && quotes.ValueKind == JsonValueKind.Object && quotes.TryGetProperty(sym, out var q)) { px = q.GetDbl("price"); pct = q.GetDbl("change_pct"); }
                if (px > 0)
                {
                    var chgBrush = UiFactory.ResBrush(pct >= 0 ? "GainBrush" : "LossBrush", pct >= 0 ? "#22C55E" : "#EF4444");
                    MotionEngine.AnimateNumericValue(ui.Px, px, v => v >= 1000 ? v.ToString("N1") : $"${v:N2}");
                    MotionEngine.AnimateNumericValue(ui.Chg, pct, v => $"{(v >= 0 ? "+" : "")}{v:F2}%", chgBrush);
                }
                else
                {
                    ui.Px.Text = "--"; ui.Chg.Text = "--";
                }
            }

            var secMap = new Dictionary<string, JsonElement>(StringComparer.OrdinalIgnoreCase);
            if (mtm.ValueKind == JsonValueKind.Object && mtm.TryGetProperty("sectors", out var sArr) && sArr.ValueKind == JsonValueKind.Array)
                foreach (var s in sArr.EnumerateArray()) { string sym = s.GetStr("symbol"); if (!string.IsNullOrEmpty(sym)) secMap[sym] = s; }

            var tiles = new List<HeatmapTile>();
            foreach (var (sym, name) in CompactSectors)
            {
                double px = 0, pct = 0;
                if (secMap.TryGetValue(sym, out var se)) { px = se.GetDbl("price"); pct = se.GetDbl("change_pct"); }
                if (px <= 0 && quotes.ValueKind == JsonValueKind.Object && quotes.TryGetProperty(sym, out var q)) { px = q.GetDbl("price"); pct = q.GetDbl("change_pct"); }
                tiles.Add(new HeatmapTile(sym, name, px, pct));
            }
            _miniHeatmap.SetTiles(tiles);
        }
        else
        {
            _miniIdxSyms = ["BTCUSDT", "ETHUSDT", "SOLUSDT"];
            var scanMap = new Dictionary<string, JsonElement>(StringComparer.OrdinalIgnoreCase);
            if (_lastCryptoOmni.ValueKind == JsonValueKind.Object && _lastCryptoOmni.TryGetProperty("scan", out var sc) && sc.TryGetProperty("rows", out var rows) && rows.ValueKind == JsonValueKind.Array)
                foreach (var r in rows.EnumerateArray()) { string sym = r.GetStr("symbol"); if (!string.IsNullOrEmpty(sym)) scanMap[sym] = r; }
            var crQuotes = _lastMtmCrypto.ValueKind == JsonValueKind.Object && _lastMtmCrypto.TryGetProperty("quotes", out var cq) && cq.ValueKind == JsonValueKind.Object ? cq : default;

            var topSpecs = new[] { ("BTCUSDT", "比特币 BTC"), ("ETHUSDT", "以太坊 ETH"), ("SOLUSDT", "Solana SOL") };
            for (int i = 0; i < 3; i++)
            {
                var (sym, lbl) = topSpecs[i];
                var ui = _miniIdxSlots[i];
                ui.Lbl.Text = lbl;
                double px = 0, pct = 0;
                if (scanMap.TryGetValue(sym, out var r)) { px = r.GetDbl("price", r.GetDbl("last_price", r.GetDbl("mark_price"))); pct = r.GetDbl("change_24h_pct", r.GetDbl("ret_24h_pct")); }
                if (px <= 0 && crQuotes.ValueKind == JsonValueKind.Object && crQuotes.TryGetProperty(sym, out var q)) px = q.GetDbl("price");
                if (px > 0)
                {
                    var chgBrush = UiFactory.ResBrush(pct >= 0 ? "GainBrush" : "LossBrush", pct >= 0 ? "#22C55E" : "#EF4444");
                    MotionEngine.AnimateNumericValue(ui.Px, px, v => $"${v:N2}");
                    MotionEngine.AnimateNumericValue(ui.Chg, pct, v => $"{(v >= 0 ? "+" : "")}{v:F2}%", chgBrush);
                }
                else
                {
                    ui.Px.Text = "--"; ui.Chg.Text = "--";
                }
            }

            var tiles = new List<HeatmapTile>();
            foreach (var (sym, name) in CompactCryptoSectors)
            {
                double px = 0, pct = 0;
                if (scanMap.TryGetValue(sym, out var r)) { px = r.GetDbl("price", r.GetDbl("last_price", r.GetDbl("mark_price"))); pct = r.GetDbl("change_24h_pct", r.GetDbl("ret_24h_pct")); }
                if (px <= 0 && crQuotes.ValueKind == JsonValueKind.Object && crQuotes.TryGetProperty(sym, out var q)) px = q.GetDbl("price");
                tiles.Add(new HeatmapTile(sym, name, px, pct));
            }
            _miniHeatmap.SetTiles(tiles);
        }
    }

    private void RenderStrategyCards(JsonElement st, JsonElement cr, JsonElement pred, JsonElement auto)
    {
        if (st.ValueKind == JsonValueKind.Object)
        {
            double eq = st.GetPathDbl(0, "status", "equity");
            if (eq <= 0) eq = st.GetPathDbl(0, "paper_ledger", "equity");
            double ret = st.GetPathDbl(0, "paper_ledger", "total_return_pct");
            int h19Cnt = st.TryGetProperty("h19_watchlist", out var hw) && hw.TryGetProperty("holdings", out var ha) && ha.ValueKind == JsonValueKind.Array ? ha.GetArrayLength() : 0;
            bool killed = st.GetBool(false, "kill_switch") || st.GetPathBool(false, "status", "kill_switch");
            string execMode = st.GetPathStr("paper", "system", "execution_mode").ToLowerInvariant();
            bool isLive = execMode == "live" && st.GetPathBool(false, "system", "live_auto_trade_enabled");
            if (eq > 0) MotionEngine.AnimateNumericValue(_stTradfiVal, eq, v => $"${v:N2}");
            else _stTradfiVal.Text = "--";
            int usPosCnt = st.TryGetProperty("status", out var spEl) && spEl.TryGetProperty("positions", out var spMap) && spMap.ValueKind == JsonValueKind.Object ? spMap.EnumerateObject().Count() : 0;
            _stTradfiSub.Text = $"{(isLive ? "实盘" : "模拟")} · 持仓 {usPosCnt} 股 · 观察池 {h19Cnt} 股";
            _stTradfiBadge.Text = killed ? "已熔断" : (isLive ? "实盘中" : "模拟中");
            _stTradfiBadge.Foreground = UiFactory.ResBrush(killed ? "LossBrush" : (isLive ? "WarnBrush" : "GainBrush"), killed ? "#EF4444" : (isLive ? "#F59E0B" : "#22C55E"));
        }

        if (cr.ValueKind == JsonValueKind.Object && cr.TryGetProperty("alpha_x", out var ax) && ax.ValueKind == JsonValueKind.Object)
        {
            double axEq = ax.GetDbl("equity", ax.GetDbl("equity_usd"));
            double axDd = ax.GetDbl("drawdown_pct", ax.GetDbl("max_drawdown_pct"));
            int posN = ax.TryGetProperty("positions", out var ps) && ps.ValueKind == JsonValueKind.Object ? ps.EnumerateObject().Count() : 0;
            if (axEq > 0) MotionEngine.AnimateNumericValue(_stCryptoVal, axEq, v => $"${v:N2}");
            else _stCryptoVal.Text = "--";
            _stCryptoSub.Text = $"回撤 {axDd:0.00}% · 永续持仓 {posN} 笔";
            _stCryptoBadge.Text = posN > 0 ? "持仓中" : "巡航中";
            _stCryptoBadge.Foreground = UiFactory.ResBrush("GainBrush", "#22C55E");
        }

        if (pred.ValueKind == JsonValueKind.Object)
        {
            double pEq = pred.GetPathDbl(0, "ledger", "equity_usd");
            double brier = pred.GetPathDbl(0, "live_gate", "significance", "model_brier_mean");
            if (brier <= 0) brier = pred.GetPathDbl(0, "ledger", "brier_score");
            if (brier <= 0) brier = pred.GetPathDbl(0, "brier_guard", "model_brier");
            int cal = (int)pred.GetPathDbl(0, "live_gate", "significance", "n");
            if (cal <= 0 && pred.TryGetProperty("ledger", out var plg) && plg.TryGetProperty("settled", out var pset) && pset.ValueKind == JsonValueKind.Array)
                cal = pset.GetArrayLength();
            bool autoOn = pred.GetPathBool(false, "config", "prediction_auto_enabled");
            if (pEq > 0) MotionEngine.AnimateNumericValue(_stPredVal, pEq, v => $"${v:N2}");
            else _stPredVal.Text = "--";
            _stPredSub.Text = $"Brier {brier:F4} · 校准 {cal}/100";
            _stPredBadge.Text = autoOn ? "自动中" : "手动";
            _stPredBadge.Foreground = UiFactory.ResBrush(autoOn ? "GainBrush" : "TextMutedBrush", autoOn ? "#22C55E" : "#94A3B8");
            _pbCal.Value = Math.Clamp(cal, 0, 100);
            _lblCal.Text = $"{cal} / 100";
        }

        if (auto.ValueKind == JsonValueKind.Object)
        {
            bool enabled = auto.GetBool(false, "enabled");
            int jobN = auto.TryGetProperty("jobs", out var js) && js.ValueKind == JsonValueKind.Array ? js.GetArrayLength() : 0;
            string surv = st.ValueKind == JsonValueKind.Object ? st.GetPathStr("healthy", "survival_discipline", "status") : "healthy";
            _stAutoVal.Text = enabled ? $"巡航 · {jobN} 任务" : $"待命 · {jobN} 任务";
            _stAutoSub.Text = $"纪律状态: {surv.ToUpperInvariant()}";
            _stAutoBadge.Text = enabled ? "在线" : "暂停";
            _stAutoBadge.Foreground = UiFactory.ResBrush(enabled ? "GainBrush" : "TextMutedBrush", enabled ? "#22C55E" : "#94A3B8");
        }
    }

    private void RenderStatus(JsonElement d, JsonElement cr)
    {
        string execMode = d.GetPathStr("paper", "system", "execution_mode").Trim().ToLowerInvariant();
        bool liveAuto = d.GetPathBool(false, "system", "live_auto_trade_enabled");
        bool isLive = execMode == "live" || (liveAuto && d.GetPathStr("paper", "status", "mode").Equals("live", StringComparison.OrdinalIgnoreCase));
        bool hasLiveLedger = isLive && d.TryGetProperty("live_ledger", out var liveLedEl) && liveLedEl.ValueKind == JsonValueKind.Object;

        double eq = hasLiveLedger ? d.GetPathDbl(0, "live_ledger", "equity") : 0;
        if (eq <= 0) eq = d.GetPathDbl(0, "status", "equity");
        if (eq <= 0) eq = d.GetPathDbl(0, "paper_ledger", "equity");
        double cash = hasLiveLedger ? d.GetPathDbl(0, "live_ledger", "cash") : 0;
        if (cash <= 0) cash = d.GetPathDbl(0, "status", "cash");
        if (cash <= 0) cash = d.GetPathDbl(0, "paper_ledger", "cash");
        double retPct = d.GetPathDbl(0, "paper_ledger", "total_return_pct");
        if (Math.Abs(retPct) < 1e-6 && eq > 0)
        {
            double initCap = d.GetPathDbl(10000, "paper_ledger", "initial_capital");
            if (initCap > 0) retPct = (eq - initCap) / initCap * 100.0;
        }
        double maxDd = d.GetPathDbl(0, "paper_ledger", "max_drawdown_pct");
        string riskGrade = d.GetPathStr("OK", "risk_radar", "grade");
        double riskScore = d.GetPathDbl(100, "risk_radar", "score");
        string regime = d.GetPathStr("NORMAL", "status", "market_regime");
        string surv = d.GetPathStr("healthy", "survival_discipline", "status");
        bool killed = d.GetBool(false, "kill_switch") || d.GetPathBool(false, "status", "kill_switch");

        if (_isCryptoMode && cr.ValueKind == JsonValueKind.Object && cr.TryGetProperty("alpha_x", out var ax) && ax.ValueKind == JsonValueKind.Object)
        {
            double axEq = ax.GetDbl("equity", ax.GetDbl("equity_usd"));
            if (axEq > 0) eq = axEq;
            double axCash = ax.GetDbl("cash", ax.GetDbl("cash_usd"));
            if (axCash > 0) cash = axCash;
            double axRet = ax.GetDbl("return_pct", ax.GetDbl("pnl_pct"));
            if (Math.Abs(axRet) > 1e-6) retPct = axRet;
            double axDd = ax.GetDbl("drawdown_pct", ax.GetDbl("max_drawdown_pct"));
            if (axDd > 0) maxDd = axDd;
        }

        if (_host.PrivacyMasked)
        {
            _txtEquity.Text = "••••••";
            _txtCash.Text = "••••••";
        }
        else
        {
            if (_isCryptoMode)
            {
                if (eq > 0) MotionEngine.AnimateNumericValue(_txtEquity, eq, v => $"{v:N2} USDT");
                else _txtEquity.Text = "-- USDT";
                if (cash > 0) MotionEngine.AnimateNumericValue(_txtCash, cash, v => $"{v:N2} USDT");
                else _txtCash.Text = "-- USDT";
            }
            else
            {
                if (eq > 0) MotionEngine.AnimateNumericValue(_txtEquity, eq, v => $"${v:N2}");
                else _txtEquity.Text = "$--";
                if (cash > 0) MotionEngine.AnimateNumericValue(_txtCash, cash, v => $"${v:N2}");
                else _txtCash.Text = "--";
            }
        }
        var retBrush = UiFactory.ResBrush(retPct >= 0 ? "GainBrush" : "LossBrush", retPct >= 0 ? "#22C55E" : "#EF4444");
        MotionEngine.AnimateNumericValue(_txtRet, retPct, v => $"{(v >= 0 ? "+" : "")}{v:0.00}%", retBrush);
        _txtRisk.Text = $"{riskGrade} {riskScore:0}";
        _txtRisk.Foreground = UiFactory.ResBrush(riskScore >= 70 ? "GainBrush" : "LossBrush", riskScore >= 70 ? "#22C55E" : "#EF4444");

        // 醒目区分「模拟盘 PAPER」vs「实盘 LIVE」模式胶囊
        if (isLive)
        {
            _txtMode.Text = liveAuto ? "实盘自动 · LIVE" : "实盘账户 · LIVE";
            _txtMode.Foreground = new SolidColorBrush(Color.Parse("#FCA5A5"));
            _modePillBorder.Background = new SolidColorBrush(Color.Parse("#38EF4444"));
            _modePillBorder.BorderBrush = new SolidColorBrush(Color.Parse("#CCEF4444"));
        }
        else
        {
            _txtMode.Text = _isCryptoMode ? "模拟盘 · ALPHA-X" : "模拟盘 · PAPER";
            _txtMode.Foreground = new SolidColorBrush(Color.Parse("#60A5FA"));
            _modePillBorder.Background = new SolidColorBrush(Color.Parse("#223B82F6"));
            _modePillBorder.BorderBrush = new SolidColorBrush(Color.Parse("#663B82F6"));
        }

        // 官方 Logo + 当前交易渠道胶囊
        string venueId = d.GetPathStr(_isCryptoMode ? _host.ActiveCryptoVenue : _host.ActiveTradfiVenue, "system", "venue");
        string venueLabel = d.GetPathStr("", "system", "venue_label");
        bool venueReady = d.GetPathBool(false, "system", "venue_ready");
        var metaList = _isCryptoMode ? VenueBrandLogos.CryptoExchanges : VenueBrandLogos.UsBrokers;
        var matchedMeta = metaList.FirstOrDefault(m => string.Equals(m.Id, venueId, StringComparison.OrdinalIgnoreCase)) ?? metaList[0];
        _venueLogoSlot.Content = VenueBrandLogos.CreateBadge(matchedMeta, 18);
        string shortVenue = !string.IsNullOrWhiteSpace(venueLabel)
            ? venueLabel.Split('(')[0].Trim()
            : matchedMeta.NameCn;
        _txtVenueName.Text = $"{shortVenue} · {(venueReady ? "已就绪" : "模拟通道")}";

        _txtRun.Text = killed ? "已紧急停止" : "运行中";
        _txtRun.Foreground = UiFactory.ResBrush(killed ? "LossBrush" : "GainBrush", killed ? "#EF4444" : "#22C55E");

        // 1. 净值曲线
        var vals = new List<double>();
        var lbls = new List<string>();
        void ReadPts(JsonElement arr)
        {
            foreach (var pt in arr.EnumerateArray())
            {
                double v = pt.GetDbl("equity", pt.GetDbl("value", pt.GetDbl("y")));
                if (v <= 0) continue;
                vals.Add(v);
                string t = pt.GetStr("ts", "date", "t");
                if (t.Length >= 10) t = t[5..10];
                lbls.Add(t);
            }
        }
        if (_isCryptoMode && cr.ValueKind == JsonValueKind.Object && cr.TryGetProperty("alpha_x", out var ax2) && ax2.TryGetProperty("equity_curve", out var ac) && ac.ValueKind == JsonValueKind.Array)
            ReadPts(ac);
        if (vals.Count == 0 && d.TryGetProperty("curves", out var curves) && curves.ValueKind == JsonValueKind.Object)
        {
            if (curves.TryGetProperty("paper_equity", out var pe) && pe.ValueKind == JsonValueKind.Array) ReadPts(pe);
            else if (curves.TryGetProperty("equity", out var ce) && ce.ValueKind == JsonValueKind.Array) ReadPts(ce);
        }
        if (vals.Count == 0 && d.TryGetProperty("paper_ledger", out var pl0) && pl0.TryGetProperty("equity_curve", out var pec) && pec.ValueKind == JsonValueKind.Array)
            ReadPts(pec);

        string updatedRaw = d.GetPathStr("", "status", "updated_at");
        string updatedShort = updatedRaw.Length >= 19 ? updatedRaw[..19].Replace('T', ' ') + " UTC" : updatedRaw;
        _txtChartMeta.Text = $"更新 {updatedShort} · {vals.Count} 点";
        _equityChart.SetData(
            [new ChartSeries(_isCryptoMode ? "Alpha-X 净值" : "账户净值", _isCryptoMode ? Color.Parse("#F59E0B") : Color.Parse("#38BDF8"), vals, true)],
            lbls,
            prefix: "$");

        // 2. 持仓明细（严格按当前 美股 / 加密 市场域隔离，绝不混入跨市场仓位）
        var posList = new List<PosRow>();
        var seenSym = new HashSet<string>(StringComparer.OrdinalIgnoreCase);

        void TryAddPos(string sym, string acct, double qty, double avg, double px, double pnl, double mv, string mkt)
        {
            if (string.IsNullOrWhiteSpace(sym) || Math.Abs(qty) <= 1e-8) return;
            if (_isCryptoMode && mkt != "crypto") return;
            if (!_isCryptoMode && mkt != "tradfi") return;
            if (!seenSym.Add($"{mkt}:{sym}")) return;
            if (px <= 0) px = avg;
            if (mv <= 0 && px > 0) mv = Math.Abs(qty) * px;
            if (Math.Abs(pnl) < 1e-9 && avg > 0 && px > 0) pnl = (px - avg) * qty;
            double wt = eq > 0 ? mv / eq * 100.0 : 0;
            posList.Add(new PosRow(sym, mkt, acct, qty, avg, px, pnl, wt));
        }

        void ReadPosObject(JsonElement posMap, string modeLabel)
        {
            foreach (var kv in posMap.EnumerateObject())
            {
                string sym = kv.Name;
                bool isCr = sym.EndsWith("USDT", StringComparison.OrdinalIgnoreCase) || sym.EndsWith("USDC", StringComparison.OrdinalIgnoreCase);
                double qty = kv.Value.ValueKind == JsonValueKind.Number ? kv.Value.GetDouble() : kv.Value.GetDbl("qty", kv.Value.GetDbl("quantity"));
                double avg = kv.Value.ValueKind == JsonValueKind.Object ? kv.Value.GetDbl("avg_price", kv.Value.GetDbl("entry_price")) : 0;
                double px = kv.Value.ValueKind == JsonValueKind.Object ? kv.Value.GetDbl("last_price", kv.Value.GetDbl("market_price", kv.Value.GetDbl("price"))) : 0;
                double mv = kv.Value.ValueKind == JsonValueKind.Object ? kv.Value.GetDbl("market_value") : 0;
                double pnl = kv.Value.ValueKind == JsonValueKind.Object ? kv.Value.GetDbl("open_pnl_usd", kv.Value.GetDbl("unrealized_pnl", kv.Value.GetDbl("pnl"))) : 0;
                string acct = isCr ? $"加密{modeLabel}" : $"美股{modeLabel}";
                TryAddPos(sym, acct, qty, avg, px, pnl, mv, isCr ? "crypto" : "tradfi");
            }
        }

        if (hasLiveLedger && d.TryGetProperty("live_ledger", out var llObj) && llObj.TryGetProperty("positions", out var llPos) && llPos.ValueKind == JsonValueKind.Object)
            ReadPosObject(llPos, "实盘");
        if (d.TryGetProperty("status", out var stObj) && stObj.TryGetProperty("positions", out var stPos) && stPos.ValueKind == JsonValueKind.Object)
            ReadPosObject(stPos, isLive ? "实盘" : "模拟");
        if (d.TryGetProperty("paper_ledger", out var plObj) && plObj.TryGetProperty("positions", out var plPos) && plPos.ValueKind == JsonValueKind.Object)
            ReadPosObject(plPos, "模拟");
        if (_isCryptoMode && cr.ValueKind == JsonValueKind.Object && cr.TryGetProperty("alpha_x", out var axPosRoot) && axPosRoot.TryGetProperty("positions", out var axPos) && axPos.ValueKind == JsonValueKind.Object)
        {
            foreach (var kv in axPos.EnumerateObject())
            {
                var p = kv.Value;
                if (p.ValueKind != JsonValueKind.Object) continue;
                TryAddPos(kv.Name, "Alpha-X", p.GetDbl("qty", p.GetDbl("size")), p.GetDbl("entry_price", p.GetDbl("avg_price")), p.GetDbl("mark_price", p.GetDbl("price")), p.GetDbl("unrealized_pnl", p.GetDbl("pnl_usd")), p.GetDbl("notional_usd"), "crypto");
            }
        }

        _gridPos.EmptyText = _isCryptoMode ? "加密账户当前空仓 · 100% 现金待信号" : "美股账户当前空仓 · 100% 现金待信号";
        _barsRisk.EmptyText = _isCryptoMode ? "加密当前无持仓敞口 (0% 风险)" : "美股当前无持仓敞口 (0% 风险)";
        _txtPosCnt.Text = $"{posList.Count} 项";
        _gridPos.SetRows(posList.Select(p => (
            (object)p,
            new[]
            {
                p.Sym, p.Account, p.Qty.ToString("0.####"),
                p.Avg > 0 ? p.Avg.ToString("N2") : "--",
                p.Px > 0 ? p.Px.ToString("N2") : "--",
                $"{(p.Pnl >= 0 ? "+" : "-")}${Math.Abs(p.Pnl):N2} ({p.Wt:0.0}%)",
            },
            Math.Min(100.0, p.Wt * 1.4),
            p.Pnl >= 0 ? 1 : -1)));

        // 风险指标明细侧栏 + 限额进度条
        double totalWt = posList.Sum(p => p.Wt);
        double maxPosWt = posList.Count > 0 ? posList.Max(p => p.Wt) : 0;
        _rkDd.Text = $"{maxDd:F2}%";
        if (maxDd > 8) _rkDd.Foreground = UiFactory.ResBrush("LossBrush", "#EF4444");
        else _rkDd.ClearValue(TextBlock.ForegroundProperty);
        _rkExp.Text = $"{totalWt:F1}%";
        _rkPosCnt.Text = $"{posList.Count} 笔";
        _rkRegime.Text = regime.ToUpperInvariant();
        _rkSurv.Text = surv.ToUpperInvariant();
        _rkSurv.Foreground = UiFactory.ResBrush(surv == "healthy" ? "GainBrush" : "LossBrush", surv == "healthy" ? "#22C55E" : "#EF4444");
        _rkScore.Text = $"{riskGrade} · {riskScore:0}";

        _pbConc.Value = Math.Clamp(maxPosWt / 58.0 * 100.0, 0, 100);
        _lblConc.Text = $"{maxPosWt:F1}% / 58%";
        _pbDd.Value = Math.Clamp(maxDd / 8.0 * 100.0, 0, 100);
        _lblDd.Text = $"{maxDd:F2}% / 8%";

        // 风险贡献柱图（头寸权重 vs 估算风险贡献）
        double sumSq = posList.Sum(p => p.Wt * p.Wt);
        var riskBars = posList.OrderByDescending(p => p.Wt).Take(6).Select(p =>
        {
            double rc = sumSq > 1e-6 ? (p.Wt * p.Wt / sumSq) * 100.0 : p.Wt;
            return new MetricBarItem(p.Sym, p.Wt, $"{p.Wt:F1}% / {rc:F0}%", rc);
        }).ToList();
        _barsRisk.SetItems(riskBars);

        // 3. 优选信号（美股模式显示 H19 基本面，加密模式自动切为 Alpha-X 加密扫描榜）
        var sigs = new List<SigRow>();
        if (!_isCryptoMode)
        {
            if (d.TryGetProperty("h19_watchlist", out var h19) && h19.TryGetProperty("holdings", out var holdings) && holdings.ValueKind == JsonValueKind.Array)
            {
                int rk = 1;
                foreach (var h in holdings.EnumerateArray())
                {
                    sigs.Add(new SigRow(
                        h.GetStr("symbol"), rk++,
                        h.GetDbl("score"),
                        h.GetDbl("weight_pct", h.GetDbl("weight") * 100.0),
                        h.GetDbl("quality", h.GetDbl("quality_score")),
                        h.GetDbl("momentum", h.GetDbl("momentum_score"))));
                }
            }
            _gridSig.SetRows(sigs.Select(s => (
                (object)s,
                new[]
                {
                    s.Sym, $"#{s.Rank}", s.Score.ToString("0.000"),
                    $"权重 {s.Wt:F1}% · 质量 {s.Qual:F2} · 动量 {s.Mom:F2}",
                },
                0.0, 1)));
        }
        else
        {
            if (cr.ValueKind == JsonValueKind.Object && cr.TryGetProperty("scan", out var sc) && sc.TryGetProperty("rows", out var rows) && rows.ValueKind == JsonValueKind.Array)
            {
                int rk = 1;
                foreach (var h in rows.EnumerateArray().Take(20))
                {
                    sigs.Add(new SigRow(
                        h.GetStr("symbol"), rk++,
                        h.GetDbl("score", h.GetDbl("alpha_score")),
                        h.GetDbl("change_24h_pct", h.GetDbl("ret_24h_pct")),
                        h.GetDbl("funding_rate_pct"),
                        h.GetDbl("price", h.GetDbl("last_price"))));
                }
            }
            _gridSig.SetRows(sigs.Select(s => (
                (object)s,
                new[]
                {
                    s.Sym.Replace("USDT", ""), $"#{s.Rank}", s.Score.ToString("F2"),
                    $"24h {(s.Wt >= 0 ? "+" : "")}{s.Wt:F2}% · 费率 {s.Qual:F3}%",
                },
                0.0, s.Wt >= 0 ? 1 : -1)));
        }

        // 4. 最近成交
        var fills = new List<FillRow>();
        if (d.TryGetProperty("paper_ledger", out var plF) && plF.TryGetProperty("fills", out var fArr) && fArr.ValueKind == JsonValueKind.Array)
        {
            foreach (var f in fArr.EnumerateArray().Reverse().Take(30))
            {
                string ts = f.GetStr("ts", f.GetStr("timestamp"));
                if (ts.Length >= 19) ts = ts[11..19];
                double q = f.GetDbl("qty", f.GetDbl("quantity"));
                double px = f.GetDbl("price");
                fills.Add(new FillRow(ts, f.GetStr("symbol"), f.GetStr("side").ToUpperInvariant(), q, px, Math.Abs(q * px)));
            }
        }
        _gridFills.SetRows(fills.Select(f => (
            (object)f,
            new[] { f.Time, f.Sym, f.Side, f.Px.ToString("N2"), $"${f.Notional:N2}" },
            0.0, f.Side.Contains("BUY") ? 1 : -1)));
    }
}
