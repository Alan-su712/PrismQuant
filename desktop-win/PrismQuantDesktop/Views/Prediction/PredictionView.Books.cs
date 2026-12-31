using System.Globalization;
using System.Text.Json;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Layout;
using Avalonia.Media;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Views;

public sealed partial class PredictionView
{
    private readonly Button _refreshEntry = Action("刷新盘口"), _refreshExit = Action("刷新买盘");
    private readonly TextBlock _exitNote = new() { FontSize = UiScale.Caption, Classes = { "caption" }, Margin = new Thickness(10, 5), TextWrapping = TextWrapping.Wrap };
    private readonly TextBlock[] _yesBook = [Note("是"), Note(), Note(), Note(), Note()];
    private readonly TextBlock[] _noBook = [Note("否"), Note(), Note(), Note(), Note()];
    private PredictionBook? _entryQuote, _exitQuote;
    private readonly long _predictionSession = DesktopCacheService.SessionVersion;
    private string _entryProblem = "", _exitProblem = "";
    private bool _closed, _entryRequested, _exitRequested;
    private bool Current => !_closed && _predictionSession == DesktopCacheService.SessionVersion;

    private static Grid BookTable(TextBlock[] positive, TextBlock[] negative)
    {
        var table = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*,*,*,1.25*"),
            RowDefinitions = new RowDefinitions("Auto,Auto,Auto"), RowSpacing = UiScale.Gap, ColumnSpacing = UiScale.Unit };
        TextBlock[][] rows = [[Note("方向"), Note("市场概率"), Note("买一"), Note("卖一"), Note("可见卖额")], positive, negative];
        for (int r = 0; r < rows.Length; r++)
            for (int c = 0; c < rows[r].Length; c++)
            {
                var text = rows[r][c];
                Grid.SetRow(text, r);
                Grid.SetColumn(text, c);
                if (c > 0) text.HorizontalAlignment = HorizontalAlignment.Right;
                if (r > 0)
                {
                    text.FontSize = UiScale.Caption;
                    if (c > 0) text.Classes.Add("mono");
                }
                table.Children.Add(text);
            }
        return table;
    }

    private void DisplayBook(TextBlock[] row, PredictionBook? quote)
    {
        if (quote?.Fresh != true) quote = null;
        var reference = row == _yesBook ? _yesReference : _noReference;
        bool delayed = quote == null && reference != null && DateTimeOffset.UtcNow.ToUnixTimeSeconds() - reference.Timestamp is >= 0 and <= 300;
        if (delayed) quote = reference;
        string side = LocaleService.Tr(row == _yesBook ? "是" : "否");
        row[0].Text = delayed ? side + " · 参考" : quote == null || _detail.Bounds.Width < UiScale.Compact - UiScale.Navigation
            ? side : $"{side}  {QuoteClock(quote)}";
        row[1].Text = Prob(row == _yesBook ? _selected?.Market :
            _selected?.Row.GetDouble("market_prob_no") ?? 1 - _selected?.Market);
        row[2].Text = Prob(quote?.Bid);
        row[3].Text = Prob(quote?.Ask);
        row[4].Text = quote?.Ask > 0 ? JsonExt.FmtUsd(quote.AskUsd) : "—";
        var brush = UiFactory.ResBrush(quote != null ? "TextPrimaryBrush" : "TextSecondaryBrush", "#8594AB");
        var tip = quote == null ? "无同侧盘口凭据" : delayed ? $"Polymarket · {QuoteClock(quote)} · 仅供参考，不可撮合" :
            $"{side}   {QuoteClock(quote)}   五秒内\n买盘 {quote.BidShares:0.####} 份    卖盘 {JsonExt.FmtUsd(quote.AskUsd)}";
        foreach (var cell in row)
        {
            cell.Foreground = brush;
            if (!Equals(ToolTip.GetTip(cell), tip)) ToolTip.SetTip(cell, tip);
        }
    }

    private static string QuoteClock(PredictionBook quote) =>
        DateTimeOffset.FromUnixTimeMilliseconds((long)(quote.Timestamp * 1000)).AtDisplayZone().ToString("HH:mm:ss");

    // 只读采集两侧，选中方向通过同一套盘口校验后可供预览，提交仍须确认及服务端复核。
    private int _pairVersion;
    private PredictionBook? _yesPreview, _noPreview, _yesReference, _noReference;

    // 公开盘口只供显示，不写入下单使用的已核实报价。
    private async Task ShowReferenceAsync(PredictionEvent ev, string side, int version)
    {
        string token = ev.Token(side);
        var raw = await ChartFeed.PublicDepth(token);
        if (version != _pairVersion || !Current || !_host.PublicStreamsEnabled || _host.PrivacyMasked ||
            raw.GetStr("market") != ev.Condition || raw.GetStr("asset_id") != token ||
            raw.GetDouble("timestamp") is not double ms || DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() - ms is < 0 or > 300000) return;
        var bids = raw.GetArr("bids");
        var asks = raw.GetArr("asks");
        if (bids.Count == 0 || asks.Count == 0 || bids.Concat(asks).Any(x =>
            x.GetDouble("price") is not (> 0 and < 1) || x.GetDouble("size") is not > 0)) return;
        double bid = bids.Max(x => x.GetNum("price")), ask = asks.Min(x => x.GetNum("price"));
        if (bid >= ask) return;
        var depth = new PredictionBook(token, ev.Condition, ms / 1000, 0, bid, ask, 0,
            asks.Sum(x => x.GetNum("price") * x.GetNum("size")));
        if (side == "YES") _yesReference = depth;
        else _noReference = depth;
        UpdateActions();
    }

    private void StartPair()
    {
        _yesReference = _noReference = null;
        _yesPreview = _noPreview = null;
        int version = ++_pairVersion;
        if (!_third.IsVisible && !_usingBinance && _host.PublicStreamsEnabled && _activeTab == "events" && _selected is { } ev &&
            ev.CanQuote("YES") && ev.CanQuote("NO") && ev.Token("YES") != ev.Token("NO"))
            _ = MonitorPairAsync(ev, version);
    }

    private async Task MonitorPairAsync(PredictionEvent ev, int version)
    {
        await Task.Delay(90);
        bool Valid() => Current && version == _pairVersion && _host.PublicStreamsEnabled &&
            _activeTab == "events" && _selected?.Key == ev.Key &&
            Avalonia.Controls.TopLevel.GetTopLevel(this) != null;
        async Task<int> ReadSide(string side)
        {
            int epoch = _contextVersion;
            var (book, problem) = await FetchBookAsync(ev.Id, side, ev.Token(side), ev.Condition);
            if (!Valid() || !IsEffectivelyVisible || _busy || _host.PrivacyMasked || epoch != _contextVersion) return 500;
            var previous = side == "YES" ? _yesPreview : _noPreview;
            if (book != null && (book.Timestamp < (previous?.Timestamp ?? 0) ||
                side == _entrySide && book.Timestamp < (EntryBook(side)?.Timestamp ?? 0))) return 1000;
            if (side == "YES") _yesPreview = book;
            else _noPreview = book;
            if (side == _entrySide)
            {
                _entryRequested = true;
                _entryQuote = book;
                _entryProblem = problem;
            }
            UpdateActions();
            if (book?.Fresh != true) return problem == MissingBook ? 60000 : problem is StaleBook or "盘口时间超前，正在复核" or "盘口已过期，等待更新" ? 1000 : 5000;
            // 给下一次取价留出往返时间，禁止在旧报价即将过期时仍固定等待。
            double ageMs = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() - book.Timestamp * 1000;
            return (int)Math.Clamp(3600 - ageMs, 500, 1800);
        }
        async Task Poll(string side)
        {
            long nextReference = 0;
            while (Valid() && PredictionEvent.NotExpired(ev.Row))
            {
                if (!IsEffectivelyVisible || _busy || _host.PrivacyMasked) { await Task.Delay(500); continue; }
                if ((side == "YES" ? _yesPreview : _noPreview)?.Fresh != true && Environment.TickCount64 >= nextReference)
                {
                    nextReference = Environment.TickCount64 + 15000;
                    _ = ShowReferenceAsync(ev, side, version);
                }
                await Task.Delay(await ReadSide(side));
            }
        }
        await Task.WhenAll(Poll("YES"), Poll("NO"));
    }

    private const string MissingBook = "交易所已无该盘口，请重新扫描事件";
    private const string StaleBook = "暂无五秒内可核实的盘口";

    private PredictionBook? EntryBook(string side) => _entrySide == side && _entryRequested
        ? _entryQuote : _selected?.Snapshot(side);

    private bool Tradable(PredictionEvent ev, string side, double amount) =>
        !_binancePaper && !_usingBinance && _entrySide == side && (!_entryRequested || _entryQuote != null) && ev.Ready(side, _entryQuote) &&
        EntryBook(side)?.CoversBuy(amount) == true && !Ledger.GetArr("positions").Any(p => p.GetStr("market_id") == ev.Id);

    private static bool SameHolding(JsonElement p, JsonElement other) =>
        p.ValueKind == JsonValueKind.Object && p.GetStr("opened_utc").Length > 0 &&
        p.GetStr("opened_utc") == other.GetStr("opened_utc") && p.GetStr("side") == other.GetStr("side") &&
        p.GetStr("market_id") == other.GetStr("market_id") && p.GetStr("condition_id") == other.GetStr("condition_id") &&
        p.GetStr("clob_token_id") == other.GetStr("clob_token_id") && p.GetDouble("shares") == other.GetDouble("shares");

    private static bool CanIdentifyPosition(JsonElement p)
    {
        string side = p.GetStr("side"), token = p.GetStr("clob_token_id");
        return p.GetStr("market_id").Length > 0 && side is "YES" or "NO" && p.GetStr("venue") == "polymarket" &&
            !p.GetBool("research_only") && PredictionEvent.NotExpired(p) &&
            DateTimeOffset.TryParse(p.GetStr("opened_utc"), CultureInfo.InvariantCulture, DateTimeStyles.AssumeUniversal, out var opened)
            && opened <= DateTimeOffset.UtcNow && p.GetStr("condition_id").Length > 0 &&
            token.Length > 0 && p.GetStrOr("clob_token_" + side.ToLowerInvariant(), token) == token &&
            p.GetStr(side == "YES" ? "clob_token_no" : "clob_token_yes") != token &&
            p.TryProp("shares", out var n) && n.ValueKind == JsonValueKind.Number && n.TryGetDouble(out var shares)
            && double.IsFinite(shares) && shares >= .01;
    }

    private PredictionBook? ExitBook(JsonElement position)
    {
        string token = position.GetStr("clob_token_id"), condition = position.GetStr("condition_id");
        if (_exitQuote is { } latest && latest.Token == token && latest.Condition == condition) return latest;
        if (_exitRequested) return null;
        var ev = _events.FirstOrDefault(e => e.Id == position.GetStr("market_id"));
        string side = position.GetStr("side");
        return ev?.Condition == condition && ev.Token(side) == token ? ev.Snapshot(side) : null;
    }

    private void UpdateExit(bool visible)
    {
        var p = _position;
        string id = p.GetStr("market_id");
        bool unique = CanIdentifyPosition(p) && Ledger.GetArr("positions").Count(r => r.GetStr("market_id") == id) == 1;
        var book = unique ? ExitBook(p) : null;
        bool enough = book?.CoversExit(p.GetNum("shares")) == true;
        _refreshExit.IsEnabled = visible && unique;
        _btnCloseEarly.IsEnabled = visible && enough && Flag(Config, "prediction_live_enabled") is false;
        string hint = !unique ? "缺少唯一、未到期的持仓凭据" : book == null ? "无同侧盘口，请刷新买盘" :
            !book.Fresh ? "买盘已过期，请刷新" : book.Bid == null ? "当前买盘为空" :
            $"买一 {Prob(book.Bid)}   可见 {book.BidShares:0.####} 份   持有 {p.GetNum("shares"):0.####} 份" +
                (enough ? "" : book.Bid < .02 ? "   报价过低" : "   不足整笔");
        _exitNote.Text = _host.PrivacyMasked ? "持仓已隐匿" : id.Length == 0 ? "选择持仓以核对同侧买盘" :
            Flag(Config, "prediction_live_enabled") is not false ? "预测实盘状态未关闭，模拟平仓已停用" : _exitRequested && book == null && _exitProblem.Length > 0 ? _exitProblem : hint;
    }

    private async Task ChooseSideAsync(string side)
    {
        if (!(side == "YES" ? _chooseYes : _chooseNo).IsEnabled || _busy || !Current || _host.PrivacyMasked) return;
        _entrySide = side;
        _entryQuote = null;
        _entryRequested = true;
        _entryProblem = "";
        if ((side == "YES" ? _yesPreview : _noPreview) is { Fresh: true } recent)
        {
            _contextVersion++;
            _entryQuote = recent;
            UpdateActions();
            return;
        }
        UpdateActions();
        await RefreshBookAsync(false);
    }

    private async Task<(PredictionBook? Book, string Problem)> FetchBookAsync(string id, string side, string token, string condition)
    {
        var res = await _host.Api.GetAsync($"/api/prediction/book?market_id={Uri.EscapeDataString(id)}&side={side}",
            suppressAuthEvent: true, timeoutSec: 10);
        var d = res.Data;
        if (!res.Ok || res.FromCache || !MarketChannel.Confirmed(d, "ok"))
        {
            string message = d.GetStr("code") switch
            {
                "BOOK_UNAVAILABLE" => MissingBook,
                "BOOK_RATE_LIMIT" => "交易所暂时限制取价频率",
                "BOOK_NETWORK" => "预测市场网络请求失败",
                "BOOK_UNVERIFIED" => StaleBook,
                "BOOK_FUTURE" => "盘口时间超前，正在复核",
                "BOOK_STALE" => "盘口已过期，等待更新",
                "CONTRACT_CHANGED" => "合约记录重复、已变更或已截止，请重新扫描",
                _ => res.StatusCode switch
                {
                    401 or 403 => "节点会话失效或无权取价，请重新登录",
                    404 when res.Error.Contains("扫描") => "节点未找到该合约，请重新扫描事件",
                    404 or 405 => "节点缺少取价接口或合约，请检查服务版本并重新扫描",
                    409 => "合约或最新盘口未通过核验，请重新扫描",
                    0 or 502 or 503 or 504 => "取价连接中断或超时，请重试",
                    _ => "节点未能提供实时盘口，请检查服务并重试",
                }
            };
            return (null, message);
        }
        if (d.GetStr("market_id") != id || d.GetStr("side") != side || d.GetStr("condition_id") != condition)
            return (null, "返回的合约或方向不匹配，请重新扫描");
        var book = PredictionBook.Read(d.GetObj("book"), token, condition);
        if (book == null) return (null, "盘口来源、时间或档位不匹配，请重新取价");
        return (book, book.Fresh ? "" : StaleBook);
    }

    private async Task RefreshBookAsync(bool exit)
    {
        var ev = _selected;
        if (!Current || _busy || _host.PrivacyMasked || !(exit ? _refreshExit : _refreshEntry).IsEnabled) return;
        string id = exit ? _position.GetStr("market_id") : ev!.Id;
        string side = exit ? _position.GetStr("side") : _entrySide;
        string token = exit ? _position.GetStr("clob_token_id") : ev!.Token(side);
        string condition = exit ? _position.GetStr("condition_id") : ev!.Condition;
        int epoch = ++_contextVersion;
        _busy = true;
        UpdateActions();
        try
        {
            var (quote, problem) = await FetchBookAsync(id, side, token, condition);
            if (!Current || epoch != _contextVersion || _host.PrivacyMasked) return;
            if (exit ? _position.GetStr("market_id") != id || _position.GetStr("clob_token_id") != token :
                _selected?.Id != id || _entrySide != side || _selected.Token(side) != token || _selected.Condition != condition) return;
            if (exit) { _exitRequested = true; _exitQuote = quote; _exitProblem = problem; }
            else
            {
                if (side == "YES") _yesPreview = quote;
                else _noPreview = quote;
                _entryRequested = true;
                _entryQuote = quote;
                _entryProblem = problem;
            }
        }
        finally { _busy = false; if (Current) UpdateActions(); }
    }
}
