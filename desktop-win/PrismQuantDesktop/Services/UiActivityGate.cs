using Avalonia.Controls;
using Avalonia.VisualTree;

namespace PrismQuantDesktop.Services;

/// <summary>
/// 高频渲染门禁（瘦身计划 · 空闲 CPU &lt; 1%）：
/// 所有 14ms~33ms 级 DispatcherTimer / RequestAnimationFrame 动画循环在每个 tick 先过此门禁，
/// 控件不可见、宿主窗口隐藏 / 最小化 / 失去激活时一律不再 InvalidateVisual，并把计时器降频到 <see cref="GatedIntervalMs"/> 的休眠节拍。
/// </summary>
public static class UiActivityGate
{
    /// <summary>被门禁挡住时计时器的休眠节拍（毫秒），恢复可见 / 激活后在下一个节拍内自动回到工作节拍。</summary>
    public const int GatedIntervalMs = 300;

    /// <summary>宿主窗口可见、非最小化且处于激活态。非 Window 宿主（如弹出层）按可见处理。</summary>
    public static bool IsHostActive(Control c)
    {
        if (!c.IsEffectivelyVisible) return false;
        if (TopLevel.GetTopLevel(c) is Window w)
            return w.IsVisible && w.WindowState != WindowState.Minimized && w.IsActive;
        return true;
    }

    /// <summary>宿主窗口可见且非最小化（不要求激活）——用于数据轮询类定时器，保证副屏盯盘时数据不冻结。</summary>
    public static bool IsHostShown(Control c)
    {
        if (!c.IsEffectivelyVisible) return false;
        if (TopLevel.GetTopLevel(c) is Window w)
            return w.IsVisible && w.WindowState != WindowState.Minimized;
        return true;
    }

    /// <summary>
    /// 统一 tick 门禁：返回 true 表示本次允许绘制并把计时器恢复为 <paramref name="activeMs"/> 工作节拍；
    /// 返回 false 表示被挡住，并把计时器降到休眠节拍。
    /// </summary>
    public static bool Pass(Control c, Avalonia.Threading.DispatcherTimer timer, int activeMs)
    {
        bool ok = IsHostActive(c);
        int target = ok ? activeMs : GatedIntervalMs;
        if ((int)timer.Interval.TotalMilliseconds != target)
            timer.Interval = TimeSpan.FromMilliseconds(target);
        return ok;
    }
}
