using System.Globalization;
using System.Text.Json;

namespace PrismQuantDesktop.Services;

internal static class QuoteDisplay
{
    // 仅供行情展示，实盘校验仍使用严格的源时间。
    public static long LatestDisplayMs => DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() + 1500;

    // 旧版快照可能省略标识。凡是返回了标识，都必须与当前视图一致。
    public static bool Matches(JsonElement data, string market, string symbol, string? interval = null) =>
        data.GetStrOr("market", market) == market
        && string.Equals(data.GetStrOr("symbol", symbol), symbol, StringComparison.OrdinalIgnoreCase)
        && (interval == null || data.GetStrOr("interval", interval) == interval);

    public static bool IsOffline(JsonElement book) => book.GetStr("feed_source") is "offline_reference" or "unavailable"
        || book.GetStr("market_session") == "offline" || !book.GetBool("healthy", true);

    public static double? LastTrade(JsonElement book)
    {
        if (book.TryProp("display_last_price", out _)) return book.GetDouble("display_last_price");
        if (book.GetStr("market") == "crypto")
        {
            if (book.GetStr("tape_mode") == "unavailable") return null;
            if (book.GetStr("tape_mode") == "tick_live" && book.TryProp("recent_trades", out var trades)
                && trades.ValueKind == JsonValueKind.Array && trades.GetArrayLength() == 0) return null;
        }
        return book.GetDouble("last_price");
    }

    // 深度采样时间和滚动统计的截止时间都不能代替逐笔成交时间。
    public static long TradeTime(JsonElement book)
    {
        if (book.TryProp("display_trade_time_ms", out _)) return (long)book.GetNum("display_trade_time_ms");
        if (book.GetDouble("trade_time_ms") is > 0 and double trade) return (long)trade;
        if (book.GetStr("market") == "crypto")
            return book.TryProp("recent_trades", out var trades) && trades.ValueKind == JsonValueKind.Array
                && trades.GetArrayLength() > 0 ? (long)trades[0].GetNum("ts_ms") : 0;
        // 兼容仅有报价时刻的旧版美股行情。
        long ms = (long)book.GetNum("quote_time_ms");
        return ms is > 0 and < 10_000_000_000L ? ms * 1000 : ms;
    }

    public static double? BookChange(JsonElement book)
    {
        var day = book.GetObj("day_stats");
        if (book.GetStr("market") == "crypto") return book.GetDouble("change_24h_pct", "change_pct");
        if (day.GetDouble("prev_close") is > 0 and double basis && LastTrade(book) is > 0 and double price)
            return (price / basis - 1) * 100;
        return day.GetDouble("net_pct") ?? book.GetDouble("change_pct", "change_24h_pct");
    }

    private static DateTime? LocalTime(double? timestamp)
    {
        if (timestamp is not > 0) return null;
        double ms = timestamp.Value < 10_000_000_000L ? timestamp.Value * 1000 : timestamp.Value;
        return ms <= 253402300799999L ? DateTimeOffset.FromUnixTimeMilliseconds((long)ms).AtDisplayZone().DateTime : null;
    }

    public static string QuoteTime(JsonElement book)
    {
        var local = LocalTime(book.GetDouble("quote_time_ms", "updated_ms"));
        if (!local.HasValue) return book.GetStrOr("quote_time_str", "—");
        return local.Value.ToString(local.Value.Date == DisplayClock.Now.Date ? "HH:mm:ss" : "MM-dd HH:mm");
    }

    public static string Change(double? value) => value.HasValue
        ? value.Value.ToString("+0.00;-0.00;0.00", CultureInfo.InvariantCulture) + "%" : "—";

    public static string SpreadText(double? bps) => bps switch
    {
        null or < 0 => "—",
        > 0 and < .01 => "<0.01 bp",
        _ => $"{bps:F2} bp",
    };

    public static string Price(double? value) => value is > 0
        ? value.Value.ToString(value < 1e-8 ? "0.###E+0" : "0.00######", CultureInfo.InvariantCulture) : "—";

    public static string Quantity(double? value) => value switch
    {
        null or < 0 => "—",
        > 0 and < 1e-8 => value.Value.ToString("0.###E+0", CultureInfo.InvariantCulture),
        _ => value.Value.ToString("0.########", CultureInfo.InvariantCulture),
    };

    // 两个数据源分别使用数组与对象，数值字符串均按接口的小数点格式读取。
    public static (double Price, double? Size) Level(JsonElement row)
    {
        static double? Number(JsonElement e) => double.TryParse(e.ToString(), NumberStyles.Float, CultureInfo.InvariantCulture, out var d)
            && double.IsFinite(d) ? d : null;
        return row.ValueKind == JsonValueKind.Array && row.GetArrayLength() >= 2
            ? (Number(row[0]) ?? 0, Number(row[1]))
            : (row.GetDouble("price", "px", "p") ?? 0, row.GetDouble("size", "qty", "amount", "quantity"));
    }

    public sealed record Depth(List<(double Price, double? Size)> Asks,
        List<(double Price, double? Size)> Bids, bool IsL2, string Unit)
    {
        public double Ask => Asks.FirstOrDefault().Price;
        public double Bid => Bids.FirstOrDefault().Price;
        public double? Spread => Ask > 0 && Bid > 0 && Ask >= Bid ? (Ask - Bid) / ((Ask + Bid) * .5) * 10000 : null;
        public string QuantityTitle => SizeHeader(Unit);
    }

    public static Depth ReadDepth(JsonElement book, int limit)
    {
        var asks = book.GetArr("asks").Select(Level).Where(x => x.Price > 0 && x.Size is > 0)
            .OrderBy(x => x.Price).DistinctBy(x => x.Price).Take(limit).ToList();
        var bids = book.GetArr("bids").Select(Level).Where(x => x.Price > 0 && x.Size is > 0)
            .OrderByDescending(x => x.Price).DistinctBy(x => x.Price).Take(limit).ToList();
        string mode = book.GetStr("depth_mode");
        bool l2 = mode is "l2_book" or "l2_orderbook" or "l2" || mode.Length == 0 && (asks.Count > 1 || bids.Count > 1);
        if (!l2)
        {
            SetTop(asks, "ask");
            SetTop(bids, "bid");
        }
        void SetTop(List<(double Price, double? Size)> levels, string side)
        {
            double price = book.GetDouble(side, $"best_{side}", $"{side}_price") ?? levels.FirstOrDefault().Price;
            double? size = book.GetDouble($"{side}_size");
            levels.Clear();
            if (price > 0) levels.Add((price, size is > 0 ? size : null));
        }
        if (asks.Count > 0 && bids.Count > 0 && asks[0].Price < bids[0].Price)
        {
            asks.Clear();
            bids.Clear();
        }
        return new Depth(asks, bids, l2, SizeUnit(book));
    }

    private static string SizeUnit(JsonElement book) => book.GetStr("size_unit") switch
    {
        "shares" => "股", "contracts" => "张", "base" => book.GetStrOr("base_currency", "币"),
        _ => book.GetStr("product_type") == "perpetual" ? "单位未知" : "",
    };

    private static string SizeHeader(string unit) => unit switch
    {
        "" => "数量", "股" => "股数", "张" => "张数", "单位未知" => "单位待核",
        _ => $"量 ({unit})",
    };

    public static string QuantityTitle(JsonElement book) => SizeHeader(SizeUnit(book));

    public static string? ContractNote(JsonElement book)
    {
        if (book.GetStr("size_unit") != "contracts") return null;
        string currency = book.GetStr("contract_value_currency");
        return book.GetDouble("contract_value") is > 0 and double value && currency.Length > 0
            ? $"每张 {Quantity(value)} {currency}" : "合约面值未知，仅显示张数";
    }

    public static string TapeTitle(JsonElement book) => book.GetStr("tape_mode") switch
    {
        "unavailable" or "offline" => "暂无成交源",
        "bar_tape_1m" => "分钟成交",
        "tick_live" => "逐笔成交",
        _ => "成交记录",
    };

    public sealed record Trade(string Time, string Side, string Price, string Qty, int Direction);

    public static IEnumerable<Trade> ReadTrades(JsonElement book, JsonElement root, int limit)
    {
        if (book.GetStr("tape_mode") is "unavailable" or "offline" || !book.GetBool("healthy", true)) yield break;
        var trades = book.GetArr("recent_trades", "trades");
        if (trades.Count == 0) trades = root.GetArr("trades", "recent_trades");
        bool bars = book.GetStr("tape_mode") == "bar_tape_1m";
        foreach (var trade in trades.Take(limit))
        {
            // 分钟数据的方向来自价格比较，不能解释为主动买卖。
            int dir = trade.GetStr("side", "dir").ToLowerInvariant() switch
            {
                "buy" or "b" or "bid" => 1,
                "sell" or "s" or "ask" => -1,
                _ when bool.TryParse(trade.GetStr("is_buyer_maker"), out bool maker) => maker ? -1 : 1,
                _ => 0,
            };
            string side = dir switch { 1 => bars ? "上涨" : "主买", -1 => bars ? "下跌" : "主卖", _ => "—" };
            string? time = LocalTime(trade.GetDouble("ts_ms", "ts", "time"))?.ToString("HH:mm:ss");
            if (time == null && DateTimeOffset.TryParse(trade.GetStr("time", "ts"), out var parsed))
                time = parsed.AtDisplayZone().DateTime.ToString("HH:mm:ss");
            yield return new Trade(time ?? "—", side, Price(trade.GetDouble("price", "px", "p")),
                Quantity(trade.GetDouble("amount", "qty", "size", "q")), dir);
        }
    }
}
