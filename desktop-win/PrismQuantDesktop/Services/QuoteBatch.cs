using System.Text.Json;

namespace PrismQuantDesktop.Services;

internal sealed record QuoteBatch(Dictionary<string, (double Px, double? Pct)> Quotes, bool FromCache, bool Available)
{
    public Dictionary<string, long> Times { get; init; } = new(StringComparer.OrdinalIgnoreCase);

    public static async Task<QuoteBatch> LoadAsync(WorkstationHost host, string market, IEnumerable<string> symbols, TimeSpan ttl)
    {
        var times = new Dictionary<string, long>(StringComparer.OrdinalIgnoreCase);
        var requested = symbols.ToHashSet(StringComparer.OrdinalIgnoreCase);
        var channel = host.Channel(market);
        if (channel.Explicit || market == "crypto")
            return await ReadSelectedAsync(host, channel, requested, ttl);
        Task<ApiResult> Read(string url) => host.Api.GetSwrAsync(url, ttl, suppressAuthEvent: true, timeoutSec: 10);

        // 默认美股从同渠道的盯市快照取价，每批最多四十个标的。
        var requests = requested.Chunk(40).Select(chunk =>
            Read($"/api/realtime/mtm?domain={market}&symbols={Uri.EscapeDataString(string.Join(",", chunk))}")).ToList();

        var responses = await Task.WhenAll(requests);
        var quotes = new Dictionary<string, (double Px, double? Pct)>(StringComparer.OrdinalIgnoreCase);
        bool MatchesStock(JsonElement row) =>
            row.GetBool("ok", true) && row.GetStrOr("domain", market) == market &&
            row.GetStrOr("market", market) == market && row.GetStrOr("product_type", "equity") == "equity" &&
            MarketChannel.Normalize(row.GetStrOr("venue", channel.Venue)) == channel.Venue;
        void Add(string symbol, JsonElement row)
        {
            if (!requested.Contains(symbol) || !QuoteDisplay.Matches(row, market, symbol) ||
                !MatchesStock(row) || row.GetDouble("ts_ms") is double stamp && stamp > QuoteDisplay.LatestDisplayMs) return;
            var current = quotes.GetValueOrDefault(symbol);
            double? price = row.GetDouble("price", "last_price", "last");
            double? change = row.GetDouble("change_pct", "pct_change", "change_24h_pct", "ret_24h_pct");
            if (current.Px > 0 && price is > 0 && current.Px != price) return;
            double px = current.Px > 0 ? current.Px : price ?? 0;
            if (px > 0 && row.GetDouble("prev_close") is > 0 and double basis)
                change = (px / basis - 1) * 100;
            if (current.Px <= 0 && px > 0 && row.GetDouble("ts_ms") is > 0 and double ms)
                times[symbol] = (long)ms;
            quotes[symbol] = (px, current.Pct ?? change);
        }

        foreach (var response in responses.Where(r => r.Ok))
        {
            var root = response.Data;
            if (!MatchesStock(root)) continue;
            var mtm = root.GetObj("mtm");
            if (mtm.ValueKind == JsonValueKind.Object && !MatchesStock(mtm)) mtm = default;
            // 顶层为当前价格，内层为估值和涨跌幅，保留真实的零值。
            foreach (var obj in new[] { root.GetObj("quotes"), mtm.GetObj("quotes") })
                if (obj.ValueKind == JsonValueKind.Object)
                    foreach (var q in obj.EnumerateObject()) Add(q.Name, q.Value);
            foreach (var row in mtm.GetArr("sectors")) Add(row.GetStr("symbol"), row);
        }
        return new(quotes, responses.Any(r => r.FromCache), responses.Any(r => r.Ok)) { Times = times };
    }

    internal static async Task<QuoteBatch> ReadSelectedAsync(WorkstationHost host, MarketChannel channel,
        HashSet<string> symbols, TimeSpan ttl, bool compare = false, bool background = false)
    {
        var quotes = new Dictionary<string, (double Px, double? Pct)>(StringComparer.OrdinalIgnoreCase);
        var result = new QuoteBatch(quotes, false, false);
        bool cached = false;
        // 现货和永续只取对应产品的成交价，不使用策略估值中的标记价。
        var selected = channel with { Explicit = true };
        long session = DesktopCacheService.SessionVersion;
        bool Obsolete() => session != DesktopCacheService.SessionVersion ||
            !background && !compare && channel != host.Channel(channel.Market);
        if (!channel.IsEquity)
        {
            string ticker = $"{channel.Venue}_{channel.Product}_ticker_24h";
            var pending = new Queue<string[]>(symbols.Chunk(40));
            int splits = 0;
            while (pending.TryDequeue(out var chunk))
            {
                if (Obsolete()) return new([], false, false);
                string path = $"/api/terminal/quotes?market=crypto{selected.Query}&symbols={Uri.EscapeDataString(string.Join(",", chunk))}";
                var response = await host.Api.GetSwrAsync(path, ttl, suppressAuthEvent: true, timeoutSec: 8);
                var data = response.Data;
                // 单个无效交易对会使币安拒绝整批。仅对明确的空批次二分重试，限制请求总量。
                if (channel is { Venue: "binance", Product: "spot" } && chunk.Length > 1 && splits < 8 &&
                    response.StatusCode == 200 && data.GetStr("feed_source") == "unavailable" &&
                    data.GetStr("venue") == channel.Venue && data.GetStr("product_type") == channel.Product)
                {
                    splits++;
                    foreach (var small in chunk.Chunk((chunk.Length + 1) / 2)) pending.Enqueue(small);
                    continue;
                }
                if (!response.Ok || !data.GetBool("ok") || data.GetStr("market") != "crypto" ||
                    data.GetStr("venue") != channel.Venue || data.GetStr("product_type") != channel.Product ||
                    data.GetStr("feed_source") != ticker) continue;
                var items = data.GetObj("quotes");
                if (items.ValueKind != JsonValueKind.Object) continue;
                cached |= response.FromCache;
                foreach (string symbol in chunk)
                {
                    var item = items.GetObj(symbol);
                    if (!QuoteDisplay.Matches(item, "crypto", symbol) ||
                        item.GetStrOr("venue", channel.Venue) != channel.Venue ||
                        item.GetStrOr("product_type", channel.Product) != channel.Product ||
                        item.GetStrOr("feed_source", ticker) != ticker) continue;
                    if (item.GetDouble("ts_ms") is double future && future > QuoteDisplay.LatestDisplayMs) continue;
                    if (item.GetDouble("price") is > 0 and double px)
                    {
                        quotes[symbol] = (px, item.GetDouble("change_pct"));
                        if (item.GetDouble("ts_ms") is > 0 and <= 253402300799999 and double stamp)
                            result.Times[symbol] = (long)stamp;
                    }
                }
            }
        }
        // 四所对照只读批量成交，避免缺少整批时同时触发数十个盘口请求。
        if (compare) return result with { FromCache = cached, Available = quotes.Count > 0 };
        foreach (var group in symbols.Where(s => !quotes.ContainsKey(s)).Chunk(4))
        {
            if (Obsolete()) break;
            var responses = await Task.WhenAll(group.Select(symbol => host.Api.GetSwrAsync(selected.BookUrl(symbol) + "&quotes_only=1",
                ttl, suppressAuthEvent: true, timeoutSec: 6)));
            for (int i = 0; i < responses.Length; i++)
            {
                var part = responses[i];
                if (!part.Ok || !selected.TryBook(part.Data, group[i], out var book)
                    || QuoteDisplay.IsOffline(book) || QuoteDisplay.LastTrade(book) is not double price || price <= 0) continue;
                cached |= part.FromCache;
                if (background && book.GetStr("feed_source") == "schwab_l1_reference") continue;
                long stamp = QuoteDisplay.TradeTime(book);
                long now = QuoteDisplay.LatestDisplayMs;
                if (stamp > now || book.GetDouble("quote_time_ms") > now) continue;
                if (stamp > 0) result.Times[group[i]] = stamp;
                quotes[group[i]] = (price, QuoteDisplay.BookChange(book));
            }
        }
        if (Obsolete()) return new([], false, false);
        return result with { FromCache = cached, Available = quotes.Count > 0 };
    }

    public static async Task<QuoteBatch> WatchlistAsync(
        WorkstationHost host, string market, TimeSpan ttl, IEnumerable<string> knownSymbols, string? activeSymbol = null)
    {
        var channel = host.Channel(market);
        var symbols = WatchlistService.GetOrdered(market).Select(x => x.Symbol).ToList();
        if (!string.IsNullOrWhiteSpace(activeSymbol) && !symbols.Contains(activeSymbol, StringComparer.OrdinalIgnoreCase))
            symbols.Insert(0, activeSymbol);
        var known = knownSymbols.ToHashSet(StringComparer.OrdinalIgnoreCase);
        var groups = symbols.GroupBy(symbol => host.SymbolChannel(market, symbol)).ToList();
        if (groups.Any(group => group.Key != channel))
        {
            var session = DesktopCacheService.SessionVersion;
            var batches = await Task.WhenAll(groups.Select(group => ReadSelectedAsync(host, group.Key,
                group.ToHashSet(StringComparer.OrdinalIgnoreCase), ttl, background: group.Key != channel)));
            if (session != DesktopCacheService.SessionVersion || channel != host.Channel(market) ||
                groups.Any(group => group.Key != host.SymbolChannel(market, group.First()))) return new([], false, false);
            return new(batches.SelectMany(b => b.Quotes).ToDictionary(StringComparer.OrdinalIgnoreCase),
                batches.Any(b => b.FromCache), batches.Any(b => b.Available))
                { Times = batches.SelectMany(b => b.Times).ToDictionary(StringComparer.OrdinalIgnoreCase) };
        }
        var batch = await LoadAsync(host, market, symbols, ttl);
        var quotes = batch.Quotes;
        if (channel != host.Channel(market)) return new([], false, false);
        if (channel.Explicit || market == "crypto") return batch;
        // 仅补查批量接口未覆盖的标的，优先首次出现的代码，限制高频轮询的并发量。
        var missing = symbols.Where(s => quotes.GetValueOrDefault(s).Px <= 0).OrderBy(known.Contains).Take(6);
        var extra = await Task.WhenAll(missing.Select(async symbol =>
        {
            var res = await host.Api.GetSwrAsync(channel.BookUrl(symbol) + "&quotes_only=1",
                ttl, suppressAuthEvent: true, timeoutSec: 8);
            return (symbol, res);
        }));
        foreach (var (symbol, res) in extra)
        {
            if (!res.Ok || !channel.TryBook(res.Data, symbol, out var book) || QuoteDisplay.IsOffline(book)) continue;
            if (QuoteDisplay.LastTrade(book) is > 0 and double px)
            {
                quotes[symbol] = (px, QuoteDisplay.BookChange(book));
                batch.Times[symbol] = QuoteDisplay.TradeTime(book);
            }
        }
        return batch;
    }
}
