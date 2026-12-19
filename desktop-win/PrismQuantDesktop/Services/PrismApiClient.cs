using System.Diagnostics;
using System.Globalization;
using System.Net;
using System.Net.Http;
using System.Text;
using System.Text.Json;

namespace PrismQuantDesktop.Services;

public sealed class ApiResult
{
    public bool Ok { get; init; }
    public int StatusCode { get; init; }
    public long LatencyMs { get; init; }
    public JsonElement Data { get; init; }
    public string RawText { get; init; } = string.Empty;
    public string Error { get; init; } = string.Empty;
}

public sealed record LatencyTelemetrySnapshot(
    long EngineRttMs,
    long EngineP50Ms,
    long MarketFeedMs,
    long VenueExecMs,
    long LastResearchMs,
    DateTime UpdatedUtc);

/// <summary>
/// 原生桌面端统一 API 通信引擎：内置 CookieContainer 会话保持、自动拉取与携带 X-PrismQuant-Token、
/// 强制本机同端口 Origin 校验、401 登录回调，以及「引擎 RTT / 行情通道 / 交易通道」三段隔离延迟遥测。
/// </summary>
public sealed class PrismApiClient
{
    private readonly CookieContainer _cookies = new();
    private readonly HttpClient _http;
    private readonly System.Collections.Concurrent.ConcurrentDictionary<string, Task<ApiResult>> _inflightGets = new(StringComparer.Ordinal);
    private readonly object _latLock = new();
    private readonly Queue<long> _engineRttWindow = new(24);
    private string _csrfToken = string.Empty;
    private string _preAuthToken = string.Empty;

    private long _engineRttMs;
    private long _engineP50Ms;
    private long _marketFeedMs;
    private long _venueExecMs;
    private long _lastResearchMs;

    public string BaseUrl => BackendEndpointService.CurrentBaseUrl;
    private string ActiveToken => !string.IsNullOrEmpty(_csrfToken) ? _csrfToken : _preAuthToken;

    public long LastLatencyMs { get; private set; }
    public LatencyTelemetrySnapshot LatestTelemetry
    {
        get
        {
            lock (_latLock)
                return new LatencyTelemetrySnapshot(_engineRttMs, _engineP50Ms, _marketFeedMs, _venueExecMs, _lastResearchMs, DateTime.UtcNow);
        }
    }
    public bool AuthRequired { get; set; }
    public event Action? OnAuthRequired;
    public event Action<long>? OnLatencyUpdated;
    public event Action<LatencyTelemetrySnapshot>? OnTelemetryUpdated;

    private sealed class LoopbackBypassProxy : IWebProxy
    {
        private readonly IWebProxy? _inner = WebRequest.DefaultWebProxy;
        public ICredentials? Credentials
        {
            get => _inner?.Credentials;
            set { if (_inner != null) _inner.Credentials = value; }
        }
        public Uri? GetProxy(Uri destination) => IsBypassed(destination) ? destination : _inner?.GetProxy(destination);
        public bool IsBypassed(Uri host)
            => host.IsLoopback
            || host.Host.Equals("127.0.0.1", StringComparison.OrdinalIgnoreCase)
            || host.Host.Equals("localhost", StringComparison.OrdinalIgnoreCase)
            || host.Host.Equals("::1", StringComparison.OrdinalIgnoreCase)
            || (_inner?.IsBypassed(host) ?? true);
    }

    public PrismApiClient()
    {
        var handler = new SocketsHttpHandler
        {
            CookieContainer = _cookies,
            UseCookies = true,
            AutomaticDecompression = DecompressionMethods.GZip | DecompressionMethods.Deflate,
            UseProxy = true,
            Proxy = new LoopbackBypassProxy(),
            MaxConnectionsPerServer = 16,
            ConnectTimeout = TimeSpan.FromSeconds(5),
            PooledConnectionLifetime = TimeSpan.FromMinutes(5),
            PooledConnectionIdleTimeout = TimeSpan.FromMinutes(2),
        };
        _http = new HttpClient(handler)
        {
            Timeout = Timeout.InfiniteTimeSpan,
        };
        _http.DefaultRequestHeaders.Add("Accept", "application/json");
        BackendEndpointService.EndpointChanged += _ =>
        {
            _csrfToken = string.Empty;
            _preAuthToken = string.Empty;
        };
    }

    private Uri BuildUri(string path)
    {
        if (Uri.TryCreate(path, UriKind.Absolute, out var abs)) return abs;
        string p = path.StartsWith('/') ? path : "/" + path;
        return new Uri(BaseUrl + p);
    }

    public async Task<HttpResponseMessage?> OpenStreamAsync(string path, CancellationToken ct)
    {
        try
        {
            var req = new HttpRequestMessage(HttpMethod.Get, BuildUri(path));
            req.Headers.Add("Origin", BaseUrl);
            req.Headers.Add("Accept", "text/event-stream");
            return await _http.SendAsync(req, HttpCompletionOption.ResponseHeadersRead, ct).ConfigureAwait(false);
        }
        catch
        {
            return null;
        }
    }

    public async Task<string> EnsureCsrfTokenAsync(bool forceRefresh = false)
    {
        if (forceRefresh)
        {
            _csrfToken = string.Empty;
            _preAuthToken = string.Empty;
        }
        if (!string.IsNullOrEmpty(ActiveToken)) return ActiveToken;
        var res = await SendAsync(HttpMethod.Get, "/api/auth/status", null, suppressAuthEvent: true, allowCsrfRetry: false, timeoutSec: 20);
        if (res.Ok)
        {
            var csrf = res.Data.GetStr("csrf_token");
            var pre = res.Data.GetStr("pre_auth_token");
            if (!string.IsNullOrEmpty(csrf)) _csrfToken = csrf;
            if (!string.IsNullOrEmpty(pre)) _preAuthToken = pre;
        }
        return ActiveToken;
    }

    public Task<ApiResult> GetAsync(string path, bool suppressAuthEvent = false, int timeoutSec = 45)
    {
        // 剃刀计划 Single-Flight GET 去重合并：同一时刻多个视图/心跳并发请求相同 GET 接口时自动复用单次请求，
        // 彻底消除冷启与切页期间 /api/status、/api/realtime/mtm、/api/crypto/omni 的重复请求风暴！
        if (path.Equals("/api/ping", StringComparison.OrdinalIgnoreCase))
            return SendAsync(HttpMethod.Get, path, null, suppressAuthEvent, allowCsrfRetry: false, timeoutSec: timeoutSec);

        string key = $"{BaseUrl}|{path}";
        if (_inflightGets.TryGetValue(key, out var existing) && !existing.IsCompleted)
            return existing;

        var task = SendGetCoalescedAsync(key, path, suppressAuthEvent, timeoutSec);
        _inflightGets[key] = task;
        return task;
    }

    private async Task<ApiResult> SendGetCoalescedAsync(string key, string path, bool suppressAuthEvent, int timeoutSec)
    {
        try
        {
            return await SendAsync(HttpMethod.Get, path, null, suppressAuthEvent, allowCsrfRetry: false, timeoutSec: timeoutSec);
        }
        finally
        {
            _inflightGets.TryRemove(key, out _);
        }
    }

    public async Task<ApiResult> PostAsync(string path, object? payload = null, bool suppressAuthEvent = false, int timeoutSec = 45)
    {
        if (string.IsNullOrEmpty(ActiveToken))
            await EnsureCsrfTokenAsync();
        return await SendAsync(HttpMethod.Post, path, payload ?? new { }, suppressAuthEvent, allowCsrfRetry: true, timeoutSec: timeoutSec);
    }

    public async Task<ApiResult> DeleteAsync(string path, object? payload = null, bool suppressAuthEvent = false, int timeoutSec = 45)
    {
        if (string.IsNullOrEmpty(ActiveToken))
            await EnsureCsrfTokenAsync();
        return await SendAsync(HttpMethod.Delete, path, payload, suppressAuthEvent, allowCsrfRetry: true, timeoutSec: timeoutSec);
    }

    private async Task<ApiResult> SendAsync(HttpMethod method, string path, object? payload, bool suppressAuthEvent, bool allowCsrfRetry = true, int timeoutSec = 45)
    {
        var sw = Stopwatch.StartNew();
        using var cts = new CancellationTokenSource(TimeSpan.FromSeconds(Math.Clamp(timeoutSec, 5, 300)));
        try
        {
            using var req = new HttpRequestMessage(method, BuildUri(path));
            req.Headers.Add("Origin", BaseUrl);
            if (method != HttpMethod.Get)
            {
                string activeTok = ActiveToken;
                if (!string.IsNullOrEmpty(activeTok))
                    req.Headers.Add("X-PrismQuant-Token", activeTok);
                if (payload is not null || method == HttpMethod.Post)
                {
                    string json = JsonSerializer.Serialize(payload ?? new { });
                    req.Content = new StringContent(json, Encoding.UTF8, "application/json");
                }
            }

            using var resp = await _http.SendAsync(req, cts.Token);
            string raw = await resp.Content.ReadAsStringAsync(cts.Token);
            sw.Stop();
            RecordLatencySample(path, sw.ElapsedMilliseconds);

            JsonElement root = default;
            bool parsed = false;
            if (!string.IsNullOrWhiteSpace(raw))
            {
                try
                {
                    using var doc = JsonDocument.Parse(raw);
                    root = doc.RootElement.Clone();
                    parsed = true;
                }
                catch { }
            }

            if (parsed && root.ValueKind == JsonValueKind.Object)
            {
                string tok = root.GetStr("csrf_token");
                if (!string.IsNullOrEmpty(tok)) _csrfToken = tok;
                string preTok = root.GetStr("pre_auth_token");
                if (!string.IsNullOrEmpty(preTok)) _preAuthToken = preTok;
            }

            if (string.Equals(path, "/api/auth/logout", StringComparison.OrdinalIgnoreCase) && resp.IsSuccessStatusCode)
            {
                _csrfToken = string.Empty;
            }

            int code = (int)resp.StatusCode;
            if (code == 403 && allowCsrfRetry && method != HttpMethod.Get)
            {
                string errCode = parsed ? root.GetStr("code") : string.Empty;
                bool isCsrf403 = string.IsNullOrEmpty(errCode)
                    || string.Equals(errCode, "CSRF_INVALID", StringComparison.OrdinalIgnoreCase);
                if (isCsrf403)
                {
                    string refreshed = await EnsureCsrfTokenAsync(forceRefresh: true);
                    if (!string.IsNullOrEmpty(refreshed))
                    {
                        return await SendAsync(method, path, payload, suppressAuthEvent, allowCsrfRetry: false, timeoutSec: timeoutSec);
                    }
                }
            }

            if (code == 401)
            {
                _csrfToken = string.Empty;
                AuthRequired = true;
                if (!suppressAuthEvent) OnAuthRequired?.Invoke();
            }

            string err = parsed ? root.GetStr("error") : string.Empty;
            if (string.IsNullOrEmpty(err) && !resp.IsSuccessStatusCode)
                err = $"HTTP {code}";

            return new ApiResult
            {
                Ok = resp.IsSuccessStatusCode,
                StatusCode = code,
                LatencyMs = sw.ElapsedMilliseconds,
                Data = root,
                RawText = raw,
                Error = err,
            };
        }
        catch (Exception ex)
        {
            sw.Stop();
            return new ApiResult
            {
                Ok = false,
                StatusCode = 0,
                LatencyMs = sw.ElapsedMilliseconds,
                Error = ex.Message,
            };
        }
    }

    private void RecordLatencySample(string path, long elapsedMs)
    {
        string p = (path ?? "").Split('?')[0].Trim().ToLowerInvariant();
        LatencyTelemetrySnapshot snap;
        bool emitEnginePing = false;

        lock (_latLock)
        {
            // 严格隔离：仅零开销心跳探针 (/api/ping, /api/auth/status) 更新引擎 RTT 胶囊，
            // 彻底杜绝 /api/settings、/api/status、/api/risk/* 等重接口导致胶囊突然从 3ms 跳到 839ms！
            if (p == "/api/ping" || p == "/api/auth/status")
            {
                _engineRttMs = elapsedMs;
                LastLatencyMs = elapsedMs;
                _engineRttWindow.Enqueue(elapsedMs);
                while (_engineRttWindow.Count > 20) _engineRttWindow.Dequeue();
                var sorted = _engineRttWindow.OrderBy(x => x).ToArray();
                _engineP50Ms = sorted.Length > 0 ? sorted[sorted.Length / 2] : elapsedMs;
                emitEnginePing = true;
            }
            else if (p.StartsWith("/api/research/", StringComparison.Ordinal) || p == "/api/prediction/scan" || p == "/api/prediction/backtest" || p == "/api/copilot/chat")
            {
                _lastResearchMs = elapsedMs;
            }
            else if (p.StartsWith("/api/terminal/order", StringComparison.Ordinal)
                || p == "/api/terminal/cancel"
                || p == "/api/terminal/flatten"
                || p == "/api/prediction/clob-preview"
                || p == "/api/prediction/paper-bet")
            {
                _venueExecMs = elapsedMs;
            }
            else if (p.StartsWith("/api/realtime/", StringComparison.Ordinal)
                || p == "/api/terminal/book-trades"
                || p == "/api/terminal/klines"
                || p == "/api/crypto/omni"
                || p == "/api/options/chain")
            {
                _marketFeedMs = elapsedMs;
            }
            snap = new LatencyTelemetrySnapshot(_engineRttMs, _engineP50Ms, _marketFeedMs, _venueExecMs, _lastResearchMs, DateTime.UtcNow);
        }

        if (emitEnginePing) OnLatencyUpdated?.Invoke(snap.EngineRttMs);
        OnTelemetryUpdated?.Invoke(snap);
    }
}

/// <summary>
/// 容错强类型 JSON 字段读取扩展，彻底杜绝后端字段缺失或类型差异导致的崩溃。
/// </summary>
public static class JsonExt
{
    public static bool TryProp(this JsonElement el, string name, out JsonElement val)
    {
        if (el.ValueKind == JsonValueKind.Object && el.TryGetProperty(name, out val) && val.ValueKind != JsonValueKind.Null && val.ValueKind != JsonValueKind.Undefined)
            return true;
        val = default;
        return false;
    }

    public static JsonElement GetObj(this JsonElement el, params string[] names)
    {
        foreach (var n in names)
            if (el.TryProp(n, out var v) && v.ValueKind == JsonValueKind.Object)
                return v;
        return default;
    }

    public static List<JsonElement> GetArr(this JsonElement el, params string[] names)
    {
        foreach (var n in names)
        {
            if (el.TryProp(n, out var v) && v.ValueKind == JsonValueKind.Array)
            {
                var list = new List<JsonElement>();
                foreach (var item in v.EnumerateArray()) list.Add(item);
                return list;
            }
        }
        return [];
    }

    public static string GetStr(this JsonElement el, params string[] names)
    {
        foreach (var n in names)
        {
            if (!el.TryProp(n, out var v)) continue;
            if (v.ValueKind == JsonValueKind.String) return v.GetString() ?? string.Empty;
            if (v.ValueKind is JsonValueKind.Number or JsonValueKind.True or JsonValueKind.False) return v.ToString();
        }
        return string.Empty;
    }

    public static double? GetDouble(this JsonElement el, params string[] names)
    {
        foreach (var n in names)
        {
            if (!el.TryProp(n, out var v)) continue;
            if (v.ValueKind == JsonValueKind.Number && v.TryGetDouble(out double d) && double.IsFinite(d)) return d;
            if (v.ValueKind == JsonValueKind.String
                && double.TryParse(v.GetString(), NumberStyles.Float, CultureInfo.InvariantCulture, out double ds)
                && double.IsFinite(ds))
                return ds;
        }
        return null;
    }

    public static bool GetBool(this JsonElement el, bool fallback, params string[] names)
    {
        foreach (var n in names)
        {
            if (!el.TryProp(n, out var v)) continue;
            if (v.ValueKind == JsonValueKind.True) return true;
            if (v.ValueKind == JsonValueKind.False) return false;
            if (v.ValueKind == JsonValueKind.String && bool.TryParse(v.GetString(), out bool b)) return b;
        }
        return fallback;
    }

    public static double GetNum(this JsonElement el, string name, double fallback = 0)
        => el.GetDouble(name) ?? fallback;

    public static double GetDbl(this JsonElement el, string name, double fallback = 0)
        => el.GetDouble(name) ?? fallback;

    public static double GetPathDbl(this JsonElement el, double fallback, params string[] path)
    {
        if (path == null || path.Length == 0) return fallback;
        JsonElement cur = el;
        for (int i = 0; i < path.Length - 1; i++)
        {
            if (cur.ValueKind != JsonValueKind.Object || !cur.TryGetProperty(path[i], out cur))
                return fallback;
        }
        return cur.GetDouble(path[^1]) ?? fallback;
    }

    public static string GetPathStr(this JsonElement el, string fallback, params string[] path)
    {
        if (path == null || path.Length == 0) return fallback;
        JsonElement cur = el;
        for (int i = 0; i < path.Length - 1; i++)
        {
            if (cur.ValueKind != JsonValueKind.Object || !cur.TryGetProperty(path[i], out cur))
                return fallback;
        }
        string s = cur.GetStr(path[^1]);
        return string.IsNullOrEmpty(s) ? fallback : s;
    }

    public static bool GetPathBool(this JsonElement el, bool fallback, params string[] path)
    {
        if (path == null || path.Length == 0) return fallback;
        JsonElement cur = el;
        for (int i = 0; i < path.Length - 1; i++)
        {
            if (cur.ValueKind != JsonValueKind.Object || !cur.TryGetProperty(path[i], out cur))
                return fallback;
        }
        return cur.GetBool(fallback, path[^1]);
    }

    public static bool GetBool(this JsonElement el, string name, bool fallback = false)
        => el.GetBool(fallback, name);

    public static string GetStrOr(this JsonElement el, string name, string fallback)
    {
        string s = el.GetStr(name);
        return string.IsNullOrEmpty(s) ? fallback : s;
    }

    public static string FmtUsd(double? v)
        => v.HasValue && double.IsFinite(v.Value)
            ? (v.Value < 0 ? "-$" : "$") + Math.Abs(v.Value).ToString("N2")
            : "--";

    public static string FmtPct(double? v, int dec = 2)
        => v.HasValue && double.IsFinite(v.Value)
            ? (v.Value >= 0 ? "+" : "") + v.Value.ToString($"F{dec}") + "%"
            : "--";

    public static string FmtPx(double? v)
    {
        if (!v.HasValue || !double.IsFinite(v.Value)) return "--";
        double a = Math.Abs(v.Value);
        int d = a >= 1000 ? 2 : (a >= 1 ? 3 : 5);
        return v.Value.ToString($"N{d}");
    }

    public static string FmtNum(double? v, int dec = 2)
        => v.HasValue && double.IsFinite(v.Value) ? v.Value.ToString($"N{dec}") : "--";
}
