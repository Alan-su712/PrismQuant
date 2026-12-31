using System.Text.Json;
using Avalonia.Controls;
using PrismQuantDesktop.Services;
using PrismQuantDesktop.Controls;

namespace PrismQuantDesktop;

public sealed partial class MainWindow
{
    private readonly TextBlock _indices = new()
    {
        FontSize = UiScale.Caption, Classes = { "mono" }, Margin = new Avalonia.Thickness(UiScale.Gap, 0),
        VerticalAlignment = Avalonia.Layout.VerticalAlignment.Center, Tag = "keep_locale"
    };

    private JsonElement[] _indexSnapshot = [];
    private long _indexExpiry;
    private long _nextIndexPoll;
    private readonly Dictionary<string, JsonElement> _publicIndices = new();
    private static readonly (string Id, string Label)[] IndexLabels = [("dow", "DJI"), ("sp500", "SPX"), ("nasdaq", "IXIC")];

    private async Task RefreshPublicIndicesAsync()
    {
        long now = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();
        if (now < _nextIndexPoll || !_host.PublicStreamsEnabled || WorkspaceBlocked || !IsVisible) return;
        _nextIndexPoll = now + 30000;
        long session = DesktopCacheService.SessionVersion;
        var missing = IndexLabels.Where(index => !_indexSnapshot.Any(row => row.GetStr("id") == index.Id &&
            !row.GetBool("is_etf_fallback") && row.GetDouble("price") > 0 && now - row.GetDouble("quote_time_ms") is >= -60000 and <= 90000));
        var quotes = await Task.WhenAll(missing.Select(index => ChartFeed.IndexQuote(index.Id)));
        if (session != DesktopCacheService.SessionVersion || !_host.PublicStreamsEnabled || WorkspaceBlocked) return;
        foreach (var quote in quotes)
            if (quote.ValueKind == JsonValueKind.Object) _publicIndices[quote.GetStr("id")] = quote;
        RenderIndices();
    }

    private void UpdateIndices(JsonElement raw)
    {
        _indexSnapshot = raw.GetObj("tradfi_realtime").GetObj("mtm").GetArr("indices")
            .Select(row => row.Clone()).ToArray();
        RenderIndices();
    }

    private void RenderIndices()
    {
        _indexExpiry = long.MaxValue;
        var rows = _indexSnapshot;
        var parts = new List<string>();
        var details = new List<string>();
        long now = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();
        foreach (var (id, label) in IndexLabels)
        {
            var row = rows.FirstOrDefault(r => r.GetStr("id") == id);
            if (_publicIndices.TryGetValue(id, out var fallback) &&
                (row.GetBool("is_etf_fallback") || row.GetDouble("price") is not > 0 ||
                 fallback.GetDouble("quote_time_ms") > (row.GetDouble("quote_time_ms") ?? 0)))
                row = fallback;
            if (row.GetBool("is_etf_fallback") || row.GetDouble("price") is not > 0)
            {
                parts.Add(label + " —");
                continue;
            }
            var stamp = (long)(row.GetDouble("quote_time_ms") ?? 0);
            if (now - stamp is >= -60000 and <= 90000) _indexExpiry = Math.Min(_indexExpiry, stamp + 90001);
            string time = stamp > 0 && stamp <= now + 60000
                ? DateTimeOffset.FromUnixTimeMilliseconds(stamp).UtcDateTime.ToString("MM-dd HH:mm:ss") + " UTC" : "—";
            string change = row.GetDouble("change_pct") is double pct ? $" {pct:+0.00;-0.00;0.00}%" : "";
            string price = $"{label} {row.GetDouble("price"):0.00}";
            details.Add($"{price}{change}   {time}   {row.GetStr("source")}");
            parts.Add(price + (_topRoot.Bounds.Width >= UiScale.Wide ? change : "") +
                (now - stamp is < -60000 or > 90000 || row.GetStr("source") == "Yahoo Finance" ? " ◷" : ""));
        }
        _indices.Text = string.Join("   ", parts);
        ToolTip.SetTip(_indices, details.Count == 0 ? null : string.Join(Environment.NewLine, details));
    }

    private int _tickerVersion;
    private int _marketPollVersion;
    private readonly Dictionary<string, AccountNotices> _accountNotices = [];

    private void RefreshStatusClock()
    {
        if (DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() >= _indexExpiry) RenderIndices();
        _statusClockTxt.Text = Options.UtcClock ? $"UTC {DateTime.UtcNow:MM/dd HH:mm:ss}"
            : $"{LocaleService.Tr(DisplayClock.Label)} {DisplayClock.Now:MM/dd HH:mm:ss}";
    }

    private void RefreshStatusLanguage()
    {
        RefreshStatusClock();
        ClearTicker();
    }

    private void ClearTicker()
    {
        _tickerVersion++;
        _accountNotices.Clear();
        ClearNoticePopup();
        _lastKillState = null;
        _publicIndices.Clear();
        _nextIndexPoll = 0;
        UpdateIndices(default);
        ShowTicker(_tickerEquityTxt, LocaleService.Tr("美股"), null);
        ShowTicker(_tickerCryptoTxt, LocaleService.Tr("加密"), null);
        _miniTicker?.UpdateEquity(_tickerEquityTxt.Text!, _backendOnline);
    }

    private void ClearMarketQuotes()
    {
        _marketPollVersion++;
        _miniTicker?.UpdateQuotes(_host.Channel("tradfi"), null);
        _miniTicker?.UpdateQuotes(_host.Channel("crypto"), null);
    }

    private void ShowTicker(TextBlock target, string label, double? amount)
    {
        if (!_host.PrivacyMasked && amount is double balance)
        {
            var next = $"{label} ${balance:N2}";
            if (target.Text?.StartsWith(label + " ", StringComparison.Ordinal) != true)
            {
                MotionEngine.CancelNumericValue(target);
                target.Text = next;
            }
            else MotionEngine.AnimateNumericValue(target, balance, value => $"{label} ${value:N2}");
        }
        else
        {
            MotionEngine.CancelNumericValue(target);
            target.Text = $"{label} {_host.MaskAmount("—")}";
        }
    }

    private async Task RefreshAccountTickerAsync()
    {
        if (_isLocked) return;
        RefreshStatusClock();
        int version = ++_tickerVersion;
        long session = DesktopCacheService.SessionVersion;
        var accounts = _host.Accounts;
        var replies = await Task.WhenAll(Api.GetAsync(accounts.StatusUrl(), true, 10),
            Api.GetAsync(accounts.CryptoUrl, true, 10), Api.GetAsync(accounts.StatusUrl(true), true, 10));
        if (_isLocked || session != DesktopCacheService.SessionVersion ||
            version != _tickerVersion || accounts != _host.Accounts) return;
        var data = accounts.StockStatus(replies[0]);
        var status = data.GetObj("status");
        string mode = AccountScope.StockMode(data);
        bool live = mode == "live";
        var ledger = data.GetObj(live ? "live_ledger" : "paper_ledger");
        var layout = HomeLayoutService.Current;
        var stock = layout.StockSource;
        var raw = replies[0].Ok ? replies[0].Data : default;
        UpdateIndices(raw);
        var stockRadar = _host.ReadStock(raw);
        var snapshot = stock == "paper" ? default : stockRadar;
        bool match = stock == "auto" || mode == stock;
        double? equity = match ? AccountScope.StockEquity(data) : null;
        string caption = !match || mode.Length == 0 ? stock switch
        {
            "paper" => "模拟未接入", "live" => "实盘未接入", _ => "无匹配账本"
        } : live ? "实盘" : "模拟";
        if (equity == null && stock == "paper" && !_host.PrivacyMasked)
        {
            var stockLedger = await accounts.ReadPaperAsync(Api, raw);
            if (_isLocked || session != DesktopCacheService.SessionVersion || version != _tickerVersion ||
                accounts != _host.Accounts || HomeLayoutService.Current.StockSource != stock || _host.PrivacyMasked) return;
            equity = stockLedger.GetDouble("equity");
            if (equity.HasValue) caption = stockLedger.GetStr("market") == "tradfi" ? "终端模拟盘" : "模拟盘";
        }
        if (equity == null && stock != "paper")
        {
            equity = snapshot.GetObj("account").GetDouble("liquidation_value_usd");
            if (equity != null) caption = "实盘只读";
            else if (_host.ReadingStock) caption = "读取中";
            else if (accounts.Stock == "schwab")
                caption = !replies[0].Ok ? "读取失败" : AccountScope.StockIssue(raw) ?? _host.StockReadError ?? caption;
        }
        ShowTicker(_tickerEquityTxt, $"{LocaleService.Tr(accounts.StockName)} {LocaleService.Tr(caption)}", equity);
        _miniTicker?.UpdateEquity(_tickerEquityTxt.Text!, _backendOnline);
        var omni = replies[1].Ok && accounts.MatchesCrypto(replies[1].Data) ? replies[1].Data : default;
        var crypto = replies[2].Ok ? replies[2].Data : default;
        var perp = omni.GetObj("alpha_x");
        bool paper = AccountScope.StockMode(crypto) == "paper";
        bool SamePaper(JsonElement item) => item.GetStr("execution_mode") == "paper" &&
            MarketChannel.Normalize(item.GetStr("venue")) == accounts.Crypto;
        bool usePerp = paper && (accounts.MatchesStatus(crypto, true) ||
            crypto.GetStr("account_source") == "unavailable" && SamePaper(crypto.GetObj("system"))) &&
            SamePaper(omni.GetObj("config")) && SamePaper(perp) && perp.GetDouble("equity_usd").HasValue;
        bool spot = layout.CryptoSource == "live";
        bool follows = accounts.MatchesStatus(crypto, true) && (layout.CryptoSource == "auto" || paper);
        var balance = spot ? _host.SpotSnapshot.GetObj("account").GetDouble("liquidation_value_usd") :
            usePerp ? perp.GetDouble("equity_usd") : follows ? AccountScope.StockEquity(crypto) : null;
        string source = spot ? balance.HasValue ? "现货实盘只读" : "实盘未接入" : usePerp ? "永续模拟" : balance != null ? paper ? "模拟" : "实盘" :
            layout.CryptoSource == "paper" ? "模拟未接入" : "无匹配账本";
        ShowTicker(_tickerCryptoTxt, $"{LocaleService.Tr(accounts.CryptoName)} {LocaleService.Tr(source)}", balance);

        if (AccountScope.Stopped(data) is bool stopped)
        {
            if (_lastKillState.HasValue && _lastKillState.Value != stopped)
                NotificationCenterService.Push(stopped ? "风控急停已触发" : "急停状态已解除",
                    stopped ? "请检查风险与活动委托" : "请核实各账户及策略状态",
                    "risk", stopped ? "error" : "info", dedupKey: $"kill:{stopped}", dedupSeconds: 10);
            _lastKillState = stopped;
        }
        if (!_host.PrivacyMasked && !_bossStealthHidden && !WorkspaceBlocked)
        {
            void Observe(string name, string execution, JsonElement state, JsonElement book, JsonElement history = default, bool alertsOnly = false)
            {
                if (execution is not ("paper" or "live")) return;
                string key = name + execution;
                if (!_accountNotices.TryGetValue(key, out var stream)) _accountNotices[key] = stream = new();
                stream.Read(name, execution, state, book, history, alertsOnly);
            }
            Observe(accounts.StockName, mode, status, ledger, data);
            if (stockRadar.ValueKind == JsonValueKind.Object)
                Observe(accounts.StockName + "只读", "live", stockRadar, stockRadar, alertsOnly: live && (status.TryProp("positions", out _) || ledger.TryProp("positions", out _)));
            if (accounts.MatchesStatus(crypto, true))
            {
                var execution = AccountScope.StockMode(crypto);
                Observe(accounts.CryptoName, execution, crypto.GetObj("status"),
                    crypto.GetObj(execution == "live" ? "live_ledger" : "paper_ledger"), crypto);
            }
            if (usePerp) Observe(accounts.CryptoName + "永续", "paper", perp, perp);
            var spotRadar = crypto.GetObj("risk_radar");
            if (!AccountScope.MatchesRadar(spotRadar, accounts.Crypto, true)) spotRadar = _host.SpotSnapshot;
            if (AccountScope.MatchesRadar(spotRadar, accounts.Crypto, true) && spotRadar.TryProp("generated_utc", out _))
                Observe(accounts.CryptoName + "现货", "live", spotRadar, spotRadar);
        }

        string phase = status.GetStr("market_session", "session_phase");
        if (phase.Length == 0) phase = data.GetObj("risk_overview").GetStr("session_phase");
        _marketPhase = phase.Trim().ToLowerInvariant() switch
        {
            "regular" or "rth" or "open" => "美股盘中",
            "pre_market" or "premarket" or "pre" => "美股盘前",
            "after_hours" or "afterhours" or "post" => "美股盘后",
            "overnight" or "night" or "23h" => "美股夜盘",
            "maintenance" => "清算维护",
            "closed" => "美股休市",
            _ => "美股",
        };
        _tickerMarketTxt.Text = LocaleService.Tr(_marketPhase);
    }

    private readonly Dictionary<(MarketChannel, string), long> _rsiChecked = new();
    private readonly HashSet<(MarketChannel, string)> _rsiPending = [];

    private async Task CheckRsiAsync(MarketChannel channel, string symbol, long session)
    {
        long minute = DateTimeOffset.UtcNow.ToUnixTimeSeconds() / 60;
        var key = (channel, symbol);
        if (_rsiChecked.GetValueOrDefault(key) >= minute || !_rsiPending.Add(key)) return;
        try
        {
            var result = await _host.Api.GetAsync(channel.CandleUrl(symbol, "1m", 200), suppressAuthEvent: true, timeoutSec: 8);
            if (_isLocked || session != DesktopCacheService.SessionVersion || !result.Ok || result.FromCache ||
                !channel.AcceptsCandles(result.Data, symbol, "1m") || minute != DateTimeOffset.UtcNow.ToUnixTimeSeconds() / 60) return;
            var bars = DesktopCacheService.ParseChart(result.Data.GetObj("klines")).Where(b => b.Ts < minute * 60).ToList();
            if (bars.Count < 16 || bars[^1].Ts != (minute-1)*60 || bars[^2].Ts != (minute-2)*60 ||
                bars.Any(b => b.Sampled || b.Supplement || !double.IsFinite(b.Close) || b.Close <= 0)) return;
            double gain = 0, loss = 0, prior = 0, latest = 0;
            for (int i = 1; i < bars.Count; i++)
            {
                prior = latest;
                latest = KlineChartControl.NextRsi(i, bars[i].Close - bars[i-1].Close, ref gain, ref loss);
            }
            _rsiChecked[key] = minute;
            PriceAlertService.Evaluate(channel, symbol, bars[^1].Close, null, (prior, latest));
        }
        catch { /* 数据未到齐时留待下一次行情轮询。 */ }
        finally { _rsiPending.Remove(key); }
    }

    private string _marketPhase = "美股";

    private async Task RefreshMarketTickerAsync()
    {
        if (_isLocked) return;
        long session = DesktopCacheService.SessionVersion;
        int version = ++_marketPollVersion;
        var groups = new Dictionary<MarketChannel, HashSet<string>>();
        void Include(MarketChannel channel, params string[] symbols)
        {
            if (!channel.SupportsAlerts) return;
            channel = channel with { Explicit = true };
            if (!groups.TryGetValue(channel, out var set))
                groups[channel] = set = new(StringComparer.OrdinalIgnoreCase);
            set.UnionWith(symbols);
        }
        if (_miniTicker?.IsVisible == true)
        {
            Include(_host.Channel("tradfi"), "QQQ", "SPY");
            Include(_host.Channel("crypto"), "BTCUSDT", "ETHUSDT");
        }
        var active = PriceAlertService.GetAll().Where(r => r.Active).ToList();
        foreach (var key in _rsiChecked.Keys.Where(k => !active.Any(r => r.Channel == k.Item1 && r.Symbol == k.Item2)).ToList())
            _rsiChecked.Remove(key);
        foreach (var rule in active)
            Include(rule.Channel, rule.Symbol);

        bool Current() => !_isLocked && session == DesktopCacheService.SessionVersion && version == _marketPollVersion;
        await Task.WhenAll(groups.Select(async group =>
        {
            var channel = group.Key;
            var batch = await QuoteBatch.ReadSelectedAsync(_host, channel, group.Value, TimeSpan.Zero, background: true);
            if (!Current() || batch.FromCache) return;
            foreach (var symbol in batch.Times.Where(p => DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() - p.Value is < 0 or > 120_000))
                batch.Quotes.Remove(symbol.Key);
            if (_miniTicker?.IsVisible == true && (_host.Channel(channel.Market) with { Explicit = true }) == channel)
                _miniTicker.UpdateQuotes(channel, batch);
            foreach (var (symbol, quote) in batch.Quotes)
            {
                PriceAlertService.EvaluateQuote(channel, symbol, quote.Px, quote.Pct);
                if (active.Any(r => r.Channel == channel && r.Symbol == symbol && r.Condition is "rsi_up" or "rsi_down"))
                    _ = CheckRsiAsync(channel, symbol, session);
            }
        }));
    }
}
