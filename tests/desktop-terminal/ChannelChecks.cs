using System.Text.Json;
using Avalonia.Controls;
using Avalonia.VisualTree;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Services;
using PrismQuantDesktop.Views;

internal static partial class TerminalCheck
{
    private static void CheckStreams()
    {
        var type = typeof(CryptoLiveStreamService).Assembly.GetType("PrismQuantDesktop.Services.PublicDepthStream")!;
        object New(string venue, string product = "perpetual") =>
            Activator.CreateInstance(type, venue, product, "BTCUSDT", "1h")!;
        LiveBookSnapshot? Read(object service, object packet) =>
            (LiveBookSnapshot?)type.GetMethod("Read")!.Invoke(service, [JsonSerializer.SerializeToElement(packet)]);
        string Url(object service) => (string)type.GetProperty("Endpoint")!.GetValue(service)!;
        var spot = New("binance", "spot");
        var perp = New("binance");
        var bybit = New("bybit");
        var okx = New("okx");
        var bitget = New("bitget");
        int[][] asks = [[102, 2], [103, 7]], bids = [[100, 6], [99, 9]];
        object Delta(int id, int[][] a, int[][] b, string kind = "delta") =>
            new { topic = "orderbook.50.BTCUSDT", type = kind, data = new { s = "BTCUSDT", u = id, a, b } };
        Check(Read(bybit, Delta(10, asks, bids)) == null, "没有初始快照时把增量当成整盘口");
        Check(Read(bybit, Delta(11, asks, bids, "snapshot"))?.BestBid == 100, "未接收初始快照");
        var changed = Read(bybit, Delta(12, [[102, 0]], [[101, 8]]));
        Check(changed is { BestAsk: 103, BestBid: 101, Bids.Count: 3 } && changed.Bids[1].Qty == 6,
            "增量推送未正确删除撤档、保留旧档和增加新档");
        Check(Read(bybit, Delta(11, asks, bids)) == null, "迟到的增量覆盖新盘口");
        Check(Read(bybit, Delta(1, asks, bids, "snapshot")) is { BestAsk: 102, BestBid: 100, Bids.Count: 2 },
            "断线恢复后没有清空旧档位");
        Check(Read(bybit, Delta(2, [[99, 2]], [])) == null && Read(bybit, Delta(3, asks, bids)) == null,
            "出现交叉盘后仍在用旧状态拼接增量");
        var prices = Enumerable.Range(1, 50).Reverse();
        var full = Read(bybit, Delta(4, prices.Select(i => new[] { 100 + i, i }).ToArray(),
            prices.Select(i => new[] { 100 - i, i }).ToArray(), "snapshot"));
        var reduced = Read(bybit, new { topic = "orderbook.50.BTCUSDT", type = "delta",
            data = new { s = "BTCUSDT", u = 5, a = new int[][] { [101, 0] } } });
        Check(full is { Asks.Count: 10, Bids.Count: 10 } && full.Asks[0].Price == 110 && full.Asks[^1].Price == 101
            && full.Bids[0].Price == 99 && full.Bids[^1].Price == 90, "五十档快照前十档顺序错误或被后续增量改写");
        Check(reduced is { BestAsk: 102, BestBid: 99, Asks.Count: 10 } && reduced.Asks[0].Price == 111,
            "单侧撤单后没有补入原第十一档或丢失了另一侧");
        var cash = new { stream = "btcusdt@depth10@100ms", data = new { lastUpdateId = 12, asks, bids } };
        var future = new { stream = "btcusdt@depth10@100ms", data = new { e = "depthUpdate", s = "BTCUSDT", u = 12, a = asks, b = bids } };
        Check(Read(spot, cash)?.Venue == "binance_spot" && Read(spot, future) == null
            && Read(perp, future)?.Venue == "binance_perpetual" && Read(perp, cash) == null, "现货与合约帧混用");
        Check(!Url(spot).Contains("fstream") && Url(perp).Contains("fstream.binance.com/public/") &&
            new[] { bybit, okx, bitget }.All(client => !Url(client).Contains("binance")), "交易所连接存在跨产品或跨渠道回退");
        object Snapshot(string id, string product, string action = "snapshot") => new
        {
            action, arg = new { channel = "books5", instId = id, instType = product },
            data = new[] { new { asks, bids, ts = "1702386000000" } },
        };
        Check(Read(okx, new { arg = new { instId = "BTC-USDT-SWAP", channel = "books5" },
            data = new[] { new { ts = "1702385999000", asks, bids } } })?.BestAsk == 102, "欧易五档推送缺少动作字段时被丢弃");
        Check(Read(okx, Snapshot("BTC-USDT-SWAP", ""))?.Venue == "okx_perpetual"
            && Read(okx, Snapshot("ETH-USDT-SWAP", "")) == null, "欧易错误处理了其他合约");
        Check(Read(bitget, Snapshot("BTCUSDT", "USDT-FUTURES"))?.Venue == "bitget_perpetual"
            && Read(bitget, Snapshot("BTCUSDT", "SPOT")) == null && Read(bitget, Snapshot("BTCUSDT", "USDT-FUTURES", "update")) == null,
            "币格五档快照混用了现货或增量");
    }

    private static string MarketResponse(Uri uri)
    {
        var query = System.Web.HttpUtility.ParseQueryString(uri.Query);
        string market = query["market"] ?? "tradfi";
        bool equity = market == "tradfi";
        string symbol = query["symbol"] ?? (equity ? "NVDA" : "BTCUSDT");
        string venue = query["venue"] ?? (equity ? "schwab" : "binance");
        string product = query["product_type"] ?? (equity ? "equity" : "spot");
        string interval = query["interval"] ?? "1h";
        string mode = query["mode"] ?? "paper";
        double price = venue switch
        {
            "moomoo" => 145, "ibkr" => 137, "schwab" => 141,
            "bybit" => 60123, "okx" => 60234, "bitget" => 60345, _ => product == "spot" ? 60023 : 60100,
        };
        string feed = venue switch
        {
            "ibkr" => "ibkr_l1", "moomoo" => "moomoo_opend", "schwab" => "schwab_l1_live", _ => $"{venue}_{product}_l2",
        };
        string unit = equity ? "shares" : venue == "okx" ? "contracts" : "base";
        if (uri.AbsolutePath == "/api/terminal/quotes")
        {
            var quotes = (query["symbols"] ?? "").Split(',').ToDictionary(key => key, key => new { price, change_pct = .42 });
            return JsonSerializer.Serialize(new { ok = true, market, venue, product_type = product, feed_source = $"{venue}_{product}_ticker_24h", quotes });
        }
        bool l2 = !equity || venue == "moomoo";
        string history = venue == "moomoo" ? "unavailable" : equity ? $"{venue}_broker_live" : $"{venue}_{product}_klines";
        var klines = new
        {
            ok = venue != "moomoo", market, venue, product_type = product, symbol, interval, feed_source = history, source = history,
            candles = new[] { new { t = 1704067200, o = price, h = price + 2, l = price - 2, c = price, v = 18 } },
        };
        var book = new
        {
            market, symbol, venue, product_type = product, feed_source = feed, healthy = true, size_unit = unit, base_currency = "BTC",
            realtime = venue == "schwab", quote_executable = venue == "schwab", quote_time_ms = venue == "schwab" ? DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() : 0,
            depth_mode = l2 ? "l2_book" : "l1_book", tape_mode = equity ? "unavailable" : "tick_live",
            last_price = price, ask = price + 1, bid = price - 1, ask_size = 2, bid_size = 3,
            asks = new[] { new[] { price + 2, 3.0 }, new[] { price + 1, 2.0 } },
            bids = new[] { new[] { price - 1, 3.0 }, new[] { price - 2, 2.0 } },
            recent_trades = new[] { new { price, amount = 2, side = "sell", ts_ms = 1704067200000L } },
        };
        // 特意塞入不匹配的模拟账户，检验只读和实盘界面绝不采纳。
        return JsonSerializer.Serialize(new
        {
            ok = true, market, symbol, venue, product_type = product, feed_source = feed, mode, interval, klines, book,
            account_source = "paper", account = new { equity = 876543.0, cash_available = 654321.0 },
        });
    }

    private static void CheckChannels(WorkstationHost host, Offline offline, Border frame)
    {
        CheckStreams();
        host.ActiveTradfiVenue = "moomoo";
        using var trade = new TradeView(host);
        frame.Child = trade;
        Pump(180);
        var depth = Get<SkiaMarketGrid>(trade, "_gridBook");
        var tape = Get<SkiaMarketGrid>(trade, "_gridTicks");
        var quote = Get<ScrollViewer>(trade, "_panelUsL1");
        var order = Get<Button>(trade, "_btnSubmitOrder");
        var book = JsonSerializer.SerializeToElement(new
        {
            market = "tradfi", symbol = "NVDA", venue = "moomoo", product_type = "equity",
            healthy = true, feed_source = "moomoo_opend", size_unit = "shares", depth_mode = "l2_book", tape_mode = "unavailable",
            asks = new[] { new[] { 103, 20 }, new[] { 102, 10 }, new[] { 101, 0 } },
            bids = new[] { new { price = 99, amount = 40 }, new { price = 100, amount = 60 } },
            recent_trades = new[] { new { side = "buy", price = 105, amount = 300 } },
        });
        void ShowBook(JsonElement data) => Call(trade, "RenderBookAndTicks", data, default(JsonElement), false);
        ShowBook(book);
        Check(depth.IsVisible && !quote.IsVisible && depth.RowCount == 4, "多档美股盘口被强制显示为一级报价，或显示零量档");
        Check(depth.RowCount >= 4 && Cells(depth, 1)[1] == "102.00" && Cells(depth, 2)[1] == "100.00",
            "美股深度未按有效卖一、买一居中排序");
        Check(tape.RowCount == 0, "未授权逐笔时保留了成交数据");
        Check(!order.IsEnabled && !Get<Button>(trade, "_btnLive").IsEnabled, "只读行情源允许下单或切换实盘");
        var invalid = JsonSerializer.SerializeToElement(new
        {
            market = "tradfi", symbol = "NVDA", venue = "moomoo", product_type = "equity",
            healthy = false, feed_source = "unavailable", depth_mode = "unavailable", last_price = 230,
            asks = new[] { new[] { 102, 12 } }, bids = new[] { new[] { 100, 13 } },
        });
        ShowBook(invalid);
        Check(depth.RowCount == 0 && !quote.IsVisible && tape.RowCount == 0, "行情中断后未清理残留报价");
        int writeCount = offline.OtherWrites;
        Get<TextBox>(trade, "_txtUsd").Text = "50";
        Finish((Task)Call(trade, "PreviewOrderAsync")!);
        Check(offline.OtherWrites == writeCount, "只读行情允许交易预检");

        var calls = new System.Collections.Concurrent.ConcurrentQueue<Uri>();
        var pending = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        offline.ChannelResponse = async uri =>
        {
            calls.Enqueue(uri);
            if (uri.AbsolutePath == "/api/terminal/snapshot" && uri.Query.Contains("venue=bybit") && !pending.Task.IsCompleted)
                await pending.Task;
            return MarketResponse(uri);
        };
        void Select(string market, string id) => Call(host, "SelectChannel", market, id);
        Control? DepthChart() => trade.GetVisualDescendants().OfType<Control>()
            .FirstOrDefault(c => c.GetType().Name == "DepthProfile" && c.IsEffectivelyVisible);
        var positions = Get<SkiaMarketGrid>(trade, "_gridBlotter");
        string? Price() => Get<TextBlock>(trade, "_txtLastPx").Text;
        var acct = Get<TextBlock>(trade, "_txtAcctSum");
        var history = Get<KlineChartControl>(trade, "_klineChart");
        var picker = Get<Button>(trade, "_feedPicker");
        string Column(SkiaMarketGrid source) => Get<List<MarketGridColumn>>(source, "_columns")[^1].Header;
        try
        {
            Finish(trade.RefreshAsync(false));
            Check(depth.RowCount == 4 && Price() == "145.00" && !acct.Text!.Any(char.IsDigit), "富途盘口、账户隔离异常");
            Check(Get<System.Collections.IList>(history, "_bars").Count == 0, "富途无历史行情却显示了历史柱");
            Pump();
            Check(!positions.IsEffectivelyVisible && DepthChart() is { Bounds.Height: > 240 } && !history.IsEffectivelyVisible,
                "富途有多档无历史时，未使用主图区显示盘口分布");
            Select("tradfi", "ibkr");
            Finish(trade.RefreshAsync(false));
            Check(Price() == "137.00" && quote.IsVisible && !depth.IsVisible && tape.RowCount == 0
                && Get<TextBlock>(trade, "_l1Exch").Text!.Contains("盈透"), "盈透一级报价沿用其他渠道的深度或名称");
            Pump();
            Check(!positions.IsEffectivelyVisible && DepthChart() == null && history.IsEffectivelyVisible,
                "切换至一级行情仍显示旧深度或空持仓区");
            Check(!Get<Button>(trade, "_btnOptMode").IsEnabled, "非嘉信行情源的期权入口仍可用");
            Check(Get<System.Collections.IList>(history, "_bars").Count == 1, "盈透历史数据未显示");
            var invalidSource = JsonSerializer.Deserialize<JsonElement>(MarketResponse(new Uri("https://example.test/?market=tradfi&venue=ibkr"))
                .Replace("ibkr_l1", "schwab_l1_live").Replace("\"last_price\":137", "\"last_price\":999"));
            Call(trade, "ApplyTerminalSnapshot", invalidSource, false, null!);
            Check(Price() != "999.00", "伪装渠道的快照覆盖了盈透报价");
            Select("crypto", "bybit");
            trade.SelectMarketAndSymbol("crypto", "BTCUSDT");
            Pump();
            Check(calls.Any(uri => uri.AbsolutePath.EndsWith("snapshot") && uri.Query.Contains("venue=bybit")
                && uri.Query.Contains("product_type=perpetual")), "切换加密标的未携带交易所和产品");
            Select("crypto", "okx");
            Finish(trade.RefreshAsync(false));
            pending.TrySetResult();
            Pump();
            Check(Price() == "60234.00" && depth.RowCount == 4 && Column(depth).Contains("张") && Column(tape).Contains("张"),
                "欧易合约口径或延迟返回隔离失败");
            Check(!order.IsEnabled && !Get<Border>(trade, "_orderPanel").IsVisible && !acct.Text!.Any(char.IsDigit), "永续报价仍显示现货下单和资金");
            Check(DepthChart() is { Bounds.Height: >= 90 } && history.IsEffectivelyVisible && tape.IsEffectivelyVisible
                && depth.IsEffectivelyVisible && !positions.IsEffectivelyVisible, "只读合约未同时呈现历史、深度分布、逐笔与委托簿");
            Check(!calls.Any(uri => uri.AbsolutePath == "/api/crypto/omni"), "行情端混入策略标记价");
            Check(calls.Any(uri => uri.AbsolutePath == "/api/terminal/quotes" && uri.Query.Contains("venue=okx") &&
                uri.Query.Contains("product_type=perpetual")), "加密自选未按渠道批量刷新");
            foreach (var (id, px) in new[] { ("bitget", "60345.00"), ("bybit", "60123.00"), ("binance_perpetual", "60100.00"), ("binance_spot", "60023.00") })
            {
                Select("crypto", id);
                Finish(trade.RefreshAsync(false));
                Check(Price() == px && !order.IsEnabled && Column(depth).Contains("BTC"), $"{id} 切换后行情、数量单位或只读状态错误");
                Check(Get<System.Collections.IList>(history, "_bars").Count == 1, $"{id} 未正确匹配历史行情");
            }
            Check(calls.Any(u => u.AbsolutePath == "/api/terminal/snapshot" && u.Query.Contains("venue=binance")),
                "未捕获币安只读快照请求");
            var unsafeReads = calls.Where(u => u.AbsolutePath is "/api/terminal/snapshot" or "/api/terminal/book-trades")
                .Where(u => u.Query.Contains("venue=") && (u.Query.Contains("mode=paper") || !u.Query.Contains("quotes_only=1")));
            Check(!unsafeReads.Any(), "显式只读渠道仍请求模拟撮合 " + string.Join("，", unsafeReads.Select(u => u.PathAndQuery).Distinct().Take(3)));
            trade.SelectMarketAndSymbol("crypto", "CHECKUSDT");
            Finish(trade.RefreshAsync(false));
            Pump(120);
            Finish((Task)Call(trade, "RefreshWatchQuotesAsync", "crypto")!);
            Check(calls.Any(u => u.AbsolutePath == "/api/terminal/quotes" &&
                System.Web.HttpUtility.ParseQueryString(u.Query)["symbols"]?.Split(',').Count(s => s == "CHECKUSDT") == 1),
                "非自选币未加入滚动涨跌幅查询");
            trade.SelectMarketAndSymbol("crypto", "BTCUSDT");
            Select("crypto", "auto");
            Finish(trade.RefreshAsync(false));
            Check(order.IsEnabled && Price() == "60023.00" && acct.Text!.Contains("USDT"), "默认现货未恢复匹配的模拟账户");
            Pump();
            Check(positions.IsEffectivelyVisible && DepthChart() == null, "切换至默认模拟盘未恢复委托区域");
            Check(!Get<Button>(trade, "_btnLive").IsEnabled, "加密现货错误允许实盘");
            var spotTime = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();
            void Spot(string market, bool grant, long received, bool cache = false)
            {
                var data = JsonSerializer.SerializeToElement(new {
                    live_safety = new { market, manual_enabled = grant, can_trade_live = true, max_order_usd = 80 },
                    book = new { market = "crypto", symbol = "BTCUSDT", venue = "binance", product_type = "spot",
                        feed_source = "binance_spot_l2", healthy = true, quote_time_ms = 0, received_ms = received,
                        ask = 60023, bid = 60022, depth_mode = "l2_book" } });
                Call(trade, "RenderBookAndTicks", data.GetObj("book"), data, cache);
            }
            Set(trade, "_mode", "live");
            Call(trade, "SyncOrderPanelForMarket");
            Spot("tradfi", true, spotTime);
            Check(!order.IsEnabled, "嘉信授权不能用于币安现货");
            Spot("crypto", false, spotTime);
            Check(!order.IsEnabled && Get<Button>(trade, "_manualAccess").IsVisible, "缺少独立手工授权");
            Spot("crypto", true, spotTime);
            Check(order.IsEnabled && Get<bool>(trade, "_limitSelected") && !Get<Button>(trade, "_marketOrder").IsVisible, "币安现货仅限价");
            var channel = trade.GetType().GetProperty("Channel", Private)!.GetValue(trade)!;
            var url = (string)channel.GetType().GetMethod("CandleUrl")!.Invoke(channel, ["BTCUSDT", "1d", 800])!;
            Check(url.Contains("limit=4096") && url.Contains("venue=binance") && url.Contains("product_type=spot"), "默认现货日线未使用可分页的同源接口");
            Get<TextBox>(trade, "_txtUsd").Text = "10";
            Get<TextBox>(trade, "_txtLimitPx").Text = "60022.01";
            var draft = Call(trade, "ReadOrder", false)!;
            var payload = JsonSerializer.SerializeToElement(draft.GetType().GetMethod("Request")!.Invoke(draft, [true]));
            Check(payload.GetStr("venue") == "binance" && payload.GetStr("product_type") == "spot" &&
                payload.GetStr("size_mode") == "usdt" && payload.GetStr("order_type") == "LIMIT", "币安委托缺少现货限定");
            Spot("crypto", true, spotTime - 16000);
            Check(!order.IsEnabled, "过期深度不能提交");
            Spot("crypto", true, spotTime, true);
            Check(!order.IsEnabled, "缓存深度不能提交");
            Set(trade, "_mode", "paper");
            Select("tradfi", "auto");
            host.ActiveTradfiVenue = "schwab";
            trade.SelectMarketAndSymbol("tradfi", "NVDA");
            Finish(trade.RefreshAsync(false));
            Check(order.IsEnabled && Get<Button>(trade, "_btnLive").IsEnabled && Get<Button>(trade, "_btnOptMode").IsEnabled,
                "默认嘉信没有恢复原有功能");
            var fresh = JsonSerializer.Deserialize<JsonElement>(MarketResponse(new Uri("https://example.test/?market=tradfi"))).GetObj("book");
        long stamp = (long)fresh.GetNum("quote_time_ms");
        foreach (var (key, bad) in new (string Key, object? Bad)[]
        {
            ("healthy", null), ("realtime", false), ("quote_executable", "true"), ("quote_time_ms", stamp - 16000),
            ("quote_time_ms", stamp + 60000), ("quote_time_ms", null), ("venue", null), ("product_type", null),
            ("symbol", null), ("market", null), ("bid", 0), ("ask", 1),
        })
        {
            var values = JsonSerializer.Deserialize<Dictionary<string, object?>>(fresh.GetRawText())!;
            values[key] = bad;
            ShowBook(JsonSerializer.SerializeToElement(values));
            Check(!Get<Button>(trade, "_btnLive").IsEnabled, $"嘉信缺少有效实盘证据仍能切入实盘，异常字段为 {key}");
            ShowBook(fresh);
        }
        var spot = Call(host, "Channel", "crypto")!;
        var mixed = JsonSerializer.SerializeToElement(new { venue = "binance", market = "crypto", symbol = "BTCUSDT",
            product_type = "spot", interval = "1h", feed_source = "bybit_perpetual_klines" });
        Check(spot.GetType().GetMethod("AcceptsCandles")!.Invoke(spot, [mixed, "BTCUSDT", "1h"]) is false, "默认币安现货接受了其他渠道的永续蜡烛");
        var reference = JsonSerializer.Deserialize<JsonElement>(MarketResponse(new Uri("https://example.test/?market=tradfi"))
                .Replace("schwab_l1_live", "yahoo_l1_proxy").Replace("schwab", "yahoo"));
            Call(trade, "ApplyTerminalSnapshot", reference, false, null!);
            Check(!Get<Button>(trade, "_btnLive").IsEnabled && Get<TextBlock>(trade, "_l1Exch").Text!.Contains("参考"), "参考行情允许实盘");
            Check(picker.IsEffectivelyVisible && picker.Bounds.Width > 0, "渠道选择器未呈现");
            Check(offline.OtherWrites == writeCount, "切换只读来源产生写操作");
        }
        finally
        {
            pending.TrySetResult();
            offline.ChannelResponse = null;
        }
    }
}
