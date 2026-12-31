using System.Collections.Concurrent;
using System.IO;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using PrismQuantDesktop.Controls;

namespace PrismQuantDesktop.Services;

/// <summary>账户、设置、账本和通用接口响应只保留在本次会话。允许跨启动复用的行情与研究结果单独列出。</summary>
public static class DesktopCacheService
{
    public sealed record CacheSnapshot(JsonElement Data, DateTime SavedUtc);

    private sealed class MemEntry
    {
        public JsonElement Data;
        public List<CandleBar>? Bars;
        public DateTime SavedUtc;
        public long LastAccessTicks;
    }

    private const int MaxMemEntries = 120;
    private static readonly object EvictLock = new();
    private static readonly HashSet<string> ResidentKeys = new();

    internal static void ReserveHistories(IEnumerable<string> keys)
    {
        lock (EvictLock)
        {
            ResidentKeys.Clear();
            ResidentKeys.UnionWith(keys);
        }
    }
    private static readonly ConcurrentDictionary<string, MemEntry> Mem = new(StringComparer.Ordinal);
    private static readonly ConcurrentDictionary<string, byte> DiskLoading = new(StringComparer.Ordinal);
    private static string CacheDir => DesktopPaths.CacheDir;
    private static int _preloaded;

    private static bool CanPersist(string key) =>
        key.StartsWith("bars_v3_", StringComparison.Ordinal) ||
        key.StartsWith("opt_chain_", StringComparison.Ordinal) || key == "opt_recent_syms_v1" ||
        key.StartsWith("res_cs_", StringComparison.Ordinal) || key.StartsWith("res_fac_", StringComparison.Ordinal) ||
        key.StartsWith("res_sim_", StringComparison.Ordinal) || key.StartsWith("res_reg_", StringComparison.Ordinal) ||
        key.StartsWith("res_feat_", StringComparison.Ordinal) || key.StartsWith("res_cta_", StringComparison.Ordinal) ||
        key is "inst_altdata_v2" or "inst_multipod_blueprint_v2";

    private static long _sessionVersion;
    internal static long SessionVersion => Interlocked.Read(ref _sessionVersion);

    internal static void ClearSession()
    {
        lock (EvictLock)
        {
            ResidentKeys.Clear();
            Interlocked.Increment(ref _sessionVersion);
            foreach (string key in Mem.Keys)
                if (!CanPersist(key)) Mem.TryRemove(key, out _);
        }
    }

    internal static void SetForSession(string key, JsonElement data, long version)
    {
        if (key.StartsWith("bars_v3_", StringComparison.Ordinal))
        {
            lock (HistoryLocks[key.GetHashCode() & 31])
                if (version == SessionVersion) Store(key, data);
            return;
        }
        lock (EvictLock)
            if (version == _sessionVersion) Store(key, data);
    }

    private static IEnumerable<string> HotBootKeys()
    {
        foreach (var (market, symbol, iv) in BackgroundWarmupService.HotKlines)
            yield return MarketChannel.Select(market, market == "crypto" ? "binance" : "schwab", "auto").CandleKey(symbol, iv);
        yield return BackgroundWarmupService.ResearchCsKey("tradfi_50", "1d", 3000, "csmom_vol_adj", 8);
        yield return BackgroundWarmupService.ResearchRegKey("tradfi_50", "NVDA", "1d", 3000);
        yield return BackgroundWarmupService.ResearchFeatKey("tradfi_50", "NVDA", "1d", 3000);
        yield return "opt_chain_SPY_30";
        yield return "opt_chain_QQQ_30";
        yield return "opt_chain_NVDA_30";
    }

    /// <summary>冷启动时在后台线程池并行将高频磁盘缓存预热至内存，杜绝 UI 线程同步读盘卡顿。</summary>
    public static void PreloadHotDiskKeysAsync()
    {
        if (Interlocked.Exchange(ref _preloaded, 1) != 0) return;
        _ = Task.Run(() =>
        {
            Parallel.ForEach(HotBootKeys(), new ParallelOptions { MaxDegreeOfParallelism = 2 }, key =>
            {
                TryLoadFromDiskIntoMem(key);
            });
        });
    }

    private static bool TryLoadFromDiskIntoMem(string key, out MemEntry? loaded)
    {
        loaded = null;
        if (!CanPersist(key)) return false;
        try
        {
            string path = KeyToPath(key);
            if (!File.Exists(path)) return false;
            DateTime mtime = File.GetLastWriteTimeUtc(path);
            using var input = File.OpenRead(path);
            using var doc = JsonDocument.Parse(input);
            var entry = new MemEntry
            {
                Data = doc.RootElement.Clone(),
                SavedUtc = mtime,
                LastAccessTicks = DateTime.UtcNow.Ticks,
            };
            entry = Mem.AddOrUpdate(key, entry, (_, current) => current.SavedUtc >= mtime ? current : entry);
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
        if (TryLoadFromDiskIntoMem(key, out var entry) && entry != null &&
            key.StartsWith("bars_v3_", StringComparison.Ordinal))
        {
            var history = entry.Data.GetObj("klines");
            if (history.ValueKind != JsonValueKind.Object) history = entry.Data;
            entry.Bars ??= ParseChart(history);
        }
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
        else if (CanPersist(key) && DiskLoading.TryAdd(key, 1))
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

    // 图表会替换最后一根，缓存只保留未修改的列表。新响应替换整个条目。
    internal static List<CandleBar> ChartBars(string key, JsonElement root, JsonElement history)
    {
        if (!Mem.TryGetValue(key, out var entry) || !entry.Data.Equals(root))
            return ParseChart(history);
        var rows = entry.Bars ??= ParseChart(history);
        return new List<CandleBar>(rows);
    }

    internal static List<CandleBar> ParseChart(JsonElement history)
    {
        var bars = ParseCandles(history, "candles");
        if (bars.Count < 2 || history.GetStr("feed_source", "source") != "schwab_broker_live" ||
            !MarketChannel.HasSupplement(history)) return bars;
        var known = bars.Select(b => b.Ts).ToHashSet();
        long first = bars[0].Ts, last = bars[^1].Ts;
        foreach (var bar in ParseCandles(history, "robinhood_24_5"))
            if (bar.Ts > first && bar.Ts < last && known.Add(bar.Ts))
                bars.Add(bar with { Supplement = true });
        bars.Sort((a, b) => a.Ts.CompareTo(b.Ts));
        return bars;
    }

    private static List<CandleBar> ParseCandles(JsonElement history, string name)
    {
        if (!history.TryProp(name, out var raw) || raw.ValueKind != JsonValueKind.Array) return [];
        var bars = new List<CandleBar>(raw.GetArrayLength());
        foreach (var c in raw.EnumerateArray())
            bars.Add(new CandleBar(
                (long)(c.GetDouble("t", "ts", "time") ?? 0),
                c.GetDouble("o", "open") ?? 0,
                c.GetDouble("h", "high") ?? 0,
                c.GetDouble("l", "low") ?? 0,
                c.GetDouble("c", "close") ?? 0,
                c.GetDouble("v", "volume") ?? 0));
        return bars;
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

    // 同一历史的短窗口和全量请求可能并发返回。按键串行完成时间检查与替换。
    private static readonly object[] HistoryLocks = Enumerable.Range(0, 32).Select(_ => new object()).ToArray();

    public static void Set(string key, JsonElement data)
    {
        if (key.StartsWith("bars_v3_", StringComparison.Ordinal)) SetForSession(key, data, SessionVersion);
        else Store(key, data);
    }

    private static void Store(string key, JsonElement data)
    {
        if (data.ValueKind is JsonValueKind.Undefined or JsonValueKind.Null) return;
        if (key.StartsWith("bars_v3_", StringComparison.Ordinal) &&
            (Mem.TryGetValue(key, out var old) || TryLoadFromDiskIntoMem(key, out old)) && old != null)
        {
            var previous = old.Data.GetObj("klines");
            if (previous.ValueKind != JsonValueKind.Object) previous = old.Data;
            var next = data.GetObj("klines");
            bool wrapped = next.ValueKind == JsonValueKind.Object;
            if (!wrapped) next = data;
            if (previous.GetStr("feed_source", "source") == next.GetStr("feed_source", "source") &&
                previous.TryProp("candles", out var before) && before.ValueKind == JsonValueKind.Array && before.GetArrayLength() > 0 &&
                next.TryProp("candles", out var after) && after.ValueKind == JsonValueKind.Array && after.GetArrayLength() > 0)
            {
                static double Stamp(JsonElement c) => c.GetDouble("t", "ts", "time") ?? 0;
                if (Stamp(after[after.GetArrayLength() - 1]) < Stamp(before[before.GetArrayLength() - 1])) return;
                int capacity = next.GetStr("interval") == "1d" || before.GetArrayLength() > 1000 ? 4096 : 1000;
                if (Stamp(before[0]) < Stamp(after[0]) && after.GetArrayLength() < capacity)
                {
                    double first = Stamp(after[0]);
                    var rows = before.EnumerateArray().TakeWhile(c => Stamp(c) < first)
                        .Concat(after.EnumerateArray()).TakeLast(capacity).ToArray();
                    var fields = next.EnumerateObject().ToDictionary(x => x.Name, x => x.Value);
                    fields["candles"] = JsonSerializer.SerializeToElement(rows);
                    fields["count"] = JsonSerializer.SerializeToElement(rows.Length);
                    if (wrapped)
                    {
                        var root = data.EnumerateObject().ToDictionary(x => x.Name, x => x.Value);
                        root["klines"] = JsonSerializer.SerializeToElement(fields);
                        data = JsonSerializer.SerializeToElement(root);
                    }
                    else data = JsonSerializer.SerializeToElement(fields);
                }
            }
        }
        var cloned = data.Clone();
        var now = DateTime.UtcNow;
        var entry = new MemEntry
        {
            Data = cloned,
            SavedUtc = now,
            LastAccessTicks = now.Ticks,
        };
        Mem[key] = entry;
        EnforceMemoryCap(key);
        if (!CanPersist(key)) return;
        if (cloned.ValueKind == JsonValueKind.Object &&
            (cloned.TryGetProperty("account", out _) || cloned.TryGetProperty("paper_ledger", out _) ||
             cloned.TryGetProperty("live_ledger", out _) || cloned.TryGetProperty("book", out _))) return;

        _ = Task.Run(() =>
        {
            try
            {
                Directory.CreateDirectory(CacheDir);
                string path = KeyToPath(key);
                string tmp = $"{path}.{Guid.NewGuid():N}.tmp";
                if (!Mem.TryGetValue(key, out var active) || active != entry) return;
                using (var stream = File.Create(tmp))
                using (var writer = new Utf8JsonWriter(stream)) cloned.WriteTo(writer);
                lock (EvictLock)
                {
                    if (Mem.TryGetValue(key, out var latest) && latest == entry)
                        File.Move(tmp, path, overwrite: true);
                    else File.Delete(tmp);
                }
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
                .Where(kv => kv.Key != keepKey && !ResidentKeys.Contains(kv.Key))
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
        var local = savedUtc.AtDisplayZone();
        var span = DateTime.UtcNow - savedUtc;
        if (span.TotalMinutes < 1) return LocaleService.T($"缓存 {local:HH:mm:ss}", $"Cached {local:HH:mm:ss}");
        if (span.TotalHours < 24) return LocaleService.T($"缓存 {local:HH:mm}", $"Cached {local:HH:mm}");
        return LocaleService.T($"缓存 {local:MM-dd HH:mm}", $"Cached {local:MM-dd HH:mm}");
    }
}
