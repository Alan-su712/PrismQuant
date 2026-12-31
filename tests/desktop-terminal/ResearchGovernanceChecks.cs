using System.Text.Json;
using Avalonia.Controls;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Dialogs;
using PrismQuantDesktop.Services;
using PrismQuantDesktop.Views;
using PrismQuantDesktop.Views.Research;

internal static partial class TerminalCheck
{
    private static void CheckGovernance(Window window, ResearchView view, Offline offline)
    {
        var host = Get<WorkstationHost>(view, "_host");
        string previous = host.ActiveCryptoVenue;
        var panel = Get<InstitutionalResearchPanel>(view, "_instPanel");
        var amount = Get<TextBox>(panel, "_txtTcaNotional");
        var costs = Get<SkiaMarketGrid>(panel, "_gridTcaAlgos");
        var drift = Get<SkiaMarketGrid>(panel, "_gridDrift");
        var heat = Get<SkiaMatrixHeatmap>(panel, "_podCorrHeatmap");
        var empty = JsonSerializer.SerializeToElement(new { });
        string Label(string id) => Get<TextBlock>(panel, id).Text ?? "";
        string lastPath = "";
        bool conflict = false;
        object? written = null;
        void Open(string key) { Call(panel, "SwitchSubTab", key); Pump(75); Finish(panel.RefreshAsync(true)); }
        string Costs(double size) => JsonSerializer.Serialize(new
        {
            ok = true, order_notional_usd = size, paper_only = true, shadow_only = true, live_unlock_allowed = false,
            best_algo = "UNIFORM_TWAP", adaptive_vs_twap_saved_bps = 0.0,
            algorithms = new { UNIFORM_TWAP = new { total_is_bps = 0, explicit_fee_bps = 0 } },
        });
        try
        {
            host.ActiveCryptoVenue = "okx";
            offline.ChannelResponse = uri =>
            {
                if (uri.AbsolutePath.EndsWith("/dual"))
                {
                    lastPath = uri.Query;
                    return Task.FromResult(JsonSerializer.Serialize(new
                    {
                        ok = true, venue = conflict ? "binance" : "okx", overall_status = "ALIGNED", paper_only = true,
                        live_unlock_allowed = false, tradfi = new { mode = "live", equity_usd = 321456, ledger_source = "none" },
                        crypto = new { venue = "okx", state_exists = true, execution_mode = "paper", status = "WATCH", current_drawdown_pct = 0, max_drawdown_pct = 2 },
                    }));
                }
                return Task.FromResult(uri.AbsolutePath.EndsWith("/execution-alpha") ? Costs(conflict ? 2700 : 2500.75) : "{}");
            };
            offline.ActionResponse = (_, body) =>
            {
                written = body.Clone();
                return new() { Content = new StringContent(Costs(2500.75)) };
            };
            Call(panel, "RenderMultiPod", empty);
            Check(Label("_mpPodsVal") == "--" && Label("_mpLockVal") == "--", "无组合结果仍显示固定观察期或虚构策略数量");
            var sample = JsonSerializer.SerializeToElement(new
            {
                ok = true, paper_only = true, live_unlock_allowed = false, max_corr_threshold = .54, n_trials_audit = 7,
                selected_pod_ids = new[] { "A", "B" }, required_paper_days = 65, current_causal_pod_weights = new { A = .4, B = .6 },
                pod_details = new[] { new { hypothesis_id = "A", oos_sharpe = 0.0 }, new { hypothesis_id = "B", oos_sharpe = .91 } },
                pod_correlation_matrix = new { A = new { A = 1.0, B = .2 }, B = new { A = .2, B = 1.0 } },
            });
            Call(panel, "RenderMultiPod", sample);
            Check(Get<string[]>(heat, "_rowLabels").Length == 2 && Label("_mpLockVal").Contains("65"),
                "未按实际策略编号映射相关矩阵和模拟观察期");
            Call(panel, "RenderMultiPod", empty);
            Check(Get<string[]>(heat, "_rowLabels").Length == 0, "组合清空后还有旧相关矩阵");
            Call(panel, "RenderTcaPayload", empty);
            Check(Label("_tcaBestVal") == "--" && Label("_tcaMakerVal") == "--", "无数据时虚构最优执行算法或成交占比");
            Call(panel, "RenderHypotheses", empty);
            Check(Label("_hypOpraVal") == "--", "期权样本缺失时自行填入目标天数");
            Call(panel, "SwitchSubTab", "tca");
            view.OpenSubTab("institutional");
            Pump(140);
            amount.Text = "2500.75";
            Finish(panel.RefreshAsync(true));
            Check(costs.RowCount == 1 && Cells(costs, 0).Contains("—") && Label("_tcaIsVal").Contains("0.00"),
                "执行成本分解没有区分零成本与未知成本");
            conflict = true;
            Finish(panel.RefreshAsync(true));
            Check(costs.RowCount == 0, "执行报告沿用了其它名义金额的结果");
            conflict = false;
            amount.Text = "-1";
            Finish((Task)Call(panel, "SimulateTcaAsync")!);
            Check(written == null, "非法名义金额被静默替换为默认订单");
            amount.Text = "2500.75";
            Finish((Task)Call(panel, "SimulateTcaAsync")!);
            Check(written is JsonElement b && b.GetDouble("order_notional_usd") == 2500.75 && b.GetStr("symbol").Length > 0
                && b.GetStr("market").Length > 0 && b.GetStr("interval").Length > 0 && costs.RowCount == 0,
                "单标的执行模拟未明确标的和周期或接收无关报告");
            Open("drift_alt");
            Check(lastPath.Contains("venue=okx") && drift.RowCount > 0 && Enumerable.Range(0, drift.RowCount)
                .All(i => !string.Join("", Cells(drift, i)).Contains("321,456")), "模拟偏差未匹配当前账户或混入实盘金额");
            conflict = true;
            Finish(panel.RefreshAsync(true));
            Check(drift.RowCount == 0 && Label("_driftStatusVal") == "--", "切换渠道后同屏混显其它账户的偏差数据");
            host.ActiveCryptoVenue = "bitget";
            lastPath = "";
            Finish(panel.RefreshAsync(true));
            Check(drift.RowCount == 0 && lastPath == "", "不支持的账户偏差查询退回其他渠道");
            Open("hypotheses");
            var grid = Get<SkiaMarketGrid>(panel, "_gridHyps");
            var propose = Get<Button>(panel, "_propose");
            var list = JsonSerializer.SerializeToElement(new { ok = true, hypotheses = new[]
            {
                new { hypothesis_id = "A", title_cn = "假设一", readiness = new { ready = true } },
                new { hypothesis_id = "B", title_cn = "假设二", readiness = new { ready = false } },
            } });
            Call(panel, "RenderHypotheses", list);
            void Select(int index) { Set(grid, "_selectedIndex", index); Call(panel, "SelectHypothesis"); }
            Task Run(bool promote) => (Task)Call(panel, "RunSelectedHypothesisAsync", promote)!;
            PrismDialog? Dialog() => window.OwnedWindows.OfType<PrismDialog>().FirstOrDefault();
            int proposals = 0;
            bool passed = false;
            offline.ActionResponse = (path, body) =>
            {
                if (path.EndsWith("/promote"))
                {
                    proposals++;
                    Check(body.GetStr("hypothesis_id") == "A" && body.EnumerateObject().Count() == 1, "桌面把自报结论作为提案依据");
                    return new() { Content = new StringContent("""{"ok":true,"hypothesis_id":"B","status":"PENDING_PAPER_SOAK"}""") };
                }
                return new() { Content = new StringContent(JsonSerializer.Serialize(new { ok = true,
                    results = new[] { new { hypothesis_id = "A", verdict = "SURVIVED", metrics = new { oos_sharpe = 0.0 },
                        kill_checks = new[] { new { passed } }, failed_checks = Array.Empty<string>() } } })) };
            };
            Select(0);
            Finish(Run(false));
            Check(!propose.IsEnabled && Label("_hypGuardVal") != "通过", "仅凭返回结论，跳过实际检验项");
            passed = true;
            Finish(Run(false));
            Check(propose.IsEnabled && Label("_hypDetail").Contains("0.00"), "合格样本的零夏普未展示或无法创建提案");
            var old = Run(true);
            Pump(110);
            Check(Dialog() != null && proposals == 0, "写入模拟提案前没有确认");
            Select(1);
            if (Dialog() is { } pending) Call(pending, "TryConfirm");
            Finish(old);
            Check(proposals == 0 && !propose.IsEnabled, "切换假设后仍写入旧提案");
            Select(0);
            Finish(Run(false));
            var submit = Run(true);
            Pump(110);
            if (Dialog() is { } confirm) Call(confirm, "TryConfirm");
            Finish(submit);
            Check(proposals == 1 && Label("_hypGuardVal") == "待核实", "错编号提案回执误报成功或重复提交");
        }
        finally
        {
            foreach (var dialog in window.OwnedWindows.OfType<PrismDialog>().ToArray()) dialog.Close();
            view.OpenSubTab("backtest");
            host.ActiveCryptoVenue = previous;
            offline.ActionResponse = null;
            offline.ChannelResponse = null;
            Pump(80);
        }
    }
}
