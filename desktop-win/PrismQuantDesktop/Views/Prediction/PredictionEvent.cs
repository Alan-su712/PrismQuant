using System.Globalization;
using System.Text.Json;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Views;

// 服务端只接受唯一事件。扫描和期权定价重复出现时保留一行供查看，禁用模拟操作。
internal sealed record PredictionEvent(JsonElement Row, bool FromScan, bool HasSurface, bool Conflict)
{
    public string Id => Row.GetStr("market_id");
    public double? Market => Probability(Row.GetDouble("market_prob_yes", "yes_price"));
    public double? Model => Probability(Row.GetDouble("calibrated_prob_yes", "model_prob_yes"));
    public double? Edge => Row.GetDouble("net_edge_pct");
    public string Side => Row.GetStr("action") switch { "BET_YES" => "YES", "BET_NO" => "NO", _ => "" };
    public string Key => $"{Row.GetStr("venue")}:{Id}";
    public static double? Probability(double? value) => value is >= 0 and <= 1 ? value : null;

    public string Token(string side) => Row.GetStr(side == "YES" ? "clob_token_yes" : "clob_token_no");
    public string Condition => Row.GetStr("condition_id");

    public bool CanQuote(string side) => !Conflict && Id.Length > 0 && side is "YES" or "NO" &&
        Row.GetStr("venue") == "polymarket" && !Row.GetBool("research_only") &&
        !string.IsNullOrWhiteSpace(Condition) && !string.IsNullOrWhiteSpace(Token(side)) && Token("YES") != Token("NO");

    public PredictionBook? Snapshot(string side)
    {
        if (!CanQuote(side)) return null;
        string suffix = side.ToLowerInvariant();
        var book = PredictionBook.Read(Row.GetObj("clob_book_" + suffix), Token(side), Condition);
        if (book == null || Row.TryProp("clob_best_bid_" + suffix, out _) && book.Bid != Row.GetDouble("clob_best_bid_" + suffix)
            || Row.TryProp("clob_best_ask_" + suffix, out _) && book.Ask != Row.GetDouble("clob_best_ask_" + suffix)) return null;
        return book;
    }

    public bool Verified => Side.Length != 0 && Snapshot(Side) is { } book && Row.GetStr("book_source") == "CLOB_L2" &&
        MarketChannel.Confirmed(Row, "book_verified") && MarketChannel.Confirmed(Row, "clob_depth_ok") &&
        Row.GetDouble("book_ts") == book.Timestamp && Row.GetDouble("book_received_ts") == book.Received;

    public bool SpotVerified
    {
        get
        {
            long now = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();
            return Row.GetStr("price_source") is "BINANCE_SPOT" or "BYBIT_SPOT" or "OKX_SPOT"
                && Row.TryProp("price_verified", out var valid) && valid.ValueKind == JsonValueKind.True
                && Row.GetDouble("price_close_ms") is double close && Row.GetDouble("price_received_ms") is double received
                && now - close is >= 0 and <= 60000 && close <= received && received <= now;
        }
    }

    public bool Ready(string side, PredictionBook? refreshed = null)
    {
        if (!CanQuote(side) || refreshed == null && Side != side || Row.GetBool("is_crypto_short") && !SpotVerified ||
            Market is not (> 0 and < 1) || Model is not (> 0 and < 1) || !NotExpired(Row) ||
            Row.GetStrOr("token_id", Token(side)) != Token(side) || Row.GetStrOr("clob_token_id", Token(side)) != Token(side)) return false;
        var book = refreshed ?? Snapshot(side);
        return (refreshed != null || Verified) && book is { Fresh: true, Bid: > 0, Ask: >= .02 and <= .98 } &&
            book.Token == Token(side) && book.Condition == Condition;
    }

    public static bool NotExpired(JsonElement row) =>
        DateTimeOffset.TryParse(row.GetStr("end_date"), CultureInfo.InvariantCulture, DateTimeStyles.AssumeUniversal,
            out var end) && end > DateTimeOffset.UtcNow;

    public static List<PredictionEvent> Read(JsonElement overview, JsonElement route)
    {
        var rows = overview.GetObj("scan").GetArr("rows").Select(row => (Row: row, Scan: true))
            .Concat(route.GetObj("deribit_surface").GetArr("rows").Select(row => (Row: row, Scan: false)));
        var result = new List<PredictionEvent>();
        foreach (var group in rows.Where(x => x.Row.GetStr("market_id").Length > 0).GroupBy(x => x.Row.GetStr("market_id")))
        {
            var first = group.First();
            bool conflict = group.Skip(1).Any();
            bool surface = group.Any(item => !item.Scan || item.Row.GetStr("model_source").Contains("DERIBIT", StringComparison.OrdinalIgnoreCase));
            result.Add(new(first.Row, first.Scan, surface, conflict));
        }
        return result;
    }
}
