using System.Text.Json;
using Avalonia.Controls;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Dialogs;
using PrismQuantDesktop.Services;
using PrismQuantDesktop.Views;

internal static partial class TerminalCheck
{
    private static string DispatchSample(string status = "unchanged", string action = "triaged_no_tasks", int pending = 0) =>
        JsonSerializer.Serialize(new
        {
            ok = true, running = false, config_valid = true, config_revision = "sample",
            config = new { auto_enabled = true, market_mode = "both", use_llm = false, cycle_minutes = 30, limit = 4500 },
            evolution = new { generation = 9, cumulative_trials = 57 },
            last_check = new { status, finished_utc = "2025-03-05T10:11:12+08:00", market = "crypto", interval = "1h" },
            latest_report = new { finished_utc = "2025-03-03T01:23:45Z", market = "tradfi", interval = "1d",
                stages = new[] { new { id = "warehouse", status = "done", elapsed_ms = 38, summary_cn = "日线样本已核对" },
                    new { id = "cross_sectional", status = "done", elapsed_ms = 218, summary_cn = "已比较 12 个标的" } },
                warehouse = new { source = "离线样例", synthetic = true, universe_size = 12, bar_count = 4200 },
                plain_brief = new { headline_cn = "合成样本仅用来检查界面。" } },
            edfs = new { tripped = false, exploration_suspended = false, pending_events = pending, last_action = action,
                last_event = new { timestamp_utc = "2025-03-04T02:00:00Z" },
                daily_l1_trials = 0, max_daily_l1_trials = 50, cumulative_effective_n = 0 }
        });

    private static void CheckDispatchHistory(ResearchView view)
    {
        var zone = typeof(ResearchView).Assembly.GetType("PrismQuantDesktop.Services.DisplayClock")!.GetMethod("Select")!;
        string Show(string json)
        {
            Call(view, "ApplyDispatcherStatusPayload", JsonSerializer.Deserialize<JsonElement>(json));
            return string.Join("\n", Get<StackPanel>(view, "_dispNotes").Children.OfType<TextBlock>().Select(t => t.Text));
        }
        try
        {
            zone.Invoke(null, ["UTC"]);
            string waiting = Show(DispatchSample());
            Check(waiting.Contains("2025-03-05 02:11:12 +00:00") && waiting.Contains("2025-03-03 01:23:45 +00:00") &&
                waiting.Contains("2025-03-04 02:00:00 +00:00") && waiting.Contains("加密资产池") && waiting.Contains("美股核心池"),
                "最近检查、完整报告及事件未分别按显示时区和所属市场展示");
            Check(waiting.Contains("等待触发条件") && waiting.Contains("无核准任务") && waiting.Contains("输入未变") &&
                !waiting.Contains("成功") && !waiting.Contains("筛选"), "无任务或跳过重复输入被误报为试验成功");
            foreach (var (code, label) in new[] { ("completed", "检查完成"), ("revalidation", "隔离待复核"),
                ("stale", "跳过旧数据"), ("blocked", "检查受阻"), ("failed", "检查失败"), ("other", "检查结果未知") })
                Check(Show(DispatchSample(code)).Contains(label), "检查状态未区分 " + code);
            foreach (var (code, label) in new[] { ("tripped", "当次触发熔断"), ("paper_drift_audited", "核查模拟偏差"),
                ("funnel_executed", "已执行筛选"), ("other", "处理结果未知") })
            {
                string detail = Show(DispatchSample(action: code, pending: 2));
                Check(detail.Contains(label) && detail.Contains("待处理 2 条") && !detail.Contains("探索已熔断"),
                    "历史事件覆盖了当前队列 " + code);
            }
            Check(Show("""{"ok":true,"edfs":{"tripped":true,"pending_events":0}}""").Contains("探索已熔断") &&
                Show("""{"ok":true,"edfs":{"exploration_suspended":true,"pending_events":0}}""").Contains("新探索已暂停"),
                "当前熔断或暂停误报为等待触发");
            var invalid = Show("""
                {"ok":true,"last_check":{"finished_utc":"2025-01-01T02:03:04","status":"stale"},
                 "latest_report":{"finished_utc":"2999-01-01T00:00:00Z"},
                 "edfs":{"pending_events":0,"last_event":{"timestamp_utc":"bad"}}}
                """);
            Check(!invalid.Contains("2025-") && !invalid.Contains("2999-") && !invalid.Contains("等待触发条件") &&
                invalid.Contains("状态未知") && invalid.Contains("跳过旧数据"), "无时区、超前时间或不完整队列被当成有效证据");
            string missing = Show("""{"ok":true,"last_check":null,"latest_report":null,"edfs":null}""");
            Check(!missing.Contains("跳过旧数据") && missing.Contains("时间未知") && missing.Contains("状态未知"),
                "旧版服务未提供检查信息时仍保留上次结果");
        }
        finally { zone.Invoke(null, [""]); }
    }

    private static void CheckResearchScheduler(Window shell, ResearchView view, Offline offline)
    {
        string deployment = "shadow-test";
        bool active = true, auto = false, useModel = false, running = false;
        var writes = new List<(string Path, JsonElement Body)>();
        var factor = new { id = "signal", name_cn = "五期动量", tier = "elite", manual_override = "elite", strategy_weight_pct = 0 };
        bool writable = true;
        object State() => new
        {
            ok = true, running, config_valid = writable, config_revision = !writable ? "" : useModel ? "v2" : "v1",
            config = new { auto_enabled = auto, use_llm = useModel, market_mode = "tradfi", interval = "1d",
                cycle_minutes = 60, limit = 4500, auto_shadow_sync = false, auto_propose_if_pass = true,
                auto_sync_if_stale = true, allow_factor_incubation = true },
            asymmetric = new { factors = new[] { factor } }
        };
        object Shadow() => new
        {
            ok = true, state_generation = !writable ? -1 : active ? 2 : 3, state_current = true, active, deployment_id = deployment, step_count = 4,
            recipe = new { label_cn = "模拟验证" }, equity_usd = 12345,
            live_promotion = new { ready = false }
        };
        Task Invoke(string method, params object[] args) => (Task)Call(view, method, args)!;
        void Confirm(Task task, Action? change = null)
        {
            Pump(110);
            var dialogs = shell.OwnedWindows.OfType<PrismDialog>().ToList();
            Check(dialogs.Count == 1, "研究调度变更缺少唯一的确认框");
            change?.Invoke();
            foreach (var dialog in dialogs) Call(dialog, "TryConfirm");
            Finish(task);
        }

        offline.ChannelResponse = uri => Task.FromResult(JsonSerializer.Serialize<object>(uri.AbsolutePath switch
        {
            "/api/research/dispatcher/status" => State(),
            "/api/research/shadow/status" => Shadow(),
            _ => new { ok = true }
        }));
        offline.ActionResponse = (path, body) =>
        {
            writes.Add((path, body));
            if (path.EndsWith("dispatcher/config")) auto = body.GetBool("auto_enabled");
            if (path.EndsWith("shadow/toggle")) active = body.GetBool("active");
            object reply = path switch
            {
                "/api/research/dispatcher/config" => State(),
                "/api/research/shadow/toggle" => Shadow(),
                "/api/research/dispatcher/factor-action" => new { ok = true, action = "clear", factor_id = "signal" },
                "/api/research/dispatcher/run-now" => new { ok = true, run_id = "offline", already_running = false },
                _ => new { ok = false }
            };
            return new() { Content = new StringContent(JsonSerializer.Serialize(reply)) };
        };
        try
        {
            view.OpenSubTab("ai");
            Pump(190);
            CheckDispatchHistory(view);
            Finish(Invoke("LoadAiDispatcherAsync", true));
            var grid = Get<SkiaMarketGrid>(view, "_gridAsymFactors");
            Set(grid, "_selectedIndex", 0);
            string row = grid.SelectedItem?.ToString() ?? "";
            Check(row.Contains("ManualOverride = True") && !row.Contains("+0.000") && row.Contains("0.0%"),
                "手工指定的因子被当成自动，或空指标和真实零值混淆");
            Confirm(Invoke("PostAsymActionAsync", "signal", "clear"));
            Check(writes.Count == 1 && writes[0].Path == "/api/research/dispatcher/factor-action"
                && writes[0].Body.GetStr("factor_id") == "signal" && writes[0].Body.GetStr("action") == "clear",
                "因子调度没有调用已注册的接口或选中因子错误");
            writes.Clear();
            var savedResponse = offline.ChannelResponse;
            offline.ChannelResponse = uri => Task.FromResult(uri.AbsolutePath == "/api/research/dispatcher/status" ?
                JsonSerializer.Serialize(new { ok = true, config_valid = true, config_revision = "v1", running = false,
                    asymmetric = new { factors = new[] { new { id = "gap", tier = "challenger", name_cn = "估值缺口",
                        unpriced_positions = 3, reason_en = "INCOMPLETE_MARKS" } } } }) : "{}");
            Finish(Invoke("LoadAiDispatcherAsync", true));
            Set(grid, "_selectedIndex", 0);
            Call(view, "UpdateDispatchActions");
            Check(grid.RowCount == 1 && Cells(grid, 0)[5].Contains("3") && Cells(grid, 0)[5].Contains("估值")
                && !Get<Dictionary<string, Button>>(view, "_factorActions")["pin_elite"].IsEnabled,
                "估值不全的因子仍可升入优选组，或未说明缺失仓位数");
            offline.ChannelResponse = savedResponse;
            Finish(Invoke("LoadAiDispatcherAsync", true));
            Confirm(Invoke("RunDispatcherNowAsync"));
            Check(writes.Count == 1 && writes[0].Body.TryProp("use_llm", out var flag) && flag.ValueKind == JsonValueKind.False &&
                writes[0].Body.TryProp("force_sync", out var sync) && sync.ValueKind == JsonValueKind.False &&
                writes[0].Body.GetStr("expected_revision") == "v1",
                "手动运行越过模型禁用设置");
            writes.Clear();
            Confirm(Invoke("ToggleDispatcherAutoAsync"), () => useModel = true);
            Check(writes.Count == 0, "调度配置已变化仍按旧确认启用定时任务");
            Check(Get<Button>(view, "_btnShadowToggle").IsEnabled && !Get<Button>(view, "_btnShadowOffer").IsEnabled,
                "模拟暂停不可用或未就绪的策略可被提交为候选");
            Confirm(Invoke("PostShadowAsync", "toggle"));
            Check(writes.Count == 1 && writes[0].Path.EndsWith("shadow/toggle") &&
                writes[0].Body.TryProp("active", out var action) && action.ValueKind == JsonValueKind.False &&
                writes[0].Body.GetObj("expected").GetStr("deployment_id") == deployment &&
                writes[0].Body.GetObj("expected").GetDouble("state_generation") == 2,
                "暂停模拟未发送布尔值和指定的部署版本");
            writes.Clear();
            Confirm(Invoke("PostShadowAsync", "toggle"), () => deployment = "shadow-next");
            Check(writes.Count == 0 && !Get<Button>(view, "_btnShadowStep").IsEnabled,
                "配置已替换时继续恢复，或在暂停状态试图推进");
            Confirm(Invoke("ToggleDispatcherAutoAsync"));
            Check(writes.Count == 1 && writes[0].Body.GetBool("auto_enabled") && writes[0].Body.GetStr("expected_revision") == "v2"
                && Get<Button>(view, "_btnDispAuto").Content?.ToString() == "暂停定时", "定时研究没有使用新版本配置或未回读结果");
            writes.Clear();
            Confirm(Invoke("PostShadowAsync", "parity-audit"));
            Check(writes.Count == 1 && writes[0].Body.GetObj("expected").GetStr("deployment_id") == "shadow-next",
                "一致性检查没有指定刚核对过的部署");
            writes.Clear();
            writable = false;
            Finish(Invoke("LoadAiDispatcherAsync", true));
            Check(!Get<Button>(view, "_btnDispOnce").IsEnabled && !Get<Button>(view, "_btnShadowToggle").IsEnabled,
                "没有服务版本凭据时允许修改研究状态");
            writable = true;
            running = true;
            Finish(Invoke("LoadAiDispatcherAsync", true));
            Finish(Invoke("RunDispatcherNowAsync"));
            Check(writes.Count == 0, "已有研究任务时重复发起手工调度");
            var host = Get<WorkstationHost>(view, "_host");
            host.TogglePrivacyMask();
            Check(Get<TextBlock>(view, "_txtShadowEq").Text == "--" && grid.SelectedItem == null &&
                !Get<Button>(view, "_btnDispAuto").IsEnabled && !Get<Button>(view, "_btnShadowToggle").IsEnabled &&
                Get<Avalonia.Threading.DispatcherTimer?>(view, "_dispPollTimer")?.IsEnabled != true, "隐匿后泄露研究状态或仍可修改模拟");
            host.TogglePrivacyMask();
            Finish(Invoke("LoadAiDispatcherAsync", true));
            Check(Get<Avalonia.Threading.DispatcherTimer?>(view, "_dispPollTimer")?.IsEnabled == true, "解除隐匿后未恢复当前任务状态");
            view.OpenSubTab("backtest");
            Check(Get<Avalonia.Threading.DispatcherTimer?>(view, "_dispPollTimer")?.IsEnabled != true, "离开调度页后仍在轮询");
        }
        finally
        {
            offline.ChannelResponse = null;
            offline.ActionResponse = null;
        }
    }
}
