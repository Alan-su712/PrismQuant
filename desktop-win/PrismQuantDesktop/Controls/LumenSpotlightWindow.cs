using System.Text.Json;
using System.Text.RegularExpressions;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Input;
using Avalonia.Layout;
using Avalonia.Media;
using Avalonia.Threading;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Controls;

/// <summary>
/// Lumen Spotlight 全局悬浮量子指令台（系统级热键 Alt+Space 任意桌面随时呼出）：
/// - 空输入即览三市场总净值、Alpha-X 与预测市场实时脉冲
/// - 输入任意美股/加密代码（如 nvda / btc）秒出 Skia 实时迷你走势 + L1/L2 买一卖一
/// - 一行极速交易指令（buy nvda 500 / sell btc 1000 limit 95000 / flatten nvda / kill）带实时滑点预检确认
/// - 输入 "? 问题" 一键呼出 Lumen AI Co-Pilot 解答
/// </summary>
public sealed class LumenSpotlightWindow : Window
{
    private readonly WorkstationHost _host;
    private readonly Action<string> _onAskCopilot;
    private readonly TextBox _input;
    private readonly TextBlock _statusMeta = new() { Text = "Alt+Space 随时呼出 · 输入代码查行情 · buy/sell 极速预检 · ? 问 AI", FontSize = 11, Classes = { "caption" } };
    private readonly StackPanel _resultArea = new() { Spacing = 8 };
    private readonly LineChartControl _miniChart = new() { Height = 108, EmptyText = "" };
    private readonly DispatcherTimer _debounce = new() { Interval = TimeSpan.FromMilliseconds(220) };

    private PendingOrderCmd? _pendingOrder;
    private string _activeLookupMarket = "tradfi";
    private string _activeLookupSymbol = "";

    private sealed record PendingOrderCmd(string Side, string Market, string Symbol, double AmountUsd, string OrderType, double? LimitPrice);

    private static readonly Regex RxOrderCmd = new(
        @"^(buy|sell)\s+([a-zA-Z0-9._-]+)\s+(\d+(?:\.\d+)?)(?:\s+(limit|post_only|twap|vwap|market))?(?:\s+(\d+(?:\.\d+)?))?$",
        RegexOptions.IgnoreCase | RegexOptions.Compiled);

    public LumenSpotlightWindow(WorkstationHost host, Action<string> onAskCopilot)
    {
        _host = host;
        _onAskCopilot = onAskCopilot;

        Title = "Lumen Spotlight";
        Width = 680;
        SizeToContent = SizeToContent.Height;
        MaxHeight = 520;
        CanResize = false;
        ShowInTaskbar = false;
        Topmost = true;
        SystemDecorations = SystemDecorations.None;
        Background = Brushes.Transparent;

        _input = new TextBox
        {
            Watermark = "输入代码 (NVDA / BTC)、指令 (buy nvda 500 / kill) 或 ? 提问 AI…",
            FontSize = 15,
            Background = Brushes.Transparent,
            BorderThickness = new Thickness(0),
            VerticalAlignment = VerticalAlignment.Center,
            Classes = { "search-bare" },
        };
        _input.TextChanged += (_, _) =>
        {
            _debounce.Stop();
            _debounce.Start();
        };
        _debounce.Tick += (_, _) =>
        {
            _debounce.Stop();
            _ = EvaluateQueryAsync(_input.Text ?? "");
        };

        var searchRow = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*,Auto"), Margin = new Thickness(16, 12, 14, 10) };
        var ico = UiFactory.MakePrismLogo(24);
        ico.Margin = new Thickness(0, 0, 12, 0);
        var kbdPill = UiFactory.Badge("Alt+Space", out _, "#38BDF8", "#2438BDF8");
        Grid.SetColumn(ico, 0); Grid.SetColumn(_input, 1); Grid.SetColumn(kbdPill, 2);
        searchRow.Children.Add(ico); searchRow.Children.Add(_input); searchRow.Children.Add(kbdPill);

        var sep = new Border { Height = 1 };
        sep.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));

        var bodyWrap = new Border { Padding = new Thickness(16, 10, 16, 12), Child = _resultArea };
        var foot = new Border
        {
            BorderThickness = new Thickness(0, 1, 0, 0),
            Padding = new Thickness(16, 7),
            Child = _statusMeta,
        };
        foot.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));

        var stack = new StackPanel();
        stack.Children.Add(searchRow);
        stack.Children.Add(sep);
        stack.Children.Add(bodyWrap);
        stack.Children.Add(foot);

        var shell = new Border
        {
            CornerRadius = new CornerRadius(8),
            BorderThickness = new Thickness(0),
            Child = stack,
        };
        shell.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfacePopupGlassBrush"));

        Content = shell;

        Opened += (_, _) => NativeWindowChrome.ApplyWin11Acrylic(this);
        KeyDown += async (_, e) =>
        {
            if (e.Key == Key.Escape) { e.Handled = true; Hide(); }
            else if (e.Key == Key.Enter) { e.Handled = true; await ExecuteCurrentAsync(); }
        };
        Deactivated += (_, _) => Hide();
    }

    public void ToggleAndFocus()
    {
        if (IsVisible)
        {
            Hide();
            return;
        }
        PositionTopCenter();
        _input.Text = "";
        _pendingOrder = null;
        Show();
        Activate();
        _input.Focus();
        _ = EvaluateQueryAsync("");
    }

    private void PositionTopCenter()
    {
        try
        {
            var scr = Screens.Primary;
            if (scr == null) return;
            var wa = scr.WorkingArea;
            double scale = RenderScaling > 0 ? RenderScaling : 1.0;
            int wPx = (int)Math.Round(Width * scale);
            int x = wa.X + (wa.Width - wPx) / 2;
            int y = wa.Y + (int)(wa.Height * 0.16);
            Position = new PixelPoint(x, y);
        }
        catch { }
    }

    private static (string Market, string Symbol) GuessSymbol(string raw)
    {
        string u = raw.Trim().ToUpperInvariant().Replace("/", "").Replace("-", "");
        bool isCrypto = u.EndsWith("USDT") || u.EndsWith("USDC") || u is "BTC" or "ETH" or "SOL" or "BNB" or "XRP" or "DOGE" or "SUI" or "AVAX" or "LINK" or "ADA" or "HYPE";
        if (isCrypto)
        {
            if (!u.EndsWith("USDT") && !u.EndsWith("USDC")) u += "USDT";
            return ("crypto", u);
        }
        return ("tradfi", u);
    }

    private async Task EvaluateQueryAsync(string raw)
    {
        string q = raw.Trim();
        _pendingOrder = null;
        _activeLookupSymbol = "";
        _resultArea.Children.Clear();

        if (string.IsNullOrEmpty(q))
        {
            await RenderOverviewCardsAsync();
            return;
        }

        if (q.StartsWith("?") || q.StartsWith("？"))
        {
            string prompt = q[1..].Trim();
            _resultArea.Children.Add(MakeSpotlightActionCard(
                "向 Lumen AI Co-Pilot 提问",
                string.IsNullOrEmpty(prompt) ? "输入你想问的组合风控、行情归因或策略问题…" : $"「{prompt}」· 按 Enter 在主窗 AI 指挥官中深度分析",
                "AI", "#A78BFA",
                () => { Hide(); _onAskCopilot(string.IsNullOrEmpty(prompt) ? "请总结当前三市场资产与风控状态" : prompt); }));
            return;
        }

        if (q.Equals("kill", StringComparison.OrdinalIgnoreCase))
        {
            _resultArea.Children.Add(MakeSpotlightActionCard(
                "触发全局紧急停止 (Kill Switch)",
                "按 Enter 打开紧急停止确认弹窗，撤消活动开仓委托并冻结新开仓",
                "CRITICAL", "#EF4444",
                () => { Hide(); _host.OwnerWindow.Show(); _host.OpenKillDialog(); }));
            return;
        }

        if (q.StartsWith("flatten ", StringComparison.OrdinalIgnoreCase))
        {
            var (mkt, sym) = GuessSymbol(q[8..]);
            _resultArea.Children.Add(MakeSpotlightActionCard(
                $"一键平仓 {sym} ({mkt.ToUpperInvariant()})",
                "按 Enter 提交模拟盘全仓市价平仓指令",
                "FLATTEN", "#F59E0B",
                async () =>
                {
                    var res = await _host.Api.PostAsync("/api/terminal/flatten", new { market = mkt, symbol = sym, mode = "paper" });
                    if (res.Ok) AudioRadarService.PlayTradeFill();
                    _host.Notify(res.Ok ? $"Spotlight 已平仓 {sym}" : res.Error, !res.Ok);
                    Hide();
                }));
            return;
        }

        var mOrd = RxOrderCmd.Match(q);
        if (mOrd.Success)
        {
            string side = mOrd.Groups[1].Value.ToUpperInvariant();
            var (mkt, sym) = GuessSymbol(mOrd.Groups[2].Value);
            double usd = double.TryParse(mOrd.Groups[3].Value, out var a) ? a : 500;
            string otype = string.IsNullOrWhiteSpace(mOrd.Groups[4].Value) ? "MARKET" : mOrd.Groups[4].Value.ToUpperInvariant();
            double? lpx = double.TryParse(mOrd.Groups[5].Value, out var lp) ? lp : null;
            _pendingOrder = new PendingOrderCmd(side, mkt, sym, usd, otype, lpx);

            var prev = await _host.Api.PostAsync("/api/terminal/order-preview", new
            {
                market = mkt, symbol = sym, side, order_type = otype, size_mode = "usd", amount = usd, limit_price = lpx, mode = "paper",
            }, suppressAuthEvent: true, timeoutSec: 8);

            string detail = prev.Ok
                ? $"预估成交 {prev.Data.GetNum("qty"):0.####} · 参考价 {JsonExt.FmtPx(prev.Data.GetDouble("ref_price"))} · 滑点 {prev.Data.GetNum("est_impact_bps"):F2}bp · 费用 ${prev.Data.GetNum("est_fee_usd"):F3} · 集中度 {prev.Data.GetNum("post_trade_concentration_pct"):F1}%"
                : "正在获取实时盘口预检…";
            _resultArea.Children.Add(MakeSpotlightActionCard(
                $"极速下单预检：{side} {sym} · ${usd:N0} ({otype} · 模拟盘)",
                detail + "  [按 Enter 立即提交]",
                side, side == "BUY" ? "#22C55E" : "#EF4444",
                () => _ = ExecutePendingOrderAsync()));
            return;
        }

        // 默认作为标的代码查询实时报价 + Skia 迷你走势
        if (q.Length <= 14 && q.All(c => char.IsLetterOrDigit(c) || c is '.' or '-' or '/'))
        {
            var (mkt, sym) = GuessSymbol(q);
            _activeLookupMarket = mkt;
            _activeLookupSymbol = sym;
            await RenderSymbolMiniCardAsync(mkt, sym);
        }
    }

    private async Task RenderOverviewCardsAsync()
    {
        var tSt = _host.Api.GetAsync($"/api/status?venue={Uri.EscapeDataString(_host.ActiveTradfiVenue)}", suppressAuthEvent: true, timeoutSec: 5);
        var tCr = _host.Api.GetAsync("/api/crypto/omni", suppressAuthEvent: true, timeoutSec: 5);
        var tPm = _host.Api.GetAsync("/api/prediction/overview", suppressAuthEvent: true, timeoutSec: 5);
        await Task.WhenAll(tSt, tCr, tPm);

        double usEq = tSt.Result.Ok ? tSt.Result.Data.GetObj("status").GetNum("equity", 0) : 0;
        double crEq = tCr.Result.Ok ? tCr.Result.Data.GetObj("alpha_x").GetNum("equity_usd", 0) : 0;
        double pmEq = tPm.Result.Ok ? tPm.Result.Data.GetObj("ledger").GetNum("equity_usd", 0) : 0;

        var row = new Grid { ColumnDefinitions = new ColumnDefinitions("*,8,*,8,*") };
        Border MiniKpi(string t, string v, string hex)
        {
            var sp = new StackPanel { Spacing = 2 };
            sp.Children.Add(new TextBlock { Text = t, FontSize = 10.5, Classes = { "muted" } });
            sp.Children.Add(new TextBlock { Text = v, FontSize = 16, FontWeight = FontWeight.Bold, Classes = { "mono" }, Foreground = new SolidColorBrush(Color.Parse(hex)) });
            var b = new Border { CornerRadius = new CornerRadius(8), BorderThickness = new Thickness(1), Padding = new Thickness(10, 7), Child = sp };
            b.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceSubtleBrush"));
            b.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
            return b;
        }
        var c1 = MiniKpi("美股净值", usEq > 0 ? $"${usEq:N2}" : "--", "#60A5FA");
        var c2 = MiniKpi("Alpha-X 加密", crEq > 0 ? $"${crEq:N2}" : "--", "#F59E0B");
        var c3 = MiniKpi("Polymarket 预测", pmEq > 0 ? $"${pmEq:N2}" : "--", "#A78BFA");
        Grid.SetColumn(c1, 0); Grid.SetColumn(c2, 2); Grid.SetColumn(c3, 4);
        row.Children.Add(c1); row.Children.Add(c2); row.Children.Add(c3);
        _resultArea.Children.Add(row);

        var quickRow = new WrapPanel { Orientation = Orientation.Horizontal };
        void AddQuick(string label, Action act)
        {
            var btn = new Button { Content = label, Classes = { "ghost" }, Padding = new Thickness(9, 4), FontSize = 11.5, Margin = new Thickness(0, 0, 6, 4) };
            btn.Click += (_, _) => { Hide(); act(); };
            quickRow.Children.Add(btn);
        }
        AddQuick("Lumen 作战墙 →", () => { RestoreMain(); _host.Navigate("mission"); });
        AddQuick("图表交易 · NVDA →", () => { RestoreMain(); _host.OpenTrade("tradfi", "NVDA"); });
        AddQuick("图表交易 · BTC →", () => { RestoreMain(); _host.OpenTrade("crypto", "BTCUSDT"); });
        AddQuick("呼出 AI 指挥官 →", () => { RestoreMain(); _onAskCopilot("请生成今日跨市场持仓与风险摘要"); });
        AddQuick("组合风控与对账 →", () => { RestoreMain(); _host.Navigate("risk"); });
        _resultArea.Children.Add(quickRow);
    }

    private async Task RenderSymbolMiniCardAsync(string mkt, string sym)
    {
        var tBk = _host.Api.GetAsync($"/api/terminal/book-trades?market={mkt}&symbol={Uri.EscapeDataString(sym)}", suppressAuthEvent: true, timeoutSec: 6);
        var tKl = _host.Api.GetAsync($"/api/terminal/klines?market={mkt}&symbol={Uri.EscapeDataString(sym)}&interval=1h&limit=48", suppressAuthEvent: true, timeoutSec: 6);
        await Task.WhenAll(tBk, tKl);
        if (_activeLookupSymbol != sym) return;

        var bk = tBk.Result.Ok ? tBk.Result.Data.GetObj("book") : default;
        double px = bk.GetDouble("last_price", "mid_price") ?? 0;
        double bid = bk.GetDouble("bid") ?? 0;
        double ask = bk.GetDouble("ask") ?? 0;
        double spread = bk.GetDouble("spread_bps") ?? 0;

        var hdr = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
        var hl = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8, VerticalAlignment = VerticalAlignment.Center };
        hl.Children.Add(UiFactory.Badge(mkt == "crypto" ? "加密永续" : "美股", out _, mkt == "crypto" ? "#F59E0B" : "#60A5FA", mkt == "crypto" ? "#24F59E0B" : "#2460A5FA"));
        hl.Children.Add(new TextBlock { Text = sym, FontSize = 16, FontWeight = FontWeight.Bold });
        hl.Children.Add(new TextBlock { Text = px > 0 ? $"${JsonExt.FmtPx(px)}" : "--", FontSize = 16, FontWeight = FontWeight.Bold, Classes = { "mono" } });
        var hr = new TextBlock { Text = $"买一 {JsonExt.FmtPx(bid > 0 ? bid : null)} · 卖一 {JsonExt.FmtPx(ask > 0 ? ask : null)} · 点差 {spread:F1}bp", FontSize = 11, Classes = { "muted", "mono" }, VerticalAlignment = VerticalAlignment.Center };
        Grid.SetColumn(hl, 0); Grid.SetColumn(hr, 1);
        hdr.Children.Add(hl); hdr.Children.Add(hr);
        _resultArea.Children.Add(hdr);

        if (tKl.Result.Ok)
        {
            var bars = tKl.Result.Data.GetObj("klines").GetArr("candles");
            var closes = bars.Select(b => b.GetDouble("c", "close") ?? 0).Where(v => v > 0).ToList();
            if (closes.Count >= 2)
            {
                bool up = closes[^1] >= closes[0];
                _miniChart.SetData([new ChartSeries(sym, Color.Parse(up ? "#22C55E" : "#EF4444"), closes, FillArea: true)], [], prefix: "$");
                _resultArea.Children.Add(_miniChart);
            }
        }

        var acts = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8 };
        var bOpen = new Button { Content = $"打开 {sym} 图表 (Enter)", Classes = { "primary" }, Padding = new Thickness(10, 4), FontSize = 11.5 };
        bOpen.Click += (_, _) => { Hide(); RestoreMain(); _host.OpenTrade(mkt, sym); };
        var bStar = new Button { Content = WatchlistService.Contains(mkt, sym) ? "★ 已在自选" : "☆ 加入自选", Classes = { "ghost" }, Padding = new Thickness(10, 4), FontSize = 11.5 };
        bStar.Click += (_, _) => { WatchlistService.AddOrPin(mkt, sym); _host.Toast($"已将 {sym} 加入自选栏", "ok"); bStar.Content = "★ 已在自选"; };
        var bBuy = new Button { Content = $"模拟买入 $500", Classes = { "success" }, Padding = new Thickness(10, 4), FontSize = 11.5 };
        bBuy.Click += (_, _) => { _input.Text = $"buy {sym} 500"; };
        acts.Children.Add(bOpen); acts.Children.Add(bStar); acts.Children.Add(bBuy);
        _resultArea.Children.Add(acts);
    }

    private async Task ExecuteCurrentAsync()
    {
        string q = (_input.Text ?? "").Trim();
        if (_pendingOrder != null) { await ExecutePendingOrderAsync(); return; }
        if (q.StartsWith("?") || q.StartsWith("？"))
        {
            Hide(); RestoreMain();
            _onAskCopilot(q.Length > 1 ? q[1..].Trim() : "请分析当前组合风险");
            return;
        }
        if (q.Equals("kill", StringComparison.OrdinalIgnoreCase))
        {
            Hide(); RestoreMain(); _host.OpenKillDialog();
            return;
        }
        if (!string.IsNullOrEmpty(_activeLookupSymbol))
        {
            Hide(); RestoreMain(); _host.OpenTrade(_activeLookupMarket, _activeLookupSymbol);
        }
    }

    private async Task ExecutePendingOrderAsync()
    {
        var ord = _pendingOrder;
        if (ord == null) return;
        var res = await _host.Api.PostAsync("/api/terminal/order", new
        {
            market = ord.Market, symbol = ord.Symbol, side = ord.Side, order_type = ord.OrderType,
            size_mode = "usd", amount = ord.AmountUsd, limit_price = ord.LimitPrice, mode = "paper", fast_order = true,
        });
        if (res.Ok) AudioRadarService.PlayTradeFill();
        _host.Notify(res.Ok ? $"Lumen Spotlight 极速下单成功：{ord.Side} {ord.Symbol} ${ord.AmountUsd:N0}" : $"下单失败：{res.Error}", !res.Ok);
        Hide();
    }

    private void RestoreMain()
    {
        if (_host.OwnerWindow is MainWindow mw) mw.RestoreFromTray();
    }

    private static Border MakeSpotlightActionCard(string title, string sub, string badge, string hex, Action onClick)
    {
        var g = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
        var l = new StackPanel { Spacing = 3 };
        l.Children.Add(new TextBlock { Text = title, FontSize = 13.5, FontWeight = FontWeight.SemiBold });
        l.Children.Add(new TextBlock { Text = sub, FontSize = 11.5, Classes = { "muted" }, TextWrapping = TextWrapping.Wrap });
        var bd = UiFactory.Badge(badge, out _, hex, $"#24{hex.TrimStart('#')}");
        Grid.SetColumn(l, 0); Grid.SetColumn(bd, 1);
        g.Children.Add(l); g.Children.Add(bd);
        var card = new Border { CornerRadius = new CornerRadius(9), BorderThickness = new Thickness(1), Padding = new Thickness(12, 9), Cursor = new Cursor(StandardCursorType.Hand), Child = g };
        card.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceSubtleBrush"));
        card.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderHoverBrush"));
        card.PointerPressed += (_, _) => onClick();
        return card;
    }
}
