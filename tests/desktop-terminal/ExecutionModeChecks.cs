using System.Text.Json;
using Avalonia.Controls;
using PrismQuantDesktop;
using PrismQuantDesktop.Dialogs;
using PrismQuantDesktop.Services;

internal static partial class TerminalCheck
{
    private static void CheckExecutionMode(MainWindow shell, Offline offline)
    {
        var host = Get<WorkstationHost>(shell, "_host");
        var original = (Stock: host.ActiveTradfiVenue, Crypto: host.ActiveCryptoVenue);
        host.ActiveTradfiVenue = "schwab";
        host.ActiveCryptoVenue = "bybit";
        bool masked = host.PrivacyMasked;
        if (masked) host.TogglePrivacyMask();
        string venue = "schwab", strategy = "core_index", mode = "paper";
        string updated = "2026-10-01T12:00:00+00:00";
        bool kill = false, sealedVault = false, requireCode = false, malformed = false;
        bool manual = true, conflict = false, ignoreWrite = false, wrongReceipt = false, prediction = false;
        decimal cap = 80.25m, futures = 62.50m;
        string product = "usdm_futures", scope = "crypto_major", exclude = "";
        int leverage = 3;
        var now = DateTimeOffset.UtcNow.AddSeconds(-3);
        string heartbeat = now.ToString("o"), beatVenue = venue, beatDomain = "tradfi";
        bool fresh = true, codeSent = false;
        object Config() => new
        {
            venue, market_track = venue == "schwab" ? "us_equity" : "crypto_spot",
            execution_mode = mode, live_auto_trade_enabled = mode == "live",
            strategy_mode = strategy, crypto_strategy_mode = "pure_math_cta",
            live_tradfi_capital_cap_usd = cap, futures_live_capital_cap_usd = futures,
            live_unlock_all_strategies = false, prediction_live_enabled = prediction, updated_at = updated,
            dry_run_orders = false, crypto_exec_mode = product, crypto_trade_scope = scope, futures_leverage = leverage,
        };
        int writes = 0, reads = 0;
        bool shape = false, stopShape = false;
        string Status(Uri uri)
        {
            fresh &= uri.Query.Contains("venue=" + venue) && uri.Query.Contains("fresh=1");
            var system = new Dictionary<string, object>
            {
                ["venue"] = venue, ["execution_mode"] = mode, ["live_auto_trade_enabled"] = mode == "live",
                ["live_credentials_ready"] = true, ["config_updated_at"] = updated, ["dry_run_orders"] = false,
                ["active_domain"] = venue == "schwab" ? "tradfi" : "crypto",
                ["crypto_exec_mode"] = product, ["crypto_trade_scope"] = scope, ["futures_leverage"] = leverage,
            };
            system.Remove(exclude);
            return JsonSerializer.Serialize(new
            {
                kill_switch = kill, system, status = new { venue = beatVenue, domain = beatDomain, mode, dry_run = false, heartbeat_utc = heartbeat },
            });
        }
        offline.ChannelResponse = uri =>
        {
            if (uri.AbsolutePath == "/api/settings") reads++;
            return Task.FromResult(uri.AbsolutePath switch
            {
                "/api/settings" when malformed => """{"config":{"execution_mode":"paper","venue":"schwab"}}""",
                "/api/settings" => JsonSerializer.Serialize(new { config = Config(),
                    security_vault = new { enrolled = requireCode, @sealed = sealedVault } }),
                "/api/status" => Status(uri),
                "/api/docs/manuals" => JsonSerializer.Serialize(new { ok = true, live_manual_md = manual ? "# 离线验收\n仅用于界面交互" : "" }),
                _ => "{}",
            });
        };
        offline.ActionResponse = (path, body) =>
        {
            if (path != "/api/execution-mode") return new() { Content = new StringContent("{}") };
            writes++;
            var next = body.GetStr("mode");
            if (next == "live")
            {
                var expected = body.GetObj("expected");
                codeSent = requireCode && body.GetStr("totp_code") == new string('0', 6);
                shape = expected.ValueKind == JsonValueKind.Object && expected.EnumerateObject().Count() == 9 && expected.GetStr("updated_at") == updated &&
                    expected.GetStr("execution_mode") == "paper" && expected.GetStr("venue") == venue &&
                    expected.GetStr("strategy_mode") == strategy && expected.GetStr("crypto_strategy_mode") == "pure_math_cta" &&
                    expected.GetDouble("live_tradfi_capital_cap_usd") == 80.25 && expected.GetDouble("futures_live_capital_cap_usd") == 62.50 &&
                    !expected.GetBool("live_unlock_all_strategies", true) && !expected.GetBool("live_auto_trade_enabled", true) &&
                    body.GetBool("acknowledge_risk") && body.GetBool("live_manual_read") &&
                    body.GetStr("confirm_phrase") == "确认实盘" && body.GetDouble("live_capital_cap_usd") == 65.75 &&
                    !body.TryProp("unlock_all_strategies", out _) && !body.TryProp("permissions_payload", out _) &&
                    !body.TryProp("totp_code", out _);
            }
            else stopShape = next == "paper" && body.EnumerateObject().Count() == 1;
            if (conflict) return new(System.Net.HttpStatusCode.Conflict)
                { Content = new StringContent("""{"ok":false,"code":"EXECUTION_MODE_CONFLICT"}""") };
            if (!ignoreWrite)
            {
                mode = next;
                if (next == "live" && venue == "bybit") futures = 65.75m;
                else if (next == "live") cap = 65.75m;
                else prediction = false;
            }
            return new() { Content = new StringContent(JsonSerializer.Serialize(new
            {
                ok = true, venue = wrongReceipt ? "ibkr" : venue, execution_mode = next,
                live_auto_trade_enabled = next == "live", live_capital_cap_usd = 65.75, live_unlock_all_strategies = false,
            })) };
        };
        ExecutionModeWindow? dialog = null;
        try
        {
            dialog = new ExecutionModeWindow(host) { ShowInTaskbar = false, ShowActivated = false };
            dialog.Show(shell);
            Pump(190);
            Button Action(string field) => Get<Button>(dialog, field);
            TextBox Input(string field) => Get<TextBox>(dialog, field);
            CheckBox Box(string field) => Get<CheckBox>(dialog, field);
            void Reload() { Finish((Task)Call(dialog, "LoadAsync")!); Pump(45); }
            void ReadManual()
            {
                Click(Action("_manual"));
                Pump(100);
                Click(Action("_back"));
                Pump(50);
            }
            void Fill()
            {
                ReadManual();
                Box("_manualRead").IsChecked = true;
                Box("_risk").IsChecked = true;
                Input("_limit").Text = "65.75";
                Input("_phrase").Text = "确认实盘";
            }
            void Submit() { Click(Action("_arm")); Pump(150); }
            Check(!Action("_arm").IsEnabled && writes == 0 && Input("_phrase").Text is null or "",
                "打开量化实盘时自动填写确认、授权或发起写入");
            string Activity() => Get<TextBlock>(dialog, "_activity").Text ?? "";
            Check(Activity().Contains("模拟") && Activity().Contains("非演练") && !Activity().Contains("运行中"),
                "同源心跳丢失或被当作进程在线证明");
            foreach (string stamp in new[] { now.AddMinutes(-3).ToString("o"), now.AddMinutes(2).ToString("o"),
                now.ToString("yyyy-MM-ddTHH:mm:ss"), now.ToString("HH:mm:ss"), "" })
            {
                heartbeat = stamp;
                Reload();
                Check(Activity().Contains("未核实"), "缺少时区、无效、过期或未来心跳被当作本次活动");
            }
            heartbeat = now.UtcDateTime.ToString("o");
            beatVenue = "ibkr";
            Reload();
            Check(Activity().Contains("未核实"), "引擎活动用了另一渠道的心跳");
            beatVenue = "schwab";
            beatDomain = "crypto";
            Reload();
            Check(Activity().Contains("未核实"), "引擎活动用了另一市场的心跳");
            beatDomain = "tradfi";
            foreach (string missing in new[] { "config_updated_at", "dry_run_orders", "active_domain", "live_credentials_ready" })
            {
                exclude = missing;
                Reload();
                Check(!Box("_risk").IsEnabled && writes == 0, $"状态缺少 {missing} 仍允许开启");
            }
            exclude = "";
            Reload();
            Check(Activity().Contains("模拟") && Box("_risk").IsEnabled && fresh,
                "未从当前渠道刷新授权状态或未识别有时区的心跳");
            malformed = true;
            Reload();
            Submit();
            Check(!Action("_arm").IsEnabled && writes == 0, "缺少授权基线仍可开启实盘");
            malformed = false;
            kill = true;
            Reload();
            Check(!Action("_arm").IsEnabled && !Box("_risk").IsEnabled, "急停期间仍能进入开启流程");
            kill = false;
            requireCode = true;
            sealedVault = true;
            Reload();
            Check(!Action("_arm").IsEnabled && Action("_vault").IsVisible, "未解封的金库缺少处理入口");
            sealedVault = false;
            Reload();
            Fill();
            Submit();
            Check(Input("_code").IsVisible && !Action("_arm").IsEnabled && writes == 0, "已登记金库无需动态口令即可开启");
            requireCode = false;
            manual = false;
            Reload();
            Fill();
            Submit();
            Check(writes == 0 && !Action("_arm").IsEnabled, "没有实际手册时接受已读声明");
            manual = true;
            Reload();
            Fill();
            Check(Action("_arm").IsEnabled, "完成手册、风险与短语确认后仍无法提交");
            foreach (var invalid in new[] { "NaN", "-1", "0.5", "10.008", "1e2", "" })
            {
                Input("_limit").Text = invalid;
                Submit();
                Check(writes == 0 && !Action("_arm").IsEnabled, "资金上限允许非法数字、金额不足或精度错误");
            }
            Input("_limit").Text = "65.75";
            strategy = "changed";
            Submit();
            Check(writes == 0 && !Action("_arm").IsEnabled, "确认期间变更策略后仍开启旧授权");
            strategy = "core_index";
            Reload();
            Fill();
            updated = "2026-10-01T12:00:01+00:00";
            Submit();
            Check(writes == 0 && !Action("_arm").IsEnabled, "授权前其他窗口修改配置未失效");
            Reload();
            Fill();
            conflict = true;
            Submit();
            Check(writes == 1 && shape && !Action("_arm").IsEnabled && string.IsNullOrEmpty(Input("_phrase").Text),
                "未锁定九项配置或冲突后自动重发、沿用旧确认");
            conflict = false;
            ignoreWrite = true;
            Reload();
            Fill();
            Submit();
            Check(writes == 2 && !dialog.Verified, "只凭成功回执宣称已开启");
            wrongReceipt = true;
            ignoreWrite = false;
            Reload();
            Fill();
            Submit();
            Check(writes == 3 && !dialog.Verified, "回执渠道不同却标为成功");
            wrongReceipt = false;
            mode = "paper";
            cap = 80.25m;
            Reload();
            Fill();
            int before = reads;
            Click(Action("_arm"));
            Click(Action("_arm"));
            Pump(200);
            Check(writes == 4 && shape && reads >= before + 2 && dialog.Verified && Action("_disarm").IsVisible,
                "授权缺少重读、重复点击发送两次或没有停止入口");
            kill = true;
            prediction = true;
            Reload();
            Click(Action("_disarm"));
            Pump(40);
            Check(writes == 4 && Action("_confirmStop").IsVisible, "停用过程没有说明预测市场会一并回到模拟");
            Click(Action("_confirmStop"));
            Pump(170);
            Check(writes == 5 && stopShape && dialog.Verified && mode == "paper" && !prediction,
                "急停阻止回到模拟或关闭请求包含额外字段");
            kill = false;
            beatVenue = venue = "bybit";
            beatDomain = "crypto";
            foreach (string missing in new[] { "crypto_exec_mode", "crypto_trade_scope", "futures_leverage" })
            {
                exclude = missing;
                Reload();
                Check(!Box("_risk").IsEnabled && writes == 5, $"合约状态缺少 {missing} 仍允许开启");
            }
            exclude = "";
            Reload();
            Check(Input("_limit").Text == "62.50", "加密渠道沿用美股资金上限");
            foreach (string field in new[] { "产品", "范围", "杠杆" })
            {
                Fill();
                if (field == "产品") product = "spot";
                if (field == "范围") scope = "both";
                if (field == "杠杆") leverage = 5;
                Submit();
                Check(writes == 5 && !Action("_arm").IsEnabled, $"确认后变更合约{field}仍发出旧请求");
                product = "usdm_futures";
                scope = "crypto_major";
                leverage = 3;
                Reload();
            }
            requireCode = true;
            Reload();
            Fill();
            Input("_code").Text = new string('0', 6);
            Submit();
            Check(writes == 6 && codeSent && string.IsNullOrEmpty(Input("_code").Text) && dialog.Verified && fresh,
                "动态口令没有按登记状态提交或清除，或合约上限未独立核实");
            mode = "paper";
            requireCode = false;
            Reload();
            Fill();
            host.TogglePrivacyMask();
            Pump(70);
            Check(writes == 6 && !dialog.IsVisible, "隐私切换仍保留量化实盘确认窗口");
        }
        finally
        {
            if (dialog?.IsVisible == true) dialog.Close();
            if (masked != host.PrivacyMasked) host.TogglePrivacyMask();
            host.ActiveTradfiVenue = original.Stock;
            host.ActiveCryptoVenue = original.Crypto;
            offline.ChannelResponse = null;
            offline.ActionResponse = null;
        }
    }
}
