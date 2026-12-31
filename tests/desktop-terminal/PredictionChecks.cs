using System.Text.Json;
using Avalonia.Controls;
using PrismQuantDesktop;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Dialogs;
using PrismQuantDesktop.Services;
using PrismQuantDesktop.Views;

internal static partial class TerminalCheck
{
    private static string ManualMarket() => JsonSerializer.Serialize(new
    {
        ok = true, config = new { prediction_auto_enabled = false, prediction_live_enabled = false, prediction_max_stake_usd = 25 },
        ledger = new { equity_usd = 1000, cash_usd = 960, positions = Array.Empty<object>() },
        scan = new { rows = new[] { new { market_id = "one", category = "科技", question_zh = "本季度结束前，新一代航天器能否成功完成首次轨道飞行？",
            market_prob_yes = .184, calibrated_prob_yes = .184, net_edge_pct = 0, suggested_stake_usd = 0, action = "PASS",
            venue = "polymarket", condition_id = "condition", clob_token_yes = "event-yes", clob_token_no = "event-no",
            model_source = "LLM", summary_zh = "以公开发布的轨道飞行结果为准。延期至下一季度视为未达成。",
            end_date = "2099-12-31T12:00:00Z" } } }
    });

    private static void CheckPrediction(MainWindow shell, ContentControl content, Offline offline)
    {
        string sample = "{}";
        string alternate = "{}";
        var actions = new List<(string Path, JsonElement Body)>();
        string Snapshot(string id, int age = 0, bool live = false, double asks = 20, double bids = 12,
            string asset = "event-yes", int? bookAge = null, bool held = false, string side = "YES")
        {
            double t = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() / 1000.0 - age;
            double stamp = bookAge.HasValue ? t - bookAge.Value : t;
            string close = DateTimeOffset.UtcNow.AddHours(2).ToString("o");
            object Book(string token, double buy, double sell) => new
            {
                token_id = token, market = "condition", book_source = "CLOB_L2", book_verified = true, book_ts = stamp, book_received_ts = stamp,
                best_ask = sell, best_bid = buy, asks = new[] { new { price = sell, size = asks } }, bids = new[] { new { price = buy, size = bids } },
            };
            return JsonSerializer.Serialize(new
            {
                ok = true, config = new { prediction_auto_enabled = false, prediction_live_enabled = live, prediction_max_stake_usd = 10 },
                live_gate = new { single_order_cap_usd = 10 },
                ledger = new { equity_usd = 0, cash_usd = 0, brier_score = 0, positions = new object[]
                {
                    held ? new { market_id = id, side, venue = "polymarket", stake_usd = 4, shares = 10.0, clob_token_id = "event-" + side.ToLowerInvariant(),
                        condition_id = "condition", opened_utc = "2026-01-01T00:00:00Z", end_date = close }
                        : new { market_id = "p", side = "NO", stake_usd = 20 }
                },
                    settled = new[] { new { settled_utc = "2026-01-03T12:00:00Z", pnl_usd = 3 } } },
                scan = new { rows = new object[]
                {
                    new { market_id = id, question_zh = "测试甲", market_prob_yes = .45, calibrated_prob_yes = .53, net_edge_pct = 5.4,
                        venue = "polymarket", action = "BET_" + side, condition_id = "condition", book_source = "CLOB_L2", book_verified = true, book_ts = t,
                        book_received_ts = t, clob_token_yes = "event-yes", clob_token_no = "event-no", clob_depth_ok = true, clob_best_ask_yes = .46, clob_best_bid_yes = .44, suggested_stake_usd = 5,
                        clob_best_ask_no = .56, clob_best_bid_no = .54,
                        clob_book_yes = Book(asset, .44, .46), clob_book_no = Book("event-no", .54, .56), end_date = close },
                    new { market_id = "other", question_zh = "缺少模型", market_prob_yes = 0.0, action = "PASS" },
                } },
            });
        }
        string? lookup = null;
        string bookJson = "{}";
        string BookReply(string side, string id = "one", int age = 0)
        {
            var row = JsonSerializer.Deserialize<JsonElement>(Snapshot(id, bookAge: age)).GetObj("scan").GetArr("rows")[0];
            var book = row.GetObj("clob_book_" + side.ToLowerInvariant());
            return JsonSerializer.Serialize(new { ok = true, market_id = id, side, condition_id = "condition", book });
        }
        string ReadBook(Uri uri) { lookup = uri.Query; return bookJson; }
        offline.ChannelResponse = uri => Task.FromResult(uri.AbsolutePath switch
        {
            "/api/prediction/book" => ReadBook(uri),
            "/api/prediction/overview" => sample, "/api/prediction/route-a/status" => alternate, _ => "{}",
        });
        offline.ActionResponse = (path, body) =>
        {
            actions.Add((path, body));
            return new() { Content = new StringContent("""{"ok":true}""") };
        };
        try
        {
            shell.NavigateTo("prediction");
            Pump(230);
            var page = (PredictionView)content.Content!;
            bookJson = BookReply("YES", age: 8);
            var late = (Task)Call(page, "FetchBookAsync", "one", "YES", "event-yes", "condition")!;
            Finish(late);
            var reply = (System.Runtime.CompilerServices.ITuple)late.GetType().GetProperty("Result")!.GetValue(late)!;
            Check(reply[0] != null && reply[0]!.GetType().GetProperty("Fresh")!.GetValue(reply[0]) is false
                && reply[1] is string { Length: > 0 }, "迟到的报价须保留时间戳用于比较，且不得标为有效");
            bookJson = "{}";
            void Refresh() { Finish(page.RefreshAsync(false)); Pump(80); }
            string? Read(string field) => Get<TextBlock>(page, field).Text;
            bool CanEnable(string provider, bool passed, bool automatic, int limit)
            {
                var sampleGate = JsonSerializer.SerializeToElement(new
                {
                    config = new { prediction_live_enabled = false, prediction_auto_enabled = automatic,
                        prediction_live_provider = provider, prediction_max_stake_usd = limit },
                    live_gate = new { provider = "polymarket", live_unlocked = true, vault_enrolled = true, vault_unsealed = true, single_order_cap_usd = 10,
                        checks = new[] { new { id = "guard", passed } }, passed_count = 1, total_checks = 1 }
                });
                return (bool)typeof(PredictionView).GetMethod("CanArm", System.Reflection.BindingFlags.Static |
                    System.Reflection.BindingFlags.NonPublic)!.Invoke(null, [sampleGate])!;
            }
            Check(CanEnable("polymarket", true, false, 10) && !CanEnable("binance_prediction", true, false, 10)
                && !CanEnable("polymarket", false, false, 10) && !CanEnable("polymarket", true, true, 10)
                && !CanEnable("polymarket", true, false, 11), "预测实盘未校验渠道、准入明细、自动模式和上限");
            var auto = Get<Button>(page, "_btnAutoToggle");
            Refresh();
            Check(Read("_badgeClob")?.Contains("在线") != true && Read("_kEqVal")?.Contains("0.00") != true && !auto.IsEnabled,
                "没有预测数据仍显示盘口在线、默认资金或可开启自动模式");
            sample = Snapshot("one", 120);
            alternate = """{"deribit_surface":{"rows":[{"market_id":"one","question_zh":"重复记录","book_source":"CLOB_L2"}]}}""";
            Refresh();
            Check(Read("_kBrierVal") == "0.0000" && Read("_kEqVal")?.Contains("0.00") == true,
                "预测模拟真实零余额或零评分没有保留");
            var open = Get<SkiaMarketGrid>(page, "_gridOpen");
            Check(open.RowCount == 1 && !Cells(open, 0).Any(c => c.Contains("50.0") || c.Contains("+0.00")),
                "未知持仓概率或盈亏被虚构");
            Check(Get<List<ChartSeries>>(Get<LineChartControl>(page, "_ledgerPnlChart"), "_series").Count == 0,
                "单次结算被补成假的盈亏曲线");
            var events = Get<SkiaMarketGrid>(page, "_eventGrid");
            var yes = Get<Button>(page, "_yes");
            Check(events.RowCount == 2 && Cells(events, 1).Contains("0.00%") && Cells(events, 1).Count(c => c == "—") >= 2,
                "预测事件重复、零概率丢失或凭空生成模型值");
            Check(!yes.IsEnabled && !Get<Button>(page, "_preview").IsEnabled, "过时或冲突的盘口可用于模拟");
            CheckWholeRows(events, "预测列表");
            alternate = "{}";
            sample = Snapshot("one", -30, true);
            Refresh();
            Check(!auto.IsEnabled && !yes.IsEnabled, "实盘模式可直接开启预测自动交易或未来时间可操作");
            var host = Get<WorkstationHost>(shell, "_host");
            host.TogglePrivacyMask();
            Check(open.RowCount == 0 && Read("_kEqVal")?.Contains("0.00") != true, "隐匿模式仍展示预测持仓或金额");
            host.TogglePrivacyMask();
            string Fund(string snapshot) => snapshot.Replace("\"cash_usd\":0", "\"cash_usd\":32");
            sample = Fund(Snapshot("one", asks: 2));
            Refresh();
            var amount = Get<TextBox>(page, "_stake");
            amount.Text = "5";
            Check(!yes.IsEnabled, "卖盘无法覆盖模拟金额仍可买入");
            sample = Fund(Snapshot("one", asset: "event-no"));
            Refresh();
            Check(!yes.IsEnabled, "仅凭扫描顶层字段接受另一侧代币的盘口");
            sample = Fund(Snapshot("one", bookAge: 15));
            Refresh();
            Check(!yes.IsEnabled, "扫描外层时间较新掩盖了实际盘口过期");
            bookJson = BookReply("YES");
            Finish((Task)Call(page, "RefreshBookAsync", false)!);
            Check(yes.IsEnabled && lookup == "?market_id=one&side=YES", "刷新盘口没有按指定合约与方向取数，或把客户端代币传给服务");
            bookJson = BookReply("YES", "different");
            Finish((Task)Call(page, "RefreshBookAsync", false)!);
            Check(!yes.IsEnabled, "刷新取回不同事件的报价后仍沿用旧的操作资格");
            Check(Read("_orderNote")?.Contains("不匹配") == true, "盘口身份冲突被笼统报错覆盖");
            sample = Fund(Snapshot("one"));
            Refresh();
            bookJson = BookReply("NO");
            Finish((Task)Call(page, "RefreshBookAsync", false)!);
            Check(!yes.IsEnabled, "方向冲突的刷新结果回退到了原扫描价格");
            sample = Fund(Snapshot("one", held: true, side: "NO", bids: 9.99));
            Refresh();
            Call(page, "SwitchTab", "ledger");
            Set(page, "_position", Get<JsonElement>(page, "_data").GetObj("ledger").GetArr("positions")[0]);
            Call(page, "UpdateActions");
            var early = Get<Button>(page, "_btnCloseEarly");
            Check(!early.IsEnabled, "买盘缺少部分份额仍可提前退出整笔持仓");
            sample = Fund(Snapshot("one", held: true, side: "NO", bids: 10));
            Refresh();
            Check(Get<JsonElement>(page, "_position").GetStr("market_id") == "one" && open.SelectedItem != null,
                "同一持仓正常刷新后失去选中项");
            bookJson = BookReply("NO");
            Finish((Task)Call(page, "RefreshBookAsync", true)!);
            Check(lookup == "?market_id=one&side=NO", "持仓刷新借用另一方向的盘口");
            Check(early.IsEnabled, "整笔持仓足量却无法模拟平仓");
            Click(early);
            Pump(100);
            foreach (var ask in shell.OwnedWindows.OfType<PrismDialog>().ToArray()) Call(ask, "TryConfirm");
            Pump(180);
            Check(actions.Count == 1 && actions[0].Path.EndsWith("/close-early") && !actions[0].Body.TryProp("exit_prob", out _) &&
                actions[0].Body.GetObj("expected").GetStr("clob_token_id") == "event-no" &&
                actions[0].Body.GetObj("expected").GetStr("side") == "NO" && actions[0].Body.GetObj("expected").GetDouble("shares") == 10,
                "手动退出未指定已确认的份额、方向、代币，或由客户端定价");
            actions.Clear();
            Call(page, "SwitchTab", "events");
            sample = Snapshot("one").Replace("\"cash_usd\":0", "\"cash_usd\":32");
            Refresh();
            amount.Text = "11";
            Check(!yes.IsEnabled, "预测模拟订单越过单笔上限");
            amount.Text = "5";
            Check(yes.IsEnabled && !Get<Button>(page, "_no").IsEnabled, $"未按盘口、金额与方向设置操作资格  {Read("_orderNote")}");
            var preview = Get<Button>(page, "_preview");
            Click(preview);
            Pump(130);
            Check(actions.Count == 1 && actions[0].Path.EndsWith("clob-preview")
                && !actions[0].Body.TryProp("book_fetched_at_ts", out _) && actions[0].Body.GetStr("token_id") == "event-yes",
                "指定合约的预演请求夹带服务端禁止的自带盘口，或串用另一侧代币");
            actions.Clear();
            Click(yes);
            Click(yes);
            Pump(110);
            var dialogs = shell.OwnedWindows.OfType<PrismDialog>().ToArray();
            Check(dialogs.Length == 1 && actions.Count == 0, "模拟预测未逐次确认或双击打开多个对话框");
            sample = Snapshot("two");
            foreach (var dialog in dialogs) Call(dialog, "TryConfirm");
            Pump(150);
            Check(actions.Count == 0, "预测事件在确认期间更改仍执行了旧指令");
            sample = Fund(Snapshot("one", side: "NO"));
            Refresh();
            amount.Text = "5";
            var no = Get<Button>(page, "_no");
            Check(no.IsEnabled && !yes.IsEnabled && !preview.IsEnabled, "否方报价没有独立的下单与预演条件");
            Click(no);
            Pump(110);
            foreach (var ask in shell.OwnedWindows.OfType<PrismDialog>().ToArray()) Call(ask, "TryConfirm");
            Pump(180);
            Check(actions.Count == 1 && actions[0].Path.EndsWith("/paper-bet") && actions[0].Body.GetStr("side") == "NO"
                && actions[0].Body.GetObj("expected").GetStr("clob_token_id") == "event-no"
                && actions[0].Body.GetObj("expected").GetStr("condition_id") == "condition",
                "预测建仓未核对本次确认的方向与事件标识");
            actions.Clear();
            sample = "{}";
            Refresh();
            sample = ManualMarket();
            Refresh();
            Check(Get<Button>(page, "_refreshEntry").IsEnabled && amount.Text == "5.00",
                "观察事件因无模型方向或建议为零而无法手动取价");
            foreach (string side in new[] { "YES", "NO" })
            {
                var choose = Get<Button>(page, side == "YES" ? "_chooseYes" : "_chooseNo");
                bookJson = BookReply(side == "YES" ? "NO" : "YES");
                Click(choose);
                Pump(120);
                Check(!yes.IsEnabled && !no.IsEnabled && actions.Count == 0, "手动选向接受了反向盘口");
                bookJson = BookReply(side);
                Check(choose.IsEnabled, "无信号事件的手动方向不可选");
                Click(choose);
                Pump(140);
                var submit = side == "YES" ? yes : no;
                Check(lookup == $"?market_id=one&side={side}" && submit.IsEnabled &&
                    !(side == "YES" ? no : yes).IsEnabled && !preview.IsEnabled && actions.Count == 0,
                    "手动选向没有独立核对同侧盘口");
                Click(submit);
                Pump(120);
                var dialog = shell.OwnedWindows.OfType<PrismDialog>().Single();
                Check(actions.Count == 0, "未确认即写入模拟账本");
                if (side == "YES")
                {
                    Pump(5100);
                    bookJson = BookReply(side);
                    lookup = null;
                }
                Call(dialog, "TryConfirm");
                Pump(200);
                Check(lookup == $"?market_id=one&side={side}" && actions.Count == 1 && actions[0].Path.EndsWith("/paper-bet") &&
                    actions[0].Body.GetStr("side") == side && actions[0].Body.GetDouble("stake_usd") == 5 &&
                    actions[0].Body.GetObj("expected").GetStr("clob_token_id") == "event-" + side.ToLowerInvariant(),
                    "观察事件的模拟请求方向、合约或金额有误");
                actions.Clear();
            }
            sample = "{}";
            Refresh();
            Check(open.RowCount == 0 && events.RowCount == 0 && !auto.IsEnabled && !yes.IsEnabled,
                "断开数据后保留预测持仓或操作资格");
        }
        finally { offline.ChannelResponse = null; offline.ActionResponse = null; }
    }
}
