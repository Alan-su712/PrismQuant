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

    private Process? _managedProcess;
    private bool _managedIsFullStack;
    private readonly object _lock = new();
    private readonly SemaphoreSlim _ensureGate = new(1, 1);

    public BackendStatusInfo LastStatus { get; private set; } = new();
    public bool HasLiveManagedProcess
    {
        get { lock (_lock) return _managedProcess is { HasExited: false }; }
    }

    public static async Task<bool> ProbeHealthAsync(int timeoutMs = 2500, string? baseUrlOverride = null)
    {
        string baseUrl = BackendEndpointService.NormalizeUrl(baseUrlOverride ?? BackendEndpointService.CurrentBaseUrl);
        int boundedMs = Math.Clamp(timeoutMs, 350, 15000);
        try
        {
            using var cts = new CancellationTokenSource(boundedMs);
            using var req = new HttpRequestMessage(HttpMethod.Get, $"{baseUrl}/api/auth/status");
            req.Headers.Add("Accept", "application/json");
            req.Headers.ConnectionClose = true;
            using var resp = await ProbeHttp.SendAsync(req, HttpCompletionOption.ResponseContentRead, cts.Token).ConfigureAwait(false);
            int code = (int)resp.StatusCode;
            if (code is not (200 or 401)) return false;
            string body = await resp.Content.ReadAsStringAsync(cts.Token).ConfigureAwait(false);
            if (string.IsNullOrWhiteSpace(body)) return false;
            using var doc = JsonDocument.Parse(body);
            if (doc.RootElement.ValueKind != JsonValueKind.Object) return false;
            return doc.RootElement.TryGetProperty("enabled", out _)
                || doc.RootElement.TryGetProperty("authenticated", out _)
                || doc.RootElement.TryGetProperty("ok", out _);
        }
        catch
        {
            if (Uri.TryCreate(baseUrl, UriKind.Absolute, out var uri) && BackendEndpointService.IsLoopbackHost(uri.Host))
                return await ProbeLoopbackTcpFallbackAsync(uri.Host, uri.Port, Math.Min(boundedMs, 1500)).ConfigureAwait(false);
            return false;
        }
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
            string? repoRoot = FindRepoRoot();
            if (!string.IsNullOrEmpty(repoRoot))
            {
                string[] statusCandidates =
                [
                    Path.Combine(repoRoot, ".runtime", "quant_system", "status.json"),
                    Path.Combine(repoRoot, ".runtime", "quant_system", "paper", "status.json"),
                    Path.Combine(repoRoot, ".runtime", "quant_system", "crypto_alpha_x_state.json"),
                ];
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
            var buf = new byte[512];
            int n = await stream.ReadAsync(buf, cts.Token).ConfigureAwait(false);
            if (n <= 0) return false;
            string head = Encoding.ASCII.GetString(buf, 0, n);
            return head.StartsWith("HTTP/1.1 200", StringComparison.OrdinalIgnoreCase)
                || head.StartsWith("HTTP/1.0 200", StringComparison.OrdinalIgnoreCase)
                || head.StartsWith("HTTP/1.1 401", StringComparison.OrdinalIgnoreCase);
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

        string? workDir = FindRepoRoot();
        string? exe = ResolvePythonExe(workDir, out string pyLabel);
        if (string.IsNullOrEmpty(exe))
        {
            LastStatus = new BackendStatusInfo
            {
                Ready = false,
                ManagedByDesktop = false,
                BaseUrl = baseUrl,
                LaunchSource = "未找到 Python/pquant",
                Message = "未检测到本地 pquant 或 Python 虚拟环境，请先启动 pquant up",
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
        foreach (var (args, isFullStack, tag) in attempts)
        {
            try
            {
                DesktopPaths.AppendRotatingLog("backend_managed.log", $"[GUARD {DateTime.Now:yyyy-MM-dd HH:mm:ss}] Launching: {exe} {args}\n");
                var proc = SpawnSilentProcess(exe, args, workDir);

                lock (_lock)
                {
                    StopManagedInternal(forceKill: true);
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

    private static Process? SpawnSilentProcess(string exe, string args, string? workDir)
    {
        var psi = new ProcessStartInfo
        {
            FileName = exe,
            Arguments = args,
            WorkingDirectory = workDir ?? Environment.CurrentDirectory,
            UseShellExecute = false,
            CreateNoWindow = true,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
        };
        psi.Environment["PYTHONUTF8"] = "1";
        psi.Environment["PYTHONIOENCODING"] = "utf-8";
        psi.Environment["PYTHONUNBUFFERED"] = "1";

        var proc = Process.Start(psi);
        if (proc != null)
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
                // 桌面端退出保护：若开启「关闭桌面端保留量化引擎运行」，则仅解除句柄不杀正在跑交易的全栈进程
                if (!forceKill && _managedIsFullStack && EngineGuardianService.Config.KeepEngineAliveOnExit)
                {
                    _managedProcess.Dispose();
                    _managedProcess = null;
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
        _ensureGate.Dispose();
    }
}
