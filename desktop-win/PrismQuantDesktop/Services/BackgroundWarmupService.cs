using System.Text.Json;

namespace PrismQuantDesktop.Services;

/// <summary>只预热可复用的研究资料、期权链与日常行情。账户及交易状态由前台按当前渠道读取。</summary>
public sealed class BackgroundWarmupService : IDisposable
{
    private readonly PrismApiClient _api;
    private CancellationTokenSource? _cts;
    private int _started;

    public static readonly (string Market, string Symbol, string Interval)[] HotKlines =
    [
        ("tradfi", "NVDA", "1h"),
        ("tradfi", "SPY", "1h"),
        ("tradfi", "QQQ", "1h"),
        ("tradfi", "AAPL", "1h"),
        ("tradfi", "MSFT", "1h"),
        ("tradfi", "TSLA", "1h"),
        ("tradfi", "AVGO", "1h"),
        ("tradfi", "MU", "1h"),
        ("crypto", "BTCUSDT", "1h"),
        ("crypto", "ETHUSDT", "1h"),
        ("crypto", "SOLUSDT", "1h"),
        ("tradfi", "NVDA", "1d"),
        ("crypto", "BTCUSDT", "1d"),
    ];

    public BackgroundWarmupService(PrismApiClient api)
    {
        _api = api;
    }

    private static MarketChannel DefaultChannel(string market) =>
        MarketChannel.Select(market, market == "crypto" ? "binance" : "schwab", "auto");

    public static string ResearchCsKey(string market, string interval, int limit, string fid, int hz)
        => $"res_cs_{market}|{interval}|{limit}|{fid}|{hz}|{BackendEndpointService.CurrentBaseUrl}";

    internal const int FactorHorizon = 4;
    public static string ResearchFacKey(string market, string symbol, string interval, int limit, string formula, int hz)
        => $"res_fac_{market}|{symbol}|{interval}|{limit}|{formula}|{hz}|{BackendEndpointService.CurrentBaseUrl}";

    public static string ResearchRegKey(string market, string symbol, string interval, int limit)
        => $"res_reg_{market}|{symbol}|{interval}|{limit}|{BackendEndpointService.CurrentBaseUrl}";

    public static string ResearchFeatKey(string market, string symbol, string interval, int limit)
        => $"res_feat_{market}|{symbol}|{interval}|{limit}|{BackendEndpointService.CurrentBaseUrl}";

    public static string ResearchCtaKey(string market, string interval, int limit)
        => $"res_cta_{market}|{interval}|{limit}|{BackendEndpointService.CurrentBaseUrl}";

    public static string ResearchSimKey(string market, string symbol, string interval, int limit, string formula, double ez, double xz, double dd, string sD, string eD, bool allowShort = false)
        => FormattableString.Invariant($"res_sim_v2_{market}|{allowShort}|{symbol}|{interval}|{limit}|{formula}|{ez:R}|{xz:R}|{dd:R}|{sD}|{eD}|{BackendEndpointService.CurrentBaseUrl}");

    internal static string PodKey => $"research_pods|{BackendEndpointService.CurrentBaseUrl}";
    public const string AiDispatcherKey = "res_ai_dispatcher_status";
    public const string AiShadowKey = "res_ai_shadow_status";
    public const string AiCandsKey = "res_ai_shadow_cands";

    public void StartOnce()
    {
        if (Interlocked.Exchange(ref _started, 1) != 0) return;
        DesktopCacheService.PreloadHotDiskKeysAsync();
        _cts = new CancellationTokenSource();
        var ct = _cts.Token;
        _ = Task.Run(() => RunWarmupLoopAsync(ct), ct);
    }

    private async Task RunWarmupLoopAsync(CancellationToken ct)
    {
        using var gate = new SemaphoreSlim(2, 2);

        async Task RunPacedAsync(Func<Task> work)
        {
            await gate.WaitAsync(ct);
            try
            {
                await work();
                await Task.Delay(320, ct); // 主动让出 GIL 与网络带宽给前台行情与交易通道
            }
            catch (OperationCanceledException) { }
            catch { }
            finally { gate.Release(); }
        }

        async Task WarmChartsAsync(string market, long session)
        {
            foreach (var (mkt, sym, iv) in HotKlines)
            {
                if (ct.IsCancellationRequested || session != DesktopCacheService.SessionVersion) return;
                if (mkt != market) continue;
                var channel = DefaultChannel(mkt);
                string key = channel.CandleKey(sym, iv);
                if (DesktopCacheService.TryGet(key, out _, out _, TimeSpan.FromSeconds(4)))
                    continue;
                try
                {
                    var res = await _api.GetAsync(
                        channel.CandleUrl(sym, iv, 800),
                        suppressAuthEvent: true,
                        timeoutSec: 25);
                    if (!ct.IsCancellationRequested && key == channel.CandleKey(sym, iv) && res.Ok && channel.AcceptsCandles(res.Data, sym, iv) && res.Data.ValueKind == JsonValueKind.Object)
                        DesktopCacheService.SetForSession(key, res.Data, session);
                }
                catch { }
                await Task.Delay(220, ct);
            }
        }

        try
        {
            // 两个市场各串行预热，和前台复用相同请求，首图不排在研究任务之后。
            long session = DesktopCacheService.SessionVersion;
            var charts = Task.WhenAll(WarmChartsAsync("tradfi", session), WarmChartsAsync("crypto", session));
            await Task.Delay(1200, ct);

            (string Key, string Path, TimeSpan Ttl, int Timeout)[] lightGets =
            [
                ("inst_rigor_overview", "/api/research/rigor/overview", TimeSpan.FromMinutes(2), 30),
                ("opt_chain_SPY_30", "/api/options/chain?symbol=SPY&dte=30", TimeSpan.FromMinutes(15), 20),
                ("opt_chain_QQQ_30", "/api/options/chain?symbol=QQQ&dte=30", TimeSpan.FromMinutes(15), 20),
                ("opt_chain_NVDA_30", "/api/options/chain?symbol=NVDA&dte=30", TimeSpan.FromMinutes(15), 20),
                (PodKey, "/api/research/multi-pod/blueprint?cached=1", TimeSpan.FromMinutes(2), 90),
                ("inst_hypotheses_v2", "/api/research/hypotheses", TimeSpan.FromMinutes(15), 25),
                ("inst_tca_v2", "/api/research/route-b/execution-alpha?notional=10000", TimeSpan.FromMinutes(15), 25),
                ("inst_drift_v2", "/api/research/paper-drift/dual?lookback_days=7", TimeSpan.FromMinutes(10), 25),
                ("inst_altdata_v2", "/api/research/altdata/status", TimeSpan.FromMinutes(10), 25),
                (AiDispatcherKey, "/api/research/dispatcher/status", TimeSpan.FromMinutes(10), 20),
                (AiShadowKey, "/api/research/shadow/status", TimeSpan.FromMinutes(10), 20),
                (AiCandsKey, "/api/research/shadow/live-candidates", TimeSpan.FromMinutes(10), 20),
            ];
            // 复用页面本身的会话缓存，避免期权链冷请求挡住常用页面。
            var pages = new[] { "/api/prediction/overview", "/api/strategies", "/api/evidence/ledger", "/api/reconcile/status", "/api/survival/discipline" };
            var warmPages = pages.Select(path => RunPacedAsync(() =>
                _api.GetSwrAsync(path, TimeSpan.FromSeconds(30), suppressAuthEvent: true, timeoutSec: 5)));
            var warmData = lightGets.Select(g => RunPacedAsync(() => WarmGetIfStaleAsync(g.Key, g.Path, g.Ttl, g.Timeout, ct)));
            await Task.WhenAll(warmData.Take(1).Concat(warmPages).Concat(warmData.Skip(1)).Append(charts));

            await WarmPostIfStaleAsync(ResearchCsKey("tradfi_50", "1d", 3000, "csmom_vol_adj", 8), "/api/research/cross-sectional",
                    new { market = "tradfi_50", interval = "1d", limit = 3000, factor_id = "csmom_vol_adj", forward_horizon = 8, oos_ratio = 0.2 }, TimeSpan.FromMinutes(15), 120, ct);

            // 3. 最后逐项温和预热 5 个重型研究模块（单并发错峰，彻底杜绝抢占 Python GIL 拖慢交易 RTT）
            const string defaultFormula = "clip(ts_ret(close, 12) / (rv_14 + 0.0005), -4.0, 4.0)";
            (string Key, string Path, object Body, int Timeout)[] heavyPosts =
            [
                (ResearchFacKey("tradfi_50", "NVDA", "1d", 3000, defaultFormula, FactorHorizon), "/api/research/factor/evaluate",
                    new { market = "tradfi_50", symbol = "NVDA", interval = "1d", limit = 3000, formula = defaultFormula, forward_horizon = FactorHorizon }, 120),
                (ResearchSimKey("tradfi_50", "NVDA", "1d", 3000, defaultFormula, 0.85, 0.15, 12.0, "", ""), "/api/research/simulate",
                    new { market = "tradfi_50", symbol = "NVDA", interval = "1d", limit = 3000, formula = defaultFormula, entry_z = 0.85, exit_z = 0.15, max_dd_halt_pct = 12.0, allow_short = false }, 120),
                (ResearchRegKey("tradfi_50", "NVDA", "1d", 3000), "/api/research/regime",
                    new { market = "tradfi_50", symbol = "NVDA", interval = "1d", limit = 3000 }, 90),
                (ResearchFeatKey("tradfi_50", "NVDA", "1d", 3000), "/api/research/features",
                    new { market = "tradfi_50", symbol = "NVDA", interval = "1d", limit = 3000 }, 90),
                ($"{ResearchCtaKey("tradfi_50", "1d", 3000)}|gp_dynamic|man_ahl_bell|6", "/api/research/cta/run",
                    new { market = "tradfi_50", interval = "1d", limit = 3000, rebalance_mode = "gp_dynamic", trend_response_mode = "man_ahl_bell", rebalance_bars = 6 }, 120),
            ];
            foreach (var h in heavyPosts)
            {
                if (ct.IsCancellationRequested) return;
                await WarmPostIfStaleAsync(h.Key, h.Path, h.Body, TimeSpan.FromMinutes(30), h.Timeout, ct);
                await Task.Delay(500, ct);
            }
        }
        catch (OperationCanceledException) { }
        catch { }
    }

    private async Task WarmGetIfStaleAsync(string key, string path, TimeSpan freshWindow, int timeoutSec, CancellationToken ct)
    {
        if (ct.IsCancellationRequested) return;
        if (DesktopCacheService.TryGet(key, out _, out _, freshWindow)) return;
        try
        {
            long session = DesktopCacheService.SessionVersion;
            var res = await _api.GetSwrAsync(path, freshWindow, suppressAuthEvent: true, timeoutSec: timeoutSec);
            if (!ct.IsCancellationRequested && res.Ok && res.Data.ValueKind == JsonValueKind.Object)
                DesktopCacheService.SetForSession(key, res.Data, session);
        }
        catch { }
    }

    private async Task WarmPostIfStaleAsync(string key, string path, object payload, TimeSpan freshWindow, int timeoutSec, CancellationToken ct)
    {
        if (ct.IsCancellationRequested) return;
        if (DesktopCacheService.TryGet(key, out _, out _, freshWindow)) return;
        long session = DesktopCacheService.SessionVersion;
        try
        {
            var res = await _api.PostAsync(path, payload, suppressAuthEvent: true, timeoutSec: timeoutSec);
            if (!ct.IsCancellationRequested && res.Ok && MarketChannel.Confirmed(res.Data, "ok") &&
                !res.Data.GetObj("data_meta").GetBool("is_synthetic_fallback") &&
                !res.Data.GetObj("data_meta").GetStr("source").Contains("offline_deterministic_benchmark"))
                DesktopCacheService.SetForSession(key, res.Data, session);
        }
        catch { }
    }

    internal void Stop()
    {
        var cts = Interlocked.Exchange(ref _cts, null);
        cts?.Cancel();
        cts?.Dispose();
        Interlocked.Exchange(ref _started, 0);
    }

    public void Dispose() => Stop();
}
