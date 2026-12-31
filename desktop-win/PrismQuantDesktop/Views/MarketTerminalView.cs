using System.Text.Json;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Controls.Primitives;
using Avalonia.Controls.Templates;
using Avalonia.Input;
using Avalonia.Layout;
using Avalonia.Media;
using Avalonia.Threading;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Services;
using PrismQuantDesktop.Views.Trade;

namespace PrismQuantDesktop.Views;

/// <summary>
/// 视角 1 · Market Terminal（对标 FlowSurface + TradingView Desktop + OpenBB Workspace）：
/// - 基于纯原生二叉树 TilingWorkspaceHost 的可分屏/最大化/持久化多面板市场终端
/// - 4 色标组 (WorkspaceLinkBroker) 毫秒级跨面板/跨窗口标的与周期联动
/// - 内置 6 大真实高频原生模块：K线图 / 自选监控 / L1-L2 盘口 / OPRA 期权链 / 逐笔 Tape / 板块热力扫描
/// - 全面接入 DesktopCacheService SWR 两级缓存，切换预设与标的 0ms 秒开
/// </summary>
public sealed class MarketTerminalView : UserControl, IWorkstationView, IDisposable
{
    private static readonly (string Key, string Label)[] ModuleCatalog =
    [
        ("kline", "K 线图表"),
        ("watchlist", "自选监控"),
        ("orderbook", "L1/L2 盘口"),
        ("options", "OPRA 期权链"),
        ("tape", "成交记录"),
        ("heatmap", "板块热力"),
    ];

    private static readonly (string Id, string Label)[] Presets =
    [
        ("us_options_desk", "美股与期权"),
        ("crypto_microstructure", "加密订单流"),
        ("multi_timeframe", "多周期联动"),
        ("sector_scanner", "板块热力"),
    ];

    private readonly WorkstationHost _host;
    private readonly TilingWorkspaceHost _tiling;
    private readonly WorkspaceTabs _presetTabs;
    private readonly MarketChannelPicker _feedPicker;
    private readonly TextBox _quickSymBox;
    private readonly ComboBox _quickGroupBox;
    private readonly DispatcherTimer _liveTimer = new() { Interval = TimeSpan.FromSeconds(5) };
    private bool _refreshInFlight;

    public MarketTerminalView(WorkstationHost host)
    {
        _host = host;
        this.Bind(BackgroundProperty, UiFactory.DynRes("SurfacePageBrush"));
        _tiling = new TilingWorkspaceHost(_host.LinkBroker, CreateModule, ModuleCatalog);

        var root = new Grid
        {
            RowDefinitions = new RowDefinitions("Auto,*"), RowSpacing = UiScale.Gap,
        };

        _presetTabs = new WorkspaceTabs(Presets, _tiling.ActivePresetId, id =>
        {
            if (id == _tiling.ActivePresetId) return;
            _tiling.SwitchPreset(id);
            MotionEngine.PlayTabCrossFade(_tiling, 0);
        })
        {
            VerticalAlignment = VerticalAlignment.Center, BorderThickness = default,
        };
        var rightSp = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Gap, VerticalAlignment = VerticalAlignment.Center };
        _quickGroupBox = new ComboBox
        {
            MinWidth = 108,
            Height = UiScale.Control,
            MinHeight = UiScale.Control,
            Padding = new Thickness(UiScale.Gap, 0, UiScale.Unit, 0),
            ItemsSource = new[] { LinkGroup.Blue, LinkGroup.Green, LinkGroup.Amber, LinkGroup.Purple },
            ItemTemplate = new FuncDataTemplate<LinkGroup>((group, _) => new StackPanel
            {
                Orientation = Orientation.Horizontal, Spacing = UiScale.Gap,
                Children =
                {
                    new Avalonia.Controls.Shapes.Ellipse { Width = 8, Height = 8, Fill = WorkspaceLinkBroker.GroupBrush(group), VerticalAlignment = VerticalAlignment.Center },
                    new TextBlock { Text = group switch
                    {
                        LinkGroup.Blue => "A 蓝组", LinkGroup.Green => "B 绿组",
                        LinkGroup.Amber => "C 琥珀", _ => "D 紫组",
                    }, FontSize = UiScale.Caption, VerticalAlignment = VerticalAlignment.Center },
                },
            }),
            SelectedIndex = 0,
        };
        ToolTip.SetTip(_quickGroupBox, "标的将同步到所选颜色的面板");

        _quickSymBox = UiFactory.MakeSearch("输入代码，回车联动", 168);
        _quickSymBox.KeyDown += (_, e) =>
        {
            if (e.Key == Key.Enter)
            {
                BroadcastQuickSymbol();
                e.Handled = true;
            }
        };

        var btnReset = new Button
        {
            Content = "重置布局",
            Classes = { "ghost" },
            FontSize = UiScale.Caption,
            Padding = UiScale.SegmentPadding,
        };
        btnReset.Click += (_, _) =>
        {
            MotionEngine.PlayTactileSpring(btnReset);
            _tiling.ResetCurrentPreset();
            UpdatePresetStyles(_tiling.ActivePresetId);
            MotionEngine.PlayTabCrossFade(_tiling, 0);
            _host.Toast("当前工作区布局已重置为默认模板");
        };

        var btnFullOrder = new Button
        {
            Content = "图表交易",
            Classes = { "ghost" },
            FontSize = UiScale.Caption,
            Padding = UiScale.SegmentPadding,
        };
        btnFullOrder.Click += (_, _) =>
        {
            MotionEngine.PlayTactileSpring(btnFullOrder);
            if (_quickGroupBox.SelectedItem is not LinkGroup group) return;
            var channel = _host.LinkBroker.GetChannel(group);
            _host.OpenSymbolInTrade(channel.Market, channel.Symbol);
        };

        _feedPicker = new MarketChannelPicker(_host);
        rightSp.Children.Add(_feedPicker);
        rightSp.Children.Add(_quickGroupBox);
        rightSp.Children.Add(_quickSymBox);
        rightSp.Children.Add(btnReset);
        rightSp.Children.Add(btnFullOrder);
        var barGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), ColumnSpacing = UiScale.Gap };
        Grid.SetColumn(rightSp, 1);
        barGrid.Children.Add(_presetTabs);
        barGrid.Children.Add(rightSp);
        root.Children.Add(UiFactory.CommandBar(barGrid));

        // ─── 二叉树平铺停靠工作区本体 ────────────────────────────────────────
        _tiling.PresetChanged += UpdatePresetStyles;
        UpdatePresetStyles(_tiling.ActivePresetId);

        Grid.SetRow(_tiling, 1);
        root.Children.Add(_tiling);
        Content = root;

        _liveTimer.Tick += async (_, _) =>
        {
            if (!UiActivityGate.IsHostShown(this) || _refreshInFlight) return;
            _refreshInFlight = true;
            try { await _tiling.RefreshAllPanesAsync(silent: true); }
            finally { _refreshInFlight = false; }
        };
        _host.ChannelChanged += OnChannelChanged;
        AttachedToVisualTree += (_, _) => _liveTimer.Start();
        DetachedFromVisualTree += (_, _) => _liveTimer.Stop();
    }

    private void OnChannelChanged(string market)
    {
        _feedPicker.Sync();
        _tiling.RefreshSource(market);
    }

    private void BroadcastQuickSymbol()
    {
        string raw = (_quickSymBox.Text ?? string.Empty).Trim().ToUpperInvariant();
        if (string.IsNullOrEmpty(raw)) return;
        if (_quickGroupBox.SelectedItem is not LinkGroup grp) return;
        string mkt = raw.EndsWith("USDT", StringComparison.OrdinalIgnoreCase)
            || raw.EndsWith("USDC", StringComparison.OrdinalIgnoreCase)
            || raw is "BTC" or "ETH" or "SOL" or "BNB"
            ? "crypto"
            : "tradfi";
        if (mkt == "crypto" && !raw.EndsWith("USDT", StringComparison.OrdinalIgnoreCase) && !raw.EndsWith("USDC", StringComparison.OrdinalIgnoreCase))
            raw += "USDT";
        _host.LinkBroker.PublishSymbol(grp, mkt, raw, "quick_bar");
        _quickSymBox.Text = string.Empty;
    }

    private void UpdatePresetStyles(string activeId)
    {
        if (_tiling.PrimaryGroup != LinkGroup.None) _quickGroupBox.SelectedItem = _tiling.PrimaryGroup;
        _presetTabs.Select(activeId);
    }

    public Task RefreshAsync(bool silent = false) => _tiling.RefreshAllPanesAsync(silent);

    public void Dispose()
    {
        _liveTimer.Stop();
        _host.ChannelChanged -= OnChannelChanged;
        _tiling.PresetChanged -= UpdatePresetStyles;
        _tiling.DisposeAll();
    }

    private IWorkspacePaneModule CreateModule(WorkspaceLayoutNode leaf) => leaf.ModuleKind.ToLowerInvariant() switch
    {
        "watchlist" => new WatchlistPaneModule(_host, leaf),
        "orderbook" => new OrderbookPaneModule(_host, leaf),
        "options" => new OptionsPaneModule(_host, leaf),
        "tape" => new TapePaneModule(_host, leaf),
        "heatmap" => new HeatmapPaneModule(_host, leaf),
        _ => new KlinePaneModule(_host, leaf),
    };

    // =========================================================================
    // 模块 1：原生 Skia 120fps K 线面板（带周期切换 + SWR 缓存 + 防回跳合并）
    // =========================================================================
    private sealed class KlinePaneModule : IWorkspacePaneModule
    {
        private static readonly string[] Intervals = ["5m", "15m", "1h", "4h", "1d"];
        private readonly WorkstationHost _host;
        private readonly WorkspaceLayoutNode _leaf;
        private readonly KlineChartControl _chart;
        private readonly TextBlock _ohlcTxt;
        private readonly Dictionary<string, Button> _itvBtns = new(StringComparer.OrdinalIgnoreCase);
        private string _market;
        private string _symbol;
        private string _interval;
        private int _loadSeq;

        public string ModuleKind => "kline";
        public Control View { get; }

        public KlinePaneModule(WorkstationHost host, WorkspaceLayoutNode leaf)
        {
            _host = host;
            _leaf = leaf;
            _market = leaf.Market;
            _symbol = leaf.Symbol;
            _interval = leaf.Interval;

            _chart = new KlineChartControl
            {
                IsLightTheme = !host.IsDarkTheme,
                ShowMa20 = true,
                ShowEma50 = true,
                ShowMacd = false,
            };
            _ohlcTxt = new TextBlock
            {
                Text = $"{_symbol} · {_interval}",
                FontSize = UiScale.Micro,
                Classes = { "mono", "muted" },
                VerticalAlignment = VerticalAlignment.Center,
                TextWrapping = TextWrapping.Wrap,
            };
            _chart.HoverOhlcChanged += txt => _ohlcTxt.Text = string.IsNullOrWhiteSpace(txt) ? $"{_symbol} · {_interval}" : txt;
            _chart.CrosshairTimeChanged += time => _host.LinkBroker.PublishCrosshair(_leaf.LinkGroup, _symbol, time, _leaf.PaneId);

            var g = new Grid { RowDefinitions = new RowDefinitions("Auto,*") };
            var strip = new Grid
            {
                ColumnDefinitions = new ColumnDefinitions("Auto,*,Auto"),
                RowDefinitions = new RowDefinitions("Auto,Auto,Auto"),
                RowSpacing = UiScale.Fine,
                Margin = new Thickness(6, 3),
            };

            var itvSp = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Fine, VerticalAlignment = VerticalAlignment.Center };
            foreach (string itv in Intervals)
            {
                string cap = itv;
                var b = new Button
                {
                    Content = cap,
                    Classes = { "apple-seg" },
                    FontSize = UiScale.Micro,
                    Padding = new Thickness(7, 1.5),
                };
                b.Click += (_, _) =>
                {
                    if (_interval == cap) return;
                    if (MotionEngine.Enabled) MotionEngine.PlayTactileSpring(b);
                    _interval = cap;
                    _leaf.Interval = cap;
                    UpdateItvStyles();
                    _ = LoadCandlesAsync(silent: false);
                };
                _itvBtns[cap] = b;
                itvSp.Children.Add(b);
            }
            UpdateItvStyles();
            Grid.SetColumn(itvSp, 0);
            strip.Children.Add(itvSp);

            Grid.SetColumn(_ohlcTxt, 1);
            _ohlcTxt.Margin = new Thickness(8, 0, 8, 0);
            strip.Children.Add(_ohlcTxt);

            var indSp = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Unit, VerticalAlignment = VerticalAlignment.Center };
            indSp.Children.Add(MakeIndBtn("BOLL", () => _chart.ShowBoll = !_chart.ShowBoll));
            indSp.Children.Add(MakeIndBtn("MACD", () => _chart.ShowMacd = !_chart.ShowMacd));
            indSp.Children.Add(MakeIndBtn("RSI", () => _chart.ShowRsi = !_chart.ShowRsi));
            Grid.SetColumn(indSp, 2);
            strip.Children.Add(indSp);
            strip.SizeChanged += (_, e) =>
            {
                bool stacked = e.NewSize.Width < 810;
                bool narrow = e.NewSize.Width < itvSp.DesiredSize.Width + indSp.DesiredSize.Width + 8;
                Grid.SetRow(indSp, narrow ? 1 : 0);
                Grid.SetColumn(indSp, narrow ? 0 : 2);
                Grid.SetColumnSpan(indSp, narrow ? 3 : 1);
                Grid.SetRow(_ohlcTxt, narrow ? 2 : stacked ? 1 : 0);
                Grid.SetColumn(_ohlcTxt, stacked ? 0 : 1);
                Grid.SetColumnSpan(_ohlcTxt, stacked ? 3 : 1);
                _ohlcTxt.Margin = stacked ? new Thickness(4, 1) : new Thickness(8, 0);
            };

            Grid.SetRow(strip, 0);
            Grid.SetRow(_chart, 1);
            g.Children.Add(strip);
            g.Children.Add(_chart);
            View = g;
        }

        private static Button MakeIndBtn(string label, Action toggle)
        {
            bool on = false;
            var btn = new Button
            {
                Content = label,
                Classes = { "apple-seg" },
                FontSize = UiScale.Micro,
                Padding = new Thickness(5, 1),
                CornerRadius = UiScale.Medium,
                Cursor = new Cursor(StandardCursorType.Hand),
            };
            btn.Click += (_, _) =>
            {
                on = !on;
                UiFactory.SetExclusiveClass(btn, "apple-seg-active", "apple-seg", on);
                if (MotionEngine.Enabled) MotionEngine.PlayTactileSpring(btn);
                toggle();
            };
            return btn;
        }

        private void UpdateItvStyles()
        {
            foreach (var (k, b) in _itvBtns)
                UiFactory.SetExclusiveClass(b, "apple-seg-active", "apple-seg", string.Equals(k, _interval, StringComparison.OrdinalIgnoreCase));
        }

        public void ApplyContext(string market, string symbol, string interval)
        {
            _market = market;
            _symbol = symbol;
            _chart.IsLightTheme = !_host.IsDarkTheme;
            _chart.SetLinkedCrosshair(null);
            _interval = interval;
            UpdateItvStyles();
            _ohlcTxt.Text = $"{_symbol} · {_interval}";
            _ = LoadCandlesAsync(silent: false);
        }

        public void OnCrosshairTime(long? timestampSec) => _chart.SetLinkedCrosshair(timestampSec);

        public Task RefreshAsync(bool silent = false) => LoadCandlesAsync(silent);

        private async Task LoadCandlesAsync(bool silent)
        {
            int seq = Interlocked.Increment(ref _loadSeq);
            var channel = _host.SymbolChannel(_market, _symbol);
            string url = channel.CandleUrl(_symbol, _interval);
            string sharedKey = channel.CandleKey(_symbol, _interval);

            bool hydrated = false;
            if (!silent)
            {
                _chart.IntervalLabel = _interval;
                if (DesktopCacheService.TryGet(sharedKey, out var cached, out _, TimeSpan.FromHours(12))
                    || _host.Api.TryGetCachedGet(url, out cached, out _, TimeSpan.FromHours(6)))
                {
                    var initial = ParseBars(cached);
                    if (initial.Count > 0)
                    {
                        _chart.SetCandles(initial);
                        hydrated = true;
                    }
                }
                if (!hydrated)
                {
                    _chart.SetCandles([]);
                    _ohlcTxt.Text = $"{_symbol} · {_interval}";
                    _chart.SetLoading(true, $"加载 {_symbol} {_interval}…");
                }
            }

            var res = await _host.Api.GetSwrAsync(url, TimeSpan.FromSeconds(10), forceNetwork: silent || !hydrated, suppressAuthEvent: true, timeoutSec: 15);
            if (seq != _loadSeq || channel != _host.SymbolChannel(_market, _symbol)) return;
            _chart.SetLoading(false);
            var bars = res.Ok ? ParseBars(res.Data) : [];
            if (bars.Count == 0)
            {
                if (channel.Explicit && !hydrated) _chart.SetCandles([]);
                if (!hydrated) _ohlcTxt.Text = $"{channel.Label} · {_symbol} · {_interval} 暂无历史行情";
                return;
            }
            if (!res.FromCache) DesktopCacheService.Set(sharedKey, res.Data);
            if (silent || hydrated) _chart.MergeSyncedCandles(bars);
            else _chart.SetCandles(bars);
        }

        private List<CandleBar> ParseBars(JsonElement root)
        {
            var list = new List<CandleBar>(256);
            var ko = root.GetObj("klines");
            if (ko.ValueKind != JsonValueKind.Object) ko = root;
            if (!_host.SymbolChannel(_market, _symbol).AcceptsCandles(root, _symbol, _interval)) return [];
            var arr = ko.GetArr("candles", "bars", "klines");
            if (arr.Count == 0 && !_host.SymbolChannel(_market, _symbol).Explicit)
                arr = root.GetArr("candles", "bars", "klines");
            foreach (var item in arr)
            {
                long ts = (long)(item.GetDouble("t", "ts", "time", "timestamp") ?? 0);
                if (ts > 1_000_000_000_000L) ts /= 1000;
                double o = item.GetDouble("o", "open") ?? 0;
                double h = item.GetDouble("h", "high") ?? 0;
                double l = item.GetDouble("l", "low") ?? 0;
                double c = item.GetDouble("c", "close") ?? 0;
                double v = item.GetDouble("v", "volume") ?? 0;
                if (ts > 0 && c > 0) list.Add(new CandleBar(ts, o > 0 ? o : c, h > 0 ? h : c, l > 0 ? l : c, c, v));
            }
            return list;
        }

        public void Dispose() => _loadSeq++;
    }

    // =========================================================================
    // 模块 2：多市场自选监控板（1:1 共享 WatchlistService + 鼠标右键自定义菜单：置顶/排序/增删/重置/多色组广播）
    // =========================================================================
    private sealed class WatchlistPaneModule : IWorkspacePaneModule
    {
        private sealed record WatchRow(string Market, string Symbol, string DisplayCode, string Name, string Price, string ChangePct, bool Pinned);

        private static readonly Dictionary<string, string> KnownNames = new(StringComparer.OrdinalIgnoreCase)
        {
            ["NVDA"] = "英伟达", ["SPY"] = "标普500", ["QQQ"] = "纳指100", ["AAPL"] = "苹果",
            ["MSFT"] = "微软", ["TSLA"] = "特斯拉", ["AVGO"] = "博通", ["AMZN"] = "亚马逊",
            ["META"] = "Meta", ["GOOGL"] = "谷歌", ["AMD"] = "AMD", ["MU"] = "美光",
            ["TLT"] = "美债20Y", ["GLD"] = "黄金ETF", ["IWM"] = "罗素2000", ["PLTR"] = "帕兰提尔",
            ["BTCUSDT"] = "比特币", ["ETHUSDT"] = "以太坊", ["SOLUSDT"] = "Solana", ["BNBUSDT"] = "币安币",
            ["XRPUSDT"] = "瑞波币", ["DOGEUSDT"] = "狗狗币", ["AVAXUSDT"] = "雪崩", ["LINKUSDT"] = "Chainlink",
            ["SUIUSDT"] = "Sui", ["ADAUSDT"] = "Cardano",
        };

        private readonly WorkstationHost _host;
        private readonly WorkspaceLayoutNode _leaf;
        private readonly SkiaMarketGrid _grid;
        private readonly TextBox _filterBox;
        private readonly Button _btnUs;
        private readonly Button _btnCrypto;
        private readonly Dictionary<string, (double Px, double? Pct)> _quotes = new(StringComparer.OrdinalIgnoreCase);
        private string _activeMkt;
        private int _refreshVersion;
        private bool _compact;
        private readonly Action<string> _watchChangedHandler;
        private MarketChannel _loadedSource;

        public string ModuleKind => "watchlist";
        public Control View { get; }

        public WatchlistPaneModule(WorkstationHost host, WorkspaceLayoutNode leaf)
        {
            _host = host;
            _leaf = leaf;
            _activeMkt = string.Equals(leaf.Market, "crypto", StringComparison.OrdinalIgnoreCase) ? "crypto" : "tradfi";

            var root = new Grid { RowDefinitions = new RowDefinitions($"{UiScale.Control},{UiScale.Tab},*"), Margin = UiScale.SegmentPadding };

            // 顶部 Apple 分段槽 + 快速添加自选按钮
            var topBar = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*,Auto"), Margin = new Thickness(0, 0, 0, UiScale.Unit) };
            var segTrack = new Border { Classes = { "apple-seg-track" }, VerticalAlignment = VerticalAlignment.Center };
            var tabs = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Fine, VerticalAlignment = VerticalAlignment.Center };
            _btnUs = new Button { Content = "美股", Classes = { "apple-seg" }, FontSize = UiScale.Caption, Padding = new Thickness(UiScale.Gap, UiScale.Fine) };
            _btnCrypto = new Button { Content = "加密", Classes = { "apple-seg" }, FontSize = UiScale.Caption, Padding = new Thickness(UiScale.Gap, UiScale.Fine) };
            _btnUs.Click += (_, _) => { ApplyContext("tradfi", "", ""); MotionEngine.PlayTactileSpring(_btnUs); };
            _btnCrypto.Click += (_, _) => { ApplyContext("crypto", "", ""); MotionEngine.PlayTactileSpring(_btnCrypto); };
            tabs.Children.Add(_btnUs);
            tabs.Children.Add(_btnCrypto);
            segTrack.Child = tabs;
            Grid.SetColumn(segTrack, 0);
            topBar.Children.Add(segTrack);

            var btnAdd = new Button
            {
                Content = "+ 添加",
                Classes = { "ghost" },
                FontSize = UiScale.Caption,
                Padding = new Thickness(UiScale.Gap, UiScale.Fine),
                VerticalAlignment = VerticalAlignment.Center,
            };
            ToolTip.SetTip(btnAdd, "添加自定义代码到自选列表（也支持在任意行上鼠标右键管理）");
            btnAdd.Click += async (_, _) => await PromptAddSymbolAsync();
            Grid.SetColumn(btnAdd, 2);
            topBar.Children.Add(btnAdd);
            Grid.SetRow(topBar, 0);
            root.Children.Add(topBar);

            _filterBox = UiFactory.MakeSearch("筛选自选", height: UiScale.DenseRow);
            _filterBox.Margin = new Thickness(0, UiScale.Unit);
            ToolTip.SetTip(_filterBox, "输入代码或名称筛选，右键单击自选行可管理列表");
            _filterBox.TextChanged += (_, _) => RenderRows();
            Grid.SetRow(_filterBox, 1);
            root.Children.Add(_filterBox);

            _grid = new SkiaMarketGrid { HeaderHeight = 26, FitRowHeight = 30, CellPadding = 6 };
            ConfigureColumns();
            _grid.SizeChanged += (_, e) =>
            {
                bool compact = e.NewSize.Width < 284;
                if (_compact == compact) return;
                _compact = compact;
                ConfigureColumns();
                RenderRows();
            };
            _grid.SelectionChanged += obj =>
            {
                if (obj is WatchRow row) BroadcastRow(row);
            };
            _grid.RowDoubleClicked += obj =>
            {
                if (obj is WatchRow row) BroadcastRow(row);
            };
            // 1:1 复刻下单界面鼠标右键自定义菜单（悬停行优先直取，支持置顶/排序/增删/重置/广播）
            _grid.AddHandler(InputElement.PointerPressedEvent, (_, e) =>
            {
                if (e.GetCurrentPoint(_grid).Properties.IsRightButtonPressed)
                {
                    if (_grid.SelectedData is WatchRow row)
                    {
                        ShowWatchContextMenu(row);
                        e.Handled = true;
                    }
                    else
                    {
                        ShowEmptyContextMenu();
                        e.Handled = true;
                    }
                }
            }, Avalonia.Interactivity.RoutingStrategies.Tunnel);

            Grid.SetRow(_grid, 2);
            root.Children.Add(_grid);

            _watchChangedHandler = mkt =>
            {
                if (string.Equals(mkt, _activeMkt, StringComparison.OrdinalIgnoreCase))
                {
                    Dispatcher.UIThread.Post(() =>
                    {
                        RenderRows();
                        _ = RefreshAsync(true);
                    });
                }
            };
            WatchlistService.WatchlistChanged += _watchChangedHandler;

            UpdateTabStyle();
            RenderRows();
            View = root;
        }

        private void ShowWatchContextMenu(WatchRow row)
        {
            string sym = row.Symbol;
            bool inWatch = WatchlistService.Contains(_activeMkt, sym);
            bool pinned = WatchlistService.IsPinned(_activeMkt, sym);
            var items = new List<ActionMenuItem>();

            if (inWatch)
            {
                items.Add(new(pinned ? $"取消固定置顶 ({sym})" : $"固定到自选顶部 ({sym})", () =>
                {
                    bool nowPin = WatchlistService.TogglePin(_activeMkt, sym);
                    _host.Toast(nowPin ? $"已固定 {sym} 到自选顶部" : $"已取消 {sym} 置顶");
                }));
                items.Add(new("↑ 上移一位", () => WatchlistService.Move(_activeMkt, sym, -1)));
                items.Add(new("↓ 下移一位", () => WatchlistService.Move(_activeMkt, sym, +1)));
            }

            items.Add(new("", null, IsSeparator: true));
            items.Add(new("+ 添加新标的到自选栏…", () => _ = PromptAddSymbolAsync()));
            items.Add(new($"同步 {sym} 至 ● 蓝组 (A)", () => _host.LinkBroker.PublishSymbol(LinkGroup.Blue, _activeMkt, sym, _leaf.PaneId)));
            items.Add(new($"同步 {sym} 至 ● 绿组 (B)", () => _host.LinkBroker.PublishSymbol(LinkGroup.Green, _activeMkt, sym, _leaf.PaneId)));
            items.Add(new($"在完整下单票打开 ({sym})", () => _host.OpenSymbolInTrade(_activeMkt, sym)));
            items.Add(new("", null, IsSeparator: true));

            if (inWatch)
            {
                items.Add(new($"移出自选栏 ({sym})", () =>
                {
                    if (WatchlistService.Remove(_activeMkt, sym))
                        _host.Toast($"已从自选栏移除 {sym}");
                    else
                        _host.Toast("至少保留 1 个自选标的", "warn");
                }, IsDanger: true));
            }
            items.Add(new("恢复默认自选列表", () =>
            {
                WatchlistService.ResetDefault(_activeMkt);
                _host.Toast("已恢复默认自选列表");
            }));

            UiFactory.ShowActionFlyout(_grid, items, PlacementMode.BottomEdgeAlignedRight, showAtPointer: true);
        }

        private void ShowEmptyContextMenu()
        {
            var items = new List<ActionMenuItem>
            {
                new("+ 添加新标的到自选栏…", () => _ = PromptAddSymbolAsync()),
                new("恢复默认自选列表", () =>
                {
                    WatchlistService.ResetDefault(_activeMkt);
                    _host.Toast("已恢复默认自选列表");
                }),
            };
            UiFactory.ShowActionFlyout(_grid, items, PlacementMode.BottomEdgeAlignedRight, showAtPointer: true);
        }

        private async Task PromptAddSymbolAsync()
        {
            var dlg = new Window
            {
                Title = "添加自定义自选标的",
                Width = 360,
                Height = 165,
                CanResize = false,
                WindowStartupLocation = WindowStartupLocation.CenterOwner,
                SystemDecorations = SystemDecorations.BorderOnly,
            };
            var box = UiFactory.MakeSearch(_activeMkt == "crypto" ? "币对，如 SUIUSDT" : "股票代码，如 PLTR");
            var chkPin = new CheckBox { Content = "同时固定置顶到自选顶部", IsChecked = false, FontSize = UiScale.Caption };
            string? addedSym = null;
            bool wantPin = false;
            var btnOk = new Button { Content = "加入自选", Classes = { "primary" }, Padding = new Thickness(14, 5) };
            var btnCancel = new Button { Content = "取消", Classes = { "ghost" }, Padding = new Thickness(12, 5) };

            void Submit()
            {
                string raw = (box.Text ?? string.Empty).Trim().ToUpperInvariant();
                if (string.IsNullOrEmpty(raw)) return;
                if (_activeMkt == "crypto" && !raw.EndsWith("USDT", StringComparison.OrdinalIgnoreCase) && !raw.EndsWith("USDC", StringComparison.OrdinalIgnoreCase))
                    raw += "USDT";
                addedSym = raw;
                wantPin = chkPin.IsChecked == true;
                dlg.Close();
            }
            btnOk.Click += (_, _) => Submit();
            btnCancel.Click += (_, _) => dlg.Close();
            box.KeyDown += (_, e) => { if (e.Key == Key.Enter) { Submit(); e.Handled = true; } };

            dlg.Content = new Border
            {
                Classes = { "bento-pane" },
                Padding = new Thickness(16, 14),
                Child = new StackPanel
                {
                    Spacing = UiScale.Gap,
                    Children =
                    {
                        new TextBlock { Text = _activeMkt == "crypto" ? "添加加密自选标的" : "添加美股自选标的", FontSize = UiScale.Label, FontWeight = FontWeight.SemiBold },
                        box,
                        chkPin,
                        new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Gap, HorizontalAlignment = HorizontalAlignment.Right, Children = { btnCancel, btnOk } },
                    },
                },
            };
            await dlg.ShowDialog(_host.OwnerWindow);
            if (!string.IsNullOrEmpty(addedSym))
            {
                string saved = WatchlistService.AddOrPin(_activeMkt, addedSym, pin: wantPin);
                _host.Toast($"已将 {saved} 加入{(_activeMkt == "crypto" ? "加密" : "美股")}自选栏");
            }
        }

        private void BroadcastRow(WatchRow row)
        {
            _leaf.Market = row.Market;
            _leaf.Symbol = row.Symbol;
            _host.LinkBroker.PublishSymbol(_leaf.LinkGroup, row.Market, row.Symbol, _leaf.PaneId);
        }

        private void UpdateTabStyle()
        {
            UiFactory.SetExclusiveClass(_btnUs, "apple-seg-active", "apple-seg", _activeMkt == "tradfi");
            UiFactory.SetExclusiveClass(_btnCrypto, "apple-seg-active", "apple-seg", _activeMkt == "crypto");
        }

        private void ConfigureColumns()
        {
            if (_compact)
                _grid.SetColumns(new("代码", 0, 1.05f, GridColKind.Symbol), new("最新", 0, 1.1f, GridColKind.Numeric), new("涨跌", 0, 1, GridColKind.Pnl));
            else
                _grid.SetColumns(new("代码", 0, 1.1f, GridColKind.Symbol), new("名称", 0, 1), new("最新", 0, 1.1f, GridColKind.Numeric), new("涨跌", 0, 1, GridColKind.Pnl));
        }

        private void RenderRows()
        {
            string q = (_filterBox.Text ?? string.Empty).Trim();
            var src = WatchlistService.GetOrdered(_activeMkt);
            var rows = new List<WatchRow>();
            foreach (var entry in src)
            {
                string sym = entry.Symbol;
                string name = KnownNames.TryGetValue(sym, out var cn) ? cn : sym;
                if (!string.IsNullOrEmpty(q)
                    && !sym.Contains(q, StringComparison.OrdinalIgnoreCase)
                    && !name.Contains(q, StringComparison.OrdinalIgnoreCase))
                    continue;
                string pxTxt = "--";
                string pctTxt = "—";
                if (_quotes.TryGetValue(sym, out var qt) && qt.Px > 0)
                {
                    pxTxt = QuoteDisplay.Price(qt.Px);
                    pctTxt = QuoteDisplay.Change(qt.Pct);
                }
                string code = _activeMkt == "crypto" && sym.EndsWith("USDT", StringComparison.Ordinal) && sym.Length > 4 ? sym[..^4] : sym;
                string disp = entry.Pinned ? $"★ {code}" : code;
                rows.Add(new WatchRow(_activeMkt, sym, disp, name, pxTxt, pctTxt, entry.Pinned));
            }
            _grid.SetRows(rows, r => _compact ? [r.DisplayCode, r.Price, r.ChangePct] : [r.DisplayCode, r.Name, r.Price, r.ChangePct]);
        }

        public void ApplyContext(string market, string symbol, string interval)
        {
            string nextMkt = string.Equals(market, "crypto", StringComparison.OrdinalIgnoreCase) ? "crypto" : "tradfi";
            _activeMkt = nextMkt;
            _quotes.Clear();
            _loadedSource = _host.Channel(_activeMkt);
            UpdateTabStyle();
            RenderRows();
            _ = RefreshAsync(true);
        }

        public void OnCrosshairTime(long? timestampSec) { }

        public async Task RefreshAsync(bool silent = false)
        {
            int version = ++_refreshVersion;
            var source = _host.Channel(_activeMkt);
            if (_loadedSource != source)
            {
                _loadedSource = source;
                _quotes.Clear();
                RenderRows();
            }
            var quotes = (await QuoteBatch.WatchlistAsync(_host, _activeMkt,
                silent ? TimeSpan.FromSeconds(5) : TimeSpan.Zero, _quotes.Keys)).Quotes;
            if (version != _refreshVersion || source != _host.Channel(_activeMkt)) return;
            _quotes.Clear();
            foreach (var (symbol, q) in quotes)
                if (q.Px > 0) _quotes[symbol] = q;
            RenderRows();
        }

        public void Dispose()
        {
            _refreshVersion++;
            WatchlistService.WatchlistChanged -= _watchChangedHandler;
        }
    }

    // =========================================================================
    // 盘口与独立成交面板共用同一套列宽和方向，避免同一条成交出现两种解释。
    private static SkiaMarketGrid CreateTapeGrid()
    {
        var grid = new SkiaMarketGrid { HeaderHeight = 24, FitRowHeight = 26, AllowSort = false, CellPadding = 4, EmptyText = "暂无成交记录" };
        grid.SetColumns(
            new("时间", 62),
            new("方向", 34, kind: GridColKind.Badge, align: GridColAlign.Center),
            new("价格", 0, 1.1f, GridColKind.OrderPrice),
            new("数量", 0, 1, GridColKind.Numeric));
        return grid;
    }

    private static void RenderTape(SkiaMarketGrid grid, JsonElement book, JsonElement root, int limit)
    {
        grid.EmptyText = book.GetStr("tape_mode") == "unavailable" ? "此来源未提供成交明细" : "暂无成交记录";
        grid.SetColumnHeaders("时间", book.GetStr("tape_mode") == "bar_tape_1m" ? "分钟" : "方向", "价格", QuoteDisplay.QuantityTitle(book));
        grid.SetRows(QuoteDisplay.ReadTrades(book, root, limit),
            r => [r.Time, r.Side, r.Price, r.Qty],
            r => (0, r.Direction));
    }

    private sealed class OrderbookPaneModule : IWorkspacePaneModule
    {
        private sealed record BookRow(string Side, string Price, string Size, double DepthPct, int Dir);
        private readonly WorkstationHost _host;
        private readonly TextBlock _hdrTxt;
        private readonly TextBlock _spreadTxt;
        private readonly SkiaMarketGrid _grid;
        private readonly BookBalance _balance = new() { Margin = new Thickness(0, 5, 0, 5) };
        private readonly TextBlock _tapeTitle = new() { Text = "成交记录", FontSize = UiScale.Caption, FontWeight = FontWeight.SemiBold };
        private readonly TextBlock _quoteTime = new() { Classes = { "caption", "mono" }, FontSize = UiScale.Micro, VerticalAlignment = VerticalAlignment.Center };
        private int _refreshVersion;
        private readonly SkiaMarketGrid _tapeGrid;
        private readonly Grid _tapeWrap;
        private readonly Border _ticket;
        private readonly TextBox _notionalBox;
        private string _market;
        private string _symbol;
        private bool _submitting;

        public string ModuleKind => "orderbook";
        public Control View { get; }

        public OrderbookPaneModule(WorkstationHost host, WorkspaceLayoutNode leaf)
        {
            _host = host;
            _market = leaf.Market;
            _symbol = leaf.Symbol;

            var g = new Grid { RowDefinitions = new RowDefinitions("28,Auto,Auto,*,Auto"), Margin = new Thickness(8, 0, 8, 8) };

            var top = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
            _hdrTxt = new TextBlock { Text = _symbol, FontSize = UiScale.Body, FontWeight = FontWeight.SemiBold, VerticalAlignment = VerticalAlignment.Center, TextTrimming = TextTrimming.CharacterEllipsis };
            _spreadTxt = new TextBlock { Text = "点差 --", FontSize = UiScale.Micro, Classes = { "muted" }, VerticalAlignment = VerticalAlignment.Center };
            Grid.SetColumn(_hdrTxt, 0);
            Grid.SetColumn(_spreadTxt, 1);
            top.Children.Add(_hdrTxt);
            top.Children.Add(_spreadTxt);
            Grid.SetRow(top, 0);
            g.Children.Add(top);

            _grid = new SkiaMarketGrid { AllowSort = false, HeaderHeight = 24, RowHeight = 27, CellPadding = 6, EmptyText = "正在获取盘口…" };
            _grid.SetColumns(
                new("档位", 62),
                new("价格", 0, 1, GridColKind.OrderPrice),
                new("数量", 0, 1, GridColKind.Numeric));
            Grid.SetRow(_grid, 1);
            g.Children.Add(_grid);
            Grid.SetRow(_balance, 2);
            g.Children.Add(_balance);

            var tapeWrap = _tapeWrap = new Grid { RowDefinitions = new RowDefinitions("Auto,*"), RowSpacing = UiScale.Unit, Margin = new Thickness(0, 4, 0, 8) };
            var tapeHeader = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
            tapeHeader.Children.Add(_tapeTitle);
            Grid.SetColumn(_quoteTime, 1);
            tapeHeader.Children.Add(_quoteTime);
            tapeWrap.Children.Add(tapeHeader);
            _tapeGrid = CreateTapeGrid();
            _tapeGrid.MinHeight = _tapeGrid.HeaderHeight + 2 * _tapeGrid.FitRowHeight!.Value;
            Grid.SetRow(_tapeGrid, 1);
            tapeWrap.Children.Add(_tapeGrid);
            Grid.SetRow(tapeWrap, 3);
            g.Children.Add(tapeWrap);

            // 底部：紧凑极速模拟下单面板（严格锁定 PAPER 模拟盘，安全零误触实盘）
            var ticket = _ticket = new Border
            {
                CornerRadius = UiScale.Medium,
                Padding = new Thickness(8, 7),
                BorderThickness = new Thickness(1),
                [!Border.BorderBrushProperty] = UiFactory.DynRes("BorderSubtleBrush"),
                [!Border.BackgroundProperty] = UiFactory.DynRes("SurfaceBarBrush"),
            };
            var tSp = new StackPanel { Spacing = UiScale.Unit };
            var tHdr = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
            tHdr.Children.Add(new TextBlock { Text = "模拟下单", FontSize = UiScale.Caption, FontWeight = FontWeight.SemiBold, VerticalAlignment = VerticalAlignment.Center });
            var btnFull = new Button
            {
                Content = "完整下单 →",
                FontSize = UiScale.Micro,
                Padding = new Thickness(7, 2),
                CornerRadius = UiScale.Medium,
                Cursor = new Cursor(StandardCursorType.Hand),
            };
            btnFull.Click += (_, _) => _host.OpenSymbolInTrade(_market, _symbol);
            Grid.SetColumn(btnFull, 1);
            tHdr.Children.Add(btnFull);
            tSp.Children.Add(tHdr);

            var amtRow = new Grid { ColumnDefinitions = new ColumnDefinitions("*,4,Auto,4,Auto,4,Auto") };
            _notionalBox = new TextBox
            {
                Text = "500",
                Watermark = "金额 USD",
                FontSize = UiScale.Caption,
                Height = 25,
                MinHeight = 25,
                Padding = new Thickness(7, 2),
            };
            Grid.SetColumn(_notionalBox, 0);
            amtRow.Children.Add(_notionalBox);
            amtRow.Children.Add(MakeAmtChip("$500", "500", 2));
            amtRow.Children.Add(MakeAmtChip("$1k", "1000", 4));
            amtRow.Children.Add(MakeAmtChip("$2.5k", "2500", 6));
            tSp.Children.Add(amtRow);

            var sideRow = new Grid { ColumnDefinitions = new ColumnDefinitions("*,6,*") };
            var btnBuy = new Button
            {
                Content = "模拟买入",
                FontSize = UiScale.Caption,
                FontWeight = FontWeight.SemiBold,
                Padding = new Thickness(0, 6),
                CornerRadius = UiScale.Medium,
                HorizontalAlignment = HorizontalAlignment.Stretch,
                HorizontalContentAlignment = HorizontalAlignment.Center,
                Background = new SolidColorBrush(Color.Parse("#15803D")),
                Foreground = Brushes.White,
                BorderThickness = new Thickness(0),
                Cursor = new Cursor(StandardCursorType.Hand),
            };
            btnBuy.Click += async (_, _) => await QuickPaperOrderAsync("BUY");
            var btnSell = new Button
            {
                Content = "模拟卖出",
                FontSize = UiScale.Caption,
                FontWeight = FontWeight.SemiBold,
                Padding = new Thickness(0, 6),
                CornerRadius = UiScale.Medium,
                HorizontalAlignment = HorizontalAlignment.Stretch,
                HorizontalContentAlignment = HorizontalAlignment.Center,
                Background = new SolidColorBrush(Color.Parse("#B91C1C")),
                Foreground = Brushes.White,
                BorderThickness = new Thickness(0),
                Cursor = new Cursor(StandardCursorType.Hand),
            };
            btnSell.Click += async (_, _) => await QuickPaperOrderAsync("SELL");
            Grid.SetColumn(btnBuy, 0);
            Grid.SetColumn(btnSell, 2);
            sideRow.Children.Add(btnBuy);
            sideRow.Children.Add(btnSell);
            tSp.Children.Add(sideRow);

            ticket.Child = tSp;
            Grid.SetRow(ticket, 4);
            g.Children.Add(ticket);

            // 高度不足时让整个盘口纵向滚动，保留表格的完整行和下单入口。
            var scroll = new ScrollViewer
            {
                Content = g,
                HorizontalScrollBarVisibility = ScrollBarVisibility.Disabled,
                VerticalScrollBarVisibility = ScrollBarVisibility.Auto,
                AllowAutoHide = false,
            };
            scroll.ScrollChanged += (_, _) =>
            {
                double gutter = scroll.Extent.Height > scroll.Viewport.Height + 0.5 ? 18 : 8;
                if (g.Margin.Right != gutter) g.Margin = new Thickness(8, 0, gutter, 8);
            };
            scroll.SizeChanged += (_, _) => FitBookRows();
            _balance.SizeChanged += (_, _) => FitBookRows();
            tapeHeader.SizeChanged += (_, _) => FitBookRows();
            View = scroll;
        }

        private void FitBookRows()
        {
            int rows = _grid.RowCount;
            if (rows == 0) return;
            double available = View.Bounds.Height - 28 - 8 - _grid.HeaderHeight - _balance.DesiredSize.Height;
            double tape = 12 + Math.Max(17, Math.Max(_tapeTitle.DesiredSize.Height, _quoteTime.DesiredSize.Height))
                + _tapeGrid.MinHeight;
            _tapeWrap.IsVisible = available >= 18 * rows + tape;
            if (_tapeWrap.IsVisible) available -= tape;
            if (_ticket.IsVisible && available - _ticket.DesiredSize.Height >= 18 * rows)
                available -= _ticket.DesiredSize.Height;
            _grid.RowHeight = (float)Math.Clamp(Math.Floor(available / rows), 18, 27);
            _grid.Height = _grid.HeaderHeight + rows * _grid.RowHeight;
        }

        private Button MakeAmtChip(string label, string val, int col)
        {
            var b = new Button
            {
                Content = label,
                FontSize = UiScale.Micro,
                Padding = new Thickness(6, 2),
                CornerRadius = UiScale.Medium,
                Cursor = new Cursor(StandardCursorType.Hand),
            };
            b.Click += (_, _) => _notionalBox.Text = val;
            Grid.SetColumn(b, col);
            return b;
        }

        private async Task QuickPaperOrderAsync(string side)
        {
            if (_submitting || !_host.SymbolChannel(_market, _symbol).AllowsOrders || !_ticket.IsVisible) return;
            if (!double.TryParse(_notionalBox.Text?.Trim(), System.Globalization.NumberStyles.AllowDecimalPoint, null, out double amt)
                || !double.IsFinite(amt) || amt <= 0)
            {
                _host.Toast("请输入有效的模拟下单金额", "warn");
                return;
            }
            _submitting = true;
            string symbol = _symbol, market = _market;
            try
            {
                var res = await _host.Api.PostAsync("/api/terminal/order", new
                {
                    market, symbol, side, order_type = "MARKET",
                    size_mode = market == "crypto" ? "usdt" : "usd", amount = amt,
                    limit_price = (double?)null, tif = "GTC", mode = "paper",
                });
                if (res.Ok && res.Data.GetBool("ok"))
                    _host.Toast($"模拟盘已提交 {(side == "BUY" ? "买入" : "卖出")} {symbol} · {amt} {(market == "crypto" ? "USDT" : "USD")}");
                else
                    _host.Toast($"{symbol} 模拟委托未确认，请核对挂单与成交。", "warn");
            }
            finally
            {
                _submitting = false;
            }
        }

        public void ApplyContext(string market, string symbol, string interval)
        {
            _market = market;
            _symbol = symbol;
            var channel = _host.SymbolChannel(_market, _symbol);
            _ticket.IsVisible = channel.AllowsOrders && (market != "crypto" || symbol.EndsWith("USDT", StringComparison.OrdinalIgnoreCase));
            _notionalBox.Watermark = market == "crypto" ? "金额 USDT" : "金额 USD";
            _hdrTxt.Text = $"{symbol} · {channel.Label}";
            ((ScrollViewer)View).Offset = default;
            _grid.EmptyText = "正在获取盘口…";
            _grid.Clear();
            _tapeGrid.Clear();
            _grid.Height = _grid.HeaderHeight + _grid.RowHeight * (market == "crypto" ? 10 : 4);
            _balance.Update(0, 0);
            _spreadTxt.Text = "点差 —";
            _quoteTime.Text = "";
            _tapeTitle.Text = "成交记录";
            _ = RefreshAsync(false);
        }

        public void OnCrosshairTime(long? timestampSec) { }

        public async Task RefreshAsync(bool silent = false)
        {
            int version = ++_refreshVersion;
            var channel = _host.SymbolChannel(_market, _symbol);
            string url = channel.BookUrl(_symbol) + "&quotes_only=1";
            var res = await _host.Api.GetSwrAsync(url, TimeSpan.FromSeconds(3), forceNetwork: silent, suppressAuthEvent: true, timeoutSec: 8);
            if (version != _refreshVersion || channel != _host.SymbolChannel(_market, _symbol)) return;
            if (!res.Ok || !channel.TryBook(res.Data, _symbol, out var book))
            {
                _grid.Height = _grid.HeaderHeight + 2 * _grid.RowHeight;
                _hdrTxt.Text = $"{_symbol} · {channel.Label}";
                _spreadTxt.Text = "暂无有效报价";
                _tapeTitle.Text = "成交记录";
                _grid.EmptyText = "暂无盘口数据";
                _grid.Clear();
                _balance.Update(null, null);
                _quoteTime.Text = "";
                _tapeGrid.Clear();
                return;
            }

            var depth = QuoteDisplay.ReadDepth(book, 5);
            var asks = depth.Asks;
            var bids = depth.Bids;
            double bestAsk = depth.Ask, bestBid = depth.Bid;
            _grid.SetColumnHeaders("档位", "价格", depth.QuantityTitle);
            string venue = book.GetStr("feed_source") == "yahoo_l1_proxy" ? "雅虎" : channel.Name;
            _hdrTxt.Text = $"{_symbol} · {venue} {(depth.IsL2 ? "L2" : "L1")}";
            ToolTip.SetTip(_hdrTxt, QuoteDisplay.ContractNote(book) ?? channel.Label);
            var rows = new List<BookRow>();
            double? sumAsk, sumBid;
            if (depth.IsL2)
            {
                static double? Sum(List<(double Price, double? Size)> levels) =>
                    levels.Count == 0 || levels.Any(x => x.Size is null or < 0) ? null : levels.Sum(x => x.Size);
                sumAsk = Sum(asks);
                sumBid = Sum(bids);
                double peak = asks.Concat(bids).Max(x => x.Size) ?? 0;
                void AddLevel(string side, (double Price, double? Size) item, int direction) =>
                    rows.Add(new BookRow(side, QuoteDisplay.Price(item.Price), QuoteDisplay.Quantity(item.Size),
                        peak > 0 ? (item.Size ?? 0) / peak * 100 : 0, direction));
                for (int i = asks.Count - 1; i >= 0; i--) AddLevel($"卖{i + 1}", asks[i], -1);
                for (int i = 0; i < bids.Count; i++) AddLevel($"买{i + 1}", bids[i], 1);
            }
            else
            {
                sumAsk = asks.FirstOrDefault().Size;
                sumBid = bids.FirstOrDefault().Size;
                double total = sumAsk + sumBid ?? 0;
                string Size(double? size) => size is > 0 ? $"{QuoteDisplay.Quantity(size)}{(_market == "tradfi" ? " 股" : "")}" : "—";
                if (bestAsk > 0) rows.Add(new BookRow("卖一", QuoteDisplay.Price(bestAsk), Size(sumAsk), total > 0 ? sumAsk!.Value / total * 100 : 0, -1));
                if (book.GetDouble("last_price") is > 0 and double last)
                    rows.Add(new BookRow("最新", QuoteDisplay.Price(last), book.GetStrOr("exchange", "—"), 0, 0));
                if (bestBid > 0) rows.Add(new BookRow("买一", QuoteDisplay.Price(bestBid), Size(sumBid), total > 0 ? sumBid!.Value / total * 100 : 0, 1));
                if (book.GetObj("day_stats").GetDouble("volume") is >= 0 and double vol)
                    rows.Add(new BookRow("日成交量", vol >= 1e6 ? $"{vol / 1e6:F2}M" : $"{vol:N0}", "日内", 0, 0));
            }

            double? spreadBps = depth.Spread ?? book.GetDouble("spread_bps");

            string note = QuoteDisplay.IsOffline(book) ? "离线 · " : res.FromCache ? "缓存 · "
                : book.GetStr("feed_source") is "yahoo_l1_proxy" or "schwab_l1_reference" ? "参考 · " : "";
            _spreadTxt.Text = $"{note}点差 {QuoteDisplay.SpreadText(spreadBps)}";
            _grid.EmptyText = "暂无盘口数据";
            _grid.SetRows(rows, r => [r.Side, r.Price, r.Size], r => (r.DepthPct, r.Dir));
            if (rows.Count > 0) FitBookRows();
            else _grid.Height = _grid.HeaderHeight + 2 * _grid.RowHeight;
            _balance.Update(sumBid, sumAsk);
            _tapeTitle.Text = QuoteDisplay.TapeTitle(book);
            _quoteTime.Text = QuoteDisplay.QuoteTime(book);
            RenderTape(_tapeGrid, book, res.Data, 22);
        }

        public void Dispose() => _refreshVersion++;
    }

    // =========================================================================
    // 模块 4：美股 OPRA 真实期权链（直接复用 OptionsChainPanel，色标自动联动）
    // =========================================================================
    private sealed class OptionsPaneModule : IWorkspacePaneModule
    {
        private readonly OptionsChainPanel _panel;

        public string ModuleKind => "options";
        public Control View => _panel;

        public OptionsPaneModule(WorkstationHost host, WorkspaceLayoutNode leaf)
        {
            _panel = new OptionsChainPanel(host);
            _panel.ApplyTheme(!host.IsDarkTheme);
            _panel.SymbolChosen += symbol =>
            {
                leaf.Market = "tradfi";
                leaf.Symbol = symbol;
                host.LinkBroker.PublishSymbol(leaf.LinkGroup, leaf.Market, symbol, leaf.PaneId);
            };
        }

        public void ApplyContext(string market, string symbol, string interval)
        {
            if (market == "crypto") _panel.ShowUnsupported(symbol);
            else _ = _panel.LoadAsync(symbol);
        }

        public void OnCrosshairTime(long? timestampSec) { }

        public Task RefreshAsync(bool silent = false) => _panel.LoadAsync(_panel.CurrentSymbol);

        public void Dispose() => _panel.DismissTransientOverlays();
    }

    // =========================================================================
    // 模块 5：逐笔成交 Tape（实时订单流）
    // =========================================================================
    private sealed class TapePaneModule : IWorkspacePaneModule
    {
        private int _refreshVersion;

        private readonly WorkstationHost _host;
        private readonly SkiaMarketGrid _grid;
        private string _market;
        private string _symbol;

        public string ModuleKind => "tape";
        public Control View { get; }

        public TapePaneModule(WorkstationHost host, WorkspaceLayoutNode leaf)
        {
            _host = host;
            _market = leaf.Market;
            _symbol = leaf.Symbol;
            _grid = CreateTapeGrid();
            View = new Border { Padding = UiScale.CompactPadding, Child = _grid };
        }

        public void ApplyContext(string market, string symbol, string interval)
        {
            _market = market;
            _symbol = symbol;
            _grid.Clear();
            _ = RefreshAsync(false);
        }

        public void OnCrosshairTime(long? timestampSec) { }

        public async Task RefreshAsync(bool silent = false)
        {
            int version = ++_refreshVersion;
            var channel = _host.SymbolChannel(_market, _symbol);
            string url = channel.BookUrl(_symbol) + "&quotes_only=1";
            var res = await _host.Api.GetSwrAsync(url, TimeSpan.FromSeconds(3), forceNetwork: silent, suppressAuthEvent: true, timeoutSec: 8);
            if (version != _refreshVersion || channel != _host.SymbolChannel(_market, _symbol)) return;
            if (!res.Ok || !channel.TryBook(res.Data, _symbol, out var book))
            {
                _grid.EmptyText = "行情更新失败";
                _grid.Clear();
                return;
            }
            _grid.EmptyText = "暂无成交记录";
            RenderTape(_grid, book, res.Data, 28);
        }

        public void Dispose() => _refreshVersion++;
    }

    // =========================================================================
    // 模块 6：Apple Pro 全幅实时玻璃板块热力矩阵（美股 12 板块 / 加密 12 赛道 / 跨资产龙头）
    // - 接入真实 /api/realtime/mtm?domain=tradfi + /api/realtime/mtm?domain=crypto + /api/crypto/omni
    // - 优先秒读桌面 SWR 内存缓存零转圈；支持市场广度条 + 领涨领跌速览 + 点击联动色标组
    // =========================================================================
    private sealed class HeatmapPaneModule : IWorkspacePaneModule
    {
        private static readonly (string Symbol, string Name, string[] Symbols)[] Groups =
        [
            ("XLK", "信息技术", ["MSFT", "AAPL"]),
            ("SMH", "半导体芯片", ["NVDA", "AVGO"]),
            ("XLC", "通信服务", ["META", "GOOGL"]),
            ("XLY", "可选消费", ["AMZN", "TSLA"]),
            ("XLF", "金融银行", ["JPM", "BRK.B"]),
            ("XLV", "医疗健康", ["LLY", "UNH"]),
            ("XLI", "工业航空", ["CAT", "GE"]),
            ("XLE", "传统能源", ["XOM", "CVX"]),
            ("XLP", "必选消费", ["COST", "WMT"]),
            ("XLU", "公用事业", ["NEE", "SO"]),
            ("XLRE", "房地产", ["PLD", "AMT"]),
            ("GLD", "黄金避险", []),
        ];

        private static readonly (string Symbol, string Name, string Hint, string Market)[] UsSectors =
            Groups.Select(x => (x.Symbol, x.Name, "", "tradfi")).ToArray();
        private static readonly Dictionary<string, string[]> Members = Groups.ToDictionary(x => x.Symbol, x => x.Symbols);
        private static readonly string[] MemberSymbols = Members.Values.SelectMany(x => x).Distinct().ToArray();

        private static readonly (string Symbol, string Name, string Hint, string Market)[] CryptoSectors =
        [
            ("BTCUSDT", "比特币 BTC", "数字黄金", "crypto"),
            ("ETHUSDT", "以太坊 ETH", "智能合约核心", "crypto"),
            ("SOLUSDT", "Solana", "高速公链", "crypto"),
            ("BNBUSDT", "BNB Chain", "交易所公链", "crypto"),
            ("XRPUSDT", "Ripple", "跨境支付", "crypto"),
            ("DOGEUSDT", "Dogecoin", "Meme 龙头", "crypto"),
            ("AVAXUSDT", "Avalanche", "子网公链", "crypto"),
            ("LINKUSDT", "Chainlink", "预言机基建", "crypto"),
            ("ADAUSDT", "Cardano", "PoS 公链", "crypto"),
            ("SUIUSDT", "Sui Network", "Move 系公链", "crypto"),
            ("ARBUSDT", "Arbitrum", "Layer2 龙头", "crypto"),
            ("OPUSDT", "Optimism", "OP Stack", "crypto"),
        ];

        private static readonly (string Symbol, string Name, string Hint, string Market)[] CrossAssetLeaders =
        [
            ("NVDA", "半导体龙头", "英伟达 AI", "tradfi"),
            ("MSFT", "云计算科技", "微软", "tradfi"),
            ("AAPL", "消费电子", "苹果", "tradfi"),
            ("META", "社交与 AI", "Meta", "tradfi"),
            ("AMZN", "电商与 AWS", "亚马逊", "tradfi"),
            ("TSLA", "电动与智驾", "特斯拉", "tradfi"),
            ("SPY", "标普 500", "美股大盘", "tradfi"),
            ("QQQ", "纳斯达克 100", "成长科技", "tradfi"),
            ("GLD", "黄金 ETF", "避险资产", "tradfi"),
            ("TLT", "20年美债", "利率风向标", "tradfi"),
            ("BTCUSDT", "比特币 BTC", "加密大盘", "crypto"),
            ("ETHUSDT", "以太坊 ETH", "智能合约核心", "crypto"),
        ];

        private readonly WorkstationHost _host;
        private readonly WorkspaceLayoutNode _leaf;
        private string _mode = "us"; // us | crypto | cross
        private readonly Button _btnUs;
        private readonly Button _btnCr;
        private readonly Button _btnCross;
        private readonly Grid _breadthTrack;
        private readonly TextBlock _breadthTxt = new() { FontSize = UiScale.Caption, Classes = { "muted" }, TextWrapping = TextWrapping.Wrap };
        private readonly Button _topGainChip;
        private readonly Button _topLossChip;
        private readonly SkiaMarketHeatmap _heatmap;
        private readonly SkiaMarketGrid _ranking = new() { CellPadding = UiScale.Unit, HeaderHeight = (float)UiScale.CompactControl, FitRowHeight = (float)UiScale.CompactControl };
        private readonly SkiaMetricBars _moves = new() { Bidirectional = true, PrimaryLegend = "涨跌幅 (%)" };
        private readonly Grid _summary = new() { ColumnDefinitions = new ColumnDefinitions("*,*"), ColumnSpacing = UiScale.Gap, MinHeight = UiScale.Field * 3 };
        private readonly RowDefinition _summaryRow;
        private int _refreshVersion;

        public string ModuleKind => "heatmap";
        public Control View { get; }

        public HeatmapPaneModule(WorkstationHost host, WorkspaceLayoutNode leaf)
        {
            _host = host;
            _leaf = leaf;

            var root = new Grid
            {
                RowDefinitions = new RowDefinitions("Auto,Auto,2*,*"),
                Margin = UiScale.SegmentPadding,
            };
            _summaryRow = root.RowDefinitions[3];

            var bar = new WrapPanel { ItemSpacing = UiScale.Gap, LineSpacing = UiScale.Unit, Margin = new Thickness(0, 0, 0, UiScale.Gap) };

            var segTrack = new Border { Classes = { "apple-seg-track" }, VerticalAlignment = VerticalAlignment.Center };
            var segSp = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Fine };
            _btnUs = MakeModeBtn("美股板块", "us", true);
            _btnCr = MakeModeBtn("加密", "crypto", false);
            _btnCross = MakeModeBtn("跨资产", "cross", false);
            segSp.Children.Add(_btnUs);
            segSp.Children.Add(_btnCr);
            segSp.Children.Add(_btnCross);
            segTrack.Child = segSp;
            bar.Children.Add(segTrack);

            var leaders = new WrapPanel { ItemSpacing = UiScale.Unit, LineSpacing = UiScale.Unit, VerticalAlignment = VerticalAlignment.Center };
            Button LeaderButton(string style)
            {
                var button = new Button { Classes = { style }, Padding = new Thickness(7, 4), FontSize = UiScale.Caption };
                button.Click += (_, _) =>
                {
                    if (button.Tag is not HeatmapTile item || _leaf.LinkGroup == LinkGroup.None) return;
                    var spec = GetActiveSpecs().First(x => x.Symbol == item.Symbol);
                    BroadcastSymbol(spec.Market, spec.Symbol);
                };
                return button;
            }
            _topGainChip = LeaderButton("success");
            _topLossChip = LeaderButton("danger");
            var btnRef = new Button { Content = "刷新", Classes = { "ghost" }, Padding = UiScale.SegmentPadding, FontSize = UiScale.Caption };
            btnRef.Click += async (_, _) => await RefreshAsync(false);
            leaders.Children.Add(_topGainChip);
            leaders.Children.Add(_topLossChip);
            leaders.Children.Add(btnRef);
            bar.Children.Add(leaders);

            Grid.SetRow(bar, 0);
            root.Children.Add(bar);

            _breadthTrack = new Grid { ColumnDefinitions = new ColumnDefinitions("*,*,*"), Height = 4 };
            foreach (string key in new[] { "GainBrush", "BorderHoverBrush", "LossBrush" })
            {
                var segment = new Border { [!Border.BackgroundProperty] = UiFactory.DynRes(key) };
                Grid.SetColumn(segment, _breadthTrack.Children.Count);
                _breadthTrack.Children.Add(segment);
            }
            var breadthRow = new StackPanel { Spacing = UiScale.Unit, Margin = new Thickness(2, 0, 2, 6), Children = { _breadthTxt, _breadthTrack } };
            Grid.SetRow(breadthRow, 1);
            root.Children.Add(breadthRow);

            _heatmap = new SkiaMarketHeatmap
            {
                Columns = 4,
                SectorMode = true,
                IsLightTheme = !_host.IsDarkTheme,
                IsGlassBackdrop = true,
            };
            void SelectSymbol(string sym)
            {
                var spec = GetActiveSpecs().FirstOrDefault(x => string.Equals(x.Symbol, sym, StringComparison.OrdinalIgnoreCase));
                string mkt = string.IsNullOrEmpty(spec.Market)
                    ? (sym.EndsWith("USDT", StringComparison.OrdinalIgnoreCase) ? "crypto" : "tradfi")
                    : spec.Market;
                BroadcastSymbol(mkt, sym);
            }
            _heatmap.TileClicked += SelectSymbol;
            _heatmap.SizeChanged += (_, e) =>
            {
                int cols = e.NewSize.Width < 460 ? 2 : e.NewSize.Width < 740 ? 3 : 4;
                _heatmap.MinHeight = 12 / cols * (UiScale.TitleBar + UiScale.Section + UiScale.Unit);
                if (_heatmap.Columns != cols)
                {
                    _heatmap.Columns = cols;
                    _heatmap.InvalidateVisual();
                }
            };
            Grid.SetRow(_heatmap, 2);
            root.Children.Add(_heatmap);
            _ranking.SetColumns(new("代码", 0, 1, GridColKind.Symbol),
                new("最新", 0, 1.2f, GridColKind.Numeric), new("涨跌幅", 0, 1, GridColKind.Pnl));
            _ranking.RowDoubleClicked += row =>
            {
                if (row is HeatmapTile tile) SelectSymbol(tile.Symbol);
            };
            Grid.SetColumn(_moves, 1);
            _summary.Children.Add(_ranking);
            _summary.Children.Add(_moves);
            _summary.SizeChanged += (_, e) =>
            {
                _moves.IsVisible = e.NewSize.Width >= UiScale.Compact * .75;
                Grid.SetColumnSpan(_ranking, _moves.IsVisible ? 1 : 2);
            };
            Grid.SetRow(_summary, 3);
            root.Children.Add(_summary);
            View = new ScrollViewer { Content = root, HorizontalScrollBarVisibility = ScrollBarVisibility.Disabled };
            RenderHeatmap([], "正在读取行情…");
        }

        private Button MakeModeBtn(string text, string mode, bool active)
        {
            var btn = new Button
            {
                Content = text,
                Classes = { active ? "apple-seg-active" : "apple-seg" },
            };
            btn.Click += (_, _) =>
            {
                if (_mode == mode) return;
                _mode = mode;
                UiFactory.SetExclusiveClass(_btnUs, "apple-seg-active", "apple-seg", mode == "us");
                UiFactory.SetExclusiveClass(_btnCr, "apple-seg-active", "apple-seg", mode == "crypto");
                UiFactory.SetExclusiveClass(_btnCross, "apple-seg-active", "apple-seg", mode == "cross");
                if (MotionEngine.Enabled)
                    MotionEngine.PlayTabCrossFade(_heatmap, 0);
                RenderHeatmap([], "正在读取行情…");
                _ = RefreshAsync(silent: true);
            };
            return btn;
        }

        private (string Symbol, string Name, string Hint, string Market)[] GetActiveSpecs() => _mode switch
        {
            "crypto" => CryptoSectors,
            "cross" => CrossAssetLeaders,
            _ => UsSectors,
        };

        private void BroadcastSymbol(string market, string symbol)
        {
            _leaf.Market = market;
            _leaf.Symbol = symbol;
            var grp = _leaf.LinkGroup;
            if (grp == LinkGroup.None) return;
            _host.LinkBroker.PublishSymbol(grp, market, symbol, _leaf.PaneId);
            _host.Toast($"已同步 {symbol} 至色标联动组");
        }

        private void RenderHeatmap(Dictionary<string, (double Price, double Change)> data, string note)
        {
            _heatmap.IsLightTheme = !_host.IsDarkTheme;
            var tiles = GetActiveSpecs().Select(spec =>
            {
                var q = data.GetValueOrDefault(spec.Symbol);
                var tile = new HeatmapTile(spec.Symbol, spec.Name, q.Price, q.Change, spec.Hint);
                if (_mode != "us" || !Members.TryGetValue(spec.Symbol, out var names)) return tile;
                return tile with { Members = names.Select(symbol =>
                {
                    var child = data.GetValueOrDefault(symbol);
                    return new HeatmapTile(symbol, symbol, child.Price, child.Change);
                }).ToArray() };
            }).ToList();
            _heatmap.SetTiles(tiles);
            var valid = tiles.Where(x => x.Price > 0).OrderByDescending(x => x.ChangePct).ToList();
            _ranking.SetRows(valid, tile => [tile.Symbol, QuoteDisplay.Price(tile.Price), QuoteDisplay.Change(tile.ChangePct)]);
            _moves.IsLightTheme = !_host.IsDarkTheme;
            _moves.SetItems(valid.OrderByDescending(tile => Math.Abs(tile.ChangePct))
                .Select(tile => new MetricBarItem(tile.Symbol, tile.ChangePct, QuoteDisplay.Change(tile.ChangePct))));
            _summary.IsVisible = valid.Count > 0;
            _summaryRow.Height = new GridLength(_summary.IsVisible ? 1 : 0, GridUnitType.Star);
            int up = valid.Count(x => x.ChangePct > 0);
            int down = valid.Count(x => x.ChangePct < 0);
            int flat = valid.Count - up - down;
            _breadthTrack.IsVisible = valid.Count > 0;
            _breadthTrack.ColumnDefinitions[0].Width = new GridLength(up, GridUnitType.Star);
            _breadthTrack.ColumnDefinitions[1].Width = new GridLength(flat, GridUnitType.Star);
            _breadthTrack.ColumnDefinitions[2].Width = new GridLength(down, GridUnitType.Star);
            if (valid.Count == 0)
            {
                _breadthTxt.Text = note.Length > 0 ? note : "暂无完整涨跌数据";
            }
            else
            {
                string measure = _mode == "cross" ? "美股日涨跌 / 加密 24 小时"
                    : $"{(_mode == "us" ? "日均值" : "24 小时均值")} {valid.Average(x => x.ChangePct):+0.00;-0.00;0.00}%";
                _breadthTxt.Text = $"样本 {valid.Count}/{tiles.Count}   涨 {up}   平 {flat}   跌 {down}   {measure}  {note}".TrimEnd();
            }

            static void SetLeader(Button button, string title, HeatmapTile? tile)
            {
                button.IsEnabled = tile != null;
                button.Tag = tile;
                button.Content = tile == null ? $"{title} —" : $"{title} {tile.Symbol} {tile.ChangePct:+0.00;-0.00;0.00}%";
            }
            SetLeader(_topGainChip, "领涨", up > 0 ? valid.MaxBy(x => x.ChangePct) : null);
            SetLeader(_topLossChip, "领跌", down > 0 ? valid.MinBy(x => x.ChangePct) : null);
        }

        public void ApplyContext(string market, string symbol, string interval)
        {
            RenderHeatmap(new(), "正在加载行情…");
            _ = RefreshAsync(true);
        }
        public void OnCrosshairTime(long? timestampSec) { }

        public async Task RefreshAsync(bool silent = false)
        {
            int version = ++_refreshVersion;
            var ttl = silent ? TimeSpan.FromSeconds(10) : TimeSpan.Zero;
            var stock = _host.Channel("tradfi");
            var crypto = _host.Channel("crypto");
            var batches = await Task.WhenAll(GetActiveSpecs().GroupBy(x => x.Market)
                .Select(g => QuoteBatch.LoadAsync(_host, g.Key, _mode == "us" && !stock.Explicit
                    ? g.Select(x => x.Symbol).Concat(MemberSymbols) : g.Select(x => x.Symbol), ttl)));
            if (version != _refreshVersion || _mode != "crypto" && stock != _host.Channel("tradfi") ||
                _mode != "us" && crypto != _host.Channel("crypto")) return;
            var data = new Dictionary<string, (double, double)>(StringComparer.OrdinalIgnoreCase);
            // 指定券商逐标的查询时，复用同渠道的常驻快照，避免额外发出多批盘口请求。
            bool cached = false;
            if (_mode == "us" && stock.Explicit && _host.Resident is { } resident)
                foreach (var symbol in MemberSymbols)
                {
                    var book = resident.CachedBook(stock, symbol);
                    if (book.ValueKind == JsonValueKind.Object && !QuoteDisplay.IsOffline(book) &&
                        QuoteDisplay.LastTrade(book) is > 0 and double px && QuoteDisplay.BookChange(book) is double pct)
                    {
                        data[symbol] = (px, pct);
                        cached = true;
                    }
                }
            foreach (var batch in batches)
                foreach (var (symbol, q) in batch.Quotes)
                    if (q.Px > 0 && q.Pct is double pct) data[symbol] = (q.Px, pct);
            string note = batches.All(x => !x.Available) ? "行情更新失败" : cached || batches.Any(x => x.FromCache) ? "缓存" : "";
            RenderHeatmap(data, note);
        }

        public void Dispose() => _refreshVersion++;
    }
}

