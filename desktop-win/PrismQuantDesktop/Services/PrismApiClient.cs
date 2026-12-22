using System.Diagnostics;
using System.Globalization;
using System.Net;
using System.Net.Http;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;

namespace PrismQuantDesktop.Services;

public sealed class ApiResult
{
    public bool Ok { get; init; }
    public int StatusCode { get; init; }
    public long LatencyMs { get; init; }
    public JsonElement Data { get; init; }
    public string RawText { get; init; } = string.Empty;
    public string Error { get; init; } = string.Empty;
    public bool FromCache { get; init; }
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

    // =====================================================================
    // Rust 热通道：加密盘口/K线/MTM 高频 GET 透明优先走 127.0.0.1:8771（prismquant-engine），失败无感回落 Python 8770。
    // =====================================================================
    private const string RustBase = "http://127.0.0.1:8771";
    private const long RustOnlineTtlMs = 5_000;
    private const long RustOfflineTtlMs = 15_000;
    private static readonly HttpClient RustHttp = new(new SocketsHttpHandler
    {
        UseProxy = false,
        UseCookies = false,
        AllowAutoRedirect = false,
        AutomaticDecompression = DecompressionMethods.GZip | DecompressionMethods.Deflate,
        ConnectTimeout = TimeSpan.FromMilliseconds(500),
        PooledConnectionLifetime = TimeSpan.FromMinutes(5),
        PooledConnectionIdleTimeout = TimeSpan.FromMinutes(2),
    })
    {
        Timeout = Timeout.InfiniteTimeSpan,
    };
    private static readonly SemaphoreSlim RustProbeGate = new(1, 1);
    private static volatile bool _rustOnline;
    private static long _rustCheckedAtTicks = long.MinValue / 2; // Environment.TickCount64 毫秒尺度

    private enum RustKind { BookTrades, Klines, Mtm }

    /// <summary>Rust 引擎刚被拉起时调用，作废「离线冷却」缓存以便立即重新探测。</summary>
    internal static void InvalidateRustProbe() => Interlocked.Exchange(ref _rustCheckedAtTicks, long.MinValue / 2);

    private static void SetRustState(bool online)
    {
        _rustOnline = online;
        Interlocked.Exchange(ref _rustCheckedAtTicks, Environment.TickCount64);
    }

    private static bool TryReadFreshRustState(out bool online)
    {
        long age = Environment.TickCount64 - Interlocked.Read(ref _rustCheckedAtTicks);
        online = _rustOnline;
        return age >= 0 && age < (online ? RustOnlineTtlMs : RustOfflineTtlMs);
    }

    private static async Task<bool> IsRustOnlineAsync()
    {
        if (TryReadFreshRustState(out bool cached)) return cached;
        await RustProbeGate.WaitAsync().ConfigureAwait(false);
        try
        {
            if (TryReadFreshRustState(out cached)) return cached;
            bool ok = false;
            try
            {
                using var cts = new CancellationTokenSource(500);
                using var resp = await RustHttp.GetAsync($"{RustBase}/rs/health", cts.Token).ConfigureAwait(false);
                if (resp.IsSuccessStatusCode)
                {
                    string body = await resp.Content.ReadAsStringAsync(cts.Token).ConfigureAwait(false);
                    using var doc = JsonDocument.Parse(body);
                    ok = doc.RootElement.ValueKind == JsonValueKind.Object
                        && doc.RootElement.TryGetProperty("ok", out var okEl)
                        && okEl.ValueKind == JsonValueKind.True;
                }
            }
            catch { ok = false; }
            SetRustState(ok);
            return ok;
        }
        finally
        {
            RustProbeGate.Release();
        }
    }

    private static string? GetQueryValue(string query, string key)
    {
        foreach (var part in query.Split('&', StringSplitOptions.RemoveEmptyEntries))
        {
            int eq = part.IndexOf('=');
            string k = eq < 0 ? part : part[..eq];
            if (!k.Equals(key, StringComparison.OrdinalIgnoreCase)) continue;
            string v = eq < 0 ? string.Empty : part[(eq + 1)..];
            try { return Uri.UnescapeDataString(v.Replace('+', ' ')).Trim(); }
            catch { return v.Trim(); }
        }
        return null;
    }

    /// <summary>仅 market=crypto / domain=crypto 的三条热路径可映射到 Rust；tradfi/美股恒走 Python。</summary>
    private static bool TryMapRustRoute(string path, out string rustPathAndQuery, out RustKind kind, out int timeoutMs)
    {
        rustPathAndQuery = string.Empty;
        kind = RustKind.Mtm;
        timeoutMs = 1200;
        if (string.IsNullOrEmpty(path) || path.StartsWith("http", StringComparison.OrdinalIgnoreCase)) return false;
        int qi = path.IndexOf('?');
        if (qi <= 0) return false;
        string route = path[..qi].Trim().ToLowerInvariant();
        string query = path[(qi + 1)..];
        string? marketKey;
        switch (route)
        {
            case "/api/terminal/book-trades":
                kind = RustKind.BookTrades; marketKey = "market"; rustPathAndQuery = "/rs/terminal/book-trades"; break;
            case "/api/terminal/klines":
                kind = RustKind.Klines; marketKey = "market"; rustPathAndQuery = "/rs/terminal/klines"; timeoutMs = 2500; break;
            case "/api/realtime/mtm":
                kind = RustKind.Mtm; marketKey = "domain"; rustPathAndQuery = "/rs/realtime/mtm"; break;
            default:
                return false;
        }
        if (!string.Equals(GetQueryValue(query, marketKey), "crypto", StringComparison.OrdinalIgnoreCase)) return false;
        rustPathAndQuery += "?" + query;
        return true;
    }

    private async Task<ApiResult?> TryRustGetAsync(string path)
    {
        if (!TryMapRustRoute(path, out string rustUrl, out var kind, out int timeoutMs)) return null;
        var sw = Stopwatch.StartNew();
        try
        {
            if (!await IsRustOnlineAsync().ConfigureAwait(false)) return null;
            using var cts = new CancellationTokenSource(timeoutMs);
            using var req = new HttpRequestMessage(HttpMethod.Get, RustBase + rustUrl);
            req.Headers.Add("Accept", "application/json");
            using var resp = await RustHttp.SendAsync(req, HttpCompletionOption.ResponseContentRead, cts.Token).ConfigureAwait(false);
            if (!resp.IsSuccessStatusCode)
            {
                // HTTP 400 表示参数/场所不支持（如非 binance venue 或非 crypto），直接无感回落 Python 8770，不误标 Rust 引擎离线
                if (resp.StatusCode != HttpStatusCode.BadRequest)
                    SetRustState(false);
                return null;
            }
            string raw = await resp.Content.ReadAsStringAsync(cts.Token).ConfigureAwait(false);
            JsonElement data = BuildRustPayload(kind, raw);
            if (data.ValueKind != JsonValueKind.Object) { SetRustState(false); return null; }
            sw.Stop();
            RecordLatencySample(path, sw.ElapsedMilliseconds);
            return new ApiResult
            {
                Ok = true,
                StatusCode = 200,
                LatencyMs = sw.ElapsedMilliseconds,
                Data = data,
            };
        }
        catch
        {
            SetRustState(false);
            return null;
        }
    }

    private static bool IsJsonTrue(JsonNode? n) => n is JsonValue v && v.TryGetValue<bool>(out bool b) && b;

    private static double NodeDouble(JsonNode? n)
    {
        if (n is not JsonValue v) return 0;
        if (v.TryGetValue<double>(out double d) && double.IsFinite(d)) return d;
        if (v.TryGetValue<string>(out string? s) && double.TryParse(s, NumberStyles.Float, CultureInfo.InvariantCulture, out double ds) && double.IsFinite(ds)) return ds;
        return 0;
    }

    private static double LevelPrice(JsonNode? lv)
        => lv is JsonArray a && a.Count >= 1 ? NodeDouble(a[0]) : (lv is JsonObject o ? NodeDouble(o["price"]) : 0);

    /// <summary>
    /// 校验 Rust 子网关响应并适配为与 Python 8770 一致的形态（视图层零改动）；不合格返回 default 触发回落。
    /// </summary>
    private static JsonElement BuildRustPayload(RustKind kind, string raw)
    {
        try
        {
            if (string.IsNullOrWhiteSpace(raw)) return default;
            if (kind == RustKind.Klines)
            {
                // K 线契约 {ok, klines:{candles:[{t,o,h,l,c,v}]}} 与 Python 一致，直接解析，不做二次改写。
                using var kdoc = JsonDocument.Parse(raw);
                var kr = kdoc.RootElement;
                if (kr.ValueKind != JsonValueKind.Object
                    || !kr.TryGetProperty("ok", out var kok) || kok.ValueKind != JsonValueKind.True
                    || !kr.TryGetProperty("klines", out var ko) || ko.ValueKind != JsonValueKind.Object
                    || !ko.TryGetProperty("candles", out var kc) || kc.ValueKind != JsonValueKind.Array
                    || kc.GetArrayLength() == 0)
                    return default;
                return kr.Clone();
            }

            if (JsonNode.Parse(raw) is not JsonObject root || !IsJsonTrue(root["ok"])) return default;

            if (kind == RustKind.BookTrades)
            {
                if (root["book"] is not JsonObject book) return default;
                var bids = book["bids"] as JsonArray;
                var asks = book["asks"] as JsonArray;
                if ((bids == null || bids.Count == 0) && (asks == null || asks.Count == 0)) return default;

                double bid = NodeDouble(book["bid"]);
                double ask = NodeDouble(book["ask"]);
                if (bid <= 0 && bids is { Count: > 0 }) bid = LevelPrice(bids[0]);
                if (ask <= 0 && asks is { Count: > 0 }) ask = LevelPrice(asks[0]);
                double mid = bid > 0 && ask > 0 ? (bid + ask) * 0.5 : Math.Max(bid, ask);

                // 逐笔成交：Python 形态读取 time/ts，Rust 契约为 t（秒或毫秒）→ 补充 HH:mm:ss 的 time；同时取最新成交价作 last_price。
                double lastPx = 0;
                double lastT = double.MinValue;
                if (book["recent_trades"] is JsonArray trades)
                {
                    foreach (var tn in trades)
                    {
                        if (tn is not JsonObject tr) continue;
                        double t = NodeDouble(tr["t"]);
                        if (t > 0)
                        {
                            long ms = t > 1e11 ? (long)t : (long)(t * 1000.0);
                            if (tr["ts_ms"] == null) tr["ts_ms"] = ms;
                            if (tr["time"] == null)
                                tr["time"] = DateTimeOffset.FromUnixTimeMilliseconds(ms).ToLocalTime().ToString("HH:mm:ss", CultureInfo.InvariantCulture);
                        }
                        if (tr["amount"] == null && tr["qty"] != null)
                            tr["amount"] = tr["qty"]!.DeepClone();
                        // 兼容 MarketTerminalView.cs:1094 的 is_buyer_maker 判断，防止 sell 被默认 false 误判为主买。
                        if (tr["is_buyer_maker"] == null && tr["side"] is JsonValue sv && sv.TryGetValue<string>(out var sideStr))
                            tr["is_buyer_maker"] = string.Equals(sideStr, "sell", StringComparison.OrdinalIgnoreCase);
                        double px = NodeDouble(tr["price"]);
                        if (px > 0 && t >= lastT) { lastT = t; lastPx = px; }
                    }
                }
                if (book["market"] == null) book["market"] = "crypto";
                if (book["mid_price"] == null && mid > 0) book["mid_price"] = mid;
                if (book["last_price"] == null)
                {
                    double lp = lastPx > 0 ? lastPx : mid;
                    if (lp > 0) book["last_price"] = lp;
                }
                if (book["quote_time_ms"] == null && book["updated_ms"] != null) book["quote_time_ms"] = book["updated_ms"]!.DeepClone();
                if (root["server_ts_ms"] == null) root["server_ts_ms"] = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();
            }
            else // Mtm
            {
                if (root["mtm"] is not JsonObject mtm || mtm["quotes"] is not JsonObject quotes || quotes.Count == 0) return default;
                // Python 形态在顶层与 mtm 内同时提供 quotes（HomeView 读顶层，MarketTerminal/TradeView 兼读两处）。
                if (root["quotes"] == null) root["quotes"] = quotes.DeepClone();
                if (root["domain"] == null) root["domain"] = "crypto";
                if (root["server_utc"] == null) root["server_utc"] = DateTime.UtcNow.ToString("o", CultureInfo.InvariantCulture);
            }

            using var doc = JsonDocument.Parse(root.ToJsonString());
            return doc.RootElement.Clone();
        }
        catch
        {
            return default;
        }
    }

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
        var res = await SendAsync(HttpMethod.Get, "/api/auth/status", null, suppressAuthEvent: true, allowCsrfRetry: false, timeoutSec: 20).ConfigureAwait(false);
        if (res.Ok)
        {
            var csrf = res.Data.GetStr("csrf_token");
            var pre = res.Data.GetStr("pre_auth_token");
            if (!string.IsNullOrEmpty(csrf)) _csrfToken = csrf;
            if (!string.IsNullOrEmpty(pre)) _preAuthToken = pre;
        }
        return ActiveToken;
    }

    public static string BuildGetCacheKey(string baseUrl, string path)
        => $"api_get_{baseUrl}|{path}";

    private static bool IsCacheableGetPath(string path)
    {
        if (string.IsNullOrWhiteSpace(path)) return false;
        string p = path.Split('?')[0].Trim().ToLowerInvariant();
        if (p is "/api/ping" or "/api/health" or "/api/auth/status" or "/api/auth/logout" or "/api/events" or "/api/stream")
            return false;
        if (p.Contains("/stream", StringComparison.Ordinal)) return false;
        return true;
    }

    /// <summary>0ms 同步读取任意 GET 接口的客户端 SWR 缓存（默认不阻塞读盘，适合 UI 切页秒出）。</summary>
    public bool TryGetCachedGet(string path, out JsonElement data, out DateTime savedUtc, TimeSpan? maxAge = null, bool memoryOnly = false)
    {
        string ck = BuildGetCacheKey(BaseUrl, path);
        return memoryOnly
            ? DesktopCacheService.TryGetMemoryOnly(ck, out data, out savedUtc, maxAge)
            : DesktopCacheService.TryGet(ck, out data, out savedUtc, maxAge);
    }

    /// <summary>
    /// 带新鲜度冷却窗口的透明 SWR GET：
    /// 若在 freshTtl 窗口内命中内存缓存，0ms 直接返回（绝不重复敲打后端 GIL）；否则走 Single-Flight 合并请求。
    /// </summary>
    public Task<ApiResult> GetSwrAsync(string path, TimeSpan freshTtl, bool forceNetwork = false, bool suppressAuthEvent = false, int timeoutSec = 45)
    {
        if (!forceNetwork && freshTtl > TimeSpan.Zero && IsCacheableGetPath(path))
        {
            string ck = BuildGetCacheKey(BaseUrl, path);
            if (DesktopCacheService.TryGetMemoryOnly(ck, out var cached, out _, freshTtl))
            {
                return Task.FromResult(new ApiResult
                {
                    Ok = true,
                    StatusCode = 200,
                    LatencyMs = 0,
                    Data = cached,
                    FromCache = true,
                });
            }
        }
        return GetAsync(path, suppressAuthEvent: suppressAuthEvent, timeoutSec: timeoutSec);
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
            // 加密高频三路径优先走 Rust 热通道；返回 null（非加密/Rust 离线/超时/字段不合格）即无感回落 Python。
            var res = await TryRustGetAsync(path).ConfigureAwait(false)
                ?? await SendAsync(HttpMethod.Get, path, null, suppressAuthEvent, allowCsrfRetry: false, timeoutSec: timeoutSec).ConfigureAwait(false);
            if (res.Ok && IsCacheableGetPath(path) && res.Data.ValueKind is JsonValueKind.Object or JsonValueKind.Array)
            {
                DesktopCacheService.Set(BuildGetCacheKey(BaseUrl, path), res.Data);
            }
            return res;
        }
        finally
        {
            _inflightGets.TryRemove(key, out _);
        }
    }

    public async Task<ApiResult> PostAsync(string path, object? payload = null, bool suppressAuthEvent = false, int timeoutSec = 45)
    {
        if (string.IsNullOrEmpty(ActiveToken))
            await EnsureCsrfTokenAsync().ConfigureAwait(false);
        return await SendAsync(HttpMethod.Post, path, payload ?? new { }, suppressAuthEvent, allowCsrfRetry: true, timeoutSec: timeoutSec).ConfigureAwait(false);
    }

    public async Task<ApiResult> DeleteAsync(string path, object? payload = null, bool suppressAuthEvent = false, int timeoutSec = 45)
    {
        if (string.IsNullOrEmpty(ActiveToken))
            await EnsureCsrfTokenAsync().ConfigureAwait(false);
        return await SendAsync(HttpMethod.Delete, path, payload, suppressAuthEvent, allowCsrfRetry: true, timeoutSec: timeoutSec).ConfigureAwait(false);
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

            using var resp = await _http.SendAsync(req, cts.Token).ConfigureAwait(false);
            string raw = await resp.Content.ReadAsStringAsync(cts.Token).ConfigureAwait(false);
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
                    string refreshed = await EnsureCsrfTokenAsync(forceRefresh: true).ConfigureAwait(false);
                    if (!string.IsNullOrEmpty(refreshed))
                    {
                        return await SendAsync(method, path, payload, suppressAuthEvent, allowCsrfRetry: false, timeoutSec: timeoutSec).ConfigureAwait(false);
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

    /// <summary>供主窗口 5s 存活心跳回写最新本地引擎 RTT，零额外请求驱动全局延迟胶囊实时跳动。</summary>
    public void RecordExternalEnginePing(long elapsedMs)
    {
        if (elapsedMs < 0) return;
        RecordLatencySample("/api/ping", elapsedMs);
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
                while (_engineRttWindow.Count > 8) _engineRttWindow.Dequeue();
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
