using System.Collections.Concurrent;
using System.IO;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;

namespace PrismQuantDesktop.Services;

/// <summary>
/// 桌面端两级持久化 SWR 缓存（内存 ConcurrentDictionary + %LocalAppData%\PrismQuant\cache 磁盘快照）。
/// 重启应用后依然能在 &lt;30ms 内秒开上一轮研究台分析结果与热门股票/加密 K 线，后台静默更新。
/// </summary>
public static class DesktopCacheService
{
    public sealed record CacheSnapshot(JsonElement Data, DateTime SavedUtc);

    private const int MaxMemEntries = 128;
    private static readonly ConcurrentDictionary<string, CacheSnapshot> Mem = new(StringComparer.Ordinal);
    private static string CacheDir => DesktopPaths.CacheDir;
    private static int _preloaded;

    private static readonly string[] HotBootKeys =
    [
        "home_status_v1",
        "home_autopilot_v1",
        "mkt_mtm_tradfi_v1",
        "mkt_mtm_crypto_v1",
        "mkt_status_v1",
        "cr_omni_binance_all",
        "cr_attr_v1",
        "cr_carry_v1",
        "pred_overview_v1",
        "pred_route_a_v1",
        "rv_overview_v1",
        "rv_sec_v1",
        "rv_surv_v1",
        "rv_pa_v1",
        "rv_rec_v1",
        "jnl_ledger_v1",
        "opt_chain_SPY_30",
        "opt_chain_QQQ_30",
        "opt_chain_NVDA_30",
        "kline_tradfi_NVDA_1h",
        "kline_crypto_BTCUSDT_1h",
    ];

    /// <summary>冷启动时在后台线程池并行将高频磁盘缓存预热至内存，杜绝 UI 线程同步读盘卡顿。</summary>
    public static void PreloadHotDiskKeysAsync()
    {
        if (Interlocked.Exchange(ref _preloaded, 1) != 0) return;
        _ = Task.Run(() =>
        {
            Parallel.ForEach(HotBootKeys, new ParallelOptions { MaxDegreeOfParallelism = 4 }, key =>
            {
                try
                {
                    if (Mem.ContainsKey(key)) return;
                    string path = KeyToPath(key);
                    if (!File.Exists(path)) return;
                    DateTime mtime = File.GetLastWriteTimeUtc(path);
                    string raw = File.ReadAllText(path, Encoding.UTF8);
                    if (string.IsNullOrWhiteSpace(raw)) return;
                    using var doc = JsonDocument.Parse(raw);
                    Mem[key] = new CacheSnapshot(doc.RootElement.Clone(), mtime);
                }
                catch { }
            });
        });
    }

    private static string KeyToPath(string key)
    {
        string safePrefix = new string(key.Take(32).Select(c => char.IsLetterOrDigit(c) || c == '_' || c == '-' ? c : '_').ToArray());
        byte[] hash = SHA256.HashData(Encoding.UTF8.GetBytes(key));
        string hex = Convert.ToHexString(hash)[..16].ToLowerInvariant();
        return Path.Combine(CacheDir, $"{safePrefix}_{hex}.json");
    }

    public static bool TryGet(string key, out JsonElement data, out DateTime savedUtc, TimeSpan? maxAge = null)
    {
        if (Mem.TryGetValue(key, out var hit))
        {
            if (maxAge == null || (DateTime.UtcNow - hit.SavedUtc) <= maxAge.Value)
            {
                data = hit.Data;
                savedUtc = hit.SavedUtc;
                return true;
            }
        }

        try
        {
            string path = KeyToPath(key);
            if (File.Exists(path))
            {
                DateTime mtime = File.GetLastWriteTimeUtc(path);
                if (maxAge != null && (DateTime.UtcNow - mtime) > maxAge.Value)
                {
                    data = default;
                    savedUtc = default;
                    return false;
                }
                string raw = File.ReadAllText(path, Encoding.UTF8);
                if (!string.IsNullOrWhiteSpace(raw))
                {
                    using var doc = JsonDocument.Parse(raw);
                    var cloned = doc.RootElement.Clone();
                    Mem[key] = new CacheSnapshot(cloned, mtime);
                    data = cloned;
                    savedUtc = mtime;
                    return true;
                }
            }
        }
        catch { }

        data = default;
        savedUtc = default;
        return false;
    }

    public static void Set(string key, JsonElement data)
    {
        if (data.ValueKind is JsonValueKind.Undefined or JsonValueKind.Null) return;
        var cloned = data.Clone();
        var now = DateTime.UtcNow;
        if (Mem.Count >= MaxMemEntries && !Mem.ContainsKey(key))
        {
            // 有界淘汰最旧 24 条，确保 7×24 运行内存不泄漏
            foreach (var oldKey in Mem.OrderBy(kv => kv.Value.SavedUtc).Take(24).Select(kv => kv.Key).ToList())
                Mem.TryRemove(oldKey, out _);
        }
        Mem[key] = new CacheSnapshot(cloned, now);

        string raw;
        try { raw = cloned.GetRawText(); }
        catch { return; }

        _ = Task.Run(() =>
        {
            try
            {
                Directory.CreateDirectory(CacheDir);
                string path = KeyToPath(key);
                string tmp = path + ".tmp";
                File.WriteAllText(tmp, raw, Encoding.UTF8);
                File.Move(tmp, path, overwrite: true);
            }
            catch { }
        });
    }

    public static void ClearAll()
    {
        Mem.Clear();
        _ = Task.Run(() =>
        {
            try
            {
                if (!Directory.Exists(CacheDir)) return;
                foreach (var f in Directory.EnumerateFiles(CacheDir, "*.json"))
                {
                    try { File.Delete(f); } catch { }
                }
            }
            catch { }
        });
    }

    public static void ClearByPrefix(string prefix)
    {
        foreach (var k in Mem.Keys)
        {
            if (k.StartsWith(prefix, StringComparison.Ordinal))
                Mem.TryRemove(k, out _);
        }
        _ = Task.Run(() =>
        {
            try
            {
                if (!Directory.Exists(CacheDir)) return;
                string safe = new string(prefix.Take(32).Select(c => char.IsLetterOrDigit(c) || c == '_' || c == '-' ? c : '_').ToArray());
                foreach (var f in Directory.EnumerateFiles(CacheDir, $"{safe}*.json"))
                {
                    try { File.Delete(f); } catch { }
                }
            }
            catch { }
        });
    }

    public static string FormatAgeBadge(DateTime savedUtc)
    {
        var local = savedUtc.ToLocalTime();
        var span = DateTime.UtcNow - savedUtc;
        if (span.TotalMinutes < 1) return LocaleService.T($"缓存 {local:HH:mm:ss}", $"Cached {local:HH:mm:ss}");
        if (span.TotalHours < 24) return LocaleService.T($"缓存 {local:HH:mm}", $"Cached {local:HH:mm}");
        return LocaleService.T($"缓存 {local:MM-dd HH:mm}", $"Cached {local:MM-dd HH:mm}");
    }
}
