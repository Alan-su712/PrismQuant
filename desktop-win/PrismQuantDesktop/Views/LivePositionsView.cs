using System.Text.Json;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Layout;
using Avalonia.Media;
using Avalonia.Threading;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Views;

/// <summary>
/// 公开多用户自适应「实盘持仓 (Live Positions)」工作台（Apple macOS Pro 美学规范）：
/// - 100% 解除个人券商硬编码：从 /api/settings 动态发现当前用户已配置/激活的任意美股券商
///   （Schwab / IBKR / Alpaca / Tradier / Moomoo）与加密交易所（Binance / Bybit / OKX / Bitget / Gate / KuCoin / Hyperliquid）
/// - 全系接入 4K 纯 Skia 矢量抗锯齿官方品牌 Logo（VenueBrandLogos.CreateBadge），支持单账户精览与多账户全景汇总
/// - Apple Stocks/Wallet Pro 旗舰 Hero 资产主卡 + 120fps 滚动数字 + 盈利/亏损/搜索过滤 + 底部汇总栏 + 零裁切风控卡片
/// - 严格只读安全快照（绝不静默下实盘单），双击或右键直连市场终端 K 线、期权链与 AI 风险诊断
/// </summary>
public sealed class LivePositionsView : UserControl, IWorkstationView, IDisposable
{
    private const string AllVenuesKey = "__all__";

    private sealed record DiscoveredVenue(
        string Id,
        string Domain, // "tradfi" | "crypto"
        bool Configured,
        bool IsPrimary,
        VenueBrandLogos.VenueMeta Meta);

    private sealed record LivePosRow(
        string VenueId,
        string VenueShort,
        string Market,
        string Symbol,
        string AssetType,
        double? Qty,
        double? AvgPx,
        double? LastPx,
        double? MarketVal,
        double? CostBasis,
        double? OpenPnl,
        double? OpenPnlPct,
        double? WeightPct);

    private sealed record VenueSnapshot(
        string VenueId,
        string Domain,
        string VenueLabel,
        string GeneratedUtc,
        string AccountType,
        double? NetLiq,
        double? TotalMarketValue,
        double? TotalCostBasis,
        double? OpenPnl,
        double? OpenPnlPct,
        double? CashBalance,
        double? BuyingPower,
        double? MarginBalance,
        double? Top1Weight,
        double? Top3Weight,
        double? RoundTrips,
        bool? PdtRestricted,
        List<LivePosRow> Positions,
        List<(string Level, string Title, string Detail)> Alerts);

    private readonly WorkstationHost _host;
    private List<DiscoveredVenue> _venues = [];
    private string _activeVenueKey = AllVenuesKey;
    private string _filterMode = "all"; // all | gain | loss
    private string _searchQuery = string.Empty;
    private readonly Dictionary<string, Button> _venueButtons = new(StringComparer.OrdinalIgnoreCase);
    private readonly Dictionary<string, VenueSnapshot> _snapshots = new(StringComparer.OrdinalIgnoreCase);
    private int _snapshotVersion, _scopeVersion;
    private readonly long _session = DesktopCacheService.SessionVersion;
    private bool _disposed;
    private bool Current => !_disposed && _session == DesktopCacheService.SessionVersion;
    private bool _hasSnapshot;
    private List<LivePosRow> _currentRows = [];

    // 顶部自适应券商胶囊条
    private readonly StackPanel _venueStrip = new() { Orientation = Orientation.Horizontal, Spacing = UiScale.Unit, VerticalAlignment = VerticalAlignment.Center };

    // Apple Pro Hero 资产主卡控件
    private readonly Border _heroCard;
    private readonly ContentControl _heroLogoHost = new() { VerticalAlignment = VerticalAlignment.Center };
    private readonly TextBlock _heroTitle = new() { Text = "实盘账户总览", FontSize = UiScale.Heading, FontWeight = FontWeight.SemiBold, TextTrimming = TextTrimming.CharacterEllipsis };
    private readonly TextBlock _heroSub = new() { Text = "正在同步账户…", FontSize = UiScale.Caption, Classes = { "muted" }, TextTrimming = TextTrimming.CharacterEllipsis };
    private readonly Border _liveDot = new() { IsVisible = false, Width = 6, Height = 6, CornerRadius = UiScale.Small, Background = new SolidColorBrush(Color.Parse("#629FFC")), VerticalAlignment = VerticalAlignment.Center };
    private readonly TextBlock _heroNetLiq = new() { Text = "--", FontSize = UiScale.Title, FontWeight = FontWeight.Bold };
    private readonly Border _heroPnlPill = new() { IsVisible = false, HorizontalAlignment = HorizontalAlignment.Left, CornerRadius = UiScale.Small, Padding = new Thickness(10, 4), VerticalAlignment = VerticalAlignment.Center };
    private readonly TextBlock _heroPnlText = new() { Text = "--", FontSize = UiScale.Body, FontWeight = FontWeight.SemiBold };

    // Hero 右侧 4 格次级指标
    private readonly TextBlock _mMv = MakeMetricMain(), _mMvSub = MakeMetricSub();
    private readonly TextBlock _mCash = MakeMetricMain(), _mCashSub = MakeMetricSub();
    private readonly TextBlock _mConc = MakeMetricMain(), _mConcSub = MakeMetricSub();
    private readonly TextBlock _mDisc = MakeMetricMain(), _mDiscSub = MakeMetricSub();

    // 主体内容（支持切换账户 120fps 方向滑入）
    private readonly Grid _contentBody;
    private readonly SkiaMarketGrid _posGrid;
    private readonly Button _fltAll;
    private readonly Button _fltGain;
    private readonly Button _fltLoss;
    private readonly TextBox _searchBox;
    private readonly TextBlock _footerSummary = new() { Text = "等待同步实盘明细…", FontSize = UiScale.Caption, Classes = { "muted" }, TextTrimming = TextTrimming.CharacterEllipsis, VerticalAlignment = VerticalAlignment.Center };
    private readonly TextBlock _footerTotals = new() { Text = "--", FontSize = UiScale.Caption, FontWeight = FontWeight.SemiBold, TextTrimming = TextTrimming.CharacterEllipsis, VerticalAlignment = VerticalAlignment.Center };

    // 右侧集中度与风控提示
    private readonly SkiaMetricBars _weightBars;
    private readonly SkiaMetricBars _profitBars = new() { Bidirectional = true };
    private readonly Border _profitPane;
    private readonly Grid _positionArea = new() { RowDefinitions = new RowDefinitions("*,Auto") };
    private readonly TextBlock _weightTopHint = new() { Text = "--", FontSize = UiScale.Caption, Classes = { "muted" }, VerticalAlignment = VerticalAlignment.Center };
    private readonly TextBlock _acctMetaTxt = new() { Text = "加载账户风控明细…", FontSize = UiScale.Caption, LineHeight = 20, TextWrapping = TextWrapping.Wrap };
    private readonly StackPanel _alertsStack = new() { Spacing = UiScale.Gap };
    private readonly Border _leftCard;
    private readonly Border _chartCard;
    private readonly Border _alertCard;

    private bool _loading;
    private bool _hasPlayedInitialEntrance;

    public LivePositionsView(WorkstationHost host)
    {
        _host = host;

        var root = new Grid
        {
            RowDefinitions = new RowDefinitions("Auto,Auto,*"),
            RowSpacing = UiScale.Gap,
        };

        // ─── 1. 顶部多券商自适应切换条（水平滚动安全 + 4K 官方品牌 Logo 胶囊 + 接入更多券商入口） ─
        var topBar = new Grid
        {
            ColumnDefinitions = new ColumnDefinitions("*,Auto"),
        };

        var stripScroll = new ScrollViewer
        {
            HorizontalScrollBarVisibility = Avalonia.Controls.Primitives.ScrollBarVisibility.Auto,
            VerticalScrollBarVisibility = Avalonia.Controls.Primitives.ScrollBarVisibility.Disabled,
            Content = _venueStrip,
        };
        Grid.SetColumn(stripScroll, 0);
        topBar.Children.Add(stripScroll);

        var actSp = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Gap, Margin = new Thickness(12, 0, 0, 0), VerticalAlignment = VerticalAlignment.Center };
        var btnConnect = new Button { Content = "连接账户", Classes = { "ghost" }, Padding = new Thickness(11, 6), FontSize = UiScale.Caption };
        btnConnect.Click += (_, _) =>
        {
            MotionEngine.PlayTactileSpring(btnConnect);
            string targetSec = _activeVenueKey != AllVenuesKey && VenueBrandLogos.IsCryptoVenueId(_activeVenueKey)
                ? "crypto-exchange"
                : "tradfi-broker";
            _host.NavigateToSettingsSection(targetSec);
        };

        var btnRadarRefresh = new Button { Content = "刷新快照", Classes = { "ghost" }, Padding = new Thickness(11, 6), FontSize = UiScale.Caption };
        btnRadarRefresh.Click += async (_, _) =>
        {
            if (!btnRadarRefresh.IsEnabled || !Current || _host.PrivacyMasked) return;
            int version = _scopeVersion;
            string selection = _activeVenueKey;
            bool Same() => Current && version == _scopeVersion && selection == _activeVenueKey && !_host.PrivacyMasked;
            MotionEngine.PlayTactileSpring(btnRadarRefresh);
            btnRadarRefresh.IsEnabled = false;
            btnRadarRefresh.Content = "读取快照…";
            try
            {
                var targetVenues = _activeVenueKey == AllVenuesKey
                    ? _venues.Where(v => v.Configured).Select(v => v.Id).ToList()
                    : [_activeVenueKey];

                if (targetVenues.Count == 0)
                {
                    _host.Toast("请先在设置中连接账户");
                    return;
                }
                int okCnt = 0;
                foreach (var vid in targetVenues)
                {
                    if (!Same()) return;
                    if (vid == _host.Accounts.Stock)
                    {
                        if ((await _host.RefreshStockAsync()).ValueKind == JsonValueKind.Object) okCnt++;
                        continue;
                    }
                    var postRes = await _host.Api.PostAsync("/api/refresh-radar", new { venue = vid, include_8k = false }, timeoutSec: 45);
                    if (postRes.Ok && MarketChannel.Confirmed(postRes.Data, "ok")
                        && MatchesVenue(postRes.Data.GetObj("risk_radar"), vid)) okCnt++;
                }

                if (!Same()) return;
                await RefreshAsync(silent: false);
                if (!Same()) return;
                if (okCnt > 0)
                {
                    _host.Toast(targetVenues.Count == 1
                        ? $"{VenueBrandLogos.FindById(targetVenues[0]).NameCn} 实盘已更新"
                        : $"已同步 {okCnt}/{targetVenues.Count} 个实盘通道");
                }
                else
                {
                    _host.Toast("未收到匹配的账户快照，请检查券商授权与网络", "error");
                }
            }
            finally
            {
                btnRadarRefresh.Content = "刷新快照";
                btnRadarRefresh.IsEnabled = true;
            }
        };

        var btnSync = new Button { Content = "同步", Classes = { "primary" }, Padding = new Thickness(13, 6), FontSize = UiScale.Caption };
        btnSync.Click += (_, _) =>
        {
            MotionEngine.PlayTactileSpring(btnSync);
            _ = RefreshAsync(silent: false);
        };

        actSp.Children.Add(btnConnect);
        actSp.Children.Add(btnRadarRefresh);
        actSp.Children.Add(btnSync);
        Grid.SetColumn(actSp, 1);
        topBar.Children.Add(actSp);
        root.Children.Add(UiFactory.CommandBar(topBar));

        // ─── 2. 纯净 Apple Pro 资产主卡（零彩色顶线、严格列宽裁剪防溢出重叠） ───
        _heroCard = new Border
        {
            Classes = { "bento-pane" },
            Padding = new Thickness(UiScale.Section, UiScale.Gap),
        };

        var heroBody = new Grid
        {
            ColumnDefinitions = new ColumnDefinitions("1.15*,18,1.85*"),
        };

        // Hero 左侧：4K 官方品牌 Logo + 平台身份 + 大号净清算价值 + 盈亏胶囊（Grid 约束列宽，永不溢出重叠）
        var heroLeft = new StackPanel { Spacing = UiScale.Gap, VerticalAlignment = VerticalAlignment.Center, ClipToBounds = true };
        var brandRow = new Grid
        {
            ColumnDefinitions = new ColumnDefinitions("Auto,*"),
        };
        _heroLogoHost.Margin = new Thickness(0, 0, 12, 0);
        Grid.SetColumn(_heroLogoHost, 0);
        brandRow.Children.Add(_heroLogoHost);

        var brandTextSp = new StackPanel { Spacing = UiScale.Unit, VerticalAlignment = VerticalAlignment.Center, ClipToBounds = true };
        var titleRow = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
        Grid.SetColumn(_heroTitle, 0);
        titleRow.Children.Add(_heroTitle);
        var roBadge = new Border
        {
            Margin = new Thickness(8, 0, 0, 0),
            VerticalAlignment = VerticalAlignment.Center,
            Child = new StackPanel
            {
                Orientation = Orientation.Horizontal,
                Spacing = UiScale.Unit,
                Children =
                {
                    _liveDot,
                    new TextBlock { Text = "只读快照", FontSize = UiScale.Micro, FontWeight = FontWeight.Medium, Foreground = UiFactory.ResBrush("TextSecondaryBrush", "#8798AC") },
                },
            },
        };
        Grid.SetColumn(roBadge, 1);
        titleRow.Children.Add(roBadge);

        brandTextSp.Children.Add(titleRow);
        brandTextSp.Children.Add(_heroSub);
        Grid.SetColumn(brandTextSp, 1);
        brandRow.Children.Add(brandTextSp);
        heroLeft.Children.Add(brandRow);

        var valRow = new StackPanel { Spacing = UiScale.Unit, VerticalAlignment = VerticalAlignment.Center };
        valRow.Children.Add(new TextBlock { Text = "账户净值  ·  美元", Classes = { "muted" }, FontSize = UiScale.Caption });
        valRow.Children.Add(new RollingValue(_heroNetLiq));
        _heroPnlPill.Child = _heroPnlText;
        valRow.Children.Add(_heroPnlPill);
        heroLeft.Children.Add(valRow);

        Grid.SetColumn(heroLeft, 0);
        heroBody.Children.Add(heroLeft);

        var metricGrid = new Avalonia.Controls.Primitives.UniformGrid { Rows = 1, Columns = 4,
            VerticalAlignment = VerticalAlignment.Center };
        metricGrid.Children.Add(MakeMetricTile("持仓市值", _mMv, _mMvSub));
        metricGrid.Children.Add(MakeMetricTile("可用现金", _mCash, _mCashSub));
        metricGrid.Children.Add(MakeMetricTile("最大单项占比", _mConc, _mConcSub));
        metricGrid.Children.Add(MakeMetricTile("账户类型", _mDisc, _mDiscSub));
        heroBody.SizeChanged += (_, e) =>
        {
            bool wide = e.NewSize.Width >= UiScale.Wide;
            metricGrid.Columns = wide ? 4 : 2;
            metricGrid.Rows = wide ? 1 : 2;
            heroBody.ColumnDefinitions[0].Width = new GridLength(wide ? 1 : 1.15, GridUnitType.Star);
            heroBody.ColumnDefinitions[2].Width = new GridLength(wide ? 3 : 1.85, GridUnitType.Star);
        };
        Grid.SetColumn(metricGrid, 2);
        heroBody.Children.Add(metricGrid);

        _heroCard.Child = heroBody;
        Grid.SetRow(_heroCard, 1);
        root.Children.Add(_heroCard);

        // 状态指示点保持静态实心（已移除永久呼吸动画，避免整窗 DWM 持续重合成）
        _liveDot.Opacity = 1.0;

        // ─── 3. 主体双栏：左实盘持仓明细表 (66%) | 右仓位集中度与风控提示 (34%) ─
        _contentBody = new Grid { ColumnDefinitions = new ColumnDefinitions("2.3*,5,1*") };

        _leftCard = new Border { Classes = { "bento-pane" }, Padding = new Thickness(10, 9) };
        var leftGrid = new Grid { RowDefinitions = new RowDefinitions("Auto,*,Auto") };

        // 左卡头部：标题 + 全部/盈利/亏损 Apple 分段 + 搜索过滤
        var posHdr = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto,Auto"), Margin = new Thickness(0, 0, 0, 10) };
        posHdr.Children.Add(new TextBlock
        {
            Text = "实盘持仓明细",
            FontSize = UiScale.Label,
            FontWeight = FontWeight.SemiBold,
            VerticalAlignment = VerticalAlignment.Center,
        });

        var fltTrack = new Border { Classes = { "apple-seg-track" }, Margin = new Thickness(0, 0, 8, 0), VerticalAlignment = VerticalAlignment.Center };
        var fltSp = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Fine };
        _fltAll = MakeFilterBtn("全部", "all", true);
        _fltGain = MakeFilterBtn("盈利", "gain", false);
        _fltLoss = MakeFilterBtn("亏损", "loss", false);
        fltSp.Children.Add(_fltAll);
        fltSp.Children.Add(_fltGain);
        fltSp.Children.Add(_fltLoss);
        fltTrack.Child = fltSp;
        Grid.SetColumn(fltTrack, 1);
        posHdr.Children.Add(fltTrack);

        _searchBox = UiFactory.MakeSearch("标的或平台", 148, UiScale.DenseRow);
        _searchBox.TextChanged += (_, _) =>
        {
            _searchQuery = (_searchBox.Text ?? string.Empty).Trim();
            RenderFilteredGrid();
        };
        Grid.SetColumn(_searchBox, 2);
        posHdr.Children.Add(_searchBox);

        Grid.SetRow(posHdr, 0);
        leftGrid.Children.Add(posHdr);

        _posGrid = new SkiaMarketGrid { FitRowHeight = (float)UiScale.Tab, EmptyText = "等待账户快照" };
        ConfigureGridColumns(showVenueColumn: false);
        _posGrid.RowDoubleClicked += obj =>
        {
            if (obj is LivePosRow r) OpenRowInTerminal(r);
        };
        _posGrid.RowContextRequested += obj =>
        {
            if (obj is LivePosRow row && CanUse(row)) ShowPositionContextMenu(row);
        };
        _profitPane = UiFactory.BentoPane("浮盈亏排名（按绝对值）", _profitBars);
        Grid.SetRow(_profitPane, 1);
        _positionArea.Children.Add(_posGrid);
        _positionArea.Children.Add(_profitPane);
        _positionArea.SizeChanged += (_, _) => FitProfitPane();
        Grid.SetRow(_positionArea, 1);
        leftGrid.Children.Add(_positionArea);

        // 左卡底部汇总条（彻底消灭表格下方空洞，清晰总结成本/市值/盈亏）
        var footerBar = new Border
        {
            Margin = new Thickness(0, 5, 0, 0),
            Padding = new Thickness(5, 7, 5, 0),
            BorderThickness = new Thickness(0, 1, 0, 0),
            [!Border.BorderBrushProperty] = UiFactory.DynRes("BorderSubtleBrush"),
            Child = new Grid
            {
                ColumnDefinitions = new ColumnDefinitions("*,Auto"),
                Children =
                {
                    _footerSummary,
                    SetCol(_footerTotals, 1),
                },
            },
        };
        Grid.SetRow(footerBar, 2);
        leftGrid.Children.Add(footerBar);

        _leftCard.Child = leftGrid;
        Grid.SetColumn(_leftCard, 0);
        _contentBody.Children.Add(_leftCard);

        var rightCol = new Grid { RowDefinitions = new RowDefinitions("1.6*,1*"), RowSpacing = UiScale.Gap };

        _chartCard = new Border { Classes = { "bento-pane" }, Padding = new Thickness(14, 12) };
        var cg = new Grid { RowDefinitions = new RowDefinitions("Auto,*") };
        var chHdr = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), Margin = new Thickness(0, 0, 0, 8) };
        chHdr.Children.Add(new TextBlock { Text = "持仓分布 · 前八", FontSize = UiScale.Body, FontWeight = FontWeight.SemiBold, VerticalAlignment = VerticalAlignment.Center });
        Grid.SetColumn(_weightTopHint, 1);
        chHdr.Children.Add(_weightTopHint);
        Grid.SetRow(chHdr, 0);
        cg.Children.Add(chHdr);

        _weightBars = new SkiaMetricBars { Bidirectional = false, EmptyText = "暂无实盘持仓分布" };
        void UpdateBarTheme() => _profitBars.IsLightTheme = _weightBars.IsLightTheme = !_host.IsDarkTheme;
        ActualThemeVariantChanged += (_, _) => UpdateBarTheme();
        UpdateBarTheme();
        var weights = new ScrollViewer { Content = _weightBars, VerticalScrollBarVisibility = Avalonia.Controls.Primitives.ScrollBarVisibility.Auto };
        Grid.SetRow(weights, 1);
        cg.Children.Add(weights);
        _chartCard.Child = cg;
        Grid.SetRow(_chartCard, 0);
        rightCol.Children.Add(_chartCard);

        _alertCard = new Border { Classes = { "bento-pane" }, Padding = new Thickness(14, 12, 0, 12) };
        var ag = new Grid { RowDefinitions = new RowDefinitions("Auto,*") };
        ag.Children.Add(new TextBlock { Text = "快照与风险提醒", FontSize = UiScale.Body, FontWeight = FontWeight.SemiBold, Margin = new Thickness(0, 0, 14, 8) });
        var alertScroll = new ScrollViewer
        {
            VerticalScrollBarVisibility = Avalonia.Controls.Primitives.ScrollBarVisibility.Auto,
            HorizontalScrollBarVisibility = Avalonia.Controls.Primitives.ScrollBarVisibility.Disabled,
            Padding = new Thickness(0),
            Content = new StackPanel
            {
                Spacing = UiScale.Gap,
                Margin = new Thickness(0, 0, 14, 12),
                Children = { _acctMetaTxt, _alertsStack },
            },
        };
        Grid.SetRow(alertScroll, 1);
        ag.Children.Add(alertScroll);
        _alertCard.Child = ag;
        Grid.SetRow(_alertCard, 1);
        rightCol.Children.Add(_alertCard);

        Grid.SetColumn(rightCol, 2);
        _contentBody.Children.Add(rightCol);
        Grid.SetRow(_contentBody, 2);
        root.Children.Add(_contentBody);

        Content = root;

        // 先用当前已激活主券商渲染骨架胶囊，随后由 /api/settings 动态接管所有已配置通道
        RebuildVenueStrip(
        [
            new DiscoveredVenue(_host.ActiveTradfiVenue, "tradfi", false, true, VenueBrandLogos.FindById(_host.ActiveTradfiVenue)),
            new DiscoveredVenue(_host.ActiveCryptoVenue, "crypto", false, true, VenueBrandLogos.FindById(_host.ActiveCryptoVenue)),
        ], preserveSelection: false);
        _host.PrivacyMaskChanged += OnPrivacyChanged;
        _host.AccountChanged += InvalidateAccounts;
    }

    private Button MakeFilterBtn(string text, string mode, bool active)
    {
        var btn = new Button
        {
            Content = text,
            Classes = { active ? "apple-seg-active" : "apple-seg" },
            Padding = new Thickness(9, 3),
            FontSize = UiScale.Caption,
        };
        btn.Click += (_, _) =>
        {
            if (_filterMode == mode) return;
            _filterMode = mode;
            UiFactory.SetExclusiveClass(_fltAll, "apple-seg-active", "apple-seg", mode == "all");
            UiFactory.SetExclusiveClass(_fltGain, "apple-seg-active", "apple-seg", mode == "gain");
            UiFactory.SetExclusiveClass(_fltLoss, "apple-seg-active", "apple-seg", mode == "loss");
            MotionEngine.PlayTactileSpring(btn);
            MotionEngine.PlayTabCrossFade(_posGrid, slideX: 10);
            RenderFilteredGrid();
        };
        return btn;
    }

    private void ConfigureGridColumns(bool showVenueColumn)
    {
        _posGrid.SetColumns(
            new("代码", 0, 1.25f, GridColKind.Symbol),
            new(showVenueColumn ? "账户" : "类型", 0, 1, GridColKind.Text),
            new("数量", 0, 1, GridColKind.Numeric),
            new("均价", 0, 1, GridColKind.Numeric),
            new("快照价", 0, 1.16f, GridColKind.Numeric),
            new("市值", 0, 1.31f, GridColKind.Numeric),
            new("浮动盈亏", 0, 1.93f, GridColKind.Pnl),
            new("占比", 68, kind: GridColKind.Numeric));
    }

    private void RebuildVenueStrip(List<DiscoveredVenue> discovered, bool preserveSelection)
    {
        _snapshotVersion++;
        _snapshots.Clear();
        _venues = discovered;
        _venueStrip.Children.Clear();
        _venueButtons.Clear();

        if (!preserveSelection || (_activeVenueKey != AllVenuesKey && !_venues.Any(v => string.Equals(v.Id, _activeVenueKey, StringComparison.OrdinalIgnoreCase))))
        {
            // 默认优先选中当前激活的已配置主美股券商，否则选第一个已配置通道
            var preferred = _venues.FirstOrDefault(v => v.IsPrimary && v.Domain == "tradfi")
                ?? _venues.FirstOrDefault(v => v.Configured)
                ?? _venues.FirstOrDefault();
            _activeVenueKey = preferred?.Id ?? AllVenuesKey;
        }

        // 若发现 >= 2 个通道，首位提供「全部账户汇总」胶囊
        if (_venues.Count >= 2)
        {
            var allBtn = BuildAggregatePill(_venues);
            _venueButtons[AllVenuesKey] = allBtn;
            _venueStrip.Children.Add(allBtn);
        }

        foreach (var v in _venues)
        {
            var pill = BuildVenuePill(v);
            _venueButtons[v.Id] = pill;
            _venueStrip.Children.Add(pill);
        }

        UpdateVenuePillStyles();
        RenderActiveSelection();
    }

    private Button BuildAggregatePill(List<DiscoveredVenue> venues)
    {
        var btn = new Button { Content = $"全部账户  {venues.Count}", Classes = { "workspace-tab" } };
        btn.Click += (_, _) => SwitchVenue(AllVenuesKey);
        return btn;
    }

    private Button BuildVenuePill(DiscoveredVenue venue)
    {
        var label = VenueName(venue.Id, venue.Domain);
        var content = new StackPanel
        {
            Orientation = Orientation.Horizontal, Spacing = UiScale.Gap, VerticalAlignment = VerticalAlignment.Center,
            Children =
            {
                VenueBrandLogos.CreateBadge(venue.Meta, 18),
                new TextBlock { Text = label, VerticalAlignment = VerticalAlignment.Center },
            },
        };
        var btn = new Button { Content = content, Classes = { "workspace-tab" } };
        ToolTip.SetTip(btn, venue.Configured ? $"{label}  ·  已配置" : $"{label}  ·  连接状态待核实");
        btn.Click += (_, _) => SwitchVenue(venue.Id);
        return btn;
    }

    private static string VenueName(string id, string domain) =>
        MarketChannel.VenueName(id) + (domain == "crypto" ? "现货" : "");

    private void UpdateVenuePillStyles()
    {
        foreach (var (key, btn) in _venueButtons)
        {
            bool active = string.Equals(key, _activeVenueKey, StringComparison.OrdinalIgnoreCase);
            btn.Classes.Set("current", active);
        }
    }

    private void SwitchVenue(string targetKey)
    {
        if (string.Equals(_activeVenueKey, targetKey, StringComparison.OrdinalIgnoreCase)) return;

        int oldIdx = GetVenueTabIndex(_activeVenueKey);
        int newIdx = GetVenueTabIndex(targetKey);
        double dir = newIdx >= oldIdx ? 16.0 : -16.0;

        _activeVenueKey = targetKey;
        _scopeVersion++;
        UiFactory.HideActionFlyout();
        UpdateVenuePillStyles();

        if (_venueButtons.TryGetValue(targetKey, out var btn))
            MotionEngine.PlayTactileSpring(btn);

        MotionEngine.PlayTabCrossFade(_heroCard, slideX: dir * 0.65);
        MotionEngine.PlayTabCrossFade(_contentBody, slideX: dir);

        RenderActiveSelection();
        _ = FetchSnapshotsForActiveAsync(forceNetwork: false);
    }

    private int GetVenueTabIndex(string key)
    {
        if (key == AllVenuesKey) return 0;
        for (int i = 0; i < _venues.Count; i++)
        {
            if (string.Equals(_venues[i].Id, key, StringComparison.OrdinalIgnoreCase))
                return i + 1;
        }
        return 0;
    }

    public async Task RefreshAsync(bool silent = false)
    {
        if (_loading || !Current) return;
        int scopeVersion = _scopeVersion;
        _loading = true;
        try
        {
            // 1. 动态探测当前用户的全部已配置券商与交易所（绝不硬编码任何个人通道）
            var discovered = await DiscoverUserVenuesAsync(forceNetwork: !silent);
            if (!Current || scopeVersion != _scopeVersion) return;
            await Dispatcher.UIThread.InvokeAsync(() =>
            {
                if (!Current || scopeVersion != _scopeVersion) return;
                bool changed = discovered.Count != _venues.Count
                    || !discovered.Select(x => (x.Id, x.Configured, x.IsPrimary)).SequenceEqual(_venues.Select(x => (x.Id, x.Configured, x.IsPrimary)));
                if (changed) RebuildVenueStrip(discovered, preserveSelection: true);

                if (!_hasPlayedInitialEntrance)
                {
                    _hasPlayedInitialEntrance = true;
                    MotionEngine.PlayStaggeredEntrance([_heroCard, _leftCard, _chartCard, _alertCard], stepDelayMs: 38);
                }
            });

            // 2. 并行拉取当前所需通道的真实只读实盘快照
            if (Current && scopeVersion == _scopeVersion) await FetchSnapshotsForActiveAsync(forceNetwork: !silent);
        }
        finally
        {
            _loading = false;
        }
    }

    private async Task<List<DiscoveredVenue>> DiscoverUserVenuesAsync(bool forceNetwork)
    {
        var result = new List<DiscoveredVenue>();
        try
        {
            var res = await _host.Api.GetSwrAsync("/api/settings", TimeSpan.FromSeconds(30), forceNetwork: forceNetwork, suppressAuthEvent: true, timeoutSec: 10);
            if (res.Ok && res.Data.ValueKind == JsonValueKind.Object)
            {
                var cfg = res.Data.GetObj("config");
                string primaryVenue = MarketChannel.Normalize(cfg.GetStr("venue"));

                var presets = res.Data.GetObj("venue_presets");
                if (presets.ValueKind == JsonValueKind.Object)
                {
                    foreach (var prop in presets.EnumerateObject())
                    {
                        string vid = MarketChannel.Normalize(prop.Name);
                        var item = prop.Value;
                        if (item.ValueKind != JsonValueKind.Object) continue;

                        string track = item.GetStr("market_track").ToLowerInvariant();
                        string domain = track.Contains("crypto") || VenueBrandLogos.IsCryptoVenueId(vid) ? "crypto" : "tradfi";
                        bool configured = MarketChannel.Confirmed(item, "credentials_configured");
                        // IBKR 默认本地网关未填账户时在 settings 里 credentials_configured 可能为 true，仅当用户实际选中或填了 account_id 才视作已配置
                        if (vid == "ibkr" && !string.Equals(primaryVenue, "ibkr", StringComparison.OrdinalIgnoreCase))
                        {
                            bool hasIbkrSecret = false;
                            foreach (var sf in item.GetArr("secret_fields"))
                            {
                                var st = sf.GetObj("status");
                                if (st.ValueKind == JsonValueKind.Object && st.GetBool("configured", false))
                                {
                                    hasIbkrSecret = true;
                                    break;
                                }
                            }
                            configured = hasIbkrSecret;
                        }

                        bool isPrimary = vid == _host.ActiveTradfiVenue || vid == _host.ActiveCryptoVenue;

                        if (configured || isPrimary)
                        {
                            string lbl = item.GetStr("label");
                            result.Add(new DiscoveredVenue(vid, domain, configured, isPrimary, VenueBrandLogos.FindById(vid, lbl)));
                        }
                    }
                }
            }
        }
        catch { }

        // 未连接时仍保留设置中的渠道入口。
        if (result.Count == 0)
        {
            result.Add(new DiscoveredVenue(_host.ActiveTradfiVenue, "tradfi", false, true, VenueBrandLogos.FindById(_host.ActiveTradfiVenue)));
            result.Add(new DiscoveredVenue(_host.ActiveCryptoVenue, "crypto", false, true, VenueBrandLogos.FindById(_host.ActiveCryptoVenue)));
        }

        // 排序：已配置优先 → 美股主通道 → 加密主通道 → 其余按字母
        return result.DistinctBy(v => v.Id)
            .OrderByDescending(v => v.Configured)
            .ThenByDescending(v => v.IsPrimary)
            .ThenBy(v => v.Domain == "tradfi" ? 0 : 1)
            .ThenBy(v => v.Id, StringComparer.OrdinalIgnoreCase)
            .ToList();
    }

    private async Task FetchSnapshotsForActiveAsync(bool forceNetwork)
    {
        int version = ++_snapshotVersion;
        var targets = _venues.Where(v => _activeVenueKey == AllVenuesKey ||
            string.Equals(v.Id, _activeVenueKey, StringComparison.OrdinalIgnoreCase)).ToArray();
        var results = await Task.WhenAll(targets.Select(v => FetchOneVenueAsync(v, forceNetwork)));
        if (!Current || version != _snapshotVersion) return;
        for (int i = 0; i < targets.Length; i++)
        {
            if (results[i] is { } snapshot) _snapshots[targets[i].Id] = snapshot;
            else _snapshots.Remove(targets[i].Id);
        }
        RenderActiveSelection();
    }

    private static bool MatchesVenue(JsonElement radar, string venue) =>
        AccountScope.MatchesRadar(radar, venue, VenueBrandLogos.IsCryptoVenueId(venue))
        && radar.GetObj("account").ValueKind == JsonValueKind.Object;

    private async Task<VenueSnapshot?> FetchOneVenueAsync(DiscoveredVenue venue, bool forceNetwork)
    {
        var res = await _host.Api.GetSwrAsync($"/api/status?venue={Uri.EscapeDataString(venue.Id)}",
            TimeSpan.FromSeconds(6), forceNetwork, suppressAuthEvent: true, timeoutSec: 12);
        var radar = res.Data.GetObj("risk_radar");
        if (res.Ok && venue.Id == _host.Accounts.Stock && res.Data.GetStr("account_source") == "unavailable")
            radar = _host.ReadStock(res.Data);
        if (!res.Ok || !MatchesVenue(radar, venue.Id)
            || res.Data.TryProp("ok", out _) && !MarketChannel.Confirmed(res.Data, "ok")
            || res.Data.GetObj("system").GetStr("venue") is { Length: > 0 } id && MarketChannel.Normalize(id) != venue.Id)
            return null;

        var acct = radar.GetObj("account");
        double? equity = acct.GetDouble("liquidation_value_usd");
        bool hasCost = venue.Domain == "tradfi";
        var rows = new List<LivePosRow>();
        foreach (var p in radar.GetArr("positions"))
        {
            string symbol = p.GetStr("symbol", "ticker").Trim().ToUpperInvariant();
            if (symbol.Length == 0) continue;
            var quantity = p.GetDouble("quantity", "qty");
            var avg = hasCost ? p.GetDouble("avg_price", "entry_price") : null;
            var last = p.GetDouble("last_price", "mark_price");
            var mv = p.GetDouble("market_value_usd") ?? quantity * last;
            var cost = hasCost ? p.GetDouble("cost_basis_usd") ?? quantity * avg : null;
            var pnl = hasCost ? p.GetDouble("open_pnl_usd", "unrealized_pnl") : null;
            var pct = hasCost ? p.GetDouble("open_pnl_pct") : null;
            var weight = p.GetDouble("weight_pct") ?? (equity > 0 && mv.HasValue ? Math.Abs(mv.Value) / equity * 100 : (double?)null);
            rows.Add(new LivePosRow(venue.Id, MarketChannel.VenueName(venue.Id), venue.Domain, symbol,
                p.GetStr("asset_type") switch
                {
                    "EQUITY" => "股票", "OPTION" => "期权", "CRYPTO_SPOT" => "现货",
                    _ => p.GetStrOr("asset_type", venue.Domain == "crypto" ? "现货" : "股票"),
                },
                quantity, avg, last, mv, cost, pnl, pct, weight));
        }
        var alerts = radar.GetArr("alerts").Select(a => (a.GetStrOr("level", "info"),
            a.GetStrOr("title", a.GetStr("code")), a.GetStr("message", "detail"))).ToList();
        return new VenueSnapshot(venue.Id, venue.Domain,
            radar.GetStrOr("venue_label", venue.Meta.NameCn), radar.GetStr("generated_utc"),
            acct.GetStrOr("account_type", "--"), equity, acct.GetDouble("total_market_value_usd"),
            hasCost ? acct.GetDouble("total_cost_basis_usd") : null,
            hasCost ? acct.GetDouble("total_open_pnl_usd") : null,
            hasCost ? acct.GetDouble("total_open_pnl_pct") : null,
            acct.GetDouble("cash_balance_usd"), acct.GetDouble("buying_power_margin_usd"),
            acct.GetDouble("margin_balance_usd"), acct.GetDouble("top1_weight_pct"), acct.GetDouble("top3_weight_pct"),
            acct.GetDouble("round_trips"), acct.TryProp("pdt_restricted", out var flag)
                && flag.ValueKind is JsonValueKind.True or JsonValueKind.False ? flag.GetBoolean() : null,
            rows.OrderByDescending(r => Math.Abs(r.MarketVal ?? 0)).ToList(), alerts);
    }

    private static string SnapshotTime(string raw) => DateTimeOffset.TryParse(raw, out var date)
        ? date.AtDisplayZone().ToString("yyyy-MM-dd HH:mm:ss") : "时间未知";

    private string Money(double? value) => value.HasValue ? _host.MaskAmount(JsonExt.FmtUsd(value)) : "--";

    private static string Percent(double? value) => value.HasValue ? $"{value:F1}%" : "--";

    private static string PositionPrice(double? price, string market) => price switch
    {
        null or <= 0 => "--",
        < 1 => QuoteDisplay.Price(price),
        _ => price.Value.ToString(market == "crypto" ? "N2" : "#,##0.00##"),
    };

    private string Profit(double? value, double? percent)
    {
        if (value is not { } pnl) return "--";
        string suffix = percent.HasValue ? $" ({percent:+0.00;-0.00;0.00}%)" : "";
        return _host.MaskAmount($"{(pnl >= 0 ? "+" : "-")}${Math.Abs(pnl):N2}{suffix}");
    }

    private void RenderActiveSelection()
    {
        bool all = _activeVenueKey == AllVenuesKey;
        ConfigureGridColumns(showVenueColumn: all);
        var selected = _venues.Where(v => all || v.Id == _activeVenueKey).ToList();
        var list = _host.PrivacyMasked ? [] :
            selected.Select(v => _snapshots.GetValueOrDefault(v.Id)).OfType<VenueSnapshot>().ToList();
        var icons = new StackPanel { Orientation = Orientation.Horizontal, Spacing = -4 };
        foreach (var venue in selected.Take(3))
            icons.Children.Add(VenueBrandLogos.CreateBadge(venue.Meta, all ? 26 : 36));
        _heroLogoHost.Content = icons;
        _heroTitle.Text = all ? "账户汇总" : selected.FirstOrDefault() is { } venueInfo
            ? VenueName(venueInfo.Id, venueInfo.Domain) : "实盘账户";
        _liveDot.IsVisible = list.Count > 0;
        _hasSnapshot = list.Count > 0;
        if (!_hasSnapshot)
        {
            MotionEngine.CancelNumericValue(_heroNetLiq);
            _heroSub.Text = _host.PrivacyMasked ? "账户已隐匿" : "暂无可用快照";
            ToolTip.SetTip(_heroSub, null);
            ToolTip.SetTip(_mCashSub, null);
            _heroNetLiq.Text = _heroPnlText.Text = _mMv.Text = _mCash.Text = _mConc.Text = _mDisc.Text = "--";
            if (_host.PrivacyMasked) _heroNetLiq.Text = "••••••";
            _heroPnlPill.IsVisible = false;
            _mMvSub.Text = "建仓成本 --";
            _mCashSub.Text = "购买力 --";
            _mConcSub.Text = "前三合计 --";
            _mDiscSub.Text = "尚未同步";
            _mConc.ClearValue(TextBlock.ForegroundProperty);
            _currentRows = [];
            RenderFilteredGrid();
            RenderRightSide([], [], _host.PrivacyMasked ? "已隐藏账户详情" : "确认已在设置中授权账户，再点击「刷新快照」。");
            return;
        }

        var first = list[0];
        bool complete = list.Count == selected.Count;
        double? Sum(Func<VenueSnapshot, double?> get) => complete
            ? list.Aggregate((double?)0, (acc, s) => acc + get(s)) : null;
        var equity = Sum(s => s.NetLiq);
        double? cost = Sum(s => s.TotalCostBasis);
        double? pnl = Sum(s => s.OpenPnl);
        double? pct = !all ? first.OpenPnlPct : cost > 0 ? pnl / cost * 100 : null;
        _currentRows = all
            ? list.SelectMany(s => s.Positions)
                .Select(r => r with { WeightPct = equity > 0 && r.MarketVal is double value ? Math.Abs(value) / equity * 100 : null })
                .OrderByDescending(r => Math.Abs(r.MarketVal ?? 0)).ToList()
            : first.Positions;

        var alerts = list.SelectMany(s => s.Alerts.Select(a =>
            (a.Level, all ? $"{VenueBrandLogos.FindById(s.VenueId).NameCn} · {a.Title}" : a.Title, a.Detail))).ToList();
        _heroSub.Text = all ? $"已同步 {list.Count} / {selected.Count} 个渠道  ·  " +
            (complete ? $"{_currentRows.Count} 笔持仓" : "未合计") : $"快照  {SnapshotTime(first.GeneratedUtc)}";
        var times = string.Join("\n", list.Select(s => $"{s.VenueLabel}  ·  {SnapshotTime(s.GeneratedUtc)}"));
        ToolTip.SetTip(_heroSub, times);
        if (equity.HasValue) MotionEngine.AnimateNumericValue(_heroNetLiq, equity.Value, v => JsonExt.FmtUsd(v));
        else
        {
            MotionEngine.CancelNumericValue(_heroNetLiq);
            _heroNetLiq.Text = "--";
        }
        _heroPnlPill.IsVisible = pnl.HasValue;
        _heroPnlPill.Background = new SolidColorBrush(Color.Parse(pnl >= 0 ? "#2030D158" : "#20FF453A"));
        _heroPnlText.Foreground = UiFactory.ResBrush(pnl >= 0 ? "GainBrush" : "LossBrush", "#8798AC");
        _heroPnlText.Text = Profit(pnl, pct);
        _mMv.Text = Money(Sum(s => s.TotalMarketValue));
        _mMvSub.Text = !cost.HasValue && list.Any(s => s.Domain == "crypto")
            ? "现货成本未核实" : $"建仓成本 {Money(cost)}";
        _mCash.Text = Money(Sum(s => s.CashBalance));
        _mCashSub.Text = !all && first.Domain == "crypto" ? "仅现货账户" : $"购买力 {Money(Sum(s => s.BuyingPower))}  ·  融资 {Money(Sum(s => s.MarginBalance))}";
        ToolTip.SetTip(_mCashSub, _mCashSub.Text);
        var weights = _currentRows.GroupBy(r => (r.Market, r.Symbol))
            .Select(g => g.Aggregate((double?)0, (sum, r) => sum + r.WeightPct)).OrderDescending().ToArray();
        bool measured = weights.Length > 0 && weights.All(w => w.HasValue);
        double? top1 = (!all ? first.Top1Weight : null) ?? (measured ? weights[0] : null);
        double? top3 = (!all ? first.Top3Weight : null) ?? (measured ? weights.Take(3).Sum() : null);
        _mConc.Text = Percent(top1);
        _mConc.Foreground = UiFactory.ResBrush(top1 >= 45 ? "LossBrush" : top1 >= 28 ? "WarnBrush" : "TextPrimaryBrush", "#8798AC");
        _mConcSub.Text = $"前三合计 {Percent(top3)}";
        _mDisc.Text = all ? $"{list.Count} 个账户" : first.AccountType;
        _mDiscSub.Text = !all && first.Domain == "tradfi" && first.RoundTrips.HasValue && first.PdtRestricted.HasValue
            ? $"日内往返 {first.RoundTrips:0} 次  ·  {(first.PdtRestricted.Value ? "交易受限" : "未受限")}"
            : $"快照提醒 {alerts.Count} 条";
        RenderFilteredGrid();
        RenderRightSide(_currentRows, alerts, times);
    }

    private void RenderFilteredGrid()
    {
        bool isAll = _activeVenueKey == AllVenuesKey;
        IEnumerable<LivePosRow> query = _currentRows;
        if (_filterMode == "gain") query = query.Where(r => r.OpenPnl > 0);
        else if (_filterMode == "loss") query = query.Where(r => r.OpenPnl < 0);

        if (!string.IsNullOrWhiteSpace(_searchQuery))
        {
            query = query.Where(r =>
                r.Symbol.Contains(_searchQuery, StringComparison.OrdinalIgnoreCase)
                || r.VenueShort.Contains(_searchQuery, StringComparison.OrdinalIgnoreCase)
                || r.AssetType.Contains(_searchQuery, StringComparison.OrdinalIgnoreCase));
        }

        var filtered = query.ToList();
        _posGrid.EmptyText = _host.PrivacyMasked ? "持仓明细已隐匿" : !_hasSnapshot ? "等待账户快照" :
            _currentRows.Count == 0 ? "快照内没有持仓" : "没有符合筛选的持仓";
        _posGrid.SetRows(filtered, r =>
        [
            r.Symbol,
            isAll ? r.VenueShort : r.AssetType,
            _host.MaskAmount(r.Qty?.ToString("0.########") ?? "--"),
            PositionPrice(r.AvgPx, r.Market),
            PositionPrice(r.LastPx, r.Market),
            Money(r.MarketVal),
            Profit(r.OpenPnl, r.OpenPnlPct),
            Percent(r.WeightPct),
        ], r => (Math.Clamp((r.WeightPct ?? 0) * 1.25, 0, 100), r.OpenPnl > 0 ? 1 : r.OpenPnl < 0 ? -1 : 0));

        _profitBars.SetItems(filtered.Where(r => !_host.PrivacyMasked && r.OpenPnl.HasValue)
            .OrderByDescending(r => Math.Abs(r.OpenPnl!.Value)).Take(8)
            .Select(r => new MetricBarItem(isAll ? $"{r.VenueShort} {r.Symbol}" : r.Symbol,
                r.OpenPnl!.Value, Profit(r.OpenPnl, null))));
        FitProfitPane();
        int gainCnt = filtered.Count(r => r.OpenPnl > 0);
        int lossCnt = filtered.Count(r => r.OpenPnl < 0);
        double? sumPnl = filtered.Aggregate((double?)0, (acc, r) => acc + r.OpenPnl);
        double? sumMv = filtered.Aggregate((double?)0, (acc, r) => acc + r.MarketVal);
        bool partial = isAll && _venues.Any(v => !_snapshots.ContainsKey(v.Id));
        _footerSummary.Text = _host.PrivacyMasked ? "已隐匿" : !_hasSnapshot ? "等待同步" :
            $"{filtered.Count} / {_currentRows.Count} 笔  ·  盈 {gainCnt}  ·  亏 {lossCnt}";
        _footerTotals.Text = filtered.Count == 0 ? "--" : partial ? "渠道不全，暂不合计" :
            $"市值 {Money(sumMv)}   ·   浮盈亏 {Profit(sumPnl, null)}";
        _footerTotals.Foreground = UiFactory.ResBrush(sumPnl > 0 ? "GainBrush" : sumPnl < 0 ? "LossBrush" : "TextSecondaryBrush", "#8798AC");
    }

    private void FitProfitPane()
    {
        double free = _positionArea.Bounds.Height - _posGrid.HeaderHeight - _posGrid.RowCount * UiScale.Tab;
        _profitPane.IsVisible = !_host.PrivacyMasked && _profitBars.ItemCount > 0 &&
            free >= UiScale.Toolbar + Math.Min(2, _profitBars.ItemCount) * UiScale.DenseRow;
        if (_profitPane.IsVisible) _profitPane.Height = free;
    }

    private void RenderRightSide(List<LivePosRow> rows, List<(string Level, string Title, string Detail)> alerts, string metaText)
    {
        _weightTopHint.Text = !_hasSnapshot ? "--" : rows.Count > 0 ? $"{rows[0].Symbol}  {Percent(rows[0].WeightPct)}" : "无持仓";
        var weighted = rows.Where(r => r.WeightPct.HasValue).OrderByDescending(r => r.WeightPct).Take(8).ToList();
        _weightBars.MinHeight = Math.Max(60, 14 + weighted.Count * 23);
        _weightBars.SetItems(weighted.Select(r => new MetricBarItem(
            _activeVenueKey == AllVenuesKey && rows.Count(x => x.Symbol == r.Symbol) > 1 ? $"{r.VenueShort} {r.Symbol}" : r.Symbol,
            r.WeightPct!.Value,
            Percent(r.WeightPct),
            Accent: r.WeightPct >= 45 ? Color.Parse("#FF453A") : (r.WeightPct >= 25 ? Color.Parse("#FF9F0A") : Color.Parse("#0A84FF")))));

        _acctMetaTxt.Text = metaText;
        _alertsStack.Children.Clear();

        if (!_hasSnapshot) return;
        if (_host.PrivacyMasked || alerts.Count == 0)
        {
            _alertsStack.Children.Add(new TextBlock
            {
                Text = _host.PrivacyMasked ? "隐匿模式下隐藏账户提醒" : "本次快照没有返回提醒",
                FontSize = UiScale.Caption, Classes = { "muted" }, TextWrapping = TextWrapping.Wrap,
            });
            return;
        }

        foreach (var (lvl, title, detail) in alerts.Take(8))
        {
            bool severe = lvl.ToLowerInvariant() is "critical" or "high" or "error";
            string hex = severe ? "#FF453A" : lvl == "info" ? "#5697EC" : "#FF9F0A";
            _alertsStack.Children.Add(new Border
            {
                Padding = new Thickness(10, 3),
                BorderThickness = new Thickness(2, 0, 0, 0),
                BorderBrush = new SolidColorBrush(Color.Parse(hex)),
                Child = new StackPanel
                {
                    Spacing = UiScale.Unit,
                    Children =
                    {
                        new TextBlock
                        {
                            Text = title,
                            FontSize = UiScale.Caption,
                            FontWeight = FontWeight.SemiBold,
                            Foreground = new SolidColorBrush(Color.Parse(hex)),
                            TextWrapping = TextWrapping.Wrap,
                        },
                        new TextBlock
                        {
                            Text = detail,
                            FontSize = UiScale.Caption,
                            LineHeight = 16.5,
                            Classes = { "muted" },
                            TextWrapping = TextWrapping.Wrap,
                        },
                    },
                },
            });
        }
    }

    private bool CanUse(LivePosRow row) => Current && !_host.PrivacyMasked &&
        _currentRows.Any(item => ReferenceEquals(item, row));

    private static string? FeedFor(LivePosRow row) => (row.Market, row.VenueId, row.AssetType) switch
    {
        ("tradfi", "schwab" or "ibkr" or "moomoo", "股票" or "ETF") => row.VenueId,
        ("crypto", "binance", "现货") => "binance_spot",
        _ => null,
    };

    private void OpenRowInTerminal(LivePosRow row)
    {
        if (!CanUse(row)) return;
        if (FeedFor(row) is not { } feed)
        {
            _host.Toast("尚未接入该持仓对应的行情产品");
            return;
        }
        _host.SelectChannel(row.Market, feed);
        _host.Navigate("terminal");
        _host.LinkBroker.PublishSymbol(LinkGroup.Blue, row.Market, row.Symbol, "live_positions");
    }

    private void ShowPositionContextMenu(LivePosRow row)
    {
        var items = new List<ActionMenuItem>();
        bool SameFeed()
        {
            var channel = _host.Channel(row.Market);
            return CanUse(row) && channel.Venue == row.VenueId && channel.Product == (row.Market == "crypto" ? "spot" : "equity");
        }
        if (FeedFor(row) != null)
        {
            items.Add(new($"查看 {row.VenueShort} 的 {row.Symbol} 行情", () => OpenRowInTerminal(row)));
            if (SameFeed() && _host.Channel(row.Market).AllowsOrders)
                items.Add(new($"打开 {row.Symbol} 下单页", () =>
                {
                    if (SameFeed() && _host.Channel(row.Market).AllowsOrders) _host.OpenSymbolInTrade(row.Market, row.Symbol);
                }));
            if (SameFeed())
                items.Add(new($"将 {row.Symbol} 加入自选", () =>
                {
                    if (!SameFeed()) return;
                    WatchlistService.AddOrPin(row.Market, row.Symbol, pin: false);
                    _host.Toast($"已将 {row.Symbol} 加入自选");
                }));
        }
        items.Add(new($"草拟 {row.Symbol} 持仓分析问题", () =>
        {
            if (!CanUse(row) || _host.OwnerWindow is not MainWindow window) return;
            window.PreparePositionQuestion($"请分析 {row.VenueShort} 的 {row.Symbol} 持仓集中度。" +
                $"仓位占比 {Percent(row.WeightPct)}，成本均价 {QuoteDisplay.Price(row.AvgPx)}，快照价 {QuoteDisplay.Price(row.LastPx)}。");
        }));
        UiFactory.ShowActionFlyout(_posGrid, items, PlacementMode.BottomEdgeAlignedRight, showAtPointer: true);
    }

    private static TextBlock MakeMetricMain() => new() { Text = "--", FontSize = UiScale.Heading, TextTrimming = TextTrimming.CharacterEllipsis, FontWeight = FontWeight.SemiBold };
    private static TextBlock MakeMetricSub() => new() { Text = "同步中…", FontSize = UiScale.Caption, Classes = { "muted" }, TextTrimming = TextTrimming.CharacterEllipsis };

    private static Border MakeMetricTile(string label, TextBlock main, TextBlock sub)
    {
        var b = new Border
        {
            Padding = new Thickness(14, 5),
            BorderThickness = new Thickness(1, 0, 0, 0),
            [!Border.BorderBrushProperty] = UiFactory.DynRes("BorderSubtleBrush"),
            Child = new StackPanel
            {
                Spacing = UiScale.Unit,
                Children =
                {
                    new TextBlock { Text = label, FontSize = UiScale.Caption, Classes = { "muted" }, TextTrimming = TextTrimming.CharacterEllipsis },
                    main,
                    sub,
                },
            },
        };
        return b;
    }

    private static T SetCol<T>(T ctrl, int col) where T : Control
    {
        Grid.SetColumn(ctrl, col);
        return ctrl;
    }

    private void OnPrivacyChanged(bool masked)
    {
        _scopeVersion++;
        if (masked) _searchBox.Text = "";
        MotionEngine.PlayPrivacyMaskMorph(_heroNetLiq);
        RenderActiveSelection();
    }

    private void InvalidateAccounts()
    {
        _scopeVersion++;
        _snapshotVersion++;
        UiFactory.HideActionFlyout();
        _snapshots.Clear();
        RenderActiveSelection();
    }

    public void Dispose()
    {
        _disposed = true;
        _snapshotVersion++;
        _snapshots.Clear();
        _currentRows.Clear();
        _host.AccountChanged -= InvalidateAccounts;
        _host.PrivacyMaskChanged -= OnPrivacyChanged;
    }
}
