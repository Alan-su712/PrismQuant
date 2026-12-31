using System.Text.Json;
using Avalonia.Controls;
using Avalonia.VisualTree;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Dialogs;
using PrismQuantDesktop.Services;
using PrismQuantDesktop.Views;

internal static partial class TerminalCheck
{
    private static void CheckResearchActions(Window shell, ResearchView view, Offline offline)
    {
        PrismDialog? Dialog() => shell.OwnedWindows.OfType<PrismDialog>().FirstOrDefault();
        int Submitted(string action) => offline.ResearchWrites.Count(w => w.Path.EndsWith(action));
        Task Run(string method, params object[] args) => (Task)Call(view, method, args)!;
        var empty = JsonSerializer.SerializeToElement(new { });
        Call(view, "ApplyShadowStatusPayload", empty);
        Check(Get<TextBlock>(view, "_txtShadowEq").Text == "--" && Get<TextBlock>(view, "_txtShadowDecay").Text != "状态正常"
            && !Get<List<ChartSeries>>(Get<LineChartControl>(view, "_shadowEqChart"), "_series").Any(),
            "缺少影子账户时伪造起始净值、收益线或正常状态");
        Call(view, "ApplyDispatcherStatusPayload", empty);
        Check(Get<TextBlock>(view, "_txtCtaAudit").Text == "--" && !Get<Button>(view, "_btnDispAuto").IsEnabled,
            "缺少调度信息时仍显示零收益或允许切换自动运行");
        view.OpenSubTab("backtest");
        Pump(170);
        var threshold = Get<TextBox>(view, "_txtSimEntry");
        int simulations = Submitted("simulate");
        threshold.Text = "abc";
        Finish(Run("RunQuickSimAsync", true));
        Check(Submitted("simulate") == simulations, "非法回测参数被静默替换成默认值");
        threshold.Text = "0.85";
        Pump(100);
        int deployments = Submitted("deploy-factor");
        var deployment = Run("DeployShadowAsync");
        Pump(90);
        var confirm = Dialog();
        Check(confirm != null && confirm.GetVisualDescendants().OfType<TextBlock>()
            .Any(t => t.Text?.Contains("重置") == true && t.Text.Contains("0.85")), "部署未明确说明参数和影子账本重置影响");
        threshold.Text = "1.25";
        if (confirm != null) Call(confirm, "TryConfirm");
        Finish(deployment);
        Check(Submitted("deploy-factor") == deployments, "修改参数后旧的部署确认仍然生效");

        view.OpenSubTab("ai");
        Pump(160);
        void Candidates(string id) => Call(view, "ApplyShadowCandsPayload", JsonSerializer.SerializeToElement(new
        {
            candidates = new[] { new { candidate_id = id, status = "pending_human_approval", label_cn = "离线核对" } }
        }));
        var grid = Get<SkiaMarketGrid>(view, "_gridShadowCands");
        void Select()
        {
            Set(grid, "_selectedIndex", 0);
            Set(view, "_selectedShadowCand", grid.SelectedItem!);
        }
        Candidates("case-1");
        Check(Get<object?>(view, "_selectedShadowCand") == null, "候选队列擅自选中了第一项");
        Select();
        int decisions = Submitted("decide-candidate");
        var first = Run("DecideSelectedShadowCandidateAsync", "approve");
        Pump(80);
        var ask = Dialog();
        Check(ask != null && Submitted("decide-candidate") == decisions, "未确认就提交候选审批");
        Candidates("case-2");
        if (ask != null) Call(ask, "TryConfirm");
        Finish(first);
        Check(Submitted("decide-candidate") == decisions, "切换候选后旧审批仍在提交");
        if (ask != null)
        {
            Select();
            var second = Run("DecideSelectedShadowCandidateAsync", "approve");
            var repeat = Run("DecideSelectedShadowCandidateAsync", "approve");
            Pump(90);
            var dialogs = shell.OwnedWindows.OfType<PrismDialog>().ToList();
            Check(dialogs.Count == 1, "重复点击产生多个候选确认");
            foreach (var dialog in dialogs) Call(dialog, "TryConfirm");
            Finish(Task.WhenAll(second, repeat));
            var sent = offline.ResearchWrites.LastOrDefault(w => w.Path.EndsWith("decide-candidate")).Body;
            Check(Submitted("decide-candidate") == decisions + 1 && sent.GetBool("confirm_approval")
                && sent.GetStr("candidate_id") == "case-2", "没有使用用户本次确认的候选编号或重复提交");
        }
    }
}
