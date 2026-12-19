using System.IO;
using System.Text.Json;

namespace PrismQuantDesktop.Services;

public sealed class PriceAlertRule
{
    public string Id { get; set; } = Guid.NewGuid().ToString("N")[..8];
    public string Market { get; set; } = "tradfi"; // tradfi | crypto
    public string Symbol { get; set; } = "NVDA";
    public string Condition { get; set; } = "above"; // above | below | pct_move
    public double Threshold { get; set; }
    public bool Enabled { get; set; } = true;
    public DateTime? LastTriggeredUtc { get; set; }
}

/// <summary>
/// 桌面端专属：本地价格异动预警引擎（支持上穿 / 下破 / 涨跌幅异动阈值，自动持久化与冷却防刷屏）。
/// 随 3s 全局行情心跳自动评估，即使主窗最小化至系统托盘也能第一时间推送桌面预警。
/// </summary>
public static class PriceAlertService
{
    private const string ConfigFileName = "desktop_alerts.json";
    private static List<PriceAlertRule>? _rules;
    private static readonly object Gate = new();

    public static event Action<PriceAlertRule, double, double>? AlertTriggered;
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

    public static PriceAlertRule AddRule(string market, string symbol, string condition, double threshold)
    {
        var rule = new PriceAlertRule
        {
            Market = market.ToLowerInvariant(),
            Symbol = symbol.Trim().ToUpperInvariant(),
            Condition = condition,
            Threshold = threshold,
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

    public static void EvaluateQuote(string market, string symbol, double price, double changePct)
    {
        if (price <= 0) return;
        List<PriceAlertRule>? hits = null;
        DateTime now = DateTime.UtcNow;
        lock (Gate)
        {
            EnsureLoadedLocked();
            foreach (var r in _rules!)
            {
                if (!r.Enabled) continue;
                if (!string.Equals(r.Market, market, StringComparison.OrdinalIgnoreCase)
                    || !string.Equals(r.Symbol, symbol, StringComparison.OrdinalIgnoreCase))
                    continue;
                if (r.LastTriggeredUtc.HasValue && (now - r.LastTriggeredUtc.Value) < TimeSpan.FromMinutes(3))
                    continue;

                bool hit = r.Condition switch
                {
                    "above" => price >= r.Threshold,
                    "below" => price <= r.Threshold,
                    "pct_move" => Math.Abs(changePct) >= Math.Abs(r.Threshold),
                    _ => false,
                };
                if (hit)
                {
                    r.LastTriggeredUtc = now;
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

    public static string DescribeRule(PriceAlertRule r) => r.Condition switch
    {
        "above" => $"{r.Symbol} 上穿 ${r.Threshold:N2}",
        "below" => $"{r.Symbol} 下破 ${r.Threshold:N2}",
        "pct_move" => $"{r.Symbol} 涨跌幅波动 ≥ {r.Threshold:F1}%",
        _ => $"{r.Symbol} 预警 {r.Threshold}",
    };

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
