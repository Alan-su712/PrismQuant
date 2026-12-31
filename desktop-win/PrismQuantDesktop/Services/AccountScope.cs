using System.Text.Json;

namespace PrismQuantDesktop.Services;

/// <summary>账户仅跟随设置中的授权渠道，切换只读行情不会改变账户。</summary>
internal readonly record struct AccountScope(string Stock, string Crypto)
{
    public string StatusUrl(bool crypto = false) => $"/api/status?venue={Uri.EscapeDataString(crypto ? Crypto : Stock)}";
    public string RiskUrl => $"/api/risk/overview?venue={Uri.EscapeDataString(Stock)}";
    public string CryptoUrl => $"/api/crypto/omni?venue={Uri.EscapeDataString(Crypto)}";

    public static string StockMode(JsonElement data)
    {
        string system = data.GetObj("system").GetStr("execution_mode");
        string status = data.GetObj("status").GetStr("mode");
        if (system.Length > 0 && status.Length > 0 && status != system) return "";
        string mode = system.Length > 0 ? system : status;
        return mode is "paper" or "live" ? mode : "";
    }

    public string StockName => MarketChannel.Select("tradfi", Stock, "auto").Name;
    public string CryptoName => MarketChannel.Select("crypto", Crypto, "auto").Name;

    public static bool? Stopped(JsonElement data)
    {
        static bool? Read(JsonElement value) => value.TryProp("kill_switch", out var flag) &&
            flag.ValueKind is JsonValueKind.True or JsonValueKind.False ? flag.GetBoolean() : null;
        var outer = Read(data);
        var inner = Read(data.GetObj("status"));
        return outer == true || inner == true ? true : outer ?? inner;
    }

    public JsonElement StockStatus(ApiResult response) =>
        response.Ok && MatchesStatus(response.Data) && StockMode(response.Data).Length > 0 ? response.Data : default;

    public JsonElement StockRadar(JsonElement status)
    {
        var radar = status.GetObj("risk_radar");
        return MatchesRadar(radar, Stock, false) && radar.GetObj("account").GetDouble("liquidation_value_usd").HasValue
            ? radar : default;
    }

    public static bool MatchesRadar(JsonElement radar, string venue, bool crypto)
    {
        string track = crypto ? "crypto_spot" : "us_equity";
        string product = crypto ? "spot" : "equity";
        string market = crypto ? "crypto" : "tradfi";
        bool Accept(JsonElement row)
        {
            bool Match(string key, string expected) => !row.TryProp(key, out _) ||
                MarketChannel.Normalize(row.GetStr(key)) == expected;
            return Match("venue", venue) && Match("broker", venue) && Match("venue_id", venue)
                && Match("market_track", track) && Match("product_type", product) && Match("market", market)
                && Match("mode", "live") && Match("execution_mode", "live");
        }
        return MarketChannel.Normalize(radar.GetStr("venue")) == venue && radar.GetStr("market_track") == track
            && MarketChannel.Confirmed(radar, "read_only") && Accept(radar) && Accept(radar.GetObj("account"))
            && radar.GetArr("positions").All(Accept);
    }

    public static string? StockIssue(JsonElement data)
    {
        var health = data.GetObj("system").GetObj("schwab_token_health");
        if (ExecutionAuthorization.Flag(health, "configured") == false) return "未授权";
        if (health.GetStr("status") == "expiring_soon" && health.GetDouble("hours_remaining") > 0) return null;
        if (health.GetBool("needs_reauth") || health.GetStr("status") == "expired" || health.GetDouble("hours_remaining") <= 0)
            return "需重新授权";
        return data.ValueKind != JsonValueKind.Object ? "读取失败" : null;
    }

    // 仅供模拟盘显示。省略 mode 才是只读盘口请求，不能推进模拟撮合。
    public async Task<JsonElement> ReadPaperAsync(PrismApiClient api, JsonElement data, bool refresh = false)
    {
        if (Stock != "schwab" || HomeLayoutService.Current.StockSource != "paper") return default;
        if (MatchesStatus(data))
        {
            if (StockMode(data) == "paper" && StockEquity(data).HasValue) return default;
            var ledger = data.GetObj("paper_ledger");
            if (ledger.GetDouble("equity").HasValue && ledger.GetStr("mode") is "" or "paper"
                && ledger.GetStr("execution_mode") is "" or "paper") return ledger;
        }
        var channel = new MarketChannel("tradfi", Stock, "equity", true);
        var response = await api.GetSwrAsync(channel.BookUrl("SPY"), TimeSpan.FromSeconds(2), forceNetwork: refresh, suppressAuthEvent: true, timeoutSec: 8);
        var body = response.Data;
        var account = body.GetObj("account");
        return response.Ok && body.GetStr("account_source") == "paper" && account.GetStr("mode") == "paper"
            && account.GetStr("market") == "tradfi" && Compatible(account, Stock) && account.GetDouble("equity").HasValue
            && account.GetArr("positions").All(p => Compatible(p, "schwab"))
            && channel.AcceptsBook(body.GetObj("book"), "SPY") && Compatible(body, Stock)
            ? account : default;
    }

    public static double? StockEquity(JsonElement data) => StockMode(data) switch
    {
        "paper" => data.GetObj("status").GetDouble("equity") ?? data.GetObj("paper_ledger").GetDouble("equity"),
        "live" => data.GetObj("live_ledger").GetDouble("equity"),
        _ => null,
    };

    public const string PaperHint = "四小时策略超过五分钟没有新计算时提示滞后。行情更新也会写账本，不能据此判断策略仍在计算。";
    public static (string Label, bool Warn)? PaperCheck(JsonElement ledger)
    {
        if (ledger.GetStr("execution_mode") != "paper" || ledger.GetStr("strategy_mode") != "meta_carry_4h") return null;
        if (Stopped(ledger) == true) return ("已紧急停止", true);
        var meta = ledger.GetObj("meta_carry_meta");
        var summary = ledger.GetObj("meta_carry_summary");
        var now = DateTimeOffset.UtcNow;
        if (meta.GetStr("interval") != "4h" || DisplayClock.Parse(meta.GetStr("updated_utc")) is not { } scan ||
            DisplayClock.Parse(ledger.GetStr("updated_utc")) is not { } written || scan > written || written > now)
            return ("时间待核", true);
        if (!summary.TryProp("ok", out var ok) || ok.ValueKind is not (JsonValueKind.True or JsonValueKind.False))
            return ("计算待核", true);
        if (!ok.GetBoolean() || summary.GetStr("error").Length > 0 || meta.GetStr("error").Length > 0)
            return ("计算失败", true);
        return (now - scan).TotalMinutes > 5
            ? ($"{scan.AtDisplayZone():HH:mm} 滞后", true)
            : (scan.AtDisplayZone().ToString("HH:mm:ss"), false);
    }

    public static string EmptyPaperPositions(JsonElement ledger)
    {
        var summary = ledger.GetObj("meta_carry_summary");
        if (PaperCheck(ledger) is { Warn: false } && summary.GetDouble("symbols_evaluated") is > 0 and var count &&
            summary.GetDouble("target_count") == 0 && summary.GetDouble("pending_count") == 0)
            return $"本轮检查 {count:0} 个标的，均未达到开仓门槛";
        return "当前无持仓";
    }

    public bool MatchesCrypto(JsonElement data) =>
        MarketChannel.Normalize(data.GetStr("venue")) == Crypto
        && Compatible(data.GetObj("alpha_x"), Crypto);

    public bool MatchesRisk(JsonElement data)
    {
        var overall = data.GetObj("overall");
        return overall.ValueKind == JsonValueKind.Object &&
            (MarketChannel.Normalize(overall.GetStr("venue")) == Stock || Stock == "schwab" && overall.GetStr("venue").Length == 0);
    }

    public string StatusIssue(JsonElement data, bool crypto = false)
    {
        if (data.ValueKind != JsonValueKind.Object) return "读取失败";
        if (data.GetStr("account_source") == "unavailable") return "无匹配账本";
        if (!MatchesStatus(data, crypto)) return "渠道不匹配";
        return StockMode(data).Length == 0 ? "模式未核实" : "";
    }

    public bool MatchesStatus(JsonElement data, bool crypto = false)
    {
        var system = data.GetObj("system");
        var expected = crypto ? Crypto : Stock;
        string domain = system.GetStr("active_domain");
        if (data.ValueKind != JsonValueKind.Object || data.GetStr("account_source") == "unavailable"
            || domain.Length != 0 && domain != (crypto ? "crypto" : "tradfi")) return false;
        if (expected != "schwab" && system.GetStr("venue").Length == 0) return false;
        var paper = data.GetObj("paper_ledger");
        return Compatible(system, expected) && Compatible(data, expected) && Compatible(data.GetObj("status"), expected)
            && Compatible(paper, expected) && Compatible(paper.GetObj("paper_scope"), expected)
            && Compatible(data.GetObj("live_ledger"), expected);
    }

    private static bool Compatible(JsonElement data, string expected) =>
        data.GetStr("venue") is not { Length: > 0 } value || MarketChannel.Normalize(value) == expected;
}
