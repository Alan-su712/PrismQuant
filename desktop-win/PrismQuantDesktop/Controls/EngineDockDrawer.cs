using System.Text.Json;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Input;
using Avalonia.Layout;
using Avalonia.Media;
using Avalonia.Threading;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Controls;

/// <summary>
/// 对标 VeighNa BaseMonitor + VS Code Terminal 的全局底部可停靠引擎监控抽屉 (Ctrl+~ 随时展开/收起)：
/// - 5 大实时监控标签：活动委托 / 实时持仓 / 成交回报 / 引擎与策略日志 / 风控与对账
/// - 订阅 BackendEventStreamService SSE 实时推送 + 增量拉取 /api/status /api/risk/overview /api/reconcile/status
/// - 双击任意持仓行立即通过 WorkspaceLinkBroker 同步全屏 K 线与盘口
/// </summary>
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
    private readonly Dictionary<string, Button> _tabBtns = new(StringComparer.OrdinalIgnoreCase);

    private readonly SkiaMarketGrid _ordersGrid;
    private readonly SkiaMarketGrid _posGrid;
    private readonly SkiaMarketGrid _livePosGrid;
    private readonly SkiaMarketGrid _fillsGrid;
    private readonly SkiaMarketGrid _logsGrid;
    private readonly TextBlock _riskTxt;

    private readonly List<LogRow> _streamLogs = [];
    private string _activeTab = "positions";
    private bool _expanded;
    private double _drawerHeight = 220;
    private bool _refreshBusy;

    public bool IsExpanded => _expanded;
    public event Action<bool>? ExpandedChanged;

    public EngineDockDrawer(WorkstationHost host)
    {
        _host = host;

        var outer = new Border
        {
            BorderThickness = new Thickness(0, 1, 0, 0),
            [!Border.BorderBrushProperty] = UiFactory.DynRes("BorderSubtleBrush"),
            [!Border.BackgroundProperty] = UiFactory.DynRes("SurfaceCardBrush"),
        };

        var stack = new Grid { RowDefinitions = new RowDefinitions("28,Auto") };

        // ─── 28px 底部抽屉头栏（永远可见，按 Ctrl+~ 或点击标签即可展开） ─────
        var header = new Grid
        {
            Height = 28,
            ColumnDefinitions = new ColumnDefinitions("Auto,*,Auto"),
            Margin = new Thickness(10, 0, 10, 0),
        };

        var tabsSp = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 4, VerticalAlignment = VerticalAlignment.Center };
        foreach (var (key, label) in new[]
        {
            ("live", "实盘持仓"),
            ("positions", "模拟持仓"),
            ("orders", "活动委托"),
            ("fills", "成交回报"),
            ("logs", "引擎日志"),
            ("risk", "风控对账"),
        })
        {
            string cap = key;
            var btn = new Button
            {
                Content = label,
                FontSize = 11,
                Classes = { "apple-seg" },
                Padding = new Thickness(9, 2),
                Cursor = new Cursor(StandardCursorType.Hand),
            };
            btn.Click += (_, _) =>
            {
                bool needExpand = !_expanded || _activeTab != cap;
                _activeTab = cap;
                if (needExpand) SetExpanded(true);
                SwitchTabVisuals();
                MotionEngine.PlayTactileSpring(btn);
                _ = RefreshAsync(silent: true);
            };
            _tabBtns[cap] = btn;
            tabsSp.Children.Add(btn);
        }
        Grid.SetColumn(tabsSp, 0);
        header.Children.Add(tabsSp);

        _summaryTxt = new TextBlock
        {
            Text = "引擎监控台就绪 · 按 Ctrl+~ 展开/收起",
            FontSize = 11,
            Classes = { "muted" },
            VerticalAlignment = VerticalAlignment.Center,
            Margin = new Thickness(12, 0, 12, 0),
            TextTrimming = TextTrimming.CharacterEllipsis,
        };
        Grid.SetColumn(_summaryTxt, 1);
        header.Children.Add(_summaryTxt);

        var rightBtns = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 6, VerticalAlignment = VerticalAlignment.Center };
        var btnRef = new Button
        {
            Content = "刷新",
            FontSize = 10.5,
            Padding = new Thickness(7, 1),
            CornerRadius = new CornerRadius(4),
            Background = Brushes.Transparent,
            BorderThickness = new Thickness(0),
            Cursor = new Cursor(StandardCursorType.Hand),
        };
        btnRef.Click += (_, _) => _ = RefreshAsync(silent: false);

        _btnToggle = new Button
        {
            Content = "▲ 展开 (Ctrl+~)",
            FontSize = 10.5,
            Padding = new Thickness(8, 1),
            CornerRadius = new CornerRadius(4),
            Background = Brushes.Transparent,
            BorderThickness = new Thickness(0),
            Cursor = new Cursor(StandardCursorType.Hand),
        };
        _btnToggle.Click += (_, _) => Toggle();
        rightBtns.Children.Add(btnRef);
        rightBtns.Children.Add(_btnToggle);
        Grid.SetColumn(rightBtns, 2);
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
                _host.LinkBroker.PublishSymbol(LinkGroup.Blue, p.Market.ToLowerInvariant(), p.Symbol, "engine_drawer_live");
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
                _host.LinkBroker.PublishSymbol(LinkGroup.Blue, p.Market, p.Symbol, "engine_drawer");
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
            Text = "加载风控与对账健康态…",
            FontSize = 11.5,
            Classes = { "mono" },
            TextWrapping = TextWrapping.Wrap,
            Margin = new Thickness(12, 8),
        };

        _bodyHost = new Border
        {
            Height = 0,
            Opacity = 0,
            IsVisible = false,
            ClipToBounds = true,
            Padding = new Thickness(8, 4, 8, 6),
            BorderThickness = new Thickness(0, 1, 0, 0),
            [!Border.BorderBrushProperty] = UiFactory.DynRes("BorderSubtleBrush"),
        };
        Grid.SetRow(_bodyHost, 1);
        stack.Children.Add(_bodyHost);

        outer.Child = stack;
        Content = outer;
        SwitchTabVisuals();
    }

    public void Toggle() => SetExpanded(!_expanded);

    public void SetExpanded(bool open)
    {
        _expanded = open;
        _btnToggle.Content = open ? "▼ 收起 (Ctrl+~)" : "▲ 展开 (Ctrl+~)";
        if (open)
        {
            SwitchTabVisuals();
            _ = RefreshAsync(silent: true);
        }
        else
        {
            foreach (var (_, b) in _tabBtns) UiFactory.SetExclusiveClass(b, "apple-seg-active", "apple-seg", false);
        }
        MotionEngine.PlayDrawerHeight(_bodyHost, open, _drawerHeight, durationMs: 210);
        ExpandedChanged?.Invoke(open);
    }

    public void AppendStreamEvent(string eventType, JsonElement data)
    {
        string msg = data.ValueKind == JsonValueKind.Object
            ? data.GetStr("message", "msg", "status", "detail")
            : data.ToString();
        if (string.IsNullOrWhiteSpace(msg))
            msg = $"status_mtime={data.GetNum("status_mtime_ms", 0):0} kill={data.GetBool("kill_switch", false)}";

        Dispatcher.UIThread.Post(() =>
        {
            _streamLogs.Insert(0, new LogRow(DateTime.Now.ToString("HH:mm:ss"), "SSE", eventType, msg));
            if (_streamLogs.Count > 150) _streamLogs.RemoveRange(150, _streamLogs.Count - 150);
            if (_expanded && _activeTab == "logs")
                _logsGrid.SetRows(_streamLogs, r => [r.Time, r.Level, r.Source, r.Message]);
        });
    }

    private void SwitchTabVisuals()
    {
        foreach (var (k, b) in _tabBtns)
            UiFactory.SetExclusiveClass(b, "apple-seg-active", "apple-seg", _expanded && string.Equals(k, _activeTab, StringComparison.OrdinalIgnoreCase));

        _bodyHost.Child = _activeTab switch
        {
            "live" => _livePosGrid,
            "orders" => _ordersGrid,
            "fills" => _fillsGrid,
            "logs" => _logsGrid,
            "risk" => new ScrollViewer { Content = _riskTxt },
            _ => _posGrid,
        };
    }

    public async Task RefreshAsync(bool silent = false)
    {
        if (_refreshBusy) return;
        _refreshBusy = true;
        try
        {
            var stRes = await _host.Api.GetSwrAsync("/api/status", TimeSpan.FromSeconds(3), forceNetwork: !silent, suppressAuthEvent: true, timeoutSec: 8);
            if (stRes.Ok)
            {
                var d = stRes.Data;
                var st = d.GetObj("status");
                if (st.ValueKind != JsonValueKind.Object) st = d;
                var radarAcct = d.GetObj("risk_radar").GetObj("account");

                var posRows = new List<PosRow>();
                if (st.TryProp("positions", out var posEl))
                {
                    if (posEl.ValueKind == JsonValueKind.Object)
                    {
                        foreach (var prop in posEl.EnumerateObject())
                        {
                            var p = prop.Value;
                            string sym = prop.Name.ToUpperInvariant();
                            string mkt = sym.EndsWith("USDT", StringComparison.OrdinalIgnoreCase) ? "CRYPTO" : "TRADFI";
                            double qty = p.ValueKind == JsonValueKind.Object
                                ? p.GetNum("qty", p.GetNum("quantity", p.GetNum("shares", 0)))
                                : (p.ValueKind == JsonValueKind.Number ? p.GetDouble() : 0);
                            if (Math.Abs(qty) < 1e-9) continue;
                            double avg = p.ValueKind == JsonValueKind.Object ? p.GetNum("avg_price", p.GetNum("entry_price", 0)) : 0;
                            double mk = p.ValueKind == JsonValueKind.Object ? p.GetNum("market_price", p.GetNum("last_price", avg)) : avg;
                            double pnl = p.ValueKind == JsonValueKind.Object ? p.GetNum("unrealized_pnl", p.GetNum("pnl", 0)) : 0;
                            posRows.Add(new PosRow(mkt, sym, qty.ToString("N3"), avg.ToString("N2"), mk.ToString("N2"), $"{(pnl >= 0 ? "+" : "")}{pnl:N2}"));
                        }
                    }
                    else if (posEl.ValueKind == JsonValueKind.Array)
                    {
                        foreach (var p in posEl.EnumerateArray())
                        {
                            string sym = p.GetStr("symbol", "ticker");
                            string mkt = sym.EndsWith("USDT", StringComparison.OrdinalIgnoreCase) ? "CRYPTO" : "TRADFI";
                            double qty = p.GetNum("qty", p.GetNum("quantity", p.GetNum("shares", 0)));
                            double avg = p.GetNum("avg_price", p.GetNum("entry_price", 0));
                            double mk = p.GetNum("market_price", p.GetNum("last_price", avg));
                            double pnl = p.GetNum("unrealized_pnl", p.GetNum("pnl", 0));
                            posRows.Add(new PosRow(mkt, sym, qty.ToString("N3"), avg.ToString("N2"), mk.ToString("N2"), $"{(pnl >= 0 ? "+" : "")}{pnl:N2}"));
                        }
                    }
                }

                var orderRows = new List<OrderRow>();
                foreach (var o in st.GetArr("open_orders", "active_orders", "orders"))
                {
                    orderRows.Add(new OrderRow(
                        o.GetStr("order_id", "id"),
                        o.GetStr("symbol"),
                        o.GetStr("side"),
                        o.GetNum("qty", o.GetNum("quantity", 0)).ToString("N3"),
                        o.GetNum("price", o.GetNum("limit_price", 0)).ToString("N2"),
                        o.GetStr("status")));
                }

                var fillRows = new List<FillRow>();
                var rawFills = st.GetArr("recent_trades", "trades", "fills");
                if (rawFills.Count == 0) rawFills = d.GetArr("recent_trades", "trades", "fills");
                foreach (var f in rawFills)
                {
                    fillRows.Add(new FillRow(
                        f.GetStr("timestamp", "time", "ts"),
                        f.GetStr("symbol"),
                        f.GetStr("side"),
                        f.GetNum("qty", f.GetNum("quantity", 0)).ToString("N3"),
                        f.GetNum("price", f.GetNum("fill_price", 0)).ToString("N2"),
                        f.GetStr("slippage_bps", "note")));
                }

                var liveRows = new List<PosRow>();
                var radar = d.GetObj("risk_radar");
                if (radar.ValueKind == JsonValueKind.Object)
                {
                    string vLbl = radar.GetStrOr("venue_label", "SCHWAB");
                    foreach (var lp in radar.GetArr("positions"))
                    {
                        string sym = lp.GetStr("symbol", "ticker");
                        if (string.IsNullOrWhiteSpace(sym)) continue;
                        double qty = lp.GetNum("quantity", lp.GetNum("qty", 0));
                        double avg = lp.GetNum("avg_price", 0);
                        double mk = lp.GetNum("last_price", avg);
                        double pnl = lp.GetNum("open_pnl_usd", 0);
                        liveRows.Add(new PosRow(vLbl, sym.ToUpperInvariant(), qty.ToString("0.####"), avg.ToString("N2"), mk.ToString("N2"), $"{(pnl >= 0 ? "+" : "-")}${Math.Abs(pnl):N2}"));
                    }
                }

                double eq = st.GetNum("equity", d.GetNum("equity", 0));
                double brokerEq = radarAcct.GetNum("liquidation_value_usd", 0);
                bool kill = d.GetBool(false, "kill_switch") || st.GetBool(false, "kill_switch");
                string mode = d.GetPathStr("paper", "system", "execution_mode");
                string eqPart = brokerEq > 0
                    ? $"模拟:${eq:N2} · 实盘:${brokerEq:N2}"
                    : $"净值:${eq:N2}";
                string summary = $"模式:{mode.ToUpperInvariant()} · {_host.MaskAmount(eqPart)} · 实盘:{liveRows.Count} · 模拟:{posRows.Count} · 急停:{(kill ? "已触发" : "正常")}";

                Dispatcher.UIThread.Post(() =>
                {
                    _summaryTxt.Text = summary;
                    _livePosGrid.SetRows(liveRows, r => [r.Market, r.Symbol, r.Qty, r.AvgPx, r.MarkPx, r.PnlTxt]);
                    _posGrid.SetRows(posRows, r => [r.Market, r.Symbol, r.Qty, r.AvgPx, r.MarkPx, r.PnlTxt]);
                    _ordersGrid.SetRows(orderRows, r => [r.OrderId, r.Symbol, r.Side, r.Qty, r.Price, r.Status]);
                    _fillsGrid.SetRows(fillRows, r => [r.Time, r.Symbol, r.Side, r.Qty, r.FillPx, r.Slippage]);
                });
            }

            if (_expanded && _activeTab == "risk")
            {
                var rk = await _host.Api.GetSwrAsync("/api/risk/overview", TimeSpan.FromSeconds(5), forceNetwork: false, suppressAuthEvent: true, timeoutSec: 8);
                var rc = await _host.Api.GetSwrAsync("/api/reconcile/status", TimeSpan.FromSeconds(5), forceNetwork: false, suppressAuthEvent: true, timeoutSec: 8);
                string txt = $"[风控中心]\n{(rk.Ok ? FormatCompactJson(rk.Data) : rk.Error)}\n\n[账本对账]\n{(rc.Ok ? FormatCompactJson(rc.Data) : rc.Error)}";
                Dispatcher.UIThread.Post(() => _riskTxt.Text = txt);
            }
        }
        finally
        {
            _refreshBusy = false;
        }
    }

    private static string FormatCompactJson(JsonElement el)
    {
        try
        {
            string raw = JsonSerializer.Serialize(el, new JsonSerializerOptions { WriteIndented = true });
            return raw.Length > 2600 ? raw[..2600] + "\n... (已截断)" : raw;
        }
        catch { return el.ToString(); }
    }
}
