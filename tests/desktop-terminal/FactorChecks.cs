using System.Text.Json;
using Avalonia.Controls;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Services;
using PrismQuantDesktop.Views;

internal static partial class TerminalCheck
{
    private static void CheckFactorReport(ResearchView view, Offline offline)
    {
        var formula = Get<TextBox>(view, "_txtFacFormula");
        var initial = formula.Text;
        var symbol = Get<ComboBox>(view, "_cmbSym");
        var selected = symbol.SelectedIndex;
        var late = new TaskCompletionSource<string>(TaskCreationOptions.RunContinuationsAsynchronously);
        JsonElement request = default;
        Task Evaluate() => (Task)Call(view, "EvaluateFactorAsync", true)!;
        string? Value(string field) => Get<TextBlock>(view, field).Text;
        bool Cleared() => Get<JsonElement?>(view, "_lastFacEval") == null && Value("_facCompassScore") == "--";
        string Result(JsonElement body, double score, string? other = null, int forward = 4, bool synthetic = false) =>
            JsonSerializer.Serialize(new
            {
                ok = true, formula = body.GetStr("formula"), forward_horizon = forward, sample_count = 424,
                direction = "negative", direction_scope = "full_sample_diagnostic",
                metrics = new { ic = .03, rank_ic = .12, rank_icir = -.09, neff_samples = 197.7,
                    neff_t_stat = 2.49, q5_q1_hit_spread_pct = 16.6, raw_top_bottom_spread_bps = -141.22, top_bottom_spread_bps = 141.22 },
                compass = new { score, verdict = "weak" },
                data_meta = new { market = body.GetStr("market"), symbol = other ?? body.GetStr("symbol"),
                    interval = body.GetStr("interval"), is_synthetic_fallback = synthetic, source = "local" },
            });
        try
        {
            formula.Text = "ts_ret(close, 12)";
            offline.ResearchResponse = spec => { request = spec; return late.Task; };
            var first = Evaluate();
            Pump(60);
            Check(request.GetDouble("forward_horizon") == 4, "因子评测未显式绑定四期前瞻窗口");
            formula.Text = "ts_ret(close, 24)";
            offline.ResearchResponse = spec => Task.FromResult(Result(spec, 78.4));
            Finish(Evaluate());
            late.TrySetResult(Result(request, 33.3));
            Finish(first);
            Check(Value("_facCompassScore") == "78.4", "旧因子结果覆盖了已经切换的公式");
            Check(Value("_facM_Icir") == "-0.090" && Value("_facM_Neff")?.Contains("197.7") == true
                && Value("_facM_HitSpread")?.Contains("16.6") == true && Value("_facM_LsBps")?.Contains("141.22") == true,
                "因子分层收益、上涨率差或自相关修正结果使用了错误字段");
            Check(Value("_facM_LsBps") == "-141.22" && Value("_facM_HitSpread")?.Contains("回顾") == true
                && Value("_facM_HitSpread")?.Contains("141.22") == true, "回顾选向后的价差被当作原始高减低");
            formula.Text = "ts_ret(close, 36)";
            Check(Cleared(), "编辑公式后仍展示旧评分");
            Finish((Task)Call(view, "SaveFactorAsync")!);
            var saved = offline.ResearchWrites.LastOrDefault(w => w.Path == "/api/research/factor/save").Body;
            Check(saved.GetStr("formula") == formula.Text && !saved.TryProp("metrics", out _) &&
                !saved.TryProp("compass_score", out _), "新公式入库时挪用了上一个因子的成绩");
            offline.ResearchResponse = spec => Task.FromResult(Result(spec, 89, "WRONG"));
            Finish(Evaluate());
            Check(Cleared(), "因子评测接受了其他标的的结果");
            offline.ResearchResponse = spec => Task.FromResult(Result(spec, 90, forward: 8));
            Finish(Evaluate());
            Check(Cleared(), "因子评测接受了八期结果作为四期记录");
            offline.ResearchResponse = spec => Task.FromResult(Result(spec, 56, synthetic: true));
            Finish(Evaluate());
            Check(Value("_txtFacDiag")?.Contains("合成") == true, "离线基准未注明合成样本");
            Finish((Task)Call(view, "SaveFactorAsync")!);
            Check(!offline.ResearchWrites.Last(w => w.Path == "/api/research/factor/save").Body.TryProp("metrics", out _),
                "离线合成评分写入了真实研究样本记录");
            offline.ResearchResponse = spec => Task.FromResult(Result(spec, 47.1));
            Finish(Evaluate());
            Finish((Task)Call(view, "SaveFactorAsync")!);
            saved = offline.ResearchWrites.Last(w => w.Path == "/api/research/factor/save").Body;
            Check(saved.GetDouble("compass_score") == 47.1 && saved.GetDouble("forward_horizon") == 4 &&
                saved.GetObj("metrics").GetDouble("rank_icir") == -.09, "保存有效评分时丢失了评测区间或真实指标");
            symbol.SelectedIndex = (selected + 1) % symbol.ItemCount;
            Check(Cleared(), "切换标的后仍展示旧因子评测");
            var library = Get<SkiaMarketGrid>(view, "_gridSavedFac");
            Set(library, "_selectedIndex", 0);
            int count = offline.ResearchWrites.Count;
            Finish((Task)Call(view, "DeleteSavedFactorAsync")!);
            Check(count == offline.ResearchWrites.Count, "对内置因子发送了删除请求");
        }
        finally
        {
            late.TrySetResult("{}");
            offline.ResearchResponse = null;
            formula.Text = initial;
            symbol.SelectedIndex = selected;
        }
    }
}
