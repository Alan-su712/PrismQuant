using System.Diagnostics;
using System.Reflection;
using System.Text.Json;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Media.Imaging;
using Avalonia.Threading;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Services;
using PrismQuantDesktop.Views;
using PrismQuantDesktop.Views.Trade;

internal static partial class TerminalCheck
{
    private static void CheckProxyWatch()
    {
        const string name = "PRISMQUANT_MARKET_PROXY_FILE";
        const string pin = "http://127.0.0.1:32100";
        string? previous = Environment.GetEnvironmentVariable(name);
        string path = Path.GetTempFileName();
        try
        {
            Environment.SetEnvironmentVariable(name, path);
            var watch = typeof(CryptoLiveStreamService).GetMethod("WatchProxyAsync", BindingFlags.NonPublic | BindingFlags.Static)!;
            foreach (string next in new[] { "http://127.0.0.1:32101", "" })
            {
                File.WriteAllText(path, pin);
                using var connection = new CancellationTokenSource();
                var pending = (Task)watch.Invoke(null, [pin, connection])!;
                if (pending.Wait(650)) throw new Exception("有效的代理绑定被提前取消");
                if (next.Length == 0) File.Delete(path);
                else File.WriteAllText(path, next);
                if (!pending.Wait(2000) || !connection.IsCancellationRequested)
                    throw new Exception("代理更换或失效时静默连接未取消");
            }
        }
        finally
        {
            Environment.SetEnvironmentVariable(name, previous);
            File.Delete(path);
        }
    }

    private static int CheckMarketStart(PrismApiClient api, Offline offline)
    {
        CheckProxyWatch();
        var release = new TaskCompletionSource<string>(TaskCreationOptions.RunContinuationsAsynchronously);
        var calls = new System.Collections.Concurrent.ConcurrentQueue<(Uri Url, long At)>();
        var timer = Stopwatch.StartNew();
        offline.ChannelResponse = uri =>
        {
            if (uri.AbsolutePath != "/api/terminal/klines") return Task.FromResult("{}");
            calls.Enqueue((uri, timer.ElapsedMilliseconds));
            return release.Task;
        };
        using var warm = new BackgroundWarmupService(api);
        warm.StartOnce();
        try
        {
            while (calls.Count < 2 && timer.ElapsedMilliseconds < 6500) Pump(10);
            foreach (var (uri, at) in calls)
                Console.WriteLine($"{uri.Query} 预热发出 {at} 毫秒");
            var front = new[] { ("tradfi", "NVDA"), ("crypto", "BTCUSDT") }.Select(x =>
                api.GetAsync($"/api/terminal/klines?market={x.Item1}&symbol={x.Item2}&interval=1h&limit=800")).ToArray();
            Pump(30);
            if (calls.Count != 2 || calls.Any(c => c.At >= 1200) || front.Any(t => t.IsCompleted))
                throw new Exception("首图预热未与前台合并或被非行情任务阻塞");
            release.SetResult("{}");
            Finish(Task.WhenAll(front));
        }
        finally { release.TrySetResult("{}"); }
        return 0;
    }

    // 使用真实控件和内存响应。位图绘制不代表显示器已经呈现该帧。
    private static int ReplayMarket(PrismApiClient api, Offline offline)
    {
        var frame = new Border { Width = 1420, Height = 812 };
        var window = new Window { Content = frame, ShowActivated = false, ShowInTaskbar = false, Width = 1420, Height = 812 };
        var host = Activator.CreateInstance<WorkstationHost>();
        void Bind(string name, object value) => typeof(WorkstationHost).GetProperty(name)!.SetValue(host, value);
        Bind(nameof(host.Api), api);
        Bind(nameof(host.OwnerWindow), window);
        Bind(nameof(host.GetIsDark), new Func<bool>(() => true));
        Bind(nameof(host.ShowToastAction), new Action<string, string>((_, _) => { }));
        Console.WriteLine(typeof(TradeView).Assembly.ManifestModule.ModuleVersionId);
        var sample = ManualMarket();
        offline.ChannelResponse = uri => Task.FromResult(uri.AbsolutePath switch {
            "/api/prediction/overview" => sample, "/api/terminal/snapshot" or "/api/terminal/klines" => "{\"market\":\"offline\",\"ok\":false}",
            _ => "{}" });
        using var trade = new TradeView(host);
        frame.Child = trade;
        window.Show();
        Pump();
        var chart = Get<KlineChartControl>(trade, "_klineChart");
        var buttons = Get<Dictionary<string, Button>>(trade, "_ivBtns");
        var channel = trade.GetType().GetProperty("Channel", Private)!.GetValue(trade)!;
        string Key(string s, string iv) => (string)channel.GetType().GetMethod("CandleKey")!.Invoke(channel, [s, iv])!;
        var rows = Enumerable.Range(0, 800).Select(i => new CandleBar(1700000000 + 3600 * i, 100, 102, 98, 100 + Math.Sin(i), i)).ToList();
        foreach (string s in new[] { "NVDA", "SPY", "QQQ", "AAPL" })
        foreach (string iv in new[] { "1h", "1d" })
            DesktopCacheService.Set(Key(s, iv), JsonSerializer.SerializeToElement(new { symbol = s, interval = iv, market = "tradfi", venue = "schwab", product_type = "equity", feed_source = "schwab_broker_live",
                candles = rows.Select(b => new { t = b.Ts, o = b.Open, h = b.High, l = b.Low, c = b.Close, v = b.Volume }) }));
        void Measure(string label, int n, Action<int> action, Control? render = null)
        {
            var timings = new List<double>();
            using var bitmap = render == null ? null :
                new RenderTargetBitmap(PixelSize.FromSize(render.Bounds.Size, 1), new Vector(96, 96));
            var process = Process.GetCurrentProcess();
            var cpu = process.TotalProcessorTime;
            long bytes = GC.GetTotalAllocatedBytes();
            for (int i = 0; i < n; i++)
            {
                long start = Stopwatch.GetTimestamp();
                action(i);
                if (render != null) { window.UpdateLayout(); bitmap!.Render(render); }
                timings.Add(Stopwatch.GetElapsedTime(start).TotalMilliseconds);
                if (i % 20 == 19) Pump(2);
            }
            timings.Sort();
            if (bitmap != null) bitmap.Save(Path.Combine(AppContext.BaseDirectory, label + ".png"));
            Console.WriteLine($"{label} n={n} p50={timings[n/2-1]:F4} p95={timings[n*95/100-1]:F4} cpu={(process.TotalProcessorTime-cpu).TotalMilliseconds:F0} alloc={GC.GetTotalAllocatedBytes()-bytes} peak={process.PeakWorkingSet64}");
        }
        Measure("symbol", 100, i => {
            trade.SelectMarketAndSymbol("tradfi", i % 2 == 0 ? "SPY" : "NVDA");
            if (Get<List<CandleBar>>(chart, "_bars").Count != 800) throw new Exception($"第{i}次切换标的未命中 {channel} {chart.IntervalLabel}");
        }, frame);
        Measure("interval", 100, i => {
            string iv = i % 2 == 0 ? "1d" : "1h";
            Set(trade, "_lastSnapshot", JsonSerializer.Deserialize<JsonElement>(offline.Book));
            Click(buttons[iv]);
            if (chart.IntervalLabel != iv || Get<List<CandleBar>>(chart, "_bars").Count != 800) throw new Exception("切换周期未命中");
        }, frame);
        var mem = (System.Collections.IDictionary)typeof(DesktopCacheService).GetField("Mem", BindingFlags.Static | BindingFlags.NonPublic)!.GetValue(null)!;
        Measure("disk", 100, i => {
            var symbol = i % 2 == 0 ? "SPY" : "NVDA";
            mem.Remove(Key(symbol, "1h"));
            trade.SelectMarketAndSymbol("tradfi", symbol);
            if (Get<List<CandleBar>>(chart, "_bars").Count != 800) throw new Exception("磁盘未命中");
        }, frame);
        var matrix = Get<MultiChartMatrixControl>(trade, "_multiMatrix");
        Call(trade, "SetCenterMode", "quad");
        Pump();
        Measure("quad", 100, i => {
            var iv = i % 2 == 0 ? "1d" : "1h";
            Finish(matrix.LoadMatrixAsync("tradfi", iv, ["SPY", "QQQ", "NVDA", "AAPL"]));
            if (Get<KlineChartControl[]>(matrix, "_charts").Any(c => c.IntervalLabel != iv || Get<List<CandleBar>>(c, "_bars").Count != 800))
                throw new Exception("四屏未命中");
        }, frame);
        Call(trade, "SetCenterMode", "single");
        Pump();
        chart.SetCandles(rows.ToList());
        void Tail(int i) => chart.UpdateLastBar(rows[^1] with { Close = 100 + Math.Cos(i), Volume = i });
        Measure("tail", 1000, Tail);
        Measure("chart", 1000, Tail, chart);
        var reference = new KlineChartControl();
        reference.SetCandles(Get<List<CandleBar>>(chart, "_bars").ToList());
        foreach (var name in new[] { "_ma20", "_ema50", "_bollMid", "_bollUp", "_bollDn", "_macdDif", "_macdDea", "_macdHist", "_rsi14" })
            if (!Get<double[]>(chart, name).SequenceEqual(Get<double[]>(reference, name))) throw new Exception(name);
        trade.SelectMarketAndSymbol("crypto", "BTCUSDT");
        Pump();
        var grid = Get<SkiaMarketGrid>(trade, "_gridBook");
        var method = trade.GetType().GetMethod("RenderDepth", Private)!;
        var depthType = method.GetParameters()[0].ParameterType;
        List<(double, double?)> Levels(double price, int i) =>
            Enumerable.Range(1, 8).Select(j => (price + j, (double?)(i + j))).ToList();
        var depth = Enumerable.Range(0, 1000).Select(i =>
            Activator.CreateInstance(depthType, Levels(101, i), Levels(90, i), true, "BTC")!).ToArray();
        Measure("book", 1000, i => Call(trade, "RenderDepth", depth[i]), grid);
        using var prediction = new PredictionView(host);
        frame.Child = prediction;
        Finish(prediction.RefreshAsync());
        Pump();
        Measure("prediction", 100, i => {
            frame.Child = null;
            frame.Child = prediction;
            if (Get<object>(prediction, "_selected") == null) throw new Exception("预测事件未命中");
        }, frame);
        if (typeof(TradeView).Assembly.GetType("PrismQuantDesktop.Services.ResidentMarket") is { } type)
        {
            frame.Child = null;
            Pump();
            var requests = new System.Collections.Concurrent.ConcurrentQueue<Uri>();
            offline.ChannelResponse = uri => { requests.Enqueue(uri); return Task.FromResult("{}"); };
            var enabled = typeof(WorkstationHost).GetProperty("PublicStreamsEnabled", Private)!;
            enabled.SetValue(host, true);
            var resident = typeof(WorkstationHost).GetProperty("Resident", Private)!.GetValue(host)!;
            for (int i = 0; i <= 20; i++)
                type.GetMethod("Focus", BindingFlags.NonPublic | BindingFlags.Instance)!.Invoke(resident, [channel, $"T{i}", "1h"]);
            var jobs = ((System.Collections.IEnumerable)Call(resident, "Histories")!).Cast<object>().Select(j => j.ToString()!).ToList();
            if (jobs.Distinct().Count() != 24 || jobs.Any(x => x.Contains("T0 "))) throw new Exception("常驻集合错误");
            Pump(13000);
            enabled.SetValue(host, false);
            Pump(300);
            var first = requests.Count;
            Pump(3600);
            if (first != requests.Count) throw new Exception("退出后仍有常驻请求");
            var histories = new HashSet<(string, string)>();
            var books = new HashSet<string>();
            foreach (var uri in requests)
            {
                var q = System.Web.HttpUtility.ParseQueryString(uri.Query);
                var symbol = q["symbol"] ?? "";
                if (uri.AbsolutePath == "/api/terminal/book-trades")
                {
                    if (q["quotes_only"] != "1") throw new Exception("后台请求未隔离模拟盘");
                    if (symbol.StartsWith("T") && int.TryParse(symbol[1..], out _)) books.Add(symbol);
                }
                else if (uri.AbsolutePath == "/api/terminal/klines") histories.Add((symbol, q["interval"]!));
                else if (uri.AbsolutePath is not ("/api/realtime/mtm" or "/api/terminal/quotes"))
                    throw new Exception("后台请求超出行情范围");
            }
            Console.WriteLine($"常驻历史 {histories.Count} 盘口 {books.Count} 总请求 {first}");
            if (histories.Count != 24 || books.Count != 20 || books.Contains("T0") ||
                histories.Count(x => x.Item1 == "T20") != 5 || first <= 44)
                throw new Exception("后台预热覆盖不完整");
            var key = Key("SPY", "1h");
            Console.WriteLine($"长历史驻留 {mem.Contains(key)}");
            mem.Remove(key);
            DesktopCacheService.Set(key, JsonSerializer.SerializeToElement(new { feed_source = "schwab_broker_live",
                candles = rows.TakeLast(180).Select(b => new { t = b.Ts, c = b.Close }) }));
            if (!DesktopCacheService.TryGet(key, out var retained, out _) || retained.GetArr("candles").Count != 800)
                throw new Exception("短响应覆盖长历史");

            // 前面的旧标的已不在最近 20 个内。填满内存后逐个检查仍应常驻的历史。
            var reserved = Enumerable.Range(1, 19).Select(i => Key($"T{i}", "1h"))
                .Concat(new[] { "1m", "15m", "1h", "4h", "1d" }.Select(iv => Key("T20", iv))).ToArray();
            foreach (var id in reserved) DesktopCacheService.Set(id, retained);
            for (int i = 0; i < 160; i++)
                DesktopCacheService.Set($"pressure_{i}", JsonSerializer.SerializeToElement(i));
            if (mem.Count > 120 || reserved.Any(id => !DesktopCacheService.TryGetMemoryOnly(id, out var data, out _) ||
                data.GetArr("candles").Count != 800))
                throw new Exception("缓存压力下丢失常驻历史");
            Console.WriteLine($"缓存压力下保留 {reserved.Length} 组，每组 800 根");
        }
        window.Close();
        return 0;
    }
}
