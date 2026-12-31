using System.Reflection;
using System.Text.Json;
using Avalonia.Controls;
using PrismQuantDesktop;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Services;

internal static partial class TerminalCheck
{
    private static void CheckAlertRouting()
    {
        var spot = new PriceAlertRule { Market = "crypto", Venue = "binance", ProductType = "spot", Symbol = "BTCUSDT", Threshold = 20 };
        var perp = new PriceAlertRule { Market = "crypto", Venue = "binance", ProductType = "perpetual", Symbol = "BTCUSDT", Threshold = 20 };
        var other = new PriceAlertRule { Market = "crypto", Venue = "okx", ProductType = "perpetual", Symbol = "BTCUSDT", Threshold = 20 };
        var missing = new PriceAlertRule { Market = "crypto", Symbol = "BTCUSDT", Threshold = 20 };
        var change = new PriceAlertRule { Market = "crypto", Venue = "binance", ProductType = "spot", Symbol = "BTCUSDT", Condition = "pct_move", Threshold = 1 };
        const BindingFlags flags = BindingFlags.NonPublic | BindingFlags.Static;
        var service = typeof(PriceAlertService);
        var list = service.GetField("_rules", flags)!;
        object channel = typeof(PriceAlertRule).GetProperty("Channel", Private)!.GetValue(spot)!;
        var evaluate = service.GetMethod("EvaluateQuote", flags)!;
        list.SetValue(null, new List<PriceAlertRule> { spot, perp, other, missing, change });
        try
        {
            evaluate.Invoke(null, [channel, spot.Symbol, 21d, null]);
            Check(spot.LastTriggeredUtc.HasValue && !perp.LastTriggeredUtc.HasValue && !other.LastTriggeredUtc.HasValue,
                "预警同时命中了不同产品或其他渠道");
            Check(!change.LastTriggeredUtc.HasValue && !missing.LastTriggeredUtc.HasValue &&
                PriceAlertService.DescribeRule(missing).Contains("未绑定"), "缺少涨幅或来源的预警被触发");
            evaluate.Invoke(null, [channel, spot.Symbol, 21d, -1.5d]);
            Check(change.LastTriggeredUtc.HasValue, "负涨跌幅绝对值未触发预警");
            PriceAlertRule Add(string kind, int days = 7) => (PriceAlertRule)service.GetMethod("AddRule", flags)!
                .Invoke(null, [channel, spot.Symbol, kind, 30d, true, days, "测试"])!;
            var cross = Add("cross");
            var down = Add("down");
            var stale = Add("up",-1);
            var rsi = Add("rsi_up");
            evaluate.Invoke(null, [channel, spot.Symbol, 29d, null]);
            Check(!cross.LastTriggeredUtc.HasValue, "首次报价伪造穿越");
            evaluate.Invoke(null, [channel, spot.Symbol, 31d, null]);
            Check(!cross.Enabled && cross.LastTriggeredUtc.HasValue && down.Enabled && !stale.LastTriggeredUtc.HasValue &&
                !rsi.LastTriggeredUtc.HasValue, "仅一次、方向或过期处理失败");
            service.GetMethod("Evaluate", flags)!.Invoke(null, [channel, spot.Symbol, 25d, null, (29d,31d)]);
            Check(!rsi.Enabled && down.Enabled, "指标触发串入价格规则");
            evaluate.Invoke(null, [channel, spot.Symbol, 29d, null]);
            Check(!down.Enabled, "下穿未触发");
            service.GetMethod("BindRule", flags)!.Invoke(null, [missing.Id, channel]);
            evaluate.Invoke(null, [channel, spot.Symbol, 21d, null]);
            Check(missing.LastTriggeredUtc.HasValue && PriceAlertService.DescribeRule(missing).Contains("币安现货"),
                "原预警绑定后没有按选定渠道触发");
        }
        finally
        {
            foreach (var rule in PriceAlertService.GetAll()) PriceAlertService.RemoveRule(rule.Id);
        }
    }

    private static void CheckTicker(MainWindow shell, Offline offline)
    {
        var host = Get<WorkstationHost>(shell, "_host");
        var mini = new MiniTickerWindow(() => { }, (_, _) => { }) { ShowActivated = false, Topmost = false };
        Set(shell, "_miniTicker", mini);
        var drawer = Get<EngineDockDrawer>(shell, "_engineDrawer");
        var positions = Get<SkiaMarketGrid>(drawer, "_posGrid");
        var livePositions = Get<SkiaMarketGrid>(drawer, "_livePosGrid");
        var amount = Get<TextBlock>(mini, "_eqTxt");
        var stocks = Get<TextBlock>(shell, "_tickerEquityTxt");
        var crypto = Get<TextBlock>(shell, "_tickerCryptoTxt");
        var summary = Get<TextBlock>(drawer, "_summaryTxt");
        string mode = "live", venue = "schwab";
        bool missing = false;
        offline.ChannelResponse = uri => Task.FromResult(missing ? "{}" : uri.AbsolutePath switch
        {
            "/api/status" => JsonSerializer.Serialize(new
            {
                system = new { venue, execution_mode = mode, active_domain = "tradfi" },
                status = new { mode, equity = 8102, positions = new { X = new { qty = 4, avg_price = 23 } } },
                paper_ledger = new { equity = 8102, positions = new { X = new { qty = 4, avg_price = 23 } } },
                risk_radar = new { venue = "ibkr", account = new { liquidation_value_usd = 4952 },
                    positions = new[] { new { symbol = "Y", qty = 2 } } },
            }),
            "/api/crypto/omni" => """{"venue":"bybit","alpha_x":{"equity_usd":4123}}""",
            _ => "{}",
        });
        void Refresh()
        {
            Finish((Task)Call(shell, "RefreshAccountTickerAsync")!);
            Finish(drawer.RefreshAsync(false));
            Pump(50);
        }
        try
        {
            var view = Get<ContentControl>(shell, "_viewHost");
            double baseline = view.Bounds.Height;
            drawer.SetExpanded(true);
            Pump(300);
            Check(view.Bounds.Height >= Math.Min(baseline - 1, 610), "紧凑窗口展开监控后挤压了首页面板");
            drawer.SetExpanded(false);
            Pump(260);
            Check(Math.Abs(view.Bounds.Height - baseline) <= 1 && !Get<Border>(drawer, "_bodyHost").IsVisible,
                "监控收起后工作区没有恢复");
            stocks.Text = "$8,102"; crypto.Text = "$4,123"; amount.Text = "$8,102";
            host.TogglePrivacyMask();
            Check(new[] { stocks, crypto, amount }.All(t => t.Text!.Contains("••••") && !t.Text.Any(char.IsDigit)),
                "隐匿没有立即遮蔽底栏和悬浮窗");
            host.TogglePrivacyMask();
            Refresh();
            Check(!stocks.Text!.Any(char.IsDigit) && !amount.Text!.Any(char.IsDigit) && !crypto.Text!.Any(char.IsDigit),
                "无匹配实盘账本或错源加密账户保留了旧余额");
            Check(positions.RowCount == 0 && livePositions.RowCount == 0 && !summary.Text!.Contains("4,952"),
                "监控抽屉混入了模拟持仓或其他渠道实盘");
            mode = "paper";
            Refresh();
            Check(stocks.Text!.Contains("8,102") && amount.Text!.Contains("8,102") && !crypto.Text!.Contains("4,123"),
                "底栏没有采用对应模式的同渠道账户");
            Check(positions.RowCount == 1 && Cells(positions, 0)[4] == "—" && Cells(positions, 0)[5] == "—",
                "抽屉把成本当成现价，或把未知盈亏填成了零");
            host.TogglePrivacyMask();
            Check(positions.RowCount == 0 && !summary.Text!.Any(char.IsDigit), "遮罩期间监控抽屉残留金额或持仓");
            host.TogglePrivacyMask();
            Refresh();
            venue = "ibkr";
            Refresh();
            Check(positions.RowCount == 0 && !amount.Text!.Contains("8,102"), "切换到错源响应后抽屉或悬浮窗保留了原账户");
            offline.ChannelResponse = uri => Task.FromResult(uri.AbsolutePath == "/api/status" ? BrokerSample("schwab") : "{}");
            Refresh();

            Refresh();
            Check(Get<TextBlock>(shell, "_tickerMarketTxt").Text == "美股", "未知交易时段强制显示美东");

            Check(stocks.Text!.Contains("实盘只读") && stocks.Text.Contains("3,201"), "底栏漏读独立嘉信快照");
            offline.ChannelResponse = uri => Task.FromResult(uri.AbsolutePath == "/api/status" && uri.Query.Contains("venue=binance")
                ? """{"system":{"venue":"binance","execution_mode":"live","active_domain":"crypto"},"live_ledger":{"equity":7001}}"""
                : """{"venue":"binance","alpha_x":{"venue":"binance","execution_mode":"paper","equity_usd":4023}}""");
            Refresh();
            Check(crypto.Text!.Contains("实盘") && crypto.Text.Contains("7,001") && !crypto.Text.Contains("4,023"), "底栏把合约实盘当成模拟盘");
            try
            {
                HomeLayoutService.Current.CryptoSource = "paper";
                Refresh();
                Check(!crypto.Text!.Any(char.IsDigit), "底栏模拟模式泄露实盘金额");
            }
            finally { HomeLayoutService.Current.CryptoSource = "auto"; }
            offline.ChannelResponse = _ => Task.FromResult("{}");
            missing = true;
            Refresh();
            Check(!summary.Text!.Contains("0.00") && !summary.Text.Contains("未触发"), "无回执时监控抽屉虚报余额或安全状态");
        }
        finally
        {
            mini.Close();
            Set(shell, "_miniTicker", null!);
            offline.ChannelResponse = null;
        }
    }
}
