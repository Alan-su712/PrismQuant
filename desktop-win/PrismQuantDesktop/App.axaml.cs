using System.IO;
using System.Threading;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Controls.ApplicationLifetimes;
using Avalonia.Markup.Xaml;
using Avalonia.Platform;
using Avalonia.Threading;
using PrismQuantDesktop.Dialogs;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop;

public partial class App : Application
{
    private static NativeWin32TrayIcon? _nativeTray;
    private EventWaitHandle? _wakeEvent;
    private CancellationTokenSource? _wakeCts;
    private MainWindow? _mainWin;
    private LoginWindow? _activeLoginWin;
    private PrismApiClient? _sharedApi;
    private BackendHostService? _sharedBackend;

    public override void Initialize()
    {
        AvaloniaXamlLoader.Load(this);
    }

    public override void OnFrameworkInitializationCompleted()
    {
        AppDomain.CurrentDomain.UnhandledException += (_, args) =>
        {
            if (args.ExceptionObject is Exception ex) LogCrash("Domain", ex);
        };
        TaskScheduler.UnobservedTaskException += (_, args) =>
        {
            LogCrash("Task", args.Exception);
            args.SetObserved();
        };

        if (ApplicationLifetime is IClassicDesktopStyleApplicationLifetime desktop)
        {
            desktop.ShutdownMode = ShutdownMode.OnExplicitShutdown;

            FontManagerService.LoadPrefs();
            LocaleService.LoadPrefs();
            TrayHostService.Load();

            _sharedApi = new PrismApiClient();
            _sharedBackend = new BackendHostService();

            StartWakeUpListener();
            EnsureTrayIconMounted(desktop);

            desktop.Exit += (_, _) =>
            {
                try { _wakeCts?.Cancel(); _wakeEvent?.Set(); _wakeEvent?.Dispose(); } catch { }
                RemoveTrayIcon();
                try { _sharedBackend?.Dispose(); } catch { }
            };

            // 登录门禁前置：彻底杜绝启动时先全屏闪现主窗口再弹出登录窗
            Dispatcher.UIThread.Post(() => _ = RunStartupFlowAsync(desktop));
        }

        base.OnFrameworkInitializationCompleted();
    }

    private async Task RunStartupFlowAsync(IClassicDesktopStyleApplicationLifetime desktop)
    {
        var api = _sharedApi!;
        var backend = _sharedBackend!;

        // 1. 桌面优先（Desktop-First）双检：探测本地看板是否在线；若离线则立刻在后台静默拉起全栈（看板 + 量化引擎）
        bool alreadyUp = await BackendHostService.ProbeHealthAsync(650);
        if (!alreadyUp && BackendEndpointService.IsLocalManaged && EngineGuardianService.Config.AutoStartFullStack)
        {
            // 不阻塞第一帧弹出，立即在后台静默拉起全栈量化引擎 + 看板
            _ = Task.Run(() => backend.EnsureFullStackReadyAsync(preferFullStack: true));
        }

        ApiResult quickAuth = alreadyUp
            ? await api.GetAsync("/api/auth/status", suppressAuthEvent: true, timeoutSec: 3)
            : new ApiResult { Ok = false };
        if (quickAuth.Ok)
        {
            bool enabled = quickAuth.Data.GetBool("enabled");
            bool authed = quickAuth.Data.GetBool("authenticated");
            if (!enabled || authed)
            {
                await LaunchMainWindowAsync(desktop, api, backend, backendReady: true);
                return;
            }
        }

        // 2. 需登录或引擎正在后台拉起：第一帧居中弹出登录窗，始终传入 backend 以便掉线时随时一键/自动拉起
        string endpointLabel = BackendEndpointService.CurrentBaseUrl;
        var loginWin = new LoginWindow(
            api,
            quickAuth.Ok
                ? LocaleService.T($"引擎与看板在线 ({endpointLabel})", $"Engine & Dashboard Online ({endpointLabel})")
                : LocaleService.T($"桌面守护正在自动拉起量化引擎与看板 ({endpointLabel})…", $"Desktop Guardian auto-starting engine & dashboard ({endpointLabel})..."),
            quickAuth.Ok,
            backend: backend);
        _activeLoginWin = loginWin;

        var tcs = new TaskCompletionSource<bool>();
        loginWin.Closed += (_, _) =>
        {
            if (ReferenceEquals(_activeLoginWin, loginWin)) _activeLoginWin = null;
            tcs.TrySetResult(loginWin.Authenticated);
        };
        loginWin.Show();
        loginWin.Activate();

        bool ok = await tcs.Task;
        if (ok)
        {
            await LaunchMainWindowAsync(desktop, api, backend, backendReady: true);
        }
        else
        {
            try { backend.Dispose(); } catch { }
            desktop.Shutdown(0);
        }
    }

    private Task LaunchMainWindowAsync(IClassicDesktopStyleApplicationLifetime desktop, PrismApiClient api, BackendHostService backend, bool backendReady)
    {
        var mainWin = new MainWindow(api, backend, preAuthenticated: true, preBackendReady: backendReady);
        _mainWin = mainWin;
        desktop.MainWindow = mainWin;
        EnsureTrayIconMounted(desktop);
        mainWin.Show();
        mainWin.Activate();
        return Task.CompletedTask;
    }

    private void StartWakeUpListener()
    {
        try
        {
            _wakeCts = new CancellationTokenSource();
            _wakeEvent = new EventWaitHandle(false, EventResetMode.AutoReset, Program.WakeUpEventName);
            var ct = _wakeCts.Token;
            var evt = _wakeEvent;
            var th = new Thread(() =>
            {
                while (!ct.IsCancellationRequested)
                {
                    try
                    {
                        evt.WaitOne();
                        if (ct.IsCancellationRequested) break;
                        Dispatcher.UIThread.Post(() =>
                        {
                            if (_activeLoginWin != null && _activeLoginWin.IsVisible)
                            {
                                if (_activeLoginWin.WindowState == WindowState.Minimized)
                                    _activeLoginWin.WindowState = WindowState.Normal;
                                _activeLoginWin.Activate();
                            }
                            else
                            {
                                _mainWin?.RestoreFromTray();
                            }
                        });
                    }
                    catch { break; }
                }
            })
            {
                IsBackground = true,
                Name = "PrismQuantWakeUpListener",
            };
            th.Start();
        }
        catch { }
    }

    private void EnsureTrayIconMounted(IClassicDesktopStyleApplicationLifetime desktop)
    {
        if (_nativeTray != null) return;
        try
        {
            _nativeTray = new NativeWin32TrayIcon(
                onShow: () =>
                {
                    if (_mainWin != null) _mainWin.RestoreFromTray();
                    else if (_activeLoginWin != null)
                    {
                        _activeLoginWin.Show();
                        if (_activeLoginWin.WindowState == WindowState.Minimized)
                            _activeLoginWin.WindowState = WindowState.Normal;
                        _activeLoginWin.Activate();
                    }
                },
                onToggleTicker: () => _mainWin?.ToggleMiniTicker(),
                onRestartBackend: () => { if (_mainWin != null) _ = _mainWin.RestartBackendFromTrayAsync(); },
                onKill: () => { if (_mainWin != null) { _mainWin.RestoreFromTray(); _mainWin.OpenKillDialog(); } },
                onExit: () =>
                {
                    if (_mainWin != null) _mainWin.ExitCompletely();
                    else
                    {
                        RemoveTrayIcon();
                        try { _sharedBackend?.Dispose(); } catch { }
                        desktop.Shutdown(0);
                    }
                });
            _nativeTray.UpdateTooltip(LocaleService.T("PrismQuant · 机构级量化工作站", "PrismQuant · Institutional Quant Terminal"));

            LocaleService.LocaleChanged += _ => Dispatcher.UIThread.Post(() =>
            {
                _nativeTray?.UpdateTooltip(LocaleService.T("PrismQuant · 机构级量化工作站", "PrismQuant · Institutional Quant Terminal"));
            });
        }
        catch (Exception ex)
        {
            LogCrash("EnsureTrayIconMounted", ex);
        }
    }

    public static void ShowTrayBalloon(string title, string message)
    {
        try { _nativeTray?.ShowBalloon(title, message); } catch { }
    }

    public static void RemoveTrayIcon()
    {
        try
        {
            _nativeTray?.Dispose();
            _nativeTray = null;
        }
        catch { }
    }

    public static void LogCrash(string scope, Exception ex)
    {
        string text = $"[{DateTime.Now:yyyy-MM-dd HH:mm:ss}] [{scope}] {ex}\n\n";
        DesktopPaths.AppendRotatingLog("desktop_crash.log", text);
    }
}
