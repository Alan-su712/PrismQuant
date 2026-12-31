using System.Text.Json;

namespace PrismQuantDesktop.Services;

// 渠道选择只影响行情。跟随设置且与终端账户匹配时才保留原有的委托入口。
internal readonly record struct MarketChannel(string Market, string Venue, string Product, bool Explicit)
{
    public bool IsEquity => Market == "tradfi";
    public bool SupportsAlerts => (Market, Venue, Product) is
        ("tradfi", "schwab" or "ibkr" or "moomoo", "equity") or ("crypto", "binance", "spot")
        or ("crypto", "binance" or "bybit" or "okx" or "bitget", "perpetual");
    public bool SupportsOptions => IsEquity && Venue == "schwab";
    public bool AllowsOrders => !Explicit && (SupportsOptions || (Venue == "binance" && Product == "spot"));
    public string Query => Explicit ? $"&venue={Uri.EscapeDataString(Venue)}&product_type={Product}" : "";
    public string Key => $"{Market}_{Venue}_{Product}_{(Explicit ? "view" : "default")}";
    public string Name => VenueName(Venue);
    public static string VenueName(string venue) => venue switch
    {
        "schwab" => "嘉信理财", "ibkr" => "盈透证券", "moomoo" => "富途证券",
        "binance" => "币安", "bybit" => "Bybit", "okx" => "OKX", "bitget" => "Bitget",
        _ => venue.ToUpperInvariant(),
    };
    public string Label => Product switch { "perpetual" => $"{Name}永续", "spot" => $"{Name}现货", _ => Name };
    // 终端默认现货也必须明确请求交易所深度，通用展示源不作委托依据。
    private string BookQuery => !IsEquity && AllowsOrders ? "&venue=binance&product_type=spot" : Query;
    public string BookUrl(string symbol) => $"/api/terminal/book-trades?market={Market}&symbol={Uri.EscapeDataString(symbol)}{BookQuery}";
    public string CandleUrl(string symbol, string interval, int limit = 1000) =>
        $"/api/terminal/klines?market={Market}&symbol={Uri.EscapeDataString(symbol)}&interval={Uri.EscapeDataString(interval)}&limit={(interval == "1d" && limit >= 800 ? 4096 : limit)}{(interval == "1d" && limit >= 800 ? BookQuery : Query)}";
    public string SnapshotUrl(string symbol, string interval, string? mode) =>
        $"/api/terminal/snapshot?market={Market}&symbol={Uri.EscapeDataString(symbol)}&interval={Uri.EscapeDataString(interval)}"
        + (mode == null ? "&quotes_only=1" : $"&mode={mode}") + $"&limit=800{BookQuery}";

    internal static string SessionMode { get; set; } = "23h";
    internal static bool IncludesSession(string session) => session switch
    {
        "overnight" => SessionMode == "23h",
        "pre_market" or "after_hours" => SessionMode is "23h" or "extended",
        "offline" or "closed" or "maintenance" => false,
        _ => true,
    };
    // 嘉信旧缓存含休市柱，不能按末柱时间拒绝校正后的历史。
    private string HistoryScope => IsEquity ? $"{Key}_{SessionMode}" : Key;
    public string CandleKey(string symbol, string interval) => SupportsOptions && interval != "1d"
        ? $"bars_v3_session_{HistoryScope}_{symbol}_{interval}"
        : $"bars_v3_{HistoryScope}_{symbol}_{interval}";
    public string SnapshotKey(string symbol, string interval, string mode) => $"snap_v2_{HistoryScope}_{symbol}_{interval}_{mode}";

    public static string Normalize(string value) => value.Trim().ToLowerInvariant() switch
    {
        "futu" => "moomoo", var id => id,
    };

    public static MarketChannel Select(string market, string active, string selection)
    {
        string venue = selection == "auto" ? Normalize(active) : selection.Split('_')[0];
        if (market == "tradfi") return new(market, venue, "equity", selection != "auto" || venue != "schwab");
        bool spot = selection == "binance_spot" || selection == "auto" && venue == "binance";
        return new(market, venue, spot ? "spot" : "perpetual", selection != "auto" || !spot);
    }

    // 默认报价兼容旧服务的无渠道字段响应。显式渠道只接受标的、产品与来源全部吻合的数据。
    private bool Matches(JsonElement data, string symbol, string? interval, bool envelope)
    {
        if (data.ValueKind != JsonValueKind.Object || !QuoteDisplay.Matches(data, Market, symbol, interval)) return false;
        string venue = Normalize(data.GetStr("venue"));
        string product = data.GetStr("product_type");
        string source = data.GetStr("feed_source");
        if (Explicit && (venue.Length == 0 || product.Length == 0 || source.Length == 0)) return false;
        if (Explicit && !envelope && (data.GetStr("market") != Market ||
            !symbol.Equals(data.GetStr("symbol"), StringComparison.OrdinalIgnoreCase) ||
            interval != null && data.GetStr("interval") != interval)) return false;
        if (product.Length > 0 && product != Product) return false;
        if (!Explicit && venue == "unavailable" && source is "unavailable" or "offline_reference") return true;
        if (!Explicit && IsEquity && (venue == "yahoo" && source is "yahoo_l1_proxy" or "yahoo_chart_fallback"
            || venue == "mixed" && source == "mixed_schwab_yahoo")) return true;
        return venue.Length == 0 || venue == Venue;
    }

    public bool MatchesSnapshot(JsonElement data, string symbol, string interval, string mode)
    {
        if (!Matches(data, symbol, interval, true) || data.GetStrOr("mode", Explicit ? "" : mode) != mode) return false;
        var book = data.GetObj("book");
        return !Explicit && book.ValueKind != JsonValueKind.Object || Matches(book, symbol, null, false)
            && SameSource(data, book);
    }

    private static bool SameSource(JsonElement root, JsonElement part) =>
        root.GetStr("feed_source") is "" || part.GetStr("feed_source") is "" || root.GetStr("feed_source") == part.GetStr("feed_source");

    public bool AcceptsCandles(JsonElement root, string symbol, string interval)
    {
        var bars = root.GetObj("klines");
        if (bars.ValueKind != JsonValueKind.Object) bars = root;
        if (!Matches(root, symbol, interval, true) || !Matches(bars, symbol, interval, false)) return false;
        string source = bars.GetStr("feed_source", "source");
        if (source == "unavailable" || !bars.GetBool("ok", true)) return false;
        if (root.GetObj("book").ValueKind != JsonValueKind.Object && !SameSource(root, bars)) return false;
        if (source.Length == 0) return !Explicit && IsEquity;
        if (bars.GetStrOr("source", source) != source) return false;
        if (!IsEquity) return source == $"{Venue}_{Product}_klines" || !Explicit && source == "binance_vision_live";
        if (Explicit) return source == $"{Venue}_broker_live";
        return source == $"{Venue}_broker_live" || source is "schwab" or "yahoo_chart_fallback" or "mixed_schwab_yahoo"
            || bars.GetStr("feed_source").Length == 0 && bars.GetStr("venue").Length == 0;
    }

    internal static bool HasSupplement(JsonElement bars) => SessionMode is "23h" or "extended" &&
        bars.GetStr("supplement_session") == SessionMode && bars.TryProp("robinhood_24_5", out _);

    public string HistoryLabel(JsonElement bars) => bars.GetStr("feed_source", "source") switch
    {
        "yahoo_chart_fallback" => "雅虎参考",
        "mixed_schwab_yahoo" => "嘉信与雅虎参考",
        _ => Label,
    };

    public static bool Confirmed(JsonElement data, string name) =>
        data.TryProp(name, out var value) && value.ValueKind == JsonValueKind.True;

    // 嘉信要求交易所源时间。币安现货深度无时间戳时只接受本次直取的接收时间。
    public long LiveQuoteTime(JsonElement book, string symbol)
    {
        bool spot = Market == "crypto" && Venue == "binance" && Product == "spot";
        if (book.ValueKind != JsonValueKind.Object) return 0;
        string time = spot && (!book.TryGetProperty("quote_time_ms", out var quoted) ||
            quoted.ValueKind == JsonValueKind.Number && quoted.TryGetInt64(out var ms) && ms == 0) ? "received_ms" : "quote_time_ms";
        if (!AllowsOrders || book.GetStr("feed_source") != (spot ? "binance_spot_l2" : "schwab_l1_live")
            || book.GetStr("market") != Market || book.GetStr("venue") != Venue || book.GetStr("product_type") != Product
            || book.GetStr("symbol") != symbol || !Confirmed(book, "healthy")
            || !spot && (!Confirmed(book, "realtime") || !Confirmed(book, "quote_executable"))
            || book.GetDouble("bid") is not double bid || bid <= 0
            || book.GetDouble("ask") is not double ask || bid > ask
            || !book.TryProp(time, out var value) || value.ValueKind != JsonValueKind.Number
            || !value.TryGetInt64(out var stamp) || !Fresh(stamp)) return 0;
        return stamp;
    }

    public static bool Fresh(long stamp) =>
        stamp > 0 && DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() - stamp is >= 0 and <= 15000;

    public bool TryBook(JsonElement root, string symbol, out JsonElement book)
    {
        book = root.GetObj("book");
        if (book.ValueKind != JsonValueKind.Object) book = root;
        return root.GetBool("ok", true) && Matches(root, symbol, null, true) && SameSource(root, book)
            && AcceptsBook(book, symbol);
    }

    public bool AcceptsBook(JsonElement book, string symbol)
    {
        if (!Matches(book, symbol, null, false)) return false;
        string source = book.GetStr("feed_source");
        if (source == "unavailable" || book.GetStr("depth_mode") == "unavailable") return false;
        if (!book.GetBool("healthy", !Explicit) && (Explicit || source != "offline_reference")) return false;
        if (!Explicit && source is "" or "offline_reference") return true;
        return Venue switch
        {
            "schwab" => source is "schwab_l1_live" or "schwab_l1_reference" || (!Explicit && source is "schwab" or "yahoo_l1_proxy"),
            "ibkr" => source == "ibkr_l1",
            "moomoo" => source == "moomoo_opend",
            "binance" or "bybit" or "okx" or "bitget" => source == $"{Venue}_{Product}_l2" || !Explicit && source == "binance_l2_live",
            _ => false,
        };
    }
}
