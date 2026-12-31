using System.Text.Json;
using Avalonia;
using Avalonia.Controls;
using PrismQuantDesktop.Views;
using Avalonia.VisualTree;
using PrismQuantDesktop;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Services;

internal static partial class TerminalCheck
{
    private static void CheckOverview(MainWindow shell, ContentControl content, Offline offline)
    {
        bool empty = true;
        offline.ChannelResponse = uri =>
        {
            if (empty) return Task.FromResult("{}");
            if (uri.AbsolutePath == "/api/realtime/mtm")
                return Task.FromResult("""{"quotes":{"SPY":{"price":110,"change_pct":1},"QQQ":{"price":0},"TLT":{"price":98,"change_pct":-1}}}""");
            if (uri.AbsolutePath == "/api/prediction/overview")
                return Task.FromResult("""{"scan":{"rows":[{"question":"测试事件","market_prob_yes":0,"calibrated_prob_yes":0.24}]}}""");
            if (uri.AbsolutePath != "/api/terminal/klines") return Task.FromResult(MarketResponse(uri));
            var query = System.Web.HttpUtility.ParseQueryString(uri.Query);
            string market = query["market"]!, symbol = query["symbol"]!;
            bool us = market == "tradfi";
            var daily = us ? new[] { 100, 105, 110 } : new[] { 50, 55, 61 };
            return Task.FromResult(JsonSerializer.Serialize(new { ok = true, klines = new
            {
                market, symbol, interval = "1d", venue = us ? "schwab" : "binance", product_type = us ? "equity" : "spot",
                feed_source = us ? "schwab_broker_live" : "binance_spot_klines",
                candles = daily.Select((c, i) => new { t = 1704067200 + (i + (us ? 0 : 1)) * 86400, c }),
            } }));
        };
        try
        {
            shell.NavigateTo("mission");
            Pump(240);
            var page = (LumenMissionControlView)content.Content!;
            Finish(page.RefreshAsync(false));
            var text = string.Join(" ", page.GetVisualDescendants().OfType<TextBlock>().Where(t => t.IsEffectivelyVisible).Select(t => t.Text));
            Check(!text.Contains("76 / 100") && !text.Contains("低敞口") && !text.Contains("正常曲线") && !text.Contains("风控在线"),
                "看板在没有证据时生成了方向、评分或风险结论");
            var line = page.GetVisualDescendants().OfType<LineChartControl>().FirstOrDefault();
            if (line == null) { Check(false, "看板缺少可比较的走势"); return; }
            empty = false;
            Finish(page.RefreshAsync(false));
            var series = Get<List<ChartSeries>>(line, "_series");
            Check(series.Count >= 2 && series.All(s => s.Values.Count == 2 && s.Values[0] == 0)
                && series.Any(s => Math.Abs(s.Values[^1] - 10) < .001) && series.Any(s => Math.Abs(s.Values[^1] - 4.7619) < .001),
                "跨市场走势未对齐共同交易日，或用不同起点计算区间涨幅");
            var grid = Get<SkiaMarketGrid>(page, "_events");
            Check(grid.RowCount == 1 && Cells(grid, 0).Contains("0.00%"), "预测事件真实零概率被隐藏");
            Click(Get<Button>(page, "_orbit"));
            Pump(240);
            var atlas = Get<SkiaResonanceCanvas>(page, "_resonanceCanvas");
            Check(atlas.IsEffectivelyVisible && atlas.Bounds.Height >= 320 && atlas.TranslatePoint(new(0, atlas.Bounds.Height), page)!.Value.Y <= page.Bounds.Height,
                "三维视图或下方卡片超出跨市场看板");
            empty = true;
            Finish(page.RefreshAsync(false));
            Check(Get<List<ChartSeries>>(line, "_series").Count == 0 && grid.RowCount == 0, "刷新失败时沿用旧曲线或预测事件");
        }
        finally { offline.ChannelResponse = null; }
    }
}
