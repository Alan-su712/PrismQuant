using System.Globalization;
using System.IO;
using System.Net;
using System.Net.Http;
using System.Text.Json;
using System.Xml.Linq;
using PrismQuantDesktop.Controls;

namespace PrismQuantDesktop.Services;

// 公开图表与新闻仅走已验证的行情入口，不携带登录凭据，不跟随重定向。
internal static class ChartFeed
{
    internal record Headline(string Title, string Publisher, DateTimeOffset Published, string Url);

    private static Task<byte[]> Fetch(string url) => Send(new HttpRequestMessage(HttpMethod.Get, url));

    private static async Task<byte[]> Send(HttpRequestMessage request)
    {
        using var message = request;
        string pin = MarketProxy.Read();
        using var http = new HttpClient(new SocketsHttpHandler
        {
            UseProxy = true, Proxy = new WebProxy(pin), AllowAutoRedirect = false, UseCookies = false,
        }) { Timeout = TimeSpan.FromSeconds(9), MaxResponseContentBufferSize = 2 * 1024 * 1024 };
        http.DefaultRequestHeaders.UserAgent.ParseAdd("Mozilla/5.0 PrismQuant/1.0");
        using var response = await http.SendAsync(message).ConfigureAwait(false);
        response.EnsureSuccessStatusCode();
        if (response.StatusCode != HttpStatusCode.OK) throw new InvalidDataException();
        var data = await response.Content.ReadAsByteArrayAsync().ConfigureAwait(false);
        if (pin != MarketProxy.Read()) throw new IOException();
        return data;
    }

    internal static async Task<JsonElement> PublicDepth(string token)
    {
        if (token.Length is < 1 or > 100 || !token.All(char.IsAsciiDigit)) return default;
        try
        {
            var bytes = await Fetch($"https://clob.polymarket.com/book?token_id={token}").ConfigureAwait(false);
            return JsonSerializer.Deserialize<JsonElement>(bytes);
        }
        catch { return default; }
    }

    internal static async Task<JsonElement> IndexQuote(string id)
    {
        string code = id switch { "dow" => "DJI", "sp500" => "GSPC", "nasdaq" => "IXIC", _ => throw new ArgumentException(nameof(id)) };
        try
        {
            var bytes = await Fetch($"https://query1.finance.yahoo.com/v8/finance/chart/%5E{code}?interval=1m&range=1d").ConfigureAwait(false);
            using var doc = JsonDocument.Parse(bytes);
            var meta = doc.RootElement.GetObj("chart").GetArr("result").FirstOrDefault().GetObj("meta");
            if (meta.GetStr("symbol") != "^" + code || meta.GetStr("instrumentType") != "INDEX" ||
                meta.GetDouble("regularMarketPrice") is not double price || price <= 0 ||
                meta.GetDouble("regularMarketTime") is not double stamp || stamp <= 0) return default;
            double? previous = meta.GetDouble("chartPreviousClose", "previousClose");
            return JsonSerializer.SerializeToElement(new
            {
                id, price, quote_time_ms = (long)stamp * 1000, source = "Yahoo Finance",
                change_pct = previous > 0 ? (price / previous - 1) * 100 : null
            });
        }
        catch (Exception e) when (e is IOException or HttpRequestException or OperationCanceledException or JsonException or InvalidDataException)
        {
            return default;
        }
    }

    internal static Task<byte[]> News(string symbol, bool crypto) => NewsFrom(symbol, crypto, "google");

    internal static Task<byte[]> NewsFrom(string symbol, bool crypto, string source)
    {
        if (source == "yahoo")
        {
            string ticker = crypto && symbol.EndsWith("USDT", StringComparison.Ordinal) ? symbol[..^4] + "-USD" : symbol;
            return Fetch($"https://feeds.finance.yahoo.com/rss/2.0/headline?s={Uri.EscapeDataString(ticker)}&region=US&lang=en-US");
        }
        string query = Uri.EscapeDataString(symbol + (crypto ? " crypto" : " stock") + " when:7d");
        return Fetch($"https://news.google.com/rss/search?q={query}&hl=en-US&gl=US&ceid=US:en");
    }

    internal static List<Headline> ParseNews(byte[] data)
    {
        using var input = new MemoryStream(data);
        var items = XDocument.Load(input).Descendants("item");
        var result = new List<Headline>();
        foreach (var item in items)
        {
            string name = item.Element("source")?.Value ?? "";
            string title = item.Element("title")?.Value.Trim() ?? "";
            if (title.StartsWith("META_", StringComparison.OrdinalIgnoreCase) || title.Length is 0 or > 500 || !DateTimeOffset.TryParse(item.Element("pubDate")?.Value,
                CultureInfo.InvariantCulture, DateTimeStyles.None, out var time) || time > DateTimeOffset.UtcNow ||
                !Uri.TryCreate(item.Element("link")?.Value, UriKind.Absolute, out var url) ||
                url.Scheme != "https" || !url.IsDefaultPort || url.UserInfo.Length != 0) continue;
            if (url.Host is "finance.yahoo.com" or "www.fool.com" or "www.thestreet.com" or "247wallst.com" or "stocktwits.com"
                && url.AbsolutePath.Length > 1) name = url.Host;
            else if (url.Host != "news.google.com" || !url.AbsolutePath.StartsWith("/rss/articles/", StringComparison.Ordinal)) continue;
            if (title.EndsWith(" - " + name, StringComparison.Ordinal)) title = title[..^(name.Length+3)];
            result.Add(new(title, name, time, url.AbsoluteUri));
        }
        return result.OrderByDescending(x => x.Published).DistinctBy(x => x.Title).Take(16).ToList();
    }

    internal static bool SpotPair(string symbol) =>
        symbol.Length is >= 5 and <= 25 && symbol.All(char.IsAsciiLetterOrDigit) &&
        new[] { "USDT", "USDC", "FDUSD", "BUSD" }.Any(q => symbol.EndsWith(q, StringComparison.Ordinal) && symbol.Length - q.Length is >= 1 and <= 20);

    internal static async Task<string[]> TranslateTitles(string[] titles, string language)
    {
        string target = language is "zh-CN" or "zh-TW" ? language : language.Split('-')[0];
        string query = Uri.EscapeDataString(string.Join("\n", titles.Select(t => t.ReplaceLineEndings(" "))));
        var bytes = await Fetch($"https://translate.googleapis.com/translate_a/single?client=gtx&sl=auto&tl={Uri.EscapeDataString(target)}&dt=t&q={query}").ConfigureAwait(false);
        using var json = JsonDocument.Parse(bytes);
        string text = string.Concat(json.RootElement[0].EnumerateArray().Select(segment => segment[0].GetString()));
        var lines = text.Trim().ReplaceLineEndings("\n").Split('\n', StringSplitOptions.TrimEntries);
        if (lines.Length != titles.Length || lines.Any(s => s.Length is 0 or > 800)) throw new InvalidDataException();
        return lines;
    }

    internal static async Task<string[]> MicrosoftTitles(string[] titles, string language)
    {
        string? key = Environment.GetEnvironmentVariable("AZURE_TRANSLATOR_KEY");
        if (string.IsNullOrWhiteSpace(key)) throw new MissingTranslatorKey();
        string target = language switch { "zh-CN" => "zh-Hans", "zh-TW" => "zh-Hant", _ => language.Split('-')[0] };
        using var request = new HttpRequestMessage(HttpMethod.Post,
            $"https://api.cognitive.microsofttranslator.com/translate?api-version=3.0&to={Uri.EscapeDataString(target)}");
        request.Headers.Add("Ocp-Apim-Subscription-Key", key.Trim());
        if (Environment.GetEnvironmentVariable("AZURE_TRANSLATOR_REGION") is { Length: > 0 } region)
            request.Headers.Add("Ocp-Apim-Subscription-Region", region.Trim());
        request.Content = new StringContent(JsonSerializer.Serialize(titles.Select(text => new { Text = text })),
            System.Text.Encoding.UTF8, "application/json");
        using var doc = JsonDocument.Parse(await Send(request).ConfigureAwait(false));
        return doc.RootElement.EnumerateArray().Select(item => item.GetProperty("translations")[0].GetProperty("text").GetString() ?? "").ToArray();
    }

    internal sealed class MissingTranslatorKey : InvalidOperationException { }

    internal static async Task<List<CandleBar>> Binance(string symbol, string interval, long before)
    {
        if (!SpotPair(symbol))
            throw new InvalidDataException();
        long seconds = KlineChartControl.IntervalToSeconds(interval);
        bool sub = seconds is > 0 and < 60;
        string iv = sub ? "1s" : interval;
        if (seconds <= 0 || before <= 1640995200) return [];
        long end = before - before % seconds;
        int limit = sub ? (int)(1000 / seconds * seconds) : 1000;
        var raw = await Fetch($"https://api.binance.com/api/v3/klines?symbol={symbol}&interval={iv}&limit={limit}&endTime={end*1000-1}").ConfigureAwait(false);
        using var json = JsonDocument.Parse(raw);
        var bars = new List<CandleBar>();
        long previous = 0;
        foreach (var row in json.RootElement.EnumerateArray())
        {
            long stamp = row[0].GetInt64() / 1000;
            if (stamp < 1640995200) continue;
            double Value(int i) => double.Parse(row[i].GetString()!, CultureInfo.InvariantCulture);
            var b = new CandleBar(stamp, Value(1), Value(2), Value(3), Value(4), Value(5));
            if (stamp >= end || stamp <= previous || stamp % (sub ? 1 : seconds) != 0 ||
                !double.IsFinite(b.High) || !double.IsFinite(b.Volume) || b.Volume < 0 ||
                !(b.Low > 0 && b.Low <= Math.Min(b.Open,b.Close) && b.High >= Math.Max(b.Open,b.Close))) throw new InvalidDataException();
            bars.Add(b);
            previous = stamp;
        }
        return sub ? Group(bars, seconds, true) : bars;
    }

    // 仅识别标准导出的前五列。必须有实际相邻的秒柱，拒绝把分钟线错标成秒线。
    internal static List<CandleBar> ReadSecondCsv(string text, long period)
    {
        using var reader = new StringReader(text);
        string[] Columns(string line) => line.Split(',', 7).Take(6).Select(s => s.Trim().Trim('"')).ToArray();
        var header = Columns(reader.ReadLine() ?? "");
        bool withVolume = header.Length > 5 && header[5].Equals("Volume", StringComparison.OrdinalIgnoreCase);
        if (!header.Take(5).SequenceEqual(["time", "open", "high", "low", "close"], StringComparer.OrdinalIgnoreCase)
            || period is not (1 or 5 or 10 or 30)) throw new InvalidDataException();
        var result = new List<CandleBar>();
        bool adjacent = false;
        long now = DateTimeOffset.UtcNow.ToUnixTimeSeconds();
        while (reader.ReadLine() is { } line)
        {
            if (string.IsNullOrWhiteSpace(line)) continue;
            var fields = Columns(line);
            if (fields.Length < 5 || DisplayClock.Parse(fields[0]) is not { } time || time.Ticks % TimeSpan.TicksPerSecond != 0)
                throw new InvalidDataException();
            long ts = time.ToUnixTimeSeconds();
            long delta = result.Count == 0 ? period : ts - result[^1].Ts;
            if (ts > now || ts % period != 0 || delta <= 0 || result.Count >= 50000) throw new InvalidDataException();
            adjacent |= result.Count > 0 && delta == period;
            double Price(int i) => double.TryParse(fields[i], NumberStyles.Float, CultureInfo.InvariantCulture, out var p)
                && double.IsFinite(p) && p > 0 ? p : throw new InvalidDataException();
            double volume = -1;
            if (withVolume && (fields.Length < 6 || !double.TryParse(fields[5], NumberStyles.Float, CultureInfo.InvariantCulture, out volume)
                || !double.IsFinite(volume) || volume < 0)) throw new InvalidDataException();
            var bar = new CandleBar(ts, Price(1), Price(2), Price(3), Price(4), volume);
            if (bar.Low > Math.Min(bar.Open, bar.Close) || bar.High < Math.Max(bar.Open, bar.Close)) throw new InvalidDataException();
            result.Add(bar);
        }
        if (!adjacent) throw new InvalidDataException();
        return result;
    }

    internal static List<CandleBar> Group(IEnumerable<CandleBar> bars, long seconds, bool complete)
    {
        var result = new List<CandleBar>();
        foreach (var g in bars.GroupBy(x => x.Ts - x.Ts % seconds))
        {
            if (complete && g.Count() != seconds) continue;
            result.Add(new(g.Key, g.First().Open, g.Max(x => x.High), g.Min(x => x.Low), g.Last().Close, g.Sum(x => x.Volume))
                { SampleSession = complete ? "" : "sample" });
        }
        return result;
    }
}
