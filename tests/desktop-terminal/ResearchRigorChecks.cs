using System.Text.Json;
using Avalonia.Controls;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Dialogs;
using PrismQuantDesktop.Services;
using PrismQuantDesktop.Views;
using PrismQuantDesktop.Views.Research;

internal static partial class TerminalCheck
{
    private static void CheckRigor(Window shell, ResearchView view, Offline offline)
    {
        var panel = Get<AlphaForgeRigorPanel>(view, "_rigorPanel");
        var input = Get<TextBox>(panel, "_formulaBox");
        var grid = Get<SkiaMarketGrid>(panel, "_arenaGrid");
        var host = Get<WorkstationHost>(view, "_host");
        string Label(string id) => Get<TextBlock>(panel, id).Text ?? "";
        Task Run(string method) => (Task)Call(panel, method)!;
        PrismDialog? Dialog() => shell.OwnedWindows.OfType<PrismDialog>().FirstOrDefault();
        string source = "deterministic_benchmark";
        bool timing = true, empty = true, conflict = false, unsafeMode = false;
        int step = 6;
        int writes = 0;
        string Overview() => JsonSerializer.Serialize(new
        {
            ok = true, paper_only = true, live_unlock_allowed = unsafeMode,
            stage6_gates = new { cpcv_pbo_max = .25, dsr_min_prob = .95, arena_max_slots = 3, arena_min_lw_z = 1.65 },
            evolution = new { effective_trials = 3.5, total_cycles = 2 },
            graveyard = new { count = 0, total_blocked_hits = 0, entries = Array.Empty<object>() },
            arena = new
            {
                ok = true, global_step_id = step, live_execution_enabled = false, benchmark = new { },
                leaderboard = new object[]
                {
                    new { slot_id = "slot_1", fingerprint = "q1", label_cn = "待核候选", step_count = 3,
                        z_score = 1.78, ledoit_wolf = new { ok = true }, eligible_for_live_candidate = true, live_execution_enabled = false },
                    new { slot_id = "slot_2", fingerprint = "q2", label_cn = "新候选", step_count = 0, equity_usd = 0.0,
                        z_score = 0.0, ledoit_wolf = new { ok = false }, eligible_for_live_candidate = false, live_execution_enabled = false },
                },
            },
        });
        try
        {
            offline.ChannelResponse = uri => Task.FromResult(!empty && uri.AbsolutePath.EndsWith("rigor/overview") ? Overview() : "{}");
            offline.ActionResponse = (path, body) =>
            {
                string formula = body.GetStr("formula");
                if (path.Contains("/arena/")) writes++;
                object result = path.EndsWith("verify-formula") ? new
                {
                    ok = true, formula = conflict ? "another" : formula, market = body.GetStr("market"), interval = body.GetStr("interval"),
                    data_source = source, bars_evaluated = 160, verdict = "PASS", graveyard_hit = false,
                    diagnostic_only = true, live_unlock_allowed = false, horizon = 1, timing_verified = timing, periods_per_year = 1638,
                    symbols = new[] { "SPY", "AAPL", "MSFT", "NVDA" }, prefix_invariance = new { passed = true, max_abs_diff = 0 },
                    anti_degeneracy = new { passed = true }, orthogonality = new { gross_ic_mean = 0, gross_hac_t = 2.25 },
                } : path.EndsWith("autopsy") ? new
                {
                    ok = true, data_source = source, is_bars_slice = 112,
                    diagnostic_only = true, live_unlock_allowed = false, horizon = 1, timing_verified = timing, periods_per_year = 1638,
                    report = new { formula, cause = "FRICTION_KILLED", net_sharpe_is = -1.23, valid_ic_bars = 100 },
                } : new { ok = false, code = "DUPLICATE_BAR_TIMESTAMP" };
                return new() { Content = new StringContent(JsonSerializer.Serialize(result)) };
            };
            view.OpenSubTab("rigor");
            Pump(130);
            Finish(panel.RefreshAsync(true));
            Check(Label("_kArenaSlots") == "--" && Label("_kPboGate") == "--", "稳健性数据缺失时仍展示固定阈值或槽数");
            empty = false;
            Finish(panel.RefreshAsync(true));
            Pump(65);
            var one = grid.RowCount == 2 ? Cells(grid, 0) : [];
            var two = grid.RowCount == 2 ? Cells(grid, 1) : [];
            Check(one.Contains("1.78") && one.Contains("可复核") && !one.Any(v => v.Contains("10,000")),
                "模拟候选漏读实际检验值或补造了初始净值");
            Check(two.Length == 8 && two[3].EndsWith("0.00") && two[5] == "—", "零净值与统计样本不足未区分");
            Finish(Run("RunVerifyFormulaAsync"));
            Check(Label("_verifyDetailTxt").Contains("合成") && !Label("_verifyDetailTxt").Contains("绝对通过"), "合成样本被当成真实验证");
            var rejected = Run("RunEnrollArenaAsync");
            Pump(60);
            Dialog()?.Close();
            Finish(rejected);
            Check(writes == 0, "合成检验结果直接写入模拟比较");
            source = "warehouse_duckdb";
            Finish(Run("RunAutopsyAsync"));
            Check(Label("_autopsyDetailTxt").Contains("-1.23"), "未读取服务端样本内净夏普");
            input.Text = "cs_rank(-ret_1)";
            Check(!Label("_autopsyDetailTxt").Contains("-1.23") && !Label("_verifyDetailTxt").Contains("160"), "公式变化后仍沿用旧诊断和样本");
            Finish(Run("RunVerifyFormulaAsync"));
            var enroll = Get<Button>(panel, "_enroll");
            Check(!enroll.IsEnabled && Label("_verifyDetailTxt").Contains("截面算子"), "截面算子可被当作单标的公式写入");
            input.Text = "ret_5";
            conflict = true;
            Finish(Run("RunVerifyFormulaAsync"));
            Check(!enroll.IsEnabled && Label("_verifyDetailTxt").Contains("不符"), "返回其它公式的结果被用于当前候选");
            conflict = false;
            timing = false;
            Finish(Run("RunVerifyFormulaAsync"));
            Check(!enroll.IsEnabled && Label("_verdictTxt").Contains("仅供诊断") && Label("_verifyDetailTxt").Contains("1638"),
                "未核实可见时间的仓库检验被当成可用或遗漏年化口径");
            timing = true;
            Finish(Run("RunVerifyFormulaAsync"));
            Check(Label("_verifyDetailTxt").Contains("0.0000"), "检验结果中的零信息系数丢失");
            var pending = Run("RunEnrollArenaAsync");
            Pump(100);
            Check(writes == 0 && Dialog() != null, "加入模拟比较未先确认单标的与满额替换");
            input.Text = "ret_1";
            if (Dialog() is { } confirm) Call(confirm, "TryConfirm");
            Finish(pending);
            Check(writes == 0, "编辑公式后旧确认仍然写入候选");
            var old = Run("RunStepArenaAsync");
            Pump(100);
            step++;
            if (Dialog() is { } next) Call(next, "TryConfirm");
            Finish(old);
            Check(writes == 0, "模拟进度改变后仍使用旧确认推进");
            unsafeMode = true;
            Finish(panel.RefreshAsync(true));
            Check(!Get<Button>(panel, "_step").IsEnabled, "未核实纯模拟边界仍能计步");
            unsafeMode = false;
            Finish(panel.RefreshAsync(true));
            var valid = Run("RunStepArenaAsync");
            Pump(100);
            if (Dialog() is { } current) Call(current, "TryConfirm");
            Finish(valid);
            Check(writes == 1, "有效模拟计步未提交一次或失败后自动重试");
            host.TogglePrivacyMask();
            Pump(70);
            Check(grid.RowCount == 0 || !Cells(grid, 0).Contains("待核候选"), "隐匿模式仍显示候选配方");
            host.TogglePrivacyMask();
            empty = true;
            Finish(panel.RefreshAsync(true));
            Pump(60);
            Check(grid.RowCount == 0, "数据源失效后仍显示旧候选");
        }
        finally
        {
            Dialog()?.Close();
            if (host.PrivacyMasked) host.TogglePrivacyMask();
            view.OpenSubTab("backtest");
            offline.ChannelResponse = null;
            offline.ActionResponse = null;
            Pump(80);
        }
    }
}
