using System.Runtime.CompilerServices;
using System.Runtime.InteropServices;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Controls.Primitives;
using Avalonia.Media;
using Avalonia.Media.Imaging;
using Avalonia.Styling;
using Avalonia.Threading;

namespace PrismQuantDesktop.Services;

public enum WindowBackdropKind
{
    Solid = 1,
    Mica = 2,
    Acrylic = 3,
}

/// <summary>
/// Win11 原生 DWM 材质与 Avalonia WinUIComposition 桥接：
/// - AcrylicBlur (DWMSBT_TRANSIENTWINDOW = 3)：真正的硬件 GPU 亚克力毛玻璃模糊（支持主窗、弹窗 Window 及全部 Popup/Flyout 的 PopupRoot HWND）
/// - Mica (DWMSBT_MAINWINDOW = 2)：Win11 云母材质
/// - Solid (DWMSBT_NONE = 1)：经典纯色背景
/// </summary>
public static class NativeWindowChrome
{
    private const int DWMWA_USE_IMMERSIVE_DARK_MODE = 20;
    private const int DWMWA_WINDOW_CORNER_PREFERENCE = 33;
    private const int DWMWA_SYSTEMBACKDROP_TYPE = 38;

    private const int DWMWCP_ROUND = 2;
    private const int DWMSBT_NONE = 1;
    private const int DWMSBT_MAINWINDOW = 2;
    private const int DWMSBT_TRANSIENTWINDOW = 3;

    [DllImport("dwmapi.dll")]
    private static extern int DwmSetWindowAttribute(IntPtr hwnd, int attr, ref int attrValue, int attrSize);

    private sealed record AppliedDwmState(IntPtr Handle, bool IsDark, WindowBackdropKind Backdrop);
    private static readonly ConditionalWeakTable<TopLevel, AppliedDwmState> AppliedTopLevels = new();

    public static bool IsCurrentThemeDark =>
        Application.Current?.ActualThemeVariant != ThemeVariant.Light;

    public static WindowBackdropKind ParseBackdrop(string? mode) => (mode ?? "acrylic").Trim().ToLowerInvariant() switch
    {
        "solid" or "none" => WindowBackdropKind.Solid,
        "mica" => WindowBackdropKind.Mica,
        _ => WindowBackdropKind.Acrylic,
    };

    public static void ApplyWin11Chrome(Window window, bool isDark, WindowBackdropKind backdrop)
    {
        try
        {
            window.TransparencyLevelHint = backdrop switch
            {
                WindowBackdropKind.Acrylic => [WindowTransparencyLevel.AcrylicBlur, WindowTransparencyLevel.Mica, WindowTransparencyLevel.None],
                WindowBackdropKind.Mica => [WindowTransparencyLevel.Mica, WindowTransparencyLevel.AcrylicBlur, WindowTransparencyLevel.None],
                _ => [WindowTransparencyLevel.None],
            };
            window.Background = backdrop == WindowBackdropKind.Solid
                ? new SolidColorBrush(isDark ? Color.FromRgb(0x18, 0x18, 0x1B) : Color.FromRgb(0xF5, 0xF5, 0xF7))
                : Brushes.Transparent;

            ApplyCrispTextRenderOptions(window);
            ApplyDwmAttributes(window, isDark, backdrop);
        }
        catch { }
    }

    /// <summary>
    /// 对任意顶层窗口（Window）或弹出根窗口（PopupRoot）施加真正的 Win11 DWM 硬件亚克力毛玻璃 + 原生圆角阴影。
    /// </summary>
    public static void ApplyWin11Acrylic(TopLevel? topLevel, bool? isDarkOverride = null)
    {
        if (topLevel == null) return;
        bool isDark = isDarkOverride ?? IsCurrentThemeDark;
        try
        {
            var handle = topLevel.TryGetPlatformHandle()?.Handle ?? IntPtr.Zero;
            if (handle != IntPtr.Zero
                && AppliedTopLevels.TryGetValue(topLevel, out var prev)
                && prev.Handle == handle
                && prev.IsDark == isDark
                && prev.Backdrop == WindowBackdropKind.Acrylic)
            {
                return;
            }

            topLevel.TransparencyLevelHint = [WindowTransparencyLevel.AcrylicBlur, WindowTransparencyLevel.Mica, WindowTransparencyLevel.None];
            topLevel.Background = Brushes.Transparent;
            ApplyCrispTextRenderOptions(topLevel);
            ApplyDwmAttributes(topLevel, isDark, WindowBackdropKind.Acrylic);
            if (handle != IntPtr.Zero)
                AppliedTopLevels.AddOrUpdate(topLevel, new AppliedDwmState(handle, isDark, WindowBackdropKind.Acrylic));
        }
        catch { }
    }

    /// <summary>
    /// 在透明 Win11 亚克力玻璃表面强制启用纯灰度平滑抗锯齿（禁用 ClearType 彩色亚像素毛边与锯齿）。
    /// </summary>
    public static void ApplyCrispTextRenderOptions(TopLevel topLevel)
    {
        try
        {
            RenderOptions.SetTextRenderingMode(topLevel, TextRenderingMode.Antialias);
            RenderOptions.SetEdgeMode(topLevel, EdgeMode.Antialias);
            RenderOptions.SetBitmapInterpolationMode(topLevel, BitmapInterpolationMode.HighQuality);
            topLevel.UseLayoutRounding = true;
        }
        catch { }
    }

    /// <summary>
    /// 在 Flyout / Popup 打开后，自动定位其底层 Win32 PopupRoot HWND 并开启真·Win11 亚克力毛玻璃模糊。
    /// </summary>
    public static void ApplyWin11PopupAcrylic(Control? popupContent, bool? isDarkOverride = null)
    {
        if (popupContent == null) return;
        bool TryApplyNow()
        {
            try
            {
                var top = TopLevel.GetTopLevel(popupContent);
                if (top == null) return false;
                var handle = top.TryGetPlatformHandle()?.Handle ?? IntPtr.Zero;
                ApplyWin11Acrylic(top, isDarkOverride);
                return handle != IntPtr.Zero;
            }
            catch { return false; }
        }

        // 若同步阶段已拿到 HWND 并完成 DWM 材质设置，不再二次 Post(Render) 重建亚克力背板避免闪烁
        if (!TryApplyNow())
            Dispatcher.UIThread.Post(() => TryApplyNow(), DispatcherPriority.Render);
    }

    private static void ApplyDwmAttributes(TopLevel topLevel, bool isDark, WindowBackdropKind backdrop)
    {
        var handle = topLevel.TryGetPlatformHandle()?.Handle ?? IntPtr.Zero;
        if (handle == IntPtr.Zero) return;

        int darkVal = isDark ? 1 : 0;
        DwmSetWindowAttribute(handle, DWMWA_USE_IMMERSIVE_DARK_MODE, ref darkVal, sizeof(int));

        int cornerVal = DWMWCP_ROUND;
        DwmSetWindowAttribute(handle, DWMWA_WINDOW_CORNER_PREFERENCE, ref cornerVal, sizeof(int));

        int backdropVal = backdrop switch
        {
            WindowBackdropKind.Acrylic => DWMSBT_TRANSIENTWINDOW,
            WindowBackdropKind.Mica => DWMSBT_MAINWINDOW,
            _ => DWMSBT_NONE,
        };
        DwmSetWindowAttribute(handle, DWMWA_SYSTEMBACKDROP_TYPE, ref backdropVal, sizeof(int));
    }
}
