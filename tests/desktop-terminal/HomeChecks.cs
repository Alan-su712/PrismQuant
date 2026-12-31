using System.Reflection;
using System.Text.Json;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Input;
using Avalonia.VisualTree;
using PrismQuantDesktop;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Dialogs;
using PrismQuantDesktop.Services;
using PrismQuantDesktop.Views;

internal static partial class TerminalCheck
{
    private static void CheckHome(MainWindow shell, HomeView page, Offline offline)
    {
        var host = Get<WorkstationHost>(shell, "_host");
        string? Label(string key) => Get<TextBlock>(page, key).Text;
        var actions = new List<(string Path, JsonElement Body)>();
        bool wrong = true, paused = true, live = false;
        offline.ChannelResponse = uri =>
        {
            string mode = live ? "live" : "paper";
            var venue = wrong ? "ibkr" : "schwab";
            string data = uri.AbsolutePath switch
            {
                "/api/status" when uri.Query.Contains("venue=schwab") => JsonSerializer.Serialize(new
                {
                    system = new { venue, execution_mode = mode, active_domain = "tradfi" }, kill_switch = false,
                    status = new { mode, equity = 2345, cash = 0, running = false },
                    paper_ledger = new { equity = 2345, cash = 0, positions = new { XYZ = new { qty = 3, avg_price = 10, last_price = 11 } } },
                    h19_watchlist = new { holdings = new[] { new { symbol = "ABC" } } },
                }),
                "/api/crypto/omni" => """{"venue":"bybit","alpha_x":{"equity_usd":4567}}""",
                "/api/autopilot/center" => JsonSerializer.Serialize(new
                {
                    ok = true, running = true, global_paused = false, domain_paused_map = new { tradfi = paused, crypto = false },
                    jobs = new[] { new { id = "tradfi_h19_watchlist", domain = "tradfi", running = false, enabled = true } },
                }),
                "/api/settings" => JsonSerializer.Serialize(new { config = new { venue, execution_mode = mode, live_auto_trade_enabled = live } }),
                "/api/realtime/mtm" => """{"quotes":{"QQQ":{"price":107},"XLV":{"price":36,"change_pct":0}}}""",
                _ => "{}",
            };
            return Task.FromResult(data);
        };
        offline.ActionResponse = (path, body) =>
        {
            actions.Add((path, body));
            return new() { Content = new StringContent("""{"ok":true,"domain":"tradfi","domain_paused":false}""") };
        };
        var sample = JsonSerializer.SerializeToElement(new { system = new { venue = "schwab", execution_mode = "paper" },
            status = new { equity = 999.5, cash = 0 } });
        var keys = new[] { "home_status_tradfi_v1", "settings_v1", "api_get_mock|/api/status", "snap_v2_tradfi_schwab_NVDA_1h_paper" };
        try
        {
            foreach (var key in keys) DesktopCacheService.Set(key, sample);
            Set(page, "_homeHydratedOnce", false);
            page.HydrateFromCacheSync();
            Check(Label("_txtEquity")?.Contains("999") != true, "首页用旧共享缓存提前还原了账户");
            Finish(page.RefreshAsync());
            Pump(200);
            var chart = Get<LineChartControl>(page, "_equityChart");
            Check(chart.Bounds.Width >= page.Bounds.Width * 0.6 && chart.Bounds.Height >= page.Bounds.Height * 0.38,
                "小窗主图未获得足够的宽高");
            var authorization = Get<Button>(page, "_live");
            Check(authorization.IsEffectivelyVisible && Get<Border>(authorization, "_track").IsVisible,
                "总览未显示量化实盘授权开关");
            var track = Get<Border>(authorization, "_track");
            var center = track.TranslatePoint(new Point(track.Bounds.Width / 2, track.Bounds.Height / 2), shell);
            var hit = center is {} pt ? shell.InputHitTest(pt) as Visual : null;
            Check(hit == authorization || hit?.GetVisualAncestors().Contains(authorization) == true, $"授权开关没有命中按钮 {center} {hit?.GetType().Name}");
            Click(authorization);
            Click(authorization);
            Pump(180);
            var authDialogs = shell.OwnedWindows.OfType<ExecutionModeWindow>().ToArray();
            Check(authDialogs.Length == 1 && actions.Count == 0, "重复点击总览授权开关未限定为单一核对窗口");
            foreach (var modal in authDialogs) modal.Close();
            Pump(120);
            var diskPath = typeof(DesktopCacheService).GetMethod("KeyToPath", BindingFlags.NonPublic | BindingFlags.Static)!;
            Check(keys.All(key => !File.Exists((string)diskPath.Invoke(null, [key])!)), "账户、设置或带账户快照被写入普通磁盘缓存");
            Check(Label("_txtEquity") == "--" && Label("_stCryptoVal") == "--", "首页显示了不匹配的账户域");
            wrong = false;
            Finish(page.RefreshAsync());
            Check(Label("_txtEquity") == "$2,345.00" && Label("_txtCash") == "$0.00", "首页匹配账户的资金与真实零值缺失");
            var signals = Get<SkiaMarketGrid>(page, "_gridSig");
            Check(signals.RowCount == 1 && Cells(signals, 0)[2] == "—", "缺失因子评分虚构成零");
            host.TogglePrivacyMask();
            Check(Get<SkiaMarketGrid>(page, "_gridPos").RowCount == 0 && Label("_rkExp") == "--", "隐匿账户后持仓或仓位比例仍可读取");
            host.TogglePrivacyMask();

            Button? Action(string name) => page.GetVisualDescendants().OfType<Button>().FirstOrDefault(b => b.Content as string == name);
            var resume = Action("恢复调度") ?? Action("恢复引擎");
            Check(resume?.IsEnabled == true, "当前分区暂停后无法按分区恢复");
            if (resume == null) return;
            Click(resume);
            Click(resume);
            Pump(110);
            var dialogs = shell.OwnedWindows.OfType<PrismDialog>().ToArray();
            Check(dialogs.Length == 1 && actions.Count == 0, "恢复任务直接解除了急停或绕过确认");
            live = true;
            foreach (var dialog in dialogs) Call(dialog, "TryConfirm");
            Pump(180);
            Check(actions.Count == 0, "转实盘后仍按原确认恢复调度");
            live = false;
            Finish(page.RefreshAsync());
            Click(resume);
            Pump(120);
            foreach (var dialog in shell.OwnedWindows.OfType<PrismDialog>().ToArray()) Call(dialog, "TryConfirm");
            Pump(200);
            Check(actions.Count == 1 && actions[0].Path == "/api/autopilot/control" &&
                actions[0].Body.GetStr("action") == "resume_domain" && actions[0].Body.GetStr("domain") == "tradfi" &&
                actions[0].Body.GetPathStr("", "expected", "venue") == "schwab" &&
                actions[0].Body.GetPathStr("", "expected", "execution_mode") == "paper",
                "恢复调度没有限定在当前分区");
            paused = false;
            live = true;
            Finish(page.RefreshAsync());
            Check(!resume.IsEnabled && Label("_txtEquity") == "--", "无实盘账户仍显示模拟额或允许快捷启动");

            bool active = true, array = false, scanOk = true, flat = false;
            var scanTime = DateTimeOffset.UtcNow.AddMinutes(-8);
            string owner = "binance", execution = "paper";
            offline.ChannelResponse = uri => Task.FromResult(uri.AbsolutePath switch
            {
                "/api/settings" => JsonSerializer.Serialize(new { config = new { venue = active ? "binance" : "schwab", execution_mode = execution } }),
                "/api/status" => JsonSerializer.Serialize(new { system = new { venue = uri.Query.Contains("venue=binance") ? "binance" : "schwab",
                    execution_mode = execution }, account_source = "unavailable" }),
                "/api/crypto/omni" => JsonSerializer.Serialize(new
                {
                    venue = "binance", config = new { venue = "binance", execution_mode = execution },
                    alpha_x = new { venue = owner, execution_mode = "paper", equity_usd = 4321, available_balance_usd = 0,
                        strategy_mode = "meta_carry_4h", updated_utc = DateTimeOffset.UtcNow,
                        meta_carry_meta = new { updated_utc = scanTime, interval = "4h" },
                        meta_carry_summary = new { ok = scanOk, symbols_evaluated = 10, target_count = flat ? 0 : 1, pending_count = 0 },
                        closed_trades = array ? new[] { new { symbol = "ETHUSDT", side = "LONG", quantity = 2, exit_price = 110,
                            notional_usd = 202, exit_notional_usd = 320, partial_exit_notional_usd = 100, closed_utc = scanTime } } : null,
                        initial_capital_usd = 4000, equity_curve = new[] { new { equity = 4000 }, new { equity = 4321 } },
                        positions = flat ? (object)new { } : array ? (object)new[] { new { symbol = "BTCUSDT", qty = 1, side = "SHORT", mark_price = 110, entry_price = 100 } } : new { BTCUSDT = new { qty = 1, side = "SHORT", mark_price = 110, entry_price = 100 } } }
                }),
                _ => "{}",
            });
            Finish((Task)Call(shell, "SyncInitialVenueConfigAsync")!);
            using var startup = new HomeView(host);
            Finish(startup.RefreshAsync());
            string? StartLabel(string key) => Get<TextBlock>(startup, key).Text;
            Check(Get<bool>(startup, "_isCryptoMode") && StartLabel("_txtMode") == "永续模拟",
                "配置为加密渠道时首页仍停在无账本的美股");
            Click(Get<Button>(startup, "_btnCrypto"));
            Finish(startup.RefreshAsync());
            Pump(350);
            Check(StartLabel("_txtEquity") == "$4,321.00" && StartLabel("_txtCash") == "$0.00" &&
                Get<List<double>>(startup, "_values").Count == 2 && Get<SkiaMarketGrid>(startup, "_gridPos").RowCount == 1,
                "首页没有读取同渠道的永续模拟净值、零余额、曲线和持仓");
            Check(StartLabel("_txtRun")!.Contains("滞后") && StartLabel("_stCryptoBadge")!.Contains("滞后"),
                "账本时间掩盖了八分钟前的策略计算");
            scanTime = DateTimeOffset.UtcNow.AddSeconds(-3);
            scanOk = false;
            Finish(startup.RefreshAsync());
            Check(StartLabel("_txtRun") == "计算失败", "本轮计算失败仍显示正常");
            scanOk = true;
            scanTime = DateTimeOffset.UtcNow.AddMinutes(10);
            Finish(startup.RefreshAsync());
            Check(StartLabel("_txtRun") == "时间待核", "未来计算时间被当作有效");
            scanTime = DateTimeOffset.UtcNow.AddSeconds(-5);
            array = true;
            Finish(startup.RefreshAsync());
            Check(StartLabel("_txtRun") is { Length: 8 } clock && clock.EndsWith(scanTime.ToString(":ss")),
                "恢复后的计算时间没有跟随新持仓刷新");
            var trades = Get<SkiaMarketGrid>(startup, "_gridFills");
            Check(trades.RowCount == 1 && Cells(trades, 0)[1] == "ETHUSDT" && Cells(trades, 0)[2] == "平多" &&
                Cells(trades, 0)[4] == "$220.00", "换仓后首页缺少平仓记录，或重复计入此前的部分平仓");
            var grid = Get<SkiaMarketGrid>(startup, "_gridPos");
            Check(grid.RowCount == 1 && Cells(grid, 0)[1] == "-1" && Cells(grid, 0)[5].StartsWith("-10"),
                "数组格式的永续空仓未显示或盈亏方向错误");
            flat = true;
            Finish(startup.RefreshAsync());
            Check(grid.RowCount == 0 && grid.EmptyText.Contains("未达") && grid.EmptyText.Contains("10"), "首页换仓后没有说明空仓原因");
            scanTime = DateTimeOffset.UtcNow.AddMinutes(-8);
            Finish(startup.RefreshAsync());
            Check(!grid.EmptyText.Contains("未达"), "把过期信号当成了当前空仓原因");
            flat = false;
            HomeLayoutService.Current.CryptoSource = "live";
            try
            {
                Finish(startup.RefreshAsync());
                Check(StartLabel("_txtEquity") == "--" && trades.RowCount == 0, "现货实盘误用合约模拟账本");
            }
            finally { HomeLayoutService.Current.CryptoSource = "auto"; }
            owner = "bybit";
            Finish(startup.RefreshAsync());
            Check(StartLabel("_txtEquity") == "--", "错源永续模拟账本污染首页");
            Check(StartLabel("_stCryptoVal") == "--" && trades.RowCount == 0, "错源模拟金额或平仓仍保留在首页");
            owner = "binance";
            execution = "live";
            Finish(startup.RefreshAsync());
            Check(StartLabel("_txtEquity") == "--", "实盘配置错误显示永续模拟资产");
            Check(StartLabel("_stCryptoVal") == "--" && trades.RowCount == 0, "实盘下永续模拟卡片残留旧账本");
            Click(Get<Button>(startup, "_btnTradfi"));
            Finish(startup.RefreshAsync());
            Check(!Get<bool>(startup, "_isCryptoMode") && StartLabel("_txtMode") == "无匹配账本" &&
                !Get<ProgressBar>(startup, "_pbDd").IsVisible, "手动选择被覆盖或缺账本仍显示待同步与空风险横线");
            var previous = offline.ChannelResponse;
            string source = "schwab";
            bool legacy = false;
            offline.ChannelResponse = uri => uri.AbsolutePath == "/api/status" && uri.Query.Contains("venue=schwab")
                ? Task.FromResult(legacy ? """{"account_source":"unavailable","system":{"venue":"schwab"},"risk_radar":null}""" : BrokerSample(source))
                : previous!(uri);
            Finish(startup.RefreshAsync());
            Check(StartLabel("_txtEquity") == "$3,201.00" && StartLabel("_txtCash") == "$0.00" &&
                StartLabel("_txtMode") == "实盘只读" && grid.RowCount == 1, "独立券商快照被缺失的策略账本吞掉");
            Check(Get<List<double>>(startup, "_values").SequenceEqual(new[] { 3201d }) && Get<LineChartControl>(startup, "_equityChart").IsVisible,
                "首次快照没有显示为单个净值点");
            Call(startup, "UpdateLatencyBadge");
            Check(StartLabel("_txtLatency")?.Contains("券商") == true, "首页美股延迟未区分券商与引擎");
            var layout = HomeLayoutService.Current;
            try
            {
                layout.StockSource = "paper";
                Finish(startup.RefreshAsync());
                Check(StartLabel("_txtEquity") == "--" && grid.RowCount == 0 && !Get<Button>(startup, "_readBroker").IsVisible,
                    "仅模拟盘仍显示券商金额或读取入口");
                var brokerRead = offline.ChannelResponse;
                string paperVenue = "schwab";
                offline.ChannelResponse = uri => uri.AbsolutePath == "/api/terminal/book-trades" && !uri.Query.Contains("mode=")
                    ? Task.FromResult(JsonSerializer.Serialize(new { ok = true, account_source = "paper",
                        book = new { market = "tradfi", symbol = "SPY", venue = paperVenue, product_type = "equity", healthy = true, feed_source = "schwab_l1_live" },
                        account = new { market = "tradfi", mode = "paper", equity = 1203, cash_available = 1103,
                            positions = new[] { new { symbol = "SPY", quantity = 1, mark_price = 100 } } } }))
                    : brokerRead!(uri);
                Finish(startup.RefreshAsync());
                Check(StartLabel("_txtEquity") == "$1,203.00" && grid.RowCount == 1, "缺少策略账本时未读取嘉信终端模拟账户");
                paperVenue = "ibkr";
                Finish(startup.RefreshAsync());
                Check(StartLabel("_txtEquity") == "--" && grid.RowCount == 0, "错源模拟账户未清空");
                offline.ChannelResponse = brokerRead;
                layout.StockSource = "live";
                Finish(startup.RefreshAsync());
                Check(StartLabel("_txtEquity") == "$3,201.00" && grid.RowCount == 1, "实盘只读没有恢复券商数据");
            }
            finally { layout.StockSource = "auto"; }
            legacy = true;
            Finish(startup.RefreshAsync());
            var previousAction = offline.ActionResponse;
            bool explicitVenue = false;
            offline.ActionResponse = (path, body) =>
            {
                explicitVenue = path == "/api/refresh-radar" && body.GetStr("venue") == source && !body.GetBool("include_8k");
                return new() { Content = new StringContent(BrokerSample(source)) };
            };
            Finish((Task)Call(startup, "ReadBrokerAsync")!);
            offline.ActionResponse = previousAction;
            Finish(startup.RefreshAsync());
            Check(explicitVenue && StartLabel("_txtEquity") == "$3,201.00" && grid.RowCount == 1, "旧节点轮询清掉了手动读取的快照");
            legacy = false;
            source = "ibkr";
            Finish(startup.RefreshAsync());
            Check(StartLabel("_txtEquity") == "--" && grid.RowCount == 0, "其他券商快照被误用");
            int refreshCount = 0;
            offline.ChannelResponse = uri => uri.Query.Contains("venue=schwab")
                ? Task.FromResult("""{"account_source":"unavailable","system":{"venue":"schwab","schwab_token_health":{"configured":true,"hours_remaining":80,"needs_reauth":false}},"risk_radar":null}""")
                : previous!(uri);
            offline.ActionResponse = (path, body) =>
            {
                if (path == "/api/refresh-radar" && body.GetStr("venue") == "schwab") refreshCount++;
                return new() { Content = new StringContent(BrokerSample("schwab")) };
            };
            Finish(startup.RefreshAsync());
            Pump(250);
            Finish(startup.RefreshAsync());
            Check(refreshCount == 1 && grid.RowCount == 1 && StartLabel("_txtMode") == "实盘只读",
                "已授权的嘉信理财未自动读取独立持仓，或后台重复调用券商");
            string health = "expired";
            offline.ChannelResponse = uri => uri.Query.Contains("venue=schwab")
                ? Task.FromResult(System.Text.Json.JsonSerializer.Serialize(new { account_source = "unavailable",
                    system = new { venue = "schwab", schwab_token_health = new { configured = true, status = health,
                        hours_remaining = health == "expired" ? -1 : 8, needs_reauth = true } } }))
                : previous!(uri);
            Call(startup, "ResetAccounts");
            Finish(startup.RefreshAsync());
            Check(grid.RowCount == 0 && refreshCount == 1, "嘉信授权过期后仍展示旧仓位或自动请求");
            health = "expiring_soon";
            Finish(startup.RefreshAsync());
            Pump(250);
            Check(grid.RowCount == 1 && refreshCount == 2, "提前续期提醒被当成授权过期");
            offline.ActionResponse = previousAction;
            offline.ChannelResponse = previous;
            active = false;
            Finish((Task)Call(shell, "SyncInitialVenueConfigAsync")!);
        }
        finally { offline.ChannelResponse = null; offline.ActionResponse = null; }
    }

    private static string BrokerSample(string source) => JsonSerializer.Serialize(new
    {
        ok = true, account_source = "unavailable", system = new { venue = "schwab" },
        risk_radar = new { venue = source, market_track = "us_equity", read_only = true, generated_utc = DateTimeOffset.UtcNow,
            account = new { liquidation_value_usd = 3201, cash_balance_usd = 0, total_open_pnl_pct = 1.69 },
            positions = new[] { new { symbol = "SPY", quantity = 2, market_value_usd = 600, last_price = 300, avg_price = 295, open_pnl_usd = 10 } } }
    });
}
