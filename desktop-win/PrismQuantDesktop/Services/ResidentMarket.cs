using System.Text.Json;
using PrismQuantDesktop.Controls;

namespace PrismQuantDesktop.Services;

// 在会话内调度。所有队列变更都在界面线程，网络与历史合并不占用绘制线程。
internal sealed class ResidentMarket(WorkstationHost host)
{
    internal readonly record struct Instrument(MarketChannel Channel, string Symbol);
    private readonly List<(Instrument Id, string Interval)> _recent = [];
    private readonly Dictionary<(Instrument Id, string Interval), long> _due = [];
    private readonly Dictionary<Instrument, (JsonElement Book, long At)> _books = [];
    private readonly Dictionary<Instrument, (long LastTradeMs, List<CandleBar> Bars)> _extended = [];
    private readonly Dictionary<Instrument, (string Mode, long Stamp, List<CandleBar> Bars)> _seconds = [];
    private readonly long _session = DesktopCacheService.SessionVersion;
    internal static readonly string[] Periods = ["1m", "15m", "1h", "4h", "1d"];
    private int _pending;
    private long _resume;

    internal void Focus(MarketChannel channel, string symbol, string interval)
    {
        var id = new Instrument(channel, symbol);
        if (_recent.Count > 0 && _recent[0] == (id, interval)) return;
        _recent.RemoveAll(x => x.Id == id);
        _recent.Insert(0, (id, interval));
        if (_recent.Count > 20)
        {
            _books.Remove(_recent[^1].Id);
            _extended.Remove(_recent[^1].Id);
            _seconds.Remove(_recent[^1].Id);
            _recent.RemoveAt(20);
        }
        DesktopCacheService.ReserveHistories(Histories().Select(x => x.Id.Channel.CandleKey(x.Id.Symbol, x.Interval)));
        _resume = Environment.TickCount64 + 350;
        foreach (var job in _due.Keys.Where(k => !Wanted(k.Id, k.Interval)).ToArray()) _due.Remove(job);
    }

    internal IEnumerable<(Instrument Id, string Interval)> Histories()
    {
        if (_recent.Count == 0) yield break;
        foreach (var iv in Periods) yield return (_recent[0].Id, iv);
        foreach (var previous in _recent.Skip(1)) yield return previous;
    }

    private bool Wanted(Instrument id, string iv) => _recent.Any(x => x.Id == id &&
        (iv == "" || id == _recent[0].Id || iv == x.Interval));

    private bool Current => host.Resident == this && DesktopCacheService.SessionVersion == _session;
    // 只使用成交时间，轮询时钟和买卖报价都不能产生新柱。
    internal IReadOnlyList<CandleBar> SecondsFor(MarketChannel channel, string symbol) =>
        Current && !host.PrivacyMasked && _seconds.TryGetValue(new(channel, symbol), out var series)
            && series.Mode == MarketChannel.SessionMode ? series.Bars : Array.Empty<CandleBar>();

    internal void SampleEquity(MarketChannel channel, string symbol, JsonElement book)
    {
        var id = new Instrument(channel, symbol);
        if (!channel.IsEquity || !Current || host.PrivacyMasked || !Wanted(id, "") || !channel.AcceptsBook(book, symbol)
            || QuoteDisplay.IsOffline(book) || book.GetStr("feed_source") is "" or "yahoo_l1_proxy"
            || !MarketChannel.IncludesSession(book.GetStr("display_trade_session", "market_session"))
            || QuoteDisplay.LastTrade(book) is not double px || !double.IsFinite(px) || px <= 0) return;
        long ms = (long)(book.GetDouble("display_trade_time_ms", "trade_time_ms") ?? 0);
        var prior = _seconds.GetValueOrDefault(id);
        if (prior.Mode != MarketChannel.SessionMode) prior = default;
        if (ms <= prior.Stamp || !MarketChannel.Fresh(ms)) return;
        var bars = prior.Bars ?? [];
        long second = ms / 1000;
        if (bars.Count > 0 && bars[^1].Ts == second)
        {
            var last = bars[^1];
            bars[^1] = last with { High = Math.Max(last.High, px), Low = Math.Min(last.Low, px), Close = px };
        }
        else
        {
            if (bars.Count >= 4096) bars.RemoveRange(0, 256);
            bars.Add(new(second, px, px, px, px, 0) { SampleSession = "sample" });
        }
        _seconds[id] = (MarketChannel.SessionMode, ms, bars);
    }

    internal void RememberBook(MarketChannel channel, string symbol, JsonElement book)
    {
        var id = new Instrument(channel, symbol);
        if (!Current || !Wanted(id, "") || !channel.AcceptsBook(book, symbol) || QuoteDisplay.IsOffline(book)) return;
        SampleEquity(channel, symbol, book);
        if (!_books.TryGetValue(id, out var prior) || prior.Book.GetNum("quote_time_ms") <= book.GetNum("quote_time_ms"))
            _books[id] = (book.Clone(), Environment.TickCount64);
        if (channel.Venue != "schwab" || !channel.IsEquity || host.PrivacyMasked ||
            book.GetStr("feed_source") is not ("schwab_l1_live" or "schwab_l1_reference") ||
            book.GetStr("display_trade_session") is not ("overnight" or "pre_market" or "after_hours") ||
            book.GetDouble("display_last_price") is not > 0) return;
        long stamp = (long)book.GetNum("display_trade_time_ms");
        var priorTrade = _extended.GetValueOrDefault(id);
        if (stamp < DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() - 30000 || stamp > QuoteDisplay.LatestDisplayMs ||
            stamp <= priorTrade.LastTradeMs) return;
        var samples = priorTrade.Bars ?? [];
        _extended[id] = (stamp, samples);
        long minute = stamp / 60000 * 60;
        double px = book.GetNum("display_last_price");
        if (samples.Count == 0 || minute > samples[^1].Ts)
        {
            samples.Add(new(minute, px, px, px, px, 0) { SampleSession = book.GetStr("display_trade_session") });
            if (samples.Count > 800) samples.RemoveAt(0);
        }
        else if (minute == samples[^1].Ts)
        {
            var last = samples[^1];
            samples[^1] = last with { High = Math.Max(px, last.High), Low = Math.Min(px, last.Low), Close = px };
        }
    }

    // 只为图表补充确实收到成交的分钟。正式历史优先，采样不写入历史、策略或委托。
    internal List<CandleBar> WithExtendedTrades(MarketChannel channel, string symbol, List<CandleBar> history)
    {
        if (!Current || MarketChannel.SessionMode == "regular" || history.Count == 0 ||
            !_extended.TryGetValue(new(channel, symbol), out var series)) return history;
        var samples = series.Bars;
        var merged = new List<CandleBar>(history.Count + samples.Count);
        int i = 0;
        foreach (var sample in samples)
        {
            if (sample.Ts < history[0].Ts || !MarketChannel.IncludesSession(sample.SampleSession)) continue;
            while (i < history.Count && history[i].Ts < sample.Ts) merged.Add(history[i++]);
            if (i == history.Count || history[i].Ts != sample.Ts) merged.Add(sample);
        }
        for (; i < history.Count; i++) merged.Add(history[i]);
        return merged;
    }

    internal JsonElement CachedBook(MarketChannel channel, string symbol) =>
        Current && _books.TryGetValue(new(channel, symbol), out var entry) &&
        Environment.TickCount64 - entry.At <= 30000 ? entry.Book : default;

    internal async Task RunAsync()
    {
        foreach (var market in new[] { "crypto", "tradfi" }) _ = WatchAsync(market);
        while (Current)
        {
            await Task.Delay(200);
            long now = Environment.TickCount64;
            if (!Current || host.PrivacyMasked || now < _resume || _pending >= 2 || _recent.Count == 0) continue;
            foreach (var job in Histories().Concat(_recent.Select(x => (x.Id, Interval: ""))))
            {
                if (_due.GetValueOrDefault(job) > now) continue;
                var (id, iv) = job;
                var key = id.Channel.CandleKey(id.Symbol, iv);
                if (iv.Length > 0 && DesktopCacheService.IsFresh(key, TimeSpan.FromSeconds(15))) continue;
                if (iv.Length == 0 && id == _recent[0].Id && _books.TryGetValue(id, out var last) && now - last.At < 4000) continue;
                _due[job] = long.MaxValue;
                _ = ReadAsync(id, iv, key);
                break;
            }
        }
    }

    private async Task WatchAsync(string market)
    {
        while (Current)
        {
            await Task.Delay(market == "crypto" ? 2500 : 3500);
            if (!Current || host.PrivacyMasked || Environment.TickCount64 < _resume) continue;
            var symbols = WatchlistService.GetOrdered(market).Select(x => x.Symbol).ToList();
            if (symbols.Count == 0) continue;
            var channel = host.Channel(market);
            if (channel.Explicit || !channel.IsEquity)
                await QuoteBatch.ReadSelectedAsync(host, channel, symbols.ToHashSet(), TimeSpan.FromSeconds(2), background: true);
            else await QuoteBatch.LoadAsync(host, market, symbols, TimeSpan.FromSeconds(2));
        }
    }

    private async Task ReadAsync(Instrument id, string iv, string key)
    {
        _pending++;
        var (channel, symbol) = id;
        bool depth = iv.Length == 0;
        int delay = depth ? 5000 : 30000;
        try
        {
            var path = depth ? channel.BookUrl(symbol) + "&quotes_only=1" : channel.CandleUrl(symbol, iv, 800);
            var result = await host.Api.GetAsync(path, suppressAuthEvent: true, timeoutSec: 8);
            if (!Current || !Wanted(id, iv) || host.PrivacyMasked || key != channel.CandleKey(symbol, iv)) return;
            if (!result.Ok || result.FromCache) { delay = 60000; return; }
            if (depth)
            {
                if (channel.TryBook(result.Data, symbol, out var book) && !QuoteDisplay.IsOffline(book))
                    RememberBook(channel, symbol, book);
            }
            else if (channel.AcceptsCandles(result.Data, symbol, iv))
                await Task.Run(() => DesktopCacheService.SetForSession(key, result.Data, _session));
        }
        finally
        {
            _pending--;
            if (Wanted(id, iv)) _due[(id, iv)] = Environment.TickCount64 + delay;
        }
    }
}
