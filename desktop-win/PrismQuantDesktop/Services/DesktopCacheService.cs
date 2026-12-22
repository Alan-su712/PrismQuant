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

    private sealed class MemEntry
    {
        public JsonElement Data;
        public DateTime SavedUtc;
        public long LastAccessTicks;
    }

    private const int MaxMemEntries = 120;
    private static readonly object EvictLock = new();
    private static readonly ConcurrentDictionary<string, MemEntry> Mem = new(StringComparer.Ordinal);
    private static readonly ConcurrentDictionary<string, byte> DiskLoading = new(StringComparer.Ordinal);
    private static string CacheDir => DesktopPaths.CacheDir;
    private static int _preloaded;

    private static readonly string[] HotBootKeys =
    [
        "home_status_v1",
        "home_status_tradfi_v1",
        "home_status_crypto_v1",
        "home_autopilot_v1",
        "mkt_mtm_tradfi_v1",
        "mkt_mtm_crypto_v1",
        "mkt_status_v1",
        "mkt_curve_SPY",
        "mkt_curve_QQQ",
        "mkt_curve_DIA",
        "mkt_curve_BTCUSDT",
        "mkt_curve_ETHUSDT",
        "mkt_curve_SOLUSDT",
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
        "settings_v1",
        "inst_altdata_v2",
        "inst_multipod_blueprint_v2",
        "inst_hypotheses_v2",
        "inst_tca_v2",
        "inst_drift_v2",
        "res_ai_dispatcher_status",
        "res_ai_shadow_status",
        "res_ai_shadow_cands",
        "opt_chain_SPY_30",
        "opt_chain_QQQ_30",
        "opt_chain_NVDA_30",
        "kline_tradfi_NVDA_1h",
        "kline_tradfi_SPY_1h",
        "kline_tradfi_QQQ_1h",
        "kline_crypto_BTCUSDT_1h",
        "kline_crypto_ETHUSDT_1h",
        "term_snap_tradfi_NVDA_1h_paper",
        "term_snap_crypto_BTCUSDT_1h_paper",
    ];

    /// <summary>冷启动时在后台线程池并行将高频磁盘缓存预热至内存，杜绝 UI 线程同步读盘卡顿。</summary>
    public static void PreloadHotDiskKeysAsync()
    {
        if (Interlocked.Exchange(ref _preloaded, 1) != 0) return;
        _ = Task.Run(() =>
        {
            Parallel.ForEach(HotBootKeys, new ParallelOptions { MaxDegreeOfParallelism = 4 }, key =>
            {
                TryLoadFromDiskIntoMem(key);
            });
        });
    }

    private static bool TryLoadFromDiskIntoMem(string key, out MemEntry? loaded)
    {
        loaded = null;
        try
        {
            string path = KeyToPath(key);
            if (!File.Exists(path)) return false;
            DateTime mtime = File.GetLastWriteTimeUtc(path);
            string raw = File.ReadAllText(path, Encoding.UTF8);
            if (string.IsNullOrWhiteSpace(raw)) return false;
            using var doc = JsonDocument.Parse(raw);
            var entry = new MemEntry
            {
                Data = doc.RootElement.Clone(),
                SavedUtc = mtime,
                LastAccessTicks = DateTime.UtcNow.Ticks,
            };
            Mem[key] = entry;
            EnforceMemoryCap(key);
            loaded = entry;
            return true;
        }
        catch
        {
            return false;
        }
    }

    private static void TryLoadFromDiskIntoMem(string key)
    {
        if (Mem.ContainsKey(key)) return;
        TryLoadFromDiskIntoMem(key, out _);
    }

    /// <summary>纯内存微秒级非阻塞读取（绝不在 UI 线程同步读盘）；若内存未命中则后台静默拉取磁盘副本。</summary>
    public static bool TryGetMemoryOnly(string key, out JsonElement data, out DateTime savedUtc, TimeSpan? maxAge = null)
    {
        if (Mem.TryGetValue(key, out var hit))
        {
            if (maxAge == null || (DateTime.UtcNow - hit.SavedUtc) <= maxAge.Value)
            {
                hit.LastAccessTicks = DateTime.UtcNow.Ticks;
                data = hit.Data;
                savedUtc = hit.SavedUtc;
                return true;
            }
        }
        else if (DiskLoading.TryAdd(key, 1))
        {
            _ = Task.Run(() =>
            {
                try { TryLoadFromDiskIntoMem(key); }
                finally { DiskLoading.TryRemove(key, out _); }
            });
        }

        data = default;
        savedUtc = default;
        return false;
    }

    public static bool IsFresh(string key, TimeSpan maxAge)
    {
        return Mem.TryGetValue(key, out var hit) && (DateTime.UtcNow - hit.SavedUtc) <= maxAge;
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
                hit.LastAccessTicks = DateTime.UtcNow.Ticks;
                data = hit.Data;
                savedUtc = hit.SavedUtc;
                return true;
            }
        }

        if (TryLoadFromDiskIntoMem(key, out var diskEntry) && diskEntry != null)
        {
            if (maxAge == null || (DateTime.UtcNow - diskEntry.SavedUtc) <= maxAge.Value)
            {
                data = diskEntry.Data;
                savedUtc = diskEntry.SavedUtc;
                return true;
            }
        }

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
            EnforceMemoryCap(key);
        Mem[key] = new MemEntry
        {
            Data = cloned,
            SavedUtc = now,
            LastAccessTicks = now.Ticks,
        };
        EnforceMemoryCap(key);

        string raw;
        try { raw = cloned.GetRawText(); }
        catch { return; }

        _ = Task.Run(() =>
        {
            try
            {
                Directory.CreateDirectory(CacheDir);
                string path = KeyToPath(key);
                string tmp = $"{path}.{Guid.NewGuid():N}.tmp";
                File.WriteAllText(tmp, raw, Encoding.UTF8);
                File.Move(tmp, path, overwrite: true);
            }
            catch { }
        });
    }

    private static void EnforceMemoryCap(string keepKey)
    {
        if (Mem.Count <= MaxMemEntries) return;
        lock (EvictLock)
        {
            int overflow = Mem.Count - MaxMemEntries;
            if (overflow <= 0) return;
            // 一次多腾出少量槽位（最多 16），避免稳态频繁排序扫描
            int removeCount = Math.Min(Mem.Count - 1, overflow + Math.Min(16, MaxMemEntries / 8));
            foreach (var oldKey in Mem
                .Where(kv => !string.Equals(kv.Key, keepKey, StringComparison.Ordinal))
                .OrderBy(kv => kv.Value.LastAccessTicks)
                .Take(removeCount)
                .Select(kv => kv.Key)
                .ToList())
            {
                Mem.TryRemove(oldKey, out _);
            }
        }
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
