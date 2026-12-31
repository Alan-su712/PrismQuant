using System.Text.Json;
using System.Web;
using Avalonia.Controls;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Services;
using PrismQuantDesktop.Views;
using PrismQuantDesktop.Views.Research;

internal static partial class TerminalCheck
{
    private static void CheckResearchHistory(ResearchView view, Offline offline)
    {
        var host = Get<WorkstationHost>(view, "_host");
        var replay = Get<LumenTimeMachineControl>(view, "_timeMachine");
        var panel = Get<MonteCarloLabPanel>(view, "_mcPanel");
        var symbol = Get<TextBox>(replay, "_txtSymbol");
        var market = Get<ComboBox>(replay, "_cmbMarket");
        var chart = Get<KlineChartControl>(replay, "_kline");
        var fan = Get<object>(panel, "_fanChart");
        var initial = (string)Call(host, "Selection", "crypto")!;
        var stamp = new DateTimeOffset(2026, 8, 7, 18, 0, 0, TimeSpan.Zero);
        var format = typeof(KlineChartControl).GetMethod("FmtTsFull", System.Reflection.BindingFlags.NonPublic | System.Reflection.BindingFlags.Static)!;
        string Format(long ts) => (string)format.Invoke(null, [ts, "1d"])!;
        Check(Format(stamp.ToUnixTimeSeconds()) == "2026-08-07" && Format(stamp.ToUnixTimeMilliseconds()) == "2026-08-07"
            && Format(long.MaxValue) == "", "日线日期随电脑时区错位或异常时间溢出");
        string lastPath = "";
        bool mismatch = false, broken = false, delay = false;
        const string PendingSymbol = "PENDING";
        var pending = new TaskCompletionSource<string>(TaskCreationOptions.RunContinuationsAsynchronously);
        string delayedResponse = "";
        string Payload(Uri uri)
        {
            var q = HttpUtility.ParseQueryString(uri.Query);
            string domain = q["market"]!, sym = q["symbol"]!, iv = q["interval"]!;
            bool us = domain == "tradfi";
            string venue = us ? q["venue"] ?? "schwab" : q["venue"] ?? "binance";
            string product = us ? "equity" : q["product_type"] ?? "spot";
            string source = us ? $"{venue}_broker_live" : $"{venue}_{product}_klines";
            long step = iv == "1d" ? 86400 : 3600;
            var candles = Enumerable.Range(0, 65).Select(i =>
            {
                double c = sym == PendingSymbol ? 2000 : i < 50 ? 100 + i : 300;
                return new { t = 1700000000L + (broken && i == 4 ? 3 : i) * step, o = c, c, h = c + 1, l = c - 1, v = 7 };
            });
            return JsonSerializer.Serialize(new { ok = true, venue, product_type = product, feed_source = source,
                klines = new { ok = true, market = domain, venue, product_type = product, interval = iv, source,
                    feed_source = source, symbol = mismatch ? "OTHER" : sym, candles } });
        }
        try
        {
            offline.ChannelResponse = uri =>
            {
                if (uri.AbsolutePath != "/api/terminal/klines") return Task.FromResult("{}");
                lastPath = uri.Query;
                string response = Payload(uri);
                if (delay && lastPath.Contains(PendingSymbol)) { delayedResponse = response; return pending.Task; }
                return Task.FromResult(response);
            };
            view.OpenSubTab("timemachine");
            Pump(170);
            Finish(replay.LoadHistoryAsync());
            var equity = Get<List<double>>(replay, "_simEq");
            Check(equity.Count == 65 && equity.Take(50).All(v => v == 10000) && Math.Abs(equity[50] - 9996) < .001,
                "回放未用已完成的均线样本在下一根开盘交易，或把隔夜跳空算进新持仓");
            delay = true;
            symbol.Text = PendingSymbol;
            var old = replay.LoadHistoryAsync();
            Pump(80);
            symbol.Text = "AAPL";
            Check(Get<List<CandleBar>>(chart, "_bars").Count == 0 && Get<List<double>>(replay, "_simEq").Count == 0,
                "编辑回放代码后旧行情和模拟曲线未清空");
            Finish(replay.LoadHistoryAsync());
            pending.TrySetResult(delayedResponse);
            Finish(old);
            Check(Get<List<CandleBar>>(chart, "_bars") is { Count: > 0 } latest && latest[^1].Close < 400 && lastPath.Contains("AAPL"),
                "新回放加载后未保留当前标的");
            mismatch = true;
            Finish(replay.LoadHistoryAsync());
            Check(Get<List<CandleBar>>(chart, "_bars").Count == 0, "历史回放展示返回的另一标的");
            mismatch = false;
            broken = true;
            Finish(replay.LoadHistoryAsync());
            Check(Get<List<CandleBar>>(chart, "_bars").Count == 0, "历史回放接受重复时间戳");
            broken = false;
            Call(host, "SelectChannel", "crypto", "okx");
            market.SelectedIndex = 1;
            Check(symbol.Text == "BTCUSDT", "切换回放市场仍默认使用美股代码");
            symbol.Text = "BTCUSDT";
            Finish(replay.LoadHistoryAsync());
            Check(lastPath.Contains("venue=okx") && lastPath.Contains("product_type=perpetual"), "回放未指定所选合约渠道");
            Call(replay, "TogglePlay");
            view.OpenSubTab("montecarlo");
            Pump(140);
            Check(!Get<bool>(replay, "_playing"), "切换标签后回放仍在后台运行");
            Get<ComboBox>(panel, "_cmbSym").SelectedIndex = 6;
            Finish(panel.RefreshAsync(true));
            Check(lastPath.Contains("venue=okx") && lastPath.Contains("product_type=perpetual") &&
                Get<TextBlock>(panel, "_txtSummary").Text?.Contains("永续") == true, "压力模拟样本与行情渠道或产品不匹配");
            Check(Get<double[]>(panel, "_lastEmpiricalReturns").Any(r => r > 1),
                "经验样本的大幅变动被静默裁到固定阈值");
            CheckBootstrap(panel, fan);
            mismatch = true;
            Finish(panel.RefreshAsync(true));
            Check(Get<object?>(fan, "_res") == null && Get<TextBlock>(panel, "_kP50").Text == "--",
                "压力模拟源标的冲突后仍显示结果");
        }
        finally
        {
            pending.TrySetResult("{}");
            Call(replay, "StopPlay");
            view.OpenSubTab("backtest");
            Call(host, "SelectChannel", "crypto", initial);
            offline.ChannelResponse = null;
            Pump(100);
        }
    }

    private static void CheckBootstrap(MonteCarloLabPanel panel, object fan)
    {
        var method = panel.GetType().GetMethod("ExecuteBlockBootstrap", System.Reflection.BindingFlags.NonPublic | System.Reflection.BindingFlags.Static)!;
        object Run(double[] returns, int days = 252, double leverage = 1, string shock = "none") =>
            method.Invoke(null, [returns, 20, leverage, shock, 200, 10000d, 861, days])!;
        object? Read(object result, string field) => result.GetType().GetProperty(field)!.GetValue(result);
        double[] Curve(object result, string field) => (double[])Read(result, field)!;
        double[] returns = [0, 0, 0, 0, 0, .1];
        var initial = Run(returns);
        Check(Curve(initial, "P95")[5] > 10000, "五日连续抽样遗漏最末交易日");
        var repeat = Run(returns);
        Check(Curve(initial, "P50").SequenceEqual(Curve(repeat, "P50")) && Curve(initial, "P95").SequenceEqual(Curve(repeat, "P95")),
            "同一数据和种子未稳定复现模拟路径");
        double Vol(object value) => (double)Read(value, "EmpiricalAnnVolPct")!;
        Check(Math.Abs(Vol(Run(returns, 365)) / Vol(initial) - Math.Sqrt(365d / 252)) < 1e-10,
            "全年交易与美股样本使用相同年化系数");
        var liquidated = Run(new double[5], 365, 5, "liq35");
        Check(Curve(liquidated, "P95").Skip(5).All(v => v == 0) && (double)Read(liquidated, "ProbBelowHalf")! == 100
            && (double)Read(liquidated, "TailReturnPct")! == -100, "冲击使可用净值耗尽后仍继续盈利或损失被截断");
        var flat = Run(new double[5]);
        Check(Read(flat, "SharpeP50") == null && Curve(flat, "P50").All(v => v == 10000), "零波动样本显示无意义的夏普比率");
        var rising = Run(Enumerable.Repeat(.01, 5).ToArray());
        Check((double)Read(rising, "TailReturnPct")! > 0, "全部盈利的尾部样本误报为亏损");
        fan.GetType().GetMethod("SetResult")!.Invoke(fan, [initial]);
        Check(Get<TextBlock>(panel, "_readout").Text!.Contains("第 20 日"), "压力模拟图末日标注未跟随样本");
    }
}
