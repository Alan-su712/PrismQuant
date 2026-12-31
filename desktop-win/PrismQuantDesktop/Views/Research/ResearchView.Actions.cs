using System.Globalization;
using System.Text.Json;
using PrismQuantDesktop.Dialogs;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Views;

public sealed partial class ResearchView
{
    private bool _deploying, _deciding;
    private int _simulationRevision;

    private sealed record Simulation(string Market, string Symbol, string Interval, int Limit, string Formula,
        double Entry, double Exit, double Drawdown, string Start, string End, bool AllowShort)
    {
        public string Key => BackgroundWarmupService.ResearchSimKey(Market, Symbol, Interval, Limit,
            Formula, Entry, Exit, Drawdown, Start, End, AllowShort);

        public bool Matches(JsonElement data)
        {
            var range = data.GetObj("data_meta").GetObj("applied_range");
            return SameSample(data, Market, Symbol, Interval) && data.GetStr("formula") == Formula
                && data.GetObj("stage_b_simulation").GetObj("metrics").ValueKind == JsonValueKind.Object
                && range.GetStr("requested_start") == Start && range.GetStr("requested_end") == End
                && (!data.TryProp("allow_short", out var side) || side.ValueKind == (AllowShort ? JsonValueKind.True : JsonValueKind.False));
        }
    }

    private Simulation? ReadSimulation(bool deploy)
    {
        static double? Parse(string? text) => double.TryParse(text, NumberStyles.Float, CultureInfo.InvariantCulture, out var number)
            && double.IsFinite(number) ? number : null;
        var entry = Parse(_txtSimEntry.Text);
        var exit = Parse(_txtSimExit.Text);
        var dd = Parse(_txtSimDd.Text);
        var formula = _txtSimFormula.Text?.Trim() ?? "";
        string start = _dpSimStart.IsoDateText, end = _dpSimEnd.IsoDateText;
        Simulation? Invalid(string reason)
        {
            _txtSimDiag.Text = reason;
            return null;
        }

        if (formula.Length == 0) return Invalid("请输入因子公式");
        if (entry is not (>= 0.15 and <= 3.5)) return Invalid("入场阈值应为 0.15 至 3.5");
        if (exit is null or < 0 || exit > entry * .9) return Invalid("出场阈值应在零与入场阈值的 90% 之间");
        if (dd is not (> 0 and <= 100)) return Invalid("请输入大于零且不超过 100 的回撤百分比");
        if (start.Length > 0 && end.Length > 0 && string.CompareOrdinal(start, end) > 0)
            return Invalid("回测开始日期不能晚于结束日期");
        bool allowShort = UiFactory.GetComboTag(_simDirection) == "both";
        if (deploy && allowShort) return Invalid("影子盘只支持做多，请先切换方向并核对参数");
        if (deploy)
        {
            if (formula.Length > 400) return Invalid("影子盘公式最多 400 个字符");
            if (dd is < 3 or > 50) return Invalid("影子盘的回撤阈值应在 3% 至 50% 之间");
            if (Math.Round(entry.Value, 3) != entry || Math.Round(exit.Value, 3) != exit || Math.Round(dd.Value, 2) != dd)
                return Invalid("部署时入场与出场阈值最多三位小数，回撤百分比最多两位小数");
        }
        return new(Market, Symbol, Interval, Limit, formula, entry.Value, exit.Value, dd.Value, start, end, allowShort);
    }

    private void ClearSimulation()
    {
        _simulationRevision++;
        _simA.Text = _simB.Text = _simSh.Text = _simCost.Text = _simDd.Text = _simGate.Text = _txtSimCurveMeta.Text = "--";
        _txtSimDiag.Text = "参数已更新，请运行回测";
        _simChart.SetData([]);
        _gridSimWf.Clear();
        _simRegimes.Clear();
        _gridSimFolds.Clear();
        _simWaterfallBars.SetItems([]);
        _simFoldHist.SetBars([], "%");
    }

    private async Task RunQuickSimAsync(bool force)
    {
        ClearSimulation();
        if (!ResearchCurrent || ReadSimulation(false) is not { } spec) return;
        int revision = _simulationRevision;
        if (!force && DesktopCacheService.TryGet(spec.Key, out var cached, out var saved, TimeSpan.FromMinutes(15))
            && saved <= DateTime.UtcNow && !Synthetic(cached) && spec.Matches(cached))
        {
            RenderQuickSim(cached);
            _txtSimDiag.Text = $"缓存 {saved.AtDisplayZone():MM-dd HH:mm}  ·  {_txtSimDiag.Text}";
            return;
        }
        _txtSimDiag.Text = "正在运行理论和仿真回测…";
        await WithLoaderAsync("执行两阶段回测…", async () =>
        {
            var result = await _host.Api.PostAsync("/api/research/simulate", new
            {
                market = spec.Market, symbol = spec.Symbol, interval = spec.Interval, limit = spec.Limit,
                formula = spec.Formula, entry_z = spec.Entry, exit_z = spec.Exit, max_dd_halt_pct = spec.Drawdown,
                start_date = spec.Start, end_date = spec.End, allow_short = spec.AllowShort,
            }, timeoutSec: 120);
            if (!ResearchCurrent || _simulationRevision != revision || spec != ReadSimulation(false)) return;
            if (!result.Ok || !spec.Matches(result.Data))
            {
                _txtSimDiag.Text = "未获取到与当前参数匹配的回测结果，请检查样本覆盖与公式";
                return;
            }
            if (!Synthetic(result.Data)) DesktopCacheService.SetForSession(spec.Key, result.Data, _researchSession);
            RenderQuickSim(result.Data);
        }, _simChart);
    }

    private async Task DeployShadowAsync()
    {
        if (!ResearchCurrent || _host.PrivacyMasked || _deploying || ReadSimulation(true) is not { } spec) return;
        int revision = _simulationRevision;
        _deploying = true;
        try
        {
            bool confirm = await PrismDialog.ShowConfirmAsync("替换影子盘策略",
                $"{spec.Symbol}  ·  {spec.Interval}  ·  仅模拟做多\n入场 {spec.Entry}  ·  出场 {spec.Exit}  ·  回撤上限 {spec.Drawdown}%\n{spec.Formula}\n\n"
                + "部署会替换当前配方并重置影子盘账本。历史回测的起止日期不适用于前向模拟。",
                PrismDialogTone.Warning, "重置并部署");
            if (!confirm || !ResearchCurrent || _host.PrivacyMasked) return;
            if (revision != _simulationRevision || _activeTab != "backtest" || spec != ReadSimulation(true))
            {
                _host.Notify("研究参数已更改，部署已取消", true);
                return;
            }
            var res = await _host.Api.PostAsync("/api/research/shadow/deploy-factor", new
            {
                market = spec.Market, symbol = spec.Symbol, interval = spec.Interval, formula = spec.Formula,
                entry_z = spec.Entry, exit_z = spec.Exit, max_dd_halt_pct = spec.Drawdown, reset_ledger = true,
            });
            if (!ResearchCurrent || _host.PrivacyMasked) return;
            var recipe = res.Data.GetObj("recipe");
            bool matches = res.Ok && res.Data.GetBool("ok") && res.Data.GetBool("active")
                && recipe.GetStr("symbol") == spec.Symbol && recipe.GetStr("interval") == spec.Interval
                && recipe.GetStr("market") == spec.Market && recipe.GetStr("formula") == spec.Formula
                && recipe.GetDouble("entry_z") == spec.Entry && recipe.GetDouble("exit_z") == spec.Exit
                && recipe.GetDouble("max_dd_halt_pct") == spec.Drawdown;
            _host.Notify(matches ? "影子盘已按确认的参数部署" : "未能核实部署回执，请先查看影子盘状态", !matches);
            if (matches) ApplyShadowStatusPayload(res.Data);
        }
        finally { _deploying = false; }
    }

    private async Task DecideSelectedShadowCandidateAsync(string decision)
    {
        if (!DispatcherCurrent || _dispatchWriting || _deciding || decision is not ("approve" or "reject")) return;
        if (_selectedShadowCand is not { } target || target.Id.Length == 0
            || (decision == "approve" ? target.Status != "待人工审批" : !target.CanReject)
            || !Equals(_gridShadowCands.SelectedItem, target))
        {
            _host.Notify("请在候选队列选择一条待审批记录", true);
            return;
        }
        _deciding = true;
        int epoch = _dispatchEpoch;
        UpdateDispatchActions();
        try
        {
            bool approve = decision == "approve";
            string action = approve ? "批准" : "驳回";
            if (approve && target.Package.Length > 0)
            {
                var check = await _host.Api.GetAsync("/api/research/shadow/live-candidates?verify=" +
                    Uri.EscapeDataString(target.Id), timeoutSec: 25);
                if (!DispatcherCurrent || epoch != _dispatchEpoch || _selectedShadowCand != target) return;
                if (!check.Ok || !MarketChannel.Confirmed(check.Data, "ok"))
                {
                    _host.Notify(LocaleService.Tr("请重新核验"), true);
                    return;
                }
                var current = check.Data.GetArr("live_candidates").FirstOrDefault(c =>
                    c.GetStr("candidate_id") == target.Id && c.GetStr("package_id") == target.Package);
                if (current.GetStr("status") != "pending_human_approval" || current.GetStr("review_block").Length > 0)
                {
                    ApplyShadowCandsPayload(check.Data);
                    _host.Notify(LocaleService.Tr(current.GetStr("review_block") == "GATE_NOT_PASSED" ? "影跑未达标" : "证据已变更"), true);
                    return;
                }
            }
            bool confirmed = await PrismDialog.ShowConfirmAsync($"{action}候选策略",
                $"{target.Name}\n编号 {target.Id}\n模拟前向收益 {target.Metric}\n\n此次操作仅更新审批记录，不会提交交易委托。",
                PrismDialogTone.Warning, $"确认{action}");
            if (!confirmed || !DispatcherCurrent || epoch != _dispatchEpoch) return;
            if (_activeTab != "ai" || _selectedShadowCand != target || !Equals(_gridShadowCands.SelectedItem, target))
            {
                _host.Notify("候选项或审核状态已变更，本次操作已取消", true);
                return;
            }
            var result = await _host.Api.PostAsync("/api/research/shadow/decide-candidate", new
            {
                candidate_id = target.Id, decision, confirm_approval = approve,
                note = $"桌面端人工审核{action}",
            });
            if (!DispatcherCurrent || epoch != _dispatchEpoch) return;
            var candidate = result.Data.GetObj("candidate");
            bool applied = result.Ok && MarketChannel.Confirmed(result.Data, "ok") && candidate.GetStr("candidate_id", "id") == target.Id
                && candidate.GetStr("status") == (approve ? "approved" : "rejected") && DispatchFlag(candidate, "live_execution_enabled") is false;
            _selectedShadowCand = null;
            string feedback = result.Data.GetStr("code") switch
            {
                "GATE_NOT_PASSED" => "影跑未达标",
                "ALREADY_REVIEWED" => "候选已审批",
                "CANDIDATE_NOT_FOUND" or "STALE_EVIDENCE" => "证据已变更",
                "CSRF_INVALID" or "APPROVAL_CONFIRM_REQUIRED" => "请重新核验",
                _ when result.StatusCode is 401 or 403 => "请重新登录",
                _ => "未能核实审批回执，请刷新队列核对",
            };
            _host.Notify(applied ? $"已{action}候选策略 {target.Name}" : LocaleService.Tr(feedback), !applied);
            await LoadAiDispatcherAsync(true);
        }
        finally { _deciding = false; UpdateDispatchActions(); }
    }
}
