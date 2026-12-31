using System.Reflection;
using System.Text.Json;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Interactivity;
using Avalonia.Threading;
using Avalonia.VisualTree;
using PrismQuantDesktop;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Dialogs;
using PrismQuantDesktop.Services;
using PrismQuantDesktop.Views;
using PrismQuantDesktop.Views.Trade;

internal static partial class TerminalCheck
{
    private const BindingFlags Private = BindingFlags.Instance | BindingFlags.NonPublic;
    private static T Get<T>(object obj, string name) => (T)obj.GetType().GetField(name, Private)!.GetValue(obj)!;
    private static void Set(object obj, string name, object value) => obj.GetType().GetField(name, Private)!.SetValue(obj, value);
    private static object? Call(object obj, string name, params object[] args) => obj.GetType().GetMethod(name, Private)!.Invoke(obj, args);

    private sealed class Offline : HttpMessageHandler
    {
        public List<JsonElement> Orders { get; } = [];
        public TaskCompletionSource? Receipt;
        public int OtherWrites;
        public Func<Uri, Task<string>>? ChannelResponse;
        public bool MissingDepth;
        public Func<string, JsonElement, HttpResponseMessage>? ActionResponse;
        public Func<JsonElement, Task<string>>? ResearchResponse;
        public List<(string Path, JsonElement Body)> ResearchWrites { get; } = [];
        public int BookReads, BatchReads;
        public string Heat = "{}";
        public string? Chain;
        public bool FailHistory;
        public System.Net.HttpStatusCode Status = System.Net.HttpStatusCode.OK;
        public string Response = """{"ok":true,"result":{"status":"SUBMITTED","order_id":"sample"}}""";
        public string Book = """
            {"account":{"cash_available":12890,"equity":15670,"positions":[{"symbol":"NVDA","qty":2}]},
            "klines":{"source":"离线样例","candles":[{"t":1690000000,"o":143.2,"h":144.5,"l":142.45,"c":142.72,"v":567800}]},
            "live_safety":{"market":"tradfi","manual_enabled":true,"vault_unsealed":true,"can_trade_live":true},"book":{"depth_mode":"l1_nbbo","tape_mode":"bar_tape_1m","market_session":"open","exchange":"Nasdaq",
            "bid":142.71,"ask":142.72,"last_price":142.72,"bid_size":300,"ask_size":600,"spread_bps":0.7,
            "day_stats":{"open":140.02,"high":143.568,"low":139.88,"volume":75700000},
            "recent_trades":[{"time":"09:31:00","side":"sell","price":142.72,"amount":200}]}}
            """;

        protected override async Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken token)
        {
            if (request.Method == HttpMethod.Get)
            {
                var path = request.RequestUri!.AbsolutePath;
                if (MissingDepth && path == "/api/prediction/binance/depth")
                    return new(System.Net.HttpStatusCode.NotFound) { Content = new StringContent("{}") };
                if (ChannelResponse is { } respond)
                    return new() { Content = new StringContent(await respond(request.RequestUri)) };
                if (path == "/api/realtime/mtm") Interlocked.Increment(ref BatchReads);
                if (path == "/api/terminal/book-trades") Interlocked.Increment(ref BookReads);
                if (FailHistory && path is "/api/terminal/klines" or "/api/terminal/snapshot"
                    || path == "/api/options/chain" && Chain == null)
                    return new(System.Net.HttpStatusCode.ServiceUnavailable) { Content = new StringContent("{}") };
                return new() { Content = new StringContent(path switch
                {
                    "/api/realtime/mtm" => Heat,
                    "/api/options/chain" => Chain!,
                    _ => Book
                }) };
            }
            if (ActionResponse != null)
            {
                var body = request.Content == null ? default :
                    JsonSerializer.Deserialize<JsonElement>(await request.Content.ReadAsStringAsync(token));
                return ActionResponse(request.RequestUri!.AbsolutePath, body);
            }
            if (ResearchResponse != null && request.RequestUri!.AbsolutePath is "/api/research/cross-sectional" or "/api/research/factor/evaluate"
                or "/api/research/cta/run" or "/api/research/simulate" or "/api/research/regime"
                or "/api/research/footprint" or "/api/research/features")
            {
                var spec = JsonSerializer.Deserialize<JsonElement>(await request.Content!.ReadAsStringAsync(token));
                return new() { Content = new StringContent(await ResearchResponse(spec)) };
            }
            if (request.RequestUri!.AbsolutePath != "/api/terminal/order")
            {
                var path = request.RequestUri.AbsolutePath;
                if (path.StartsWith("/api/research/") && request.Content != null)
                {
                    var data = JsonSerializer.Deserialize<JsonElement>(await request.Content.ReadAsStringAsync(token));
                    ResearchWrites.Add((path, data));
                    if (path.EndsWith("decide-candidate"))
                        return new() { Content = new StringContent(JsonSerializer.Serialize(new { ok = true,
                            candidate = new { candidate_id = data.GetStr("candidate_id"), status = "approved", live_execution_enabled = false } })) };
                }
                OtherWrites++;
                return new() { Content = new StringContent("""{"ok":true}""") };
            }
            Orders.Add(JsonSerializer.Deserialize<JsonElement>(await request.Content!.ReadAsStringAsync(token)));
            if (Receipt != null) await Receipt.Task.WaitAsync(token);
            return new(Status) { Content = new StringContent(Response) };
        }
    }

    private static void Pump(int ms = 80)
    {
        // 无窗口消息时，仅取消令牌不会唤醒等待中的调度器。让退出回调在界面线程执行。
        using var stop = new CancellationTokenSource();
        using var timer = new System.Threading.Timer(_ => Dispatcher.UIThread.Post(stop.Cancel, DispatcherPriority.Send),
            null, ms, Timeout.Infinite);
        Dispatcher.UIThread.MainLoop(stop.Token);
    }

    private static void Finish(Task task)
    {
        for (int i = 0; !task.IsCompleted && i < 100; i++) Pump(20);
        if (!task.IsCompleted) throw new TimeoutException("等待本地界面完成超时");
        task.GetAwaiter().GetResult();
    }

    private static void Click(Button button) => button.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));

    private static int _checks, _failures;
    private static void Check(bool ok, string message)
    {
        _checks++;
        if (ok) return;
        Console.Error.WriteLine("失败 · " + message);
        _failures++;
    }

    private static bool HasAllText(TextBlock block) =>
        block.TextLayout.TextLines.All(line => !line.HasCollapsed)
        && block.TextLayout.TextLines.Sum(line => line.Length) >= block.Text!.Length
        && block.TextLayout.Height <= block.Bounds.Height + 0.5;

    private static void CheckWholeRows(SkiaMarketGrid grid, string name)
    {
        double rows = (grid.Bounds.Height - grid.HeaderHeight) / grid.RowHeight;
        Check(rows >= 0.99 && Math.Abs(rows - Math.Round(rows)) < 0.01, $"{name} 存在半行");
    }

    private static void CheckChartLink(MarketTerminalView terminal, WorkstationHost host)
    {
        var tiles = Get<TilingWorkspaceHost>(terminal, "_tiling");
        tiles.SwitchPreset("multi_timeframe");
        terminal.UpdateLayout();
        // 等待当前布局的请求完成，再注入固定时间轴，防止迟到的真实视图刷新覆盖样例。
        Finish(tiles.RefreshAllPanesAsync());
        var charts = terminal.GetVisualDescendants().OfType<KlineChartControl>().ToList();
        Check(charts.Select(c => c.IntervalLabel).Order().SequenceEqual(new[] { "15m", "1d", "1h" }),
            "多周期图的时间轴未采用各自周期");
        var chart = charts.First(c => c.IntervalLabel == "1h");
        long start = 1704067200;
        string value = "";
        chart.HoverOhlcChanged += text => value = text;
        chart.SetCandles([new(start, 101, 103, 100, 102, 20), new(start + 7200, 105, 109, 104, 108, 40)]);
        void Move(LinkGroup group, string symbol, long? ts) =>
            host.LinkBroker.PublishCrosshair(group, symbol, ts, "test");
        string symbol = host.LinkBroker.GetChannel(LinkGroup.Blue).Symbol;
        Check(!Get<bool>(chart, "_isHovering"), "联动验收前仍存在本地鼠标事件");
        Move(LinkGroup.Blue, symbol, start + 900);
        Check(value.Contains("102.00"), "联动未定位到涵盖该分钟的小时柱");
        Check(value.Contains("C\u00a0102.00"), "收盘价与字段名允许断行");
        Move(LinkGroup.Green, symbol, start + 7200);
        Move(LinkGroup.Blue, "AAPL", start + 7200);
        Check(value.Contains("102.00"), "其他颜色组或标的污染联动读数");
        Move(LinkGroup.Blue, symbol, start + 3600);
        Check(value.Contains("108.00"), "缺口时间错误吸附到相邻历史柱");
        Move(LinkGroup.Blue, symbol, start);
        Move(LinkGroup.Blue, symbol, null);
        Check(value.Contains("108.00"), "移出图表未恢复最新行情");
        var bars = Enumerable.Range(0, 40).Select(i => new CandleBar(start + i * 3600, 103, 106, 100, 104, 12)).ToList();
        chart.SetCandles(bars);
        Call(chart, "ReportHover", new Point(200, 60));
        int before = Get<int>(chart, "_lastReportedIdx");
        chart.MergeSyncedCandles(bars);
        Check(before >= 0 && before == Get<int>(chart, "_lastReportedIdx"), "鼠标静止时自动刷新丢失十字光标");
    }

    private static void CheckHeatmap(MarketTerminalView terminal, WorkstationHost host, Offline offline)
    {
        typeof(PrismApiClient).GetMethod("SetRustState", BindingFlags.Static | BindingFlags.NonPublic)!.Invoke(null, [false]);
        var tiles = Get<TilingWorkspaceHost>(terminal, "_tiling");
        tiles.SwitchPreset("sector_scanner");
        Pump();
        var module = Get<Dictionary<string, IWorkspacePaneModule>>(tiles, "_liveModules").Values.Single(x => x.ModuleKind == "heatmap");
        var leaders = Get<Button>(module, "_topGainChip");
        var laggards = Get<Button>(module, "_topLossChip");
        var breadth = Get<TextBlock>(module, "_breadthTxt");
        void Display(string data)
        {
            offline.Heat = data;
            Finish(module.RefreshAsync(false));
            Pump();
        }
        Display("{}");
        Check(!leaders.IsEnabled && !laggards.IsEnabled && !breadth.Text!.Contains("正在"), "空行情保留虚假领涨跌入口或无限等待");
        Display("""{"mtm":{"quotes":{"XLK":{"price":230,"change_pct":1.28},"XLF":{"price":45,"change_pct":0},"XLP":{"price":23},"SMH":{"price":243,"change_pct":-0.41}}}}""");
        Check(breadth.Text!.Contains("3/12") && breadth.Text.Contains("+0.29%"), "广度将缺失涨跌幅纳入均值");
        Check(leaders.Content!.ToString()!.Contains("XLK") && laggards.Content!.ToString()!.Contains("SMH"), "领涨或领跌代码错误");
        Check(laggards.TranslatePoint(new Point(laggards.Bounds.Width, 0), module.View)!.Value.X <= module.View.Bounds.Width,
            "热力图领跌按钮被截断");
        Click(leaders);
        Pump();
        Check(host.LinkBroker.GetChannel(LinkGroup.Amber).Symbol == "XLK", "领涨标的未联动到相同颜色组");
        Display("""{"mtm":{"quotes":{"XLE":{"price":83,"change_pct":2.1},"XLK":{"price":230,"change_pct":1.28}}}}""");
        Check(!laggards.IsEnabled && leaders.IsEnabled, "全部上涨时显示错误领跌标的");
        Display("""{"quotes":{"XLK":{"price":230}},"mtm":{"quotes":{"XLK":{"change_pct":-0.5}}}}""");
        Check(!leaders.IsEnabled && laggards.IsEnabled && breadth.Text!.Contains("-0.50%"), "热力图未合并分层行情");
        Display("{}");
        Check(!leaders.IsEnabled && !laggards.IsEnabled && !breadth.Text!.Contains("XLE"), "数据清空仍保留旧的领涨标的");

        var frame = (Border)terminal.Parent!;
        frame.Width = 1420;
        frame.Height = 812;
        Pump();
        var book = Get<Dictionary<string, IWorkspacePaneModule>>(tiles, "_liveModules").Values.Single(m => m.ModuleKind == "orderbook");
        var tape = Get<SkiaMarketGrid>(book, "_tapeGrid");
        Check(tape.TranslatePoint(new Point(0, tape.HeaderHeight + tape.RowHeight), book.View)!.Value.Y <= book.View.Bounds.Height + .5,
            "板块热力分屏下，盘口下方的首条成交被截断");
        frame.Width = 1050;
        frame.Height = 600;
        tiles.SwitchPreset("us_options_desk");
    }

    private static void CheckMatrixIndicators()
    {
        var mini = new KlineChartControl { ShowEma50 = false, ShowMacd = false };
        var full = new KlineChartControl();
        var bars = Enumerable.Range(0, 80).Select(i => new CandleBar(60 * i, 10, 14, 9, 10 + i % 3, i)).ToList();
        mini.SetCandles(bars.ToList());
        bars[^1] = bars[^1] with { Close = 13 };
        mini.UpdateLastBar(bars[^1]);
        full.SetCandles(bars);
        Check(Get<double[]>(mini, "_ma20").SequenceEqual(Get<double[]>(full, "_ma20")), "四屏尾柱均线不一致");
        mini.ShowMacd = true;
        foreach (var key in new[] { "_macdDif", "_macdDea", "_macdHist", "_bollUp", "_rsi14", "_ema50" })
            Check(Get<double[]>(mini, key).SequenceEqual(Get<double[]>(full, key)), "开启指标后未恢复 " + key);
    }

    private static void CheckGridSnapshots()
    {
        var grid = new SkiaMarketGrid();
        grid.SetColumns(new MarketGridColumn("档位"));
        grid.SetRows(new[] { "2", "1" }, value => [value]);
        var first = Get<System.Collections.IList>(grid, "_viewRows");
        Check(ReferenceEquals(first, Get<System.Collections.IList>(grid, "_sourceRows")), "未排序的盘口重复复制了行表");
        Set(grid, "_sortCol", 0);
        Set(grid, "_sortAsc", true);
        Call(grid, "RebuildViewRows");
        var sorted = Get<System.Collections.IList>(grid, "_viewRows");
        Check(Cells(grid, 0)[0] == "1" && ReferenceEquals(first[0], sorted[1]), "排序改写了上一帧盘口");
        grid.Clear();
        Check(grid.RowCount == 0 && first.Count == 2 && sorted.Count == 2, "清空时破坏了正在绘制的盘口快照");
    }

    private static string[] Cells(SkiaMarketGrid grid, int index)
    {
        var entry = Get<System.Collections.IList>(grid, "_viewRows")[index]!;
        return (string[])entry.GetType().GetProperty("Cells")!.GetValue(entry)!;
    }

    private static void CheckSplits(MarketTerminalView terminal)
    {
        var tiles = Get<TilingWorkspaceHost>(terminal, "_tiling");
        var modules = Get<Dictionary<string, IWorkspacePaneModule>>(tiles, "_liveModules");
        var book = modules.First(pair => pair.Value.ModuleKind == "orderbook");
        var root = Get<Border>(tiles, "_rootContainer");
        for (int i = 0; i < 3; i++) Call(tiles, "SplitLeaf", book.Key, SplitAxis.Horizontal);
        Pump();
        bool AllFit()
        {
            var bounds = new List<Rect>();
            foreach (var module in modules.Values)
            {
                if (module.View.TranslatePoint(default, root) is not Point pos) return false;
                var rect = new Rect(pos, module.View.Bounds.Size);
                if (rect.X < 0 || rect.Y < 0 || rect.Right > root.Bounds.Width + .5 || rect.Bottom > root.Bounds.Height + .5
                    || rect.Width < 190 || rect.Height < 95 || bounds.Any(other => other.Intersects(rect))) return false;
                bounds.Add(rect);
            }
            return bounds.Count == 7;
        }
        Check(AllFit(), "连续横向分屏后面板越界或重叠");
        Click(tiles.GetVisualDescendants().OfType<Button>().First(b => Equals(b.Content, "□")));
        Pump();
        Check(tiles.GetVisualDescendants().OfType<Button>().Count(b => Equals(b.Content, "❐")) == 1
            && root.Bounds.Width <= tiles.Bounds.Width + .5, "聚焦面板没有回到窗口内");
        Click(tiles.GetVisualDescendants().OfType<Button>().First(b => Equals(b.Content, "❐")));
        Pump();
        Check(AllFit(), "还原分屏后面板越界或重叠");
        tiles.ResetCurrentPreset();
        Pump();
        Check(modules.Count == 4 && root.Bounds.Width <= tiles.Bounds.Width + .5, "重置预设未清除溢出区域");
        var chart = modules.First(pair => pair.Value.ModuleKind == "kline");
        for (int i = 0; i < 3; i++) Call(tiles, "SplitLeaf", chart.Key, SplitAxis.Vertical);
        Pump();
        Check(AllFit(), "连续纵向分屏后面板越界或重叠");
        tiles.ResetCurrentPreset();
        Pump();
    }

    private static void CheckWatchlist(MarketTerminalView view, Offline offline)
    {
        var tiles = Get<TilingWorkspaceHost>(view, "_tiling");
        var module = Get<Dictionary<string, IWorkspacePaneModule>>(tiles, "_liveModules").Values.Single(m => m.ModuleKind == "watchlist");
        var table = Get<SkiaMarketGrid>(module, "_grid");
        var watch = WatchlistService.GetOrdered("tradfi");
        var latest = watch.ToDictionary(x => x.Symbol, _ => new { price = 161.12 });
        var changes = watch.ToDictionary(x => x.Symbol, _ => new { change_pct = 1.25 });
        offline.Heat = JsonSerializer.Serialize(new { quotes = latest, mtm = new { quotes = changes } });
        offline.BookReads = offline.BatchReads = 0;
        Finish(module.RefreshAsync(false));
        Check(offline.BookReads == 0 && offline.BatchReads == 1,
            $"自选刷新对 {watch.Count} 个标的发送了 {offline.BookReads} 次盘口与 {offline.BatchReads} 次批量请求");
        Check(table.RowCount == watch.Count && Cells(table, 0)[^2] == "161.12" && Cells(table, 0)[^1] == "+1.25%",
            "自选未合并同一标的最新价格与涨跌幅");
        offline.Heat = "{}";
        var book = Get<Dictionary<string, IWorkspacePaneModule>>(tiles, "_liveModules").Values.Single(m => m.ModuleKind == "orderbook");
        var saved = offline.Book;
        offline.Book = """{"book":{"feed_source":"offline_reference","bid":100,"ask":101,"last_price":101}}""";
        Finish(book.RefreshAsync(true));
        Check(Get<TextBlock>(book, "_spreadTxt").Text!.Contains("离线"), "独立盘口未标注离线参考价");
        offline.Book = """{"book":{"symbol":"WRONG","last_price":2211}}""";
        Finish(book.RefreshAsync(true));
        Check(Get<SkiaMarketGrid>(book, "_grid").RowCount == 0, "独立盘口展示错误标的的报价");
        offline.Book = saved;
    }

    private static void CheckChain(MarketTerminalView view, OptionsChainPanel panel, Offline offline)
    {
        var table = Get<SkiaMarketGrid>(panel, "_gridChain");
        var header = Get<TextBlock>(panel, "_txtHeader");
        var spot = Get<TextBlock>(panel, "_kSpot");
        var terms = Get<SkiaMetricBars>(panel, "_termBars");
        offline.Chain = """
            {"available":true,"source":"schwab_opra_snapshot","symbol":"NVDA","spot":142.72,"expiry":"2027-01-15",
             "chain":[{"strike":140,"call_ask":4.3,"put_delta":0}],"term_structure":[{"dte":30,"iv_pct":24.5}]}
            """;
        Finish(panel.LoadAsync("NVDA", true));
        Check(table.RowCount == 1 && Cells(table, 0)[0] == "—/4.30" && Cells(table, 0)[4] == "0.00",
            "期权未报价与真实零值混淆");
        var opra = offline.Chain;
        offline.Chain = opra.Replace("schwab_opra_snapshot", "unavailable");
        Finish(panel.LoadAsync("NVDA", true));
        Check(table.RowCount == 0 && !spot.Text!.Contains("142"), "来源缺失时仍将缓存当作嘉信期权");
        offline.Chain = opra;
        Finish(panel.LoadAsync("AMD", true));
        Check(table.RowCount == 0 && !header.Text!.Contains("NVDA"), "响应标的不匹配时仍展示前一个标的期权");
        Finish(panel.LoadAsync("NVDA", true));
        offline.Chain = null;
        Finish(panel.LoadAsync("TSLA", true));
        Check(table.RowCount == 0 && header.Text!.Contains("TSLA") && !spot.Text!.Contains("142")
            && Get<System.Collections.IList>(terms, "_items").Count == 0, "期权请求失败残留旧标的价格或期限结构");
        var tiles = Get<TilingWorkspaceHost>(view, "_tiling");
        var module = Get<Dictionary<string, IWorkspacePaneModule>>(tiles, "_liveModules").Values.Single(m => m.ModuleKind == "options");
        module.ApplyContext("crypto", "BTCUSDT", "1h");
        Finish(module.RefreshAsync());
        Check(table.RowCount == 0 && header.Text!.Contains("BTCUSDT") && table.EmptyText.Contains("美股"),
            "加密分组联动后仍显示美股期权数据");
    }

    private static void CheckCompactTabs(TradeView trade, Offline offline)
    {
        Call(trade, "SetBookTabMode", "f10");
        Pump();
        var range = Get<TextBlock>(trade, "_f10Range");
        Check(HasAllText(range) && range.TextLayout.Width <= range.Bounds.Width + .5
            && range.Text!.Contains("139.88"), "窄窗资料页的日内价格不完整");
        Set(trade, "_market", "crypto");
        Call(trade, "SyncF10Panel");
        Check(!range.Text!.Contains("139.88"), "加密资料页仍显示美股日内价格");
        Set(trade, "_market", "tradfi");
        Call(trade, "SetBookTabMode", "book");
        Call(trade, "SetCenterMode", "options");
        Pump(250);
        var panel = Get<OptionsChainPanel>(trade, "_optionsPanel");
        // 行数超过视口时，纵向滚动条也要为列名留足宽度。
        offline.Chain = JsonSerializer.Serialize(new {
            available = true, source = "schwab_opra_snapshot", symbol = "NVDA", spot = 142.72,
            chain = Enumerable.Range(140, 12).Select(strike => new { strike })
        });
        Finish(panel.LoadAsync("NVDA", true));
        offline.Chain = null;
        Pump();
        var viewport = (ScrollViewer)panel.Content!;
        Check(viewport.Viewport.Width > 0 && viewport.Extent.Width <= viewport.Viewport.Width + 1,
            "窄窗期权表最右列需要横向滚动");
        var table = Get<SkiaMarketGrid>(panel, "_gridChain");
        var face = typeof(SkiaMarketGrid).GetMethod("ResolveTextFace", BindingFlags.Static | BindingFlags.NonPublic)!;
        using var paint = new SkiaSharp.SKPaint { Typeface = (SkiaSharp.SKTypeface)face.Invoke(null, [false])!, TextSize = 11.4f, IsAntialias = true, SubpixelText = true };
        var widths = Get<float[]>(table, "_colWidths");
        var headers = Get<List<MarketGridColumn>>(table, "_columns");
        var clipped = headers.Where((col, i) => paint.MeasureText(col.Header) + 2 * table.CellPadding > widths[i]);
        Check(table.RowCount == 12 && !clipped.Any(), $"窄窗期权列未完整显示 {string.Join("、", clipped.Select(c => c.Header))}");
        var search = Get<TextBox>(panel, "_searchBox");
        var drop = Get<Border>(panel, "_searchDropCard");
        Click(Get<Dictionary<string, Button>>(panel, "_symBtns")["NVDA"]);
        Pump(260);
        Check(search.Text == "NVDA" && !drop.IsVisible, "快选标的后搜索结果重新弹出遮挡期权表");
        search.Text = "TSL";
        Pump(200);
        Check(drop.IsVisible, "手动搜索时未提供候选标的");
        Finish(panel.LoadAsync("NVDA"));
        Check(search.Text == "TSL", "同一标的刷新打断用户正在输入的搜索");
        Finish(panel.LoadAsync("AAPL"));
        Pump(240);
        Check(!drop.IsVisible && string.IsNullOrEmpty(search.Text), "外部换票后仍有前一标的的搜索文字或遮罩");
        Call(trade, "SetCenterMode", "single");
    }

    private static void CheckSnapshot(TradeView trade, Offline offline)
    {
        var chart = Get<KlineChartControl>(trade, "_klineChart");
        var price = Get<TextBlock>(trade, "_txtLastPx");
        var shown = price.Text;
        var wrong = JsonSerializer.Deserialize<JsonElement>("""{"symbol":"WRONG","market":"crypto","book":{"last_price":2121}}""");
        Call(trade, "ApplyTerminalSnapshot", wrong, false, null!);
        Check(price.Text == shown, "其他市场的快照被应用到当前标的");
        var mismatch = JsonSerializer.Deserialize<JsonElement>("""{"book":{"symbol":"WRONG","last_price":2200}}""");
        Call(trade, "ApplyTerminalSnapshot", mismatch, false, null!);
        Check(price.Text == shown, "其他标的的嵌套报价被写入当前页面");
        var change = Get<TextBlock>(trade, "_txtChg");
        var history = new[] { new { t = 1704067200, o = 100, h = 101, l = 99, c = 101 },
                              new { t = 1704070800, o = 101, h = 130, l = 101, c = 126 } };
        var snapshot = JsonSerializer.SerializeToElement(new { candles = history, book = new { last_price = 126, day_stats = new { net_pct = -1.25 } } });
        Call(trade, "ApplyTerminalSnapshot", snapshot, false, null!);
        Check(change.Text == "-1.25%", "把历史窗口总涨幅当作当日涨幅");
        snapshot = JsonSerializer.SerializeToElement(new { candles = history, book = new { last_price = 126 } });
        Call(trade, "ApplyTerminalSnapshot", snapshot, false, null!);
        Check(change.Text == "—", "缺少当日涨幅时以历史累计涨幅回填");
        offline.FailHistory = true;
        Call(trade, "SwitchInterval", "30m");
        Pump();
        Check(chart.IntervalLabel == "30m" && Get<System.Collections.IList>(chart, "_bars").Count == 0
            && !Get<bool>(chart, "_loading"), "周期切换失败后仍显示前一周期的走势或加载状态");
        offline.FailHistory = false;
        Call(trade, "SwitchInterval", "1h");
        Finish(trade.RefreshAsync());
    }

    private static void CheckQuoteData(TradeView trade, Offline offline)
    {
        var data = JsonSerializer.Deserialize<JsonElement>("""
            {"bid_size":999999,"ask_size":555,"bid":0.00001234,"ask":0.00001235,
              "last_price":0.00001235,"price_decimals":8,"qty_decimals":8,"tape_mode":"tick_live",
              "recent_trades":[{"ts":1704067200,"price":0.00001235,"amount":0.00000004,"side":"sell"},
              {"time":"09:35:17","is_buyer_maker":false},{}]}
            """);
        Call(trade, "RenderBookAndTicks", data, default(JsonElement), false);
        var ticks = Get<SkiaMarketGrid>(trade, "_gridTicks");
        var tiny = Cells(ticks, 0);
        var unknown = Cells(ticks, 2);
        Check(tiny[2] == "0.00001235" && tiny[3] == "0.00000004", "小额成交精度丢失");
        Check(tiny[0] == DateTimeOffset.FromUnixTimeSeconds(1704067200).LocalDateTime.ToString("HH:mm:ss"), "数值时间戳被截为错误时间");
        Check(tiny[1] == "主卖" && Cells(ticks, 1)[1] == "主买" && unknown[1] == "—", "成交方向未按原始数据区分");
        Check(unknown[0] == "—" && unknown[2] == "—" && unknown[3] == "—", "缺失成交字段被显示为零");
        var balance = Get<object>(trade, "_l1Balance");
        Check(Get<TextBlock>(balance, "_ask").Text == "卖盘 <1%", "占比被误报为零");
        var missing = JsonSerializer.Deserialize<JsonElement>("""{"bid_size":500,"market_session":"closed","feed_source":"offline_reference"}""");
        Call(trade, "RenderBookAndTicks", missing, default(JsonElement), false);
        Check(Get<TextBlock>(balance, "_bid").Text == "买盘 —", "未知单边数量被当作零");
        Check(Get<TextBlock>(trade, "_l1Sess").Text == "离线参考", "离线行情被标记为实时");
        Call(trade, "RenderBookAndTicks", data, default(JsonElement), true);
        Check(Get<TextBlock>(trade, "_l1Sess").Text == "缓存快照", "缓存报价缺少提示");
        offline.Heat = """{"mtm":{"quotes":{"NVDA":{"price":150},"QQQ":{"price":500,"change_pct":0}}}}""";
        Finish((Task)Call(trade, "RefreshWatchQuotesAsync", "tradfi")!);
        var quotes = Get<Dictionary<string, StackPanel>>(trade, "_watchQuoteBoxes");
        string Change(string id) => ((TextBlock)quotes[id].Children[1]).Text!;
        Check(Change("NVDA") == "—" && Change("QQQ") == "0.00%", "自选把缺少涨幅和持平显示成上涨");
        var book = JsonSerializer.Deserialize<JsonElement>(offline.Book).GetObj("book");
        Call(trade, "RenderBookAndTicks", book, default(JsonElement), false);
        Check(Cells(ticks, 0)[1] == "下跌" && Get<Button>(trade, "_btnTabTicks").Content!.ToString() == "分钟",
            "分钟成交被误解为真实主动买卖");
    }

    private static void CheckConfirmation(Window window, TradeView view, WorkstationHost host, Offline offline)
    {
        ModalBlurHost.Register(window, view, new Border(), () => true);
        long currentTime = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();
        offline.Book = offline.Book.Replace("\"depth_mode\":", $$"""
            "market":"tradfi","venue":"schwab","symbol":"NVDA","product_type":"equity","feed_source":"schwab_l1_live",
            "healthy":true,"realtime":true,"quote_executable":true,"quote_time_ms":{{currentTime}},"depth_mode":
            """);
        Task Submit() => (Task)Call(view, "SubmitOrderAsync")!;
        PrismDialog Dialog() => window.OwnedWindows.OfType<PrismDialog>().Single();
        var amount = Get<TextBox>(view, "_txtUsd");
        var price = Get<TextBox>(view, "_txtLimitPx");
        var marketOrder = Get<Button>(view, "_marketOrder");
        var limitOrder = Get<Button>(view, "_limitOrder");
        var size = Get<ComboBox>(view, "_cmbSizeMode");
        var blotter = Get<SkiaMarketGrid>(view, "_gridBlotter");
        var summary = Get<TextBlock>(view, "_txtAcctSum");
        var message = Get<TextBlock>(view, "_txtOrderMsg");
        var submit = Get<Button>(view, "_btnSubmitOrder");
        Check(blotter.RowCount == 1, "模拟仓位未呈现");
        host.TogglePrivacyMask();
        Check(!summary.Text!.Any(char.IsDigit) && blotter.RowCount == 0, "隐匿后仍显示账户或仓位");
        Finish(view.RefreshAsync(false));
        Check(!summary.Text!.Any(char.IsDigit) && blotter.RowCount == 0, "刷新后泄漏隐匿的金额或持仓");
        host.TogglePrivacyMask();
        Check(blotter.RowCount == 1, "解除隐匿后持仓未恢复");

        var flatten = (Task)Call(view, "FlattenCurrentAsync")!;
        Set(view, "_symbol", "SPY");
        Call(Dialog(), "TryConfirm");
        Finish(flatten);
        Check(offline.OtherWrites == 0, "切换标的后按旧确认平仓");
        Set(view, "_symbol", "NVDA");
        offline.OtherWrites = 0;
        size.SelectedIndex = 1;
        Check(string.IsNullOrEmpty(amount.Text), "金额直接变为股数");
        Click(Get<List<Button>>(view, "_quickAmtBtns")[0]);
        Check(amount.Text == "1", "股数快捷按钮未使用股数");
        size.SelectedIndex = 0;
        amount.Text = "500";
        Click(Get<Button>(view, "_btnLive"));
        Call(Dialog(), "TryConfirm");
        Pump();
        Finish(view.RefreshAsync(false));
        Check(Get<string>(view, "_mode") == "live", "未切换到实盘验证分支");
        Check(!summary.Text!.Any(char.IsDigit) && blotter.RowCount == 0, "实盘显示模拟余额或持仓");
        Check(string.IsNullOrEmpty(amount.Text), "模拟委托量被带入实盘");
        Check(marketOrder.IsVisible && limitOrder.IsVisible && ((Grid)marketOrder.Parent!).Children.Count == 3 && size.ItemCount == 2, "实盘提供通道不支持的委托参数");

        void Confirm(Action change)
        {
            amount.Text = "500";
            var pending = Submit();
            var dialog = Dialog();
            Get<TextBox>(dialog, "_inputBox").Text = "NVDA";
            change();
            Call(dialog, "TryConfirm");
            if (dialog.IsVisible) dialog.Close(false);
            Finish(pending);
        }
        void Changed(string field, Action change, Action restore)
        {
            Confirm(change);
            Check(offline.Orders.Count == 0 && !Get<bool>(view, "_submitting"), $"确认期间变更{field}未取消原订单");
            if (Get<string>(view, "_market") == "crypto")
                Check(!submit.IsEnabled, "加密市场无实盘通道却显示可提交");
            offline.Orders.Clear();
            restore();
        }
        var valid = JsonSerializer.Deserialize<JsonElement>(offline.Book);
        void Quote(JsonElement data, bool cached = false) => Call(view, "RenderBookAndTicks", data.GetObj("book"), data, cached);
        var expired = JsonSerializer.Deserialize<JsonElement>(offline.Book.Replace(currentTime.ToString(), (currentTime - 16000).ToString()));
        Changed("实时报价已过期", () => Quote(expired), () => Quote(valid));
        Changed("退回缓存", () => Quote(valid, true), () => Quote(valid));
        var blocked = JsonSerializer.Deserialize<JsonElement>(offline.Book.Replace("\"can_trade_live\":true", "\"can_trade_live\":false"));
        Changed("实盘权限撤销", () => Quote(blocked), () => Quote(valid));
        Changed("方向", () => Set(view, "_side", "SELL"), () => Set(view, "_side", "BUY"));
        Changed("方向再切回", () =>
        {
            Click(Get<Button>(view, "_btnSell"));
            Click(Get<Button>(view, "_btnBuy"));
        }, () => { });
        Changed("市场", () => Set(view, "_market", "crypto"), () => Set(view, "_market", "tradfi"));
        Changed("标的", () => Set(view, "_symbol", "SPY"), () => Set(view, "_symbol", "NVDA"));
        Changed("模式", () => Set(view, "_mode", "paper"), () => Set(view, "_mode", "live"));
        Changed("金额", () => amount.Text = "600", () => { });
        Changed("单位", () => size.SelectedIndex = 1, () => size.SelectedIndex = 0);
        Changed("单型", () => Click(limitOrder), () => Click(marketOrder));
        Click(limitOrder);
        price.Text = "142.72";
        Changed("限价", () => price.Text = "148", () => price.Text = "142.72");
        Confirm(() => Check(Submit().IsCompletedSuccessfully && !submit.IsEnabled, "确认期间允许第二次提交"));
        var order = offline.Orders.Single();
        Check(order.GetStr("market") == "tradfi" && order.GetStr("symbol") == "NVDA" && order.GetStr("side") == "BUY"
            && order.GetStr("mode") == "live" && order.GetDouble("amount") == 500 && order.GetDouble("limit_price") == 142.72
            && order.GetBool("live_confirmed") && !order.GetBool("fast_order") && order.GetStr("confirm_symbol") == "NVDA",
            "委托字段偏离已确认内容");
        Check(message.Text!.Contains("已提交"), "完整回执未显示已提交");
        offline.Status = System.Net.HttpStatusCode.Conflict;
        offline.Response = """{"code":"ORDER_RECONCILED","order_id":"sample"}""";
        Confirm(() => { });
        Check(message.Text!.Contains("未重复") && !message.Text.Contains("失败"), "已对账被误报为下单失败");
        offline.Status = System.Net.HttpStatusCode.OK;
        offline.Response = """{"ok":true}""";
        Confirm(() => { });
        Check(!message.Text!.Contains("已提交") && message.Text.Contains("核对"), "缺少实盘回执时未提示核对");
        offline.Orders.Clear();
        var cancel = Submit();
        var prompt = Dialog();
        Get<TextBox>(prompt, "_inputBox").Text = "SPY";
        Call(prompt, "TryConfirm");
        Check(prompt.IsVisible, "输入错误标的仍通过实盘确认");
        prompt.Close(false);
        Finish(cancel);
        Check(offline.Orders.Count == 0 && submit.IsEnabled, "放弃确认后发出订单或未恢复按钮");

        Click(Get<Button>(view, "_btnPaper"));
        Click(marketOrder);
        foreach (string invalid in new[] { "", "0", "-1", "NaN", "1E500" })
        {
            amount.Text = invalid;
            Finish(Submit());
            Finish((Task)Call(view, "PreviewOrderAsync")!);
        }
        Check(offline.Orders.Count == 0 && offline.OtherWrites == 0, "无效委托量仍可提交或预检");
        amount.Text = "500";
        offline.Receipt = new();
        var first = Submit();
        var second = Submit();
        Pump();
        Check(offline.Orders.Count == 1 && !first.IsCompleted && second.IsCompletedSuccessfully, "重复提交未被拦截");
        Set(view, "_symbol", "SPY");
        offline.Receipt.SetResult();
        Finish(first);
        Check(!message.Text!.Contains("SPY") && submit.IsEnabled, "回执误用了新标的或未恢复按钮");
    }

    [STAThread]
    private static int Main(string[] args)
    {
        // 用独立数据目录和纯内存请求处理器，禁止接触日常配置或连接交易引擎。
        string root = Path.Combine(AppContext.BaseDirectory, "test-data", Guid.NewGuid().ToString("N"));
        typeof(DesktopPaths).GetField("_resolvedDataRoot", BindingFlags.Static | BindingFlags.NonPublic)!.SetValue(null, root);
        DesktopPaths.WriteJsonAtomic("desktop_trade_prefs.json", new { fast_order_enabled = true });
        AppBuilder.Configure<App>().UsePlatformDetect().With(FontManagerService.Options).ConfigureFonts(fm =>
        {
            if (ExternalFontCollection.IsAvailable(FontManagerService.FontsDir))
                fm.AddFontCollection(new ExternalFontCollection(FontManagerService.FontsDir));
        }).SetupWithoutStarting();
        FontManagerService.Apply("misans", persist: false);
        CheckGridSnapshots();
        CheckLiveCandles();
        CheckMatrixIndicators();
        var offline = new Offline();
        using var http = new HttpClient(offline);
        var api = new PrismApiClient();
        Set(api, "_http", http);
        var setRust = typeof(PrismApiClient).GetMethod("SetRustState", BindingFlags.Static | BindingFlags.NonPublic)!;
        setRust.Invoke(null, [false]);
        using var offlineOnly = new System.Threading.Timer(_ => setRust.Invoke(null, [false]), null, 1000, 2000);
        if (args is ["--public-chart"])
        {
            var feed = typeof(App).Assembly.GetType("PrismQuantDesktop.Services.ChartFeed")!;
            System.Collections.IList Request(string name, params object[] parameters)
            {
                var job = (Task)feed.GetMethod(name, BindingFlags.NonPublic | BindingFlags.Static)!.Invoke(null, parameters)!;
                job.GetAwaiter().GetResult();
                return (System.Collections.IList)job.GetType().GetProperty("Result")!.GetValue(job)!;
            }
            foreach (string iv in new[] {"1s","5s","10s","30s","1m"})
            {
                long step = iv == "1m" ? 60 : int.Parse(iv[..^1]);
                var bars = (List<CandleBar>)Request("Binance","BTCUSDT",iv,1640995200L + (1000/step*step)*(iv == "1m" ? 60 : 1));
                Console.WriteLine($"{iv} {bars.Count} {bars.FirstOrDefault()?.Ts} {bars.LastOrDefault()?.Ts}");
                Check(bars.Count > 30 && bars[0].Ts == 1640995200 && bars.Zip(bars.Skip(1)).All(pair => pair.Second.Ts - pair.First.Ts == step), "公开历史缺口");
            }
            var usdc = (List<CandleBar>)Request("Binance","BTCUSDC","5s",DateTimeOffset.UtcNow.ToUnixTimeSeconds());
            Check(usdc.Count > 0, "非默认计价币没有历史");
            var recent = (List<CandleBar>)Request("Binance","BTCUSDT","1s", DateTimeOffset.UtcNow.ToUnixTimeSeconds());
            long age = DateTimeOffset.UtcNow.ToUnixTimeSeconds()-recent[^1].Ts;
            int count = Request("News","AAPL",false).Count;
            Console.WriteLine($"最近一秒柱距今 {age} 秒，新闻 {count} 条");
            Check(count > 0 && age is > 0 and < 20, "最新公开行情或新闻失效");
            return Result();
        }
        if (args is ["--hover", var path]) return CheckHover(path);
        if (args is ["--market-start"]) return CheckMarketStart(api, offline);
        if (args is ["--market-replay"]) return ReplayMarket(api, offline);
        if (args is ["--visual", var folder]) return CheckVisuals(api, offline, folder);
        if (args is ["--setup"]) { CheckLoginSetup(api, offline); return Result(); }
        bool channelsOnly = args.Contains("--channels");
        if (!args.Contains("--shell")) CheckTerminal(api, offline, channelsOnly);
        if (channelsOnly) return Result();
        var shellApi = new PrismApiClient();
        Set(shellApi, "_http", http);
        CheckShell(shellApi, offline);
        CheckLoginSetup(api, offline);
        return Result();
    }

    private static void CheckTerminal(PrismApiClient api, Offline offline, bool channelsOnly)
    {
        var frame = new Border { Width = 1420, Height = 812 };
        var window = new Window { Title = "桌面终端离线测试", Content = frame, ShowActivated = false, ShowInTaskbar = false, Width = 1420, Height = 812 };
        var host = Activator.CreateInstance<WorkstationHost>();
        void Bind(string name, object value) => typeof(WorkstationHost).GetProperty(name)!.SetValue(host, value);
        Bind(nameof(host.Api), api);
        Bind(nameof(host.OwnerWindow), window);
        Bind(nameof(host.GetIsDark), new Func<bool>(() => true));
        Bind(nameof(host.ShowToastAction), new Action<string, string>((_, _) => { }));

        CheckQuoteOrder(host);
        if (channelsOnly)
        {
            window.Show();
            CheckChannels(host, offline, frame);
            window.Close();
            return;
        }
        using var terminal = new MarketTerminalView(host);
        frame.Child = terminal;
        window.Show();
        Pump();
        var groups = Get<ComboBox>(terminal, "_quickGroupBox");
        for (int i = 0; i < 4; i++)
        {
            groups.SelectedIndex = i;
            window.UpdateLayout();
            var label = groups.GetVisualDescendants().OfType<TextBlock>().Single(b => !string.IsNullOrEmpty(b.Text));
            Check(label.TextLayout.Width <= label.Bounds.Width + 0.5 && label.Bounds.Height > 0, $"第 {i + 1} 组文字被裁切");
        }
        var book = terminal.GetVisualDescendants().OfType<SkiaMarketGrid>().Single(g => g.RowCount == 4);
        Check(book.Bounds.Height >= book.HeaderHeight + book.RowCount * book.RowHeight, "盘口末行被裁切");

        var chain = terminal.GetVisualDescendants().OfType<OptionsChainPanel>().Single();
        var optionTable = Get<SkiaMarketGrid>(chain, "_gridChain");
        foreach (var (w, h) in new[] { (1420, 812), (1050, 600), (1160, 640), (1800, 968) })
        {
            frame.Width = w;
            frame.Height = h;
            Pump();
            CheckWholeRows(optionTable, $"{w}×{h} 期权表");
            var optionsViewport = (ScrollViewer)chain.Content!;
            Check(optionsViewport.Extent.Width <= optionsViewport.Viewport.Width + 1
                && optionsViewport.Extent.Height <= optionsViewport.Viewport.Height + 1,
                $"{w}×{h} 市场终端的期权面板产生额外滚动");
            CheckWholeRows(terminal.GetVisualDescendants().OfType<SkiaMarketGrid>().Single(g => g.RowCount == 1), $"{w}×{h} 成交列表");
            var ohlc = terminal.GetVisualDescendants().OfType<TextBlock>().FirstOrDefault(b => b.Text?.Contains("  O\u00a0") == true);
            Check(ohlc != null && HasAllText(ohlc), $"{w}×{h} 行情图开高低收被截断");
        }

        frame.Width = 1050;
        frame.Height = 600;
        CheckWatchlist(terminal, offline);
        CheckChain(terminal, chain, offline);
        // 实际鼠标停在测试窗上时，本地十字线优先。跨图测试只接收合成的悬停和联动事件。
        var liveTimer = Get<DispatcherTimer>(terminal, "_liveTimer");
        liveTimer.Stop();
        terminal.IsHitTestVisible = false;
        try { CheckChartLink(terminal, host); }
        finally
        {
            terminal.IsHitTestVisible = true;
            liveTimer.Start();
        }
        CheckHeatmap(terminal, host, offline);
        CheckSplits(terminal);
        using var trade = new TradeView(host);
        frame.Child = trade;
        Pump();
        foreach (var (w,h) in new[] { (1420,812), (1050,600), (1650,958) })
        {
            frame.Width = w;
            frame.Height = h;
            Pump();
            var watch = Get<ListBox>(trade, "_lstWatch");
            var visible = watch.GetVisualDescendants().OfType<ListBoxItem>().Where(item =>
                item.TranslatePoint(default, watch)!.Value.Y < watch.Bounds.Height - .5).ToList();
            Check(visible.All(item => item.TranslatePoint(new Point(0, item.Bounds.Height), watch)!.Value.Y <= watch.Bounds.Height + .5),
                $"{w}×{h} 交易自选末行不完整");
            var quote = Get<ScrollViewer>(trade, "_panelUsL1");
            var ohlc = Get<TextBlock>(trade, "_txtOhlc");
            Check(ohlc.Text!.Contains("  O\u00a0") && HasAllText(ohlc), $"{w}×{h} 交易图开高低收被截断");
            var tape = Get<SkiaMarketGrid>(trade, "_gridTicks");
            if (tape.IsVisible) CheckWholeRows(tape, $"{w}×{h} 交易成交列表");
            var submit = Get<Button>(trade, "_btnSubmitOrder");
            var form = Get<Border>(trade, "_orderPanel");
            Check(quote.Viewport.Height > 0 && quote.Extent.Height <= quote.Viewport.Height + 1, $"{w}×{h} 报价不完整");
            Check(quote.TranslatePoint(new Point(0, quote.Bounds.Height), trade)!.Value.Y <= form.TranslatePoint(default, trade)!.Value.Y,
                $"{w}×{h} 报价与订单重叠");
            Check(submit.Bounds.Height > 0 && submit.TranslatePoint(new Point(0, submit.Bounds.Height), trade)!.Value.Y <= trade.Bounds.Height,
                $"{w}×{h} 提交入口不可见");
            Click(Get<Button>(trade, "_limitOrder"));
            Call(trade, "ShowOrderMsg", new string('测', 90));
            Pump();
            var amount = Get<TextBox>(trade, "_txtUsd");
            var viewport = amount.GetVisualAncestors().OfType<ScrollViewer>().First();
            Check(viewport.Extent.Height <= viewport.Viewport.Height + .5 && quote.Extent.Height <= quote.Viewport.Height + .5,
                $"{w}×{h} 长回执遮挡限价单字段或报价区，字段 {viewport.Extent.Height}/{viewport.Viewport.Height}，报价 {quote.Extent.Height}/{quote.Viewport.Height}");
            Click(Get<Button>(trade, "_marketOrder"));
            Call(trade, "ShowOrderMsg", "");
            if (w == 1050) CheckCompactTabs(trade, offline);
        }
        CheckSnapshot(trade, offline);
        CheckQuoteData(trade, offline);
        CheckPositionSources(trade, host, offline);
        CheckConfirmation(window, trade, host, offline);
        frame.Child = null;
        CheckChannels(host, offline, frame);
        window.Close();
    }

    private static int Result()
    {
        Console.WriteLine($"桌面终端离线验收，共 {_checks} 项，失败 {_failures} 项");
        return _failures == 0 ? 0 : 1;
    }
}
