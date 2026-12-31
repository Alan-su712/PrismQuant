using PrismQuantDesktop.Controls;

internal static partial class TerminalCheck
{
    private static void CheckLiveCandles()
    {
        const long start = 1704067200;
        var chart = new KlineChartControl { IntervalLabel = "1m" };
        var initial = new CandleBar(start, 675, 680, 674, 679.74, 42);
        List<CandleBar> Bars() => Get<List<CandleBar>>(chart, "_bars");
        chart.SetCandles([initial]);
        chart.ApplyLivePrice(675.37, 60, true, start + 42);
        chart.ApplyLivePrice(679.73, 60, true, start + 41);
        Check(Bars()[^1].Close == 675.37, "同一分钟的迟到报价把收盘价打回旧值");

        chart.SetCandles([initial]);
        chart.ApplyLivePrice(initial.Close, 60, true, start + 40);
        chart.MergeSyncedCandles([initial with { Close = 675, Volume = 55 }]);
        Check(Bars()[^1] == initial with { Volume = 55 }, "同价实时成交未能阻止历史校准回跳");
        chart.ApplyLivePrice(672, 60, false, start + 60);
        Check(Bars().Count == 1 && Bars()[^1].Close == initial.Close, "禁止开新柱时篡改了已收盘的上一根");
        var previousFrame = Bars();
        chart.ApplyLivePrice(675.37, 60, true, start + 3 * 86400 + 26);
        Check(previousFrame.Count == 1, "新开柱改变了上一绘制批次的柱数，导致指标数组越界");
        chart.MergeSyncedCandles([initial]);
        Check(Bars().Count == 2 && Bars()[^1] == new CandleBar(start + 3 * 86400, 675.37, 675.37, 675.37, 675.37, 0),
            "跨休市新报价未独立开柱或被旧历史覆盖");

        chart.IntervalLabel = "1h";
        chart.SetCandles([initial with { Ts = start + 1800 }]);
        chart.ApplyLivePrice(670, 3600, true, start + 5401);
        Check(Bars().Count == 2 && Bars()[^1].Ts == start + 5400, "半点开盘的小时柱未按原序列对齐");
        chart.SetCandles([initial]);
        chart.ApplyLivePrice(672, 3600, true, start + 1);
        Check(Bars().Count == 1 && Bars()[0].Close == 672, "切换序列后仍按上个标的的报价时间过滤");
    }
}
