using System.Text.Json;
using PrismQuantDesktop.Dialogs;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Views;

public sealed partial class ResearchView
{
    private static string Revision(JsonElement status) =>
        MarketChannel.Confirmed(status, "config_valid") && status.TryProp("config_revision", out var value) && value.ValueKind == JsonValueKind.String
            && !string.IsNullOrWhiteSpace(value.GetString()) ? value.GetString()! : "";

    private static long ShadowGeneration(JsonElement status) =>
        MarketChannel.Confirmed(status, "state_current") && status.GetStr("deployment_id").Length > 0 &&
        status.GetObj("recipe").ValueKind == JsonValueKind.Object && DispatchFlag(status, "active").HasValue &&
        status.TryProp("state_generation", out var v) && v.ValueKind == JsonValueKind.Number && v.TryGetInt64(out long value) ? value : -1;

    private static bool FactorChangeAllowed(AsymFacRow? row, string action) => row is { Id.Length: > 0 } && action switch
    {
        "pin_elite" => !row.MissingMarks && row.TierRaw is "probation" or "challenger",
        "prune" => row.TierRaw is "elite" or "probation" or "challenger",
        "revive" => row.TierRaw == "pruned",
        "clear" => row.ManualOverride && row.TierRaw != "pruned",
        _ => false,
    };

    private void UpdateDispatchActions()
    {
        bool enabled = DispatcherCurrent && !_dispatchWriting && !_deciding;
        var cfg = _dispatchStatus.GetObj("config");
        bool? auto = DispatchFlag(cfg, "auto_enabled");
        bool? running = DispatchFlag(_dispatchStatus, "running");
        bool known = enabled && Revision(_dispatchStatus).Length > 0 && running.HasValue && auto.HasValue;
        bool usable = known && DispatchFlag(cfg, "use_llm").HasValue && cfg.GetDouble("limit") > 0;
        _btnDispOnce.IsEnabled = usable && running is false;
        _btnDispAuto.Content = auto is true ? "暂停定时" : "启用定时";
        _btnDispAuto.IsEnabled = known && (auto is true || usable && cfg.GetDouble("cycle_minutes") > 0);
        _btnDispReview.IsEnabled = enabled && ((_lastCsData is JsonElement cs && !Synthetic(cs)) ||
            (_lastCtaData is JsonElement cta && !Synthetic(cta)) || (_lastFacEval is JsonElement fv && MatchesFactor(fv) && !Synthetic(fv)));
        foreach (var (key, button) in _factorActions)
            button.IsEnabled = known && running is false && FactorChangeAllowed(_gridAsymFactors.SelectedItem as AsymFacRow, key);

        bool active = MarketChannel.Confirmed(_shadowStatus, "active");
        bool current = enabled && ShadowGeneration(_shadowStatus) >= 0;
        _btnShadowToggle.Content = active ? "暂停模拟" : "恢复模拟";
        _btnShadowToggle.IsEnabled = current;
        _btnShadowStep.IsEnabled = current && active;
        _btnShadowCheck.IsEnabled = current && _shadowStatus.GetDouble("step_count") > 0;
        _btnShadowOffer.IsEnabled = current && MarketChannel.Confirmed(_shadowStatus.GetObj("live_promotion"), "ready");
        _btnInspect.IsEnabled = enabled && _selectedShadowCand != null;
        _btnReject.IsEnabled = enabled && _selectedShadowCand is { CanReject: true, Id.Length: > 0 };
        _btnApprove.IsEnabled = enabled && _selectedShadowCand is { Status: "待人工审批", Id.Length: > 0 };
    }

    private async Task ConfirmResearchChange(string title, string description, string statusPath, Func<JsonElement, bool> matches,
        string path, object body, Func<JsonElement, string?> receipt)
    {
        if (!DispatcherCurrent || _dispatchWriting || _deciding) return;
        int epoch = _dispatchEpoch;
        bool Current() => DispatcherCurrent && epoch == _dispatchEpoch;
        _dispatchWriting = true;
        UpdateDispatchActions();
        try
        {
            if (!await PrismDialog.ShowConfirmAsync(title, description, PrismDialogTone.Warning, "确认") || !Current()) return;
            await WithLoaderAsync("核对研究配置…", async () =>
            {
                var fresh = await _host.Api.GetAsync("/api/research/" + statusPath, suppressAuthEvent: true);
                if (!Current()) return;
                if (!fresh.Ok || !MarketChannel.Confirmed(fresh.Data, "ok") || !matches(fresh.Data))
                {
                    _host.Notify("配置或选中项已变化，未提交。请核对刷新后的状态。", true);
                }
                else
                {
                    var res = await _host.Api.PostAsync("/api/research/" + path, body, timeoutSec: 120);
                    if (!Current()) return;
                    string? message = res.Ok && MarketChannel.Confirmed(res.Data, "ok") ? receipt(res.Data) : null;
                    _host.Notify(message ?? (res.StatusCode == 409 ? "配置已变化，操作被拒绝。请重新核对。" :
                        "未核实操作结果，请先核对最新状态。"), message == null);
                }
                await LoadAiDispatcherAsync(true);
            });
        }
        finally { _dispatchWriting = false; UpdateDispatchActions(); }
    }

    private Task ToggleDispatcherAutoAsync() => SubmitDispatchAsync(true);
    private Task RunDispatcherNowAsync() => SubmitDispatchAsync(false);

    private Task SubmitDispatchAsync(bool toggle)
    {
        if (!(toggle ? _btnDispAuto : _btnDispOnce).IsEnabled) return Task.CompletedTask;
        var cfg = _dispatchStatus.GetObj("config");
        string revision = Revision(_dispatchStatus);
        bool enabled = MarketChannel.Confirmed(cfg, "auto_enabled");
        bool useModel = MarketChannel.Confirmed(cfg, "use_llm");
        string market = Market, interval = Interval;
        string title = !toggle ? "运行一次研究" : enabled ? "暂停定时研究" : "启用定时研究";
        string scope = toggle ? cfg.GetStr("market_mode") == "both"
            ? $"{ResearchPool(cfg.GetStr("tradfi_market_pool"))}  {cfg.GetStr("tradfi_interval")} 与 {ResearchPool(cfg.GetStr("crypto_market_pool"))}  {cfg.GetStr("crypto_interval")} 轮换"
            : $"{ResearchPool(cfg.GetStr("market_mode"))}   {cfg.GetStr("interval")}" : $"{ResearchPool(market)}   {interval}";
        string summary = toggle && enabled ? "将停止后续定时研究，已经开始的任务仍会继续。" :
            $"{scope}    {cfg.GetStr("limit")} 根" + (toggle ? $"    每 {cfg.GetStr("cycle_minutes")} 分钟" : "") +
            (useModel ? "\n允许将研究摘要交给已配置的模型，可能产生费用。" : "\n本次仅使用规则计算。") +
            (MarketChannel.Confirmed(cfg, "auto_shadow_sync") ? "\n允许同步影子模拟策略。" : "") +
            (MarketChannel.Confirmed(cfg, "auto_propose_if_pass") ? "\n符合条件时可生成候选提案。" : "") +
            "\n本次操作不授予实盘权限。";
        return ConfirmResearchChange(title, summary, "dispatcher/status",
            d => Revision(d) == revision && DispatchFlag(d.GetObj("config"), "auto_enabled") == enabled &&
                (toggle && enabled || DispatchFlag(d.GetObj("config"), "use_llm") == useModel) &&
                (toggle || DispatchFlag(d, "running") is false && Market == market && Interval == interval),
            toggle ? "dispatcher/config" : "dispatcher/run-now",
            toggle ? new { auto_enabled = !enabled, expected_revision = revision } :
                new { market, interval, use_llm = useModel, force_sync = false, expected_revision = revision },
            d => toggle ? DispatchFlag(d.GetObj("config"), "auto_enabled") == !enabled ? enabled ? "定时研究已暂停" : "定时研究已开启" : null
                : d.GetStr("run_id").Length == 0 ? null : DispatchFlag(d, "already_running") switch
                {
                    true => "已有任务在运行，未新建任务", false => "已提交本次研究", _ => null,
                });
    }

    private Task PostAsymActionAsync(string factorId, string action)
    {
        if (_gridAsymFactors.SelectedItem is not AsymFacRow target || target.Id != factorId || !FactorChangeAllowed(target, action)
            || DispatchFlag(_dispatchStatus, "running") is not false) return Task.CompletedTask;
        return ConfirmResearchChange("调整因子分组",
            $"{target.Name}   {target.Id}\n当前分组  {target.Tier}\n操作  {_factorActions[action].Content}\n\n此项会影响后续研究的计算配额。",
            "dispatcher/status", d => DispatchFlag(d, "running") is false && Equals(_gridAsymFactors.SelectedItem, target) &&
                d.GetObj("asymmetric").GetArr("factors").Where(f => f.GetStr("id") == factorId).Select(FactorRow).SequenceEqual([target]),
            "dispatcher/factor-action", new { factor_id = factorId, action },
            d => d.GetStr("factor_id") == factorId && d.GetStr("action") == action ? "已更新因子分组" : null);
    }

    private Task PostShadowAsync(string action)
    {
        var button = action switch
        {
            "toggle" => _btnShadowToggle, "step" => _btnShadowStep, "parity-audit" => _btnShadowCheck,
            "promote-candidate" => _btnShadowOffer, _ => null,
        };
        if (button?.IsEnabled != true) return Task.CompletedTask;
        var status = _shadowStatus;
        string id = status.GetStr("deployment_id");
        long generation = ShadowGeneration(status);
        var expected = new { deployment_id = id, state_generation = generation };
        bool active = MarketChannel.Confirmed(status, "active");
        var step = status.GetDouble("step_count");
        var recipe = status.GetObj("recipe");
        string effect = action switch
        {
            "toggle" => "更改模拟启停状态，并清除上次一致性检查结果。",
            "step" => "按当前策略推进一次模拟，可能更新模拟持仓和账本。",
            "parity-audit" => "重新计算历史决策，本次检查会替换上一次审计。",
            _ => "提交策略至待审批队列，不会启用实盘或发出委托。",
        };
        string? Verify(JsonElement d)
        {
            if (action == "parity-audit")
                return d.GetStr("verdict") == "VERIFIED_CLEAN" && MarketChannel.Confirmed(d, "timing_verified")
                    ? "一致性检查通过" : "一致性尚未证实，请检查样本及时间";
            if (action == "promote-candidate")
            {
                var c = d.GetObj("candidate");
                return c.GetStr("deployment_id") == id && c.GetStr("candidate_id").Length > 0 &&
                    c.GetStr("status") == "pending_human_approval" && DispatchFlag(c, "live_execution_enabled") is false &&
                    DispatchFlag(c, "preview_only") is false ? "已提交人工审批" : null;
            }
            if (d.GetStr("deployment_id") != id || ShadowGeneration(d) <= generation) return null;
            if (action == "step") return d.GetDouble("step_count") == step + 1 ? "模拟已推进一步" : null;
            if (DispatchFlag(d, "active") != !active) return null;
            return active ? "模拟已暂停" : "模拟已恢复";
        }
        return ConfirmResearchChange(button.Content!.ToString()!,
            $"{recipe.GetStr("label_cn", "id")}   {id}\n{ResearchPool(recipe.GetStr("market"))}   {recipe.GetStr("interval")}   已推进 {step:0} 步\n\n{effect}",
            "shadow/status", d => d.GetStr("deployment_id") == id && ShadowGeneration(d) == generation
                && DispatchFlag(d, "active") == active && d.GetDouble("step_count") == step &&
                (action != "promote-candidate" || MarketChannel.Confirmed(d.GetObj("live_promotion"), "ready")),
            "shadow/" + action, action switch
            {
                "toggle" => new { active = !active, expected },
                "promote-candidate" => new { force = false, expected },
                _ => new { expected },
            }, Verify);
    }

    private async Task LlmDiagnoseAsync()
    {
        if (!DispatcherCurrent || _dispatchWriting || _deciding) return;
        var payload = new Dictionary<string, object?> { ["use_llm"] = true, ["market"] = Market, ["interval"] = Interval };
        if (_lastCsData is JsonElement cs && !Synthetic(cs)) payload["cross_sectional_summary"] = cs.GetObj("summary");
        if (_lastCtaData is JsonElement cta && !Synthetic(cta)) payload["cta_summary"] = CtaSummary(cta);
        if (_lastFacEval is JsonElement fv && MatchesFactor(fv) && !Synthetic(fv)) payload["factor_summary"] = fv.GetObj("metrics");
        if (payload.Count == 3) { _host.Notify("请先使用实际样本完成截面分析、因子评估或组合回测。", true); return; }
        var version = (_csVersion, _ctaRevision, _factorVersion);
        int epoch = _dispatchEpoch;
        _dispatchWriting = true;
        UpdateDispatchActions();
        try
        {
            if (!await PrismDialog.ShowConfirmAsync("复核研究摘要",
                $"{ResearchPool(Market)}   {Interval}\n将已完成的研究摘要交给配置的模型，可能产生费用。",
                PrismDialogTone.Warning, "复核") || !DispatcherCurrent || _dispatchEpoch != epoch ||
                version != (_csVersion, _ctaRevision, _factorVersion)) return;
            await WithLoaderAsync("正在复核研究摘要…", async () =>
            {
                var res = await _host.Api.PostAsync("/api/research/llm/diagnose", payload, timeoutSec: 120);
                if (!DispatcherCurrent || _dispatchEpoch != epoch || version != (_csVersion, _ctaRevision, _factorVersion)) return;
                string report = res.Ok && MarketChannel.Confirmed(res.Data, "ok") ? ReviewText(res.Data) : "";
                if (report.Length > 0) _host.ShowCode("研究复核", report);
                else _host.Notify("暂时没有可核实的复核意见。", true);
            });
        }
        finally { _dispatchWriting = false; UpdateDispatchActions(); }
    }
}
