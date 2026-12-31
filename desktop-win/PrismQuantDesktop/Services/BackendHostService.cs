using System.Diagnostics;
using System.IO;
using System.Net.Http;
using System.Net.Sockets;
using System.Text;
using System.Text.Json;

namespace PrismQuantDesktop.Services;

public sealed class BackendStatusInfo
{
    public bool Ready { get; init; }
    public bool ManagedByDesktop { get; init; }
    public bool FullStackEngineStarted { get; init; }
    public string BaseUrl { get; init; } = BackendEndpointService.CurrentBaseUrl;
    public string LaunchSource { get; init; } = "未知";
    public string Message { get; init; } = string.Empty;
}

public sealed record StackHealthSnapshot(
    bool DashboardOnline,
    bool QuantEngineAlive,
    string EngineDetail,
    DateTime CheckedAtLocal);

/// <summary>
/// 桌面优先（Desktop-First）量化引擎与看板生命周期管理器：
/// - 启动及运行期支持双检：看板 HTTP (/api/auth/status) + 量化引擎活跃状态 (status/autopilot)
/// - 离线时优先静默拉起全栈守护（-m quant_system up --port {port} --all-markets --no-open），
///   若全栈拉起超时或退出则自动降级兜底仅拉起看板（-m quant_system dashboard），确保桌面端永不被拖垮
/// - SemaphoreSlim 并发互斥 + Loopback 直连绕过代理 + Connection: close 杜绝假离线
/// - 支持退出桌面端时保留后台运行中的量化引擎（防止误关桌面端中断交易）
/// </summary>
public sealed class BackendHostService : IDisposable
{
    private static readonly HttpClient ProbeHttp = new(new SocketsHttpHandler
    {
        UseProxy = false,
        AllowAutoRedirect = false,
        PooledConnectionLifetime = TimeSpan.FromSeconds(15),
        PooledConnectionIdleTimeout = TimeSpan.FromSeconds(5),
    })
    {
        Timeout = Timeout.InfiniteTimeSpan,
    };

    // 全进程唯一 spawn 闸门：任何 BackendHostService 实例同一时刻只允许一个线程执行「复核 → 拉起 Python 看板」。
    private static readonly SemaphoreSlim SpawnGate = new(1, 1);

    // ---- Rust 热路径引擎（prismquant-engine.exe，默认 127.0.0.1:8771）托管状态 ----
    private const int RustEnginePort = 8771;
    private static readonly SemaphoreSlim RustGate = new(1, 1);
    private static readonly object RustLock = new();
    private static Process? _rustProcess; // 仅当本桌面亲自拉起时非空；复用外部进程时恒为 null（退出时绝不误杀）

    private Process? _managedProcess;
    private bool _managedIsFullStack;
    private readonly object _lock = new();
    private readonly SemaphoreSlim _ensureGate = new(1, 1);

    public BackendStatusInfo LastStatus { get; private set; } = new();
    public bool HasLiveManagedProcess
    {
        get { lock (_lock) return _managedProcess is { HasExited: false }; }
    }

    // 本机没有监听者时，跳过连接超时。查不到端口表时仍按原流程探测。
    internal static bool NoLocalListener(string address)
    {
        if (!OperatingSystem.IsWindows() || !Uri.TryCreate(address, UriKind.Absolute, out var uri)
            || !BackendEndpointService.IsLoopbackHost(uri.Host)) return false;
        try
        {
            var network = System.Net.NetworkInformation.IPGlobalProperties.GetIPGlobalProperties();
            return !network.GetActiveTcpListeners().Any(endpoint => endpoint.Port == uri.Port);
        }
        catch (System.Net.NetworkInformation.NetworkInformationException) { return false; }
    }

    public static async Task<bool> ProbeHealthAsync(int timeoutMs = 2500, string? baseUrlOverride = null)
    {
        string baseUrl = BackendEndpointService.NormalizeUrl(baseUrlOverride ?? BackendEndpointService.CurrentBaseUrl);
        if (NoLocalListener(baseUrl)) return false;
        int boundedMs = Math.Clamp(timeoutMs, 350, 15000);
        try
        {
            using var cts = new CancellationTokenSource(boundedMs);
            using var req = new HttpRequestMessage(HttpMethod.Get, $"{baseUrl}/api/auth/status");
            req.Headers.Add("Accept", "application/json");
            req.Headers.ConnectionClose = true;
            using var resp = await ProbeHttp.SendAsync(req, HttpCompletionOption.ResponseContentRead, cts.Token).ConfigureAwait(false);
            if ((int)resp.StatusCode != 200) return false;
            string body = await resp.Content.ReadAsStringAsync(cts.Token).ConfigureAwait(false);
            return IsPrismAuthStatusJson(body);
        }
        catch
        {
            if (Uri.TryCreate(baseUrl, UriKind.Absolute, out var uri) && BackendEndpointService.IsLoopbackHost(uri.Host))
                return await ProbeLoopbackTcpFallbackAsync(uri.Host, uri.Port, Math.Min(boundedMs, 1500)).ConfigureAwait(false);
            return false;
        }
    }

    /// <summary>
    /// 优先级 1：解析桌面一体机自带的嵌入式 Python 量化引擎（{BaseDir}\engine\python.exe）。
    /// 命中时将运行数据隔离写入用户可写的 %LocalAppData%\PrismQuant\runtime（便携模式下为 user_data\runtime），
    /// 彻底脱离外部 Python 或仓库源码路径依赖。
    /// </summary>
    private static bool TryResolveBundledEngine(out string pythonExe, out string runtimeRoot)
    {
        pythonExe = Path.Combine(AppContext.BaseDirectory, "engine", "python.exe");
        runtimeRoot = Path.Combine(DesktopPaths.DataRoot, "runtime");
        if (!File.Exists(pythonExe))
        {
            pythonExe = string.Empty;
            runtimeRoot = string.Empty;
            return false;
        }
        try { Directory.CreateDirectory(runtimeRoot); } catch { }
        return true;
    }

    /// <summary>
    /// 检测本地量化引擎进程/心跳是否存活（不依赖重型 WMI，毫秒级完成）：
    /// 同时检查看板 HTTP 在线状态 + 本机 runtime 状态文件心跳/Python 引擎进程。
    /// </summary>
    public static async Task<StackHealthSnapshot> InspectStackHealthAsync(int timeoutMs = 1800)
    {
        bool dashUp = await ProbeHealthAsync(timeoutMs).ConfigureAwait(false);
        bool engineAlive = false;
        string detail = dashUp ? "看板在线" : "看板离线";

        if (!BackendEndpointService.IsLocalManaged)
        {
            return new StackHealthSnapshot(dashUp, dashUp, dashUp ? "远程节点在线" : "远程节点离线", DateTime.Now);
        }

        try
        {
            var statusCandidates = new List<string>();
            if (TryResolveBundledEngine(out _, out string bundledRuntimeRoot))
            {
                statusCandidates.Add(Path.Combine(bundledRuntimeRoot, "quant_system", "status.json"));
                statusCandidates.Add(Path.Combine(bundledRuntimeRoot, "quant_system", "paper", "status.json"));
                statusCandidates.Add(Path.Combine(bundledRuntimeRoot, "quant_system", "crypto_alpha_x_state.json"));
            }
            string? repoRoot = FindRepoRoot();
            if (!string.IsNullOrEmpty(repoRoot))
            {
                statusCandidates.Add(Path.Combine(repoRoot, ".runtime", "quant_system", "status.json"));
                statusCandidates.Add(Path.Combine(repoRoot, ".runtime", "quant_system", "paper", "status.json"));
                statusCandidates.Add(Path.Combine(repoRoot, ".runtime", "quant_system", "crypto_alpha_x_state.json"));
            }
            DateTime newestUtc = DateTime.MinValue;
            foreach (string f in statusCandidates)
            {
                if (File.Exists(f))
                {
                    DateTime mt = File.GetLastWriteTimeUtc(f);
                    if (mt > newestUtc) newestUtc = mt;
                }
            }
            if (newestUtc > DateTime.MinValue && (DateTime.UtcNow - newestUtc).TotalMinutes <= 5)
            {
                engineAlive = true;
                detail = $"看板{(dashUp ? "在线" : "离线")} · 引擎心跳正常 ({newestUtc.ToLocalTime():HH:mm:ss})";
            }
            if (!engineAlive)
            {
                int pyCount = Process.GetProcessesByName("python").Length + Process.GetProcessesByName("pythonw").Length;
                if (dashUp && pyCount >= 2)
                {
                    engineAlive = true;
                    detail = $"看板在线 · 检测到 {pyCount} 个本地引擎进程";
                }
                else if (dashUp)
                {
                    detail = "看板在线 · 未检测到独立策略引擎进程";
                }
            }
        }
        catch { }

        return new StackHealthSnapshot(dashUp, engineAlive, detail, DateTime.Now);
    }

    /// <summary>仅当响应体为 server.py /api/auth/status 真实结构（auth.py status: ok=true + enabled + authenticated 布尔键）时判定为 PrismQuant 引擎就绪。</summary>
    private static bool IsPrismAuthStatusJson(string body)
    {
        if (string.IsNullOrWhiteSpace(body)) return false;
        try
        {
            using var doc = JsonDocument.Parse(body);
            var root = doc.RootElement;
            return root.ValueKind == JsonValueKind.Object
                && root.TryGetProperty("ok", out var ok) && ok.ValueKind == JsonValueKind.True
                && root.TryGetProperty("enabled", out var en) && en.ValueKind is JsonValueKind.True or JsonValueKind.False
                && root.TryGetProperty("authenticated", out var au) && au.ValueKind is JsonValueKind.True or JsonValueKind.False;
        }
        catch (JsonException)
        {
            return false;
        }
    }

    private static async Task<bool> ProbeLoopbackTcpFallbackAsync(string host, int port, int timeoutMs)
    {
        try
        {
            using var tcp = new TcpClient();
            using var cts = new CancellationTokenSource(timeoutMs);
            await tcp.ConnectAsync(host, port, cts.Token).ConfigureAwait(false);
            using var stream = tcp.GetStream();
            var reqBytes = Encoding.ASCII.GetBytes(
                $"GET /api/auth/status HTTP/1.1\r\nHost: {host}:{port}\r\nConnection: close\r\n\r\n");
            await stream.WriteAsync(reqBytes, cts.Token).ConfigureAwait(false);
            using var ms = new MemoryStream();
            var buf = new byte[4096];
            int n;
            while (ms.Length < 65536 && (n = await stream.ReadAsync(buf, cts.Token).ConfigureAwait(false)) > 0)
            {
                ms.Write(buf, 0, n);
                string raw = Encoding.UTF8.GetString(ms.ToArray());
                if (raw.Length >= 12
                    && !raw.StartsWith("HTTP/1.1 200", StringComparison.OrdinalIgnoreCase)
                    && !raw.StartsWith("HTTP/1.0 200", StringComparison.OrdinalIgnoreCase))
                    return false;
                int sep = raw.IndexOf("\r\n\r\n", StringComparison.Ordinal);
                if (sep >= 0 && IsPrismAuthStatusJson(raw[(sep + 4)..])) return true;
            }
            return false;
        }
        catch
        {
            return false;
        }
    }

    public Task<BackendStatusInfo> EnsureReadyAsync()
        => EnsureFullStackReadyAsync(preferFullStack: EngineGuardianService.Config.AutoStartFullStack);

    public async Task<BackendStatusInfo> EnsureFullStackReadyAsync(bool preferFullStack = true)
    {
        await _ensureGate.WaitAsync().ConfigureAwait(false);
        try
        {
            return await EnsureReadyLockedAsync(preferFullStack).ConfigureAwait(false);
        }
        finally
        {
            _ensureGate.Release();
        }
    }

    private async Task<BackendStatusInfo> EnsureReadyLockedAsync(bool preferFullStack)
    {
        var status = await EnsureReadyCoreAsync(preferFullStack).ConfigureAwait(false);
        // 看板就绪后以 fire-and-forget 方式静默托管 Rust 热路径引擎（找不到二进制则完全无感）。
        if (status.Ready && BackendEndpointService.IsLocalManaged)
            TryStartRustEngine();
        return status;
    }

    private async Task<BackendStatusInfo> EnsureReadyCoreAsync(bool preferFullStack)
    {
        string baseUrl = BackendEndpointService.CurrentBaseUrl;
        bool isLocalManaged = BackendEndpointService.IsLocalManaged;

        if (await ProbeHealthAsync(1200, baseUrl).ConfigureAwait(false))
        {
            bool managed;
            bool fullStack;
            lock (_lock)
            {
                managed = _managedProcess is { HasExited: false };
                fullStack = _managedIsFullStack;
            }
            LastStatus = new BackendStatusInfo
            {
                Ready = true,
                ManagedByDesktop = managed,
                FullStackEngineStarted = fullStack,
                BaseUrl = baseUrl,
                LaunchSource = !isLocalManaged ? "远程节点在线" : (managed ? (fullStack ? "桌面守护全栈" : "本地看板托管") : "本地引擎在线"),
                Message = !isLocalManaged
                    ? $"已连接远程 PrismQuant 节点 ({baseUrl})"
                    : (managed ? "本地托管引擎运行正常" : $"已连接本地 PrismQuant 引擎 ({baseUrl})"),
            };
            return LastStatus;
        }

        if (!isLocalManaged)
        {
            LastStatus = new BackendStatusInfo
            {
                Ready = false,
                ManagedByDesktop = false,
                BaseUrl = baseUrl,
                LaunchSource = "远程节点离线",
                Message = $"无法连接远程量化引擎 {baseUrl}，请检查网络、防火墙或云端执行器状态",
            };
            return LastStatus;
        }

        string? exe;
        string? workDir;
        string? runtimeOverride = null;
        string? secretsOverride = null;
        string pyLabel;
        if (TryResolveBundledEngine(out string bundledPy, out string bundledRuntimeRoot))
        {
            exe = bundledPy;
            workDir = DesktopPaths.DataRoot;
            runtimeOverride = bundledRuntimeRoot;
            // 便携模式下同时隔离凭据与金库目录，避免读写宿主机 %LocalAppData%\AIQuant；
            // 常规安装模式保持不覆写 PRISMQUANT_SECRETS_DIR，无缝沿用既有用户金库与嘉信授权。
            if (DesktopPaths.IsPortableMode)
            {
                secretsOverride = Path.Combine(DesktopPaths.DataRoot, "secrets");
                try { Directory.CreateDirectory(secretsOverride); } catch { }
            }
            pyLabel = "内置一体机引擎";
        }
        else
        {
            workDir = FindRepoRoot();
            exe = ResolvePythonExe(workDir, out pyLabel);
        }
        if (string.IsNullOrEmpty(exe))
        {
            LastStatus = new BackendStatusInfo
            {
                Ready = false,
                ManagedByDesktop = false,
                BaseUrl = baseUrl,
                LaunchSource = "未找到 Python/pquant",
                Message = "未检测到内置引擎或本地 pquant / Python 虚拟环境，请先安装一体机版本或启动 pquant up",
            };
            return LastStatus;
        }

        int port = BackendEndpointService.Port is > 0 and < 65536 ? BackendEndpointService.Port : 8770;
        string host = string.IsNullOrWhiteSpace(BackendEndpointService.Host) ? "127.0.0.1" : BackendEndpointService.Host;

        // 优先尝试拉起全栈守护（看板 + 美股 + 加密双市场引擎），若失败则自动降级仅拉起看板确保桌面端可用
        var attempts = new List<(string Args, bool IsFullStack, string Tag)>();
        if (preferFullStack && BackendEndpointService.IsLoopbackHost(host))
            attempts.Add(($"-m quant_system up --port {port} --all-markets --no-open", true, $"全栈守护 ({pyLabel})"));
        attempts.Add(($"-m quant_system dashboard --host {host} --port {port}", false, $"看板服务 ({pyLabel})"));

        string lastErr = "";
        await SpawnGate.WaitAsync().ConfigureAwait(false);
        try
        {
        // 进入全进程唯一 spawn 闸门后再复核一次：health 已就绪则直接复用；端口被占用但 health 未就绪则等待而非重复拉起。
        var adoptedBeforeSpawn = await TryAdoptRunningBackendAsync(baseUrl, host, port).ConfigureAwait(false);
        if (adoptedBeforeSpawn != null) return adoptedBeforeSpawn;

        int attemptNo = 0;
        foreach (var (args, isFullStack, tag) in attempts)
        {
            try
            {
                if (attemptNo++ > 0)
                {
                    // 看板就绪超时不等于模拟盘已停止。保留后台时仅解除托管句柄，再复核端口。
                    lock (_lock) { StopManagedInternal(forceKill: false); }
                    await Task.Delay(400).ConfigureAwait(false);
                    var adoptedBeforeDegrade = await TryAdoptRunningBackendAsync(baseUrl, host, port).ConfigureAwait(false);
                    if (adoptedBeforeDegrade != null) return adoptedBeforeDegrade;
                }
                DesktopPaths.AppendRotatingLog("backend_managed.log", $"[GUARD {DateTime.Now:yyyy-MM-dd HH:mm:ss}] Launching: {exe} {args}\n");
                var proc = SpawnSilentProcess(exe, args, workDir, runtimeOverride, secretsOverride,
                    keepAlive: EngineGuardianService.Config.KeepEngineAliveOnExit);

                lock (_lock)
                {
                    StopManagedInternal(forceKill: false);
                    _managedProcess = proc;
                    _managedIsFullStack = isFullStack;
                }

                int maxSteps = isFullStack ? 45 : 40;
                for (int i = 0; i < maxSteps; i++)
                {
                    await Task.Delay(300).ConfigureAwait(false);
                    if (await ProbeHealthAsync(1500, baseUrl).ConfigureAwait(false))
                    {
                        bool stillManaged = proc is { HasExited: false };
                        LastStatus = new BackendStatusInfo
                        {
                            Ready = true,
                            ManagedByDesktop = stillManaged,
                            FullStackEngineStarted = isFullStack,
                            BaseUrl = baseUrl,
                            LaunchSource = stillManaged ? (isFullStack ? "桌面守护全栈" : "本地看板托管") : "本地引擎在线",
                            Message = stillManaged ? $"已自动拉起 {tag}" : $"已连接本地量化引擎 ({baseUrl})",
                        };
                        return LastStatus;
                    }
                    if (proc is { HasExited: true })
                    {
                        if (await ProbeHealthAsync(1500, baseUrl).ConfigureAwait(false))
                        {
                            LastStatus = new BackendStatusInfo
                            {
                                Ready = true,
                                ManagedByDesktop = false,
                                FullStackEngineStarted = isFullStack,
                                BaseUrl = baseUrl,
                                LaunchSource = "本地引擎在线",
                                Message = $"已复用外部运行中的本地引擎 ({baseUrl})",
                            };
                            return LastStatus;
                        }
                        lastErr = $"{tag} 启动进程提前退出 (code={proc.ExitCode})";
                        break;
                    }
                }
            }
            catch (Exception ex)
            {
                lastErr = $"{tag} 启动异常：{ex.Message}";
            }
        }
        }
        finally
        {
            SpawnGate.Release();
        }

        LastStatus = new BackendStatusInfo
        {
            Ready = false,
            ManagedByDesktop = false,
            BaseUrl = baseUrl,
            LaunchSource = pyLabel,
            Message = string.IsNullOrWhiteSpace(lastErr)
                ? $"等待 {baseUrl} 响应超时，请查看 backend_managed.log"
                : lastErr,
        };
        return LastStatus;
    }

    /// <summary>
    /// 防重拉复核：health 已就绪 → 直接复用；端口已被占用但 health 未就绪 → 轮询 health 最多约 6s（不再 spawn）；
    /// 返回 null 表示端口空闲、可以安全 spawn。
    /// </summary>
    private async Task<BackendStatusInfo?> TryAdoptRunningBackendAsync(string baseUrl, string host, int port)
    {
        if (await ProbeHealthAsync(1200, baseUrl).ConfigureAwait(false))
            return MarkAdopted(baseUrl, "已复用本地运行中的量化引擎");

        if (!await IsTcpPortOccupiedAsync(host, port).ConfigureAwait(false))
            return null;

        DesktopPaths.AppendRotatingLog("backend_managed.log", $"[GUARD {DateTime.Now:yyyy-MM-dd HH:mm:ss}] 端口 {port} 已被占用但 health 未就绪，等待而不重复拉起\n");
        for (int i = 0; i < 20; i++)
        {
            await Task.Delay(300).ConfigureAwait(false);
            if (await ProbeHealthAsync(1000, baseUrl).ConfigureAwait(false))
                return MarkAdopted(baseUrl, "端口已被已有引擎占用，已等待其就绪并复用");
        }

        LastStatus = new BackendStatusInfo
        {
            Ready = false,
            ManagedByDesktop = false,
            BaseUrl = baseUrl,
            LaunchSource = "端口被占用",
            Message = $"端口 {port} 已被其他进程占用且看板未响应（已等待约 6 秒），为避免重复拉起已放弃启动，请检查是否有残留进程",
        };
        return LastStatus;
    }

    private BackendStatusInfo MarkAdopted(string baseUrl, string message)
    {
        bool managed;
        bool fullStack;
        lock (_lock)
        {
            managed = _managedProcess is { HasExited: false };
            fullStack = _managedIsFullStack;
        }
        LastStatus = new BackendStatusInfo
        {
            Ready = true,
            ManagedByDesktop = managed,
            FullStackEngineStarted = fullStack,
            BaseUrl = baseUrl,
            LaunchSource = managed ? (fullStack ? "桌面守护全栈" : "本地看板托管") : "本地引擎在线",
            Message = $"{message} ({baseUrl})",
        };
        return LastStatus;
    }

    private static async Task<bool> IsTcpPortOccupiedAsync(string host, int port, int timeoutMs = 500)
    {
        string h = string.IsNullOrWhiteSpace(host) || host is "0.0.0.0" or "::" ? "127.0.0.1" : host;
        try
        {
            using var tcp = new TcpClient();
            using var cts = new CancellationTokenSource(timeoutMs);
            await tcp.ConnectAsync(h, port, cts.Token).ConfigureAwait(false);
            return true;
        }
        catch
        {
            return false;
        }
    }

    // =====================================================================
    // Rust 热路径引擎托管（prismquant-engine.exe --port 8771）
    // =====================================================================

    /// <summary>fire-and-forget：静默尝试托管 Rust 引擎；找不到二进制 / 已在线 / 任何异常均无感返回。</summary>
    public static void TryStartRustEngine()
    {
        _ = Task.Run(TryStartRustEngineAsync);
    }

    public static async Task TryStartRustEngineAsync()
    {
        bool gated = false;
        try
        {
            await RustGate.WaitAsync().ConfigureAwait(false);
            gated = true;

            lock (RustLock)
            {
                if (_rustProcess is { HasExited: false }) return;
            }
            // 已在线（含外部拉起的实例）→ 直接复用，不重复拉起也不接管生命周期。
            if (await ProbeRustHealthAsync(600).ConfigureAwait(false))
            {
                PrismApiClient.InvalidateRustProbe();
                return;
            }

            string? exe = ResolveRustEngineExe();
            if (string.IsNullOrEmpty(exe)) return;

            // 保留设置可在运行中修改，行情引擎始终独立于桌面的输出管道。
            var psi = new ProcessStartInfo
            {
                FileName = exe,
                Arguments = $"--port {RustEnginePort}",
                WorkingDirectory = Path.GetDirectoryName(exe) ?? AppContext.BaseDirectory,
                UseShellExecute = false,
                CreateNoWindow = true,
            };
            psi.Environment["PRISMQUANT_RS_WARM_SPOT"] = "1";
            var proc = Process.Start(psi);
            if (proc == null) return;
            lock (RustLock) { _rustProcess = proc; }

            // 等待 health 上线后让 API 客户端立即重新探测（避免沿用「离线 15s」缓存）。
            int delay = 15;
            for (int i = 0; i < 23; i++)
            {
                await Task.Delay(delay).ConfigureAwait(false);
                delay = Math.Min(delay * 2, 150);
                if (proc.HasExited) break;
                if (await ProbeRustHealthAsync(500).ConfigureAwait(false)) break;
            }
            PrismApiClient.InvalidateRustProbe();
        }
        catch
        {
            // 静默：Rust 引擎只是加速通道，任何失败都不得打扰用户。
        }
        finally
        {
            if (gated) RustGate.Release();
        }
    }

    private static async Task<bool> ProbeRustHealthAsync(int timeoutMs)
    {
        if (NoLocalListener($"http://127.0.0.1:{RustEnginePort}")) return false;
        try
        {
            using var cts = new CancellationTokenSource(timeoutMs);
            using var req = new HttpRequestMessage(HttpMethod.Get, $"http://127.0.0.1:{RustEnginePort}/rs/health");
            req.Headers.ConnectionClose = true;
            using var resp = await ProbeHttp.SendAsync(req, HttpCompletionOption.ResponseContentRead, cts.Token).ConfigureAwait(false);
            return resp.IsSuccessStatusCode;
        }
        catch
        {
            return false;
        }
    }

    private static string? ResolveRustEngineExe()
    {
        try
        {
            string baseDir = AppContext.BaseDirectory;
            string p1 = Path.Combine(baseDir, "prismquant-engine.exe");
            if (File.Exists(p1)) return p1;
            string p2 = Path.Combine(baseDir, "engine", "prismquant-engine.exe");
            if (File.Exists(p2)) return p2;
            string? repo = FindRepoRoot();
            if (!string.IsNullOrEmpty(repo))
            {
                string p3 = Path.Combine(repo, "rust", "prismquant-engine", "target", "release", "prismquant-engine.exe");
                if (File.Exists(p3)) return p3;
            }
        }
        catch { }
        return null;
    }

    /// <summary>仅当 Rust 进程由本桌面拉起时才会终止；复用的外部进程 _rustProcess 恒为 null，不受影响。</summary>
    private static void StopRustInternal(bool forceKill)
    {
        Process? p;
        lock (RustLock)
        {
            p = _rustProcess;
            _rustProcess = null;
        }
        if (p == null) return;
        try
        {
            if (!p.HasExited)
            {
                if (!forceKill && EngineGuardianService.Config.KeepEngineAliveOnExit)
                {
                    p.Dispose();
                    return;
                }
                p.Kill(entireProcessTree: true);
            }
            p.Dispose();
        }
        catch { }
    }

    private static Process? SpawnSilentProcess(
        string exe,
        string args,
        string? workDir,
        string? runtimeDirOverride = null,
        string? secretsDirOverride = null,
        bool keepAlive = false)
    {
        var psi = new ProcessStartInfo
        {
            FileName = exe,
            Arguments = args,
            WorkingDirectory = workDir ?? Environment.CurrentDirectory,
            UseShellExecute = false,
            CreateNoWindow = true,
            // 常驻监督器有自己的日志，不能依赖随桌面退出而关闭的匿名管道。
            RedirectStandardOutput = !keepAlive,
            RedirectStandardError = !keepAlive,
        };
        psi.Environment["PYTHONUTF8"] = "1";
        psi.Environment["PYTHONIOENCODING"] = "utf-8";
        psi.Environment["PYTHONUNBUFFERED"] = "1";
        if (!string.IsNullOrWhiteSpace(runtimeDirOverride))
        {
            psi.Environment["PRISMQUANT_RUNTIME_DIR"] = runtimeDirOverride;
        }
        if (!string.IsNullOrWhiteSpace(secretsDirOverride))
        {
            psi.Environment["PRISMQUANT_SECRETS_DIR"] = secretsDirOverride;
        }

        var proc = Process.Start(psi);
        if (proc != null && !keepAlive)
        {
            _ = Task.Run(async () =>
            {
                try
                {
                    while (!proc.HasExited)
                    {
                        string? line = await proc.StandardError.ReadLineAsync().ConfigureAwait(false);
                        if (line == null) break;
                        DesktopPaths.AppendRotatingLog("backend_managed.log", $"[ERR {DateTime.Now:yyyy-MM-dd HH:mm:ss}] {line}\n");
                    }
                }
                catch { }
            });
            _ = Task.Run(async () =>
            {
                try
                {
                    while (!proc.HasExited)
                    {
                        string? line = await proc.StandardOutput.ReadLineAsync().ConfigureAwait(false);
                        if (line == null) break;
                        DesktopPaths.AppendRotatingLog("backend_managed.log", $"[OUT {DateTime.Now:yyyy-MM-dd HH:mm:ss}] {line}\n");
                    }
                }
                catch { }
            });
        }
        return proc;
    }

    public async Task<BackendStatusInfo> RestartManagedAsync(bool preferFullStack = true)
    {
        lock (_lock) { StopManagedInternal(forceKill: true); }
        await Task.Delay(450).ConfigureAwait(false);
        return await EnsureFullStackReadyAsync(preferFullStack).ConfigureAwait(false);
    }

    public static string ReadRecentManagedLog(int maxLines = 120)
    {
        try
        {
            string logPath = Path.Combine(DesktopPaths.LogsDir, "backend_managed.log");
            if (!File.Exists(logPath)) return "暂无本地守护日志 (backend_managed.log)。";
            var lines = File.ReadAllLines(logPath);
            return string.Join(Environment.NewLine, lines.TakeLast(Math.Clamp(maxLines, 20, 400)));
        }
        catch (Exception ex)
        {
            return $"读取守护日志失败：{ex.Message}";
        }
    }

    private static string? FindRepoRoot()
    {
        var dirs = new List<string>();
        string? envRoot = Environment.GetEnvironmentVariable("PRISMQUANT_REPO_ROOT");
        if (!string.IsNullOrWhiteSpace(envRoot)) dirs.Add(envRoot.Trim());

        try
        {
            string? savedRoot = DesktopPaths.TryReadConfigText("repo_root.txt")?.Trim();
            if (!string.IsNullOrWhiteSpace(savedRoot)) dirs.Add(savedRoot);
        }
        catch { }

        var cur = AppContext.BaseDirectory;
        for (int i = 0; i < 8 && !string.IsNullOrEmpty(cur); i++)
        {
            dirs.Add(cur);
            cur = Directory.GetParent(cur)?.FullName ?? string.Empty;
        }

        cur = Environment.CurrentDirectory;
        for (int i = 0; i < 6 && !string.IsNullOrEmpty(cur); i++)
        {
            dirs.Add(cur);
            cur = Directory.GetParent(cur)?.FullName ?? string.Empty;
        }

        foreach (var d in dirs.Distinct(StringComparer.OrdinalIgnoreCase))
        {
            if (File.Exists(Path.Combine(d, "pyproject.toml")) && Directory.Exists(Path.Combine(d, "quant_system")))
            {
                try { DesktopPaths.WriteTextAtomic(Path.Combine(DesktopPaths.ConfigDir, "repo_root.txt"), d); } catch { }
                return d;
            }
        }
        return null;
    }

    private static string? ResolvePythonExe(string? repoRoot, out string label)
    {
        if (!string.IsNullOrEmpty(repoRoot))
        {
            var venvPy = Path.Combine(repoRoot, ".venv", "Scripts", "python.exe");
            if (File.Exists(venvPy))
            {
                label = ".venv python";
                return venvPy;
            }
        }
        label = "系统 python";
        return "python";
    }

    private void StopManagedInternal(bool forceKill)
    {
        try
        {
            if (_managedProcess is { HasExited: false })
            {
                // 看板也可能托管预测模拟任务，保留后台时只释放桌面的进程句柄。
                if (!forceKill && EngineGuardianService.Config.KeepEngineAliveOnExit)
                {
                    _managedProcess.Dispose();
                    _managedProcess = null;
                    _managedIsFullStack = false;
                    return;
                }
                try
                {
                    if (_managedProcess.CloseMainWindow())
                        _managedProcess.WaitForExit(1200);
                }
                catch { }
                if (!_managedProcess.HasExited)
                    _managedProcess.Kill(entireProcessTree: true);
                _managedProcess.Dispose();
            }
        }
        catch { }
        _managedProcess = null;
        _managedIsFullStack = false;
    }

    public void Dispose()
    {
        lock (_lock) { StopManagedInternal(forceKill: false); }
        StopRustInternal(forceKill: false);
        _ensureGate.Dispose();
    }
}
