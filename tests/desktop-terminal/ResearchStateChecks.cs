using System.Text.Json;
using Avalonia.Controls;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Services;
using PrismQuantDesktop.Views;

internal static partial class TerminalCheck
{
    private static void CheckResearchState(ResearchView view, Offline offline)
    {
        var symbols = Get<ComboBox>(view, "_cmbSym");
        var interval = Get<ComboBox>(view, "_cmbInterval");
        string Display(string field) => Get<TextBlock>(view, field).Text ?? "";
        Task Refresh() => view.RefreshAsync();
        var pending = new TaskCompletionSource<string>(TaskCreationOptions.RunContinuationsAsynchronously);
        string from = UiFactory.GetComboTag(symbols);
        int oldIndex = symbols.SelectedIndex;
        string fromInterval = UiFactory.GetComboTag(interval);
        int wanted = (oldIndex + 1) % symbols.Items.Count;
        bool wrong = false, simulate = false, wrongSymbol = false;
        int footRequests = 0, reviews = 0;
        JsonElement quote = default;
        bool mixed = false;
        bool? allowShort = null;
        string Sample(string symbol, string iv, string market, string state) => JsonSerializer.Serialize(new
        {
            ok = true, market, interval = iv, current_regime = state, current_prob = .45, causal_mode = true,
            data_meta = new { market, symbol, interval = iv, source = "样本库", is_synthetic_fallback = false },
            regime_stats = new[] { new { regime = state, label_cn = state, ann_ret_pct = 0.0, ann_vol_pct = 1.5 } },
            candles = new[] { new { t = 1700000000, c = 10.0 }, new { t = 1700086400, c = 11.0 } },
            chart_stride = 1, regimes = new[] { "trend_down", "trend_up" },
            transition_matrix = new { labels = new[] { "trend_up", "trend_down", "range", "high_vol" },
                matrix = Enumerable.Range(0, 4).Select(i => Enumerable.Range(0, 4).Select(j => i == j ? 1 : 0)) },
        });
        try
        {
            offline.ResearchResponse = b => b.GetStr("symbol") == from ? pending.Task :
                Task.FromResult(Sample(b.GetStr("symbol"), b.GetStr("interval"), b.GetStr("market"), "trend_up"));
            foreach (var (pool, domain) in new[] { ("tradfi_50", "tradfi"), ("crypto_broad", "crypto") })
            {
                var sample = JsonSerializer.SerializeToElement(new { ok = true, market = domain, current_regime = "range",
                    data_meta = new { market = pool, symbol = "TEST", interval = "1d" } });
                var match = typeof(ResearchView).GetMethod("SameSample", System.Reflection.BindingFlags.Static | System.Reflection.BindingFlags.NonPublic)!;
                bool Matches(string symbol, string market) => (bool)match.Invoke(null, [sample, market, symbol, "1d"])!;
                Check(Matches("TEST", pool) && !Matches("WRONG", pool) && !Matches("TEST", domain), "宽基池模型与样本身份校验");
            }
            view.OpenSubTab("status");
            Pump(125);
            symbols.SelectedIndex = wanted;
            Pump(180);
            pending.TrySetResult(Sample(from, fromInterval, UiFactory.GetComboTag(Get<ComboBox>(view, "_cmbMarket")), "trend_down"));
            Pump(200);
            Check(Display("_txtRegName").Contains("上升"), "旧标的的迟到状态覆盖新标的");
            offline.ResearchResponse = null;
            offline.ActionResponse = (path, body) =>
            {
                string symbol = body.GetStr("symbol"), iv = body.GetStr("interval"), market = body.GetStr("market");
                if (path.EndsWith("/regime")) return new() { Content = new StringContent(
                    Sample(wrong ? "wrong" : symbol, iv, market, "trend_up")) };
                object value = new { ok = false };
                if (path.EndsWith("/features")) value = new
                {
                    ok = true, data_meta = new { symbol, interval = wrong ? "wrong" : iv, market, source = "样本库" },
                    volume_profile = new { ok = true, vah_price = 132.4, poc_price = 124.5, val_price = 119.2,
                        bins = new[] { new { price_mid = 124.5, total_volume = 20, delta_notional = 0, is_poc = true } } },
                };
                if (path.EndsWith("/footprint"))
                {
                    footRequests++;
                    quote = body.Clone();
                    string venue = body.GetStr("venue");
                    value = new { ok = true, symbol, venue, product_type = "equity", data_kind = "minute_estimate",
                        source = mixed ? "binance_fapi_aggTrades" : $"{venue}_1m_bvc", is_real_ticks = false, tick_count = 300,
                        footprint_bars = new[] { new { c = 13, poc = 12, t_end = 1700000000 }, new { c = 15, poc = 14, t_end = 1700001234 } } };
                }
                if (path.EndsWith("/simulate"))
                {
                    allowShort = body.TryProp("allow_short", out var side) ? side.ValueKind == JsonValueKind.True : null;
                    value = new { ok = true, symbol, market, interval = iv, formula = body.GetStr("formula"),
                        data_meta = new { symbol = wrongSymbol ? "mismatch" : symbol, market, interval = iv,
                            source = simulate ? "offline_deterministic_benchmark" : "样本库", is_synthetic_fallback = simulate },
                        stage_b_simulation = new { metrics = new { total_return_pct = 2.12 } } };
                }
                if (path.EndsWith("/diagnose")) reviews++;
                return new() { Content = new StringContent(JsonSerializer.Serialize(value)) };
            };
            Finish(Refresh());
            Check(Display("_txtVpMeta").Contains("124.5") && Display("_txtVpMeta").Contains("119.2") &&
                Display("_txtVpMeta").Contains("132.4"), "成交峰和价值区没有取真实分价字段");
            Check(footRequests == 0, "没有打开短时成交就触发额外行情请求");
            var map = Get<SkiaMatrixHeatmap>(view, "_regMatrixHeatmap");
            Check(Get<double[,]>(map, "_values").Length == 16, "有效的四状态转移矩阵未显示");
            Call(view, "SelectStatePage", "flow");
            Pump(140);
            var flow = Get<LineChartControl>(view, "_fpChart");
            Check(footRequests == 1 && quote.GetStr("product_type") == "equity" && quote.GetStr("venue").Length != 0 &&
                Display("_txtFpMeta").Contains("分钟线估算") && Get<List<ChartSeries>>(flow, "_series").Count == 2,
                "短时成交未指定产品、渠道或将分钟线估算当成逐笔");
            mixed = true;
            Finish((Task)Call(view, "LoadFootprintAsync")!);
            Check(!Get<List<ChartSeries>>(flow, "_series").Any(), "来源与渠道相反时仍展示短时成交");
            mixed = false;
            Call(view, "SelectStatePage", "profile");
            var chart = Get<LineChartControl>(view, "_stateChart");
            object? Phases(int[] indices)
            {
                Call(view, "RenderRegime", JsonSerializer.SerializeToElement(new
                {
                    current_regime = "trend_down", current_prob = 1, chart_indices = indices, chart_stride = 2,
                    candles = new[] { new { c = 34, t = 1700000000 }, new { c = 35, t = 1700172800 }, new { c = 36, t = 1700259200 } },
                    regimes = new[] { "trend_up", "trend_up", "range", "trend_down" },
                }));
                var series = Get<List<ChartSeries>>(chart, "_series").Single();
                return typeof(ChartSeries).GetProperty("Phases", Private)!.GetValue(series);
            }
            var phases = (Array?)Phases([0, 2, 3]);
            Check(phases?.Length == 3 && phases.GetValue(2)?.ToString()?.Contains("下跌") == true, "补齐的末柱遗漏或沿用倒数第二根状态");
            Check(Phases([0, 1, 7]) == null && Phases([0, 2, 2]) == null, "越界或重复的原始下标参与着色");
            wrong = true;
            Finish(Refresh());
            Check(Display("_txtRegProb") == "--" && !Display("_txtVpMeta").Contains("124.5") &&
                Get<double[,]>(map, "_values").Length == 0, "市场或周期错配后仍保留状态、分价图或矩阵");
            var missing = JsonSerializer.SerializeToElement(new { current_regime = "range", current_prob = (double?)null });
            Call(view, "RenderRegime", missing);
            Check(Display("_txtRegProb") == "--" && Display("_kRegVol") == "--", "未提供的概率被改写为零或沿用上次的波动率");
            var partial = JsonSerializer.SerializeToElement(new { current_regime = "range", current_prob = 0,
                transition_matrix = new { matrix = new[] { new[] { 0.1, 0.2 } } } });
            Call(view, "RenderRegime", partial);
            Check(Display("_txtRegProb") == "0.0%" && Get<double[,]>(map, "_values").Length == 0, "真实零概率丢失或截断矩阵补零");
            wrong = false;
            view.OpenSubTab("backtest");
            Pump(100);
            simulate = true;
            Finish(Refresh());
            Check(Display("_simB").Contains("2.12") && Display("_txtSimDiag").Contains("合成"), "仿真没有显式区分合成样本");
            Check(allowShort == false, "影子盘默认只做多，回测却随服务端默认值做空");
            var side = Get<ComboBox>(view, "_simDirection");
            side.SelectedIndex = 1;
            Check(Display("_simB") == "--", "更改交易方向仍显示仅做多成绩");
            Finish(Refresh());
            Check(allowShort == true && Display("_simB").Contains("2.12"), "双向模拟错误复用了仅做多缓存或参数");
            side.SelectedIndex = 0;
            wrongSymbol = true;
            Finish(Refresh());
            Check(Display("_simB") == "--", "顶层标的正确但数据源标的错误，仿真仍显示");
            var stamp = DateTimeOffset.Parse("2026-08-07T20:00:00Z").ToUnixTimeSeconds();
            var date = typeof(ResearchView).GetMethod("FmtUnix", System.Reflection.BindingFlags.NonPublic | System.Reflection.BindingFlags.Static)!;
            Check((string?)date.Invoke(null, new object[] { (double)stamp, false }) == "08-07", "日线标签跨时区后偏移至下一日");
            Check(reviews == 0, "未请求复核就发送数据");
        }
        finally
        {
            pending.TrySetResult("{}");
            offline.ResearchResponse = null;
            offline.ActionResponse = null;
            symbols.SelectedIndex = oldIndex;
            Pump(120);
        }
    }
}
