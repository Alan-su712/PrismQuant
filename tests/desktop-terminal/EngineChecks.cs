using System.Text.Json;
using Avalonia.Controls;
using Avalonia.VisualTree;
using PrismQuantDesktop;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Dialogs;
using PrismQuantDesktop.Services;
using PrismQuantDesktop.Views;

internal static partial class TerminalCheck
{
    private static void CheckEngine(MainWindow shell, ContentControl content, Offline offline)
    {
        var host = Get<WorkstationHost>(shell, "_host");
        var initial = (Stock: host.ActiveTradfiVenue, Crypto: host.ActiveCryptoVenue);
        bool empty = true, live = false, wrong = false;
        int writes = offline.OtherWrites;
        host.ActiveTradfiVenue = "schwab";
        host.ActiveCryptoVenue = "bybit";
        offline.ChannelResponse = uri =>
        {
            if (empty) return Task.FromResult("{}");
            string mode = live ? "live" : "paper";
            string venue = wrong ? "ibkr" : "schwab";
            return Task.FromResult(uri.AbsolutePath switch
            {
                "/api/status" => JsonSerializer.Serialize(new
                {
                    system = new { venue, active_domain = "tradfi", execution_mode = mode }, kill_switch = false,
                    paper_ledger = new { equity = 104.81, positions = new { ABC = new { qty = 7, avg_price = 4 } },
                        equity_curve = new[] { new { equity = 120.0 }, new { equity = 104.81 } } },
                    live_ledger = new { equity = 0, cash = 0 },
                }),
                "/api/strategies" => """{"strategies":[{"name":"preview","label_cn":"预览组合","paper_only":true,"universe":["ABC"]}]}""",
                "/api/settings" => JsonSerializer.Serialize(new { config = new { venue, execution_mode = mode, strategy_mode = "base", live_auto_trade_enabled = live } }),
                "/api/research/arena/status" => """{"entries":[{"slot_id":"s0","label_cn":"候选策略","z_score":2.1,"step_count":8}]}""",
                "/api/crypto/omni" => """{"venue":"binance","account":{"equity_usd":56892},"alpha_x":{"equity_usd":56892}}""",
                _ => "{}",
            });
        };
        try
        {
            shell.NavigateTo("engine");
            Pump(240);
            var page = (QuantEngineView)content.Content!;
            string? Label(string field) => Get<TextBlock>(page, field).Text;
            void Refresh() { Finish(page.RefreshAsync(false)); Pump(80); }
            var activate = Get<Button>(page, "_btnActivate");
            var positions = Get<SkiaMarketGrid>(page, "_posGrid");
            var curve = Get<LineChartControl>(page, "_eqChart");
            var catalog = Get<SkiaMarketGrid>(page, "_stratGrid");
            Refresh();
            var authorization = Get<Button>(page, "_live");
            Check(!Get<Border>(authorization, "_track").IsVisible, "缺少配置时把量化实盘画成了关闭");
            Check(Label("_kRkTitle")?.Contains("正常") != true && Label("_kPmTitle")?.Contains("巡检") != true && !activate.IsEnabled,
                "空状态被解读为风控正常、预测正在巡检或可切换策略");
            empty = false;
            Refresh();
            Check(Label("_kCrTitle")?.Contains("56") != true, "引擎展示了其他交易所的资金");
            Check(positions.RowCount == 1 && !Cells(positions, 0).Contains("+0.00") && Get<List<ChartSeries>>(curve, "_series").Count == 1,
                "引擎模拟账本被忽略或未知浮盈被改成零");
            Check(catalog.RowCount == 2 && !Cells(catalog, 1).Contains("6仓"), "影子策略展示了虚构的持仓上限");
            CheckWholeRows(catalog, "策略库");
            Get<TextBox>(page, "_searchBox").Text = "预览组合";
            Pump(90);
            Check(activate.IsEnabled, "同账户模拟策略无法进入确认流程");
            if (activate.IsEnabled)
            {
                Click(activate);
                Click(activate);
                Pump(130);
                var dialogs = shell.OwnedWindows.OfType<PrismDialog>().ToArray();
                Check(dialogs.Length == 1 && writes == offline.OtherWrites, "策略切换未等待确认或重复打开了弹窗");
                live = true;
                foreach (var dialog in dialogs) Call(dialog, "TryConfirm");
                Pump(180);
                Check(writes == offline.OtherWrites, "确认期间改为实盘仍然保存了策略");
            }
            live = true;
            Refresh();
            Check(authorization.IsEffectivelyVisible && Get<TextBlock>(authorization, "_label").Text?.Contains("已授权") == true,
                "引擎未标明已获授权的节点");
            Check(!activate.IsEnabled && positions.RowCount == 0 && Get<List<ChartSeries>>(curve, "_series").Count == 0,
                "实盘沿用了模拟仓位、净值曲线或快捷切换");
            live = false;
            Refresh();
            host.TogglePrivacyMask();
            Check(positions.RowCount == 0 && Get<List<ChartSeries>>(curve, "_series").Count == 0, "引擎隐匿后仍显示持仓或账户曲线");
            host.TogglePrivacyMask();
            int changes = 0;
            offline.ActionResponse = (path, body) =>
            {
                changes++;
                var expected = body.GetObj("expected");
                Check(path == "/api/settings" && expected.GetStr("venue") == "schwab" && expected.GetStr("execution_mode") == "paper"
                    && expected.GetStr("strategy_mode") == "base" && body.GetObj("config").GetStr("strategy_mode") == "preview"
                    && body.GetObj("config").EnumerateObject().Count() == 1, "切换策略缺少原配置校验或覆盖了无关设置");
                return new(System.Net.HttpStatusCode.Conflict) { Content = new StringContent("""{"ok":false,"code":"SETTINGS_CONFLICT"}""") };
            };
            Click(activate);
            Pump(100);
            foreach (var dialog in shell.OwnedWindows.OfType<PrismDialog>().ToArray()) Call(dialog, "TryConfirm");
            Pump(180);
            Check(changes == 1, "策略变更发生冲突后无条件重试，或确认未生效");
            wrong = true;
            Refresh();
            Check(!activate.IsEnabled && positions.RowCount == 0, "错账户仍展示仓位或允许切换策略");
            empty = true;
            Refresh();
            Check(catalog.RowCount == 0 && !activate.IsEnabled && Label("_inspTitle") != "预览组合", "策略已失效仍保留可操作的旧记录");
        }
        finally
        {
            offline.ActionResponse = null;
            offline.ChannelResponse = null;
            host.ActiveTradfiVenue = initial.Stock;
            host.ActiveCryptoVenue = initial.Crypto;
        }
    }
}
