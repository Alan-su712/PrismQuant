using System.Text.Json;
using Avalonia;
using Avalonia.Controls;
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
        ("tape", "逐笔成交 Tape"),
        ("heatmap", "板块热力扫描"),
    ];

    private static readonly (string Id, string Label)[] Presets =
    [
        ("us_options_desk", "美股盘口与期权"),
        ("crypto_microstructure", "加密微结构订单流"),
        ("multi_timeframe", "多周期三图联动"),
        ("sector_scanner", "板块热力扫描"),
    ];

    private readonly WorkstationHost _host;
    private readonly TilingWorkspaceHost _tiling;
    private readonly Dictionary<string, Button> _presetBtns = new(StringComparer.OrdinalIgnoreCase);
    private readonly TextBox _quickSymBox;
    private readonly ComboBox _quickGroupBox;
    private readonly DispatcherTimer _liveTimer = new() { Interval = TimeSpan.FromSeconds(5) };
    private bool _refreshInFlight;

    public MarketTerminalView(WorkstationHost host)
    {
        _host = host;

        var root = new Grid
        {
            RowDefinitions = new RowDefinitions("38,*"),
            Margin = new Thickness(10, 6, 10, 6),
        };

        // ─── 顶部 38px Apple macOS Pro 分段工具栏（遵循 DESIGN.md：沉底微槽 + 克制留白，零厚重边框与粉蓝块） ─
        var barGrid = new Grid
        {
            ColumnDefinitions = new ColumnDefinitions("Auto,*,Auto"),
            Margin = new Thickness(0, 0, 0, 6),
            VerticalAlignment = VerticalAlignment.Center,
        };

        var segTrack = new Border { Classes = { "apple-seg-track" }, VerticalAlignment = VerticalAlignment.Center };
        var presetSp = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 2, VerticalAlignment = VerticalAlignment.Center };
        foreach (var (pid, plabel) in Presets)
        {
            string captured = pid;
            var btn = new Button
            {
                Content = plabel,
                Classes = { "apple-seg" },
            };
            btn.Click += (_, _) =>
            {
                MotionEngine.PlayTactileSpring(btn);
                _tiling.SwitchPreset(captured);
                MotionEngine.PlayTabCrossFade(_tiling);
            };
            _presetBtns[pid] = btn;
            presetSp.Children.Add(btn);
        }
        segTrack.Child = presetSp;
        Grid.SetColumn(segTrack, 0);
        barGrid.Children.Add(segTrack);

        // 右侧：极简色标组 + 一体化回车广播搜索胶囊 + 克制图标化重置与下单入口
        var rightSp = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 6, VerticalAlignment = VerticalAlignment.Center };

        _quickGroupBox = UiFactory.MakeCombo(
        [
            ("● A 蓝组", "Blue"),
            ("● B 绿组", "Green"),
            ("● C 琥珀", "Amber"),
            ("● D 紫组", "Purple"),
        ], width: 92, defaultIndex: 0);
        _quickGroupBox.VerticalAlignment = VerticalAlignment.Center;

        _quickSymBox = new TextBox
        {
            Width = 176,
            Height = 28,
            MinHeight = 28,
            FontSize = 11.5,
            Watermark = "输入代码回车广播 (TSLA/BTC)",
            Padding = new Thickness(9, 4),
            VerticalAlignment = VerticalAlignment.Center,
        };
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
            FontSize = 11.5,
            Padding = new Thickness(10, 4),
        };
        btnReset.Click += (_, _) =>
        {
            MotionEngine.PlayTactileSpring(btnReset);
            _tiling.ResetCurrentPreset();
            MotionEngine.PlayTabCrossFade(_tiling);
            _host.Toast("当前工作区布局已重置为默认模板");
        };

        var btnFullOrder = new Button
        {
            Content = "完整下单 →",
            Classes = { "ghost" },
            FontSize = 11.5,
            Padding = new Thickness(10, 4),
        };
        btnFullOrder.Click += (_, _) =>
        {
            MotionEngine.PlayTactileSpring(btnFullOrder);
            _host.Navigate("trade");
        };

        rightSp.Children.Add(_quickGroupBox);
        rightSp.Children.Add(_quickSymBox);
        rightSp.Children.Add(btnReset);
        rightSp.Children.Add(btnFullOrder);
        Grid.SetColumn(rightSp, 2);
        barGrid.Children.Add(rightSp);

        Grid.SetRow(barGrid, 0);
        root.Children.Add(barGrid);

        // ─── 二叉树平铺停靠工作区本体 ────────────────────────────────────────
        _tiling = new TilingWorkspaceHost(_host.LinkBroker, CreateModule, ModuleCatalog);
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
        AttachedToVisualTree += (_, _) => _liveTimer.Start();
        DetachedFromVisualTree += (_, _) => _liveTimer.Stop();
    }

    private void BroadcastQuickSymbol()
    {
        string raw = (_quickSymBox.Text ?? string.Empty).Trim().ToUpperInvariant();
        if (string.IsNullOrEmpty(raw)) return;
        string gTag = UiFactory.GetComboTag(_quickGroupBox, "Blue");
        LinkGroup grp = Enum.TryParse<LinkGroup>(gTag, true, out var parsedG) ? parsedG : LinkGroup.Blue;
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
        foreach (var (pid, btn) in _presetBtns)
        {
            bool on = string.Equals(pid, activeId, StringComparison.OrdinalIgnoreCase);
            UiFactory.SetExclusiveClass(btn, "apple-seg-active", "apple-seg", on);
        }
    }

    public Task RefreshAsync(bool silent = false) => _tiling.RefreshAllPanesAsync(silent);

    public void Dispose()
    {
        _liveTimer.Stop();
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
                FontSize = 10.5,
                Classes = { "mono", "muted" },
                VerticalAlignment = VerticalAlignment.Center,
                TextTrimming = TextTrimming.CharacterEllipsis,
            };
            _chart.HoverOhlcChanged += txt => _ohlcTxt.Text = string.IsNullOrWhiteSpace(txt) ? $"{_symbol} · {_interval}" : txt;

            var g = new Grid { RowDefinitions = new RowDefinitions("26,*") };
            var strip = new Grid
            {
                ColumnDefinitions = new ColumnDefinitions("Auto,*,Auto"),
                Margin = new Thickness(6, 2, 6, 0),
            };

            var itvSp = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 2, VerticalAlignment = VerticalAlignment.Center };
            foreach (string itv in Intervals)
            {
                string cap = itv;
                var b = new Button
                {
                    Content = cap,
                    Classes = { "apple-seg" },
                    FontSize = 10.5,
                    Padding = new Thickness(7, 1.5),
                };
                b.Click += (_, _) =>
                {
                    MotionEngine.PlayTactileSpring(b);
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

            var indSp = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 3, VerticalAlignment = VerticalAlignment.Center };
            indSp.Children.Add(MakeIndBtn("BOLL", () => _chart.ShowBoll = !_chart.ShowBoll));
            indSp.Children.Add(MakeIndBtn("MACD", () => _chart.ShowMacd = !_chart.ShowMacd));
            indSp.Children.Add(MakeIndBtn("RSI", () => _chart.ShowRsi = !_chart.ShowRsi));
            Grid.SetColumn(indSp, 2);
            strip.Children.Add(indSp);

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
                FontSize = 9.5,
                Padding = new Thickness(5, 1),
                CornerRadius = new CornerRadius(4),
                BorderThickness = new Thickness(0),
                Background = Brushes.Transparent,
                Cursor = new Cursor(StandardCursorType.Hand),
            };
            btn.Click += (_, _) =>
            {
                on = !on;
                btn.Classes.Set("accent", on);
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
            _ohlcTxt.Text = $"{_symbol} · {_interval}";
            _ = LoadCandlesAsync(silent: false);
        }

        public void OnCrosshairTime(long? timestampSec) { }

        public Task RefreshAsync(bool silent = false) => LoadCandlesAsync(silent);

        private async Task LoadCandlesAsync(bool silent)
        {
            int seq = Interlocked.Increment(ref _loadSeq);
            string url = $"/api/terminal/klines?market={Uri.EscapeDataString(_market)}&symbol={Uri.EscapeDataString(_symbol)}&interval={Uri.EscapeDataString(_interval)}&limit=500";
            string sharedKey = BackgroundWarmupService.KlineCacheKey(_market, _symbol, _interval);

            bool hydratedFromCache = false;
            if (!silent)
            {
                if (DesktopCacheService.TryGet(sharedKey, out var sharedData, out _, TimeSpan.FromHours(12)))
                {
                    var cBars = ParseBars(sharedData);
                    if (cBars.Count > 0)
                    {
                        hydratedFromCache = true;
                        Dispatcher.UIThread.Post(() =>
                        {
                            _chart.SetLoading(false);
                            _chart.SetCandles(cBars, resetViewport: true);
                        });
                    }
                }
                else if (_host.Api.TryGetCachedGet(url, out var cachedData, out _, TimeSpan.FromHours(6)))
                {
                    var cBars = ParseBars(cachedData);
                    if (cBars.Count > 0)
                    {
                        hydratedFromCache = true;
                        Dispatcher.UIThread.Post(() =>
                        {
                            _chart.SetLoading(false);
                            _chart.SetCandles(cBars, resetViewport: true);
                        });
                    }
                }
                if (!hydratedFromCache)
                    Dispatcher.UIThread.Post(() => _chart.SetLoading(true, $"加载 {_symbol} {_interval}…"));
            }

            try
            {
                var res = await _host.Api.GetSwrAsync(url, TimeSpan.FromSeconds(10), forceNetwork: silent || !hydratedFromCache, suppressAuthEvent: true, timeoutSec: 15);
                if (seq != _loadSeq) return;
                if (!res.Ok)
                {
                    if (!hydratedFromCache)
                        Dispatcher.UIThread.Post(() =>
                        {
                            _chart.SetLoading(false);
                            _ohlcTxt.Text = $"{_symbol} · 加载失败 ({res.Error})";
                        });
                    return;
                }
                var bars = ParseBars(res.Data);
                if (bars.Count > 0)
                {
                    DesktopCacheService.Set(sharedKey, res.Data);
                    Dispatcher.UIThread.Post(() =>
                    {
                        _chart.SetLoading(false);
                        if (silent || hydratedFromCache) _chart.MergeSyncedCandles(bars);
                        else _chart.SetCandles(bars, resetViewport: true);
                    });
                }
                else
                {
                    Dispatcher.UIThread.Post(() =>
                    {
                        _chart.SetLoading(false);
                        if (!hydratedFromCache) _ohlcTxt.Text = $"{_symbol} · {_interval} 暂无历史 K 线";
                    });
                }
            }
            catch
            {
                if (seq == _loadSeq)
                    Dispatcher.UIThread.Post(() => _chart.SetLoading(false));
            }
        }

        private static List<CandleBar> ParseBars(JsonElement root)
        {
            var list = new List<CandleBar>(256);
            var ko = root.GetObj("klines");
            if (ko.ValueKind != JsonValueKind.Object) ko = root;
            var arr = ko.GetArr("candles", "bars", "klines");
            if (arr.Count == 0)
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

        public void Dispose() { }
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
        private readonly Dictionary<string, (double Px, double Pct)> _quotes = new(StringComparer.OrdinalIgnoreCase);
        private string _activeMkt;
        private readonly Action<string> _watchChangedHandler;

        public string ModuleKind => "watchlist";
        public Control View { get; }

        public WatchlistPaneModule(WorkstationHost host, WorkspaceLayoutNode leaf)
        {
            _host = host;
            _leaf = leaf;
            _activeMkt = string.Equals(leaf.Market, "crypto", StringComparison.OrdinalIgnoreCase) ? "crypto" : "tradfi";

            var root = new Grid { RowDefinitions = new RowDefinitions("30,30,*"), Margin = new Thickness(5, 4, 5, 4) };

            // 顶部 Apple 分段槽 + 快速添加自选按钮
            var topBar = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*,Auto"), Margin = new Thickness(0, 0, 0, 3) };
            var segTrack = new Border { Classes = { "apple-seg-track" }, VerticalAlignment = VerticalAlignment.Center };
            var tabs = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 2, VerticalAlignment = VerticalAlignment.Center };
            _btnUs = new Button { Content = "美股", Classes = { "apple-seg" }, FontSize = 11, Padding = new Thickness(10, 2) };
            _btnCrypto = new Button { Content = "加密", Classes = { "apple-seg" }, FontSize = 11, Padding = new Thickness(10, 2) };
            _btnUs.Click += (_, _) => { _activeMkt = "tradfi"; UpdateTabStyle(); RenderRows(); MotionEngine.PlayTactileSpring(_btnUs); _ = RefreshAsync(true); };
            _btnCrypto.Click += (_, _) => { _activeMkt = "crypto"; UpdateTabStyle(); RenderRows(); MotionEngine.PlayTactileSpring(_btnCrypto); _ = RefreshAsync(true); };
            tabs.Children.Add(_btnUs);
            tabs.Children.Add(_btnCrypto);
            segTrack.Child = tabs;
            Grid.SetColumn(segTrack, 0);
            topBar.Children.Add(segTrack);

            var btnAdd = new Button
            {
                Content = "+ 添加",
                Classes = { "ghost" },
                FontSize = 10.5,
                Padding = new Thickness(8, 2),
                VerticalAlignment = VerticalAlignment.Center,
            };
            ToolTip.SetTip(btnAdd, "添加自定义代码到自选列表（也支持在任意行上鼠标右键管理）");
            btnAdd.Click += async (_, _) => await PromptAddSymbolAsync();
            Grid.SetColumn(btnAdd, 2);
            topBar.Children.Add(btnAdd);
            Grid.SetRow(topBar, 0);
            root.Children.Add(topBar);

            _filterBox = new TextBox
            {
                Watermark = "过滤或右键自定义自选…",
                FontSize = 11,
                Height = 25,
                MinHeight = 25,
                Padding = new Thickness(8, 2),
                Margin = new Thickness(0, 1, 0, 3),
            };
            _filterBox.TextChanged += (_, _) => RenderRows();
            Grid.SetRow(_filterBox, 1);
            root.Children.Add(_filterBox);

            _grid = new SkiaMarketGrid();
            _grid.SetColumns(
                new MarketGridColumn("代码", 0, 0.27f, GridColKind.Symbol),
                new MarketGridColumn("名称", 0, 0.21f),
                new MarketGridColumn("最新", 0, 0.27f, GridColKind.Numeric),
                new MarketGridColumn("涨跌", 0, 0.25f, GridColKind.Pnl));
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
            var box = new TextBox
            {
                Watermark = _activeMkt == "crypto" ? "输入币对如 SUIUSDT / PEPEUSDT" : "输入美股代码如 PLTR / COIN / SMH",
                FontSize = 12,
            };
            var chkPin = new CheckBox { Content = "同时固定置顶到自选顶部", IsChecked = false, FontSize = 11.5 };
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
                    Spacing = 10,
                    Children =
                    {
                        new TextBlock { Text = _activeMkt == "crypto" ? "添加加密自选标的" : "添加美股自选标的", FontSize = 13.5, FontWeight = FontWeight.SemiBold },
                        box,
                        chkPin,
                        new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8, HorizontalAlignment = HorizontalAlignment.Right, Children = { btnCancel, btnOk } },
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
            if (_leaf.LinkGroup != LinkGroup.None)
                _host.LinkBroker.PublishSymbol(_leaf.LinkGroup, row.Market, row.Symbol, _leaf.PaneId);
            else
                _host.LinkBroker.PublishSymbol(LinkGroup.Blue, row.Market, row.Symbol, _leaf.PaneId);
        }

        private void UpdateTabStyle()
        {
            UiFactory.SetExclusiveClass(_btnUs, "apple-seg-active", "apple-seg", _activeMkt == "tradfi");
            UiFactory.SetExclusiveClass(_btnCrypto, "apple-seg-active", "apple-seg", _activeMkt == "crypto");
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
                string pctTxt = "--";
                if (_quotes.TryGetValue(sym, out var qt) && qt.Px > 0)
                {
                    pxTxt = qt.Px >= 1000 ? $"{qt.Px:N1}" : $"{qt.Px:N2}";
                    pctTxt = $"{(qt.Pct >= 0 ? "+" : "")}{qt.Pct:F2}%";
                }
                string disp = entry.Pinned ? $"★ {sym}" : sym;
                rows.Add(new WatchRow(_activeMkt, sym, disp, name, pxTxt, pctTxt, entry.Pinned));
            }
            _grid.SetRows(rows, r => [r.DisplayCode, r.Name, r.Price, r.ChangePct]);
        }

        public void ApplyContext(string market, string symbol, string interval)
        {
            string nextMkt = string.Equals(market, "crypto", StringComparison.OrdinalIgnoreCase) ? "crypto" : "tradfi";
            if (_activeMkt != nextMkt)
            {
                _activeMkt = nextMkt;
                UpdateTabStyle();
                RenderRows();
            }
            _ = RefreshAsync(true);
        }

        public void OnCrosshairTime(long? timestampSec) { }

        public async Task RefreshAsync(bool silent = false)
        {
            var src = WatchlistService.GetOrdered(_activeMkt);
            using var gate = new SemaphoreSlim(4, 4);
            var tasks = src.Select(async item =>
            {
                await gate.WaitAsync();
                try
                {
                    string url = $"/api/terminal/book-trades?market={Uri.EscapeDataString(_activeMkt)}&symbol={Uri.EscapeDataString(item.Symbol)}";
                    var res = await _host.Api.GetSwrAsync(url, TimeSpan.FromSeconds(6), forceNetwork: false, suppressAuthEvent: true, timeoutSec: 8);
                    if (!res.Ok) return;
                    var book = res.Data.GetObj("book");
                    if (book.ValueKind != JsonValueKind.Object) book = res.Data;
                    double px = book.GetDouble("last_price", "mid_price") ?? 0;
                    double pct = book.GetObj("day_stats").GetDouble("net_pct") ?? book.GetDouble("change_pct") ?? 0;
                    if (px > 0) _quotes[item.Symbol] = (px, pct);
                }
                catch { }
                finally { gate.Release(); }
            });
            await Task.WhenAll(tasks);
            Dispatcher.UIThread.Post(RenderRows);
        }

        public void Dispose()
        {
            WatchlistService.WatchlistChanged -= _watchChangedHandler;
        }
    }

    // =========================================================================
    // 模块 3：L1/L2 DOM 深度盘口 + 内嵌实时逐笔 Tape + 极速模拟下单面板（彻底消除底部大片留白）
    // =========================================================================
    private sealed class OrderbookPaneModule : IWorkspacePaneModule
    {
        private sealed record BookRow(string Side, string Price, string Size, double DepthPct, int Dir);
        private sealed record MiniTapeRow(string Time, string Side, string Price, string Qty, int Dir);

        private readonly WorkstationHost _host;
        private readonly TextBlock _hdrTxt;
        private readonly TextBlock _spreadTxt;
        private readonly SkiaMarketGrid _grid;
        private readonly Border _bidBar;
        private readonly Border _askBar;
        private readonly TextBlock _bidPctTxt;
        private readonly TextBlock _askPctTxt;
        private readonly SkiaMarketGrid _tapeGrid;
        private readonly TextBox _notionalBox;
        private string _market;
        private string _symbol;
        private double _lastRefPx;
        private bool _submitting;

        public string ModuleKind => "orderbook";
        public Control View { get; }

        public OrderbookPaneModule(WorkstationHost host, WorkspaceLayoutNode leaf)
        {
            _host = host;
            _market = leaf.Market;
            _symbol = leaf.Symbol;

            // 5 行紧凑自适应布局：顶栏 / 盘口表(定高紧贴) / 买卖力量条 / 逐笔成交(* 填满全部剩余高度) / 极速模拟下单条
            var g = new Grid { RowDefinitions = new RowDefinitions("24,Auto,Auto,*,Auto"), Margin = new Thickness(6, 4, 6, 6) };

            var top = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
            _hdrTxt = new TextBlock { Text = $"{_symbol} 盘口", FontSize = 11.5, FontWeight = FontWeight.SemiBold, VerticalAlignment = VerticalAlignment.Center };
            _spreadTxt = new TextBlock { Text = "点差 --", FontSize = 10.5, Classes = { "muted" }, VerticalAlignment = VerticalAlignment.Center };
            Grid.SetColumn(_hdrTxt, 0);
            Grid.SetColumn(_spreadTxt, 1);
            top.Children.Add(_hdrTxt);
            top.Children.Add(_spreadTxt);
            Grid.SetRow(top, 0);
            g.Children.Add(top);

            _grid = new SkiaMarketGrid { AllowSort = false, Height = _market == "crypto" ? 260 : 148, EmptyText = "拉取盘口中…" };
            _grid.SetColumns(
                new MarketGridColumn("档位", 0, 0.30f),
                new MarketGridColumn("委托价", 0, 0.36f, GridColKind.Numeric),
                new MarketGridColumn("挂单量", 0, 0.34f, GridColKind.Numeric));
            Grid.SetRow(_grid, 1);
            g.Children.Add(_grid);

            // 买卖力量双向对比条
            var ratioPanel = new StackPanel { Spacing = 3, Margin = new Thickness(0, 6, 0, 6) };
            var lblRow = new Grid { ColumnDefinitions = new ColumnDefinitions("*,*") };
            _bidPctTxt = new TextBlock { Text = "买盘 50%", FontSize = 10, Foreground = new SolidColorBrush(Color.Parse("#22C55E")) };
            _askPctTxt = new TextBlock { Text = "卖盘 50%", FontSize = 10, Foreground = new SolidColorBrush(Color.Parse("#EF4444")), HorizontalAlignment = HorizontalAlignment.Right };
            Grid.SetColumn(_bidPctTxt, 0);
            Grid.SetColumn(_askPctTxt, 1);
            lblRow.Children.Add(_bidPctTxt);
            lblRow.Children.Add(_askPctTxt);

            var barGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("50*,50*"), Height = 5 };
            _bidBar = new Border { Background = new SolidColorBrush(Color.Parse("#22C55E")), CornerRadius = new CornerRadius(3, 0, 0, 3) };
            _askBar = new Border { Background = new SolidColorBrush(Color.Parse("#EF4444")), CornerRadius = new CornerRadius(0, 3, 3, 0) };
            Grid.SetColumn(_bidBar, 0);
            Grid.SetColumn(_askBar, 1);
            barGrid.Children.Add(_bidBar);
            barGrid.Children.Add(_askBar);
            ratioPanel.Children.Add(lblRow);
            ratioPanel.Children.Add(barGrid);
            Grid.SetRow(ratioPanel, 2);
            g.Children.Add(ratioPanel);

            // 中段：实时逐笔成交 Tape（自动撑满全部剩余空间，零留白！）
            var tapeWrap = new Grid { RowDefinitions = new RowDefinitions("22,*"), Margin = new Thickness(0, 2, 0, 6) };
            tapeWrap.Children.Add(new TextBlock { Text = "实时逐笔成交 (Tape)", FontSize = 11, FontWeight = FontWeight.SemiBold, Classes = { "muted" }, VerticalAlignment = VerticalAlignment.Center });
            _tapeGrid = new SkiaMarketGrid { AllowSort = false, EmptyText = "等待当前时段逐笔成交…" };
            _tapeGrid.SetColumns(
                new MarketGridColumn("时间", 0, 0.28f),
                new MarketGridColumn("方向", 0, 0.18f, GridColKind.Badge),
                new MarketGridColumn("成交价", 0, 0.30f, GridColKind.Numeric),
                new MarketGridColumn("量", 0, 0.24f, GridColKind.Numeric));
            Grid.SetRow(_tapeGrid, 1);
            tapeWrap.Children.Add(_tapeGrid);
            Grid.SetRow(tapeWrap, 3);
            g.Children.Add(tapeWrap);

            // 底部：紧凑极速模拟下单面板（严格锁定 PAPER 模拟盘，安全零误触实盘）
            var ticket = new Border
            {
                CornerRadius = new CornerRadius(8),
                Padding = new Thickness(8, 7),
                BorderThickness = new Thickness(1),
                [!Border.BorderBrushProperty] = UiFactory.DynRes("BorderSubtleBrush"),
                [!Border.BackgroundProperty] = UiFactory.DynRes("SurfaceBgAltBrush"),
            };
            var tSp = new StackPanel { Spacing = 6 };
            var tHdr = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
            tHdr.Children.Add(new TextBlock { Text = "极速模拟下单 (PAPER)", FontSize = 10.5, FontWeight = FontWeight.SemiBold, VerticalAlignment = VerticalAlignment.Center });
            var btnFull = new Button
            {
                Content = "完整下单票 →",
                FontSize = 10,
                Padding = new Thickness(7, 2),
                CornerRadius = new CornerRadius(5),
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
                FontSize = 11,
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
                Content = "模拟买入 / 做多",
                FontSize = 11,
                FontWeight = FontWeight.SemiBold,
                Padding = new Thickness(0, 6),
                CornerRadius = new CornerRadius(6),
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
                Content = "模拟卖出 / 做空",
                FontSize = 11,
                FontWeight = FontWeight.SemiBold,
                Padding = new Thickness(0, 6),
                CornerRadius = new CornerRadius(6),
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

            View = g;
        }

        private Button MakeAmtChip(string label, string val, int col)
        {
            var b = new Button
            {
                Content = label,
                FontSize = 10,
                Padding = new Thickness(6, 2),
                CornerRadius = new CornerRadius(5),
                Cursor = new Cursor(StandardCursorType.Hand),
            };
            b.Click += (_, _) => _notionalBox.Text = val;
            Grid.SetColumn(b, col);
            return b;
        }

        private async Task QuickPaperOrderAsync(string side)
        {
            if (_submitting) return;
            if (!double.TryParse(_notionalBox.Text, out double amt) || amt <= 0)
            {
                _host.Toast("请输入有效的模拟下单金额", "warn");
                return;
            }
            _submitting = true;
            try
            {
                var res = await _host.Api.PostAsync("/api/terminal/order", new
                {
                    market = _market,
                    symbol = _symbol,
                    side,
                    order_type = "MARKET",
                    size_mode = "usd",
                    amount = amt,
                    limit_price = _lastRefPx > 0 ? (double?)_lastRefPx : null,
                    tif = "GTC",
                    mode = "paper",
                });
                if (res.Ok && res.Data.GetBool("ok", true))
                    _host.Toast($"模拟盘已提交：{side} {_symbol} ${amt:N0}");
                else
                    _host.Toast($"下单返回：{(res.Ok ? res.Data.GetStr("error", "message") : res.Error)}", "warn");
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
            _hdrTxt.Text = $"{_symbol} 盘口";
            _grid.Height = _market == "crypto" ? 260 : 148;
            _ = RefreshAsync(false);
        }

        public void OnCrosshairTime(long? timestampSec) { }

        public async Task RefreshAsync(bool silent = false)
        {
            string url = $"/api/terminal/book-trades?market={Uri.EscapeDataString(_market)}&symbol={Uri.EscapeDataString(_symbol)}";
            var res = await _host.Api.GetSwrAsync(url, TimeSpan.FromSeconds(3), forceNetwork: silent, suppressAuthEvent: true, timeoutSec: 8);
            if (!res.Ok) return;

            var book = res.Data.GetObj("book");
            if (book.ValueKind != JsonValueKind.Object) book = res.Data;
            var asks = book.GetArr("asks");
            var bids = book.GetArr("bids");
            var rows = new List<BookRow>();
            bool isL1Nbbo = string.Equals(book.GetStr("depth_mode"), "l1_nbbo", StringComparison.OrdinalIgnoreCase)
                || (_market == "tradfi" && asks.Count <= 1 && bids.Count <= 1);

            double sumAsk = 0, sumBid = 0;

            if (!isL1Nbbo && (asks.Count > 0 || bids.Count > 0))
            {
                double maxQty = 1e-6;
                foreach (var lv in asks.Take(6)) { double q = ExtractQty(lv); sumAsk += q; if (q > maxQty) maxQty = q; }
                foreach (var lv in bids.Take(6)) { double q = ExtractQty(lv); sumBid += q; if (q > maxQty) maxQty = q; }

                var askList = asks.Take(5).Reverse().ToList();
                for (int i = 0; i < askList.Count; i++)
                {
                    double p = ExtractPrice(askList[i]);
                    double q = ExtractQty(askList[i]);
                    rows.Add(new BookRow($"卖{askList.Count - i}", p > 0 ? p.ToString("N2") : "--", q.ToString("N3"), Math.Clamp(q / maxQty * 100.0, 5, 100), -1));
                }
                var bidList = bids.Take(5).ToList();
                for (int i = 0; i < bidList.Count; i++)
                {
                    double p = ExtractPrice(bidList[i]);
                    double q = ExtractQty(bidList[i]);
                    rows.Add(new BookRow($"买{i + 1}", p > 0 ? p.ToString("N2") : "--", q.ToString("N3"), Math.Clamp(q / maxQty * 100.0, 5, 100), 1));
                }
            }
            else
            {
                double bAsk = book.GetDouble("ask", "best_ask", "ask_price") ?? (asks.Count > 0 ? ExtractPrice(asks[0]) : 0);
                double bBid = book.GetDouble("bid", "best_bid", "bid_price") ?? (bids.Count > 0 ? ExtractPrice(bids[0]) : 0);
                double aSz = book.GetDouble("ask_size") ?? (asks.Count > 0 ? ExtractQty(asks[0]) : 0);
                double bSz = book.GetDouble("bid_size") ?? (bids.Count > 0 ? ExtractQty(bids[0]) : 0);
                double last = book.GetDouble("last_price", "mid_price") ?? (bAsk > 0 ? bAsk : bBid);
                sumAsk = aSz; sumBid = bSz;
                if (last > 0) _lastRefPx = last;
                double tot = Math.Max(1.0, aSz + bSz);
                if (bAsk > 0) rows.Add(new BookRow("卖一 Ask", bAsk.ToString("N2"), aSz > 0 ? $"{aSz:N0} 股" : "--", Math.Clamp(aSz / tot * 100.0, 8, 100), -1));
                if (last > 0) rows.Add(new BookRow("最新 Last", last.ToString("N2"), book.GetStrOr("exchange", "US"), 0, 0));
                if (bBid > 0) rows.Add(new BookRow("买一 Bid", bBid.ToString("N2"), bSz > 0 ? $"{bSz:N0} 股" : "--", Math.Clamp(bSz / tot * 100.0, 8, 100), 1));
                var ds = book.GetObj("day_stats");
                double dVol = ds.GetDouble("volume") ?? 0;
                if (dVol > 0) rows.Add(new BookRow("日成交量", dVol >= 1e6 ? $"{dVol / 1e6:F2}M" : $"{dVol:N0}", "日内", 0, 0));
            }

            // 同步解析内嵌逐笔成交 Tape（零额外请求！）
            var trades = book.GetArr("recent_trades", "trades");
            if (trades.Count == 0) trades = res.Data.GetArr("trades", "recent_trades");
            var tapeRows = new List<MiniTapeRow>(24);
            foreach (var tr in trades.Take(22))
            {
                string sideRaw = tr.GetStr("side", "dir").ToLowerInvariant();
                bool isBuy = sideRaw is "buy" or "b" or "bid" || tr.GetBool("is_buyer_maker", false) == false;
                double px = tr.GetDouble("price", "px", "p") ?? 0;
                double qty = tr.GetDouble("amount", "qty", "size", "q") ?? 0;
                string ts = tr.GetStr("time", "ts");
                if (ts.Length > 8 && ts.Contains('T')) ts = ts[(ts.IndexOf('T') + 1)..Math.Min(ts.Length, ts.IndexOf('T') + 9)];
                if (string.IsNullOrWhiteSpace(ts)) ts = DateTime.Now.ToString("HH:mm:ss");
                if (px > 0) _lastRefPx = px;
                tapeRows.Add(new MiniTapeRow(ts, isBuy ? "主买" : "主卖", px > 0 ? px.ToString("N2") : "--", qty >= 100 ? $"{qty:N0}" : $"{qty:N3}", isBuy ? 1 : -1));
            }

            double? spreadBps = book.GetDouble("spread_bps");
            double bestAsk = asks.Count > 0 ? ExtractPrice(asks[0]) : (book.GetDouble("ask", "best_ask", "ask_price") ?? 0);
            double bestBid = bids.Count > 0 ? ExtractPrice(bids[0]) : (book.GetDouble("bid", "best_bid", "bid_price") ?? 0);
            string spreadLabel = spreadBps.HasValue && spreadBps.Value > 0
                ? $"点差 {spreadBps.Value:F2} bps"
                : (bestAsk > 0 && bestBid > 0
                    ? $"点差 {((bestAsk - bestBid) / ((bestAsk + bestBid) * 0.5) * 10000):F2} bps"
                    : "L1/L2 实时");
            int bidPct = (sumAsk + sumBid) > 1e-6 ? Math.Clamp((int)Math.Round(sumBid / (sumAsk + sumBid) * 100.0), 5, 95) : 50;

            Dispatcher.UIThread.Post(() =>
            {
                _spreadTxt.Text = spreadLabel;
                _grid.Height = isL1Nbbo ? Math.Max(110, 30 + rows.Count * 29) : 265;
                _grid.SetRows(rows, r => [r.Side, r.Price, r.Size], r => (r.DepthPct, r.Dir));
                _bidPctTxt.Text = $"买盘 {bidPct}%";
                _askPctTxt.Text = $"卖盘 {100 - bidPct}%";
                if (_bidBar.Parent is Grid bg && bg.ColumnDefinitions.Count == 2)
                {
                    bg.ColumnDefinitions[0].Width = new GridLength(bidPct, GridUnitType.Star);
                    bg.ColumnDefinitions[1].Width = new GridLength(100 - bidPct, GridUnitType.Star);
                }
                _tapeGrid.SetRows(tapeRows, r => [r.Time, r.Side, r.Price, r.Qty], r => (24, r.Dir));
            });
        }

        private static double ExtractPrice(JsonElement lv)
        {
            if (lv.ValueKind == JsonValueKind.Array && lv.GetArrayLength() >= 2)
                return lv[0].ValueKind == JsonValueKind.Number ? lv[0].GetDouble() : (double.TryParse(lv[0].GetString(), out var d) ? d : 0);
            return lv.GetDouble("price", "px", "p") ?? 0;
        }

        private static double ExtractQty(JsonElement lv)
        {
            if (lv.ValueKind == JsonValueKind.Array && lv.GetArrayLength() >= 2)
                return lv[1].ValueKind == JsonValueKind.Number ? lv[1].GetDouble() : (double.TryParse(lv[1].GetString(), out var d) ? d : 0);
            return lv.GetDouble("size", "qty", "amount", "quantity") ?? 0;
        }

        public void Dispose() { }
    }

    // =========================================================================
    // 模块 4：美股 OPRA 真实期权链（直接复用 OptionsChainPanel，色标自动联动）
    // =========================================================================
    private sealed class OptionsPaneModule : IWorkspacePaneModule
    {
        private readonly OptionsChainPanel _panel;
        private string _symbol = "SPY";

        public string ModuleKind => "options";
        public Control View => _panel;

        public OptionsPaneModule(WorkstationHost host, WorkspaceLayoutNode leaf)
        {
            _panel = new OptionsChainPanel(host);
            _panel.ApplyTheme(!host.IsDarkTheme);
            _symbol = string.Equals(leaf.Market, "crypto", StringComparison.OrdinalIgnoreCase) ? "SPY" : leaf.Symbol;
        }

        public void ApplyContext(string market, string symbol, string interval)
        {
            if (string.Equals(market, "crypto", StringComparison.OrdinalIgnoreCase)) return;
            _symbol = symbol;
            _ = _panel.LoadAsync(_symbol, forceNetwork: false);
        }

        public void OnCrosshairTime(long? timestampSec) { }

        public Task RefreshAsync(bool silent = false) => _panel.LoadAsync(_symbol, forceNetwork: false);

        public void Dispose() => _panel.DismissTransientOverlays();
    }

    // =========================================================================
    // 模块 5：逐笔成交 Tape（实时订单流）
    // =========================================================================
    private sealed class TapePaneModule : IWorkspacePaneModule
    {
        private sealed record TapeRow(string Time, string Side, string Price, string Qty, int Dir);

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
            _grid = new SkiaMarketGrid { AllowSort = false };
            _grid.SetColumns(
                new MarketGridColumn("时间", 0, 0.28f),
                new MarketGridColumn("方向", 0, 0.18f, GridColKind.Badge),
                new MarketGridColumn("成交价", 0, 0.30f, GridColKind.Numeric),
                new MarketGridColumn("数量", 0, 0.24f, GridColKind.Numeric));
            View = new Border { Padding = new Thickness(4), Child = _grid };
        }

        public void ApplyContext(string market, string symbol, string interval)
        {
            _market = market;
            _symbol = symbol;
            _ = RefreshAsync(false);
        }

        public void OnCrosshairTime(long? timestampSec) { }

        public async Task RefreshAsync(bool silent = false)
        {
            string url = $"/api/terminal/book-trades?market={Uri.EscapeDataString(_market)}&symbol={Uri.EscapeDataString(_symbol)}";
            var res = await _host.Api.GetSwrAsync(url, TimeSpan.FromSeconds(3), forceNetwork: silent, suppressAuthEvent: true, timeoutSec: 8);
            if (!res.Ok) return;

            var book = res.Data.GetObj("book");
            var trades = book.ValueKind == JsonValueKind.Object ? book.GetArr("recent_trades", "trades") : [];
            if (trades.Count == 0) trades = res.Data.GetArr("trades", "recent_trades");
            var rows = new List<TapeRow>(32);
            foreach (var tr in trades.Take(28))
            {
                string sideRaw = tr.GetStr("side", "dir").ToLowerInvariant();
                bool isBuy = sideRaw is "buy" or "b" or "bid" || tr.GetBool("is_buyer_maker", false) == false;
                double px = tr.GetNum("price", tr.GetNum("px", tr.GetNum("p", 0)));
                double qty = tr.GetNum("amount", tr.GetNum("qty", tr.GetNum("size", tr.GetNum("q", 0))));
                string ts = tr.GetStr("time", "ts");
                if (ts.Length > 8 && ts.Contains('T')) ts = ts[(ts.IndexOf('T') + 1)..Math.Min(ts.Length, ts.IndexOf('T') + 9)];
                if (string.IsNullOrWhiteSpace(ts)) ts = DateTime.Now.ToString("HH:mm:ss");
                rows.Add(new TapeRow(ts, isBuy ? "主买" : "主卖", px > 0 ? px.ToString("N2") : "--", qty.ToString("N3"), isBuy ? 1 : -1));
            }
            Dispatcher.UIThread.Post(() =>
                _grid.SetRows(rows, r => [r.Time, r.Side, r.Price, r.Qty], r => (28, r.Dir)));
        }

        public void Dispose() { }
    }

    // =========================================================================
    // 模块 6：Apple Pro 全幅实时玻璃板块热力矩阵（美股 12 板块 / 加密 12 赛道 / 跨资产龙头）
    // - 接入真实 /api/realtime/mtm?domain=tradfi + /api/realtime/mtm?domain=crypto + /api/crypto/omni
    // - 优先秒读桌面 SWR 内存缓存零转圈；支持市场广度条 + 领涨领跌速览 + 点击联动色标组
    // =========================================================================
    private sealed class HeatmapPaneModule : IWorkspacePaneModule
    {
        private static readonly (string Symbol, string Name, string Hint, string Market)[] UsSectors =
        [
            ("XLK", "信息技术", "MSFT · AAPL", "tradfi"),
            ("SMH", "半导体芯片", "NVDA · AVGO", "tradfi"),
            ("XLC", "通信服务", "META · GOOGL", "tradfi"),
            ("XLY", "可选消费", "AMZN · TSLA", "tradfi"),
            ("XLF", "金融银行", "JPM · BRK", "tradfi"),
            ("XLV", "医疗健康", "LLY · UNH", "tradfi"),
            ("XLI", "工业航空", "CAT · GE", "tradfi"),
            ("XLE", "传统能源", "XOM · CVX", "tradfi"),
            ("XLP", "必选消费", "COST · WMT", "tradfi"),
            ("XLU", "公用事业", "NEE · SO", "tradfi"),
            ("XLRE", "房地产", "PLD · AMT", "tradfi"),
            ("GLD", "黄金避险", "现货金 ETF", "tradfi"),
        ];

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
            ("BTCUSDT", "比特币永续", "加密大盘", "crypto"),
            ("ETHUSDT", "以太坊永续", "加密二哥", "crypto"),
        ];

        private readonly WorkstationHost _host;
        private readonly WorkspaceLayoutNode _leaf;
        private string _mode = "us"; // us | crypto | cross
        private readonly Button _btnUs;
        private readonly Button _btnCr;
        private readonly Button _btnCross;
        private readonly Border _breadthUpBar = new() { Height = 5, CornerRadius = new CornerRadius(3, 0, 0, 3), Background = new SolidColorBrush(Color.Parse("#30D158")) };
        private readonly Border _breadthDnBar = new() { Height = 5, CornerRadius = new CornerRadius(0, 3, 3, 0), Background = new SolidColorBrush(Color.Parse("#FF453A")) };
        private readonly Grid _breadthTrack;
        private readonly TextBlock _breadthTxt = new() { Text = "同步实时行情…", FontSize = 11, Classes = { "muted" }, VerticalAlignment = VerticalAlignment.Center };
        private readonly Button _topGainChip;
        private readonly Button _topLossChip;
        private string _topGainSym = "NVDA", _topGainMkt = "tradfi";
        private string _topLossSym = "TLT", _topLossMkt = "tradfi";
        private readonly SkiaMarketHeatmap _heatmap;

        private JsonElement _mtmTradfi;
        private JsonElement _mtmCrypto;
        private JsonElement _cryptoOmni;
        private bool _refreshing;

        public string ModuleKind => "heatmap";
        public Control View { get; }

        public HeatmapPaneModule(WorkstationHost host, WorkspaceLayoutNode leaf)
        {
            _host = host;
            _leaf = leaf;

            var root = new Grid
            {
                RowDefinitions = new RowDefinitions("Auto,Auto,*"),
                Margin = new Thickness(10, 8, 10, 10),
            };

            // ─── 1. Apple 分段控制栏（美股 12 板块 / 加密 12 赛道 / 跨资产龙头）+ 领涨领跌速览 ─
            var bar = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*,Auto"), Margin = new Thickness(0, 0, 0, 8) };

            var segTrack = new Border { Classes = { "apple-seg-track" }, VerticalAlignment = VerticalAlignment.Center };
            var segSp = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 2 };
            _btnUs = MakeModeBtn("美股 12 板块", "us", true);
            _btnCr = MakeModeBtn("加密 12 赛道", "crypto", false);
            _btnCross = MakeModeBtn("跨资产龙头", "cross", false);
            segSp.Children.Add(_btnUs);
            segSp.Children.Add(_btnCr);
            segSp.Children.Add(_btnCross);
            segTrack.Child = segSp;
            Grid.SetColumn(segTrack, 0);
            bar.Children.Add(segTrack);

            var leaderSp = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 6, VerticalAlignment = VerticalAlignment.Center };
            _topGainChip = new Button
            {
                Content = "领涨 --",
                Classes = { "success" },
                Padding = new Thickness(9, 4),
                FontSize = 11,
            };
            _topGainChip.Click += (_, _) =>
            {
                MotionEngine.PlayTactileSpring(_topGainChip);
                BroadcastSymbol(_topGainMkt, _topGainSym);
            };
            _topLossChip = new Button
            {
                Content = "领跌 --",
                Classes = { "danger" },
                Padding = new Thickness(9, 4),
                FontSize = 11,
            };
            _topLossChip.Click += (_, _) =>
            {
                MotionEngine.PlayTactileSpring(_topLossChip);
                BroadcastSymbol(_topLossMkt, _topLossSym);
            };
            var btnRef = new Button { Content = "刷新", Classes = { "ghost" }, Padding = new Thickness(9, 4), FontSize = 11 };
            btnRef.Click += (_, _) =>
            {
                MotionEngine.PlayTactileSpring(btnRef);
                _ = RefreshAsync(silent: false);
            };
            leaderSp.Children.Add(_topGainChip);
            leaderSp.Children.Add(_topLossChip);
            leaderSp.Children.Add(btnRef);
            Grid.SetColumn(leaderSp, 2);
            bar.Children.Add(leaderSp);

            Grid.SetRow(bar, 0);
            root.Children.Add(bar);

            // ─── 2. 实时市场广度条（Apple 纤薄温度条 + 涨跌统计） ────────────────
            _breadthTrack = new Grid
            {
                ColumnDefinitions = new ColumnDefinitions("1*,1*"),
                Height = 5,
                VerticalAlignment = VerticalAlignment.Center,
                Margin = new Thickness(0, 0, 12, 0),
                Children = { _breadthUpBar },
            };
            Grid.SetColumn(_breadthDnBar, 1);
            _breadthTrack.Children.Add(_breadthDnBar);

            var breadthRow = new Grid
            {
                ColumnDefinitions = new ColumnDefinitions("180,*"),
                Margin = new Thickness(2, 0, 2, 10),
                Children = { _breadthTrack },
            };
            Grid.SetColumn(_breadthTxt, 1);
            breadthRow.Children.Add(_breadthTxt);
            Grid.SetRow(breadthRow, 1);
            root.Children.Add(breadthRow);

            // ─── 3. 100% 铺满视口的 120fps 纯 Skia 磨砂玻璃热力矩阵 ──────────────
            _heatmap = new SkiaMarketHeatmap
            {
                Columns = 4,
                CompactMode = false,
                IsLightTheme = !_host.IsDarkTheme,
                IsGlassBackdrop = true,
            };
            _heatmap.TileClicked += sym =>
            {
                var spec = GetActiveSpecs().FirstOrDefault(x => string.Equals(x.Symbol, sym, StringComparison.OrdinalIgnoreCase));
                string mkt = string.IsNullOrEmpty(spec.Market)
                    ? (sym.EndsWith("USDT", StringComparison.OrdinalIgnoreCase) ? "crypto" : "tradfi")
                    : spec.Market;
                BroadcastSymbol(mkt, sym);
            };
            _heatmap.SizeChanged += (_, e) =>
            {
                int targetCols = e.NewSize.Width < 460 ? 2 : (e.NewSize.Width < 740 ? 3 : 4);
                if (_heatmap.Columns != targetCols)
                {
                    _heatmap.Columns = targetCols;
                    _heatmap.InvalidateVisual();
                }
            };
            Grid.SetRow(_heatmap, 2);
            root.Children.Add(_heatmap);

            View = root;

            // 先用桌面内存 SWR 缓存毫秒级渲染第一帧（彻底告别空白/转圈）
            HydrateFromDesktopCache();
            RenderHeatmap();
            _ = RefreshAsync(silent: true);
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
                int oldI = _mode == "us" ? 0 : (_mode == "crypto" ? 1 : 2);
                int newI = mode == "us" ? 0 : (mode == "crypto" ? 1 : 2);
                _mode = mode;
                UiFactory.SetExclusiveClass(_btnUs, "apple-seg-active", "apple-seg", mode == "us");
                UiFactory.SetExclusiveClass(_btnCr, "apple-seg-active", "apple-seg", mode == "crypto");
                UiFactory.SetExclusiveClass(_btnCross, "apple-seg-active", "apple-seg", mode == "cross");
                MotionEngine.PlayTactileSpring(btn);
                MotionEngine.PlayTabCrossFade(_heatmap, slideX: newI >= oldI ? 14 : -14);
                RenderHeatmap();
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
            var grp = _leaf.LinkGroup == LinkGroup.None ? LinkGroup.Amber : _leaf.LinkGroup;
            _host.LinkBroker.PublishSymbol(grp, market, symbol, _leaf.PaneId);
            _host.Toast($"已同步 {symbol} 至色标联动组");
        }

        private void HydrateFromDesktopCache()
        {
            if (DesktopCacheService.TryGet("mkt_mtm_tradfi_v1", out var t, out _)) _mtmTradfi = t;
            if (DesktopCacheService.TryGet("mkt_mtm_crypto_v1", out var c, out _)) _mtmCrypto = c;
            if (DesktopCacheService.TryGet("cr_omni_binance_all", out var o, out _)) _cryptoOmni = o;
        }

        private void RenderHeatmap()
        {
            _heatmap.IsLightTheme = !_host.IsDarkTheme;

            var usSecMap = new Dictionary<string, (double Px, double Pct)>(StringComparer.OrdinalIgnoreCase);
            if (_mtmTradfi.ValueKind == JsonValueKind.Object)
            {
                var mtm = _mtmTradfi.TryGetProperty("mtm", out var mEl) && mEl.ValueKind == JsonValueKind.Object ? mEl : _mtmTradfi;
                if (mtm.TryGetProperty("sectors", out var sArr) && sArr.ValueKind == JsonValueKind.Array)
                {
                    foreach (var s in sArr.EnumerateArray())
                    {
                        string sym = s.GetStr("symbol");
                        if (!string.IsNullOrEmpty(sym))
                            usSecMap[sym] = (s.GetDbl("price"), s.GetDbl("change_pct"));
                    }
                }
                if (mtm.TryGetProperty("quotes", out var qObj) && qObj.ValueKind == JsonValueKind.Object)
                {
                    foreach (var p in qObj.EnumerateObject())
                    {
                        double px = p.Value.GetDbl("price");
                        double pct = p.Value.GetDbl("change_pct");
                        if (px > 0 && (!usSecMap.TryGetValue(p.Name, out var ex) || ex.Px <= 0))
                            usSecMap[p.Name] = (px, pct);
                    }
                }
            }

            var crMap = new Dictionary<string, (double Px, double Pct)>(StringComparer.OrdinalIgnoreCase);
            if (_cryptoOmni.ValueKind == JsonValueKind.Object
                && _cryptoOmni.TryGetProperty("scan", out var sc)
                && sc.TryGetProperty("rows", out var rows)
                && rows.ValueKind == JsonValueKind.Array)
            {
                foreach (var r in rows.EnumerateArray())
                {
                    string sym = r.GetStr("symbol");
                    if (string.IsNullOrEmpty(sym)) continue;
                    double px = r.GetDbl("price", r.GetDbl("last_price", r.GetDbl("mark_price")));
                    double pct = r.GetDbl("change_24h_pct", r.GetDbl("ret_24h_pct"));
                    if (px > 0) crMap[sym] = (px, pct);
                }
            }
            if (_mtmCrypto.ValueKind == JsonValueKind.Object)
            {
                var cMtm = _mtmCrypto.TryGetProperty("mtm", out var cmEl) && cmEl.ValueKind == JsonValueKind.Object ? cmEl : _mtmCrypto;
                if (cMtm.TryGetProperty("quotes", out var cq) && cq.ValueKind == JsonValueKind.Object)
                {
                    foreach (var p in cq.EnumerateObject())
                    {
                        double px = p.Value.GetDbl("price");
                        double pct = p.Value.GetDbl("change_pct");
                        if (px > 0 && (!crMap.TryGetValue(p.Name, out var ex) || ex.Px <= 0))
                            crMap[p.Name] = (px, pct);
                    }
                }
            }

            var specs = GetActiveSpecs();
            var tiles = new List<HeatmapTile>(specs.Length);
            var liveItems = new List<(string Sym, string Name, string Mkt, double Pct)>();

            foreach (var (sym, name, hint, mkt) in specs)
            {
                double px = 0, pct = 0;
                if (mkt == "crypto")
                {
                    if (crMap.TryGetValue(sym, out var kv)) { px = kv.Px; pct = kv.Pct; }
                }
                else
                {
                    if (usSecMap.TryGetValue(sym, out var kv)) { px = kv.Px; pct = kv.Pct; }
                }
                tiles.Add(new HeatmapTile(sym, name, px, pct, hint));
                if (px > 0) liveItems.Add((sym, name, mkt, pct));
            }

            _heatmap.SetTiles(tiles);

            if (liveItems.Count > 0)
            {
                int up = liveItems.Count(x => x.Pct > 0.02);
                int dn = liveItems.Count(x => x.Pct < -0.02);
                int flat = liveItems.Count - up - dn;
                double avg = liveItems.Average(x => x.Pct);
                var best = liveItems.OrderByDescending(x => x.Pct).First();
                var worst = liveItems.OrderBy(x => x.Pct).First();

                double upW = Math.Max(0.08, up);
                double dnW = Math.Max(0.08, dn);
                _breadthTrack.ColumnDefinitions = new ColumnDefinitions($"{upW:0.##}*,{dnW:0.##}*");
                _breadthTxt.Text = $"上涨 {up} · 平盘 {flat} · 下跌 {dn}  ·  板块均值 {(avg >= 0 ? "+" : "")}{avg:F2}%  ·  点击任意瓷砖联动 K 线与盘口";

                _topGainSym = best.Sym;
                _topGainMkt = best.Mkt;
                _topGainChip.Content = $"领涨 {best.Sym} {(best.Pct >= 0 ? "+" : "")}{best.Pct:F2}%";

                _topLossSym = worst.Sym;
                _topLossMkt = worst.Mkt;
                _topLossChip.Content = $"领跌 {worst.Sym} {(worst.Pct >= 0 ? "+" : "")}{worst.Pct:F2}%";
            }
            else
            {
                _breadthTxt.Text = "正在拉取实时行情快照，点击任意板块瓷砖即可联动 K 线与盘口…";
            }
        }

        public void ApplyContext(string market, string symbol, string interval) { }
        public void OnCrosshairTime(long? timestampSec) { }

        public async Task RefreshAsync(bool silent = false)
        {
            if (_refreshing) return;
            _refreshing = true;
            try
            {
                var ttl = TimeSpan.FromSeconds(10);
                var tUs = _host.Api.GetSwrAsync("/api/realtime/mtm?domain=tradfi", ttl, forceNetwork: !silent, suppressAuthEvent: true, timeoutSec: 10);
                var tCr = _host.Api.GetSwrAsync("/api/realtime/mtm?domain=crypto", ttl, forceNetwork: !silent, suppressAuthEvent: true, timeoutSec: 10);
                var tOmni = _host.Api.GetSwrAsync("/api/crypto/omni", ttl, forceNetwork: !silent, suppressAuthEvent: true, timeoutSec: 10);
                await Task.WhenAll(tUs, tCr, tOmni);

                if (tUs.Result.Ok) { _mtmTradfi = tUs.Result.Data; DesktopCacheService.Set("mkt_mtm_tradfi_v1", tUs.Result.Data); }
                if (tCr.Result.Ok) { _mtmCrypto = tCr.Result.Data; DesktopCacheService.Set("mkt_mtm_crypto_v1", tCr.Result.Data); }
                if (tOmni.Result.Ok) { _cryptoOmni = tOmni.Result.Data; DesktopCacheService.Set("cr_omni_binance_all", tOmni.Result.Data); }

                // 跨资产模式里若个别美股龙头不在 MTM sectors 中，顺手用轻量 snapshot 补齐
                if (_mode == "cross")
                {
                    var missing = CrossAssetLeaders.Where(x => x.Market == "tradfi").Select(x => x.Symbol).ToList();
                    var missingMap = new Dictionary<string, (double Px, double Pct)>(StringComparer.OrdinalIgnoreCase);
                    var snapTasks = missing.Select(async sym =>
                    {
                        var r = await _host.Api.GetSwrAsync($"/api/terminal/snapshot?market=tradfi&symbol={Uri.EscapeDataString(sym)}", TimeSpan.FromSeconds(15), forceNetwork: false, suppressAuthEvent: true, timeoutSec: 6);
                        if (r.Ok && r.Data.ValueKind == JsonValueKind.Object)
                        {
                            var q = r.Data.GetObj("snapshot").ValueKind == JsonValueKind.Object ? r.Data.GetObj("snapshot") : r.Data;
                            double px = q.GetNum("last_price", q.GetNum("price", 0));
                            double pct = q.GetNum("change_pct", 0);
                            if (px > 0) lock (missingMap) missingMap[sym] = (px, pct);
                        }
                    });
                    await Task.WhenAll(snapTasks);
                    if (missingMap.Count > 0)
                    {
                        Dispatcher.UIThread.Post(() =>
                        {
                            RenderHeatmapWithExtras(missingMap);
                        });
                        return;
                    }
                }

                Dispatcher.UIThread.Post(RenderHeatmap);
            }
            catch { }
            finally
            {
                _refreshing = false;
            }
        }

        private void RenderHeatmapWithExtras(Dictionary<string, (double Px, double Pct)> extras)
        {
            RenderHeatmap();
            if (_mode != "cross" || extras.Count == 0) return;

            var crMap = new Dictionary<string, (double Px, double Pct)>(StringComparer.OrdinalIgnoreCase);
            if (_cryptoOmni.ValueKind == JsonValueKind.Object
                && _cryptoOmni.TryGetProperty("scan", out var sc)
                && sc.TryGetProperty("rows", out var rows)
                && rows.ValueKind == JsonValueKind.Array)
            {
                foreach (var r in rows.EnumerateArray())
                {
                    string sym = r.GetStr("symbol");
                    double px = r.GetDbl("price", r.GetDbl("last_price", r.GetDbl("mark_price")));
                    double pct = r.GetDbl("change_24h_pct", r.GetDbl("ret_24h_pct"));
                    if (!string.IsNullOrEmpty(sym) && px > 0) crMap[sym] = (px, pct);
                }
            }

            var tiles = new List<HeatmapTile>(CrossAssetLeaders.Length);
            var liveItems = new List<(string Sym, string Name, string Mkt, double Pct)>();
            foreach (var (sym, name, hint, mkt) in CrossAssetLeaders)
            {
                double px = 0, pct = 0;
                if (mkt == "crypto" && crMap.TryGetValue(sym, out var ckv)) { px = ckv.Px; pct = ckv.Pct; }
                else if (extras.TryGetValue(sym, out var ekv)) { px = ekv.Px; pct = ekv.Pct; }
                tiles.Add(new HeatmapTile(sym, name, px, pct, hint));
                if (px > 0) liveItems.Add((sym, name, mkt, pct));
            }
            _heatmap.SetTiles(tiles);
            if (liveItems.Count > 0)
            {
                int up = liveItems.Count(x => x.Pct > 0.02);
                int dn = liveItems.Count(x => x.Pct < -0.02);
                int flat = liveItems.Count - up - dn;
                double avg = liveItems.Average(x => x.Pct);
                var best = liveItems.OrderByDescending(x => x.Pct).First();
                var worst = liveItems.OrderBy(x => x.Pct).First();
                _breadthTrack.ColumnDefinitions = new ColumnDefinitions($"{Math.Max(0.08, up):0.##}*,{Math.Max(0.08, dn):0.##}*");
                _breadthTxt.Text = $"上涨 {up} · 平盘 {flat} · 下跌 {dn}  ·  跨资产均值 {(avg >= 0 ? "+" : "")}{avg:F2}%  ·  点击任意瓷砖联动 K 线与盘口";
                _topGainSym = best.Sym; _topGainMkt = best.Mkt;
                _topGainChip.Content = $"领涨 {best.Sym} {(best.Pct >= 0 ? "+" : "")}{best.Pct:F2}%";
                _topLossSym = worst.Sym; _topLossMkt = worst.Mkt;
                _topLossChip.Content = $"领跌 {worst.Sym} {(worst.Pct >= 0 ? "+" : "")}{worst.Pct:F2}%";
            }
        }

        public void Dispose() { }
    }
}

