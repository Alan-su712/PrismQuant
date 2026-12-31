using System.Text.Json;
using Avalonia.Controls;
using Avalonia.VisualTree;
using PrismQuantDesktop;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Services;
using PrismQuantDesktop.Views;

internal static partial class TerminalCheck
{
    private static void CheckAnalysis(MainWindow shell, ContentControl content, Offline offline)
    {
        var host = Get<WorkstationHost>(shell, "_host");
        var reads = new System.Collections.Concurrent.ConcurrentQueue<Uri>();
        var delayed = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        bool unavailable = false;
        offline.ChannelResponse = async uri =>
        {
            reads.Enqueue(uri);
            if (unavailable) return "{}";
            if (uri.Query.Contains("venue=bybit")) await delayed.Task;
            if (uri.AbsolutePath == "/api/crypto/omni")
                return """{"venue":"binance","scan":{"rows":[{"symbol":"BTCUSDT","mark_price":9987,"change_pct":9}]}}""";
            if (uri.AbsolutePath == "/api/terminal/quotes" && uri.Query.Contains("venue=okx"))
                return """{"market":"crypto","venue":"okx","product_type":"perpetual","feed_source":"okx_perpetual_ticker_24h","ok":true,"quotes":{"BTCUSDT":{"price":60003,"change_pct":-0.15},"ETHUSDT":{"price":1287.5}}}""";
            if (uri.AbsolutePath == "/api/terminal/book-trades") return "{}";
            return MarketResponse(uri);
        };
        void Select(string id) => Call(host, "SelectChannel", "crypto", id);
        try
        {
            shell.ApplyTheme(false, persist: false);
            shell.NavigateTo("market");
            Pump(240);
            var screen = (MarketView)content.Content!;
            Check(((string[])Call(screen, "ParseSymbols", "msft，AAPL msft")!).SequenceEqual(new[] { "MSFT", "AAPL" }),
                "自选美股未保留顺序或去重");
            var primary = screen.GetVisualDescendants().OfType<Button>().First(b => b.Classes.Contains("primary"));
            var label = primary.GetVisualDescendants().OfType<TextBlock>().FirstOrDefault();
            Check(label?.Foreground is Avalonia.Media.ISolidColorBrush { Color.R: > 220, Color.G: > 220, Color.B: > 220 },
                "浅色主题主操作为暗字深底，文字对比不足");
            shell.ApplyTheme(true, persist: false);
            Select("bybit");
            Click(Get<Button>(screen, "_btnMktCr"));
            Pump(60);
            Check(((string[])Call(screen, "ParseSymbols", "eth BTCUSDT")!).SequenceEqual(new[] { "ETHUSDT", "BTCUSDT" }) &&
                ((string[])Call(screen, "ParseSymbols", "btc&other")!).Length == 0, "自选加密代码未补齐或错误代码被接受");
            Select("okx");
            Pump(120);
            delayed.TrySetResult();
            Finish(screen.RefreshAsync(false));
            var tiles = Get<List<HeatmapTile>>(Get<SkiaMarketHeatmap>(screen, "_heatmap"), "_tiles");
            Check(tiles.Any(t => t.Symbol == "BTCUSDT" && t.Price == 60003) && !tiles.Any(t => t.Price == 9987),
                "市场看板用标记价覆盖现货或永续成交，或热力跳转丢失计价币");
            Check(reads.Any(u => u.AbsolutePath == "/api/terminal/klines" && u.Query.Contains("venue=okx") &&
                u.Query.Contains("product_type=perpetual") && u.Query.Contains("symbol=BTCUSDT")), "板块走势未指定同一交易所与产品");
            var table = Get<SkiaMarketGrid>(screen, "_gridSectors");
            var rows = Enumerable.Range(0, table.RowCount).Select(i => Cells(table, i)).ToList();
            Check(rows.Any(c => c.Contains("ETH") && c[^1] == "—") && !rows.Any(c => c[^1] == "0.00%"),
                "涨幅缺失被当作持平");
            Check(!reads.Any(u => u.AbsolutePath == "/api/crypto/omni"), "只读面板向其他账户索取永续策略数据");
            CheckWholeRows(table, "市场排行");
            unavailable = true;
            Select("bitget");
            Finish(screen.RefreshAsync(false));
            Check(Get<List<HeatmapTile>>(Get<SkiaMarketHeatmap>(screen, "_heatmap"), "_tiles").All(t => t.Price <= 0)
                && Get<List<ChartSeries>>(Get<LineChartControl>(screen, "_idxChart"), "_series").Count == 0,
                "切换后仍显示旧交易所的行情或走势");
        }
        finally
        {
            delayed.TrySetResult();
            Select("auto");
            offline.ChannelResponse = null;
        }
    }
}
