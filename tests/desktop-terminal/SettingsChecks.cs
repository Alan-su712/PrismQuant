using System.Text.Json;
using Avalonia.VisualTree;
using Avalonia.Controls;
using PrismQuantDesktop;
using PrismQuantDesktop.Dialogs;
using PrismQuantDesktop.Services;
using PrismQuantDesktop.Views;

internal static partial class TerminalCheck
{
    private static void CheckSettings(MainWindow shell, ContentControl content, Offline offline)
    {
        var host = Get<WorkstationHost>(shell, "_host");
        var initial = (Stock: host.ActiveTradfiVenue, Crypto: host.ActiveCryptoVenue);
        host.ActiveTradfiVenue = "schwab";
        host.ActiveCryptoVenue = "binance";
        string venue = "schwab", mode = "paper";
        string version = "初始版本";
        var holdings = new List<string>();
        var specs = new
        {
            max_positions = new { group = "risk", type = "int", min = 1, max = 25, @default = 7 },
            intraday_stop_loss_pct = new { group = "risk", type = "float", min = 0.0, max = 1.0, @default = 0.02 },
            order_tif = new { group = "risk", type = "choice", choices = new[] { "gtc", "day" }, @default = "day" },
        };
        int minutes = 30;
        bool automatic = true;
        object Config() => new
        {
            venue, execution_mode = mode, live_auto_trade_enabled = false, prediction_live_enabled = false,
            updated_at = version, venue_base_url = "https://offline.invalid", live_unlock_all_strategies = false,
            github_update_repo = "offline/sample", github_update_branch = "main",
            github_update_poll_minutes = minutes, github_update_enabled = automatic, github_update_channel = "releases",
            crypto_universe = holdings,
            market_track = venue == "bybit" ? "crypto_spot" : "us_equity",
            workspace_partition = venue == "bybit" ? "crypto_omni" : "us_equity",
            strategy_mode = "core_index", risk_overrides = new { max_positions = 7, intraday_stop_loss_pct = 0.02345 },
        };
        var posts = new List<JsonElement>();
        string response = """{"ok":false}""";
        offline.ChannelResponse = uri => Task.FromResult(uri.AbsolutePath == "/api/settings"
            ? JsonSerializer.Serialize(new { config = Config(), param_specs = specs, webhook_status = new { configured = true } }) : "{}");
        offline.ActionResponse = (path, body) =>
        {
            if (path == "/api/settings") posts.Add(body.Clone());
            return new() { Content = new StringContent(response) };
        };
        void Approve()
        {
            Pump(110);
            foreach (var dialog in shell.OwnedWindows.OfType<PrismDialog>().ToArray()) Call(dialog, "TryConfirm");
            Pump(180);
        }
        try
        {
            shell.NavigateTo("settings");
            Pump(210);
            var page = (SettingsView)content.Content!;
            Finish(page.RefreshAsync());
            var language = LocaleService.CurrentLanguage;
            var languageBox = Get<ComboBox>(page, "_langCombo");
            UiFactory.SelectComboTag(languageBox, "ja-JP");
            Finish((Task)Call(page, "SaveAllAsync")!);
            Check(posts.LastOrDefault().GetObj("config").GetStr("language") == "ja", "日语保存未使用引擎编码");
            posts.Clear();
            Call(page, "DiscardSection");
            LocaleService.SetLanguage(language, persist: false);
            var oldRead = offline.ChannelResponse;
            var oldWrite = offline.ActionResponse;
            var chosen = "core_index";
            bool autoReview = false;
            int decisions = 0;
            object PaperState() => new { venue = "schwab", execution_mode = "paper", strategy_mode = chosen,
                live_auto_trade_enabled = false, prediction_live_enabled = false };
            offline.ChannelResponse = uri => Task.FromResult(uri.AbsolutePath switch
            {
                "/api/settings" => JsonSerializer.Serialize(new { ok = true, config = PaperState() }),
                "/api/status" => """{"system":{"venue":"schwab","execution_mode":"paper"},"kill_switch":false}""",
                "/api/strategies" or "/api/strategies/custom" => """{"ok":true,"loaded":[],"strategies":[{"name":"core_index"},{"name":"momentum"}]}""",
                "/api/research/dispatcher/status" => JsonSerializer.Serialize(new { config_revision = "sample", config = new { auto_approve_research = autoReview } }),
                _ => "{}",
            });
            offline.ActionResponse = (path, body) =>
            {
                if (path == "/api/settings" && body.GetObj("expected").GetStr("strategy_mode") == chosen)
                {
                    decisions++;
                    chosen = body.GetObj("config").GetStr("strategy_mode");
                    return new() { Content = new StringContent(JsonSerializer.Serialize(new { ok = true, settings = new { config = PaperState() } })) };
                }
                if (path == "/api/research/dispatcher/config" && body.GetStr("expected_revision") == "sample")
                {
                    decisions++;
                    autoReview = body.GetBool("auto_approve_research");
                    return new() { Content = new StringContent(JsonSerializer.Serialize(new { ok = true, config = new { auto_approve_research = autoReview } })) };
                }
                return new() { Content = new StringContent("{}") };
            };
            Finish(page.RefreshAsync());
            page.SelectSection("strategy");
            Pump(140);
            ToggleSwitch[] Switches() => Get<StackPanel>(page, "_strategyCatalogSp").GetVisualDescendants().OfType<ToggleSwitch>().ToArray();
            Check(Switches().Length == 2 && Switches()[0].IsChecked == true && !Switches()[0].IsEnabled, "策略目录未标明唯一启用项");
            Switches()[1].IsChecked = true;
            Check(decisions == 0 && Switches()[1].IsChecked == false, "确认前更改了当前策略");
            Approve();
            Check(decisions == 1 && chosen == "momentum" && Switches()[1].IsChecked == true, "目录未核对并回读模拟策略");
            page.SelectSection("agent-hub");
            var reviewRows = Get<StackPanel>(page, "_ahProposalsSp");
            void ShowReviews(string json)
            {
                using var payload = JsonDocument.Parse(json);
                Call(page, "RenderProposals", payload.RootElement.Clone());
            }
            ShowReviews("""{"pending_proposals":140,"proposals":[{"status":"APPROVED","reviewed_by":"human"},{"status":"PENDING_HUMAN_APPROVAL","proposal_id":"sample","symbol":"TEST"}]}""");
            Check(reviewRows.Children.OfType<TextBlock>().Any(x => x.Text!.Contains("近期记录中尚无自动批准")) &&
                reviewRows.Children.OfType<TextBlock>().Any(x => x.Text!.Contains("更早的提案")), "误将人工批准或近期窗口当成完整自动审批记录");
            void ExpandQueue() => reviewRows.Children.OfType<Button>().Single().RaiseEvent(new Avalonia.Interactivity.RoutedEventArgs(Button.ClickEvent));
            ExpandQueue();
            Check(reviewRows.Children.OfType<Border>().Count() == 1, "展开遗漏人工提案");
            ExpandQueue();
            Check(!reviewRows.Children.OfType<Border>().Any(), "收起后仍残留待审操作");
            ShowReviews("""{"retained_proposals":3,"pending_proposals":1,"proposals":[],"pending_items":[{"status":"PENDING_HUMAN_APPROVAL","proposal_id":"sample"}],"research_approvals":[{"status":"APPROVED","reviewed_by":"system:research_gate","proposal_id":"synthetic","symbol":"TEST","reviewed_utc":"2026-11-02T00:00:00Z"}]}""");
            Check(reviewRows.Children.OfType<TextBlock>().Any(x => x.Text!.Contains("synthetic")) &&
                !reviewRows.Children.OfType<TextBlock>().Any(x => x.Text!.Contains("更早的提案")), "未显示完整队列的规则审批回执");
            var reviewSwitch = Get<ToggleSwitch>(page, "_autoReview");
            reviewSwitch.IsChecked = true;
            Check(!autoReview && decisions == 1, "确认前更改了审批");
            Approve();
            Check(decisions == 2 && autoReview && reviewSwitch.IsChecked == true, "自动审批未提交版本或未核实回执");
            offline.ChannelResponse = oldRead;
            offline.ActionResponse = oldWrite;
            Finish(page.RefreshAsync());
            page.SelectSection("crypto-exchange");
            Call(page, "SelectCryptoVenueCard", "bybit");
            Pump(80);
            Check(posts.Count == 0 && host.ActiveCryptoVenue == "binance", "只浏览交易所就切换了账户");
            void Switch() => Call(page, "SetPrimaryCryptoVenue", "bybit");
            Switch();
            Pump(560);
            Check(host.ActiveCryptoVenue == "binance" && posts.Count == 0 && shell.OwnedWindows.OfType<PrismDialog>().Count() == 1,
                "切换交易所未确认即生效或预先改写账户");
            Switch();
            Approve();
            Check(posts.Count == 1 && host.ActiveCryptoVenue == "binance", "切换失败后账户串源或重复发送");
            if (posts.Count == 1)
            {
                var config = posts[0].GetObj("config");
                var expected = posts[0].GetObj("expected");
                Check(config.GetStr("venue") == "bybit" && config.EnumerateObject().Count() == 1 &&
                    expected.GetStr("venue") == "schwab" && expected.GetStr("execution_mode") == "paper" &&
                    expected.EnumerateObject().Count() == 2 && posts[0].EnumerateObject().Count() == 2,
                    "切换未锁定原渠道与模拟模式或夹带其他分区参数");
            }
            posts.Clear();
            Switch();
            mode = "live";
            Approve();
            Check(posts.Count == 0 && host.ActiveCryptoVenue == "binance", "确认期间进入实盘仍切换了渠道");
            mode = "paper";
            Finish(page.RefreshAsync());
            response = """{"ok":true,"settings":{"config":{"venue":"bybit","execution_mode":"paper","workspace_partition":"us_equity","market_track":"us_equity"}}}""";
            Switch();
            Approve();
            Check(host.ActiveCryptoVenue == "binance", "未校验分区和市场轨道就采用错误的回执");
            venue = "bybit";
            response = JsonSerializer.Serialize(new { ok = true, settings = new { config = Config() } });
            venue = "schwab";
            posts.Clear();
            Switch();
            Approve();
            Check(posts.Count == 1 && host.ActiveCryptoVenue == "bybit" && host.ActiveTradfiVenue == "schwab",
                "成功回执未按市场同步交易所或覆盖了美股来源");
            venue = "bybit";
            page.SelectSection("risk");
            var slots = Get<TextBox>(page, "_riskMaxPosBox");
            Check(Get<TextBox>(page, "_riskStopLossBox").Text == "0.02345", "回显风控参数丢失精度");
            slots.Text = "无效";
            posts.Clear();
            Call(page, "SaveAllAsync");
            Approve();
            Check(posts.Count == 0 && slots.Text == "无效", "无效仓位输入被默认值覆盖提交");
            slots.Text = "9";
            page.SelectSection("general");
            Pump(580);
            Finish(page.RefreshAsync(true));
            page.SelectSection("risk");
            Check(posts.Count == 0 && slots.Text == "9", "切换分区误写或丢失草稿");
            response = """{"ok":false}""";
            posts.Clear();
            Call(page, "SaveAllAsync");
            Approve();
            Check(posts.Count == 1 && posts[0].GetObj("config").EnumerateObject().Count() == 1 &&
                posts[0].GetObj("config").GetObj("risk_overrides").EnumerateObject().Count() == 1 &&
                posts[0].GetObj("config").GetObj("risk_overrides").GetDouble("max_positions") == 9 && slots.Text == "9",
                "风控单项变更携带默认值或失败后清空输入");
            var expectedSettings = posts.Count == 1 ? posts[0].GetObj("expected_settings") : default;
            Check(expectedSettings.GetStr("venue") == "bybit" && expectedSettings.GetStr("execution_mode") == "paper" &&
                expectedSettings.GetStr("updated_at") == version && expectedSettings.EnumerateObject().Count() == 3,
                "风控参数更改缺少模拟账户、渠道与版本条件");
            posts.Clear();
            Call(page, "SaveAllAsync");
            version = "新版本";
            Approve();
            Check(posts.Count == 0 && slots.Text == "9", "确认期间配置版本变化仍提交或丢弃更改");
            version = "";
            Call(page, "DiscardSection");
            Finish(page.RefreshAsync());
            page.SelectSection("crypto-exchange");
            var address = Get<TextBox>(page, "_cryptoBaseUrlBox");
            var draft = Get<TextBox>(page, "_bybitKeyBox");
            draft.Text = "离线占位";
            Call(page, "SelectCryptoVenueCard", "okx");
            Check(Get<string>(page, "_selectedCryptoCard") == "bybit" && draft.Text == "离线占位", "浏览平台隐藏了另一渠道待保存的凭据");
            Call(page, "DiscardSection");
            Call(page, "SelectCryptoVenueCard", "okx");
            Check(!address.IsEffectivelyVisible && string.IsNullOrEmpty(draft.Text), "切换详情仍显示其他交易所网关，或撤销后凭据尚未清空");
            Call(page, "SelectCryptoVenueCard", "bybit");
            page.SelectSection("strategy");
            var unlock = Get<ToggleSwitch>(page, "_unlockAllStratChk");
            Check(!unlock.IsEnabled, "普通设置可扩大实盘策略范围");
            page.SelectSection("developer");
            var raw = Get<TextBox>(page, "_rawJsonBox");
            foreach (var invalid in new[] {
                """{"execution_mode":"live"}""", """{"risk_overrides":{"max_positions":-1}}""",
                """{"risk_overrides":{"max_positions":2.5}}""", """{"risk_overrides":{"max_positions":5,"max_positions":4}}""",
                """{"risk_overrides":{"max_positions":99}}""", """{"strategy_overrides":{"max_positions":8}}""",
                """{"risk_overrides":{"order_tif":"unknown"}}""", """{"risk_overrides":{"unknown":true}}""" })
            {
                posts.Clear();
                raw.Text = invalid;
                Call(page, "ApplyRawConfigJsonAsync");
                Approve();
                Check(posts.Count == 0 && raw.Text == invalid, "高级编辑器接受非参数配置、错组、重复字段或无效值");
            }
            raw.Text = """{"risk_overrides":{"max_positions":9,"intraday_stop_loss_pct":0.02345}}""";
            posts.Clear();
            Call(page, "ApplyRawConfigJsonAsync");
            Pump(90);
            Check(posts.Count == 0 && shell.OwnedWindows.OfType<PrismDialog>().Any(), "参数文本未核对就写入");
            Approve();
            Check(posts.Count == 1 && !posts[0].TryProp("replace_overrides", out _) &&
                posts[0].GetObj("config").GetObj("risk_overrides").EnumerateObject().Count() == 1 &&
                posts[0].GetObj("expected_settings").TryProp("updated_at", out var seen) && seen.GetString() == "",
                "有效的单项参数修改替换了其他自定义值或丢失首次安装版本");
            Call(page, "DiscardSection");
            page.SelectSection("alerts");
            posts.Clear();
            Call(page, "ClearSecretAsync", "alert_webhook_url", "提醒地址");
            Pump(90);
            Check(posts.Count == 0 && shell.OwnedWindows.OfType<PrismDialog>().Any(), "删除配置未等待确认");
            Approve();
            Check(posts.Count == 1 && posts[0].GetArr("clear_secrets").SingleOrDefault().GetString() == "alert_webhook_url" &&
                posts[0].GetObj("expected_settings").GetStr("execution_mode") == "paper", "删除凭据缺少模拟模式和目标核验");
            version = "隔离样例二";
            bool stored = false, pushed = true;
            object Snapshot() => new
            {
                config = Config(), param_specs = specs, webhook_status = new { configured = pushed },
                venue_presets = new { bybit = new { secret_fields = new[] {
                    new { key = "bybit_api_key", status = new { configured = stored } },
                } } },
            };
            var tests = new List<JsonElement>();
            offline.ChannelResponse = uri => Task.FromResult(uri.AbsolutePath == "/api/settings" ?
                JsonSerializer.Serialize(Snapshot()) : """{"ok":true,"unknown":"OFFLINE_ONLY_42"}""");
            offline.ActionResponse = (path, body) =>
            {
                if (path == "/api/test-venue") tests.Add(body.Clone());
                if (path == "/api/settings")
                {
                    posts.Add(body.Clone());
                    if (body.TryProp("clear_secrets", out _)) pushed = false;
                    else if (body.TryProp("secrets", out _)) stored = true;
                    else if (body.GetObj("config").TryProp("crypto_universe", out _)) holdings.Add("BTCUSDT");
                    version += "新";
                }
                return new() { Content = new StringContent(JsonSerializer.Serialize(new { ok = true, settings = Snapshot() })) };
            };
            Finish(page.RefreshAsync());
            posts.Clear();
            Call(page, "ClearSecretAsync", "alert_webhook_url", "提醒地址");
            Approve();
            Check(posts.Count == 1 && posts[0].EnumerateObject().Count() == 2 && !posts[0].TryProp("config", out _) &&
                !Get<JsonElement>(page, "_lastSettingsSnapshot").GetObj("webhook_status").GetBool("configured", true),
                "清除时夹带配置或成功后状态未更新");
            page.SelectSection("crypto-exchange");
            Call(page, "SelectCryptoVenueCard", "okx");
            Finish((Task)Call(page, "TestVenueAsync", "okx", true)!);
            Call(page, "SelectCryptoVenueCard", "bybit");
            Finish((Task)Call(page, "TestVenueAsync", "bybit", true)!);
            Check(tests.Count == 2 && tests[0].GetObj("config").GetStr("venue") == "okx" &&
                tests[0].GetObj("config").TryProp("venue_base_url", out var blank) && blank.GetString() == "" &&
                tests[1].GetObj("config").GetStr("venue") == "bybit" &&
                tests[1].GetObj("config").GetStr("venue_base_url") == "https://offline.invalid",
                "连接测试未指明平台、未传空网关或沿用了别的平台地址");
            posts.Clear();
            draft.Text = "离线占位";
            Finish((Task)Call(page, "TestVenueAsync", "bybit", true)!);
            Check(tests.Count == 2, "凭据未保存时冒用旧配置测试");
            var universe = Get<TextBox>(page, "_cryptoUniverseBox");
            universe.Text = "BTCUSDT";
            Call(page, "SaveAllAsync");
            Approve();
            Check(posts.Count == 1 && !posts[0].TryProp("secrets", out _) && !stored && draft.Text == "离线占位" &&
                universe.Text == "BTCUSDT", "修改配置和凭据被混发或未保留凭据草稿");
            Call(page, "SaveAllAsync");
            Approve();
            Check(posts.Count == 2 && posts[1].EnumerateObject().Count() == 2 &&
                posts[1].GetObj("secrets").EnumerateObject().Count() == 1 && stored && string.IsNullOrEmpty(draft.Text),
                "凭据未独立提交或核实后仍留在输入框");
            page.SelectSection("developer");
            Set(page, "_activeDevParamGroup", "risk");
            Call(page, "RenderDevParamGroup");
            var rows = Get<StackPanel>(page, "_devParamListSp");
            var limit = rows.GetVisualDescendants().OfType<TextBox>().FirstOrDefault(x => x.Text == "7");
            Check(limit != null, "分组参数初始值未从已保存配置读取");
            if (limit != null)
            {
                limit.Text = "12";
                var query = Get<TextBox>(page, "_devParamSearchBox");
                query.Text = "order_tif";
                Pump(55);
                query.Text = "";
                Pump(55);
                Check(rows.GetVisualDescendants().Contains(limit) && limit.Text == "12", "搜索分组参数丢失当前输入");
                posts.Clear();
                Call(page, "SaveAllAsync");
                Approve();
                Check(posts.Count == 1 && posts[0].GetObj("config").GetObj("risk_overrides").EnumerateObject().Count() == 1 &&
                    limit.Text == "12" && Get<Button>(page, "_save").IsEnabled, "分组提交夹带未改值或后端未保存时清空草稿");
                Call(page, "DiscardSection");
                Finish(page.RefreshAsync());
            }
            Finish((Task)Call(page, "RunDevApiProbeAsync", "/api/status")!);
            var output = Get<TextBox>(page, "_devProbeOutBox").Text ?? "";
            Check(output.Length > 0 && !output.Contains("OFFLINE_ONLY_42") && !output.Contains("unknown"), "诊断输出直接显示未知响应原文");
            int statusReads = 0, changes = 0;
            bool dirty = true;
            offline.ChannelResponse = uri =>
            {
                if (uri.AbsolutePath == "/api/settings") return Task.FromResult(JsonSerializer.Serialize(Snapshot()));
                if (uri.AbsolutePath != "/api/system/update-status") return Task.FromResult("{}");
                statusReads++;
                return Task.FromResult(JsonSerializer.Serialize(new
                {
                    ok = true, update_available = true, can_apply_update = !dirty, repo = "offline/sample",
                    branch = "main", configured_repo = "offline/sample", last_check_status = "ok",
                    local = new { is_git_repo = true, dirty, head_sha = "abc1234" },
                }));
            };
            offline.ActionResponse = (path, _) =>
            {
                if (path == "/api/system/update/apply") changes++;
                return new() { Content = new StringContent("{}") };
            };
            page.SelectSection("about");
            Pump(140);
            Check(statusReads >= 1 && !string.IsNullOrEmpty(Get<TextBlock>(page, "_updateStatusTxt").Text),
                "没有读取实际的更新状态接口");
            Call(page, "ApplyUpdateAsync");
            Pump(90);
            Check(changes == 0 && !shell.OwnedWindows.OfType<PrismDialog>().Any(), "有未保存改动仍请求覆盖仓库");
            dirty = false;
            Call(page, "ApplyUpdateAsync");
            Pump(160);
            Check(changes == 0 && shell.OwnedWindows.OfType<PrismDialog>().Count() == 1, $"拉取代码缺少独立确认，读取状态 {statusReads} 次");
            dirty = true;
            Approve();
            Check(changes == 0, "确认期间出现未保存改动仍请求覆盖仓库");
            var status = Get<TextBlock>(page, "_updateStatusTxt");
            Call(page, "ShowUpdateStatus", JsonSerializer.SerializeToElement(new { ok = true, last_check_status = "ok" }));
            Check(status.Text?.Contains("未发现更新") != true, "缺少更新结论却报无更新");
            Call(page, "ShowUpdateStatus", JsonSerializer.SerializeToElement(new
                { ok = true, repo = "offline/other", last_check_status = "ok", update_available = false }));
            Check(status.Text?.Contains("未发现更新") != true, "把其他仓库的结果当作当前仓库");
            Call(page, "ShowUpdateStatus", JsonSerializer.SerializeToElement(new
                { ok = true, latest_id = "", last_check_status = "ok", update_available = false }));
            Check(status.Text?.Contains("未发现更新") != true, "仓库切换后缺少对应版本仍沿用旧结果");
            int checks = 0;
            posts.Clear();
            offline.ActionResponse = (path, body) =>
            {
                if (path == "/api/system/update/check") checks++;
                if (path == "/api/settings")
                {
                    posts.Add(body.Clone());
                    var patch = body.GetObj("config");
                    minutes = (int)(patch.GetDouble("github_update_poll_minutes") ?? minutes);
                    automatic = patch.GetBool("github_update_enabled", automatic);
                    version += "新";
                }
                return new() { Content = new StringContent(JsonSerializer.Serialize(new {
                    ok = true, settings = Snapshot(), last_check_status = "ok", update_available = false })) };
            };
            var interval = Get<TextBox>(page, "_ghPollMinBox");
            Check(!interval.IsEffectivelyVisible, "关于页初始展开了更新表单");
            ClickLink("更新来源与通知");
            Pump(220);
            Check(interval.IsEffectivelyVisible, "不能按需查看更新表单");
            var enable = Get<ToggleSwitch>(page, "_ghUpdEnabledChk");
            interval.Text = "2";
            Check(!Get<Button>(page, "_save").IsEnabled && Get<TextBlock>(page, "_saveState").Text?.Contains("1440") == true,
                "更新检查周期超出服务端允许范围仍允许保存");
            interval.Text = "45";
            enable.IsChecked = false;
            Pump(60);
            Check(Get<Button>(page, "_save").IsEnabled, "有效的更新配置不能保存");
            Finish((Task)Call(page, "CheckUpdateAsync")!);
            Check(checks == 0, "编辑更新来源时误查旧配置");
            Call(page, "SaveAllAsync");
            Approve();
            Check(posts.Count == 1 && posts[0].GetObj("config").EnumerateObject().Count() == 2 &&
                minutes == 45 && !automatic && interval.Text == "45" && enable.IsChecked == false &&
                !Get<Button>(page, "_save").IsEnabled, "更新设置未按本次改动保存并回读");
            Finish((Task)Call(page, "CheckUpdateAsync")!);
            Check(checks == 1 && status.Text?.Contains("未发现更新") == true, "保存后手动检查未显示本次结果");

            void ClickLink(string title)
            {
                var button = page.GetVisualDescendants().OfType<TextBlock>()
                    .First(t => t.IsEffectivelyVisible && t.Text == title).GetVisualAncestors().OfType<Button>().First();
                button.RaiseEvent(new Avalonia.Interactivity.RoutedEventArgs(Button.ClickEvent));
            }
            var openedUrls = new List<Uri>();
            Set(page, "_launchUri", (Action<Uri>)openedUrls.Add);
            ClickLink("项目源码");
            ClickLink("问题反馈");
            ClickLink("网页版看板");
            Check(openedUrls.Select(u => u.AbsoluteUri).SequenceEqual(new[]
            {
                "https://github.com/Alan-su712/PrismQuant", "https://github.com/Alan-su712/PrismQuant/issues/new",
                new Uri(BackendEndpointService.CurrentUri, "/index.html").AbsoluteUri,
            }), "关于页链接没有指向项目源码、反馈入口和当前节点");
            Check((bool)Call(page, "OpenUrl", "file:///offline")! == false && openedUrls.Count == 3, "启动了外部文件");
            var originalAction = offline.ActionResponse;
            offline.ActionResponse = (_, _) => new() { Content = new StringContent("""{"ok":true,"session_id":"sample","authorization_url":"https://wrong.invalid/v1/oauth/authorize"}""") };
            Finish((Task)Call(page, "StartSchwabOauthAsync")!);
            Check(openedUrls.Count == 3, "嘉信登录入口接受了来源不符的链接");
            offline.ActionResponse = (_, _) => new() { Content = new StringContent("""{"ok":true,"session_id":"sample","authorization_url":"https://api.schwabapi.com/v1/oauth/authorize?state=sample","callback_url":"https://127.0.0.1"}""") };
            Finish((Task)Call(page, "StartSchwabOauthAsync")!);
            Check(openedUrls.Last().Host == "api.schwabapi.com" && Get<TextBox>(page, "_schwabCbBox").Text == "https://127.0.0.1", "登录页与节点回调地址未匹配");
            Set(page, "_launchUri", (Action<Uri>)(_ => throw new InvalidOperationException()));
            Click(Get<Button>(page, "_openLogin"));
            Pump(120);
            var retryLogin = Get<Button>(page, "_reopenLogin");
            Check(Get<TextBlock>(page, "_oauthHint").Text!.Contains("未能打开浏览器") && retryLogin.IsVisible, "浏览器失败后没有提示和重试入口");
            Set(page, "_launchUri", (Action<Uri>)openedUrls.Add);
            Click(retryLogin);
            Check(openedUrls.Count == 5 && openedUrls[^1] == openedUrls[^2], "未能重开同一次券商登录");
            offline.ActionResponse = (_, _) => new() { Content = new StringContent("""{"ok":true,"session_id":"sample","authorization_url":"https://api.schwabapi.com/v1/oauth/authorize?state=sample","callback_url":"https://127.0.0.1/"}""") };
            Click(Get<Button>(page, "_openLogin"));
            Pump(100);
            Check(openedUrls.Count == 6, "等价回调路径阻止打开登录页");
            offline.ActionResponse = originalAction;
            ClickLink("更新日志");
            ClickLink("更新日志");
            for (int i = 0; i < 50 && !shell.OwnedWindows.Any(); i++) Pump(40);
            var log = shell.OwnedWindows.SingleOrDefault();
            Check(log != null && log.GetVisualDescendants().OfType<TextBlock>().Any(t => t.Text?.Contains("更新日志") == true),
                "连续打开更新日志未显示唯一窗口");
            if (log?.GetVisualDescendants().OfType<ComboBox>().FirstOrDefault() is { } versions)
            {
                LocaleService.ApplyToTree(log);
                Pump(100);
                Check(log.GetVisualDescendants().OfType<TextBlock>().Count(t => t.Inlines?.Count > 0 &&
                    t.Bounds.Height > 0 && t.IsEffectivelyVisible) >= 4, "切换语言后更新日志正文或表格消失");
                versions.SelectedIndex = 1;
                Pump(120);
                string? versionText = (versions.SelectedItem as ComboBoxItem)?.Tag as string;
                Check(versionText != null && log.GetVisualDescendants().OfType<TextBlock>()
                    .Any(t => t.Text?.StartsWith($"[{versionText}]") == true), "切换日志版本没有切换正文");
            }
            log?.Close();
            Pump(120);
            Check(!Get<bool>(page, "_showingChangelog"), "关闭日志后无法再次打开");
            Window? Sheet(string name, string expected)
            {
                ClickLink(name);
                Pump(230);
                var sheet = shell.OwnedWindows.SingleOrDefault();
                Check(sheet?.Title == name && sheet.GetVisualDescendants().OfType<TextBlock>()
                    .Any(t => t.Text?.Contains(expected) == true && t.IsEffectivelyVisible), name + "缺少专属内容");
                return sheet;
            }
            Sheet("制作人员", "Alan Su")?.Close();
            Pump(100);
            Sheet("使用开源项目", "SkiaSharp")?.Close();
            Pump(100);
            int probes = 0;
            offline.ChannelResponse = uri => Task.FromResult(uri.AbsolutePath == "/api/settings" && probes++ == 0
                ? """{"config":{},"runtime_env":{"python_version":"3.12.8","os_platform":"Windows","logs_dir":"OFFLINE_ONLY_42"}}""" : "{}");
            var diagnostic = Sheet("环境检测", "3.12.8");
            if (diagnostic != null)
            {
                var labels = diagnostic.GetVisualDescendants().OfType<TextBlock>();
                Check(!labels.Any(t => t.Text?.Contains("OFFLINE_ONLY_42") == true), "检测页暴露了本地路径");
                diagnostic.GetVisualDescendants().OfType<Button>().Single(b => b.Content as string == "重新检测")
                    .RaiseEvent(new Avalonia.Interactivity.RoutedEventArgs(Button.ClickEvent));
                Pump(220);
                Check(probes == 2 && labels.Any(t => t.Text?.Contains("未核实") == true) &&
                    !labels.Any(t => t.Text?.Contains("3.12.8") == true), "重新检测失败仍保留旧节点状态");
                Check(interval.Text == "45" && posts.Count == 1, "环境检测覆盖设置或提交了修改");
                host.TogglePrivacyMask();
                Pump(100);
                Check(!diagnostic.IsVisible, "启用隐匿后仍显示环境面板");
                host.TogglePrivacyMask();
                Pump(100);
            }
            page.SelectSection("tradfi-broker");
            Pump(140);
            Check(Get<TextBlock>(page, "_schwabTokenStatusTxt").Text?.Contains("未能核实") == true, "嘉信缺少状态时仍在检测或误报已连接");
            offline.ChannelResponse = _ => Task.FromResult("""{"system":{"schwab_token_health":{"configured":true,"hours_remaining":12,"needs_reauth":true}}}""");
            Finish((Task)Call(page, "LoadSchwabTokenHealthAsync")!);
            Check(Get<TextBlock>(page, "_schwabTokenStatusTxt").Text?.Contains("即将到期") == true &&
                Get<ProgressBar>(page, "_schwabTokenProg").Value == 12, "嘉信即将到期与已过期混淆");

            offline.ChannelResponse = uri => Task.FromResult(uri.AbsolutePath == "/api/docs/manuals"
                ? JsonSerializer.Serialize(new { ok = true, tutorial_md = "> 引用示例\n\n- **列表文字**\n\n正文示例\n\n| 数据 |\n| --- |\n| 表内示例 |" }) : "{}");
            page.SelectSection("manuals");
            Pump(180);
            var reader = Get<PrismQuantDesktop.Controls.MarkdownViewerControl>(page, "_markdownViewer");
            LocaleService.ApplyToTree(page);
            string[] lines = reader.GetVisualDescendants().OfType<TextBlock>().Where(t => t.IsEffectivelyVisible)
                .SelectMany(t => t.Inlines?.OfType<Avalonia.Controls.Documents.Run>() ?? []).Select(r => r.Text ?? "").ToArray();
            foreach (string line in new[] { "引用示例", "列表文字", "正文示例", "表内示例" })
                Check(lines.Contains(line), "语言刷新后手册丢失" + line);
            reader.RenderMarkdown("| 单独的竖线\n\n##### 深层标题\n\n正文末行");
            Pump(80);
            Check(reader.GetVisualDescendants().OfType<TextBlock>().Any(t => t.Inlines?.OfType<Avalonia.Controls.Documents.Run>()
                .Any(r => r.Text == "正文末行") == true), "不完整表格或深层标题阻断后续正文");
            offline.ChannelResponse = _ => Task.FromResult("""{"ok":false}""");
            Finish((Task)Call(page, "LoadManualsAsync")!);
            Call(page, "SelectManualDoc", "tutorial_md");
            Check(!Get<bool>(page, "_manualsLoaded") && Get<Dictionary<string, string>>(page, "_manualDocs").Count == 0,
                "手册刷新失败后仍保留旧文档");
            int filesWritten = 0, filesRemoved = 0, revision = 1;
            bool exists = true;
            var loaded = new List<object>();
            string DirectoryJson()
            {
                loaded.Clear();
                if (exists) loaded.Add(new { id = "local_alpha", file = "local_alpha.py", updated_at = "同一时间", revision = revision == 0 ? "" : "v" + revision });
                var entries = new List<object> { new { name = "built_in", label_cn = "内置示例", is_custom = false } };
                if (exists) entries.Add(new { name = "local_alpha", label_cn = "模拟示例", is_custom = true });
                return JsonSerializer.Serialize(new { ok = true, loaded, strategies = entries });
            }
            offline.ChannelResponse = uri => Task.FromResult(uri.AbsolutePath == "/api/strategies/custom" ? DirectoryJson() : "{}");
            offline.ActionResponse = (path, body) =>
            {
                if (path == "/api/strategies/custom/upload") filesWritten++;
                if (path == "/api/strategies/custom/delete" && body.GetStr("strategy_id") == "local_alpha")
                {
                    filesRemoved++;
                    Check(body.GetObj("expected").GetStr("revision") == "v2" && body.GetObj("expected").GetStr("file") == "local_alpha.py",
                        "策略删除未提交服务器核实的文件名或版本");
                    exists = false;
                    return new() { Content = new StringContent("""{"ok":true,"deleted":"local_alpha","file":"local_alpha.py"}""") };
                }
                return new() { Content = new StringContent("""{"ok":false}""") };
            };
            page.SelectSection("strategy");
            Finish((Task)Call(page, "LoadStrategiesCatalogAsync")!);
            Pump(160);
            var catalog = Get<StackPanel>(page, "_strategyCatalogSp");
            Button[] Remove() => catalog.GetVisualDescendants().OfType<Button>().Where(b => b.Content as string == "删除").ToArray();
            Check(Remove().Length == 1 && catalog.GetVisualDescendants().OfType<TextBlock>().Any(t => t.Text == "模拟示例"),
                "未用目录的真实标识和中文名称，或把内置策略列为可删除");
            var name = Get<TextBox>(page, "_customPyNameBox");
            var strategyDraft = Get<TextBox>(page, "_customPyCodeBox");
            name.Text = "Local Alpha.py";
            strategyDraft.Text = "# 本地模拟第一版";
            var upload = (Task)Call(page, "UploadCustomStrategyAsync")!;
            Pump(140);
            Check(filesWritten == 0 && shell.OwnedWindows.OfType<PrismDialog>().Any(dialog => dialog.GetVisualDescendants()
                .OfType<TextBlock>().Any(t => t.Text?.Contains("local_alpha.py") == true && t.Text.Contains("覆盖"))),
                "导入前没有显示净化后的目标名和覆盖风险");
            strategyDraft.Text = "# 调整后的草稿";
            Approve();
            Finish(upload);
            Check(filesWritten == 0 && strategyDraft.Text == "# 调整后的草稿", "确认期间变更源码仍上传或丢失草稿");
            if (Remove().FirstOrDefault() is { } firstRemove) Click(firstRemove);
            Pump(140);
            Check(filesRemoved == 0 && shell.OwnedWindows.OfType<PrismDialog>().Any(dialog => dialog.GetVisualDescendants()
                .OfType<TextBlock>().Any(t => t.Text?.Contains("local_alpha.py") == true)), "删除前没有核对策略和文件");
            revision++;
            Approve();
            Check(filesRemoved == 0, "确认期间策略版本改变仍删除");
            if (Remove().FirstOrDefault() is { } secondRemove) Click(secondRemove);
            Approve();
            Check(filesRemoved == 1 && Remove().Length == 0, "正常确认未仅删除指定自定义策略并重读目录");
            exists = true;
            revision = 0;
            Finish((Task)Call(page, "LoadStrategiesCatalogAsync")!);
            Pump(80);
            Check(!Remove().Any(b => b.IsEnabled), "节点未提供版本时仍允许删除自定义策略");
            int authWrites = 0;
            string userId = "desktop_test";
            object Account() => new { ok = true, enabled = true, authenticated = true, tamper_locked = false,
                has_password = true, username = userId, display_name = "本地演练" };
            offline.ChannelResponse = uri => Task.FromResult(uri.AbsolutePath switch
            {
                "/api/auth/status" => JsonSerializer.Serialize(Account()),
                "/api/security/status" => JsonSerializer.Serialize(new { ok = true, vault = new { enrolled = true, @sealed = false } }),
                _ => "{}",
            });
            offline.ActionResponse = (path, _) =>
            {
                if (path == "/api/auth/setup") authWrites++;
                var reply = path == "/api/security/audit-verify" ? JsonSerializer.Serialize(new
                {
                    ok = true, audit_chain = new { verify = new { valid = true, entries_checked = 31 }, recent = new[] { "隐私记录" } },
                    host_posture = new { ok = true, score = 92, checks = new[] { new { status = "warn", files = new[] { "隐私目录" } } } },
                }) : "{}";
                return new() { Content = new StringContent(reply) };
            };
            page.SelectSection("security-vault");
            Pump(180);
            var username = Get<TextBox>(page, "_adminUserBox");
            var newPass = Get<TextBox>(page, "_adminNewPwBox");
            var repeat = Get<TextBox>(page, "_adminNewPw2Box");
            var previous = Get<TextBox>(page, "_adminCurPwBox");
            Check(username.Text == userId && Get<TextBox>(page, "_adminDisplayBox").Text == "本地演练",
                "账户页未按已登录配置回填，保存时可能覆盖管理员名称");
            newPass.Text = repeat.Text = "仅测试占位文本";
            Finish((Task)Call(page, "ChangeAdminPasswordAsync")!);
            Check(authWrites == 0, "已启用保护时缺少当前口令仍提交改密");
            Finish((Task)Call(page, "RunSecurityAuditAsync")!);
            string summary = Get<TextBlock>(page, "_secAuditTxt").Text ?? "";
            Check(summary.Contains("31") && summary.Contains("92") && !summary.Contains("隐私") && !summary.Contains("recent"),
                "安全审计未汇总，或暴露原始审计记录与目录");
            previous.Text = newPass.Text = repeat.Text = "界面验收占位";
            host.TogglePrivacyMask();
            Check(new[] { previous, newPass, repeat }.All(b => string.IsNullOrEmpty(b.Text)),
                "隐匿模式仍保留管理员输入");
            host.TogglePrivacyMask();
            Pump(110);
            previous.Text = "界面验收占位";
            page.SelectSection("overview");
            Check(string.IsNullOrEmpty(previous.Text), "离开金库页未清理验证输入");
        }
        finally
        {
            offline.ChannelResponse = null;
            offline.ActionResponse = null;
            host.ActiveTradfiVenue = initial.Stock;
            host.ActiveCryptoVenue = initial.Crypto;
        }
    }
}
