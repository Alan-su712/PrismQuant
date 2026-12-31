using System.Text.Json;
using Avalonia.Controls;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Services;
using PrismQuantDesktop.Views;

internal static partial class TerminalCheck
{
    private static void CheckQuoteOrder(WorkstationHost host)
    {
        using var view = new TradeView(host);
        long stamp = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() - 2000;
        JsonElement Snapshot(double price, long ms) => JsonSerializer.SerializeToElement(new {
            book = new { symbol = "NVDA", market = "tradfi", feed_source = "schwab_l1_reference",
                bid = price - .01, ask = price + .01, last_price = price, market_session = "overnight",
                quote_time_ms = ms, day_stats = new { prev_close = 100, net_pct = -.16 } },
            candles = new[] { new { t = stamp / 3600000 * 3600 - 3600, o = 100, h = 101, l = 99, c = 100 } }
        });
        string? Text(string name) => Get<TextBlock>(view, name).Text;
        Call(view, "ApplyTerminalSnapshot", Snapshot(99.17, stamp), false, null!);
        Check(Text("_txtChg") == "-0.83%", "夜盘价格沿用了常规时段涨幅");
        Call(view, "ApplyTerminalSnapshot", Snapshot(99.84, stamp - 1000), true, "缓存");
        Check(Text("_txtLastPx") == "99.17" && Text("_l1LastPx") == "99.17", "旧快照覆盖较新报价");
        var chart = Get<KlineChartControl>(view, "_klineChart");
        double Close() => Get<List<CandleBar>>(chart, "_bars")[^1].Close;
        Check(Close() == 99.17, "夜盘真实成交未在跨期历史之后开柱");
        var newer = JsonSerializer.SerializeToElement(new { book = new { symbol = "NVDA", market = "tradfi",
            feed_source = "schwab_l1_reference", market_session = "overnight", quote_time_ms = stamp + 10,
            bid = 99.15, ask = 99.17, last_price = 99.84, display_last_price = 99.16,
            display_trade_time_ms = stamp + 9, day_stats = new { prev_close = 100 } } });
        Call(view, "ApplyTerminalSnapshot", newer, false, null!);
        Call(view, "ApplyTerminalSnapshot", Snapshot(99.84, stamp + 2), false, null!);
        Call(view, "ApplyWatchQuote", 99.84, -.16, stamp + 15);
        var quotes = Get<Dictionary<string, (double Px, double? Pct)>>(view, "_watchQuotes");
        Check(Close() == 99.16 && Text("_txtLastPx") == "99.16" && Text("_l1LastPx") == "99.16" &&
            quotes["NVDA"].Px == 99.16 && Text("_txtChg") == "-0.84%", "同秒迟到的成交或盯市估值覆盖了最新成交");
        Call(view, "ClearSourceQuote");
        Check(Get<ScrollViewer>(view, "_panelUsL1").IsVisible && Text("_l1LastPx") == "99.16"
            && !Get<Button>(view, "_btnLive").IsEnabled, "暂时断流清空盘口或保留实盘权限");
        long ahead = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() + 800;
        Call(view, "ApplyTerminalSnapshot", Snapshot(99.24, ahead), false, null!);
        Call(view, "ApplyTerminalSnapshot", Snapshot(99.99, ahead + 30000), false, null!);
        Check(Close() == 99.24 && Text("_txtLastPx") == "99.24" && !Get<Button>(view, "_btnLive").IsEnabled,
            "小幅时差仅允许显示，异常未来报价必须丢弃");
        var channel = view.GetType().GetProperty("Channel", Private)!.GetValue(view)!;
        long Eligible(long ms) => (long)channel.GetType().GetMethod("LiveQuoteTime")!.Invoke(channel,
            [JsonSerializer.SerializeToElement(new { market = "tradfi", venue = "schwab", product_type = "equity",
                symbol = "NVDA", feed_source = "schwab_l1_live", healthy = true, realtime = true,
                quote_executable = true, bid = 99, ask = 100, quote_time_ms = ms }), "NVDA"])!;
        Check(Eligible(stamp) == stamp && Eligible(DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() + 800) == 0,
            "展示时差不应放宽下单条件");
        var enabled = typeof(WorkstationHost).GetProperty("PublicStreamsEnabled", Private)!;
        var mode = channel.GetType().GetProperty("SessionMode", System.Reflection.BindingFlags.NonPublic |
            System.Reflection.BindingFlags.Static)!;
        var originalMode = mode.GetValue(null);
        enabled.SetValue(host, true);
        try
        {
            mode.SetValue(null, "23h");
            var resident = typeof(WorkstationHost).GetProperty("Resident", Private)!.GetValue(host)!;
            Call(resident, "Focus", channel, "NVDA", "1m");
            void Record(long ms, long quoteMs, double price) => Call(resident, "RememberBook", channel, "NVDA",
                JsonSerializer.SerializeToElement(new { symbol = "NVDA", market = "tradfi", feed_source = "schwab_l1_reference",
                    display_trade_session = "overnight", display_trade_time_ms = ms, display_last_price = price,
                    quote_time_ms = quoteMs }));
            long tick = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() - 2000;
            long minute = tick / 60000 * 60;
            var original = new List<CandleBar> { new(minute - 86400, 100, 100, 100, 100, 20), new(minute + 60, 95, 95, 95, 95, 30) };
            List<CandleBar> Merge() => (List<CandleBar>)Call(resident, "WithExtendedTrades", channel, "NVDA", original)!;
            Record(tick, tick, 97);
            Record(tick - 10, tick + 1, 99);
            Record(tick - 5, tick + 2, 98);
            Check(Merge() is { Count: 3 } first && first[1].Close == 97 && first[1].Volume == 0, "迟到的成交改写了夜盘采样");
            Record(tick + 1000, tick - 1, 96);
            Check(Merge()[1].Close == 96 && original.Count == 2, "盘口时间遮蔽了更新的成交或污染原始历史");
            IReadOnlyList<CandleBar> Samples() => (IReadOnlyList<CandleBar>)Call(resident, "SecondsFor", channel, "NVDA")!;
            Call(resident, "Focus", channel, "SPY", "1m");
            Call(resident, "Focus", channel, "NVDA", "1m");
            Check(Samples().Count == 2 && Samples()[0].Close == 97 && Samples()[1].Close == 96, "切换标的丢失成交采样或迟到成交污染秒线");
            Call(resident, "SampleEquity", channel, "NVDA", JsonSerializer.SerializeToElement(new {
                symbol = "NVDA", market = "tradfi", feed_source = "schwab_l1_live", last_price = 123, quote_time_ms = tick + 1500 }));
            Check(Samples().Count == 2 && Samples()[1].Close == 96, "报价时间被误算为成交");
            using var secondsView = new TradeView(host);
            Set(secondsView, "_interval", "1s");
            Call(secondsView, "SyncEquitySamples");
            var secondChart = Get<KlineChartControl>(secondsView, "_klineChart");
            Check(Get<List<CandleBar>>(secondChart, "_bars").Count == 2, "切回秒线未恢复已采集的成交");
            Set(secondsView, "_interval", "10s");
            var page = ((Task<List<CandleBar>>)Call(secondsView, "PageAsync", tick / 1000 + 1)!).GetAwaiter().GetResult();
            Check(page.Count == 1 && page[0].Close == 97 && page[0].Ts % 10 == 0, "截止后的成交混入秒线历史");
            mode.SetValue(null, "extended");
            Check(Samples().Count == 0, "时段切换后仍在显示夜盘秒线");
            Check(Merge().Count == 2, "仅盘前盘后模式混入夜盘");
            mode.SetValue(null, "23h");
            original.Insert(1, new(minute, 95, 96, 94, 95, 10));
            Check(Merge() is { Count: 3 } final && final[1].Close == 95 && final[1].Volume == 10, "正式分钟柱未替换采样");
        }
        finally { enabled.SetValue(host, false); mode.SetValue(null, originalMode); }
        var csv = typeof(TradeView).Assembly.GetType("PrismQuantDesktop.Services.ChartFeed")!
            .GetMethod("ReadSecondCsv", System.Reflection.BindingFlags.Static | System.Reflection.BindingFlags.NonPublic)!;
        List<CandleBar> Read(string data) => (List<CandleBar>)csv.Invoke(null, [data, 10L])!;
        const string rows = "time,open,high,low,close,Volume\n1750000000,95,97,94,96,28\n1750000010,96,97,95,96,33";
        Check(Read(rows) is { Count: 2 } read && read[1].Close == 96 && read[1].Volume == 33, "标准秒线文件不能预览");
        foreach (var invalid in new[] { rows.Replace("1750000010", "1750000060"), rows.Replace("95,97", "95,93"), rows.Replace("1750000010", "1750000000") })
        {
            try { Read(invalid); Check(false, "分钟线、重复或不合法数据被当成秒线"); }
            catch (System.Reflection.TargetInvocationException ex) when (ex.InnerException is System.IO.InvalidDataException) { }
        }
        foreach (string session in new[] { "closed", "maintenance" })
        {
            var off = JsonSerializer.SerializeToElement(new { book = new { symbol = "NVDA", market = "tradfi",
                feed_source = "schwab_l1_reference", market_session = "overnight", display_trade_session = session,
                bid = 99, ask = 100, display_last_price = 99.56, display_trade_time_ms = ++ahead, quote_time_ms = ahead } });
            Call(view, "ApplyTerminalSnapshot", off, false, null!);
            Call(view, "ReplayLatestTrade");
            Check(Close() == 99.24 && Text("_txtLastPx") == "99.56", "休市或维护期间成交回放污染图表");
        }
        view.SelectMarketAndSymbol("crypto", "BTCUSDT");
        Call(view, "ApplyWatchQuote", 110d, 10d, stamp + 900);
        Call(view, "ApplyWatchQuote", 109d, 9d, stamp + 500);
        Check(Text("_txtLastPx") == "110.00" && Text("_txtChg") == "+10.00%", "旧币价覆盖了新成交");
        var next = JsonSerializer.SerializeToElement(new { book = new { symbol = "BTCUSDT", market = "crypto",
            feed_source = "binance_spot_l2", last_price = 108.5, quote_time_ms = stamp + 950,
            recent_trades = new[] { new { ts_ms = stamp + 910, price = 108.5 } } } });
        Call(view, "ApplyTerminalSnapshot", next, false, null!);
        Check(Text("_txtChg") == "+8.50%" && quotes["BTCUSDT"].Px == 108.5, "加密最新价未按滚动基准同步涨跌幅");
        var stream = Get<CryptoLiveStreamService>(view, "_cryptoWs");
        Call(stream, "SetConnected", true);
        void Trade(double p, long time)
        {
            var message = JsonSerializer.SerializeToElement(new { stream = "btcusdt@aggTrade",
                data = new { s = "BTCUSDT", p, q = .005, T = time, m = false } });
            Call(stream, "ReadSpot", message, "BTCUSDT", "1h");
            Pump(60);
        }
        Trade(105, stamp + 960);
        Trade(104, stamp + 955);
        Check(Text("_txtLastPx") == "105.00" && Text("_txtChg") == "+5.00%", "实时逐笔成交未接入或被迟到的逐笔覆盖");
        Call(view, "ApplyTerminalSnapshot", JsonSerializer.SerializeToElement(new { book = new { symbol = "BTCUSDT",
            market = "crypto", feed_source = "binance_spot_l2", last_price = 104, quote_time_ms = stamp + 999,
            tape_mode = "tick_live", recent_trades = Array.Empty<int>(), bid = 103, ask = 105 } }), false, null!);
        Check(Text("_txtLastPx") == "105.00", "没有逐笔成交的盘口中间价覆盖了真实成交");
        stream.Stop();
    }

    private static void ReplayOvernight(TradeView trade)
    {
        trade.SelectMarketAndSymbol("tradfi", "QQQ");
        Call(trade, "SwitchInterval", "1m");
        Pump(160);
        long now = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() - 1000;
        var candles = Enumerable.Range(0, 90).Select(i => new { t = now / 60000 * 60 - (90 - i) * 60,
            o = 677 + Math.Sin(i * .4), h = 677.3 + Math.Sin(i * .4), l = 676.7 + Math.Sin(i * .4),
            c = 677 + Math.Sin(i * .4 + .2), v = 500 + i });
        var snapshot = JsonSerializer.SerializeToElement(new { candles, account_source = "paper",
            account = new { mode = "paper", market = "tradfi", cash_available = 3200, equity = 4550.74,
                positions = new[] { new { symbol = "QQQ", qty = 2, avg_price = 680, last_price = 675.37 } } },
            book = new { symbol = "QQQ", market = "tradfi",
            feed_source = "schwab_l1_reference", market_session = "overnight", quote_time_ms = now,
            bid = 675.30, ask = 675.33, bid_size = 40, ask_size = 200, last_price = 679.74, display_last_price = 675.37,
            display_trade_time_ms = now - 100, day_stats = new { prev_close = 680.82, net_pct = -.16 } } });
        Call(trade, "ApplyTerminalSnapshot", snapshot, true, null!);
        Pump(120);
        Check(Get<SkiaMarketGrid>(trade, "_gridBlotter").RowCount == 1, "参考行情的手动模拟持仓丢失");
        Check(Get<TextBlock>(trade, "_txtLastPx").Text == "675.37" && Get<TextBlock>(trade, "_txtChg").Text == "-0.80%",
            "夜盘价格与对应昨收不一致");
    }
}
