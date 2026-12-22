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
/// 公开多用户自适应「实盘持仓 (Live Positions)」工作台（Apple macOS Pro 美学规范）：
/// - 100% 解除个人券商硬编码：从 /api/settings 动态发现当前用户已配置/激活的任意美股券商
///   （Schwab / IBKR / Alpaca / Tradier / Moomoo）与加密交易所（Binance / Bybit / OKX / Bitget / Gate / KuCoin / Hyperliquid）
/// - 全系接入 4K 纯 Skia 矢量抗锯齿官方品牌 Logo（VenueBrandLogos.CreateBadge），支持单账户精览与多账户全景汇总
/// - Apple Stocks/Wallet Pro 旗舰 Hero 资产主卡 + 120fps 滚动数字 + 盈利/亏损/搜索过滤 + 底部汇总栏 + 零裁切风控卡片
/// - 严格只读安全快照（绝不静默下实盘单），双击或右键直连市场终端 K 线、期权链与 AI 风险诊断
/// </summary>
public sealed class LivePositionsView : UserControl, IWorkstationView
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
        double Qty,
        double AvgPx,
        double LastPx,
        double MarketVal,
        double CostBasis,
        double OpenPnl,
        double OpenPnlPct,
        double WeightPct);

    private sealed record VenueSnapshot(
        string VenueId,
        string Domain,
        string VenueLabel,
        string GeneratedUtc,
        string AccountType,
        double NetLiq,
        double TotalMarketValue,
        double TotalCostBasis,
        double OpenPnl,
        double OpenPnlPct,
        double CashBalance,
        double BuyingPower,
        double MarginBalance,
        double Top1Weight,
        double Top3Weight,
        int RoundTrips,
        bool PdtRestricted,
        List<LivePosRow> Positions,
        List<(string Level, string Title, string Detail)> Alerts);

    private readonly WorkstationHost _host;
    private List<DiscoveredVenue> _venues = [];
    private string _activeVenueKey = AllVenuesKey;
    private string _filterMode = "all"; // all | gain | loss
    private string _searchQuery = string.Empty;
    private readonly Dictionary<string, Button> _venueButtons = new(StringComparer.OrdinalIgnoreCase);
    private readonly Dictionary<string, VenueSnapshot> _snapshots = new(StringComparer.OrdinalIgnoreCase);
    private List<LivePosRow> _currentRows = [];

    // 顶部自适应券商胶囊条
    private readonly StackPanel _venueStrip = new() { Orientation = Orientation.Horizontal, Spacing = 8, VerticalAlignment = VerticalAlignment.Center };

    // Apple Pro Hero 资产主卡控件
    private readonly Border _heroCard;
    private readonly ContentControl _heroLogoHost = new() { VerticalAlignment = VerticalAlignment.Center };
    private readonly TextBlock _heroTitle = new() { Text = "实盘账户总览", FontSize = 15, FontWeight = FontWeight.SemiBold, TextTrimming = TextTrimming.CharacterEllipsis };
    private readonly TextBlock _heroSub = new() { Text = "正在自动探测已配置券商与交易所通道…", FontSize = 11.5, Classes = { "muted" }, TextTrimming = TextTrimming.CharacterEllipsis };
    private readonly Border _liveDot = new() { Width = 6, Height = 6, CornerRadius = new CornerRadius(3), Background = new SolidColorBrush(Color.Parse("#30D158")), VerticalAlignment = VerticalAlignment.Center };
    private readonly TextBlock _heroNetLiq = new() { Text = "--", FontSize = 30, FontWeight = FontWeight.Bold };
    private readonly Border _heroPnlPill = new() { CornerRadius = new CornerRadius(12), Padding = new Thickness(10, 4), VerticalAlignment = VerticalAlignment.Center };
    private readonly TextBlock _heroPnlText = new() { Text = "--", FontSize = 12.5, FontWeight = FontWeight.SemiBold };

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
    private readonly TextBlock _footerSummary = new() { Text = "等待同步实盘明细…", FontSize = 11.5, Classes = { "muted" }, VerticalAlignment = VerticalAlignment.Center };
    private readonly TextBlock _footerTotals = new() { Text = "--", FontSize = 11.5, FontWeight = FontWeight.SemiBold, VerticalAlignment = VerticalAlignment.Center };

    // 右侧集中度与风控提示
    private readonly SkiaMetricBars _weightBars;
    private readonly TextBlock _weightTopHint = new() { Text = "--", FontSize = 11, Classes = { "muted" }, VerticalAlignment = VerticalAlignment.Center };
    private readonly TextBlock _acctMetaTxt = new() { Text = "加载账户风控明细…", FontSize = 11.5, LineHeight = 20, TextWrapping = TextWrapping.Wrap };
    private readonly StackPanel _alertsStack = new() { Spacing = 8 };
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
            Margin = new Thickness(14, 10, 14, 12),
        };

        // ─── 1. 顶部多券商自适应切换条（水平滚动安全 + 4K 官方品牌 Logo 胶囊 + 接入更多券商入口） ─
        var topBar = new Grid
        {
            ColumnDefinitions = new ColumnDefinitions("*,Auto"),
            Margin = new Thickness(0, 0, 0, 12),
        };

        var stripScroll = new ScrollViewer
        {
            HorizontalScrollBarVisibility = Avalonia.Controls.Primitives.ScrollBarVisibility.Auto,
            VerticalScrollBarVisibility = Avalonia.Controls.Primitives.ScrollBarVisibility.Disabled,
            Content = _venueStrip,
        };
        Grid.SetColumn(stripScroll, 0);
        topBar.Children.Add(stripScroll);

        var actSp = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8, Margin = new Thickness(12, 0, 0, 0), VerticalAlignment = VerticalAlignment.Center };
        var btnConnect = new Button { Content = "+ 接入券商", Classes = { "ghost" }, Padding = new Thickness(11, 6), FontSize = 11.5 };
        btnConnect.Click += (_, _) =>
        {
            MotionEngine.PlayTactileSpring(btnConnect);
            string targetSec = _activeVenueKey != AllVenuesKey && VenueBrandLogos.IsCryptoVenueId(_activeVenueKey)
                ? "crypto-exchange"
                : "tradfi-broker";
            _host.NavigateToSettingsSection(targetSec);
        };

        var btnRadarRefresh = new Button { Content = "刷新券商快照", Classes = { "ghost" }, Padding = new Thickness(11, 6), FontSize = 11.5 };
        btnRadarRefresh.Click += async (_, _) =>
        {
            if (!btnRadarRefresh.IsEnabled) return;
            MotionEngine.PlayTactileSpring(btnRadarRefresh);
            btnRadarRefresh.IsEnabled = false;
            btnRadarRefresh.Content = "拉取实盘中…";
            try
            {
                var targetVenues = _activeVenueKey == AllVenuesKey
                    ? _venues.Where(v => v.Configured).Select(v => v.Id).DefaultIfEmpty(_host.ActiveTradfiVenue).ToList()
                    : [_activeVenueKey];

                int okCnt = 0;
                double latestLiq = 0;
                string? lastErr = null;
                foreach (var vid in targetVenues)
                {
                    var postRes = await _host.Api.PostAsync("/api/refresh-radar", new { venue = vid, include_8k = false }, timeoutSec: 45);
                    if (postRes.Ok && postRes.Data.ValueKind == JsonValueKind.Object)
                    {
                        okCnt++;
                        var rr = postRes.Data.GetObj("risk_radar");
                        if (rr.ValueKind == JsonValueKind.Object)
                        {
                            var acc = rr.GetObj("account");
                            if (acc.ValueKind == JsonValueKind.Object)
                                latestLiq += acc.GetNum("liquidation_value_usd", 0);
                        }
                    }
                    else
                    {
                        lastErr = string.IsNullOrWhiteSpace(postRes.Error) ? "券商接口未响应或未授权" : postRes.Error;
                    }
                }

                await RefreshAsync(silent: false);
                if (okCnt > 0)
                {
                    string amt = _host.MaskAmount($"${latestLiq:N2}");
                    _host.Toast(targetVenues.Count == 1
                        ? $"{VenueBrandLogos.FindById(targetVenues[0]).NameEn} 实盘已更新 · 净资产 {amt}"
                        : $"已同步 {okCnt}/{targetVenues.Count} 个实盘通道 · 合计净资产 {amt}");
                }
                else
                {
                    _host.Toast($"刷新券商快照失败：{lastErr ?? "请检查券商授权或网络代理"}", "error");
                }
            }
            finally
            {
                btnRadarRefresh.Content = "刷新券商快照";
                btnRadarRefresh.IsEnabled = true;
            }
        };

        var btnSync = new Button { Content = "同步", Classes = { "primary" }, Padding = new Thickness(13, 6), FontSize = 11.5 };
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
        Grid.SetRow(topBar, 0);
        root.Children.Add(topBar);

        // ─── 2. 纯净 Apple Pro 资产主卡（零彩色顶线、严格列宽裁剪防溢出重叠） ───
        _heroCard = new Border
        {
            Classes = { "apple-hero" },
            Margin = new Thickness(0, 0, 0, 12),
            Padding = new Thickness(18, 15, 18, 15),
        };

        var heroBody = new Grid
        {
            ColumnDefinitions = new ColumnDefinitions("1.15*,18,1.85*"),
        };

        // Hero 左侧：4K 官方品牌 Logo + 平台身份 + 大号净清算价值 + 盈亏胶囊（Grid 约束列宽，永不溢出重叠）
        var heroLeft = new StackPanel { Spacing = 10, VerticalAlignment = VerticalAlignment.Center, ClipToBounds = true };
        var brandRow = new Grid
        {
            ColumnDefinitions = new ColumnDefinitions("Auto,*"),
        };
        _heroLogoHost.Margin = new Thickness(0, 0, 12, 0);
        Grid.SetColumn(_heroLogoHost, 0);
        brandRow.Children.Add(_heroLogoHost);

        var brandTextSp = new StackPanel { Spacing = 3, VerticalAlignment = VerticalAlignment.Center, ClipToBounds = true };
        var titleRow = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
        Grid.SetColumn(_heroTitle, 0);
        titleRow.Children.Add(_heroTitle);
        var roBadge = new Border
        {
            CornerRadius = new CornerRadius(10),
            Padding = new Thickness(8, 2),
            Margin = new Thickness(8, 0, 0, 0),
            Background = new SolidColorBrush(Color.Parse("#1A30D158")),
            VerticalAlignment = VerticalAlignment.Center,
            Child = new StackPanel
            {
                Orientation = Orientation.Horizontal,
                Spacing = 5,
                Children =
                {
                    _liveDot,
                    new TextBlock { Text = "只读快照", FontSize = 10.5, FontWeight = FontWeight.Medium, Foreground = new SolidColorBrush(Color.Parse("#30D158")) },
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

        var valRow = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 12, VerticalAlignment = VerticalAlignment.Center };
        valRow.Children.Add(_heroNetLiq);
        _heroPnlPill.Child = _heroPnlText;
        valRow.Children.Add(_heroPnlPill);
        heroLeft.Children.Add(valRow);

        Grid.SetColumn(heroLeft, 0);
        heroBody.Children.Add(heroLeft);

        // Hero 右侧：2×2 纯净次级指标格（无多余彩色圆点装饰）
        var metricGrid = new Grid
        {
            ColumnDefinitions = new ColumnDefinitions("*,10,*"),
            RowDefinitions = new RowDefinitions("Auto,10,Auto"),
            VerticalAlignment = VerticalAlignment.Center,
        };
        metricGrid.Children.Add(MakeMetricTile("持仓总市值 / 成本", _mMv, _mMvSub, 0, 0));
        metricGrid.Children.Add(MakeMetricTile("现金余额 / 购买力", _mCash, _mCashSub, 2, 0));
        metricGrid.Children.Add(MakeMetricTile("单票与前三集中度", _mConc, _mConcSub, 0, 2));
        metricGrid.Children.Add(MakeMetricTile("账户模式与风控纪律", _mDisc, _mDiscSub, 2, 2));
        Grid.SetColumn(metricGrid, 2);
        heroBody.Children.Add(metricGrid);

        _heroCard.Child = heroBody;
        Grid.SetRow(_heroCard, 1);
        root.Children.Add(_heroCard);

        // 状态指示点保持静态实心（已移除永久呼吸动画，避免整窗 DWM 持续重合成）
        _liveDot.Opacity = 1.0;

        // ─── 3. 主体双栏：左实盘持仓明细表 (66%) | 右仓位集中度与风控提示 (34%) ─
        _contentBody = new Grid { ColumnDefinitions = new ColumnDefinitions("2.05*,12,1*") };

        _leftCard = new Border { Classes = { "bento-pane" }, Padding = new Thickness(14, 12) };
        var leftGrid = new Grid { RowDefinitions = new RowDefinitions("Auto,*,Auto") };

        // 左卡头部：标题 + 全部/盈利/亏损 Apple 分段 + 搜索过滤
        var posHdr = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto,Auto"), Margin = new Thickness(0, 0, 0, 10) };
        posHdr.Children.Add(new TextBlock
        {
            Text = "实盘持仓明细",
            FontSize = 13.5,
            FontWeight = FontWeight.SemiBold,
            VerticalAlignment = VerticalAlignment.Center,
        });

        var fltTrack = new Border { Classes = { "apple-seg-track" }, Margin = new Thickness(0, 0, 8, 0), VerticalAlignment = VerticalAlignment.Center };
        var fltSp = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 2 };
        _fltAll = MakeFilterBtn("全部", "all", true);
        _fltGain = MakeFilterBtn("盈利", "gain", false);
        _fltLoss = MakeFilterBtn("亏损", "loss", false);
        fltSp.Children.Add(_fltAll);
        fltSp.Children.Add(_fltGain);
        fltSp.Children.Add(_fltLoss);
        fltTrack.Child = fltSp;
        Grid.SetColumn(fltTrack, 1);
        posHdr.Children.Add(fltTrack);

        _searchBox = new TextBox
        {
            Width = 148,
            Height = 28,
            MinHeight = 28,
            FontSize = 11.5,
            Watermark = "过滤标的/平台…",
            Padding = new Thickness(9, 4),
            VerticalAlignment = VerticalAlignment.Center,
        };
        _searchBox.TextChanged += (_, _) =>
        {
            _searchQuery = (_searchBox.Text ?? string.Empty).Trim();
            RenderFilteredGrid();
        };
        Grid.SetColumn(_searchBox, 2);
        posHdr.Children.Add(_searchBox);

        Grid.SetRow(posHdr, 0);
        leftGrid.Children.Add(posHdr);

        _posGrid = new SkiaMarketGrid { EmptyText = "当前通道暂无实盘持仓（点击右上角「+ 接入券商」配置任意美股券商或加密交易所，或点击「刷新券商快照」）" };
        ConfigureGridColumns(showVenueColumn: false);
        _posGrid.RowDoubleClicked += obj =>
        {
            if (obj is LivePosRow r) OpenRowInTerminal(r);
        };
        _posGrid.AddHandler(InputElement.PointerPressedEvent, (_, e) =>
        {
            if (e.GetCurrentPoint(_posGrid).Properties.IsRightButtonPressed && _posGrid.SelectedData is LivePosRow r)
            {
                ShowPositionContextMenu(r);
                e.Handled = true;
            }
        }, Avalonia.Interactivity.RoutingStrategies.Tunnel);
        Grid.SetRow(_posGrid, 1);
        leftGrid.Children.Add(_posGrid);

        // 左卡底部汇总条（彻底消灭表格下方空洞，清晰总结成本/市值/盈亏）
        var footerBar = new Border
        {
            Margin = new Thickness(0, 8, 0, 0),
            Padding = new Thickness(12, 8),
            CornerRadius = new CornerRadius(8),
            BorderThickness = new Thickness(1),
            [!Border.BackgroundProperty] = UiFactory.DynRes("SurfaceSubtleBrush"),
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

        // 右栏：上仓位集中度分布 (44%) | 下风控状态与完整不裁切提醒列表 (56%)
        var rightCol = new Grid { RowDefinitions = new RowDefinitions("0.92*,12,1.18*") };

        _chartCard = new Border { Classes = { "bento-pane" }, Padding = new Thickness(14, 12) };
        var cg = new Grid { RowDefinitions = new RowDefinitions("Auto,*") };
        var chHdr = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), Margin = new Thickness(0, 0, 0, 8) };
        chHdr.Children.Add(new TextBlock { Text = "单标的仓位占比 (%)", FontSize = 13, FontWeight = FontWeight.SemiBold, VerticalAlignment = VerticalAlignment.Center });
        Grid.SetColumn(_weightTopHint, 1);
        chHdr.Children.Add(_weightTopHint);
        Grid.SetRow(chHdr, 0);
        cg.Children.Add(chHdr);

        _weightBars = new SkiaMetricBars { Bidirectional = false, EmptyText = "暂无实盘持仓分布" };
        Grid.SetRow(_weightBars, 1);
        cg.Children.Add(_weightBars);
        _chartCard.Child = cg;
        Grid.SetRow(_chartCard, 0);
        rightCol.Children.Add(_chartCard);

        _alertCard = new Border { Classes = { "bento-pane" }, Padding = new Thickness(14, 12, 0, 12) };
        var ag = new Grid { RowDefinitions = new RowDefinitions("Auto,*") };
        ag.Children.Add(new TextBlock { Text = "账户风控体检与预警", FontSize = 13, FontWeight = FontWeight.SemiBold, Margin = new Thickness(0, 0, 14, 8) });
        var alertScroll = new ScrollViewer
        {
            VerticalScrollBarVisibility = Avalonia.Controls.Primitives.ScrollBarVisibility.Auto,
            HorizontalScrollBarVisibility = Avalonia.Controls.Primitives.ScrollBarVisibility.Disabled,
            Padding = new Thickness(0),
            Content = new StackPanel
            {
                Spacing = 10,
                Margin = new Thickness(0, 0, 14, 12),
                Children = { _acctMetaTxt, _alertsStack },
            },
        };
        Grid.SetRow(alertScroll, 1);
        ag.Children.Add(alertScroll);
        _alertCard.Child = ag;
        Grid.SetRow(_alertCard, 2);
        rightCol.Children.Add(_alertCard);

        Grid.SetColumn(rightCol, 2);
        _contentBody.Children.Add(rightCol);
        Grid.SetRow(_contentBody, 2);
        root.Children.Add(_contentBody);

        Content = root;

        // 先用当前已激活主券商渲染骨架胶囊，随后由 /api/settings 动态接管所有已配置通道
        RebuildVenueStrip(
        [
            new DiscoveredVenue(_host.ActiveTradfiVenue, "tradfi", true, true, VenueBrandLogos.FindById(_host.ActiveTradfiVenue)),
            new DiscoveredVenue(_host.ActiveCryptoVenue, "crypto", true, true, VenueBrandLogos.FindById(_host.ActiveCryptoVenue)),
        ], preserveSelection: false);
    }

    private Button MakeFilterBtn(string text, string mode, bool active)
    {
        var btn = new Button
        {
            Content = text,
            Classes = { active ? "apple-seg-active" : "apple-seg" },
            Padding = new Thickness(9, 3),
            FontSize = 11,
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
        if (showVenueColumn)
        {
            _posGrid.SetColumns(
                new MarketGridColumn("代码", 0, 0.10f, GridColKind.Symbol),
                new MarketGridColumn("通道", 0, 0.11f, GridColKind.Badge),
                new MarketGridColumn("持仓数量", 0, 0.11f, GridColKind.Numeric),
                new MarketGridColumn("持仓均价", 0, 0.11f, GridColKind.Numeric),
                new MarketGridColumn("最新市价", 0, 0.11f, GridColKind.Numeric),
                new MarketGridColumn("持仓市值", 0, 0.14f, GridColKind.Numeric),
                new MarketGridColumn("未实现盈亏", 0, 0.21f, GridColKind.Pnl),
                new MarketGridColumn("占比", 0, 0.11f, GridColKind.Numeric));
        }
        else
        {
            _posGrid.SetColumns(
                new MarketGridColumn("代码", 0, 0.11f, GridColKind.Symbol),
                new MarketGridColumn("类型", 0, 0.09f, GridColKind.Badge),
                new MarketGridColumn("持仓数量", 0, 0.12f, GridColKind.Numeric),
                new MarketGridColumn("持仓均价", 0, 0.12f, GridColKind.Numeric),
                new MarketGridColumn("最新市价", 0, 0.12f, GridColKind.Numeric),
                new MarketGridColumn("持仓市值", 0, 0.14f, GridColKind.Numeric),
                new MarketGridColumn("未实现盈亏", 0, 0.19f, GridColKind.Pnl),
                new MarketGridColumn("占比", 0, 0.11f, GridColKind.Numeric));
        }
    }

    private void RebuildVenueStrip(List<DiscoveredVenue> discovered, bool preserveSelection)
    {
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
    }

    private Button BuildAggregatePill(List<DiscoveredVenue> venues)
    {
        var logoOverlap = new StackPanel { Orientation = Orientation.Horizontal, Spacing = -6, VerticalAlignment = VerticalAlignment.Center };
        foreach (var v in venues.Take(3))
        {
            logoOverlap.Children.Add(VenueBrandLogos.CreateBadge(v.Meta, 20));
        }

        var content = new StackPanel
        {
            Orientation = Orientation.Horizontal,
            Spacing = 8,
            VerticalAlignment = VerticalAlignment.Center,
            Children =
            {
                logoOverlap,
                new TextBlock { Text = $"全部账户 ({venues.Count})", FontSize = 12, FontWeight = FontWeight.Medium, VerticalAlignment = VerticalAlignment.Center },
            },
        };

        var btn = new Button { Content = content, Classes = { "venue-pill" } };
        btn.Click += (_, _) => SwitchVenue(AllVenuesKey);
        return btn;
    }

    private Button BuildVenuePill(DiscoveredVenue v)
    {
        var dot = new Border
        {
            Width = 6,
            Height = 6,
            CornerRadius = new CornerRadius(3),
            Background = new SolidColorBrush(Color.Parse(v.Configured ? "#30D158" : "#64748B")),
            VerticalAlignment = VerticalAlignment.Center,
        };

        var labelSp = new StackPanel { Spacing = 0, VerticalAlignment = VerticalAlignment.Center };
        labelSp.Children.Add(new TextBlock
        {
            Text = v.Meta.NameEn,
            FontSize = 12,
            FontWeight = FontWeight.Medium,
            VerticalAlignment = VerticalAlignment.Center,
        });

        var content = new StackPanel
        {
            Orientation = Orientation.Horizontal,
            Spacing = 7,
            VerticalAlignment = VerticalAlignment.Center,
            Children =
            {
                VenueBrandLogos.CreateBadge(v.Meta, 22),
                labelSp,
                dot,
            },
        };

        var btn = new Button { Content = content, Classes = { "venue-pill" } };
        string captured = v.Id;
        btn.Click += (_, _) => SwitchVenue(captured);
        return btn;
    }

    private void UpdateVenuePillStyles()
    {
        foreach (var (key, btn) in _venueButtons)
        {
            bool active = string.Equals(key, _activeVenueKey, StringComparison.OrdinalIgnoreCase);
            UiFactory.SetExclusiveClass(btn, "venue-pill-active", "venue-pill", active);
        }
    }

    private void SwitchVenue(string targetKey)
    {
        if (string.Equals(_activeVenueKey, targetKey, StringComparison.OrdinalIgnoreCase)) return;

        int oldIdx = GetVenueTabIndex(_activeVenueKey);
        int newIdx = GetVenueTabIndex(targetKey);
        double dir = newIdx >= oldIdx ? 16.0 : -16.0;

        _activeVenueKey = targetKey;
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
        if (_loading) return;
        _loading = true;
        try
        {
            // 1. 动态探测当前用户的全部已配置券商与交易所（绝不硬编码任何个人通道）
            var discovered = await DiscoverUserVenuesAsync(forceNetwork: !silent);
            await Dispatcher.UIThread.InvokeAsync(() =>
            {
                bool changed = discovered.Count != _venues.Count
                    || !discovered.Select(x => (x.Id, x.Configured)).SequenceEqual(_venues.Select(x => (x.Id, x.Configured)));
                if (changed) RebuildVenueStrip(discovered, preserveSelection: true);

                if (!_hasPlayedInitialEntrance)
                {
                    _hasPlayedInitialEntrance = true;
                    MotionEngine.PlayStaggeredEntrance([_heroCard, _leftCard, _chartCard, _alertCard], stepDelayMs: 38);
                }
            });

            // 2. 并行拉取当前所需通道的真实只读实盘快照
            await FetchSnapshotsForActiveAsync(forceNetwork: !silent);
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
                string primaryVenue = cfg.ValueKind == JsonValueKind.Object ? cfg.GetStr("venue").ToLowerInvariant() : string.Empty;
                string primaryCrypto = cfg.ValueKind == JsonValueKind.Object ? cfg.GetStr("crypto_venue").ToLowerInvariant() : string.Empty;

                if (!string.IsNullOrWhiteSpace(primaryVenue) && !VenueBrandLogos.IsCryptoVenueId(primaryVenue))
                    _host.ActiveTradfiVenue = primaryVenue;
                if (!string.IsNullOrWhiteSpace(primaryCrypto))
                    _host.ActiveCryptoVenue = primaryCrypto;
                else if (VenueBrandLogos.IsCryptoVenueId(primaryVenue))
                    _host.ActiveCryptoVenue = primaryVenue;

                var presets = res.Data.GetObj("venue_presets");
                if (presets.ValueKind == JsonValueKind.Object)
                {
                    foreach (var prop in presets.EnumerateObject())
                    {
                        string vid = prop.Name.Trim().ToLowerInvariant();
                        var item = prop.Value;
                        if (item.ValueKind != JsonValueKind.Object) continue;

                        string track = item.GetStr("market_track").ToLowerInvariant();
                        string domain = track.Contains("crypto") || VenueBrandLogos.IsCryptoVenueId(vid) ? "crypto" : "tradfi";
                        bool configured = item.GetBool("credentials_configured", false);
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

                        bool isPrimary = string.Equals(vid, _host.ActiveTradfiVenue, StringComparison.OrdinalIgnoreCase)
                            || string.Equals(vid, _host.ActiveCryptoVenue, StringComparison.OrdinalIgnoreCase);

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

        // 兜底：若刚启动尚未配置任何实盘凭证，仍优雅显示当前默认激活的美股与加密通道（并标明可随时在设置中切换 14 家平台）
        if (result.Count == 0)
        {
            result.Add(new DiscoveredVenue(_host.ActiveTradfiVenue, "tradfi", false, true, VenueBrandLogos.FindById(_host.ActiveTradfiVenue)));
            result.Add(new DiscoveredVenue(_host.ActiveCryptoVenue, "crypto", false, true, VenueBrandLogos.FindById(_host.ActiveCryptoVenue)));
        }

        // 排序：已配置优先 → 美股主通道 → 加密主通道 → 其余按字母
        return result
            .OrderByDescending(v => v.Configured)
            .ThenByDescending(v => v.IsPrimary)
            .ThenBy(v => v.Domain == "tradfi" ? 0 : 1)
            .ThenBy(v => v.Id, StringComparer.OrdinalIgnoreCase)
            .ToList();
    }

    private async Task FetchSnapshotsForActiveAsync(bool forceNetwork)
    {
        var targets = _activeVenueKey == AllVenuesKey
            ? _venues.ToList()
            : _venues.Where(v => string.Equals(v.Id, _activeVenueKey, StringComparison.OrdinalIgnoreCase)).ToList();

        if (targets.Count == 0) return;

        var tasks = targets.Select(v => FetchOneVenueAsync(v, forceNetwork)).ToArray();
        var snaps = await Task.WhenAll(tasks);

        foreach (var s in snaps)
        {
            if (s != null) _snapshots[s.VenueId] = s;
        }

        Dispatcher.UIThread.Post(RenderActiveSelection);
    }

    private async Task<VenueSnapshot?> FetchOneVenueAsync(DiscoveredVenue venue, bool forceNetwork)
    {
        try
        {
            var res = await _host.Api.GetSwrAsync(
                $"/api/status?venue={Uri.EscapeDataString(venue.Id)}",
                TimeSpan.FromSeconds(6),
                forceNetwork: forceNetwork,
                suppressAuthEvent: true,
                timeoutSec: 12);
            if (!res.Ok) return null;

            var radar = res.Data.GetObj("risk_radar");
            var acct = radar.ValueKind == JsonValueKind.Object ? radar.GetObj("account") : default;
            string venueLabel = radar.GetStrOr("venue_label", $"{venue.Meta.NameCn} ({venue.Meta.NameEn})");
            string genUtc = radar.GetStr("generated_utc");

            double netLiq = acct.ValueKind == JsonValueKind.Object ? acct.GetNum("liquidation_value_usd", 0) : 0;
            double totMv = acct.ValueKind == JsonValueKind.Object ? acct.GetNum("total_market_value_usd", 0) : 0;
            double totCost = acct.ValueKind == JsonValueKind.Object ? acct.GetNum("total_cost_basis_usd", 0) : 0;
            double openPnl = acct.ValueKind == JsonValueKind.Object ? acct.GetNum("total_open_pnl_usd", 0) : 0;
            double openPnlPct = acct.ValueKind == JsonValueKind.Object ? acct.GetNum("total_open_pnl_pct", 0) : 0;
            double cashBal = acct.ValueKind == JsonValueKind.Object ? acct.GetNum("cash_balance_usd", 0) : 0;
            double marginBp = acct.ValueKind == JsonValueKind.Object ? acct.GetNum("buying_power_margin_usd", 0) : 0;
            double marginBal = acct.ValueKind == JsonValueKind.Object ? acct.GetNum("margin_balance_usd", 0) : 0;
            double top1 = acct.ValueKind == JsonValueKind.Object ? acct.GetNum("top1_weight_pct", 0) : 0;
            double top3 = acct.ValueKind == JsonValueKind.Object ? acct.GetNum("top3_weight_pct", 0) : 0;
            int roundTrips = acct.ValueKind == JsonValueKind.Object ? (int)acct.GetNum("round_trips", 0) : 0;
            bool pdtRestr = acct.ValueKind == JsonValueKind.Object && acct.GetBool("pdt_restricted", false);
            string acctType = acct.ValueKind == JsonValueKind.Object ? acct.GetStrOr("account_type", venue.Domain == "crypto" ? "UNIFIED" : "MARGIN") : "--";

            var rows = new List<LivePosRow>();
            if (radar.ValueKind == JsonValueKind.Object)
            {
                foreach (var p in radar.GetArr("positions"))
                {
                    string sym = p.GetStr("symbol", "ticker");
                    if (string.IsNullOrWhiteSpace(sym)) continue;
                    double qty = p.GetNum("quantity", p.GetNum("qty", 0));
                    double avg = p.GetNum("avg_price", p.GetNum("entry_price", 0));
                    double last = p.GetNum("last_price", p.GetNum("mark_price", avg));
                    double mv = p.GetNum("market_value_usd", qty * last);
                    double cost = p.GetNum("cost_basis_usd", qty * avg);
                    double pnl = p.GetNum("open_pnl_usd", p.GetNum("unrealized_pnl", mv - cost));
                    double pnlPct = p.GetNum("open_pnl_pct", cost > 0 ? pnl / cost * 100.0 : 0);
                    double wt = p.GetNum("weight_pct", netLiq > 0 ? Math.Abs(mv) / netLiq * 100.0 : 0);
                    rows.Add(new LivePosRow(
                        venue.Id,
                        venue.Meta.NameEn,
                        venue.Domain,
                        sym.ToUpperInvariant(),
                        p.GetStrOr("asset_type", venue.Domain == "crypto" ? "PERP" : "EQUITY"),
                        qty, avg, last, mv, cost, pnl, pnlPct, wt));
                }
            }
            rows = rows.OrderByDescending(r => Math.Abs(r.MarketVal)).ToList();

            var alerts = new List<(string Level, string Title, string Detail)>();
            if (radar.ValueKind == JsonValueKind.Object)
            {
                foreach (var a in radar.GetArr("alerts"))
                {
                    alerts.Add((a.GetStrOr("level", "info"), a.GetStrOr("title", a.GetStr("code")), a.GetStr("message", "detail")));
                }
            }

            return new VenueSnapshot(
                venue.Id, venue.Domain, venueLabel, genUtc, acctType,
                netLiq, totMv, totCost, openPnl, openPnlPct,
                cashBal, marginBp, marginBal, top1, top3, roundTrips, pdtRestr,
                rows, alerts);
        }
        catch
        {
            return null;
        }
    }

    private void RenderActiveSelection()
    {
        bool isAll = _activeVenueKey == AllVenuesKey;
        ConfigureGridColumns(showVenueColumn: isAll);

        if (isAll)
        {
            var list = _venues.Select(v => _snapshots.TryGetValue(v.Id, out var s) ? s : null).Where(s => s != null).Cast<VenueSnapshot>().ToList();
            double netLiq = list.Sum(s => s.NetLiq);
            double totMv = list.Sum(s => s.TotalMarketValue);
            double totCost = list.Sum(s => s.TotalCostBasis);
            double openPnl = list.Sum(s => s.OpenPnl);
            double openPnlPct = totCost > 0 ? openPnl / totCost * 100.0 : 0;
            double cash = list.Sum(s => s.CashBalance);
            double bp = list.Sum(s => s.BuyingPower);
            double margin = list.Sum(s => s.MarginBalance);

            var mergedRows = list.SelectMany(s => s.Positions)
                .Select(r => r with { WeightPct = netLiq > 0 ? Math.Abs(r.MarketVal) / netLiq * 100.0 : r.WeightPct })
                .OrderByDescending(r => Math.Abs(r.MarketVal))
                .ToList();

            double top1 = mergedRows.Count > 0 ? mergedRows[0].WeightPct : 0;
            double top3 = mergedRows.Take(3).Sum(r => r.WeightPct);
            var alerts = list.SelectMany(s => s.Alerts.Select(a => (a.Level, $"[{VenueBrandLogos.FindById(s.VenueId).NameEn}] {a.Title}", a.Detail))).ToList();

            // 聚合 Logo 群（清爽并排零互相遮挡）
            var stack = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 4, VerticalAlignment = VerticalAlignment.Center };
            foreach (var v in _venues.Take(4))
                stack.Children.Add(VenueBrandLogos.CreateBadge(v.Meta, 26));
            _heroLogoHost.Content = stack;
            _heroTitle.Text = $"全平台实盘资产（{_venues.Count} 通道）";
            string subFull = string.Join(" · ", _venues.Select(v => v.Meta.NameEn)) + $" · 合计 {mergedRows.Count} 笔持仓";
            _heroSub.Text = subFull;
            ToolTip.SetTip(_heroSub, subFull);

            ApplyHeroNumbers(netLiq, totMv, totCost, openPnl, openPnlPct, cash, bp, margin, top1, top3,
                $"聚合 {_venues.Count} 账户", $"共 {alerts.Count} 条活跃风控提醒");
            _currentRows = mergedRows;
            RenderFilteredGrid();
            RenderRightSide(mergedRows, alerts,
                $"聚合通道：{string.Join(" / ", _venues.Select(v => v.Meta.NameEn))}\n" +
                $"有效持仓数：{mergedRows.Count} 笔 · 跨账户 Top1 {top1:F1}% · Top3 {top3:F1}%");
            return;
        }

        var activeMeta = _venues.FirstOrDefault(v => string.Equals(v.Id, _activeVenueKey, StringComparison.OrdinalIgnoreCase))?.Meta
            ?? VenueBrandLogos.FindById(_activeVenueKey);

        _heroLogoHost.Content = VenueBrandLogos.CreateBadge(activeMeta, 40);
        _heroTitle.Text = $"{activeMeta.NameCn} · {activeMeta.NameEn}";

        if (!_snapshots.TryGetValue(_activeVenueKey, out var snap))
        {
            _heroSub.Text = $"{activeMeta.Tagline} · 正在拉取实盘只读快照…";
            ToolTip.SetTip(_heroSub, _heroSub.Text);
            _currentRows = [];
            RenderFilteredGrid();
            return;
        }

        string tsHint = string.IsNullOrWhiteSpace(snap.GeneratedUtc) ? "实时同步" : $"快照 {snap.GeneratedUtc}";
        _heroSub.Text = $"{activeMeta.Tagline} · {snap.Positions.Count} 笔持仓 · {tsHint}";
        ToolTip.SetTip(_heroSub, _heroSub.Text);

        ApplyHeroNumbers(
            snap.NetLiq, snap.TotalMarketValue, snap.TotalCostBasis,
            snap.OpenPnl, snap.OpenPnlPct, snap.CashBalance, snap.BuyingPower, snap.MarginBalance,
            snap.Top1Weight, snap.Top3Weight,
            snap.AccountType,
            snap.Domain == "crypto"
                ? $"7×24 实时通道 · {snap.Alerts.Count} 条提醒"
                : $"PDT 冲销 {snap.RoundTrips} 次{(snap.PdtRestricted ? " (受限)" : " · 正常")}");

        _currentRows = snap.Positions;
        RenderFilteredGrid();
        RenderRightSide(snap.Positions, snap.Alerts,
            $"券商渠道：{snap.VenueLabel} ({snap.AccountType})\n" +
            $"有效持仓数：{snap.Positions.Count} 只 · Top1 占比 {snap.Top1Weight:F1}% · Top3 占比 {snap.Top3Weight:F1}%\n" +
            (snap.Domain == "crypto"
                ? $"保证金模式：{snap.AccountType} · 全天候风控雷达守护"
                : $"PDT 当日冲销：{snap.RoundTrips} 次{(snap.PdtRestricted ? " · 已触发 PDT 限制" : " · 未受限")}"));
    }

    private void ApplyHeroNumbers(
        double netLiq, double totMv, double totCost,
        double openPnl, double openPnlPct,
        double cash, double bp, double margin,
        double top1, double top3,
        string discMain, string discSub)
    {
        if (_host.PrivacyMasked)
        {
            _heroNetLiq.Text = "••••••";
        }
        else
        {
            MotionEngine.AnimateNumericValue(_heroNetLiq, netLiq, v => $"${v:N2}");
        }

        bool gain = openPnl >= 0;
        string sign = gain ? "+" : "-";
        _heroPnlPill.Background = new SolidColorBrush(Color.Parse(gain ? "#2230D158" : "#24FF453A"));
        _heroPnlText.Foreground = UiFactory.ResBrush(gain ? "GainBrush" : "LossBrush", gain ? "#30D158" : "#FF453A");
        _heroPnlText.Text = _host.MaskAmount($"{sign}${Math.Abs(openPnl):N2}") + $" ({(openPnlPct >= 0 ? "+" : "")}{openPnlPct:F2}%)";

        _mMv.Text = _host.MaskAmount($"${totMv:N2}");
        _mMvSub.Text = $"建仓成本 {_host.MaskAmount($"${totCost:N2}")}";

        _mCash.Text = _host.MaskAmount($"${cash:N2}");
        _mCashSub.Text = $"购买力 {_host.MaskAmount($"${bp:N2}")} · 融资 {_host.MaskAmount($"${margin:N2}")}";

        _mConc.Text = $"Top1 {top1:F1}%";
        _mConc.Foreground = top1 >= 45
            ? UiFactory.ResBrush("LossBrush", "#FF453A")
            : (top1 >= 28 ? UiFactory.ResBrush("WarnBrush", "#FF9F0A") : UiFactory.ResBrush("TextPrimaryBrush", "#F5F7FA"));
        _mConcSub.Text = $"前三合计 {top3:F1}%";

        _mDisc.Text = discMain;
        _mDiscSub.Text = discSub;
    }

    private void RenderFilteredGrid()
    {
        bool isAll = _activeVenueKey == AllVenuesKey;
        IEnumerable<LivePosRow> query = _currentRows;
        if (_filterMode == "gain") query = query.Where(r => r.OpenPnl >= 0);
        else if (_filterMode == "loss") query = query.Where(r => r.OpenPnl < 0);

        if (!string.IsNullOrWhiteSpace(_searchQuery))
        {
            query = query.Where(r =>
                r.Symbol.Contains(_searchQuery, StringComparison.OrdinalIgnoreCase)
                || r.VenueShort.Contains(_searchQuery, StringComparison.OrdinalIgnoreCase)
                || r.AssetType.Contains(_searchQuery, StringComparison.OrdinalIgnoreCase));
        }

        var filtered = query.ToList();
        _posGrid.SetRows(filtered, r =>
        [
            r.Symbol,
            isAll ? r.VenueShort : r.AssetType,
            r.Qty.ToString("0.####"),
            r.AvgPx > 0 ? r.AvgPx.ToString("N2") : "--",
            r.LastPx > 0 ? r.LastPx.ToString("N2") : "--",
            _host.MaskAmount($"${r.MarketVal:N2}"),
            _host.MaskAmount($"{(r.OpenPnl >= 0 ? "+" : "-")}${Math.Abs(r.OpenPnl):N2} ({(r.OpenPnlPct >= 0 ? "+" : "")}{r.OpenPnlPct:F1}%)"),
            $"{r.WeightPct:F1}%",
        ], r => (Math.Clamp(r.WeightPct * 1.25, 4, 100), r.OpenPnl >= 0 ? 1 : -1));

        int gainCnt = filtered.Count(r => r.OpenPnl >= 0);
        int lossCnt = filtered.Count - gainCnt;
        double sumCost = filtered.Sum(r => r.CostBasis);
        double sumMv = filtered.Sum(r => r.MarketVal);
        double sumPnl = filtered.Sum(r => r.OpenPnl);

        _footerSummary.Text = $"当前显示 {filtered.Count} / {_currentRows.Count} 笔 · 盈利 {gainCnt} · 亏损 {lossCnt} · 双击直连市场终端，右键更多操作";
        _footerTotals.Text = $"成本 {_host.MaskAmount($"${sumCost:N2}")}  ·  市值 {_host.MaskAmount($"${sumMv:N2}")}  ·  浮盈亏 {_host.MaskAmount($"{(sumPnl >= 0 ? "+" : "-")}${Math.Abs(sumPnl):N2}")}";
        _footerTotals.Foreground = UiFactory.ResBrush(sumPnl >= 0 ? "GainBrush" : "LossBrush", sumPnl >= 0 ? "#30D158" : "#FF453A");
    }

    private void RenderRightSide(List<LivePosRow> rows, List<(string Level, string Title, string Detail)> alerts, string metaText)
    {
        _weightTopHint.Text = rows.Count > 0 ? $"第一大仓 {rows[0].Symbol} ({rows[0].WeightPct:F1}%)" : "无持仓";
        _weightBars.SetItems(rows.Take(8).Select(r => new MetricBarItem(
            r.Symbol,
            r.WeightPct,
            $"{r.WeightPct:F1}%",
            Accent: r.WeightPct >= 45 ? Color.Parse("#FF453A") : (r.WeightPct >= 25 ? Color.Parse("#FF9F0A") : Color.Parse("#0A84FF")))));

        _acctMetaTxt.Text = metaText;
        _alertsStack.Children.Clear();

        if (alerts.Count == 0)
        {
            _alertsStack.Children.Add(new Border
            {
                CornerRadius = new CornerRadius(9),
                Padding = new Thickness(12, 10),
                Background = new SolidColorBrush(Color.Parse("#1830D158")),
                BorderThickness = new Thickness(1),
                BorderBrush = new SolidColorBrush(Color.Parse("#3630D158")),
                Child = new TextBlock
                {
                    Text = "当前实盘风控雷达状态健康，无集中度或保证金高危预警。",
                    FontSize = 11.5,
                    Foreground = new SolidColorBrush(Color.Parse("#30D158")),
                    TextWrapping = TextWrapping.Wrap,
                },
            });
            return;
        }

        foreach (var (lvl, title, detail) in alerts.Take(8))
        {
            bool severe = lvl.ToLowerInvariant() is "critical" or "high" or "error";
            string hex = severe ? "#FF453A" : "#FF9F0A";
            _alertsStack.Children.Add(new Border
            {
                CornerRadius = new CornerRadius(9),
                Padding = new Thickness(11, 9),
                Background = new SolidColorBrush(Color.Parse(severe ? "#1CFF453A" : "#1AFF9F0A")),
                BorderThickness = new Thickness(1),
                BorderBrush = new SolidColorBrush(Color.Parse(hex)) { Opacity = 0.38 },
                Child = new StackPanel
                {
                    Spacing = 4,
                    Children =
                    {
                        new TextBlock
                        {
                            Text = title,
                            FontSize = 11.5,
                            FontWeight = FontWeight.SemiBold,
                            Foreground = new SolidColorBrush(Color.Parse(hex)),
                            TextWrapping = TextWrapping.Wrap,
                        },
                        new TextBlock
                        {
                            Text = detail,
                            FontSize = 11,
                            LineHeight = 16.5,
                            Classes = { "muted" },
                            TextWrapping = TextWrapping.Wrap,
                        },
                    },
                },
            });
        }
    }

    private void OpenRowInTerminal(LivePosRow r)
    {
        _host.LinkBroker.PublishSymbol(LinkGroup.Blue, r.Market, r.Symbol, "live_positions");
        _host.Navigate("terminal");
    }

    private void ShowPositionContextMenu(LivePosRow r)
    {
        var items = new List<ActionMenuItem>
        {
            new($"在市场终端查看 {r.Symbol} K 线与盘口", () => OpenRowInTerminal(r)),
            new($"在完整下单票打开 ({r.Symbol})", () => _host.OpenSymbolInTrade(r.Market, r.Symbol)),
            new("", null, IsSeparator: true),
            new($"加入全局自选 ({r.Symbol})", () =>
            {
                WatchlistService.AddOrPin(r.Market, r.Symbol, pin: false);
                _host.Toast($"已将 {r.Symbol} 加入自选监控");
            }),
            new($"让 AI 指挥官诊断 {r.Symbol} 实盘仓位风险", () =>
            {
                if (_host.OwnerWindow is MainWindow mw)
                {
                    mw.OpenCopilotWithPrompt($"请结合我当前在 {r.VenueShort} 的 {r.Symbol} 实盘持仓（数量 {r.Qty:0.####}，成本 {r.AvgPx:N2}，现价 {r.LastPx:N2}，仓位占比 {r.WeightPct:F1}%，浮盈亏 {r.OpenPnlPct:F1}%），给出集中度风险评估与对冲建议。");
                }
            }),
        };
        UiFactory.ShowActionFlyout(_posGrid, items, PlacementMode.BottomEdgeAlignedRight, showAtPointer: true);
    }

    private static TextBlock MakeMetricMain() => new() { Text = "--", FontSize = 15, FontWeight = FontWeight.SemiBold };
    private static TextBlock MakeMetricSub() => new() { Text = "同步中…", FontSize = 11, Classes = { "muted" }, TextTrimming = TextTrimming.CharacterEllipsis };

    private static Border MakeMetricTile(string label, TextBlock main, TextBlock sub, int col, int row)
    {
        var b = new Border
        {
            Classes = { "apple-tile" },
            Padding = new Thickness(12, 9),
            Child = new StackPanel
            {
                Spacing = 3,
                Children =
                {
                    new TextBlock { Text = label, FontSize = 11, Classes = { "muted" }, TextTrimming = TextTrimming.CharacterEllipsis },
                    main,
                    sub,
                },
            },
        };
        Grid.SetColumn(b, col);
        Grid.SetRow(b, row);
        return b;
    }

    private static T SetCol<T>(T ctrl, int col) where T : Control
    {
        Grid.SetColumn(ctrl, col);
        return ctrl;
    }
}
