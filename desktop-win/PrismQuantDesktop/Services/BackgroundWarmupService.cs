using System.Text.Json;

namespace PrismQuantDesktop.Services;

/// <summary>
/// 低优先级错峰后台预热调度器（严控并发 ≤ 2 + 帧间让渡 320ms，彻底避免抢占交易通道与 Python GIL）：
/// - 优先预热轻量机构 GET 面板与热门 K 线，再逐项温和预热 DuckDB 重型研究分析
/// - 写入 DesktopCacheService 两级持久化缓存，切换视图 0ms 秒开
/// </summary>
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

    public static string KlineCacheKey(string market, string symbol, string interval)
        => $"kline_{market.ToLowerInvariant()}_{symbol.ToUpperInvariant()}_{interval.ToLowerInvariant()}";

    public static string ResearchCsKey(string market, string interval, int limit, string fid, int hz)
        => $"res_cs_{market}|{interval}|{limit}|{fid}|{hz}";

    public static string ResearchFacKey(string market, string symbol, string interval, int limit, string formula, int hz)
        => $"res_fac_{market}|{symbol}|{interval}|{limit}|{formula}|{hz}";

    public static string ResearchRegKey(string market, string symbol, string interval, int limit)
        => $"res_reg_{market}|{symbol}|{interval}|{limit}";

    public static string ResearchFeatKey(string market, string symbol, string interval, int limit)
        => $"res_feat_{market}|{symbol}|{interval}|{limit}";

    public static string ResearchCtaKey(string market, string interval, int limit)
        => $"res_cta_{market}|{interval}|{limit}";

    public static string ResearchSimKey(string market, string symbol, string interval, int limit, string formula, double ez, double xz, double dd, string sD, string eD)
        => $"res_sim_{market}|{symbol}|{interval}|{limit}|{formula}|{ez:0.###}|{xz:0.###}|{dd:0.###}|{sD}|{eD}";

    public const string AiDispatcherKey = "res_ai_dispatcher_status";
    public const string AiShadowKey = "res_ai_shadow_status";
    public const string AiCandsKey = "res_ai_shadow_cands";

    public void StartOnce()
    {
        if (Interlocked.Exchange(ref _started, 1) != 0) return;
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

        try
        {
            // 启动后错峰等待 1.2s，确保首屏总览、SSE 与实时行情先满速完成
            await Task.Delay(1200, ct);

            // 1. 先低并发错峰预热全站核心面板、双市场域状态、设置、作战墙与 OPRA 期权链（保证每个页面切入即 0ms 秒开）
            (string Key, string Path, TimeSpan Ttl, int Timeout)[] lightGets =
            [
                ("home_status_tradfi_v1", "/api/status?venue=schwab", TimeSpan.FromMinutes(2), 15),
                ("home_status_crypto_v1", "/api/status?venue=binance", TimeSpan.FromMinutes(2), 15),
                ("home_autopilot_v1", "/api/autopilot/center", TimeSpan.FromMinutes(3), 15),
                ("mkt_mtm_tradfi_v1", "/api/realtime/mtm?domain=tradfi", TimeSpan.FromMinutes(3), 15),
                ("mkt_mtm_crypto_v1", "/api/realtime/mtm?domain=crypto", TimeSpan.FromMinutes(3), 15),
                ("mkt_status_v1", "/api/status", TimeSpan.FromMinutes(2), 15),
                ("cr_omni_binance_all", "/api/crypto/omni?venue=binance&pool=all", TimeSpan.FromMinutes(3), 15),
                ("cr_carry_v1", "/api/crypto/carry-overview", TimeSpan.FromMinutes(4), 15),
                ("cr_attr_v1", "/api/crypto/attribution", TimeSpan.FromMinutes(5), 15),
                ("pred_overview_v1", "/api/prediction/overview", TimeSpan.FromMinutes(4), 15),
                ("pred_route_a_v1", "/api/prediction/route-a/status", TimeSpan.FromMinutes(4), 15),
                ("rv_overview_v1", "/api/risk/overview", TimeSpan.FromMinutes(4), 15),
                ("rv_sec_v1", "/api/security/status", TimeSpan.FromMinutes(5), 15),
                ("rv_surv_v1", "/api/survival/discipline", TimeSpan.FromMinutes(5), 15),
                ("rv_pa_v1", "/api/risk/portfolio-analytics", TimeSpan.FromMinutes(4), 20),
                ("rv_rec_v1", "/api/reconcile/status", TimeSpan.FromMinutes(4), 15),
                ("jnl_ledger_v1", "/api/evidence/ledger", TimeSpan.FromMinutes(8), 20),
                ("settings_v1", "/api/settings", TimeSpan.FromMinutes(10), 15),
                ("term_snap_tradfi_NVDA_1h_paper", "/api/terminal/snapshot?market=tradfi&symbol=NVDA&interval=1h&mode=paper&limit=800", TimeSpan.FromMinutes(3), 20),
                ("term_snap_crypto_BTCUSDT_1h_paper", "/api/terminal/snapshot?market=crypto&symbol=BTCUSDT&interval=1h&mode=paper&limit=800", TimeSpan.FromMinutes(3), 20),
                ("mkt_curve_SPY", "/api/terminal/klines?market=tradfi&symbol=SPY&interval=1d&limit=120", TimeSpan.FromMinutes(10), 20),
                ("mkt_curve_QQQ", "/api/terminal/klines?market=tradfi&symbol=QQQ&interval=1d&limit=120", TimeSpan.FromMinutes(10), 20),
                ("mkt_curve_BTCUSDT", "/api/terminal/klines?market=crypto&symbol=BTCUSDT&interval=1d&limit=120", TimeSpan.FromMinutes(10), 20),
                ("mkt_curve_ETHUSDT", "/api/terminal/klines?market=crypto&symbol=ETHUSDT&interval=1d&limit=120", TimeSpan.FromMinutes(10), 20),
                ("opt_chain_SPY_30", "/api/options/chain?symbol=SPY&dte=30", TimeSpan.FromMinutes(15), 20),
                ("rigor_overview_v1", "/api/research/rigor/overview", TimeSpan.FromMinutes(3), 15),
                ("arena_status_v1", "/api/research/arena/status", TimeSpan.FromMinutes(2), 15),
                ("strategies_list_v1", "/api/strategies", TimeSpan.FromMinutes(10), 12),
                ("strategies_custom_v1", "/api/strategies/custom", TimeSpan.FromMinutes(10), 12),
                ("opt_chain_QQQ_30", "/api/options/chain?symbol=QQQ&dte=30", TimeSpan.FromMinutes(15), 20),
                ("opt_chain_NVDA_30", "/api/options/chain?symbol=NVDA&dte=30", TimeSpan.FromMinutes(15), 20),
                ("inst_multipod_blueprint_v2", "/api/research/multi-pod/blueprint?cached=1", TimeSpan.FromMinutes(25), 90),
                ("inst_hypotheses_v2", "/api/research/hypotheses", TimeSpan.FromMinutes(15), 25),
                ("inst_tca_v2", "/api/research/route-b/execution-alpha?notional=10000", TimeSpan.FromMinutes(15), 25),
                ("inst_drift_v2", "/api/research/paper-drift/dual?lookback_days=7", TimeSpan.FromMinutes(10), 25),
                ("inst_altdata_v2", "/api/research/altdata/status", TimeSpan.FromMinutes(10), 25),
                (AiDispatcherKey, "/api/research/dispatcher/status", TimeSpan.FromMinutes(10), 20),
                (AiShadowKey, "/api/research/shadow/status", TimeSpan.FromMinutes(10), 20),
                (AiCandsKey, "/api/research/shadow/live-candidates", TimeSpan.FromMinutes(10), 20),
            ];
            await Task.WhenAll(lightGets.Select(g => RunPacedAsync(() => WarmGetIfStaleAsync(g.Key, g.Path, g.Ttl, g.Timeout, ct))));

            // 2. 低并发错峰预热热门 K 线（间隔 220ms，绝不阻塞交易）
            foreach (var (mkt, sym, iv) in HotKlines)
            {
                if (ct.IsCancellationRequested) return;
                string key = KlineCacheKey(mkt, sym, iv);
                if (DesktopCacheService.TryGet(key, out _, out _, TimeSpan.FromMinutes(4)))
                    continue;
                try
                {
                    var res = await _api.GetAsync(
                        $"/api/terminal/klines?market={Uri.EscapeDataString(mkt)}&symbol={Uri.EscapeDataString(sym)}&interval={Uri.EscapeDataString(iv)}&limit=1000",
                        suppressAuthEvent: true,
                        timeoutSec: 25);
                    if (res.Ok && res.Data.ValueKind == JsonValueKind.Object)
                        DesktopCacheService.Set(key, res.Data);
                }
                catch { }
                await Task.Delay(220, ct);
            }

            // 3. 最后逐项温和预热 6 个重型研究模块（单并发错峰，彻底杜绝抢占 Python GIL 拖慢交易 RTT）
            const string defaultFormula = "clip(ts_ret(close, 12) / (rv_14 + 0.0005), -4.0, 4.0)";
            (string Key, string Path, object Body, int Timeout)[] heavyPosts =
            [
                (ResearchCsKey("tradfi_50", "1d", 3000, "csmom_vol_adj", 8), "/api/research/cross-sectional",
                    new { market = "tradfi_50", interval = "1d", limit = 3000, factor_id = "csmom_vol_adj", forward_horizon = 8, oos_ratio = 0.2 }, 120),
                (ResearchFacKey("tradfi_50", "NVDA", "1d", 3000, defaultFormula, 8), "/api/research/factor/evaluate",
                    new { market = "tradfi_50", symbol = "NVDA", interval = "1d", limit = 3000, formula = defaultFormula }, 120),
                (ResearchSimKey("tradfi_50", "NVDA", "1d", 3000, defaultFormula, 0.85, 0.15, 12.0, "", ""), "/api/research/simulate",
                    new { market = "tradfi_50", symbol = "NVDA", interval = "1d", limit = 3000, formula = defaultFormula, entry_z = 0.85, exit_z = 0.15, max_dd_halt_pct = 12.0 }, 120),
                (ResearchRegKey("tradfi_50", "NVDA", "1d", 3000), "/api/research/regime",
                    new { market = "tradfi_50", symbol = "NVDA", interval = "1d", limit = 3000 }, 90),
                (ResearchFeatKey("tradfi_50", "NVDA", "1d", 3000), "/api/research/features",
                    new { market = "tradfi_50", symbol = "NVDA", interval = "1d", limit = 3000 }, 90),
                ($"{ResearchCtaKey("tradfi_50", "1d", 3000)}|gp_dynamic|bell_response", "/api/research/cta/run",
                    new { market = "tradfi_50", interval = "1d", limit = 3000, rebalance_mode = "gp_dynamic", trend_response_mode = "bell_response" }, 120),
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
            var res = await _api.GetAsync(path, suppressAuthEvent: true, timeoutSec: timeoutSec);
            if (res.Ok && res.Data.ValueKind == JsonValueKind.Object)
                DesktopCacheService.Set(key, res.Data);
        }
        catch { }
    }

    private async Task WarmPostIfStaleAsync(string key, string path, object payload, TimeSpan freshWindow, int timeoutSec, CancellationToken ct)
    {
        if (ct.IsCancellationRequested) return;
        if (DesktopCacheService.TryGet(key, out _, out _, freshWindow)) return;
        try
        {
            var res = await _api.PostAsync(path, payload, suppressAuthEvent: true, timeoutSec: timeoutSec);
            if (res.Ok && res.Data.ValueKind == JsonValueKind.Object)
                DesktopCacheService.Set(key, res.Data);
        }
        catch { }
    }

    public void Dispose()
    {
        try { _cts?.Cancel(); _cts?.Dispose(); } catch { }
    }
}
