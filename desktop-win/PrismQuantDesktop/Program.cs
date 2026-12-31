using System.IO;
using System.Runtime.InteropServices;
using System.Threading;
using Avalonia;

namespace PrismQuantDesktop;

internal static class Program
{
    internal const string SingleInstanceMutexName = "Local\\PrismQuantWin11NativeAppMutex_v1";
    internal const string WakeUpEventName = "Local\\PrismQuantWakeUpEvent_v1";
    private static readonly IntPtr DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = new(-4);

    [DllImport("user32.dll")]
    private static extern bool SetProcessDpiAwarenessContext(IntPtr value);

    [STAThread]
    public static void Main(string[] args)
    {
        // 单实例守卫必须在启动 Avalonia Dispatcher 之前完成：
        // 若已有实例运行（含托盘后台常驻），立即发信号唤醒主窗并静默退出，绝不触发 Dispatcher shut down 崩溃。
        using var singleMutex = new Mutex(true, args is ["--preview-guide"] ? null : SingleInstanceMutexName, out bool createdNew);
        if (!createdNew)
        {
            try
            {
                if (EventWaitHandle.TryOpenExisting(WakeUpEventName, out var wakeEvt))
                {
                    using (wakeEvt) wakeEvt.Set();
                }
            }
            catch { }
            return;
        }

        try { SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2); } catch { }
        BuildAvaloniaApp().StartWithClassicDesktopLifetime(args);
        GC.KeepAlive(singleMutex);
    }

    public static AppBuilder BuildAvaloniaApp() =>
        AppBuilder.Configure<App>()
            .UsePlatformDetect()
            .With(Services.FontManagerService.Options)
            .ConfigureFonts(fm =>
            {
                // 外置 MiSans（不嵌入 DLL，仅磁盘单份 + 按字重懒加载）；缺失时 FontFamily 链自动回落微软雅黑 UI
                try
                {
                    string dir = Path.Combine(AppContext.BaseDirectory, "Assets", "Fonts");
                    if (Services.ExternalFontCollection.IsAvailable(dir))
                        fm.AddFontCollection(new Services.ExternalFontCollection(dir));
                }
                catch { }
            })
            .With(new Win32PlatformOptions
            {
                RenderingMode =
                [
                    Win32RenderingMode.AngleEgl,
                    Win32RenderingMode.Wgl,
                    Win32RenderingMode.Software,
                ],
                CompositionMode =
                [
                    Win32CompositionMode.WinUIComposition,
                    Win32CompositionMode.DirectComposition,
                    Win32CompositionMode.RedirectionSurface,
                ],
                OverlayPopups = false,
            })
            .With(new SkiaOptions
            {
                MaxGpuResourceSizeBytes = 256 * 1024 * 1024,
            })
            .LogToTrace();
}
