using System.Text.Json;
using Avalonia.Controls;
using Avalonia.VisualTree;
using PrismQuantDesktop;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Services;
using PrismQuantDesktop.Views;

internal static partial class TerminalCheck
{
    private static void CheckDerivatives(MainWindow shell, ContentControl content, Offline offline)
    {
        var paths = new System.Collections.Concurrent.ConcurrentQueue<Uri>();
        int before = offline.OtherWrites;
        var prior = offline.ChannelResponse;
        try
        {
            offline.ChannelResponse = uri => Task.FromResult(uri.AbsolutePath != "/api/terminal/quotes" ? "{}" :
                uri.Query.Contains("QQQUSDT") ? """{"ok":false,"market":"crypto","venue":"binance","product_type":"spot","feed_source":"unavailable","quotes":{}}""" :
                """{"ok":true,"market":"crypto","venue":"binance","product_type":"spot","feed_source":"binance_spot_ticker_24h","quotes":{"BTCUSDT":{"price":123,"change_pct":1.5}}}""");
            var batch = typeof(WorkstationHost).Assembly.GetType("PrismQuantDesktop.Services.QuoteBatch")!;
            var read = (Task)batch.GetMethod("LoadAsync")!.Invoke(null,
                [Get<WorkstationHost>(shell, "_host"), "crypto", new[] { "BTCUSDT", "QQQUSDT" }, TimeSpan.Zero])!;
            Finish(read);
            var result = read.GetType().GetProperty("Result")!.GetValue(read);
            var prices = (Dictionary<string, (double, double?)>)batch.GetProperty("Quotes")!.GetValue(result)!;
            Check(prices.Count == 1 && prices.GetValueOrDefault("BTCUSDT") == (123, 1.5), "无效现货代码不应拖垮其他交易对的价格和涨跌幅");
        }
        finally { offline.ChannelResponse = prior; }
        bool mismatch = false, empty = false, flat = false;
        int missing = 3;
        var stamp = DateTimeOffset.UtcNow;
        string ledgerMode = "paper";
        offline.ChannelResponse = uri =>
        {
            paths.Enqueue(uri);
            if (uri.AbsolutePath == "/api/crypto/carry-overview")
                return Task.FromResult("""
                    {"ok":true,"available":true,"venue":"binance","pool_mode":"crypto_major","effective_feed_venue":"binance",
                     "rows":[{"symbol":"ETHUSDT","venue":"BINANCE","funding_rate_pct":0.026,"funding_interval_sec":null,"funding_apr_pct":98.1},
                             {"symbol":"BTCUSDT","venue":"BINANCE","funding_rate_pct":0.015,"funding_interval_sec":14400,"annualized_funding_pct":32.85},
                             {"symbol":"SOLUSDT","venue":"BYBIT","funding_rate_pct":0.085}]}
                    """);
            if (uri.AbsolutePath == "/api/crypto/omni")
            {
                string venue = System.Web.HttpUtility.ParseQueryString(uri.Query)["venue"] ?? "binance";
                return Task.FromResult(JsonSerializer.Serialize(new
                {
                    ok = true, venue, config = new { venue, crypto_scan_pool = "crypto_major", execution_mode = "paper", crypto_trade_scope = "crypto_major" },
                    alpha_x = empty ? (object)new { venue, equity_usd = 10000, positions = new { }, cycles_run = 0 } :
                        new { venue = mismatch ? "bybit" : venue, equity_usd = 589.21, execution_mode = ledgerMode,
                        strategy_mode = "meta_carry_4h", updated_utc = stamp,
                        meta_carry_meta = new { updated_utc = flat ? stamp.AddSeconds(-2) : stamp.AddMinutes(-8), interval = "4h" },
                        meta_carry_summary = new { ok = true, symbols_evaluated = 10, target_count = 0, pending_count = 0 },
                        positions = flat ? [] : new[] { new { symbol = "ETHUSDT", qty = 3, side = "SHORT" } } },
                    attribution = new { venue, updated_utc = stamp, closed_trades_count = 3, unverified_trades_count = missing, win_rate_pct = missing == 3 ? 0 : 50 },
                    scan = new { venue, pool_mode = "crypto_major", effective_feed_venue = mismatch ? "binance_vision" : venue,
                        rows = new[] { new { symbol = "BTCUSDT", mark_price = 79451.0, funding_rate_pct = .017 } } },
                }));
            }
            if (uri.AbsolutePath == "/api/crypto/attribution")
                return Task.FromResult("""{"alpha_x":{"venue":"bybit","equity_usd":123467}}""");
            if (uri.AbsolutePath == "/api/terminal/quotes" && uri.Query.Contains("venue=bitget"))
                return Task.FromResult(MarketResponse(uri).Replace("bitget_perpetual_ticker_24h", "binance_spot_ticker_24h"));
            return Task.FromResult(MarketResponse(uri));
        };
        try
        {
            shell.NavigateTo("crypto");
            Pump(230);
            var page = (CryptoView)content.Content!;
            Finish(page.RefreshAsync(false));
            var table = page.GetVisualDescendants().OfType<SkiaMarketGrid>().FirstOrDefault(g => g.IsEffectivelyVisible && g.RowCount > 0);
            Check(new[] { "binance", "bybit", "okx", "bitget" }.All(v => paths.Any(u => u.AbsolutePath == "/api/terminal/quotes" &&
                u.Query.Contains($"venue={v}") && u.Query.Contains("product_type=perpetual"))), "永续看板缺少同一产品的四方最新成交对照");
            Check(table != null && Cells(table, 0).Contains("60234.00") && !Cells(table, 0).Contains("60345.00"), "合约对照未排除误标现货的批量应答");
            Check(!paths.Any(u => u.AbsolutePath == "/api/crypto/attribution"), "拉取合约账户时仍使用未指定渠道的归因");
            void Tab(string key)
            {
                Click(Get<Dictionary<string, Button>>(Get<object>(page, "_tabs"), "_buttons")[key]);
                Pump();
                Finish(page.RefreshAsync(false));
            }
            Tab("paper");
            var host = Get<WorkstationHost>(shell, "_host");
            var positions = Get<SkiaMarketGrid>(page, "_gridPos");
            var equity = Get<TextBlock>(page, "_k1Val");
            Check(Get<TextBlock>(page, "_posMeta").Text!.Contains("滞后"), "永续模拟页未区分策略时间与账本时间");
            Check(positions.RowCount == 1 && equity.Text!.Contains("589.21") && Cells(positions, 0).Contains("—"),
                "合约持仓展示了未提供的盈亏或资金");
            host.TogglePrivacyMask();
            Check(positions.RowCount == 0 && !equity.Text!.Any(char.IsDigit), "合约隐匿保留了持仓、价格或余额");
            host.TogglePrivacyMask();
            string Stats() => Get<TextBlock>(page, "_k4Sub").Text!;
            Check(!Stats().Contains('%'), "所有平仓费用缺失时显示了虚假胜率");
            missing = 1;
            flat = true;
            Finish(page.RefreshAsync(false));
            Check(Stats().Contains("2 笔") && Stats().Contains("50.0%"), "没有显示实际用于胜率的平仓笔数");
            Check(positions.RowCount == 0 && positions.EmptyText.Contains("未达") && positions.EmptyText.Contains("10"),
                "模拟盘空仓时没有说明本轮检查数量和未达门槛");
            flat = false;
            empty = true;
            Finish(page.RefreshAsync(false));
            Check(!equity.Text!.Any(char.IsDigit) && positions.RowCount == 0, "缺少模拟账本时显示了初始占位金额");
            empty = false;
            ledgerMode = "live";
            Finish(page.RefreshAsync(false));
            Check(!equity.Text!.Any(char.IsDigit) && positions.RowCount == 0, "模拟账户误用了实盘数据");
            ledgerMode = "paper";
            Tab("carry");
            var carry = Get<SkiaMarketGrid>(page, "_gridCarry");
            Check(paths.Any(u => u.AbsolutePath == "/api/crypto/carry-overview" && u.Query.Contains("venue=binance") && u.Query.Contains("pool=crypto_major")),
                "费率接口未携带交易所及扫描池");
            Check(carry.RowCount == 2 && Cells(carry, 0)[3] == "—" && Cells(carry, 0)[4] == "+0.026%" && Cells(carry, 0)[5] == "—",
                "未证实周期的单期费率被推算成年化或混入其他渠道");
            Check(carry.RowCount >= 2 && Cells(carry, 1)[3] == "4 小时" && Cells(carry, 1)[5] == "+32.85%",
                "四小时费率被按八小时显示");
            Tab("scan");
            Check(Get<SkiaMarketGrid>(page, "_gridOpp").RowCount == 1, "无同源策略快照");
            mismatch = true;
            Tab("paper");
            Check(positions.RowCount == 0 && !equity.Text!.Any(char.IsDigit), "账户来源变化后仍显示旧的模拟持仓和金额");
            Tab("scan");
            Check(Get<SkiaMarketGrid>(page, "_gridOpp").RowCount == 0, "降级到现货的扫描仍标为同源永续策略");
            UiFactory.SelectComboTag(Get<ComboBox>(page, "_cmbVenue"), "okx");
            Pump();
            Check(!Get<Button>(page, "_step").IsEnabled, "只读渠道可触发策略执行");
            Check(before == offline.OtherWrites, "浏览合约自动写入了配置或策略");
        }
        finally { offline.ChannelResponse = null; }
    }
}
