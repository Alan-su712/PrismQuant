using System.Globalization;
using System.Text.Json;

namespace PrismQuantDesktop.Services;

// 只保留展示和比较所需的配置，不保存认证因子。
internal sealed record ExecutionAuthorization(
    string Venue, string Mode, bool Automatic, string Strategy, string CryptoStrategy,
    decimal StocksLimit, decimal FuturesLimit, bool AllStrategies, string UpdatedAt,
    bool Prediction, bool DryRun, string Product, string Scope, int Leverage, bool Enrolled, bool Sealed)
{
    public bool Crypto => Venue is "binance" or "bybit" or "okx" or "bitget" or "gateio" or "kucoin" or "hyperliquid";
    public bool Supported => Venue is "schwab" or "ibkr" or "binance" or "bybit" or "okx";
    public bool Off => Mode == "paper" && !Automatic && !Prediction;
    public bool On => Mode == "live" && Automatic;
    public string CurrentStrategy => Crypto ? CryptoStrategy : Strategy;
    public decimal Limit => Crypto ? FuturesLimit : StocksLimit;
    public string ProductLabel => !Crypto ? "美股" : Product switch
    {
        "spot" => "现货", "usdm_futures" => "稳定币本位合约", "carry_arb" => "期现套利", _ => "产品待核对",
    };
    public string ScopeLabel => Scope switch
    {
        "crypto_major" => "主流加密资产", "tradfi_perps" => "传统资产永续", "both" => "加密与传统资产永续", _ => "范围待核对",
    };

    public object Expected => new
    {
        venue = Venue, execution_mode = Mode, live_auto_trade_enabled = Automatic,
        strategy_mode = Strategy, crypto_strategy_mode = CryptoStrategy,
        live_tradfi_capital_cap_usd = StocksLimit, futures_live_capital_cap_usd = FuturesLimit,
        live_unlock_all_strategies = AllStrategies, updated_at = UpdatedAt,
    };

    public static bool? Flag(JsonElement data, string key) =>
        data.TryProp(key, out var value) && value.ValueKind is JsonValueKind.True or JsonValueKind.False
            ? value.GetBoolean() : null;

    private static decimal? Number(JsonElement data, string key) =>
        data.TryProp(key, out var item) && item.ValueKind == JsonValueKind.Number && item.TryGetDecimal(out decimal d) ? d : null;

    public static bool TryLimit(string? raw, out decimal limit)
    {
        string text = raw?.Trim() ?? "";
        return decimal.TryParse(text, NumberStyles.AllowDecimalPoint, CultureInfo.InvariantCulture, out limit)
            && limit >= 1 && !text.EndsWith('.') && (text.IndexOf('.') < 0 || text.Length - text.IndexOf('.') <= 3);
    }

    public static ExecutionAuthorization? Read(JsonElement snapshot)
    {
        var cfg = snapshot.GetObj("config");
        var vault = snapshot.GetObj("security_vault");
        static string Text(JsonElement obj, string key) => obj.TryProp(key, out var el) && el.ValueKind == JsonValueKind.String
            ? el.GetString() ?? "" : "";
        string venue = Text(cfg, "venue"), mode = Text(cfg, "execution_mode");
        string us = Text(cfg, "strategy_mode"), crypto = Text(cfg, "crypto_strategy_mode");
        if (Flag(snapshot, "ok") == false || string.IsNullOrWhiteSpace(venue) || mode is not ("live" or "paper") ||
            string.IsNullOrWhiteSpace(us) || string.IsNullOrWhiteSpace(crypto) ||
            Flag(cfg, "live_auto_trade_enabled") is not bool automatic ||
            Flag(cfg, "live_unlock_all_strategies") is not bool all ||
            Flag(cfg, "prediction_live_enabled") is not bool prediction ||
            Flag(cfg, "dry_run_orders") is not bool dry ||
            Flag(vault, "enrolled") is not bool enrolled ||
            Flag(vault, "sealed") is not bool locked ||
            Number(cfg, "live_tradfi_capital_cap_usd") is not decimal stocks || stocks < 1 ||
            Number(cfg, "futures_live_capital_cap_usd") is not decimal futures || futures < 1 ||
            !cfg.TryProp("updated_at", out var version) || version.ValueKind != JsonValueKind.String ||
            !cfg.TryProp("futures_leverage", out var lev) || lev.ValueKind != JsonValueKind.Number || !lev.TryGetInt32(out var leverage))
            return null;
        var result = new ExecutionAuthorization(venue, mode, automatic, us, crypto, stocks, futures, all, version.GetString()!,
            prediction, dry, Text(cfg, "crypto_exec_mode"), Text(cfg, "crypto_trade_scope"), leverage, enrolled, enrolled && locked);
        return result;
    }

    public string Blocker(AccountScope accounts, JsonElement status)
    {
        if (!Off) return On ? "量化实盘已获授权。" : "其他实盘权限仍在生效，请先切回模拟。";
        if (!Supported) return "该渠道未接入量化实盘授权。";
        if (Sealed) return "金库已封存。请先解封，再重新核对授权。";
        if (Crypto && (Leverage <= 0 || Product is not ("spot" or "usdm_futures" or "carry_arb") ||
            Scope is not ("crypto_major" or "tradfi_perps" or "both"))) return "合约参数不完整，请先核对设置。";
        if (Venue != (Crypto ? accounts.Crypto : accounts.Stock)) return "账户已变化，请先刷新交易渠道。";
        if (AccountScope.Stopped(status) == true) return "急停已触发，禁止开启实盘。";
        var system = status.GetObj("system");
        if (Flag(status, "ok") == false || !accounts.MatchesStatus(status, Crypto) || system.GetStr("venue") != Venue ||
            system.GetStr("active_domain") != (Crypto ? "crypto" : "tradfi") ||
            AccountScope.Stopped(status) != false || system.GetStr("execution_mode") != Mode ||
            Flag(system, "live_auto_trade_enabled") != Automatic ||
            !system.TryProp("config_updated_at", out var time) || time.ValueKind != JsonValueKind.String || time.GetString() != UpdatedAt ||
            Flag(system, "dry_run_orders") != DryRun)
            return "渠道、版本、模式或急停状态未核实，请刷新。";
        if (Crypto && (system.GetStr("crypto_exec_mode") != Product || system.GetStr("crypto_trade_scope") != Scope ||
            Number(system, "futures_leverage") != Leverage)) return "产品、交易范围或杠杆已变化，请刷新。";
        if (Flag(system, "live_credentials_ready") != true) return "当前渠道未确认可用凭据，请先检查交易渠道。";
        return "";
    }

    public string Activity(JsonElement data)
    {
        var activity = data.GetObj("status");
        string mode = activity.GetStr("mode");
        if (activity.GetStr("venue") != Venue || activity.GetStr("domain") != (Crypto ? "crypto" : "tradfi") ||
            mode is not ("live" or "paper") || Flag(activity, "dry_run") is not bool dry ||
            !activity.TryProp("heartbeat_utc", out var time) || time.ValueKind != JsonValueKind.String ||
            !time.TryGetDateTimeOffset(out var stamp) || time.GetString() is not { Length: >= 20 } iso ||
            iso[10] != 'T' || iso[^1] != 'Z' && iso[^6] is not ('+' or '-') ||
            (DateTimeOffset.UtcNow - stamp).TotalSeconds is < 0 or > 120) return "近期活动未核实";
        return $"最近心跳 {stamp.AtDisplayZone():HH:mm:ss}  ·  {(mode == "paper" ? "模拟" : "实盘")}  ·  {(dry ? "演练" : "非演练")}";
    }

    public bool MatchesReceipt(JsonElement receipt, decimal limit) =>
        Flag(receipt, "ok") == true && receipt.GetStr("venue") == Venue && receipt.GetStr("execution_mode") == "live" &&
        Flag(receipt, "live_auto_trade_enabled") == true && Flag(receipt, "live_unlock_all_strategies") == AllStrategies &&
        Number(receipt, "live_capital_cap_usd") == limit;

    public bool MatchesArmed(ExecutionAuthorization? current, decimal limit)
    {
        if (current is not { On: true }) return false;
        var expected = this with
        {
            Mode = "live", Automatic = true, UpdatedAt = current.UpdatedAt,
            StocksLimit = Crypto ? StocksLimit : limit, FuturesLimit = Crypto ? limit : FuturesLimit,
        };
        return current == expected;
    }
}
