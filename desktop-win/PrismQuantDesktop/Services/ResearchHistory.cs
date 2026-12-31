using PrismQuantDesktop.Controls;

namespace PrismQuantDesktop.Services;

// 回放与压力抽样只使用来源一致、按时间排列且走完对应周期的历史柱。
internal sealed record ResearchHistory(List<CandleBar> Bars, string Source)
{
    public static async Task<ResearchHistory?> LoadAsync(WorkstationHost host, MarketChannel feed,
        string symbol, string interval, int limit, bool force)
    {
        var reply = await host.Api.GetSwrAsync(feed.CandleUrl(symbol, interval, limit), TimeSpan.FromMinutes(2),
            forceNetwork: force, suppressAuthEvent: true, timeoutSec: 25);
        var data = reply.Data.GetObj("klines");
        if (!reply.Ok || !MarketChannel.Confirmed(reply.Data, "ok") || !feed.AcceptsCandles(reply.Data, symbol, interval)
            || data.GetStr("market") != feed.Market || data.GetStr("interval") != interval
            || !symbol.Equals(data.GetStr("symbol"), StringComparison.OrdinalIgnoreCase)
            || data.GetStr("feed_source", "source").Length == 0) return null;

        long now = DateTimeOffset.UtcNow.ToUnixTimeSeconds();
        int seconds = interval switch { "1d" => 86400, "1h" => 3600, "15m" => 900, _ => 0 };
        if (seconds == 0) return null;
        long previous = 0;
        var bars = new List<CandleBar>();
        foreach (var row in data.GetArr("candles"))
        {
            if (row.GetDouble("t", "ts", "time") is not double stamp || stamp <= 0 || stamp > now * 1000
                || stamp != Math.Truncate(stamp)) return null;
            long ts = (long)stamp;
            if (ts >= 100_000_000_000L) ts /= 1000;
            double volume = row.GetDouble("v", "volume") ?? 0;
            if (ts <= previous || ts > now || volume < 0 || row.GetDouble("o", "open") is not double open
                || row.GetDouble("h", "high") is not double high || row.GetDouble("l", "low") is not double low
                || row.GetDouble("c", "close") is not double close || low <= 0
                || low > Math.Min(open, close) || high < Math.Max(open, close)) return null;
            previous = ts;
            if (ts + seconds <= now) bars.Add(new(ts, open, high, low, close, volume));
        }
        return new(bars, feed.HistoryLabel(data));
    }
}
