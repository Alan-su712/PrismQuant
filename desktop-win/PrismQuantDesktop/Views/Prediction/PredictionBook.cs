using System.Text.Json;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Views;

// 只计算同一合约可见的原始档位。成交均价、费用与持仓变更由服务端复核。
internal sealed record PredictionBook(string Token, string Condition, double Timestamp, double Received,
    double? Bid, double? Ask, double BidShares, double AskUsd)
{
    private static decimal NowSeconds => (DateTime.UtcNow.Ticks - DateTime.UnixEpoch.Ticks) / (decimal)TimeSpan.TicksPerSecond;

    public bool Fresh
    {
        get
        {
            double now = (double)NowSeconds;
            return Timestamp <= Received && Received <= now && now - Timestamp is >= 0 and <= 5;
        }
    }
    public bool CoversBuy(double amount) => Fresh && Bid > 0 && Ask is >= .02 and <= .98 && amount > 0 && AskUsd >= amount;
    public bool CoversExit(double shares) => Fresh && Bid >= .02 && shares >= .01 && BidShares >= shares;

    public static PredictionBook? Read(JsonElement data, string token, string condition)
    {
        if (string.IsNullOrWhiteSpace(token) || string.IsNullOrWhiteSpace(condition) ||
            !MarketChannel.Confirmed(data, "book_verified") || data.GetStr("token_id") != token || data.GetStr("market") != condition ||
            data.TryProp("asset_id", out var asset) && asset.ToString() != token ||
            data.TryProp("book_source", out var source) && source.ToString() != "CLOB_L2" ||
            !Number(data, "book_ts", out var ts) || !Number(data, "book_received_ts", out var received) ||
            ts <= 0 || ts > received || received > NowSeconds ||
            !Depth(data, true, out var bid, out var shares) || !Depth(data, false, out var ask, out var amount) ||
            bid == null && ask == null || bid >= ask) return null;
        return new(token, condition, (double)ts, (double)received, bid, ask, (double)shares, (double)amount);
    }

    private static bool Number(JsonElement item, string key, out decimal value)
    {
        value = 0;
        return item.TryProp(key, out var v) && v.ValueKind == JsonValueKind.Number && v.TryGetDecimal(out value);
    }

    private static bool Depth(JsonElement book, bool buying, out double? best, out decimal total)
    {
        best = null;
        total = 0;
        if (!book.TryProp(buying ? "bids" : "asks", out var levels) || levels.ValueKind != JsonValueKind.Array ||
            !Number(book, buying ? "best_bid" : "best_ask", out var first)) return false;
        decimal previous = buying ? 1 : 0;
        foreach (var item in levels.EnumerateArray())
        {
            if (!Number(item, "price", out var price) || price is < .001m or > .999m ||
                !Number(item, "size", out var quantity) || quantity <= 0 || quantity > decimal.MaxValue - total ||
                (buying ? price >= previous : price <= previous)) return false;
            if (!best.HasValue)
            {
                if (price != first) return false;
                best = (double)price;
            }
            previous = price;
            if (buying && price >= .01m) total += quantity;
            if (!buying) total += price * quantity;
        }
        return best.HasValue || first == (buying ? 0 : 1);
    }
}
