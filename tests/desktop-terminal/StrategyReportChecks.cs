using System.Text.Json;
using Avalonia.Controls;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Services;
using PrismQuantDesktop.Views;

internal static partial class TerminalCheck
{
    private static void CheckStrategyReport(ResearchView view, Offline offline)
    {
        var trade = Get<ComboBox>(view, "_cmbCtaRebal");
        var trend = Get<ComboBox>(view, "_cmbCtaTrend");
        var chart = Get<LineChartControl>(view, "_ctaChart");
        var requests = new List<JsonElement>();
        string Tag(ComboBox input) => UiFactory.GetComboTag(input);
        JsonElement? Display() => Get<JsonElement?>(view, "_lastCtaData");
        Task Run() => (Task)Call(view, "RunCtaAsync", true)!;
        var late = new TaskCompletionSource<string>(TaskCreationOptions.RunContinuationsAsynchronously);
        string Result(JsonElement body, string? other = null, string? method = null, bool incomplete = false) =>
            JsonSerializer.Serialize(new
            {
                ok = true, market = other ?? body.GetStr("market"), interval = body.GetStr("interval"),
                paper_kernels = new { rebalance_mode = method ?? body.GetStr("rebalance_mode"),
                    trend_response_mode = body.GetStr("trend_response_mode"), rebalance_bars = body.GetDouble("rebalance_bars") },
                stage_b_hifi_full = new { total_return_pct = 1, sharpe = 1.4 },
                stage_b_oos_20 = new { total_return_pct = 0.0 }, oos_audit = new { passed_oos_gate = false },
                curves = new[] { new { t = 1700000000, hifi_eq = (double?)1.0, is_oos = false },
                    new { t = 1700086400, hifi_eq = incomplete ? null : (double?)1.01, is_oos = true } },
            });
        try
        {
            Check(Tag(trade) == "gp_dynamic" && Tag(trend) == "man_ahl_bell" && trade.Items.Count == 2 && trend.Items.Count == 2,
                "策略页使用引擎无法识别的调仓或趋势算法");
            offline.ResearchResponse = body =>
            {
                requests.Add(body);
                return requests.Count == 1 ? late.Task : Task.FromResult(Result(body));
            };
            var old = Run();
            Pump(70);
            trade.SelectedIndex = 1;
            trend.SelectedIndex = 1;
            Finish(Run());
            Check(requests.Count >= 2 && requests[^1].GetStr("rebalance_mode") == "qp_static" &&
                requests[^1].GetStr("trend_response_mode") == "tanh" && requests[^1].GetDouble("rebalance_bars") == 6,
                "调仓算法、响应函数或调仓间隔没有传入引擎");
            late.TrySetResult(requests.Count == 0 ? "{}" : Result(requests[0]));
            Finish(old);
            Check(Display()?.GetObj("paper_kernels").GetStr("rebalance_mode") == "qp_static", "迟到的旧参数覆盖策略回测");
            Check(Get<List<ChartSeries>>(chart, "_series").Count == 1, "两条缺失的净值线被假设为一或复制其他净值");
            Check(Get<TextBlock>(view, "_ctaRet").Text?.Contains("0.00%") == true, "有效零收益被当作缺失或取了全区间值");
            trend.SelectedIndex = 0;
            Check(Display() == null && Get<List<ChartSeries>>(chart, "_series").Count == 0, "调整响应函数仍显示旧策略结果");
            offline.ResearchResponse = b => Task.FromResult(Result(b, other: "wrong"));
            Finish(Run());
            Check(Display() == null, "跨市场回测数据串用");
            offline.ResearchResponse = b => Task.FromResult(Result(b, method: "gp_dynamic"));
            Finish(Run());
            Check(Display() == null, "实际算法与选择不符仍显示回测结果");
            offline.ResearchResponse = b => Task.FromResult(Result(b, incomplete: true));
            Finish(Run());
            Check(Get<List<ChartSeries>>(chart, "_series").Count == 0, "不完整的净值点被补成完整曲线");
            string Key(double entry) => BackgroundWarmupService.ResearchSimKey("tradfi", "NVDA", "1d", 3000, "close", entry, .2, 10, "", "");
            Check(Key(.55011) != Key(.55012), "不同阈值因三位取整而复用回测结果");
            offline.ResearchResponse = b => Task.FromResult(Result(b).Replace("\"rebalance_bars\":6", "\"rebalance_bars\":1"));
            Finish(Run());
            Check(Display() == null, "引擎使用其他调仓间隔仍显示结果");
            offline.ResearchResponse = b => Task.FromResult(Result(b, other: b.GetStr("market") == "tradfi_50" ? "tradfi" : b.GetStr("market")));
            Finish(Run());
            Check(Display() != null, "美股宽基池收到正确资产类别后被误拒绝");
            int reviews = 0;
            string origin = UiFactory.GetComboTag(Get<ComboBox>(view, "_cmbMarket"));
            string path = "";
            JsonElement spec = default;
            bool fake = false, mismatch = false;
            offline.ActionResponse = (p, b) =>
            {
                reviews++;
                path = p;
                spec = b;
                string from = origin == "crypto" ? "crypto" : "tradfi", to = from == "crypto" ? "tradfi" : "crypto";
                string interval = b.GetStr("interval");
                object Detail(string market, bool synthetic) => new { market, interval, source = "历史样例", is_synthetic_fallback = synthetic };
                return new() { Content = new StringContent(JsonSerializer.Serialize(new
                {
                    ok = true, source_market = from, target_market = mismatch ? from : to, interval,
                    source_data_meta = Detail(from, false), target_data_meta = Detail(to, fake),
                    source_metrics = new { full_sharpe = 0.45, full_return_pct = 2.23, oos_sharpe = 0.22 },
                    target_metrics = new { full_sharpe = -0.5, full_return_pct = -3.61, oos_sharpe = -0.1 },
                    frozen_params = b.GetObj("recipe"), cross_market_passed = false,
                })) };
            };
            Task Review() => (Task)Call(view, "ReviewCtaAsync", true)!;
            string Report() => Get<TextBlock>(view, "_ctaNote").Text ?? "";
            Finish(Review());
            var recipe = spec.GetObj("recipe");
            Check(reviews == 1 && path == "/api/research/cta/cross-market" && spec.GetStr("source_market") == origin &&
                spec.GetStr("target_market") == (origin == "crypto" ? "tradfi" : "crypto") && recipe.GetStr("rebalance_mode") == "qp_static" &&
                recipe.GetStr("trend_response_mode") == "man_ahl_bell" && recipe.GetDouble("rebalance_bars") == 6 &&
                recipe.GetDouble("target_vol_ann") == .22 && recipe.GetDouble("no_trade_band") == 0 && !recipe.GetBool(true, "mtf_trend_filter"),
                "跨市场检验用了错误路径、样本或另一套算法参数");
            Check(Report().Contains("2.23%") && Report().Contains("-3.61%") && Report().Contains("未通过"), "未并列呈现两侧对照及结论");
            mismatch = true;
            Finish(Review());
            Check(!Report().Contains("-3.61%"), "两边同一市场仍显示跨市场结论");
            mismatch = false;
            fake = true;
            Finish(Review());
            Check(!Report().Contains("-3.61%") && Report().Contains("合成"), "用合成的对侧样本判定表现");
            offline.ActionResponse = (p, body) =>
            {
                spec = body.Clone();
                return new() { Content = new StringContent("""{"ok":true,"mode":"rule_fallback","report":{"headline":"已核对收益","edge_diagnosis":"内置规则示例"},"llm_fallback_reason":"原始诊断详情"}""") };
            };
            Finish((Task)Call(view, "ReviewCtaAsync", false)!);
            Check(spec.GetObj("cta_summary").GetObj("stage_b_oos_20").GetDouble("total_return_pct") == 0 &&
                !spec.GetObj("cta_summary").TryProp("curves", out _) && Report().Contains("规则复核") && Report().Contains("已核对收益")
                && !Report().Contains("原始诊断详情"), "复核丢失真实样本外统计、发送完整曲线或错把回退规则当成模型输出");
            offline.ActionResponse = null;
            offline.ResearchResponse = b => Task.FromResult(Result(b).Replace("\"ok\":true",
                "\"ok\":true,\"data_meta\":{\"is_synthetic_fallback\":true}"));
            Finish(Run());
            Check(!Get<Button>(view, "_reviewCta").IsEnabled && !Get<Button>(view, "_compareCta").IsEnabled &&
                Get<TextBlock>(view, "_ctaStatus").Text!.Contains("合成"), "合成样本可发送至模型或混入跨市场结论");
        }
        finally
        {
            offline.ActionResponse = null;
            offline.ResearchResponse = null;
            late.TrySetResult("{}");
            trade.SelectedIndex = trend.SelectedIndex = 0;
        }
    }
}
