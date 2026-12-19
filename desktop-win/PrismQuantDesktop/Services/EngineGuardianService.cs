namespace PrismQuantDesktop.Services;

public enum GuardianPhase
{
    Healthy,
    Checking,
    Recovering,
    CircuitOpen,
    RemoteOffline,
}

public sealed class GuardianConfig
{
    /// <summary>启动桌面端时若检测到看板/引擎未运行，自动静默拉起全栈（看板 + 美股 + 加密引擎）。</summary>
    public bool AutoStartFullStack { get; set; } = true;

    /// <summary>运行期间引擎或看板意外掉线时，桌面端保持完全可用并在后台自动自愈重启。</summary>
    public bool AutoHealOnDrop { get; set; } = true;

    /// <summary>退出桌面端时保留已拉起的全栈量化引擎继续在后台运行，防止中断实盘/模拟盘策略。</summary>
    public bool KeepEngineAliveOnExit { get; set; } = true;
}

public sealed record GuardianStatusSnapshot(
    GuardianPhase Phase,
    bool DashboardOnline,
    bool QuantEngineAlive,
    int AutoHealCount,
    string Headline,
    string Detail);

/// <summary>
/// 桌面优先（Desktop-First）7×24 量化引擎与看板自愈守护器：
/// - 桌面端独立存活为第一优先级：后端引擎或看板崩溃/掉线绝不导致桌面端闪退、卡死或踢出界面
/// - 启动自动双检 + 运行期 4 秒轻量巡检：连续 2 次探活失败即在后台静默重新拉起引擎与看板
/// - 内置 10 分钟最多 5 次自动拉起熔断器（防死循环风暴），并支持一键手动重置拉起
/// - 恢复瞬间自动广播 Recovered 事件，无缝恢复 CSRF、SSE 实时推送与当前视图数据
/// </summary>
public sealed class EngineGuardianService : IDisposable
{
    private const string ConfigFileName = "desktop_guardian.json";
    private const int MaxRestartsInWindow = 5;
    private static readonly TimeSpan BreakerWindow = TimeSpan.FromMinutes(10);

    private static readonly object CfgGate = new();
    private static GuardianConfig? _config;

    public static GuardianConfig Config
    {
        get
        {
            lock (CfgGate)
            {
                _config ??= DesktopPaths.ReadJson<GuardianConfig>(ConfigFileName) ?? new GuardianConfig();
                return _config;
            }
        }
    }

    public static void SaveConfig(GuardianConfig cfg)
    {
        lock (CfgGate)
        {
            _config = cfg;
            DesktopPaths.WriteJsonAtomic(ConfigFileName, cfg, indented: true);
        }
    }

    private readonly BackendHostService _backend;
    private readonly List<DateTime> _recentHealTimes = [];
    private CancellationTokenSource? _cts;
    private Task? _loopTask;
    private int _consecutiveMisses;
    private int _recoveringFlag;
    private int _totalHealSuccess;
    private bool _wasDegraded;

    public GuardianStatusSnapshot LastSnapshot { get; private set; } = new(
        GuardianPhase.Checking, false, false, 0, "桌面守护初始化中…", "");

    public event Action<GuardianStatusSnapshot>? StateChanged;
    public event Action<BackendStatusInfo>? Recovered;

    public EngineGuardianService(BackendHostService backend)
    {
        _backend = backend;
    }

    public void Start()
    {
        if (_cts != null && !_cts.IsCancellationRequested) return;
        Stop();
        var cts = new CancellationTokenSource();
        _cts = cts;
        _loopTask = Task.Run(() => WatchLoopAsync(cts.Token), cts.Token);
    }

    public void Stop()
    {
        var prev = Interlocked.Exchange(ref _cts, null);
        if (prev != null)
        {
            try { prev.Cancel(); } catch { }
            prev.Dispose();
        }
    }

    /// <summary>启动阶段即时双检并拉起：确保桌面端始终第一时间拥有可用的本地引擎与看板。</summary>
    public async Task<BackendStatusInfo> EnsureStartupAsync()
    {
        Publish(new GuardianStatusSnapshot(
            GuardianPhase.Checking, false, false, _totalHealSuccess,
            "正在检测量化引擎与看板状态…", BackendEndpointService.CurrentBaseUrl));

        var st = await _backend.EnsureFullStackReadyAsync(Config.AutoStartFullStack).ConfigureAwait(false);
        var health = await BackendHostService.InspectStackHealthAsync(1500).ConfigureAwait(false);

        if (st.Ready || health.DashboardOnline)
        {
            _consecutiveMisses = 0;
            _wasDegraded = false;
            Publish(new GuardianStatusSnapshot(
                GuardianPhase.Healthy, true, health.QuantEngineAlive, _totalHealSuccess,
                $"引擎与看板运行正常 ({st.LaunchSource})", health.EngineDetail));
        }
        else
        {
            _wasDegraded = true;
            Publish(new GuardianStatusSnapshot(
                BackendEndpointService.IsLocalManaged ? GuardianPhase.Recovering : GuardianPhase.RemoteOffline,
                false, false, _totalHealSuccess,
                "后端引擎暂未就绪 · 桌面端保持独立运行", st.Message));
        }
        return st;
    }

    /// <summary>用户点击守护条「立即拉起」按钮时，清空熔断计数并立即执行一次恢复。</summary>
    public async Task<BackendStatusInfo> TriggerManualHealAsync(bool preferFullStack = true)
    {
        lock (_recentHealTimes) { _recentHealTimes.Clear(); }
        return await RunHealAttemptAsync(preferFullStack, isManual: true, CancellationToken.None).ConfigureAwait(false);
    }

    private async Task WatchLoopAsync(CancellationToken ct)
    {
        while (!ct.IsCancellationRequested)
        {
            try
            {
                await Task.Delay(4000, ct).ConfigureAwait(false);
                if (ct.IsCancellationRequested) break;

                var health = await BackendHostService.InspectStackHealthAsync(2200).ConfigureAwait(false);
                if (health.DashboardOnline)
                {
                    _consecutiveMisses = 0;
                    if (_wasDegraded)
                    {
                        _wasDegraded = false;
                        var okInfo = new BackendStatusInfo
                        {
                            Ready = true,
                            ManagedByDesktop = _backend.HasLiveManagedProcess,
                            BaseUrl = BackendEndpointService.CurrentBaseUrl,
                            LaunchSource = _backend.LastStatus.Ready ? _backend.LastStatus.LaunchSource : "本地引擎在线",
                            Message = "引擎与看板连接已恢复",
                        };
                        Publish(new GuardianStatusSnapshot(
                            GuardianPhase.Healthy, true, health.QuantEngineAlive, _totalHealSuccess,
                            "引擎与看板已恢复在线", health.EngineDetail));
                        Recovered?.Invoke(okInfo);
                    }
                    else
                    {
                        Publish(new GuardianStatusSnapshot(
                            GuardianPhase.Healthy, true, health.QuantEngineAlive, _totalHealSuccess,
                            "桌面守护正常运行", health.EngineDetail));
                    }
                    continue;
                }

                _consecutiveMisses++;
                if (_consecutiveMisses < 2) continue;

                _wasDegraded = true;
                if (!BackendEndpointService.IsLocalManaged)
                {
                    Publish(new GuardianStatusSnapshot(
                        GuardianPhase.RemoteOffline, false, false, _totalHealSuccess,
                        $"远程引擎节点离线 ({BackendEndpointService.CurrentBaseUrl}) · 桌面端保持在线重连中",
                        "请检查远程云端执行器状态或切换本地节点"));
                    continue;
                }

                if (!Config.AutoHealOnDrop)
                {
                    Publish(new GuardianStatusSnapshot(
                        GuardianPhase.CircuitOpen, false, false, _totalHealSuccess,
                        "检测到本地看板/引擎离线（已关闭自动自愈）",
                        "点击右侧「立即拉起」手动恢复，桌面端数据不受影响"));
                    continue;
                }

                await RunHealAttemptAsync(Config.AutoStartFullStack, isManual: false, ct).ConfigureAwait(false);
            }
            catch (OperationCanceledException)
            {
                break;
            }
            catch
            {
                // 守护协程绝不向上抛异常影响桌面端主进程
            }
        }
    }

    private async Task<BackendStatusInfo> RunHealAttemptAsync(bool preferFullStack, bool isManual, CancellationToken ct)
    {
        if (Interlocked.CompareExchange(ref _recoveringFlag, 1, 0) != 0)
            return _backend.LastStatus;

        try
        {
            int attemptNum;
            lock (_recentHealTimes)
            {
                var cutoff = DateTime.UtcNow - BreakerWindow;
                _recentHealTimes.RemoveAll(t => t < cutoff);
                if (!isManual && _recentHealTimes.Count >= MaxRestartsInWindow)
                {
                    Publish(new GuardianStatusSnapshot(
                        GuardianPhase.CircuitOpen, false, false, _totalHealSuccess,
                        $"引擎 10 分钟内连续异常退出 {MaxRestartsInWindow} 次 · 已触发防风暴熔断",
                        "桌面端继续安全驻留，请点击「查看日志」排查后点击「立即拉起」"));
                    return new BackendStatusInfo { Ready = false, Message = "自动自愈已熔断，请查看日志后手动拉起" };
                }
                _recentHealTimes.Add(DateTime.UtcNow);
                attemptNum = _recentHealTimes.Count;
            }

            Publish(new GuardianStatusSnapshot(
                GuardianPhase.Recovering, false, false, _totalHealSuccess,
                $"检测到引擎/看板掉线 · 桌面守护正在后台自动拉起（第 {attemptNum} 次）…",
                "桌面端优先独立运行，历史缓存与当前页面保持可用"));

            var st = await _backend.EnsureFullStackReadyAsync(preferFullStack).ConfigureAwait(false);
            if (st.Ready)
            {
                _consecutiveMisses = 0;
                _wasDegraded = false;
                _totalHealSuccess++;
                var health = await BackendHostService.InspectStackHealthAsync(1500).ConfigureAwait(false);
                Publish(new GuardianStatusSnapshot(
                    GuardianPhase.Healthy, true, health.QuantEngineAlive, _totalHealSuccess,
                    $"已自动恢复本地引擎与看板（累计自愈 {_totalHealSuccess} 次）",
                    st.Message));
                Recovered?.Invoke(st);
            }
            else
            {
                Publish(new GuardianStatusSnapshot(
                    GuardianPhase.Recovering, false, false, _totalHealSuccess,
                    $"后台拉起未就绪（第 {attemptNum} 次）· 将继续守护重试",
                    st.Message));
            }
            return st;
        }
        finally
        {
            Interlocked.Exchange(ref _recoveringFlag, 0);
        }
    }

    private void Publish(GuardianStatusSnapshot snap)
    {
        LastSnapshot = snap;
        StateChanged?.Invoke(snap);
    }

    public void Dispose() => Stop();
}
