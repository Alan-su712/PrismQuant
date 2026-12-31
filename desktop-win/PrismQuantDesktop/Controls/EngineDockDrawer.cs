using System.Text.Json;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Input;
using Avalonia.Layout;
using Avalonia.Media;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Controls;

/// <summary>当前账户的委托、成交与持仓，以及按来源区分的实盘快照。</summary>
public sealed class EngineDockDrawer : UserControl
{
    private sealed record OrderRow(string OrderId, string Symbol, string Side, string Qty, string Price, string Status);
    private sealed record PosRow(string Market, string Symbol, string Qty, string AvgPx, string MarkPx, string PnlTxt);
    private sealed record FillRow(string Time, string Symbol, string Side, string Qty, string FillPx, string Slippage);
    private sealed record LogRow(string Time, string Level, string Source, string Message);

    private readonly WorkstationHost _host;
    private readonly Border _bodyHost;
    private readonly TextBlock _summaryTxt;
    private readonly Button _btnToggle;
    private readonly SaltRegion _dock;
    private readonly Dictionary<string, Button> _tabBtns = new(StringComparer.OrdinalIgnoreCase);

    private readonly SkiaMarketGrid _ordersGrid;
    private readonly SkiaMarketGrid _posGrid;
    private readonly SkiaMarketGrid _livePosGrid;
    private readonly SkiaMarketGrid _fillsGrid;
    private readonly SkiaMarketGrid _logsGrid;
    private readonly TextBlock _riskTxt;
    private readonly ScrollViewer _riskScroll;

    private readonly List<LogRow> _streamLogs = [];
    private string _activeTab = "positions";
    private bool _expanded;
    private double _drawerHeight = 220;
    internal double ExpandedBodyHeight => _drawerHeight;
    private int _refreshVersion;

    public bool IsExpanded => _expanded;
    public event Action<bool>? ExpandedChanged;

    public EngineDockDrawer(WorkstationHost host, params Button[] utilities)
    {
        _host = host;

        var outer = new Border
        {
            BorderThickness = new Thickness(0, 1, 0, 0),
            [!Border.BorderBrushProperty] = UiFactory.DynRes("PaneOutlineBrush"),
            Classes = { "monitor" },
        };

        var stack = new Grid { RowDefinitions = new RowDefinitions("Auto,Auto") };
        var header = new Grid
        {
            Height = UiScale.BottomBar, ColumnDefinitions = new ColumnDefinitions("Auto,*,Auto,Auto"),
            Margin = new Thickness(0, 0, UiScale.Inset, 0), ColumnSpacing = UiScale.Gap,
        };
        var tools = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Unit,
            VerticalAlignment = VerticalAlignment.Center };
        foreach (var utility in utilities) tools.Children.Add(utility);
        Grid.SetColumn(tools, 2);
        header.Children.Add(tools);
        var tabsSp = new StackPanel { Orientation = Orientation.Horizontal };
        _dock = new SaltRegion(tabsSp, "dock") { ClipToBounds = true };
        foreach (var (key, label, icon) in new[]
        {
            ("live", "实盘持仓", "IconBank"),
            ("positions", "模拟持仓", "IconSector"),
            ("orders", "活动委托", "IconOrders"),
            ("fills", "成交回报", "IconContract"),
            ("logs", "引擎日志", "IconJournal"),
            ("risk", "风控对账", "IconShield"),
        })
        {
            string cap = key;
            var btn = new Button
            {
                Content = label, MinWidth = UiScale.BottomItem, Height = UiScale.BottomBar,
                FontSize = UiScale.Caption,
                Classes = { "apple-seg" },
                Padding = new Thickness(UiScale.Inset, UiScale.Fine),
                Cursor = new Cursor(StandardCursorType.Hand),
            };
            Avalonia.Automation.AutomationProperties.SetName(btn, label);
            _dock.Bind(btn, () =>
            {
                _activeTab = cap;
                SetExpanded(true);
                MotionEngine.PlayTactileSpring(btn);
            }, icon);
            _tabBtns[cap] = btn;
            tabsSp.Children.Add(btn);
        }
        Grid.SetColumn(_dock, 0);
        header.Children.Add(_dock);

        _summaryTxt = new TextBlock
        {
            Text = "账户监控",
            FontSize = UiScale.Caption,
            Classes = { "muted" },
            VerticalAlignment = VerticalAlignment.Center,
            Margin = new Thickness(UiScale.Unit, 0),
            TextTrimming = TextTrimming.CharacterEllipsis,
        };
        Grid.SetColumn(_summaryTxt, 1);
        header.Children.Add(_summaryTxt);

        var rightBtns = new StackPanel { HorizontalAlignment = HorizontalAlignment.Right, Orientation = Orientation.Horizontal, Spacing = UiScale.Unit, VerticalAlignment = VerticalAlignment.Center };
        var btnRef = new Button
        {
            Content = "刷新",
            FontSize = UiScale.Micro,
            Padding = new Thickness(7, 1),
            CornerRadius = UiScale.Medium,
            Background = Brushes.Transparent,
            BorderThickness = new Thickness(0),
            Cursor = new Cursor(StandardCursorType.Hand),
        };
        btnRef.Click += (_, _) => _ = RefreshAsync(silent: false);

        _btnToggle = new Button
        {
            Content = "展开  ⌄",
            FontSize = UiScale.Micro,
            Padding = new Thickness(8, 1),
            CornerRadius = UiScale.Medium,
            Background = Brushes.Transparent,
            BorderThickness = new Thickness(0),
            Cursor = new Cursor(StandardCursorType.Hand),
        };
        ToolTip.SetTip(_btnToggle, "展开或收起账户监控  Ctrl + ~");
        _btnToggle.Click += (_, _) => Toggle();
        rightBtns.Children.Add(btnRef);
        rightBtns.Children.Add(_btnToggle);
        Grid.SetColumn(rightBtns, 3);
        header.Children.Add(rightBtns);

        Grid.SetRow(header, 0);
        stack.Children.Add(header);

        // ─── 抽屉内容区 ────────────────────────────────────────────────────
        _ordersGrid = new SkiaMarketGrid();
        _ordersGrid.SetColumns(
            new MarketGridColumn("订单ID", 0, 0.20f),
            new MarketGridColumn("标的", 0, 0.16f, GridColKind.Symbol),
            new MarketGridColumn("方向", 0, 0.12f, GridColKind.Badge),
            new MarketGridColumn("数量", 0, 0.16f, GridColKind.Numeric),
            new MarketGridColumn("价格", 0, 0.18f, GridColKind.Numeric),
            new MarketGridColumn("状态", 0, 0.18f, GridColKind.Badge));

        _livePosGrid = new SkiaMarketGrid { EmptyText = "当前券商实盘暂无持仓" };
        _livePosGrid.SetColumns(
            new MarketGridColumn("券商", 0, 0.14f, GridColKind.Badge),
            new MarketGridColumn("标的", 0, 0.14f, GridColKind.Symbol),
            new MarketGridColumn("实盘股数", 0, 0.16f, GridColKind.Numeric),
            new MarketGridColumn("均价", 0, 0.16f, GridColKind.Numeric),
            new MarketGridColumn("市价", 0, 0.16f, GridColKind.Numeric),
            new MarketGridColumn("未实现盈亏", 0, 0.24f, GridColKind.Pnl));
        _livePosGrid.RowDoubleClicked += obj =>
        {
            if (obj is PosRow p)
            {
                _host.LinkBroker.PublishSymbol(LinkGroup.Blue, "tradfi", p.Symbol, "engine_drawer_live");
                _host.Navigate("terminal");
            }
        };

        _posGrid = new SkiaMarketGrid();
        _posGrid.SetColumns(
            new MarketGridColumn("市场", 0, 0.12f, GridColKind.Badge),
            new MarketGridColumn("标的", 0, 0.16f, GridColKind.Symbol),
            new MarketGridColumn("持仓量", 0, 0.18f, GridColKind.Numeric),
            new MarketGridColumn("均价", 0, 0.18f, GridColKind.Numeric),
            new MarketGridColumn("市价", 0, 0.18f, GridColKind.Numeric),
            new MarketGridColumn("浮动盈亏", 0, 0.18f, GridColKind.Pnl));
        _posGrid.RowDoubleClicked += obj =>
        {
            if (obj is PosRow p)
            {
                _host.LinkBroker.PublishSymbol(LinkGroup.Blue, "tradfi", p.Symbol, "engine_drawer");
                _host.Toast($"已通过蓝组联动切换至 {p.Symbol}");
            }
        };

        _fillsGrid = new SkiaMarketGrid();
        _fillsGrid.SetColumns(
            new MarketGridColumn("成交时间", 0, 0.22f),
            new MarketGridColumn("标的", 0, 0.16f, GridColKind.Symbol),
            new MarketGridColumn("方向", 0, 0.12f, GridColKind.Badge),
            new MarketGridColumn("数量", 0, 0.16f, GridColKind.Numeric),
            new MarketGridColumn("成交均价", 0, 0.18f, GridColKind.Numeric),
            new MarketGridColumn("滑点/备注", 0, 0.16f, GridColKind.Numeric));

        _logsGrid = new SkiaMarketGrid { AllowSort = false };
        _logsGrid.SetColumns(
            new MarketGridColumn("时间", 0, 0.16f),
            new MarketGridColumn("级别", 0, 0.10f, GridColKind.Badge),
            new MarketGridColumn("来源", 0, 0.18f),
            new MarketGridColumn("实时事件消息", 0, 0.56f));

        _riskTxt = new TextBlock
        {
            Text = "正在读取风控状态",
            FontSize = UiScale.Body,
            LineHeight = 24,
            TextWrapping = TextWrapping.Wrap,
            Margin = new Thickness(12, 8),
        };

        _riskScroll = new ScrollViewer { Content = _riskTxt };
        _bodyHost = new Border
        {
            Height = 0,
            Opacity = 0,
            IsVisible = false,
            ClipToBounds = true,
            Padding = new Thickness(8, 4, 8, 6),
            BorderThickness = new Thickness(0, 1, 0, 0),
            [!Border.BorderBrushProperty] = UiFactory.DynRes("BorderGroupBrush"),
        };
        Grid.SetRow(_bodyHost, 1);
        stack.Children.Add(_bodyHost);

        outer.Child = stack;
        Content = outer;
        _host.AccountChanged += ClearDisplay;
        _host.PrivacyMaskChanged += masked =>
        {
            ClearDisplay();
            if (!masked && _expanded) _ = RefreshAsync();
        };
        SwitchTabVisuals();
    }

    public void Toggle() => SetExpanded(!_expanded);

    public void SetExpanded(bool open)
    {
        bool animate = open != _expanded;
        _expanded = open;
        if (Content is Border monitor) monitor.Classes.Set("open", open);
        _btnToggle.Content = open ? "收起  ⌃" : "展开  ⌄";
        if (open)
        {
            SwitchTabVisuals();
            _ = RefreshAsync(silent: true);
        }
        else
        {
            foreach (var (_, b) in _tabBtns) UiFactory.SetExclusiveClass(b, "apple-seg-active", "apple-seg", false);
        }
        _dock.Refresh();
        if (animate) MotionEngine.PlayDrawerHeight(_bodyHost, open, _drawerHeight, durationMs: 190);
        else if (open && _bodyHost.Child != null) MotionEngine.PlayTabCrossFade(_bodyHost.Child, 0);
        ExpandedChanged?.Invoke(open);
    }

    public void AppendStreamEvent(string eventType, JsonElement data)
    {
        if (_host.PrivacyMasked) return;
        string label = eventType.ToLowerInvariant() switch
        {
            "fill" => "成交更新", "order" => "委托更新", "kill" => "急停状态更新", "risk" => "风险状态更新",
            "alert" => "收到预警", _ => "收到引擎事件",
        };
        _streamLogs.Insert(0, new LogRow(DisplayClock.Now.ToString("HH:mm:ss"), "推送", eventType, label));
        if (_streamLogs.Count > 150) _streamLogs.RemoveRange(150, _streamLogs.Count - 150);
        if (_expanded && _activeTab == "logs") RenderLogs();
    }

    private void RenderLogs()
    {
        if (_host.PrivacyMasked) return;
        _logsGrid.EmptyText = "等待引擎事件";
        _logsGrid.SetRows(_streamLogs, r => [r.Time, r.Level, r.Source, r.Message]);
    }

    private void SwitchTabVisuals()
    {
        if (_activeTab == "logs") RenderLogs();
        foreach (var (k, b) in _tabBtns)
            UiFactory.SetExclusiveClass(b, "apple-seg-active", "apple-seg", _expanded && string.Equals(k, _activeTab, StringComparison.OrdinalIgnoreCase));

        _dock.Refresh();
        _bodyHost.Child = _activeTab switch
        {
            "live" => _livePosGrid,
            "orders" => _ordersGrid,
            "fills" => _fillsGrid,
            "logs" => _logsGrid,
            "risk" => _riskScroll,
            _ => _posGrid,
        };
    }

    internal void ClearDisplay()
    {
        _refreshVersion++;
        string label = _host.PrivacyMasked ? "已隐匿" : "待同步";
        _summaryTxt.Text = label;
        _riskTxt.Text = label;
        _streamLogs.Clear();
        foreach (var grid in new[] { _ordersGrid, _fillsGrid, _posGrid, _livePosGrid, _logsGrid })
        {
            grid.EmptyText = label;
            grid.Clear();
        }
    }

    public async Task RefreshAsync(bool silent = false)
    {
        if (_host.PrivacyMasked) { ClearDisplay(); return; }
        int version = ++_refreshVersion;
        var accounts = _host.Accounts;
        long session = DesktopCacheService.SessionVersion;
        bool Current() => !_host.PrivacyMasked && version == _refreshVersion &&
            session == DesktopCacheService.SessionVersion && accounts == _host.Accounts;
        Task<ApiResult> Read(string url) => _host.Api.GetSwrAsync(url, TimeSpan.FromSeconds(3),
            forceNetwork: !silent, suppressAuthEvent: true, timeoutSec: 10);
        var response = await Read(accounts.StatusUrl());
        if (!Current()) return;
        var data = accounts.StockStatus(response);
        var mode = AccountScope.StockMode(data);
        if (mode.Length == 0)
        {
            ClearDisplay();
            var raw = response.Ok ? response.Data : default;
            string issue = accounts.StatusIssue(raw);
            if (accounts.Stock == "schwab" && issue == "无匹配账本")
                issue = AccountScope.StockIssue(raw) ?? _host.StockReadError ?? issue;
            if (!_host.PrivacyMasked && HomeLayoutService.Current.StockSource != "paper" &&
                _host.ReadStock(raw).ValueKind == JsonValueKind.Object)
                issue = "实盘只读";
            _summaryTxt.Text = $"{LocaleService.Tr(accounts.StockName)}  ·  {LocaleService.Tr(issue)}";
            return;
        }
        bool paper = mode == "paper";
        var ledger = data.GetObj(paper ? "paper_ledger" : "live_ledger");
        var status = paper ? data.GetObj("status") : ledger;
        var radar = accounts.StockRadar(data);
        string source = accounts.StockName + (paper ? "模拟" : "实盘");
        string stop = AccountScope.Stopped(data) switch { true => "已急停", false => "急停关闭", _ => "急停状态待核实" };
        if (AccountScope.Stopped(data) == true) _summaryTxt.Foreground = UiFactory.ResBrush("LossBrush", "#E05260");
        else _summaryTxt.Foreground = UiFactory.ResBrush("TextSecondaryBrush", "#94A3B8");
        _summaryTxt.Text = $"{source}  ·  {stop}";

        JsonElement Field(string key)
        {
            if (status.TryProp(key, out var value)) return value;
            return ledger.TryProp(key, out value) ? value : default;
        }
        bool Same(JsonElement item, string expected) =>
            item.GetStrOr("mode", expected) == expected && item.GetStrOr("market", "tradfi") == "tradfi" &&
            MarketChannel.Normalize(item.GetStrOr("venue", accounts.Stock)) == accounts.Stock;

        void Positions(SkiaMarketGrid grid, JsonElement list, bool real)
        {
            var rows = new List<PosRow>();
            void Add(string name, JsonElement p)
            {
                if (name.Length == 0 || name.EndsWith("USDT", StringComparison.OrdinalIgnoreCase) ||
                    !Same(p, real ? "live" : "paper") || !p.GetStrOr("symbol", name).Equals(name, StringComparison.OrdinalIgnoreCase)) return;
                double? qty = p.ValueKind == JsonValueKind.Number && p.TryGetDouble(out double n) ? n : p.GetDouble("qty", "quantity", "shares");
                if (qty is not double q || !double.IsFinite(q) || q == 0) return;
                double? avg = p.GetDouble("avg_price", "entry_price");
                double? price = p.GetDouble("market_price", "last_price");
                double? pnl = p.GetDouble("open_pnl_usd", "unrealized_pnl_usd", "unrealized_pnl", "pnl");
                rows.Add(new PosRow(real ? accounts.StockName : "美股", name.ToUpperInvariant(), q.ToString("0.########"),
                    QuoteDisplay.Price(avg), QuoteDisplay.Price(price), pnl?.ToString("+0.00;-0.00;0.00") ?? "—"));
            }
            if (list.ValueKind == JsonValueKind.Object)
                foreach (var item in list.EnumerateObject()) Add(item.Name, item.Value);
            if (list.ValueKind == JsonValueKind.Array)
                foreach (var item in list.EnumerateArray()) Add(item.GetStr("symbol", "ticker"), item);
            grid.EmptyText = list.ValueKind is JsonValueKind.Array or JsonValueKind.Object ?
                "没有可展示的持仓" : real ? "缺少同渠道实盘快照" : "暂无模拟持仓数据";
            grid.SetRows(rows, r => [r.Market, r.Symbol, r.Qty, r.AvgPx, r.MarkPx, r.PnlTxt]);
        }
        Positions(_posGrid, paper ? Field("positions") : default, false);
        var live = !paper ? Field("positions") : default;
        if (radar.TryProp("positions", out var snapshot)) live = snapshot;
        Positions(_livePosGrid, live, true);

        IEnumerable<JsonElement> Rows(params string[] keys)
        {
            foreach (var key in keys)
            {
                var list = Field(key);
                if (list.ValueKind == JsonValueKind.Array) return list.EnumerateArray().Where(row => Same(row, mode));
            }
            return [];
        }
        static string Side(JsonElement item) => item.GetStr("side").ToUpperInvariant() switch
        {
            "BUY" => "买入", "SELL" => "卖出", var side => side.Length > 0 ? side : "—",
        };
        _ordersGrid.EmptyText = $"{source}暂无委托记录";
        _ordersGrid.SetRows(Rows("open_orders", "active_orders", "orders").Select(o =>
            new OrderRow(o.GetStr("order_id", "id"), o.GetStr("symbol"), Side(o), QuoteDisplay.Quantity(o.GetDouble("qty", "quantity")),
                QuoteDisplay.Price(o.GetDouble("price", "limit_price")), o.GetStr("status"))).ToList(),
            r => [r.OrderId, r.Symbol, r.Side, r.Qty, r.Price, r.Status]);
        _fillsGrid.EmptyText = $"{source}暂无成交记录";
        _fillsGrid.SetRows(Rows("recent_trades", "trades", "fills").Select(f =>
            new FillRow(f.GetStr("timestamp", "time", "ts"), f.GetStr("symbol"), Side(f), QuoteDisplay.Quantity(f.GetDouble("qty", "quantity")),
                QuoteDisplay.Price(f.GetDouble("price", "fill_price")), f.GetStrOr("slippage_bps", "—"))).ToList(),
            r => [r.Time, r.Symbol, r.Side, r.Qty, r.FillPx, r.Slippage]);

        if (!_expanded || _activeTab != "risk") return;
        var reports = await Task.WhenAll(Read(accounts.RiskUrl), Read("/api/reconcile/status"));
        if (!Current()) return;
        var risk = reports[0].Ok && accounts.MatchesRisk(reports[0].Data) ? reports[0].Data : default;
        var score = risk.GetObj("overall").GetDouble("score")?.ToString("0.##") ?? "—";
        var dd = risk.GetObj("meters").GetObj("daily_drawdown").GetDouble("current_pct")?.ToString("0.00") ?? "—";
        var summary = new List<string> { $"{source}    ·    {stop}", $"风险评分  {score}       日内回撤  {dd} %", "账本对账" };
        if (reports[1].Ok)
        {
            foreach (var row in reports[1].Data.GetArr("rows").Where(r => MarketChannel.Normalize(r.GetStr("venue")) == accounts.Stock))
            {
                string label = row.GetStr("domain") switch
                {
                    "US Equities (Paper)" => "美股模拟", "US Equities (Live)" => "美股实盘", _ => "",
                };
                if (label.Length == 0) continue;
                string state = row.GetStr("status") switch
                {
                    "DRIFT" => "有差异",
                    "MATCHED" when label == "美股模拟" && row.GetDouble("local_nav_usd").HasValue && row.GetDouble("venue_nav_usd").HasValue => "一致",
                    "UNAVAILABLE" => "无可用数据", _ => "待核实",
                };
                summary.Add($"{label}    {state}");
            }
        }
        if (summary.Count == 3) summary.Add("暂无同渠道记录");
        _riskTxt.Text = string.Join("\n", summary);
    }
}
