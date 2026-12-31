using System.Globalization;
using System.IO;
using System.IO.Compression;
using System.Text;
using System.Text.Json;
using System.Text.Json.Serialization;
using System.Text.RegularExpressions;

namespace PrismQuantDesktop.Services;

// 模组只描述指标组合。模组标识不参与路径拼接，外部清单不能指定可执行入口或启用状态。
internal static class DesktopWorkshop
{
    internal sealed record Metric(string Op, int Window);
    internal sealed record Manifest(int Api, string Kind, string Id, string Name, string Version, string Author,
        string Description, string[] Permissions, Metric[] Metrics);
    internal sealed record Entry(Manifest Mod, bool Enabled);

    private const int MaxBytes = 16 * 1024, Capacity = 32;
    internal const string Sample = "trend.pqmod.json", Guide = "API.md";
    private static string Catalog => Path.Combine(DesktopPaths.ConfigDir, "desktop_workshop_v1.json");
    private static readonly JsonSerializerOptions Strict = new()
    {
        PropertyNamingPolicy = JsonNamingPolicy.CamelCase, AllowDuplicateProperties = false,
        UnmappedMemberHandling = JsonUnmappedMemberHandling.Disallow, MaxDepth = 8,
        RespectRequiredConstructorParameters = true, RespectNullableAnnotations = true
    };

    internal static Stream Open(string file) =>
        typeof(DesktopWorkshop).Assembly.GetManifestResourceStream("Workshop." + file) ?? throw new IOException();

    internal static string Export()
    {
        string path = Path.Combine(DesktopPaths.ExportsDir, $"PrismQuant-Workshop-v1-{DateTime.Now:yyyyMMdd-HHmmss-fff}.zip");
        using var zip = ZipFile.Open(path, ZipArchiveMode.Create);
        foreach (string name in new[] { Guide, Sample })
        {
            using var input = Open(name);
            using var output = zip.CreateEntry(name).Open();
            input.CopyTo(output);
        }
        return path;
    }

    private static void Validate(Manifest? mod)
    {
        static bool Label(string value, int max) => value.Length > 0 && value.Length <= max && value.Trim() == value &&
            !Regex.IsMatch(value, @"[\p{Cc}\p{Cf}\p{Zl}\p{Zp}]");
        if (mod == null || mod.Api != 1 || mod.Kind != "desktop_indicator" ||
            mod.Permissions is not ["market:read"] || !Regex.IsMatch(mod.Id, @"\A[a-z][a-z0-9._-]{1,62}[a-z0-9_-]\z") ||
            mod.Id.Contains("..") || !Regex.IsMatch(mod.Version, @"\A[0-9]{1,4}(\.[0-9]{1,4}){2}\z") ||
            !Label(mod.Name, 40) || !Label(mod.Author, 40) || !Label(mod.Description, 120) ||
            mod.Metrics.Length is < 1 or > 6 || mod.Metrics.Any(m => m is null || m.Window is < 2 or > 250 ||
                m.Op is not ("mean" or "change" or "high" or "low" or "from_high")) ||
            mod.Metrics.Distinct().Count() != mod.Metrics.Length) throw new InvalidDataException();
    }

    internal static async Task<Manifest> ReadAsync(Stream input)
    {
        var bytes = new byte[MaxBytes + 1];
        int length = await input.ReadAtLeastAsync(bytes, bytes.Length, throwOnEndOfStream: false);
        if (length > MaxBytes) throw new InvalidDataException();
        int start = bytes.AsSpan(0, length).StartsWith(Encoding.UTF8.Preamble) ? Encoding.UTF8.Preamble.Length : 0;
        var mod = JsonSerializer.Deserialize<Manifest>(bytes.AsSpan(start, length - start), Strict);
        Validate(mod);
        return mod!;
    }

    internal static List<Entry> Load()
    {
        if (!File.Exists(Catalog)) return [];
        using var stream = File.OpenRead(Catalog);
        if (stream.Length > MaxBytes * Capacity) throw new InvalidDataException();
        var entries = JsonSerializer.Deserialize<List<Entry>>(stream, Strict);
        if (entries == null || entries.Count > Capacity) throw new InvalidDataException();
        foreach (var entry in entries) Validate(entry?.Mod);
        if (entries.DistinctBy(e => e.Mod.Id).Count() != entries.Count) throw new InvalidDataException();
        return entries;
    }

    internal static void Save(List<Entry> entries)
    {
        if (entries.Count > Capacity) throw new InvalidDataException();
        DesktopPaths.WriteTextAtomic(Catalog, JsonSerializer.Serialize(entries, Strict));
    }

    internal static (string Source, double[] Prices) History(MarketChannel channel, string symbol, string interval)
    {
        int seconds = interval switch { "1d" => 86400, "1h" => 3600, "15m" => 900, _ => throw new InvalidDataException() };
        if (!Regex.IsMatch(symbol, @"\A[A-Z0-9._-]{1,32}\z") ||
            !DesktopCacheService.TryGet(channel.CandleKey(symbol, interval), out var root, out _) ||
            !root.GetBool("ok", true) || !channel.AcceptsCandles(root, symbol, interval)) throw new InvalidDataException();
        var data = root.GetObj("klines");
        if (data.ValueKind != JsonValueKind.Object) data = root;
        if (data.GetStr("market") != channel.Market || data.GetStr("symbol") != symbol ||
            data.GetStr("interval") != interval || data.GetStr("feed_source", "source").Length == 0 ||
            data.GetStr("feed_source").Length == 0 && data.GetStr("source") is not ("schwab" or "yahoo_chart_fallback" or "mixed_schwab_yahoo"))
            throw new InvalidDataException();
        long now = DateTimeOffset.UtcNow.ToUnixTimeSeconds(), last = 0, previous = 0;
        var prices = new List<double>();
        foreach (var row in data.GetArr("candles"))
        {
            if (row.GetDouble("t", "ts", "time") is not double raw || raw <= 0 || raw > now * 1000 ||
                raw != Math.Truncate(raw) || row.GetDouble("c", "close") is not double close || close <= 0)
                throw new InvalidDataException();
            long stamp = (long)raw;
            if (stamp >= 100_000_000_000L) stamp /= 1000;
            if (stamp <= previous || stamp > now) throw new InvalidDataException();
            previous = stamp;
            if (stamp + seconds > now) continue;
            last = stamp;
            prices.Add(close);
        }
        if (prices.Count == 0) throw new InvalidDataException();
        return ($"{symbol}  ·  {channel.HistoryLabel(data)}  ·  {interval}  ·  缓存末柱 {DateTimeOffset.FromUnixTimeSeconds(last):yyyy-MM-dd HH:mm} UTC", prices.ToArray());
    }

    internal static string Calculate(Metric metric, double[] prices)
    {
        int count = metric.Window;
        var values = prices.TakeLast(count).ToArray();
        var (label, value, percent) = metric.Op switch
        {
            "mean" => ("均价", values.Average(), false),
            "high" => ("最高收盘", values.Max(), false),
            "low" => ("最低收盘", values.Min(), false),
            "change" => ("涨跌幅", values[^1] / values[0] - 1, true),
            "from_high" => ("距最高收盘", values[^1] / values.Max() - 1, true),
            _ => throw new InvalidDataException()
        };
        string result = values.Length < count ? "样本不足" : !double.IsFinite(value) ? "数值越界" :
            value.ToString(percent ? "+0.00%;-0.00%;0.00%" : "0.########", CultureInfo.InvariantCulture);
        return $"{count} 根{label}   {result}";
    }
}
