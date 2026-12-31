using System.Globalization;
using System.Text.Json;
using Avalonia.Controls;
using PrismQuantDesktop.Dialogs;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Views;

public sealed partial class PredictionView
{
    private static bool Same(JsonElement a, JsonElement b) => a.ValueKind == JsonValueKind.Object &&
        b.ValueKind == JsonValueKind.Object && JsonElement.DeepEquals(a, b);

    private static bool Inactive(JsonElement config) => Flag(config, "prediction_auto_enabled") == false &&
        Flag(config, "prediction_live_enabled") == false;

    private static double? Limit(JsonElement config) => config.GetDouble("prediction_max_stake_usd");

    private bool Amount(TextBox input, out double value)
    {
        bool valid = double.TryParse(input.Text?.Trim(), NumberStyles.AllowDecimalPoint,
            CultureInfo.InvariantCulture, out value) && double.IsFinite(value) && Math.Round(value, 2) == value;
        return valid && value > .50 && value <= Limit(Config);
    }

    private void UpdateActions()
    {
        bool visible = Current && !_busy && !_host.PrivacyMasked;
        _venueButton.IsEnabled = !_busy;
        _access.IsEnabled = visible;
        _otp.IsVisible = _confirmLive.IsVisible = _acceptLive.IsVisible = Flag(Config, "prediction_live_enabled") != true;
        bool? auto = Flag(Config, "prediction_auto_enabled");
        _btnAutoToggle.Content = auto switch { true => "暂停自动模式", false => "开启自动模拟", _ => "自动模式待核实" };
        _btnAutoToggle.IsEnabled = Current && !_busy && (auto == true || visible && Inactive(Config));
        _archive.IsEnabled = _reset.IsEnabled = visible && Inactive(Config) && Ledger.GetDouble("equity_usd").HasValue &&
            Config.GetDouble("prediction_paper_capital_usd") > 0;
        UpdateExit(visible);
        _basket.IsEnabled = visible && CanSimulateBasket(_opportunity) && Amount(_basketStake, out double cost) &&
            cost is >= 5 and <= 200 && cost <= _opportunity.GetDouble("capacity_usd") && cost <= Ledger.GetDouble("cash_usd");
        _best.IsEnabled = _topEvent != null;
        var ev = _selected;
        var yesBook = EntryBook("YES");
        var noBook = EntryBook("NO");
        DisplayBook(_yesBook, _entrySide == "YES" ? yesBook : _yesPreview ?? yesBook);
        DisplayBook(_noBook, _entrySide == "NO" ? noBook : _noPreview ?? noBook);
        var selectedBook = _entrySide == "YES" ? yesBook : noBook;
        bool valid = Amount(_stake, out double stake);
        var cash = Ledger.GetDouble("cash_usd");
        bool liveOff = Flag(Config, "prediction_live_enabled") is false;
        bool active = ev != null && PredictionEvent.NotExpired(ev.Row);
        bool held = ev != null && Ledger.GetArr("positions").Any(p => p.GetStr("market_id") == ev.Id);
        bool eligible = !_binancePaper && visible && liveOff && active && !held;
        _chooseYes.IsEnabled = eligible && ev!.CanQuote("YES");
        _chooseNo.IsEnabled = eligible && ev!.CanQuote("NO");
        UiFactory.SetExclusiveClass(_chooseYes, "seg-active", "seg", _entrySide == "YES");
        UiFactory.SetExclusiveClass(_chooseNo, "seg-active", "seg", _entrySide == "NO");
        bool ready = ev != null && Tradable(ev, _entrySide, stake);
        bool allowed = eligible && valid && stake <= cash && ready;
        bool quote = active && ev!.CanQuote(_entrySide);
        _refreshEntry.IsEnabled = visible && quote;
        bool polling = _host.PublicStreamsEnabled && _activeTab == "events" && quote;
        _quoteOrder.IsVisible = quote && !polling && (selectedBook?.Fresh != true || !_entryRequested && ev?.Side != _entrySide);
        _quoteOrder.IsEnabled = eligible && quote;
        _quoteOrder.Content = _busy ? "正在核对…" : $"获取「{Side(_entrySide)}」最新盘口";
        _yes.IsVisible = ev != null && !_quoteOrder.IsVisible && _entrySide == "YES";
        _no.IsVisible = ev != null && !_quoteOrder.IsVisible && _entrySide == "NO";
        _yes.IsEnabled = allowed && _yes.IsVisible;
        _no.IsEnabled = allowed && _no.IsVisible;
        _preview.IsVisible = _preview.IsEnabled = visible && valid && ready && ev is { Side: "YES", FromScan: true } &&
            _entrySide == "YES" && stake >= 1 && stake <= _data.GetObj("live_gate").GetDouble("single_order_cap_usd");
        _stake.IsEnabled = visible && ev != null;
        _basketStake.IsEnabled = visible;
        _budget.Text = _host.PrivacyMasked ? "已隐匿" : $"可用 {Money(cash)}   ·   单笔上限 {Money(Limit(Config))}";
        _estimate.IsVisible = !_host.PrivacyMasked && valid && selectedBook is { Fresh: true, Ask: > 0 };
        _estimate.Text = _estimate.IsVisible
            ? $"卖一 {Prob(selectedBook!.Ask)}   ·   按卖一约 {stake / selectedBook.Ask:0.##} 份（未扣费用）" : "";
        _orderNote.Text = _host.PrivacyMasked ? "已隐匿账户" : _busy ? "正在核对，请稍候" :
            ev == null ? "请先选择事件" : ev.Conflict ? "同一事件有多条记录，请重新扫描" :
            !liveOff ? "预测实盘关闭后才可手动模拟" : !active ? "合约已截止或时间不明" :
            held ? "该事件已持仓，请在模拟账本查看" :
            !quote ? "缺少可核对的合约标识或仅供研究，请重新扫描" :
            !(cash > .50) ? "模拟余额不足或不可用" :
            !valid ? $"请输入大于 $0.50 且不超过 {Money(Limit(Config))} 的金额，最多两位小数" :
            stake > cash ? "模拟余额不足，请降低金额" :
            _binancePaper ? "模拟盘使用币安预测，请切换到币安事件。" :
            polling && selectedBook?.Fresh != true ? _entryProblem.Length > 0 ? _entryProblem : "正在更新盘口…" :
            selectedBook == null || !_entryRequested && ev.Side != _entrySide ? _entryRequested ? (_entryProblem.Length > 0 ? _entryProblem : "请重新获取当前方向的盘口") :
                "点击「是」或「否」获取报价，确认后才写入模拟账本" :
            !selectedBook.Fresh ? "报价已过期，请重新取价" :
            ev.Row.GetBool("is_crypto_short") && !ev.SpotVerified ? "现货时点待核实，请重新扫描" :
            selectedBook.AskUsd < stake ? "可见卖盘不足，请减少金额或刷新" :
            !ready ? "合约、概率或报价未通过核验，请刷新盘口或重新扫描" :
            $"报价 {QuoteClock(selectedBook)}   ·   成交时将重新核对盘口和费用";
        bool live = _activeTab == "events" && (yesBook?.Fresh == true || noBook?.Fresh == true || _yesPreview?.Fresh == true || _noPreview?.Fresh == true) ||
            _activeTab == "ledger" && ExitBook(_position)?.Fresh == true;
        if ((live || _usingBinance || _yesReference != null || _noReference != null) && IsEffectivelyVisible && TopLevel.GetTopLevel(this) != null && Current) _freshness.Start();
        else _freshness.Stop();
    }

    private Task ScanAsync(bool useModel) => RunActionAsync("/api/prediction/scan", new { use_llm = useModel },
        "扫描已完成", useModel ? "使用当前配置的外部模型复核公开事件，可能产生模型调用费用。确认继续？" : null);

    private Task ToggleAutoAsync()
    {
        if (!_btnAutoToggle.IsEnabled || Flag(Config, "prediction_auto_enabled") is not bool auto) return Task.CompletedTask;
        string action = auto ? "暂停预测自动模式" : "开启预测自动模拟";
        return RunActionAsync("/api/prediction/auto-toggle", new { enabled = !auto }, $"已{action}",
            auto ? "将暂停后续自动任务，已有持仓不会在此处平仓。" :
                $"将按当前设置自动写入预测模拟账本。\n单笔上限  {Money(Limit(Config))}\n预测实盘保持关闭。",
            fresh => auto ? Flag(fresh.GetObj("config"), "prediction_auto_enabled") == true : Inactive(fresh.GetObj("config")));
    }

    private Task PaperAsync(string side)
    {
        if (_selected is not { } ev || !(side == "YES" ? _yes : _no).IsEnabled || !Amount(_stake, out double amount)
            || !Tradable(ev, side, amount) || EntryBook(side) is not { } book) return Task.CompletedTask;
        var expected = new { condition_id = ev.Condition, clob_token_id = ev.Token(side) };
        var order = new { market_id = ev.Id, side, stake_usd = amount, expected };
        string note = $"{Title(ev.Row)}\n事件  {ev.Id}   方向  {Side(side)}\n卖一  {Prob(book.Ask)}   模拟金额上限  {Money(amount)}\n\n" +
            "按服务端重新核对的盘口和费用模拟成交，实际金额可能因余额或风险限制下调。";
        return RunActionAsync("/api/prediction/paper-bet", order, "预测模拟建仓已核实", note,
            fresh => Flag(fresh.GetObj("config"), "prediction_live_enabled") is false &&
                amount <= fresh.GetObj("ledger").GetDouble("cash_usd") &&
                !fresh.GetObj("ledger").GetArr("positions").Any(p => p.GetStr("market_id") == ev.Id) &&
                PredictionEvent.Read(fresh, _route).Any(next => Same(next.Row, ev.Row) && Tradable(next, side, amount)),
            data =>
            {
                var p = data.GetObj("position");
                return p.GetStr("market_id") == ev.Id && p.GetStr("side") == side &&
                    p.GetStr("condition_id") == ev.Condition && p.GetStr("clob_token_id") == ev.Token(side) &&
                    p.GetDouble("stake_usd") is > 0 and var actual && actual <= amount &&
                    p.GetDouble("shares") > 0 && p.GetDouble("entry_prob") is > 0 and < 1 && MarketChannel.Confirmed(p, "book_verified");
            }, confirmedBook: book);
    }

    private Task CloseEarlyAsync()
    {
        var p = _position;
        if (!_btnCloseEarly.IsEnabled || !CanIdentifyPosition(p) || ExitBook(p) is not { } book || !book.CoversExit(p.GetNum("shares")))
            return Task.CompletedTask;
        string id = p.GetStr("market_id"), side = p.GetStr("side"), token = p.GetStr("clob_token_id");
        string opened = p.GetStr("opened_utc");
        double shares = p.GetNum("shares");
        var expected = new { opened_utc = opened, side, clob_token_id = token, shares };
        return RunActionAsync("/api/prediction/close-early", new { market_id = id, expected },
            "模拟平仓已核实", $"{Title(p)}\n事件  {id}   方向  {Side(side)}\n整笔  {shares:0.####} 份    买一  {Prob(book.Bid)}\n\n" +
                "按同一合约的新买盘计算整笔模拟均价和费用。缺量时保留原持仓。",
            fresh =>
            {
                var rows = fresh.GetObj("ledger").GetArr("positions").Where(r => r.GetStr("market_id") == id).ToList();
                return rows.Count == 1 && SameHolding(rows[0], p) && CanIdentifyPosition(rows[0]) && book.CoversExit(shares) &&
                    Flag(fresh.GetObj("config"), "prediction_live_enabled") is false;
            },
            data =>
            {
                var closed = data.GetObj("closed");
                return closed.GetStr("market_id") == id && closed.GetStr("side") == side && closed.GetStr("clob_token_id") == token &&
                    closed.GetStr("opened_utc") == opened && closed.GetDouble("shares") == shares &&
                    closed.GetStr("settlement_type") == "EARLY_EXIT" && closed.GetStr("exit_book_source") == "CLOB_L2" &&
                    closed.GetDouble("effective_exit_prob") is > 0 and < 1 && closed.GetDouble("pnl_usd").HasValue;
            });
    }

    private Task BasketAsync()
    {
        if (!_basket.IsEnabled || !Amount(_basketStake, out double amount)) return Task.CompletedTask;
        var entry = _opportunity;
        string id = entry.GetStr("arb_id");
        return RunActionAsync("/api/prediction/arb-execute", new { arb_id = id, stake_usd = amount }, "已确认模拟组合",
            $"将按扫描价格在模拟账本记录组合。\n{Title(entry)}\n组合  {id}  ·  请求金额  {Money(amount)}\n各腿价格与兑付仍存在不确定性。",
            fresh => amount <= fresh.GetObj("ledger").GetDouble("cash_usd") &&
                fresh.GetObj("arb_scan").GetArr("opportunities").Any(row => Same(row, entry)),
            data => data.GetObj("basket").GetStr("arb_id") == id);
    }

    private async Task RunActionAsync(string path, object body, string success, string? confirmation = null,
        Func<JsonElement, bool>? check = null, Func<JsonElement, bool>? receipt = null, PredictionBook? confirmedBook = null)
    {
        if (_busy || !Current || (_host.PrivacyMasked && !path.EndsWith("auto-toggle"))) return;
        _busy = true;
        int version = _contextVersion;
        var config = Config;
        UpdateActions();
        try
        {
            if (confirmation != null && !await PrismDialog.ShowConfirmAsync("确认预测操作", confirmation,
                PrismDialogTone.Warning, "确认执行")) return;
            if (version != _contextVersion || !Current || !IsEffectivelyVisible) return;
            if (check != null)
            {
                var current = _host.Api.GetAsync("/api/prediction/overview", true, 10);
                if (confirmedBook != null)
                {
                    var route = await _host.Api.GetAsync("/api/prediction/route-a/status", true, 10);
                    if (!route.Ok || route.Data.ValueKind != JsonValueKind.Object || !route.Data.GetBool("ok", true))
                    {
                        _host.Toast("未能复核事件来源，请刷新", "warn");
                        return;
                    }
                    if (!Current || version != _contextVersion) return;
                    _route = route.Data;
                }
                var latest = await current;
                if (!Current || version != _contextVersion) return;
                // 阅读确认框期间报价可能过期。只有同合约、同方向、同卖价的新盘口才能继续。
                if (confirmedBook is { Fresh: false } && _selected is { } ev)
                {
                    var (next, problem) = await FetchBookAsync(ev.Id, _entrySide, confirmedBook.Token, confirmedBook.Condition);
                    if (!Current || version != _contextVersion || _host.PrivacyMasked) return;
                    _entryRequested = true;
                    _entryQuote = next;
                    _entryProblem = problem;
                    if (next?.Fresh != true || next.Ask != confirmedBook.Ask)
                    {
                        _host.Toast("盘口已变化或过期，请核对最新卖价再确认", "warn");
                        return;
                    }
                }
                if (!latest.Ok || !MarketChannel.Confirmed(latest.Data, "ok") || !Same(latest.Data.GetObj("config"), config) || !check(latest.Data))
                {
                    _host.Toast("事件、报价或配置已变化，本次已取消", "warn");
                    await RefreshAsync();
                    return;
                }
            }
            if (version != _contextVersion || !Current || !IsEffectivelyVisible) return;
            var result = await _host.Api.PostAsync(path, body, timeoutSec: 50);
            if (!Current || version != _contextVersion) return;
            bool verified = result.Ok && MarketChannel.Confirmed(result.Data, "ok") && (receipt == null || receipt(result.Data));
            if (verified && path.EndsWith("/paper-bet"))
            {
                var p = result.Data.GetObj("position");
                success = $"模拟买{Side(p.GetStr("side"))}  {Money(p.GetDouble("stake_usd"))}   均价 {Prob(p.GetDouble("entry_prob"))}";
            }
            if (verified && path.EndsWith("/close-early"))
            {
                var closed = result.Data.GetObj("closed");
                success = $"模拟退出  {Prob(closed.GetDouble("effective_exit_prob"))}   已实现 {Money(closed.GetDouble("pnl_usd"))}";
            }
            await RefreshAsync();
            if (!Current || _host.PrivacyMasked || !IsEffectivelyVisible) return;
            if (path.EndsWith("auto-toggle"))
                verified &= Flag(Config, "prediction_auto_enabled") is bool enabled && enabled != Flag(config, "prediction_auto_enabled");
            if (path.EndsWith("/live-mode"))
                verified &= Flag(Config, "prediction_live_enabled") == Flag(result.Data, "prediction_live_enabled");
            _host.Toast(verified ? success : "未确认操作成功，请查看最新状态后再决定是否重试", verified ? "ok" : "warn");
        }
        finally { _busy = false; UpdateActions(); }
    }
}
