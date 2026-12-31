using System.IO;
using System.Text.Json;

namespace PrismQuantDesktop.Services;

public sealed class PriceAlertRule
{
    public string Id { get; set; } = Guid.NewGuid().ToString("N")[..8];
    public string Market { get; set; } = "tradfi"; // tradfi | crypto
    public string Venue { get; set; } = "";
    public string ProductType { get; set; } = "";
    internal MarketChannel Channel => new(Market, Venue, ProductType, true);
    public string Symbol { get; set; } = "NVDA";
    public string Condition { get; set; } = "above"; // above | below | pct_move
    public double Threshold { get; set; }
    public bool Enabled { get; set; } = true;
    public bool Once { get; set; }
    public string Message { get; set; } = "";
    public DateTime? ExpiresUtc { get; set; }
    internal double? Previous;
    internal DateTime LastSeen;
    internal bool Active => Enabled && !(ExpiresUtc <= DateTime.UtcNow);
    public DateTime? LastTriggeredUtc { get; set; }
}

/// <summary>
/// 预警绑定创建时的渠道与品种。缺少来源的旧规则保留并等待用户重新确认。
/// </summary>
public static class PriceAlertService
{
    private const string ConfigFileName = "desktop_alerts.json";
    private static List<PriceAlertRule>? _rules;
    private static readonly object Gate = new();

    public static event Action<PriceAlertRule, double, double?>? AlertTriggered;
    public static event Action? RulesChanged;

    public static IReadOnlyList<PriceAlertRule> GetAll()
    {
        lock (Gate)
        {
            EnsureLoadedLocked();
            return _rules!.ToList();
        }
    }

    public static IReadOnlyList<PriceAlertRule> GetForSymbol(string market, string symbol)
    {
        lock (Gate)
        {
            EnsureLoadedLocked();
            return _rules!.Where(r =>
                string.Equals(r.Market, market, StringComparison.OrdinalIgnoreCase)
                && string.Equals(r.Symbol, symbol, StringComparison.OrdinalIgnoreCase)).ToList();
        }
    }

    internal static PriceAlertRule AddRule(MarketChannel channel, string symbol, string condition, double threshold, bool once, int days, string message)
    {
        var rule = new PriceAlertRule
        {
            Market = channel.Market,
            Venue = channel.Venue,
            ProductType = channel.Product,
            Symbol = symbol.Trim().ToUpperInvariant(),
            Condition = condition,
            Threshold = threshold,
            Once = once, ExpiresUtc = days == 0 ? null : DateTime.UtcNow.AddDays(days), Message = message.Trim(),
            Enabled = true,
        };
        lock (Gate)
        {
            EnsureLoadedLocked();
            _rules!.Add(rule);
            SaveLocked();
        }
        RulesChanged?.Invoke();
        return rule;
    }

    internal static void BindRule(string id, MarketChannel channel)
    {
        lock (Gate)
        {
            EnsureLoadedLocked();
            var rule = _rules!.Find(r => r.Id == id && r.Market == channel.Market && !r.Channel.SupportsAlerts);
            if (rule == null || !channel.SupportsAlerts) return;
            rule.Venue = channel.Venue;
            rule.ProductType = channel.Product;
            rule.LastTriggeredUtc = null;
            SaveLocked();
        }
        RulesChanged?.Invoke();
    }

    internal static void Toggle(string id)
    {
        lock (Gate)
        {
            EnsureLoadedLocked();
            var rule = _rules!.Find(x => x.Id == id);
            if (rule == null || rule.ExpiresUtc <= DateTime.UtcNow) return;
            rule.Enabled = !rule.Enabled;
            rule.Previous = null;
            SaveLocked();
        }
        RulesChanged?.Invoke();
    }

    public static bool RemoveRule(string id)
    {
        bool removed;
        lock (Gate)
        {
            EnsureLoadedLocked();
            removed = _rules!.RemoveAll(r => r.Id == id) > 0;
            if (removed) SaveLocked();
        }
        if (removed) RulesChanged?.Invoke();
        return removed;
    }

    internal static void EvaluateQuote(MarketChannel source, string symbol, double price, double? changePct)
        => Evaluate(source, symbol, price, changePct, null);

    internal static void Evaluate(MarketChannel source, string symbol, double price, double? changePct, (double Previous, double Latest)? rsi)
    {
        if (!double.IsFinite(price) || price <= 0) return;
        List<PriceAlertRule>? hits = null;
        DateTime now = DateTime.UtcNow;
        lock (Gate)
        {
            EnsureLoadedLocked();
            foreach (var r in _rules!)
            {
                if (!r.Active || (r.Condition is "rsi_up" or "rsi_down") != rsi.HasValue || r.Channel != source || !string.Equals(r.Symbol, symbol, StringComparison.OrdinalIgnoreCase) ||
                    !double.IsFinite(r.Threshold) || r.Threshold <= 0) continue;
                double? previous = now - r.LastSeen <= TimeSpan.FromMinutes(2) ? r.Previous : null;
                r.Previous = price;
                r.LastSeen = now;
                if (r.LastTriggeredUtc.HasValue && (now - r.LastTriggeredUtc.Value) < TimeSpan.FromMinutes(3))
                    continue;

                bool hit = r.Condition switch
                {
                    "above" => price >= r.Threshold,
                    "below" => price <= r.Threshold,
                    "cross" => previous < r.Threshold && price >= r.Threshold || previous > r.Threshold && price <= r.Threshold,
                    "up" => previous < r.Threshold && price >= r.Threshold,
                    "down" => previous > r.Threshold && price <= r.Threshold,
                    "rsi_up" => rsi?.Previous < r.Threshold && rsi?.Latest >= r.Threshold,
                    "rsi_down" => rsi?.Previous > r.Threshold && rsi?.Latest <= r.Threshold,
                    "pct_move" => changePct.HasValue && double.IsFinite(changePct.Value) && Math.Abs(changePct.Value) >= r.Threshold,
                    _ => false,
                };
                if (hit)
                {
                    r.LastTriggeredUtc = now;
                    if (r.Once) r.Enabled = false;
                    hits ??= [];
                    hits.Add(r);
                }
            }
            if (hits != null) SaveLocked();
        }
        if (hits != null)
        {
            foreach (var h in hits)
                AlertTriggered?.Invoke(h, price, changePct);
        }
    }

    public static string DescribeRule(PriceAlertRule r)
    {
        string name = r.Channel.SupportsAlerts ? r.Channel.Label : "未绑定，已暂停";
        string threshold = QuoteDisplay.Price(r.Threshold);
        string condition = r.Condition switch
        {
            "above" => $"≥ {threshold}",
            "below" => $"≤ {threshold}",
            "cross" => $"穿过 {threshold}",
            "up" => $"上穿 {threshold}",
            "down" => $"下穿 {threshold}",
            "rsi_up" => $"1m RSI(14) ↑ {threshold}",
            "rsi_down" => $"1m RSI(14) ↓ {threshold}",
            "pct_move" => $"涨跌幅绝对值 ≥ {threshold}%",
            _ => "未知条件",
        };
        return $"{name} · {r.Symbol} {condition}" + (string.IsNullOrWhiteSpace(r.Message) ? "" : " · " + r.Message);
    }

    private static void EnsureLoadedLocked()
    {
        if (_rules != null) return;
        var loaded = DesktopPaths.ReadJson<List<PriceAlertRule>>(ConfigFileName);
        _rules = loaded ?? [];
    }

    private static void SaveLocked()
    {
        DesktopPaths.WriteJsonAtomic(ConfigFileName, _rules ?? [], indented: true);
    }
}
