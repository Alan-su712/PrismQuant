using System.Text.Json;
using Avalonia;
using Avalonia.Controls;
using PrismQuantDesktop.Dialogs;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Views;

public sealed partial class HomeView
{
    private readonly Button _schedule = new() { Content = "调度待同步", Classes = { "ghost" }, Padding = new Thickness(9, 4), IsEnabled = false };
    private readonly Button _runOnce = new() { Content = "更新扫描", Classes = { "ghost" }, Padding = new Thickness(9, 4), IsEnabled = false };
    private bool _scheduling;
    private int _actionVersion;
    private string Domain => _isCryptoMode ? "crypto" : "tradfi";
    private string ScanJob => _isCryptoMode ? "crypto_omni_autopilot" : "tradfi_h19_watchlist";

    private static bool? Switch(JsonElement data, string key) =>
        data.TryProp(key, out var value) && value.ValueKind is JsonValueKind.True or JsonValueKind.False ? value.GetBoolean() : null;

    private bool? Paused(JsonElement center) => Switch(center.GetObj("domain_paused_map"), Domain)
        ?? (center.GetStr("domain") == Domain ? Switch(center, "domain_paused") : null);

    private bool ReadyFor(string action, JsonElement status, JsonElement center)
    {
        if (!center.GetBool("ok") || Paused(center) is not bool paused) return false;
        var accounts = _host.Accounts;
        var system = status.GetObj("system");
        if (!accounts.MatchesStatus(status, _isCryptoMode) || AccountScope.StockMode(status) != "paper" ||
            MarketChannel.Normalize(system.GetStr("venue")) != (_isCryptoMode ? accounts.Crypto : accounts.Stock) ||
            system.GetStr("execution_mode") != "paper" || system.GetBool("live_auto_trade_enabled")) return false;
        if (action == "pause_domain") return !paused;
        if (Switch(status, "kill_switch") != false || status.GetObj("status").GetBool("kill_switch") ||
            Switch(center, "global_paused") != false || Switch(center, "running") != true) return false;
        if (action == "resume_domain") return paused;
        return !paused && center.GetArr("jobs").Any(job => job.GetStr("domain") == Domain &&
            job.GetStr("id") == ScanJob && Switch(job, "enabled") == true && Switch(job, "running") == false);
    }

    private void UpdateSchedule()
    {
        bool? paused = Paused(_lastAutopilot);
        _schedule.Content = paused switch { true => "恢复调度", false => "暂停调度", _ => "调度待同步" };
        var status = GetActiveDomainStatus();
        _schedule.IsEnabled = !_scheduling && paused.HasValue &&
            ReadyFor(paused == true ? "resume_domain" : "pause_domain", status, _lastAutopilot);
        _runOnce.IsEnabled = !_scheduling && ReadyFor("run_now", status, _lastAutopilot);
        string label = _isCryptoMode ? "加密" : "美股";
        ToolTip.SetTip(_schedule, $"仅在同渠道模拟账户变更{label}调度。恢复还需未触发急停且全局调度运行中。");
        ToolTip.SetTip(_runOnce, _isCryptoMode ? "刷新当前加密衍生品矩阵" : "重新生成美股多因子观察名单");
    }

    private async Task ScheduleAsync(bool scan)
    {
        if (_scheduling || !(scan ? _runOnce : _schedule).IsEnabled) return;
        var scope = _host.Accounts;
        string domain = Domain;
        string job = ScanJob;
        string action = scan ? "run_now" : Paused(_lastAutopilot) == true ? "resume_domain" : "pause_domain";
        string label = (_isCryptoMode ? "加密" : "美股") + (scan ? "市场扫描" : "任务调度");
        string prompt = action switch
        {
            "pause_domain" => "暂停该市场的后续调度。已经开始的任务可能继续完成。",
            "resume_domain" => "恢复该市场已启用的定时任务，部分任务可能立即运行。急停开关不会变更。",
            _ => _isCryptoMode ? "立即刷新一次衍生品行情矩阵。" : "立即生成一轮多因子观察名单。",
        };
        int version = _actionVersion;
        bool SameView() => version == _actionVersion && domain == Domain && scope == _host.Accounts && IsEffectivelyVisible;
        _scheduling = true;
        UpdateSchedule();
        try
        {
            if (!await PrismDialog.ShowConfirmAsync(label, prompt, PrismDialogTone.Warning, "确认执行") || !SameView()) return;
            var current = await Task.WhenAll(_host.Api.GetAsync(scope.StatusUrl(_isCryptoMode), true, 10),
                _host.Api.GetAsync("/api/autopilot/center", true, 10), _host.Api.GetAsync("/api/settings", true, 10));
            var cfg = current[2].Data.GetObj("config");
            if (!SameView() || !current[1].Ok || !ReadyFor(action, current[0].Data, current[1].Data) ||
                !current[0].Ok || !current[2].Ok || cfg.GetStr("execution_mode") != "paper" ||
                MarketChannel.Normalize(cfg.GetStr("venue")) != (_isCryptoMode ? scope.Crypto : scope.Stock) ||
                cfg.GetBool("live_auto_trade_enabled"))
            {
                _host.Toast("账户或调度状态已改变，操作已取消", "warn");
                await RefreshAsync();
                return;
            }
            var expected = new { venue = _isCryptoMode ? scope.Crypto : scope.Stock, execution_mode = "paper" };
            var result = scan
                ? await _host.Api.PostAsync("/api/autopilot/run", new { domain, job_id = job, expected }, timeoutSec: 50)
                : await _host.Api.PostAsync("/api/autopilot/control", action == "resume_domain" ?
                    new { domain, action, expected } : new { domain, action });
            if (!SameView()) return;
            if (result.StatusCode == 409)
            {
                _host.Toast("设置或调度状态已变更，本次操作未执行", "warn");
                await RefreshAsync();
                return;
            }
            bool confirmed = result.Ok && result.Data.GetBool("ok") && (scan ? Switch(result.Data, "skipped") == false :
                result.Data.GetStr("domain") == domain && Switch(result.Data, "domain_paused") == (action == "pause_domain"));
            _host.Toast(confirmed ? $"{label}已更新" : "未确认任务执行成功，请查看调度状态", confirmed ? "ok" : "warn");
            await RefreshAsync();
        }
        finally { _scheduling = false; UpdateSchedule(); }
    }
}
