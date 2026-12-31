using System.IO;
using System.Threading;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Controls.ApplicationLifetimes;
using Avalonia.Controls.Primitives;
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
    private FirstRunSetupWindow? _activeOobeWin;
    private PrismApiClient? _sharedApi;
    private BackendHostService? _sharedBackend;

    public override void Initialize()
    {
        AvaloniaXamlLoader.Load(this);
        WorkstationTheme.Apply(this, true, WindowBackdropKind.Solid);
        Control.LoadedEvent.AddClassHandler<TopLevel>((root, _) => NativeWindowChrome.ApplyCrispTextRenderOptions(root));
        Control.SizeChangedEvent.AddClassHandler<Avalonia.Controls.Primitives.PopupRoot>((popup, _) => NativeWindowChrome.FitDropDown(popup));
        Control.LoadedEvent.AddClassHandler<Border>((border, _) =>
        {
            if (border.Name == "PopupBorder" && border.TemplatedParent is ComboBox && border.Child is Control content)
                MotionEngine.OpenMenu(content);
        });
        Control.LoadedEvent.AddClassHandler<FlyoutPresenter>((menu, _) => MotionEngine.OpenMenu(menu));
        Control.LoadedEvent.AddClassHandler<MenuFlyoutPresenter>((menu, _) => MotionEngine.OpenMenu(menu));
        Control.LoadedEvent.AddClassHandler<ContextMenu>((menu, _) => MotionEngine.OpenMenu(menu));
        Button.IsPressedProperty.Changed.AddClassHandler<Button>((button, _) => MotionEngine.AnimatePress(button));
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
            if (desktop.Args is ["--preview-guide"])
            {
                LocaleService.InstallRuntimeHooks();
                desktop.ShutdownMode = ShutdownMode.OnMainWindowClose;
                desktop.MainWindow = new FirstRunSetupWindow(null, null, new EmbeddedEngineInfo(false, "", "", "", "只读预览"));
                base.OnFrameworkInitializationCompleted();
                return;
            }
            desktop.ShutdownMode = ShutdownMode.OnExplicitShutdown;

            FontManagerService.LoadPrefs();
            FontManagerService.Apply(FontManagerService.CurrentFontPreset, persist: false);
            var appearance = MainWindow.ReadAppearance();
            MotionEngine.ReduceMotion = appearance.Reduced;
            WorkstationTheme.Apply(this, appearance.Dark, NativeWindowChrome.ParseBackdrop(appearance.Backdrop));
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

        // 1. 桌面优先（Desktop-First）双检：探测本地看板是否在线；若离线则立刻在后台静默拉起全栈（内置一体机 Python 引擎 + 看板）
        var quickAuth = BackendHostService.NoLocalListener(BackendEndpointService.CurrentBaseUrl)
            ? new ApiResult { Ok = false }
            : await api.GetAsync("/api/auth/status", suppressAuthEvent: true, timeoutSec: 3);
        bool alreadyUp = quickAuth.Ok && MarketChannel.Confirmed(quickAuth.Data, "ok")
            && ExecutionAuthorization.Flag(quickAuth.Data, "enabled").HasValue
            && ExecutionAuthorization.Flag(quickAuth.Data, "authenticated").HasValue;
        if (!alreadyUp)
        {
            quickAuth = new ApiResult { Ok = false };
            if (BackendEndpointService.IsLocalManaged && EngineGuardianService.Config.AutoStartFullStack)
                _ = Task.Run(() => backend.EnsureFullStackReadyAsync(preferFullStack: true));
        }

        bool? serverAuthEnabled = quickAuth.Ok ? quickAuth.Data.GetBool("enabled") : null;
        bool serverAuthed = quickAuth.Ok && quickAuth.Data.GetBool("authenticated");
        bool? serverOnboardingDone = quickAuth.Ok ? quickAuth.Data.GetBool("onboarding_completed") : null;

        // 2. 纯新手出厂引导 (OOBE) 检测：首次安装/未完成引导且未开启管理员密码保护时，直接弹出 OOBE 而非登录窗
        var eval = FirstRunDetector.Evaluate(serverAuthEnabled, serverOnboardingDone);
        if (eval.ShouldShowOobe)
        {
            var oobeWin = new FirstRunSetupWindow(api, backend, eval.EngineInfo);
            _activeOobeWin = oobeWin;
            var oobeTcs = new TaskCompletionSource<FirstRunSetupResult?>();
            oobeWin.Closed += (_, _) =>
            {
                if (ReferenceEquals(_activeOobeWin, oobeWin)) _activeOobeWin = null;
                oobeTcs.TrySetResult(oobeWin.Result);
            };
            oobeWin.Show();
            oobeWin.Activate();

            var res = await oobeTcs.Task;
            if (res == null || !res.Completed)
            {
                try { backend.Dispose(); } catch { }
                desktop.Shutdown(0);
                return;
            }

            string startView = MapWorkspaceToViewKey(res.DefaultWorkspace);
            string uiMode = string.Equals(res.Persona, "novice", StringComparison.OrdinalIgnoreCase) ? "novice" : "dev";
            await LaunchMainWindowAsync(
                desktop,
                api,
                backend,
                backendReady: res.BackendReady,
                initialViewKey: startView,
                initialUiMode: uiMode,
                initialThemeDark: res.ThemeDark,
                initialBackdrop: res.Backdrop,
                connectionSection: res.ConnectionSection);
            return;
        }

        // 3. 非首次启动：若未开启本地管理员保护（免密态），即便一体机冷启仍在预热也直入主窗，绝不误弹登录窗
        if (!eval.HasAdminPasswordProtection || serverAuthed)
        {
            string savedView = MapWorkspaceToViewKey(eval.SavedPrefs.DefaultWorkspace);
            await LaunchMainWindowAsync(
                desktop,
                api,
                backend,
                backendReady: alreadyUp,
                preloadSettings: alreadyUp && MainWindow.SessionAllowed(quickAuth.Data),
                initialViewKey: savedView,
                initialUiMode: eval.SavedPrefs.StartupMode);
            return;
        }

        // 4. 已开启管理员密码保护且尚未登录：第一帧居中弹出独立安全登录窗
        var loginWin = new LoginWindow(api, quickAuth.Ok, backend);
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
            string savedView = MapWorkspaceToViewKey(eval.SavedPrefs.DefaultWorkspace);
            await LaunchMainWindowAsync(desktop, api, backend, backendReady: true, initialViewKey: savedView,
                initialUiMode: eval.SavedPrefs.StartupMode);
        }
        else
        {
            try { backend.Dispose(); } catch { }
            desktop.Shutdown(0);
        }
    }

    private static string MapWorkspaceToViewKey(string? ws) => (ws ?? "").Trim().ToLowerInvariant() switch
    {
        "prediction" => "prediction",
        "engine" => "engine",
        "research" or "alphaforge" => "research",
        "terminal" or "market" => "terminal",
        "live" => "live",
        _ => "home",
    };

    private Task LaunchMainWindowAsync(
        IClassicDesktopStyleApplicationLifetime desktop,
        PrismApiClient api,
        BackendHostService backend,
        bool backendReady,
        string? initialViewKey = null,
        string? initialUiMode = null,
        bool? initialThemeDark = null,
        bool preloadSettings = false,
        string? connectionSection = null,
        string? initialBackdrop = null)
    {
        long version = DesktopCacheService.SessionVersion;
        var settings = preloadSettings ? api.GetAsync("/api/settings", suppressAuthEvent: true, timeoutSec: 8) : null;
        var mainWin = new MainWindow(
            api,
            backend,
            preBackendReady: backendReady,
            initialViewKey: initialViewKey,
            initialUiMode: initialUiMode,
            initialThemeDark: initialThemeDark);
        if (initialBackdrop != null) mainWin.ApplyBackdrop(initialBackdrop, persist: false);
        mainWin.StartupConnectionSection = connectionSection;
        if (settings != null) mainWin.StartupSettings = (version, settings);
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
