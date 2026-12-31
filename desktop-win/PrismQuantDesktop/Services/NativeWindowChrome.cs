using System.Runtime.CompilerServices;
using System.Runtime.InteropServices;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Controls.Primitives;
using Avalonia.Media;
using Avalonia.Media.Imaging;
using Avalonia.Styling;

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

    [DllImport("gdi32.dll")]
    private static extern IntPtr CreateRoundRectRgn(int left, int top, int right, int bottom, int width, int height);

    [DllImport("user32.dll")]
    private static extern int SetWindowRgn(IntPtr hwnd, IntPtr region, bool redraw);

    [DllImport("gdi32.dll")]
    private static extern bool DeleteObject(IntPtr obj);

    internal static void FitDropDown(PopupRoot popup)
    {
        if (!OperatingSystem.IsWindows()) return;
        ApplyCrispTextRenderOptions(popup);
        popup.ScalingChanged -= OnDropDownScalingChanged;
        popup.ScalingChanged += OnDropDownScalingChanged;
        ClipDropDown(popup);
    }

    private static void OnDropDownScalingChanged(object? sender, EventArgs e) => ClipDropDown((PopupRoot)sender!);

    private static void ClipDropDown(PopupRoot popup)
    {
        // 系统亚克力覆盖整个弹窗，内容圆角不能裁掉其外侧的模糊层。
        var handle = popup.TryGetPlatformHandle()?.Handle ?? IntPtr.Zero;
        var size = PixelSize.FromSize(popup.Bounds.Size, popup.RenderScaling);
        if (handle == IntPtr.Zero || size.Width <= 0 || size.Height <= 0) return;
        int diameter = (int)Math.Round(UiScale.Dialog.TopLeft * 2 * popup.RenderScaling);
        var region = CreateRoundRectRgn(0, 0, size.Width + 1, size.Height + 1, diameter, diameter);
        // 设置成功后区域归系统所有。
        if (region != IntPtr.Zero && SetWindowRgn(handle, region, true) == 0) DeleteObject(region);
    }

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
            var solid = new SolidColorBrush(Color.Parse(isDark ? WorkstationTheme.Card.Night : WorkstationTheme.Card.Day));
            window.TransparencyBackgroundFallback = solid;
            window.Background = backdrop == WindowBackdropKind.Solid ? solid : Brushes.Transparent;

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
    /// 弹层的亚克力由共享样式指定，仅调整文字渲染。
    /// </summary>
    public static void ApplyWin11PopupAcrylic(Control? popupContent, bool? isDarkOverride = null)
    {
        // 弹出根的材质由主题在创建时指定。显示后切换背板会令整个窗口重绘。
        if (popupContent != null && TopLevel.GetTopLevel(popupContent) is PopupRoot popup)
            FitDropDown(popup);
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
