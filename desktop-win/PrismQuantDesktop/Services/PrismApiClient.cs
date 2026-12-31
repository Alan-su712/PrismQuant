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
    private readonly HttpClient _http;
    private readonly System.Collections.Concurrent.ConcurrentDictionary<(RequestScope, string), Lazy<Task<ApiResult>>> _inflightGets = new();
    private readonly object _latLock = new();
    private readonly Queue<long> _engineRttWindow = new(24);
    private static readonly object SessionGate = new();
    private sealed class Session(RequestScope scope)
    {
        public readonly RequestScope Scope = scope;
        public readonly CookieContainer Cookies = new();
        public volatile string Token = string.Empty;
        public volatile bool Required;
        public bool Notified;
    }
    private Session? _session;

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
            if (BackendHostService.NoLocalListener(RustBase))
            {
                SetRustState(false);
                return false;
            }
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
            string k = Uri.UnescapeDataString(eq < 0 ? part : part[..eq]);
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
                kind = RustKind.Klines; marketKey = "market"; rustPathAndQuery = "/rs/terminal/klines"; timeoutMs = 5500; break;
            case "/api/realtime/mtm":
                kind = RustKind.Mtm; marketKey = "domain"; rustPathAndQuery = "/rs/realtime/mtm"; break;
            default:
                return false;
        }
        if (!string.Equals(GetQueryValue(query, marketKey), "crypto", StringComparison.OrdinalIgnoreCase)) return false;
        // 快速通道只有默认行情源，不能接管指定渠道或产品的请求。
        if (GetQueryValue(query, "venue") != null || GetQueryValue(query, "broker") != null ||
            GetQueryValue(query, "product_type") != null) return false;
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
                // 单个行情源返回错误时，本机引擎仍可服务其他订阅。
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
        catch (OperationCanceledException)
        {
            return null;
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
    private readonly record struct RequestScope(long Version, string Endpoint)
    {
        internal bool Current => Version == DesktopCacheService.SessionVersion && Endpoint == BackendEndpointService.CurrentBaseUrl;
    }

    private RequestScope Capture()
    {
        lock (SessionGate) return new(DesktopCacheService.SessionVersion, BaseUrl);
    }

    private Session? SessionFor(RequestScope scope)
    {
        lock (SessionGate)
        {
            if (!scope.Current) return null;
            if (_session?.Scope != scope) _session = new Session(scope);
            return _session;
        }
    }

    private Session? ReplaceSession(RequestScope scope, bool required = false)
    {
        lock (SessionGate)
        {
            if (!scope.Current) return null;
            DesktopCacheService.ClearSession();
            var next = scope with { Version = scope.Version + 1 };
            if (!next.Current) return null;
            return _session = new Session(next) { Required = required };
        }
    }

    private void RequireLogin(Session session, bool suppress)
    {
        Session? next;
        lock (SessionGate)
        {
            next = ReplaceSession(session.Scope, required: true);
            if (next == null) return;
            next.Notified = session.Notified || !suppress;
        }
        if (!suppress && !session.Notified && next.Scope.Current) OnAuthRequired?.Invoke();
    }

    // 标准容器不隔离同主机不同端口。仅从本次请求所属会话取用，迟到响应不得写入新容器。
    private static void AddCookies(HttpRequestMessage request, Session session)
    {
        string value = session.Cookies.GetCookieHeader(request.RequestUri!);
        if (value.Length > 0) request.Headers.TryAddWithoutValidation("Cookie", value);
    }

    private static void AcceptCookies(Uri uri, HttpResponseMessage response, Session session)
    {
        if (!response.Headers.TryGetValues("Set-Cookie", out var values)) return;
        foreach (string value in values)
            session.Cookies.SetCookies(uri, value);
    }

    private string ActiveToken(RequestScope scope) => SessionFor(scope)?.Token ?? string.Empty;
    private static ApiResult Expired() => new() { Error = "会话或节点已切换，请重新核对操作结果" };

    public long LastLatencyMs { get; private set; }
    public LatencyTelemetrySnapshot LatestTelemetry
    {
        get
        {
            lock (_latLock)
                return new LatencyTelemetrySnapshot(_engineRttMs, _engineP50Ms, _marketFeedMs, _venueExecMs, _lastResearchMs, DateTime.UtcNow);
        }
    }
    public bool AuthRequired
    {
        get => SessionFor(Capture())?.Required ?? false;
        set { if (SessionFor(Capture()) is { } session) session.Required = value; }
    }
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

    static PrismApiClient() => BackendEndpointService.EndpointChanged += _ =>
    {
        lock (SessionGate) DesktopCacheService.ClearSession();
    };

    public PrismApiClient()
    {
        var handler = new SocketsHttpHandler
        {
            UseCookies = false,
            AllowAutoRedirect = false,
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
    }

    private static Uri BuildUri(RequestScope scope, string path)
    {
        if (Uri.TryCreate(path, UriKind.Absolute, out var abs) && !abs.IsFile)
        {
            if (abs.GetLeftPart(UriPartial.Authority) != new Uri(scope.Endpoint).GetLeftPart(UriPartial.Authority))
                throw new InvalidOperationException("请求地址与当前节点不匹配");
            return abs;
        }
        string p = path.StartsWith('/') ? path : "/" + path;
        return new Uri(scope.Endpoint + p);
    }

    public async Task<HttpResponseMessage?> OpenStreamAsync(string path, CancellationToken ct)
    {
        try
        {
            var scope = Capture();
            using var req = new HttpRequestMessage(HttpMethod.Get, BuildUri(scope, path));
            req.Headers.Add("Origin", scope.Endpoint);
            req.Headers.Add("Accept", "text/event-stream");
            if (SessionFor(scope) is not { } session) return null;
            AddCookies(req, session);
            var response = await _http.SendAsync(req, HttpCompletionOption.ResponseHeadersRead, ct).ConfigureAwait(false);
            if (scope.Current && response.StatusCode == HttpStatusCode.Unauthorized)
                RequireLogin(session, suppress: false);
            if (scope.Current)
            {
                try { if (response.IsSuccessStatusCode) AcceptCookies(req.RequestUri!, response, session); }
                catch (CookieException) { response.Dispose(); return null; }
                return response;
            }
            response.Dispose();
            return null;
        }
        catch
        {
            return null;
        }
    }

    public Task<string> EnsureCsrfTokenAsync(bool forceRefresh = false)
        => EnsureCsrfTokenAsync(Capture(), forceRefresh);

    private async Task<string> EnsureCsrfTokenAsync(RequestScope scope, bool forceRefresh = false)
    {
        if (SessionFor(scope) is not { } session) return string.Empty;
        if (forceRefresh) session.Token = string.Empty;
        string active = session.Token;
        if (!string.IsNullOrEmpty(active)) return active;
        var res = await SendAsync(scope, HttpMethod.Get, "/api/auth/status", null, suppressAuthEvent: true, allowCsrfRetry: false, timeoutSec: 20).ConfigureAwait(false);
        return res.Ok && scope.Current ? ActiveToken(scope) : string.Empty;
    }

    public static string BuildGetCacheKey(string baseUrl, string path)
        => path.StartsWith("/api/terminal/", StringComparison.Ordinal) && path.Contains("market=tradfi", StringComparison.Ordinal)
            ? $"api_get_{baseUrl}|{MarketChannel.SessionMode}|{path}" : $"api_get_{baseUrl}|{path}";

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
        var scope = Capture();
        string ck = BuildGetCacheKey(scope.Endpoint, path);
        bool hit = memoryOnly
            ? DesktopCacheService.TryGetMemoryOnly(ck, out data, out savedUtc, maxAge)
            : DesktopCacheService.TryGet(ck, out data, out savedUtc, maxAge);
        if (scope.Current) return hit;
        data = default;
        savedUtc = default;
        return false;
    }

    /// <summary>
    /// 带新鲜度冷却窗口的透明 SWR GET：
    /// 若在 freshTtl 窗口内命中内存缓存，0ms 直接返回（绝不重复敲打后端 GIL）；否则走 Single-Flight 合并请求。
    /// </summary>
    public Task<ApiResult> GetSwrAsync(string path, TimeSpan freshTtl, bool forceNetwork = false, bool suppressAuthEvent = false, int timeoutSec = 45)
    {
        if (!forceNetwork && freshTtl > TimeSpan.Zero && IsCacheableGetPath(path))
        {
            if (TryGetCachedGet(path, out var cached, out _, freshTtl, memoryOnly: true))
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
        var scope = Capture();
        if (path.Equals("/api/ping", StringComparison.OrdinalIgnoreCase))
            return SendAsync(scope, HttpMethod.Get, path, null, suppressAuthEvent, allowCsrfRetry: false, timeoutSec: timeoutSec);
        return _inflightGets.GetOrAdd((scope, path), _ =>
            new Lazy<Task<ApiResult>>(() => SendGetCoalescedAsync(scope, path, suppressAuthEvent, timeoutSec))).Value;
    }

    private async Task<ApiResult> SendGetCoalescedAsync(RequestScope scope, string path, bool suppressAuthEvent, int timeoutSec)
    {
        try
        {
            string cacheKey = BuildGetCacheKey(scope.Endpoint, path);
            // 加密高频三路径优先走 Rust 热通道；返回 null（非加密/Rust 离线/超时/字段不合格）即无感回落 Python。
            var res = BackendEndpointService.IsLocalManaged ? await TryRustGetAsync(path).ConfigureAwait(false) : null;
            res ??= await SendAsync(scope, HttpMethod.Get, path, null, suppressAuthEvent, allowCsrfRetry: false, timeoutSec: timeoutSec).ConfigureAwait(false);
            if (!scope.Current) return res.StatusCode == 401 ? res : Expired();
            if (res.Ok && IsCacheableGetPath(path) && res.Data.ValueKind is JsonValueKind.Object or JsonValueKind.Array)
            {
                DesktopCacheService.SetForSession(cacheKey, res.Data, scope.Version);
            }
            return res;
        }
        finally
        {
            _inflightGets.TryRemove((scope, path), out _);
        }
    }

    private static bool MatchesReceipt(JsonElement receipt, JsonObject order, string venue, string product, string orderId, string status)
    {
        if (receipt.ValueKind != JsonValueKind.Object || string.IsNullOrWhiteSpace(orderId)) return false;
        var seen = new HashSet<string>();
        foreach (var field in receipt.EnumerateObject())
        {
            if (!seen.Add(field.Name)) return false;
            if (field.Name == "ok" && field.Value.ValueKind != (status == "RECONCILED" ? JsonValueKind.False : JsonValueKind.True))
                return false;
            var expected = field.Name switch
            {
                "venue" or "broker" => venue,
                "product_type" => product,
                "order_id" => orderId,
                "status" => status,
                "market" or "mode" or "symbol" or "side" or "client_intent_id" or "order_type" or "size_mode"
                    or "limit_price" or "amount" => order[field.Name]?.ToString(),
                _ => null
            };
            if (expected == null) continue;
            if (field.Value.ValueKind is not (JsonValueKind.String or JsonValueKind.Number)) return false;
            string actual = field.Value.ToString();
            if (field.Name is "limit_price" or "amount")
            {
                if (!decimal.TryParse(expected, NumberStyles.Float, CultureInfo.InvariantCulture, out var a)
                    || !decimal.TryParse(actual, NumberStyles.Float, CultureInfo.InvariantCulture, out var b) || a != b)
                    return false;
            }
            else if (!string.Equals(expected, actual, field.Name is "client_intent_id" or "order_id"
                ? StringComparison.Ordinal : StringComparison.OrdinalIgnoreCase)) return false;
        }
        return true;
    }

    public async Task<ApiResult> PostAsync(string path, object? payload = null, bool suppressAuthEvent = false, int timeoutSec = 45)
    {
        var scope = Capture();
        string route;
        try { route = BuildUri(scope, path).AbsolutePath; }
        catch (Exception e) when (e is UriFormatException or InvalidOperationException)
        {
            return new ApiResult { Error = "请求地址与当前节点不匹配" };
        }
        if (route.Equals("/api/auth/logout", StringComparison.OrdinalIgnoreCase))
        {
            // 先结束本地会话。旧凭据只交给这一次注销，失败和迟到回执均不再写回。
            if (SessionFor(scope) is not { } old || ReplaceSession(scope) is not { } next) return Expired();
            return await SendAsync(next.Scope, HttpMethod.Post, path, payload, suppressAuthEvent,
                allowCsrfRetry: false, timeoutSec: timeoutSec, logout: old).ConfigureAwait(false);
        }
        if (string.IsNullOrEmpty(ActiveToken(scope)))
            await EnsureCsrfTokenAsync(scope).ConfigureAwait(false);
        if (!scope.Current) return Expired();
        if (route == "/api/terminal/order" && payload != null &&
            JsonSerializer.SerializeToNode(payload) is JsonObject order && order["mode"]?.ToString() == "live" &&
            order["client_intent_id"] == null)
        {
            // 仅保存待核实的随机编号。重启、报价拒绝和响应丢失都不产生新编号。
            var fields = new[] { "market", "symbol", "side", "order_type", "size_mode", "amount", "limit_price" };
            var data = JsonSerializer.SerializeToUtf8Bytes(fields.Select(k => order[k]));
            var name = Convert.ToHexString(System.Security.Cryptography.SHA256.HashData(data));
            bool crypto = string.Equals(order["market"]?.ToString(), "crypto", StringComparison.OrdinalIgnoreCase);
            string venue = (order["venue"] ?? order["broker"])?.ToString().ToLowerInvariant() ?? (crypto ? "binance" : "schwab");
            string product = order["product_type"]?.ToString().ToLowerInvariant() ?? (crypto ? "spot" : "equity");
            string dir = Path.Combine(DesktopPaths.DataRoot, "pending-orders");
            var scoped = JsonSerializer.SerializeToUtf8Bytes(new { scope.Endpoint, venue, product, name });
            string file = Path.Combine(dir, Convert.ToHexString(System.Security.Cryptography.SHA256.HashData(scoped)));
            try
            {
                Directory.CreateDirectory(dir);
                // 旧记录只有编号，没有端点证据；不能猜测归属，也不能在新端点另发一笔。
                if (File.Exists(Path.Combine(dir, name)))
                    return new ApiResult { Error = "旧版委托缺少节点记录，请先核对原委托" };
                if (!File.Exists(file))
                {
                    using var output = new FileStream(file, FileMode.CreateNew, FileAccess.Write, FileShare.None);
                    output.Write(Guid.NewGuid().ToByteArray());
                    output.Flush(true);
                }
                string id = new Guid(File.ReadAllBytes(file)).ToString("N");
                order["client_intent_id"] = id;
                var result = await SendAsync(scope, HttpMethod.Post, path, order, suppressAuthEvent, allowCsrfRetry: false, timeoutSec: timeoutSec).ConfigureAwait(false);
                if (!scope.Current) return Expired();
                bool resolved = result.StatusCode == 409 && result.Data.GetStr("code") == "ORDER_RECONCILED"
                    && !string.IsNullOrEmpty(result.Data.GetStr("order_id"));
                if (!result.Ok && !resolved) return result;
                var details = result.Data.GetObj("result");
                string orderId = (resolved ? result.Data : details).GetStr("order_id");
                string status = resolved ? "RECONCILED" : details.GetStr("status");
                if ((!resolved && (!result.Data.GetBool(false, "ok") || status is not ("SUBMITTED" or "FILLED")))
                    || !MatchesReceipt(result.Data, order, venue, product, orderId, status)
                    || (result.Data.TryGetProperty("result", out _) && !MatchesReceipt(details, order, venue, product, orderId, status)))
                    return new ApiResult { Error = "未确认委托，请先核对订单" };
                if (new Guid(File.ReadAllBytes(file)).ToString("N") == id) File.Delete(file);
                return result;
            }
            catch (Exception e) when (e is IOException or UnauthorizedAccessException or ArgumentException)
            {
                return new ApiResult { Error = "委托编号无法核实，请先核对订单" };
            }
        }
        return await SendAsync(scope, HttpMethod.Post, path, payload ?? new { }, suppressAuthEvent, allowCsrfRetry: route != "/api/terminal/manual-live", timeoutSec: timeoutSec).ConfigureAwait(false);
    }

    public async Task<ApiResult> DeleteAsync(string path, object? payload = null, bool suppressAuthEvent = false, int timeoutSec = 45)
    {
        var scope = Capture();
        if (string.IsNullOrEmpty(ActiveToken(scope)))
            await EnsureCsrfTokenAsync(scope).ConfigureAwait(false);
        return await SendAsync(scope, HttpMethod.Delete, path, payload, suppressAuthEvent, allowCsrfRetry: true, timeoutSec: timeoutSec).ConfigureAwait(false);
    }

    private async Task<ApiResult> SendAsync(RequestScope scope, HttpMethod method, string path, object? payload, bool suppressAuthEvent, bool allowCsrfRetry = true, int timeoutSec = 45, Session? logout = null)
    {
        var sw = Stopwatch.StartNew();
        using var cts = new CancellationTokenSource(TimeSpan.FromSeconds(Math.Clamp(timeoutSec, 5, 300)));
        try
        {
            if ((logout ?? SessionFor(scope)) is not { } session) return Expired();
            using var req = new HttpRequestMessage(method, BuildUri(scope, path));
            req.Headers.Add("Origin", scope.Endpoint);
            AddCookies(req, session);
            bool setup = method == HttpMethod.Post && req.RequestUri!.AbsolutePath.Equals("/api/auth/setup", StringComparison.OrdinalIgnoreCase);
            JsonValueKind protection = JsonValueKind.Undefined;
            string? admin = null;
            if (method != HttpMethod.Get)
            {
                string activeTok = session.Token;
                if (!string.IsNullOrEmpty(activeTok))
                    req.Headers.Add("X-PrismQuant-Token", activeTok);
                if (payload is not null || method == HttpMethod.Post)
                {
                    string json = JsonSerializer.Serialize(payload ?? new { });
                    if (setup)
                    {
                        using var sent = JsonDocument.Parse(json);
                        var body = sent.RootElement;
                        if (body.ValueKind != JsonValueKind.Object || !body.TryGetProperty("enabled", out var flag)
                            || flag.ValueKind is not (JsonValueKind.True or JsonValueKind.False)
                            || !body.TryGetProperty("username", out var user) || user.ValueKind != JsonValueKind.String
                            || string.IsNullOrWhiteSpace(admin = user.GetString()?.Trim()))
                            return new ApiResult { Error = "请核实管理员和登录保护状态" };
                        protection = flag.ValueKind;
                    }
                    req.Content = new StringContent(json, Encoding.UTF8, "application/json");
                }
            }

            if (!scope.Current) return Expired();
            using var resp = await _http.SendAsync(req, cts.Token).ConfigureAwait(false);
            string raw = await resp.Content.ReadAsStringAsync(cts.Token).ConfigureAwait(false);
            if (!scope.Current) return Expired();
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

            if (!scope.Current) return Expired();
            if (logout == null && resp.IsSuccessStatusCode)
            {
                lock (SessionGate)
                {
                    if (!scope.Current) return Expired();
                    bool reset = method == HttpMethod.Post && req.RequestUri!.AbsolutePath == "/api/auth/reset-totp";
                    if (setup || reset || method == HttpMethod.Post && req.RequestUri!.AbsolutePath.Equals("/api/auth/login", StringComparison.OrdinalIgnoreCase))
                    {
                        if (setup)
                        {
                            if (root.ValueKind != JsonValueKind.Object
                                || !root.TryGetProperty("ok", out var ok) || ok.ValueKind != JsonValueKind.True
                                || !root.TryGetProperty("authenticated", out var auth) || auth.ValueKind != JsonValueKind.True
                                || !root.TryGetProperty("enabled", out var flag) || flag.ValueKind != protection
                                || !root.TryGetProperty("username", out var user) || user.ValueKind != JsonValueKind.String
                                || user.GetString() != admin)
                                return new ApiResult { Error = "管理员登录保护回执未核实" };
                        }
                        else if (reset && (!MarketChannel.Confirmed(root, "ok") || !MarketChannel.Confirmed(root, "authenticated")
                            || string.IsNullOrWhiteSpace(root.GetStr("csrf_token"))))
                            return new ApiResult { Error = "登录状态未确认" };
                        else if (!root.GetBool(false, "ok", "authenticated") || !root.GetBool(true, "authenticated"))
                            return new ApiResult { Error = "登录状态未确认" };
                        if (ReplaceSession(scope) is not { } next) return Expired();
                        session = next;
                    }
                    AcceptCookies(req.RequestUri!, resp, session);
                    string tok = root.GetStr("csrf_token");
                    if (string.IsNullOrEmpty(tok)) tok = root.GetStr("pre_auth_token");
                    if (!string.IsNullOrEmpty(tok)) session.Token = tok;
                }
            }

            int code = (int)resp.StatusCode;
            if (code == 403 && allowCsrfRetry && method != HttpMethod.Get)
            {
                string errCode = parsed ? root.GetStr("code") : string.Empty;
                if (string.Equals(errCode, "CSRF_INVALID", StringComparison.OrdinalIgnoreCase))
                {
                    string refreshed = await EnsureCsrfTokenAsync(scope, forceRefresh: true).ConfigureAwait(false);
                    if (!scope.Current) return Expired();
                    // 过期后只允许预览与急停重试。授权、委托和恢复都需要用户重新确认。
                    if (!string.IsNullOrEmpty(refreshed) && method == HttpMethod.Post
                        && req.RequestUri?.AbsolutePath is "/api/terminal/order-preview" or "/api/kill")
                    {
                        return await SendAsync(scope, method, path, payload, suppressAuthEvent, allowCsrfRetry: false, timeoutSec: timeoutSec).ConfigureAwait(false);
                    }
                }
            }

            if (code == 401 && logout == null) RequireLogin(session, suppressAuthEvent);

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
                Error = ex is CookieException ? "会话标记无效" : ex.Message,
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

    public static JsonElement GetObj(this JsonElement el, params ReadOnlySpan<string> names)
    {
        foreach (var n in names)
            if (el.TryProp(n, out var v) && v.ValueKind == JsonValueKind.Object)
                return v;
        return default;
    }

    public static List<JsonElement> GetArr(this JsonElement el, params ReadOnlySpan<string> names)
    {
        foreach (var n in names)
        {
            if (el.TryProp(n, out var v) && v.ValueKind == JsonValueKind.Array)
            {
                var list = new List<JsonElement>(v.GetArrayLength());
                foreach (var item in v.EnumerateArray()) list.Add(item);
                return list;
            }
        }
        return [];
    }

    public static string GetStr(this JsonElement el, params ReadOnlySpan<string> names)
    {
        foreach (var n in names)
        {
            if (!el.TryProp(n, out var v)) continue;
            if (v.ValueKind == JsonValueKind.String) return v.GetString() ?? string.Empty;
            if (v.ValueKind is JsonValueKind.Number or JsonValueKind.True or JsonValueKind.False) return v.ToString();
        }
        return string.Empty;
    }

    public static double? GetDouble(this JsonElement el, params ReadOnlySpan<string> names)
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

    public static bool GetBool(this JsonElement el, bool fallback, params ReadOnlySpan<string> names)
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
