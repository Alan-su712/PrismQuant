using System.IO;
using System.Text.Json;

namespace PrismQuantDesktop.Services;

public sealed record WatchEntry(string Symbol, bool Pinned);

/// <summary>
/// 自定义可排序、可置顶的自选股服务（美股 / 加密双市场独立维护，自动持久化至程序同级 desktop_watchlist.json）。
/// </summary>
public static class WatchlistService
{
    private const string ConfigFileName = "desktop_watchlist.json";

    public static readonly string[] DefaultTradfi =
    [
        "SPY", "QQQ", "NVDA", "AAPL", "MSFT", "TSLA", "AMZN", "META", "AVGO", "MU", "GOOGL", "AMD", "TLT", "GLD"
    ];

    public static readonly string[] DefaultCrypto =
    [
        "BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "DOGEUSDT", "AVAXUSDT", "LINKUSDT", "ADAUSDT", "SUIUSDT", "LTCUSDT", "DOTUSDT"
    ];

    private static List<WatchEntry> _tradfi = [];
    private static List<WatchEntry> _crypto = [];
    private static bool _loaded;

    public static event Action<string>? WatchlistChanged;

    private sealed class WatchStoreDto
    {
        public List<WatchEntry>? Tradfi { get; set; }
        public List<WatchEntry>? Crypto { get; set; }
    }

    private static void EnsureLoaded()
    {
        if (_loaded) return;
        _loaded = true;
        var dto = DesktopPaths.ReadJson<WatchStoreDto>(ConfigFileName);
        if (dto?.Tradfi != null && dto.Tradfi.Count > 0)
            _tradfi = Dedupe(dto.Tradfi);
        if (dto?.Crypto != null && dto.Crypto.Count > 0)
            _crypto = Dedupe(dto.Crypto);

        if (_tradfi.Count == 0)
            _tradfi = DefaultTradfi.Select((s, i) => new WatchEntry(s, i < 3)).ToList();
        if (_crypto.Count == 0)
            _crypto = DefaultCrypto.Select((s, i) => new WatchEntry(s, i < 3)).ToList();
    }

    private static List<WatchEntry> Dedupe(IEnumerable<WatchEntry> src)
    {
        var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        var list = new List<WatchEntry>();
        foreach (var e in src)
        {
            string sym = (e.Symbol ?? "").Trim().ToUpperInvariant();
            if (string.IsNullOrEmpty(sym) || !seen.Add(sym)) continue;
            list.Add(new WatchEntry(sym, e.Pinned));
        }
        return list;
    }

    private static List<WatchEntry> GetList(string market)
    {
        EnsureLoaded();
        return string.Equals(market, "crypto", StringComparison.OrdinalIgnoreCase) ? _crypto : _tradfi;
    }

    private static void Save(string market)
    {
        var dto = new WatchStoreDto { Tradfi = _tradfi, Crypto = _crypto };
        DesktopPaths.WriteJsonAtomic(ConfigFileName, dto, indented: true);
        WatchlistChanged?.Invoke(market);
    }

    private static string NormSym(string market, string raw)
    {
        string s = (raw ?? "").Trim().ToUpperInvariant().Replace("/", "").Replace("-", "");
        if (string.Equals(market, "crypto", StringComparison.OrdinalIgnoreCase)
            && !string.IsNullOrEmpty(s)
            && !s.EndsWith("USDT", StringComparison.Ordinal)
            && !s.EndsWith("USDC", StringComparison.Ordinal))
        {
            s += "USDT";
        }
        return s;
    }

    public static IReadOnlyList<WatchEntry> GetOrdered(string market)
    {
        var list = GetList(market);
        return list.Where(x => x.Pinned).Concat(list.Where(x => !x.Pinned)).ToList();
    }

    public static bool Contains(string market, string symbol)
    {
        string sym = NormSym(market, symbol);
        return GetList(market).Any(x => string.Equals(x.Symbol, sym, StringComparison.OrdinalIgnoreCase));
    }

    public static bool IsPinned(string market, string symbol)
    {
        string sym = NormSym(market, symbol);
        return GetList(market).Any(x => string.Equals(x.Symbol, sym, StringComparison.OrdinalIgnoreCase) && x.Pinned);
    }

    public static string AddOrPin(string market, string symbol, bool pin = false)
    {
        string sym = NormSym(market, symbol);
        if (string.IsNullOrEmpty(sym)) return "";
        var list = GetList(market);
        int idx = list.FindIndex(x => string.Equals(x.Symbol, sym, StringComparison.OrdinalIgnoreCase));
        if (idx >= 0)
        {
            if (pin && !list[idx].Pinned)
            {
                list.RemoveAt(idx);
                list.Insert(0, new WatchEntry(sym, true));
                Save(market);
            }
            return sym;
        }
        if (pin) list.Insert(0, new WatchEntry(sym, true));
        else list.Add(new WatchEntry(sym, false));
        Save(market);
        return sym;
    }

    public static bool TogglePin(string market, string symbol)
    {
        string sym = NormSym(market, symbol);
        if (string.IsNullOrEmpty(sym)) return false;
        var list = GetList(market);
        int idx = list.FindIndex(x => string.Equals(x.Symbol, sym, StringComparison.OrdinalIgnoreCase));
        if (idx < 0)
        {
            list.Insert(0, new WatchEntry(sym, true));
            Save(market);
            return true;
        }
        bool nextPin = !list[idx].Pinned;
        list[idx] = new WatchEntry(sym, nextPin);
        if (nextPin)
        {
            var entry = list[idx];
            list.RemoveAt(idx);
            list.Insert(0, entry);
        }
        Save(market);
        return nextPin;
    }

    public static void Move(string market, string symbol, int delta)
    {
        string sym = NormSym(market, symbol);
        var ordered = GetOrdered(market).ToList();
        int idx = ordered.FindIndex(x => string.Equals(x.Symbol, sym, StringComparison.OrdinalIgnoreCase));
        if (idx < 0) return;
        int target = Math.Clamp(idx + delta, 0, ordered.Count - 1);
        if (target == idx) return;
        // 保持置顶分组边界一致：不能跨越置顶/非置顶区
        if (ordered[target].Pinned != ordered[idx].Pinned) return;
        (ordered[idx], ordered[target]) = (ordered[target], ordered[idx]);
        var list = GetList(market);
        list.Clear();
        list.AddRange(ordered);
        Save(market);
    }

    public static bool Remove(string market, string symbol)
    {
        string sym = NormSym(market, symbol);
        var list = GetList(market);
        if (list.Count <= 1) return false;
        int removed = list.RemoveAll(x => string.Equals(x.Symbol, sym, StringComparison.OrdinalIgnoreCase));
        if (removed > 0)
        {
            Save(market);
            return true;
        }
        return false;
    }

    public static void ResetDefault(string market)
    {
        EnsureLoaded();
        if (string.Equals(market, "crypto", StringComparison.OrdinalIgnoreCase))
            _crypto = DefaultCrypto.Select((s, i) => new WatchEntry(s, i < 3)).ToList();
        else
            _tradfi = DefaultTradfi.Select((s, i) => new WatchEntry(s, i < 3)).ToList();
        Save(market);
    }
}
